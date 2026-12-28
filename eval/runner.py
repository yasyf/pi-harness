from collections.abc import Callable
from contextlib import suppress
import json, os, selectors, shlex, signal, subprocess, tempfile, time
from pathlib import Path
from typing import Any

ROOT = str(Path(__file__).resolve().parent.parent)

def exec_stream(
    cmd: list[str], max_seconds: float | None, on_line: Callable[[str], bool],
    cwd: Path | None = None, env: dict[str, str] | None = None, grace: float = 0.5,
) -> tuple[int, float, bool]:
    start = time.monotonic()
    deadline = None if max_seconds is None else start + max_seconds
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    assert proc.stdout is not None
    fd, buf, eof = proc.stdout.fileno(), b"", False
    with selectors.DefaultSelector() as sel:
        sel.register(fd, selectors.EVENT_READ)
        def read_until(end: float | None, stop_on_true: bool) -> tuple[bool, bool]:
            nonlocal buf, eof
            while not eof:
                wait = None if end is None else end - time.monotonic()
                if (wait is not None and wait <= 0) or not sel.select(wait):
                    return True, False
                if not (chunk := os.read(fd, 65536)):
                    eof = True
                    if stop_on_true and buf.strip():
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
                    proc.wait(timeout=None if deadline is None else max(0.0, deadline - time.monotonic()))
                timed_out = proc.poll() is None
        finally:
            if not eof or proc.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                end = time.monotonic() + grace
                read_until(end, False)
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=max(0.0, end - time.monotonic()))
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            proc.stdout.close()
    return proc.returncode, time.monotonic() - start, timed_out

def checkout(repo: str, ref: str, dest: Path) -> None:
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", repo, str(dest)], check=True)
    rev = subprocess.run(["git", "-C", str(dest), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], capture_output=True, text=True)
    subprocess.run(["git", "-C", str(dest), "checkout", "--quiet", "--detach", rev.stdout.strip() if rev.returncode == 0 else f"origin/{ref}"], check=True)

def run_trial(arm: str, template: str, task: dict[str, str], trial: int, max_dollars: float, max_seconds: float) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="eval-") as tmp:
        workdir = Path(tmp) / "work"
        checkout(task["repo"], task["ref"], workdir)
        vals = {k: v for k, v in task.items() if k != "check"} | {"cwd": str(workdir), "max_dollars": f"{max_dollars:.6g}", "max_seconds": f"{max_seconds:.6g}"}
        py_path = f"{os.environ['PYTHONPATH']}{os.pathsep}{ROOT}" if os.environ.get("PYTHONPATH") else ROOT
        env = os.environ | {f"EVAL_{k.upper()}": v for k, v in vals.items()} | {"EVAL_CALLER_CWD": os.getcwd(), "PYTHONPATH": py_path}
        result, killed = {}, None
        def on_line(line: str) -> bool:
            nonlocal result, killed
            if (s := line.strip()).startswith("{") and isinstance(data := json.loads(s), dict) and "dollars" in data:
                result = data
                if float(data["dollars"]) > max_dollars:
                    killed = "dollars"
                    return True
            return False
        cmd = ["sh", "-c", template.format_map({k: shlex.quote(v) for k, v in vals.items()})]
        rc, elapsed, timed_out = exec_stream(cmd, max_seconds, on_line, cwd=workdir, env=env, grace=0.8)
        dollars = float(result.get("dollars", 0.0))
        killed = "wall" if timed_out else ("dollars" if dollars > max_dollars else killed)
        arm_ok = bool(result.get("ok")) and rc == 0 and killed is None
        check_rc, _, check_to = exec_stream(["sh", "-c", task["check"]], max_seconds, lambda _: False, cwd=workdir) if arm_ok else (-1, 0.0, False)
        return {
            "arm": arm, "task": task["id"], "trial": trial, "ok": arm_ok and check_rc == 0 and not check_to, "seconds": round(elapsed, 3),
            **{k: int(result.get(k, 0)) for k in ("input_tokens", "output_tokens", "cache_read_tokens")}, "dollars": round(dollars, 6), "killed": killed,
        }

def run_suite(tasks: list[dict[str, str]], arms: dict[str, str], k: int, run_dollars: float, run_seconds: float, suite_dollars: float, suite_seconds: float) -> dict[str, Any]:
    start, spent, trials, stopped = time.monotonic(), 0.0, [], None
    for i, task, arm, tpl in ((i, t, a, p) for i in range(k) for t in tasks for a, p in arms.items()):
        rem_d, rem_s = suite_dollars - spent, suite_seconds - (time.monotonic() - start)
        if rem_d <= 0 or rem_s <= 0:
            stopped = "suite_dollars" if rem_d <= 0 else "suite_seconds"
            break
        rec = run_trial(arm, tpl, task, i, min(run_dollars, rem_d), min(run_seconds, rem_s))
        spent += rec["dollars"]
        trials.append(rec)
    return {"k": k, "arms": list(arms), "tasks": [t["id"] for t in tasks], "trials": trials, "spent_dollars": round(spent, 6), "elapsed_seconds": round(time.monotonic() - start, 3), "stopped": stopped}
