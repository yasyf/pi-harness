import json
import os
from pathlib import Path
import sys

import pytest

from eval.arms import parse_claude_jsonl, parse_pi_jsonl, run_claude, run_pi


def test_parse_pi_json_mode_and_no_double_count() -> None:
    events = [
        "non-json noise",
        json.dumps({"type": "message_update", "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}}}),
        json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse", "usage": {"input": 100, "cacheWrite": 25, "output": 40, "cacheRead": 500, "cost": {"total": 0.01}}}}),
        json.dumps({"type": "message_end", "message": {"role": "toolResult", "usage": {"input": 10, "cacheWrite": 0, "output": 5, "cacheRead": 0, "cost": {"total": 0.002}}}}),
        json.dumps({"type": "turn_end", "message": {"role": "assistant", "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}}}}),
        json.dumps({"type": "compaction_end", "result": {"usage": {"input": 50, "cacheWrite": 10, "output": 20, "cacheRead": 100, "cost": {"total": 0.005}}}}),
        json.dumps({"type": "entry_appended", "entry": {"type": "usage", "usage": {"input": 30, "cacheWrite": 5, "output": 15, "cacheRead": 20, "cost": {"total": 0.003}}}}),
        json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop", "usage": {"input": 200, "cacheWrite": 0, "output": 60, "cacheRead": 800, "cost": {"total": 0.02}}}}),
        json.dumps({"type": "agent_end", "messages": [{"role": "assistant", "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}}}]}),
    ]
    totals, stop = parse_pi_jsonl(events)
    assert stop == "stop"
    assert totals["input_tokens"] == 430
    assert totals["output_tokens"] == 140
    assert totals["cache_read_tokens"] == 1420
    assert totals["dollars"] == pytest.approx(0.04)


def test_parse_pi_session_jsonl_and_error_stop() -> None:
    events = [
        json.dumps({"type": "session", "id": "s1"}),
        json.dumps({"type": "message", "message": {"role": "user", "content": "hi"}}),
        json.dumps({"type": "message", "message": {"role": "assistant", "stopReason": "error", "usage": {"input": 100, "cacheWrite": 20, "output": 10, "cacheRead": 50, "cost": {"total": 0.01}}}}),
        json.dumps({"type": "compaction", "usage": {"input": 40, "output": 15, "cacheRead": 10, "cost": {"total": 0.004}}}),
        json.dumps({"type": "branch_summary", "usage": {"input": 30, "output": 5, "cacheRead": 0, "cost": {"total": 0.002}}}),
        json.dumps({"type": "usage", "usage": {"input": 10, "output": 2, "cacheRead": 5, "cost": {"total": 0.001}}}),
    ]
    totals, stop = parse_pi_jsonl(events)
    assert stop == "error"
    assert totals["input_tokens"] == 200
    assert totals["output_tokens"] == 32
    assert totals["cache_read_tokens"] == 65
    assert totals["dollars"] == pytest.approx(0.017)


def test_parse_claude_dedup_and_model_usage() -> None:
    events = [
        json.dumps({"type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 10, "output_tokens": 5}}}),
        json.dumps({"type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 10, "output_tokens": 15}}}),
        json.dumps({
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "total_cost_usd": 0.042,
            "modelUsage": {
                "model-a": {"inputTokens": 100, "cacheCreationInputTokens": 20, "outputTokens": 30, "cacheReadInputTokens": 400},
                "model-b": {"inputTokens": 50, "cacheCreationInputTokens": 5, "outputTokens": 10, "cacheReadInputTokens": 100},
            },
        }),
    ]
    totals, ok = parse_claude_jsonl(events)
    assert ok is True
    assert totals == {"input_tokens": 175, "output_tokens": 40, "cache_read_tokens": 500, "dollars": pytest.approx(0.042)}


def test_parse_claude_partial_fallback_and_budget_error() -> None:
    partial = [
        json.dumps({"type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 10, "cache_creation_input_tokens": 5, "output_tokens": 4, "cache_read_input_tokens": 100}}}),
        json.dumps({"type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": 10, "cache_creation_input_tokens": 5, "output_tokens": 12, "cache_read_input_tokens": 100}}}),
        json.dumps({"type": "assistant", "message": {"id": "m2", "usage": {"input_tokens": 20, "cache_creation_input_tokens": 0, "output_tokens": 8, "cache_read_input_tokens": 50}}}),
    ]
    totals, ok = parse_claude_jsonl(partial)
    assert ok is False
    assert totals == {"input_tokens": 35, "output_tokens": 20, "cache_read_tokens": 150, "dollars": 0.0}

    over = [
        json.dumps({
            "type": "result",
            "subtype": "error_max_budget_usd",
            "is_error": False,
            "total_cost_usd": 0.12,
            "usage": {"input_tokens": 80, "cache_creation_input_tokens": 20, "output_tokens": 25, "cache_read_input_tokens": 300},
        }),
    ]
    totals2, ok2 = parse_claude_jsonl(over)
    assert ok2 is False
    assert totals2 == {"input_tokens": 100, "output_tokens": 25, "cache_read_tokens": 300, "dollars": pytest.approx(0.12)}


def test_run_pi_live_dollar_kill_and_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    src_agent = tmp_path / "src_agent"
    src_agent.mkdir()
    (src_agent / "auth.json").write_text('{"k":"v"}')
    profile = tmp_path / "profile.json"
    profile.write_text('{"marker": true}')
    fake_pi = bin_dir / "pi"
    fake_pi.write_text(
        f"#!{sys.executable}\n"
        "import json, signal, sys\n"
        "from pathlib import Path\n"
        "agent_dir = Path(sys.argv[sys.argv.index('--agent-dir') + 1])\n"
        "assert json.loads((agent_dir / 'settings.json').read_text()) == {'marker': True}\n"
        "auth = agent_dir / 'auth.json'\n"
        "assert auth.is_file() and not auth.is_symlink() and auth.read_text() == '{\"k\":\"v\"}'\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'toolUse', 'usage': {'input': 10, 'output': 5, 'cacheRead': 0, 'cost': {'total': 0.03}}}}), flush=True)\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'stopReason': 'toolUse', 'usage': {'input': 20, 'output': 5, 'cacheRead': 0, 'cost': {'total': 0.04}}}}), flush=True)\n"
        "signal.pause()\n"
    )
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(src_agent))
    res = run_pi("do work", str(profile), max_dollars=0.05, max_seconds=10.0, extra=["--offline"])
    assert res["ok"] is False
    assert res["dollars"] == pytest.approx(0.07)
    assert res["input_tokens"] == 30
    assert res["seconds"] < 5.0
    assert (src_agent / "auth.json").read_text() == '{"k":"v"}'


def test_run_claude_strips_claudecode_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "assert 'CLAUDECODE' not in os.environ\n"
        "assert '--max-budget-usd' in sys.argv and sys.argv[sys.argv.index('--max-budget-usd') + 1] == '0.25'\n"
        "assert sys.argv[-2:] == ['--', 'hello']\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'total_cost_usd': 0.015, 'modelUsage': {'m': {'inputTokens': 40, 'cacheCreationInputTokens': 10, 'outputTokens': 12, 'cacheReadInputTokens': 200}}}), flush=True)\n"
    )
    fake_claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDECODE", "1")
    res = run_claude("hello", max_dollars=0.25, max_seconds=10.0, extra=["--model", "haiku"])
    assert res["ok"] is True
    assert res["input_tokens"] == 50
    assert res["output_tokens"] == 12
    assert res["cache_read_tokens"] == 200
    assert res["dollars"] == pytest.approx(0.015)
