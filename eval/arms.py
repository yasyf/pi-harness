import argparse
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time

from eval.runner import exec_stream

SNAKE = ("input_tokens", "cache_creation_input_tokens", "output_tokens", "cache_read_input_tokens")
CAMEL = ("inputTokens", "cacheCreationInputTokens", "outputTokens", "cacheReadInputTokens")
PI_FLAGS = ("--mode", "json", "--no-session")
CLAUDE_FLAGS = (
    "-p --output-format stream-json --verbose --no-session-persistence"
    " --permission-mode bypassPermissions --setting-sources project"
).split()
RATES = {
    "claude-fable-5-2": (8, 10, 40, 0.2),
    "claude-fable-5-1": (10, 12.5, 50, 0.25),
    "claude-fable": (10, 12.5, 50, 1),
    "claude-opus-5-": (4, 5, 20, 0.2),
    "claude-opus": (5, 6.25, 25, 0.5),
    "claude-sonnet-5-": (2, 2.5, 10, 0.1),
    "claude-sonnet-5": (2, 2.5, 10, 0.2),
    "claude-sonnet": (3, 3.75, 15, 0.3),
    "claude-haiku-5-5": (0.1, 0.125, 0.5, 0.01),
    "claude-haiku": (1, 1.25, 5, 0.1),
}


def _exec_arm(cmd, max_seconds, on_line, **kw):
    def on_term(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit(143)

    start, prev = time.monotonic(), signal.signal(signal.SIGTERM, on_term)
    try:
        rc, elapsed, timed_out, _ = exec_stream(
            cmd, max_seconds, on_line, on_err=sys.stderr.write, **kw
        )
        return rc, elapsed, timed_out
    except SystemExit:
        return -signal.SIGTERM, time.monotonic() - start, True
    finally:
        sys.stderr.flush()
        signal.signal(signal.SIGTERM, prev)


def _pi_usage(ev):
    t = ev.get("type")
    if t == "message_end":
        m = ev.get("message") or {}
        return m.get("usage") if m.get("role") in ("assistant", "toolResult") else None
    return (ev.get("result") or {}).get("usage") if t == "compaction_end" else None


def parse_pi_jsonl(lines):
    totals = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "dollars": 0.0}
    stop = model = None
    for ev in (json.loads(s) for line in lines if (s := line.strip()).startswith("{")):
        if (
            ev.get("type") == "message_end"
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


def _price(model, u):
    rate = next((r for p, r in RATES.items() if model and model.startswith(p)), None)
    return 0.0 if rate is None else sum(int(u.get(k, 0)) * c for k, c in zip(SNAKE, rate)) / 1e6


def parse_claude_jsonl(lines):
    seen, res, model = {}, None, None
    for ev in (json.loads(s) for line in lines if (s := line.strip()).startswith("{")):
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            model = ev.get("model") or model
        elif t == "assistant" and (msg := ev.get("message")):
            m = msg.get("model") or model
            model = model or msg.get("model")
            seen[msg.get("id") or str(len(seen))] = (m, msg.get("usage") or {})
        elif t == "result":
            res = ev
            model = model or next(iter(ev.get("modelUsage") or ()), None)
    rows, (ki, kw, ko, kr) = (
        (list(res["modelUsage"].values()), CAMEL)
        if res and res.get("modelUsage")
        else ([res.get("usage") or {}] if res else [u for _, u in seen.values()], SNAKE)
    )
    dollars = (
        float(res.get("total_cost_usd", 0.0))
        if res
        else sum(_price(m, u) for m, u in seen.values())
    )
    totals = {
        "input_tokens": sum(int(u.get(ki, 0)) + int(u.get(kw, 0)) for u in rows),
        "output_tokens": sum(int(u.get(ko, 0)) for u in rows),
        "cache_read_tokens": sum(int(u.get(kr, 0)) for u in rows),
        "dollars": dollars,
    }
    ok = res is not None and res.get("subtype") == "success" and not res.get("is_error")
    killed = "dollars" if res and res.get("subtype") == "error_max_budget_usd" else None
    return totals, ok, model, killed


def _finish(ok, elapsed, totals, max_dollars, model, killed=None):
    dollars = float(totals["dollars"])
    if killed is None and max_dollars is not None and dollars > max_dollars:
        killed = "dollars"
    out = {
        "ok": ok and killed is None,
        "seconds": round(elapsed, 3),
        **{k: int(totals[k]) for k in ("input_tokens", "output_tokens", "cache_read_tokens")},
        "dollars": round(dollars, 6),
        "model": model,
    }
    return out | ({"killed": killed} if killed else {})


def _copy_secret(src, dst):
    if src.is_file():
        dst.write_bytes(src.read_bytes())
        os.chmod(dst, 0o600)


def run_pi(prompt, model, profile, max_dollars, max_seconds, extra):
    with tempfile.TemporaryDirectory(prefix="eval-pi-") as tmp:
        p = Path(profile) if profile else None
        raw = (p / "settings.json" if p.is_dir() else p).read_bytes() if p else b"{}"
        (Path(tmp) / "settings.json").write_bytes(raw)
        src = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent")
        _copy_secret(src / "auth.json", Path(tmp) / "auth.json")
        lines, dollars = [], 0.0

        def on_line(line):
            nonlocal dollars
            lines.append(line)
            if (s := line.strip()).startswith("{") and (u := _pi_usage(json.loads(s))):
                dollars += float((u.get("cost") or {}).get("total", 0.0))
            return max_dollars is not None and dollars > max_dollars

        cmd = ["pi", "--agent-dir", tmp, "--model", model, *PI_FLAGS, *extra, "-p", "--", prompt]
        rc, elapsed, timed_out = _exec_arm(cmd, max_seconds, on_line, grace=0.2)
    totals, stop, parsed_model = parse_pi_jsonl(lines)
    ok = rc == 0 and not timed_out and stop not in (None, "error", "aborted")
    killed = "wall" if timed_out else None
    return _finish(ok, elapsed, totals, max_dollars, parsed_model or model, killed)


def run_claude(prompt, model, max_dollars, max_seconds, extra):
    with tempfile.TemporaryDirectory(prefix="eval-claude-") as tmp:
        src = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        _copy_secret(src / ".credentials.json", Path(tmp) / ".credentials.json")
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        env["CLAUDE_CONFIG_DIR"] = tmp
        budget = ["--max-budget-usd", f"{max_dollars:.6g}"] if max_dollars is not None else []
        cmd = ["claude", "--model", model, *CLAUDE_FLAGS, *budget, *extra, "--", prompt]
        lines = []
        rc, elapsed, timed_out = _exec_arm(
            cmd, max_seconds, lines.append, env=env, grace=0.8, stop_sig=signal.SIGINT
        )
    totals, ok, parsed_model, killed = parse_claude_jsonl(lines)
    killed = "wall" if timed_out else killed
    return _finish(
        rc == 0 and not timed_out and ok,
        elapsed,
        totals,
        max_dollars,
        parsed_model or model,
        killed,
    )


def main(argv=None):
    p = argparse.ArgumentParser(prog="eval.arms")
    p.add_argument("kind", choices=["pi", "claude"])
    for name in ("model", "prompt"):
        key = f"EVAL_{name.upper()}"
        p.add_argument(f"--{name}", default=os.environ.get(key), required=key not in os.environ)
    p.add_argument("--profile")
    p.add_argument(
        "--max-dollars",
        type=float,
        default=float(d) if (d := os.environ.get("EVAL_MAX_DOLLARS")) else None,
    )
    p.add_argument("--max-seconds", type=float)
    a, extra = p.parse_known_args(argv)
    extra = extra[1:] if extra and extra[0] == "--" else extra
    out = (
        run_pi(a.prompt, a.model, a.profile, a.max_dollars, a.max_seconds, extra)
        if a.kind == "pi"
        else run_claude(a.prompt, a.model, a.max_dollars, a.max_seconds, extra)
    )
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
