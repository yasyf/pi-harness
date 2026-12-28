from contextlib import suppress
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import subprocess
import tempfile
import time
import uuid

ROOT = str(Path(__file__).resolve().parent.parent)
PROC = Path("/proc")
TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens")


def _snap():
    if PROC.is_dir():
        return set()
    out = subprocess.check_output(["ps", "-x", "-o", "pid=,lstart="], text=True)
    return {s.strip() for s in out.splitlines() if s.strip()}


def _kill_tagged(pgid, tag, before, sig):
    me, my_pgid, needle = os.getpid(), os.getpgid(0), f"{tag}=1"
    with suppress(ProcessLookupError):
        os.killpg(pgid, sig)
    if PROC.is_dir():
        raw, pids = needle.encode(), []
        for p in PROC.iterdir():
            if p.name.isdigit() and (pid := int(p.name)) != me:
                with suppress(OSError):
                    if raw in (p / "environ").read_bytes():
                        pids.append(pid)
    else:
        cands = [s.split()[0] for s in _snap() - before if s.split()]
        out = (
            subprocess.run(
                ["ps", "eww", "-o", "pid=,command=", "-p", ",".join(cands)],
                capture_output=True,
                text=True,
                errors="replace",
            ).stdout
            if cands
            else ""
        )
        pids = [pid for s in out.splitlines() if needle in s and (pid := int(s.split()[0])) != me]
    for pid in pids:
        with suppress(ProcessLookupError, PermissionError):
            if (pg := os.getpgid(pid)) != my_pgid:
                os.killpg(pg, sig)
            os.kill(pid, sig)
    return bool(pids)


def exec_stream(cmd, max_seconds, on_line, cwd=None, env=None, grace=0.5):
    start = time.monotonic()
    deadline = None if max_seconds is None else start + max_seconds
    tag, before = f"_EVAL_TAG_{uuid.uuid4().hex}", _snap()
    run_env = {tag: "1"} | dict(os.environ if env is None else env)
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=run_env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    fd, buf, eof = proc.stdout.fileno(), b"", False
    with selectors.DefaultSelector() as sel:
        sel.register(fd, selectors.EVENT_READ)

        def read_until(end, stop_on_true):
            nonlocal buf, eof
            while not eof:
                wait = None if end is None else end - time.monotonic()
                if (wait is not None and wait <= 0) or not sel.select(wait):
                    return True, False
                if not (chunk := os.read(fd, 65536)):
                    eof = True
                    if buf.strip():
                        on_line(buf.decode("utf-8", "replace"))
                    return False, False
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    if on_line(raw.decode("utf-8", "replace")) and stop_on_true:
                        return False, True
            return False, False

        try:
            timed_out, stopped = read_until(deadline, True)
            if not timed_out and not stopped:
                with suppress(subprocess.TimeoutExpired):
                    rem = None if deadline is None else max(0.0, deadline - time.monotonic())
                    proc.wait(timeout=rem)
                timed_out = proc.poll() is None
        finally:
            if not eof or proc.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                end = time.monotonic() + grace
                read_until(end, False)
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=max(0.0, end - time.monotonic()))
            for _ in range(5):
                if not _kill_tagged(proc.pid, tag, before, signal.SIGKILL):
                    break
            proc.wait()
            proc.stdout.close()
    return proc.returncode, time.monotonic() - start, timed_out


def checkout(repo, ref, dest):
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", repo, str(dest)], check=True)
    git = ["git", "-C", str(dest)]
    rev = subprocess.run(
        [*git, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    target = rev.stdout.strip() if rev.returncode == 0 else f"origin/{ref}"
    subprocess.run([*git, "checkout", "--quiet", "--detach", target], check=True)


def run_trial(arm, template, task, trial, max_dollars, max_seconds):
    with tempfile.TemporaryDirectory(prefix="eval-") as tmp:
        workdir = Path(tmp) / "work"
        checkout(task["repo"], task["ref"], workdir)
        vals = {k: v for k, v in task.items() if k != "check"} | {
            "cwd": str(workdir),
            "max_dollars": f"{max_dollars:.6g}",
            "max_seconds": f"{max_seconds:.6g}",
        }
        py_path = os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), ROOT)))
        env = (
            os.environ | {f"EVAL_{k.upper()}": v for k, v in vals.items()} | {"PYTHONPATH": py_path}
        )
        result, killed = {}, None

        def on_line(line):
            nonlocal result, killed
            if (s := line.strip()).startswith("{"):
                d = json.loads(s)
                if isinstance(d, dict) and "dollars" in d:
                    result = d
                    if float(d["dollars"]) > max_dollars:
                        killed = "dollars"
                        return True
            return False

        cmd = ["sh", "-c", template.format_map({k: shlex.quote(v) for k, v in vals.items()})]
        rc, elapsed, timed_out = exec_stream(
            cmd, max_seconds, on_line, cwd=workdir, env=env, grace=1.5
        )
        dollars = float(result.get("dollars", 0.0))
        killed = "wall" if timed_out else ("dollars" if dollars > max_dollars else killed)
        arm_ok = bool(result.get("ok")) and rc == 0 and killed is None
        check_rc, _, check_to = (
            exec_stream(["sh", "-c", task["check"]], max_seconds, lambda _: False, cwd=workdir)
            if arm_ok
            else (-1, 0.0, False)
        )
        return {
            "arm": arm,
            "command": template,
            "model": result.get("model"),
            "task": task["id"],
            "trial": trial,
            "ok": arm_ok and check_rc == 0 and not check_to,
            "seconds": round(elapsed, 3),
            **{k: int(result.get(k, 0)) for k in TOKENS},
            "dollars": round(dollars, 6),
            "killed": killed,
        }


def run_suite(tasks, arms, k, run_dollars, run_seconds, suite_dollars, suite_seconds):
    start, spent, trials, stopped = time.monotonic(), 0.0, [], None
    for i, task, arm, tpl in (
        (i, t, a, p) for i in range(k) for t in tasks for a, p in arms.items()
    ):
        rem_d, rem_s = suite_dollars - spent, suite_seconds - (time.monotonic() - start)
        if rem_d <= 0 or rem_s <= 0:
            stopped = "suite_dollars" if rem_d <= 0 else "suite_seconds"
            break
        rec = run_trial(arm, tpl, task, i, min(run_dollars, rem_d), min(run_seconds, rem_s))
        spent += rec["dollars"]
        trials.append(rec)
    return {
        "k": k,
        "arms": dict(arms),
        "tasks": [t["id"] for t in tasks],
        "trials": trials,
        "spent_dollars": round(spent, 6),
        "elapsed_seconds": round(time.monotonic() - start, 3),
        "stopped": stopped,
    }
