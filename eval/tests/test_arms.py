import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import pytest

from eval.arms import parse_claude_jsonl, parse_pi_jsonl, run_claude, run_pi


def test_parse_pi_json_mode_and_no_double_count() -> None:
    events = [
        "non-json noise",
        json.dumps(
            {
                "type": "message_update",
                "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}},
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "model": "claude-opus-5-5",
                    "stopReason": "toolUse",
                    "usage": {
                        "input": 100,
                        "cacheWrite": 25,
                        "output": 40,
                        "cacheRead": 500,
                        "cost": {"total": 0.01},
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "toolResult",
                    "usage": {
                        "input": 10,
                        "cacheWrite": 0,
                        "output": 5,
                        "cacheRead": 0,
                        "cost": {"total": 0.002},
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "turn_end",
                "message": {
                    "role": "assistant",
                    "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}},
                },
            }
        ),
        json.dumps(
            {
                "type": "compaction_end",
                "result": {
                    "usage": {
                        "input": 50,
                        "cacheWrite": 10,
                        "output": 20,
                        "cacheRead": 100,
                        "cost": {"total": 0.005},
                    }
                },
            }
        ),
        json.dumps(
            {
                "type": "entry_appended",
                "entry": {
                    "type": "usage",
                    "usage": {
                        "input": 30,
                        "cacheWrite": 5,
                        "output": 15,
                        "cacheRead": 20,
                        "cost": {"total": 0.003},
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "model": "claude-opus-5-5",
                    "responseModel": "claude-opus-5-5-20260101",
                    "stopReason": "stop",
                    "usage": {
                        "input": 200,
                        "cacheWrite": 0,
                        "output": 60,
                        "cacheRead": 800,
                        "cost": {"total": 0.02},
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "agent_end",
                "messages": [
                    {
                        "role": "assistant",
                        "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}},
                    }
                ],
            }
        ),
    ]
    totals, stop, model = parse_pi_jsonl(events)
    assert stop == "stop"
    assert model == "claude-opus-5-5-20260101"
    assert totals["input_tokens"] == 430
    assert totals["output_tokens"] == 140
    assert totals["cache_read_tokens"] == 1420
    assert totals["dollars"] == pytest.approx(0.04)


def test_parse_pi_session_jsonl_and_error_stop() -> None:
    events = [
        json.dumps({"type": "session", "id": "s1"}),
        json.dumps({"type": "message", "message": {"role": "user", "content": "hi"}}),
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "model": "pi-model-1",
                    "stopReason": "error",
                    "usage": {
                        "input": 100,
                        "cacheWrite": 20,
                        "output": 10,
                        "cacheRead": 50,
                        "cost": {"total": 0.01},
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "compaction",
                "usage": {"input": 40, "output": 15, "cacheRead": 10, "cost": {"total": 0.004}},
            }
        ),
        json.dumps(
            {
                "type": "branch_summary",
                "usage": {"input": 30, "output": 5, "cacheRead": 0, "cost": {"total": 0.002}},
            }
        ),
        json.dumps(
            {
                "type": "usage",
                "usage": {"input": 10, "output": 2, "cacheRead": 5, "cost": {"total": 0.001}},
            }
        ),
    ]
    totals, stop, model = parse_pi_jsonl(events)
    assert stop == "error"
    assert model == "pi-model-1"
    assert totals["input_tokens"] == 200
    assert totals["output_tokens"] == 32
    assert totals["cache_read_tokens"] == 65
    assert totals["dollars"] == pytest.approx(0.017)


def test_parse_claude_dedup_and_model_usage() -> None:
    events = [
        json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-6"}),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-opus-5-6",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            }
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-opus-5-6",
                    "usage": {"input_tokens": 10, "output_tokens": 15},
                },
            }
        ),
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "total_cost_usd": 0.042,
                "modelUsage": {
                    "model-a": {
                        "inputTokens": 100,
                        "cacheCreationInputTokens": 20,
                        "outputTokens": 30,
                        "cacheReadInputTokens": 400,
                    },
                    "model-b": {
                        "inputTokens": 50,
                        "cacheCreationInputTokens": 5,
                        "outputTokens": 10,
                        "cacheReadInputTokens": 100,
                    },
                },
            }
        ),
    ]
    totals, ok, model = parse_claude_jsonl(events)
    assert ok is True
    assert model == "claude-opus-5-6"
    assert totals == {
        "input_tokens": 175,
        "output_tokens": 40,
        "cache_read_tokens": 500,
        "dollars": pytest.approx(0.042),
    }


def test_parse_claude_partial_fallback_and_budget_error() -> None:
    partial = [
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-sonnet",
                    "usage": {
                        "input_tokens": 10,
                        "cache_creation_input_tokens": 5,
                        "output_tokens": 4,
                        "cache_read_input_tokens": 100,
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-sonnet",
                    "usage": {
                        "input_tokens": 10,
                        "cache_creation_input_tokens": 5,
                        "output_tokens": 12,
                        "cache_read_input_tokens": 100,
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m2",
                    "model": "claude-sonnet",
                    "usage": {
                        "input_tokens": 20,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 8,
                        "cache_read_input_tokens": 50,
                    },
                },
            }
        ),
    ]
    totals, ok, model = parse_claude_jsonl(partial)
    assert ok is False
    assert model == "claude-sonnet"
    assert totals == {
        "input_tokens": 35,
        "output_tokens": 20,
        "cache_read_tokens": 150,
        "dollars": 0.0,
    }

    over = [
        json.dumps(
            {
                "type": "result",
                "subtype": "error_max_budget_usd",
                "is_error": False,
                "total_cost_usd": 0.12,
                "usage": {
                    "input_tokens": 80,
                    "cache_creation_input_tokens": 20,
                    "output_tokens": 25,
                    "cache_read_input_tokens": 300,
                },
            }
        ),
    ]
    totals2, ok2, model2 = parse_claude_jsonl(over)
    assert ok2 is False
    assert model2 is None
    assert totals2 == {
        "input_tokens": 100,
        "output_tokens": 25,
        "cache_read_tokens": 300,
        "dollars": pytest.approx(0.12),
    }


def test_run_pi_live_dollar_kill_and_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        'assert auth.is_file() and not auth.is_symlink() and auth.read_text() == \'{"k":"v"}\'\n'
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'm-pi', 'stopReason': 'toolUse', 'usage': {'input': 10, 'output': 5, 'cacheRead': 0, 'cost': {'total': 0.03}}}}), flush=True)\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'm-pi', 'stopReason': 'toolUse', 'usage': {'input': 20, 'output': 5, 'cacheRead': 0, 'cost': {'total': 0.04}}}}), flush=True)\n"
        "signal.pause()\n"
    )
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(src_agent))
    res = run_pi("do work", str(profile), max_dollars=0.05, max_seconds=10.0, extra=["--offline"])
    assert res["ok"] is False
    assert res["model"] == "m-pi"
    assert res["dollars"] == pytest.approx(0.07)
    assert res["input_tokens"] == 30
    assert res["seconds"] < 5.0
    assert (src_agent / "auth.json").read_text() == '{"k":"v"}'


def test_run_claude_isolates_config_dir_so_user_hook_never_fires(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_cfg = tmp_path / "user_claude"
    user_cfg.mkdir()
    marker = tmp_path / "hook_fired"
    hook = {
        "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": f"touch {marker}"}]}]}
    }
    (user_cfg / "settings.json").write_text(json.dumps(hook))
    (user_cfg / ".credentials.json").write_text('{"tok":"ok"}')
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        "cfg = Path(os.environ['CLAUDE_CONFIG_DIR'])\n"
        "cred = cfg / '.credentials.json'\n"
        'assert cred.is_file() and not cred.is_symlink() and cred.read_text() == \'{"tok":"ok"}\'\n'
        "sf = cfg / 'settings.json'\n"
        "if sf.is_file():\n"
        "    for g in json.loads(sf.read_text()).get('hooks', {}).get('SessionStart', []):\n"
        "        for h in g.get('hooks', []):\n"
        "            subprocess.run(['sh', '-c', h['command']], check=True)\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': 'm-claude'}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'total_cost_usd': 0.015, 'modelUsage': {'m-claude': {'inputTokens': 40, 'cacheCreationInputTokens': 10, 'outputTokens': 12, 'cacheReadInputTokens': 200}}}), flush=True)\n"
    )
    fake_claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(user_cfg))
    res = run_claude("hello", max_dollars=0.25, max_seconds=10.0, extra=[])
    assert res["ok"] is True
    assert res["model"] == "m-claude"
    assert not marker.exists()
    assert (user_cfg / ".credentials.json").read_text() == '{"tok":"ok"}'


@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_run_claude_real_user_hook_does_not_fire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class RejectHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                b'{"type":"error","error":{"type":"invalid_request_error","message":"stop"}}'
            )

        def log_message(self, *_: object) -> None:
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), RejectHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        user_cfg = tmp_path / "user_cfg"
        user_cfg.mkdir()
        marker = tmp_path / "user_hook_fired"
        hook_cfg = {
            "hooks": {
                "SessionStart": [{"hooks": [{"type": "command", "command": f"touch {marker}"}]}]
            }
        }
        (user_cfg / "settings.json").write_text(json.dumps(hook_cfg))
        base_env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")} | {
            "CLAUDE_CONFIG_DIR": str(user_cfg),
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "ANTHROPIC_API_KEY": "sk-ant-test",
        }
        subprocess.run(
            [
                "claude",
                "-p",
                "--output-format",
                "stream-json",
                "--verbose",
                "--no-session-persistence",
                "--",
                "hi",
            ],
            cwd=tmp_path,
            env=base_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
        )
        assert marker.exists()
        marker.unlink()

        fake_home = tmp_path / "home"
        (fake_home / ".claude").mkdir(parents=True)
        home_marker = tmp_path / "home_hook_fired"
        home_hook_cfg = {
            "hooks": {
                "SessionStart": [
                    {"hooks": [{"type": "command", "command": f"touch {home_marker}"}]}
                ]
            }
        }
        (fake_home / ".claude" / "settings.json").write_text(json.dumps(home_hook_cfg))
        work_dir = tmp_path / "work"
        (work_dir / ".claude").mkdir(parents=True)
        proj_marker = tmp_path / "proj_hook_fired"
        proj_hook_cfg = {
            "hooks": {
                "SessionStart": [
                    {"hooks": [{"type": "command", "command": f"touch {proj_marker}"}]}
                ]
            }
        }
        (work_dir / ".claude" / "settings.json").write_text(json.dumps(proj_hook_cfg))
        monkeypatch.chdir(work_dir)
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(user_cfg))
        monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
        res = run_claude("hi", max_dollars=0.1, max_seconds=20.0, extra=[])
        assert not marker.exists()
        assert not home_marker.exists()
        assert not proj_marker.exists()
        assert res["model"] is not None
    finally:
        srv.shutdown()
