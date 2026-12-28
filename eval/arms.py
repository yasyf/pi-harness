import argparse, json, os, signal, tempfile, time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from eval.runner import exec_stream

SNAKE = ("input_tokens", "cache_creation_input_tokens", "output_tokens", "cache_read_input_tokens")
CAMEL = ("inputTokens", "cacheCreationInputTokens", "outputTokens", "cacheReadInputTokens")

def _exec_arm(cmd: list[str], max_seconds: float | None, on_line: Any, env: dict[str, str] | None = None) -> tuple[int, float, bool]:
    def on_term(*_: Any) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit(143)
    start, prev = time.monotonic(), signal.signal(signal.SIGTERM, on_term)
    try:
        return exec_stream(cmd, max_seconds, on_line, env=env, grace=0.2)
    except SystemExit:
        return -signal.SIGTERM, time.monotonic() - start, True
    finally:
        signal.signal(signal.SIGTERM, prev)

def _pi_usage(ev: dict[str, Any]) -> dict[str, Any] | None:
    t = ev.get("type")
    if t in ("message_end", "message"):
        m = ev.get("message") or {}
        return m.get("usage") if m.get("role") in ("assistant", "toolResult") else None
    if t == "compaction_end":
        return (ev.get("result") or {}).get("usage")
    return _pi_usage(ev.get("entry") or {}) if t == "entry_appended" else (ev.get("usage") if t in ("usage", "compaction", "branch_summary") else None)

def parse_pi_jsonl(lines: Iterable[str]) -> tuple[dict[str, Any], str | None]:
    totals: dict[str, Any] = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "dollars": 0.0}
    stop: str | None = None
    for ev in (json.loads(s) for line in lines if (s := line.strip()).startswith("{")):
        if ev.get("type") in ("message_end", "message") and (ev.get("message") or {}).get("role") == "assistant":
            stop = ev["message"].get("stopReason")
        if u := _pi_usage(ev):
            totals["input_tokens"] += int(u.get("input", 0)) + int(u.get("cacheWrite", 0))
            totals["output_tokens"] += int(u.get("output", 0))
            totals["cache_read_tokens"] += int(u.get("cacheRead", 0))
            totals["dollars"] += float((u.get("cost") or {}).get("total", 0.0))
    return totals, stop

def parse_claude_jsonl(lines: Iterable[str]) -> tuple[dict[str, Any], bool]:
    seen, res = {}, None
    for ev in (json.loads(s) for line in lines if (s := line.strip()).startswith("{")):
        if ev.get("type") == "assistant" and (msg := ev.get("message")):
            seen[msg.get("id") or str(len(seen))] = msg.get("usage") or {}
        elif ev.get("type") == "result":
            res = ev
    rows, (ki, kw, ko, kr) = (list(res["modelUsage"].values()), CAMEL) if res and res.get("modelUsage") else ([res.get("usage") or {}] if res else list(seen.values()), SNAKE)
    totals = {"input_tokens": sum(int(u.get(ki, 0)) + int(u.get(kw, 0)) for u in rows), "output_tokens": sum(int(u.get(ko, 0)) for u in rows), "cache_read_tokens": sum(int(u.get(kr, 0)) for u in rows), "dollars": float(res.get("total_cost_usd", 0.0)) if res else 0.0}
    return totals, res is not None and res.get("subtype") == "success" and not res.get("is_error")

def _finish(ok: bool, elapsed: float, totals: dict[str, Any], max_dollars: float | None) -> dict[str, Any]:
    dollars = float(totals["dollars"])
    return {"ok": ok and (max_dollars is None or dollars <= max_dollars), "seconds": round(elapsed, 3), **{k: int(totals[k]) for k in ("input_tokens", "output_tokens", "cache_read_tokens")}, "dollars": round(dollars, 6)}

def run_pi(prompt: str, profile: str | None, max_dollars: float | None, max_seconds: float | None, extra: list[str]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="eval-pi-") as tmp:
        agent_dir = Path(tmp)
        p = (Path(profile) if Path(profile).is_absolute() else Path(os.environ.get("EVAL_CALLER_CWD", ".")) / profile) if profile else None
        (agent_dir / "settings.json").write_bytes((p / "settings.json" if p.is_dir() else p).read_bytes()) if p else (agent_dir / "settings.json").write_text("{}")
        if (auth := Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent") / "auth.json").is_file():
            (agent_dir / "auth.json").write_bytes(auth.read_bytes())
            os.chmod(agent_dir / "auth.json", 0o600)
        lines, dollars = [], 0.0
        def on_line(line: str) -> bool:
            nonlocal dollars
            lines.append(line)
            if (s := line.strip()).startswith("{") and (u := _pi_usage(json.loads(s))):
                dollars += float((u.get("cost") or {}).get("total", 0.0))
            return max_dollars is not None and dollars > max_dollars
        rc, elapsed, timed_out = _exec_arm(["pi", "--agent-dir", str(agent_dir), "--mode", "json", "--no-session", *extra, "-p", "--", prompt], max_seconds, on_line)
    totals, stop = parse_pi_jsonl(lines)
    return _finish(rc == 0 and not timed_out and stop not in (None, "error", "aborted"), elapsed, totals, max_dollars)

def run_claude(prompt: str, max_dollars: float | None, max_seconds: float | None, extra: list[str]) -> dict[str, Any]:
    cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence", "--permission-mode", "bypassPermissions", *(["--max-budget-usd", f"{max_dollars:.6g}"] if max_dollars is not None else []), *extra, "--", prompt]
    lines: list[str] = []
    def on_line(line: str) -> bool:
        lines.append(line)
        return (s := line.strip()).startswith("{") and (ev := json.loads(s)).get("type") == "result" and max_dollars is not None and float(ev.get("total_cost_usd", 0.0)) > max_dollars
    rc, elapsed, timed_out = _exec_arm(cmd, max_seconds, on_line, env={k: v for k, v in os.environ.items() if k != "CLAUDECODE"})
    totals, ok = parse_claude_jsonl(lines)
    return _finish(rc == 0 and not timed_out and ok, elapsed, totals, max_dollars)

def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="eval.arms")
    p.add_argument("kind", choices=["pi", "claude"])
    p.add_argument("--profile")
    p.add_argument("--prompt", default=os.environ.get("EVAL_PROMPT"), required="EVAL_PROMPT" not in os.environ)
    p.add_argument("--max-dollars", type=float, default=float(d) if (d := os.environ.get("EVAL_MAX_DOLLARS")) else None)
    p.add_argument("--max-seconds", type=float)
    args, extra = p.parse_known_args(argv)
    extra = extra[1:] if extra and extra[0] == "--" else extra
    out = run_pi(args.prompt, args.profile, args.max_dollars, args.max_seconds, extra) if args.kind == "pi" else run_claude(args.prompt, args.max_dollars, args.max_seconds, extra)
    print(json.dumps(out), flush=True)

if __name__ == "__main__":
    main()
