import argparse
import json
import os
from pathlib import Path
import shlex
import signal
import tempfile
import time

from eval.runner import exec_stream

SNAKE = ("input_tokens", "cache_creation_input_tokens", "output_tokens", "cache_read_input_tokens")
CAMEL = ("inputTokens", "cacheCreationInputTokens", "outputTokens", "cacheReadInputTokens")
PI_FLAGS = ("--mode", "json", "--no-session")
CLAUDE_FLAGS = shlex.split(
    "-p --output-format stream-json --verbose --no-session-persistence"
    ' --permission-mode bypassPermissions --safe-mode --setting-sources ""'
    " --strict-mcp-config --mcp-config '{\"mcpServers\":{}}' --disable-slash-commands"
)


def _exec_arm(cmd, max_seconds, on_line, env=None):
    def on_term(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit(143)

    start, prev = time.monotonic(), signal.signal(signal.SIGTERM, on_term)
    try:
        return exec_stream(cmd, max_seconds, on_line, env=env, grace=0.2)
    except SystemExit:
        return -signal.SIGTERM, time.monotonic() - start, True
    finally:
        signal.signal(signal.SIGTERM, prev)


def _pi_usage(ev):
    t = ev.get("type")
    if t in ("message_end", "message"):
        m = ev.get("message") or {}
        return m.get("usage") if m.get("role") in ("assistant", "toolResult") else None
    if t == "compaction_end":
        return (ev.get("result") or {}).get("usage")
    if t == "entry_appended":
        return _pi_usage(ev.get("entry") or {})
    return ev.get("usage") if t in ("usage", "compaction", "branch_summary") else None


def parse_pi_jsonl(lines):
    totals = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "dollars": 0.0}
    stop = model = None
    for ev in (json.loads(s) for line in lines if (s := line.strip()).startswith("{")):
        if (
            ev.get("type") in ("message_end", "message")
            and (m := ev.get("message") or {}).get("role") == "assistant"
        ):
            stop = m.get("stopReason")
            model = m.get("responseModel") or m.get("model") or model
        if u := _pi_usage(ev):
            totals["input_tokens"] += int(u.get("input", 0)) + int(u.get("cacheWrite", 0))
            totals["output_tokens"] += int(u.get("output", 0))
            totals["cache_read_tokens"] += int(u.get("cacheRead", 0))
            totals["dollars"] += float((u.get("cost") or {}).get("total", 0.0))
    return totals, stop, model


def parse_claude_jsonl(lines):
    seen, res, model = {}, None, None
    for ev in (json.loads(s) for line in lines if (s := line.strip()).startswith("{")):
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            model = ev.get("model") or model
        elif t == "assistant" and (msg := ev.get("message")):
            seen[msg.get("id") or str(len(seen))] = msg.get("usage") or {}
            model = msg.get("model") or model
        elif t == "result":
            res = ev
            model = model or next(iter(ev.get("modelUsage") or ()), None)
    rows, (ki, kw, ko, kr) = (
        (list(res["modelUsage"].values()), CAMEL)
        if res and res.get("modelUsage")
        else ([res.get("usage") or {}] if res else list(seen.values()), SNAKE)
    )
    totals = {
        "input_tokens": sum(int(u.get(ki, 0)) + int(u.get(kw, 0)) for u in rows),
        "output_tokens": sum(int(u.get(ko, 0)) for u in rows),
        "cache_read_tokens": sum(int(u.get(kr, 0)) for u in rows),
        "dollars": float(res.get("total_cost_usd", 0.0)) if res else 0.0,
    }
    ok = res is not None and res.get("subtype") == "success" and not res.get("is_error")
    return totals, ok, model


def _finish(ok, elapsed, totals, max_dollars, model):
    dollars = float(totals["dollars"])
    return {
        "ok": ok and (max_dollars is None or dollars <= max_dollars),
        "seconds": round(elapsed, 3),
        **{k: int(totals[k]) for k in ("input_tokens", "output_tokens", "cache_read_tokens")},
        "dollars": round(dollars, 6),
        "model": model,
    }


def _copy_secret(src, dst):
    if src.is_file():
        dst.write_bytes(src.read_bytes())
        os.chmod(dst, 0o600)


def run_pi(prompt, profile, max_dollars, max_seconds, extra):
    with tempfile.TemporaryDirectory(prefix="eval-pi-") as tmp:
        agent_dir = Path(tmp)
        p = Path(profile) if profile else None
        raw = (p / "settings.json" if p.is_dir() else p).read_bytes() if p else b"{}"
        (agent_dir / "settings.json").write_bytes(raw)
        src = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent")
        _copy_secret(src / "auth.json", agent_dir / "auth.json")
        lines, dollars = [], 0.0

        def on_line(line):
            nonlocal dollars
            lines.append(line)
            if (s := line.strip()).startswith("{") and (u := _pi_usage(json.loads(s))):
                dollars += float((u.get("cost") or {}).get("total", 0.0))
            return max_dollars is not None and dollars > max_dollars

        cmd = ["pi", "--agent-dir", str(agent_dir), *PI_FLAGS, *extra, "-p", "--", prompt]
        rc, elapsed, timed_out = _exec_arm(cmd, max_seconds, on_line)
    totals, stop, model = parse_pi_jsonl(lines)
    ok = rc == 0 and not timed_out and stop not in (None, "error", "aborted")
    return _finish(ok, elapsed, totals, max_dollars, model)


def run_claude(prompt, max_dollars, max_seconds, extra):
    with tempfile.TemporaryDirectory(prefix="eval-claude-") as tmp:
        cfg_dir = Path(tmp)
        src = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        _copy_secret(src / ".credentials.json", cfg_dir / ".credentials.json")
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        env["CLAUDE_CONFIG_DIR"] = str(cfg_dir)
        budget = ["--max-budget-usd", f"{max_dollars:.6g}"] if max_dollars is not None else []
        cmd = ["claude", *CLAUDE_FLAGS, *budget, *extra, "--", prompt]
        lines = []

        def on_line(line):
            lines.append(line)
            return (
                (s := line.strip()).startswith("{")
                and (ev := json.loads(s)).get("type") == "result"
                and max_dollars is not None
                and float(ev.get("total_cost_usd", 0.0)) > max_dollars
            )

        rc, elapsed, timed_out = _exec_arm(cmd, max_seconds, on_line, env=env)
    totals, ok, model = parse_claude_jsonl(lines)
    return _finish(rc == 0 and not timed_out and ok, elapsed, totals, max_dollars, model)


def main(argv=None):
    p = argparse.ArgumentParser(prog="eval.arms")
    p.add_argument("kind", choices=["pi", "claude"])
    p.add_argument("--profile")
    p.add_argument(
        "--prompt", default=os.environ.get("EVAL_PROMPT"), required="EVAL_PROMPT" not in os.environ
    )
    p.add_argument(
        "--max-dollars",
        type=float,
        default=float(d) if (d := os.environ.get("EVAL_MAX_DOLLARS")) else None,
    )
    p.add_argument("--max-seconds", type=float)
    a, extra = p.parse_known_args(argv)
    extra = extra[1:] if extra and extra[0] == "--" else extra
    out = (
        run_pi(a.prompt, a.profile, a.max_dollars, a.max_seconds, extra)
        if a.kind == "pi"
        else run_claude(a.prompt, a.max_dollars, a.max_seconds, extra)
    )
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
