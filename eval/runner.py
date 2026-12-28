from contextlib import suppress
from datetime import datetime
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import subprocess
import tempfile
import time
import uuid

ROOT = str(Path(__file__).resolve().parent.parent)
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def _kill_tagged(pgid, tag, sig):
    me, my_pgid, needle = os.getpid(), os.getpgid(0), f"{tag}=1"
    with suppress(ProcessLookupError):
        os.killpg(pgid, sig)
    out = subprocess.run(["ps", "axeww"], capture_output=True, text=True, errors="replace").stdout
    pids = [
        pid
        for s in out.splitlines()
        if needle in s and (p := s.split()) and p[0].isdigit() and (pid := int(p[0])) != me
    ]
    for pid in pids:
        with suppress(ProcessLookupError, PermissionError):
            if (pg := os.getpgid(pid)) != my_pgid:
                os.killpg(pg, sig)
            os.kill(pid, sig)


def exec_stream(
    cmd, max_seconds, on_line, cwd=None, env=None, grace=0.5, stop_sig=signal.SIGTERM, on_err=None
):
    start = time.monotonic()
    deadline = None if max_seconds is None else start + max_seconds
    tag = f"_EVAL_TAG_{uuid.uuid4().hex}"
    run_env = {tag: "1"} | dict(os.environ if env is None else env)
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=run_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    buf, err = b"", []
    with selectors.DefaultSelector() as sel:
        sel.register(proc.stdout.fileno(), selectors.EVENT_READ, True)
        sel.register(proc.stderr.fileno(), selectors.EVENT_READ, False)

        def read_until(end, stop_on_true):
            nonlocal buf
            while sel.get_map():
                wait = None if end is None else end - time.monotonic()
                if wait is not None and wait <= 0:
                    return True, False
                if stop_on_true and proc.poll() is not None:
                    wait = 0.05 if wait is None else min(0.05, wait)
                if not (ready := sel.select(wait)):
                    return proc.poll() is None, False
                for key, _ in ready:
                    if not (chunk := os.read(key.fd, 65536)):
                        sel.unregister(key.fd)
                        if key.data and buf.strip():
                            on_line(buf.decode("utf-8", "replace"))
                            buf = b""
                    elif key.data:
                        buf += chunk
                        while b"\n" in buf:
                            raw, buf = buf.split(b"\n", 1)
                            if on_line(raw.decode("utf-8", "replace")) and stop_on_true:
                                return False, True
                    else:
                        err.append(chunk)
                        if on_err:
                            on_err(chunk.decode("utf-8", "replace"))
            return False, False

        try:
            timed_out, stopped = read_until(deadline, True)
            if not timed_out and not stopped:
                with suppress(subprocess.TimeoutExpired):
                    rem = None if deadline is None else max(0.0, deadline - time.monotonic())
                    proc.wait(timeout=rem)
                timed_out = proc.poll() is None
        finally:
            if proc.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, stop_sig)
                end = time.monotonic() + grace
                read_until(end, False)
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=max(0.0, end - time.monotonic()))
            _kill_tagged(proc.pid, tag, signal.SIGKILL)
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()
    stderr = b"".join(err).decode("utf-8", "replace")
    return proc.returncode, time.monotonic() - start, timed_out, stderr


def checkout(repo, ref, dest):
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", repo, str(dest)], check=True)
    subprocess.run(["git", "-C", str(dest), "checkout", "--quiet", "--detach", ref], check=True)


def _ts(val):
    if isinstance(val, (int, float)):
        return val / 1000.0 if val > 1e11 else float(val)
    if isinstance(val, str):
        with suppress(ValueError):
            return datetime.fromisoformat(val).timestamp()
    return None


def _merge_seconds(intervals):
    total, ce = 0.0, float("-inf")
    for s, e in sorted(intervals):
        if e > (lo := max(s, ce)):
            total, ce = total + e - lo, e
    return total


def stream_active_seconds(lines, elapsed, end_ts=None):
    segs, open_req, seen, sess_ts = [], {}, False, None
    start_ts = None if end_ts is None else end_ts - elapsed
    for line in lines:
        if not (s := line.strip()).startswith("{"):
            continue
        with suppress(json.JSONDecodeError):
            ev = json.loads(s)
            if not isinstance(ev, dict):
                continue
            t = ev.get("type")
            if t == "session":
                sess_ts = _ts(ev.get("timestamp"))
            elif t in ("message_start", "message_end"):
                m = ev.get("message")
                if isinstance(m, dict) and m.get("role") == "assistant":
                    ts, dur = _ts(m.get("timestamp")), m.get("durationMs")
                    if t == "message_start" and ts is not None:
                        open_req["pi"], seen = [ts, None], True
                    elif t == "message_end":
                        open_req.pop("pi", None)
                        if ts is not None and isinstance(dur, (int, float)):
                            segs.append((ts, ts + max(0.0, dur / 1000.0)))
                            seen = True
            elif t == "result" and isinstance(api := ev.get("duration_api_ms"), (int, float)):
                return max(0.0, api / 1000.0)
            elif t == "system" and ev.get("subtype") == "init":
                t0 = _ts(ev.get("timestamp"))
                seen = seen or t0 is not None
                if (t0 := start_ts if t0 is None else t0) is not None:
                    open_req[None] = [t0, None]
            elif t in ("assistant", "user") and (ts := _ts(ev.get("timestamp"))) is not None:
                scope, seen = ev.get("parent_tool_use_id"), True
                if t == "assistant":
                    base = start_ts if scope is None and start_ts is not None else ts
                    open_req[scope] = [open_req.get(scope, [base])[0], ts]
                else:
                    if (prev := open_req.get(scope)) and prev[1] is not None:
                        segs.append(tuple(prev))
                    open_req[scope] = [ts, None]
    if not seen:
        return None
    end = end_ts if end_ts is not None else (None if sess_ts is None else sess_ts + elapsed)
    segs.extend(
        (rs, e) for rs, re in open_req.values() if (e := end if re is None else re) is not None
    )
    return _merge_seconds(segs)


def _slug(s):
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(s)) or "_"


def _run_dir(run_dir):
    return Path(run_dir if run_dir is not None else tempfile.mkdtemp(prefix="eval-run-")).resolve()


def run_trial(arm, template, task, trial, max_dollars, max_seconds, run_dir=None):
    trial_dir = _run_dir(run_dir) / "trials" / _slug(arm) / _slug(task["id"]) / str(trial)
    trial_dir.mkdir(parents=True, exist_ok=True)
    stream_path = trial_dir / "stream.jsonl"
    stderr_path = trial_dir / "stderr.log"
    with tempfile.TemporaryDirectory(prefix="eval-") as tmp:
        workdir = Path(tmp) / "work"
        checkout(task["repo"], task["ref"], workdir)
        vals = {k: v for k, v in task.items() if k != "check"} | {
            "cwd": str(workdir),
            "max_dollars": f"{max_dollars:.6g}",
            "max_seconds": f"{max_seconds:.6g}",
            "stream_path": str(stream_path),
        }
        py_path = os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), ROOT)))
        env = (
            os.environ | {f"EVAL_{k.upper()}": v for k, v in vals.items()} | {"PYTHONPATH": py_path}
        )
        quoted = {k: shlex.quote(v) for k, v in vals.items()}
        cmd_str = re.sub(
            r"\{(" + "|".join(map(re.escape, quoted)) + r")\}", lambda m: quoted[m[1]], template
        )
        lines = []
        with stderr_path.open("w", encoding="utf-8") as err_f:
            rc, elapsed, timed_out, stderr = exec_stream(
                ["sh", "-c", cmd_str],
                max_seconds,
                lines.append,
                cwd=workdir,
                env=env,
                grace=2.0,
                on_err=lambda c: print(c, end="", file=err_f, flush=True),
            )
        end_ts = time.time()
        if not stream_path.exists():
            stream_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        secs = round(elapsed, 3)
        active = stream_active_seconds(
            stream_path.read_text(encoding="utf-8").splitlines(), elapsed, end_ts
        )
        active_s = None if active is None else round(min(secs, max(0.0, active)), 3)
        idle_s = None if active_s is None else round(secs - active_s, 3)
        result = {}
        for s in reversed(lines):
            if (t := s.strip()).startswith("{"):
                with suppress(json.JSONDecodeError):
                    if isinstance(d := json.loads(t), dict) and "dollars" in d:
                        result = d
                        break
        dollars = float(result.get("dollars", 0.0))
        killed = (
            "wall" if timed_out else ("dollars" if dollars > max_dollars else result.get("killed"))
        )
        arm_ok = bool(result.get("ok")) and rc == 0 and killed is None
        check_lines = []
        check_rc, _, check_to, check_err = (
            exec_stream(["sh", "-c", task["check"]], max_seconds, check_lines.append, cwd=workdir)
            if arm_ok
            else (None, 0.0, False, "")
        )
        check_output = "\n".join(filter(None, ("\n".join(check_lines), check_err.strip())))
        return {
            "arm": arm,
            "command": template,
            "arm_command": result.get("command") or cmd_str,
            "model": result.get("model"),
            "task": task["id"],
            "trial": trial,
            "ok": arm_ok and check_rc == 0 and not check_to,
            "seconds": secs,
            "active_seconds": active_s,
            "idle_seconds": idle_s,
            **{k: int(result.get(k, 0)) for k in TOKENS},
            "cache_write_dollars": round(float(result.get("cache_write_dollars", 0.0)), 6),
            "dollars": round(dollars, 6),
            "killed": killed,
            "stderr": stderr,
            "stream_path": str(stream_path),
            "stderr_path": str(stderr_path),
            "check_rc": check_rc,
            "check_timed_out": check_to,
            "check_output": check_output,
        }


def run_suite(tasks, arms, k, run_dollars, run_seconds, suite_dollars, suite_seconds, run_dir=None):
    base = _run_dir(run_dir)
    base.mkdir(parents=True, exist_ok=True)
    start, spent, trials, not_run, stopped = time.monotonic(), 0.0, [], [], None
    items, n = list(arms.items()), len(arms)
    schedule = [
        (i, t, *items[(i + ti + j) % n])
        for i in range(k)
        for ti, t in enumerate(tasks)
        for j in range(n)
    ]
    for idx, (i, task, arm, tpl) in enumerate(schedule):
        rem_d, rem_s = suite_dollars - spent, suite_seconds - (time.monotonic() - start)
        if round(rem_d, 6) < run_dollars or rem_s < run_seconds:
            stopped = "suite_dollars" if round(rem_d, 6) < run_dollars else "suite_seconds"
            not_run = [{"arm": a, "task": t["id"], "trial": j} for j, t, a, _ in schedule[idx:]]
            break
        rec = run_trial(arm, tpl, task, i, run_dollars, run_seconds, run_dir=base)
        spent += rec["dollars"]
        trials.append(rec)
    return {
        "k": k,
        "run_dir": str(base),
        "caps": {
            "run_dollars": run_dollars,
            "run_seconds": run_seconds,
            "suite_dollars": suite_dollars,
            "suite_seconds": suite_seconds,
        },
        "arms": dict(arms),
        "tasks": [t["id"] for t in tasks],
        "trials": trials,
        "not_run": not_run,
        "spent_dollars": round(spent, 6),
        "elapsed_seconds": round(time.monotonic() - start, 3),
        "stopped": stopped,
    }
