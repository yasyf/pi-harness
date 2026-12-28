import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from eval.arms import main, parse_claude_jsonl, parse_pi_jsonl, run_claude, run_pi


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
                "type": "message",
                "message": {
                    "role": "assistant",
                    "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}},
                },
            }
        ),
        json.dumps(
            {
                "type": "entry_appended",
                "entry": {
                    "type": "usage",
                    "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}},
                },
            }
        ),
        json.dumps(
            {
                "type": "compaction",
                "usage": {"input": 999, "output": 999, "cost": {"total": 9.9}},
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "model": "claude-opus-5-6",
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
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "model": "claude-opus-5-6",
                    "responseModel": "claude-opus-5-6-20260101",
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
    assert model == "claude-opus-5-6-20260101"
    assert totals["input_tokens"] == 395
    assert totals["output_tokens"] == 125
    assert totals["cache_read_tokens"] == 1400
    assert totals["dollars"] == pytest.approx(0.037)

    err_totals, err_stop, err_model = parse_pi_jsonl(
        [
            json.dumps(
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-6",
                        "stopReason": "error",
                        "usage": {"input": 10, "output": 2, "cost": {"total": 0.001}},
                    },
                }
            )
        ]
    )
    assert err_stop == "error"
    assert err_model == "claude-opus-5-6"
    assert err_totals["dollars"] == pytest.approx(0.001)


def test_parse_claude_dedup_and_model_usage() -> None:
    events = [
        json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-6"}),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            }
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-haiku-5-5",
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
    totals, ok, model, killed = parse_claude_jsonl(events)
    assert ok is True
    assert killed is None
    assert model == "claude-opus-5-6"
    assert totals == {
        "input_tokens": 175,
        "output_tokens": 40,
        "cache_read_tokens": 500,
        "dollars": pytest.approx(0.042),
    }


def test_parse_claude_partial_spend_and_budget_error() -> None:
    partial = [
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-opus-5-6",
                    "usage": {
                        "input_tokens": 10000,
                        "cache_creation_input_tokens": 5000,
                        "output_tokens": 400,
                        "cache_read_input_tokens": 100000,
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "claude-opus-5-6",
                    "usage": {
                        "input_tokens": 10000,
                        "cache_creation_input_tokens": 5000,
                        "output_tokens": 1200,
                        "cache_read_input_tokens": 100000,
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m2",
                    "model": "claude-opus-5-6",
                    "usage": {
                        "input_tokens": 20000,
                        "cache_creation_input_tokens": 0,
                        "output_tokens": 800,
                        "cache_read_input_tokens": 50000,
                    },
                },
            }
        ),
    ]
    totals, ok, model, killed = parse_claude_jsonl(partial)
    assert ok is False
    assert killed is None
    assert model == "claude-opus-5-6"
    expected_dollars = (30000 * 4 + 5000 * 5 + 2000 * 20 + 150000 * 0.2) / 1e6
    assert totals == {
        "input_tokens": 35000,
        "output_tokens": 2000,
        "cache_read_tokens": 150000,
        "dollars": pytest.approx(expected_dollars),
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
    totals2, ok2, model2, killed2 = parse_claude_jsonl(over)
    assert ok2 is False
    assert killed2 == "dollars"
    assert model2 is None
    assert totals2 == {
        "input_tokens": 100,
        "output_tokens": 25,
        "cache_read_tokens": 300,
        "dollars": pytest.approx(0.12),
    }


def test_run_pi_live_dollar_kill_model_pin_and_profile(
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
        "assert sys.argv[sys.argv.index('--model') + 1] == 'claude-opus-5-6'\n"
        "agent_dir = Path(sys.argv[sys.argv.index('--agent-dir') + 1])\n"
        "assert json.loads((agent_dir / 'settings.json').read_text()) == {'marker': True}\n"
        "auth = agent_dir / 'auth.json'\n"
        'assert auth.is_file() and not auth.is_symlink() and auth.read_text() == \'{"k":"v"}\'\n'
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'claude-opus-5-6', 'stopReason': 'toolUse', 'usage': {'input': 10, 'output': 5, 'cacheRead': 0, 'cost': {'total': 0.03}}}}), flush=True)\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'claude-opus-5-6', 'stopReason': 'toolUse', 'usage': {'input': 20, 'output': 5, 'cacheRead': 0, 'cost': {'total': 0.04}}}}), flush=True)\n"
        "signal.pause()\n"
    )
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(src_agent))
    res = run_pi(
        "do work",
        "claude-opus-5-6",
        str(profile),
        max_dollars=0.05,
        max_seconds=10.0,
        extra=["--offline"],
    )
    assert res["ok"] is False
    assert res["killed"] == "dollars"
    assert res["model"] == "claude-opus-5-6"
    assert res["dollars"] == pytest.approx(0.07)
    assert res["input_tokens"] == 30
    assert res["seconds"] < 5.0
    assert (src_agent / "auth.json").read_text() == '{"k":"v"}'


def test_run_claude_wall_kill_records_measured_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, signal\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': 'claude-opus-5-6'}), flush=True)\n"
        "print(json.dumps({'type': 'assistant', 'message': {'id': 'm1', 'model': 'claude-opus-5-6', 'usage': {'input_tokens': 50000, 'cache_creation_input_tokens': 10000, 'output_tokens': 2000, 'cache_read_input_tokens': 100000}}}), flush=True)\n"
        "signal.pause()\n"
    )
    fake_claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty_cfg"))
    res = run_claude("hi", "claude-opus-5-6", max_dollars=1.75, max_seconds=0.4, extra=[])
    assert res["ok"] is False
    assert res["killed"] == "wall"
    assert res["model"] == "claude-opus-5-6"
    assert res["dollars"] == pytest.approx((50000 * 4 + 10000 * 5 + 2000 * 20 + 100000 * 0.2) / 1e6)


def test_run_claude_isolation_drops_user_config_and_keeps_repo_guides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_cfg = tmp_path / "user_cfg"
    (user_cfg / "plugins").mkdir(parents=True)
    (user_cfg / "plugins" / "user_plugin.json").write_text("{}")
    (user_cfg / ".credentials.json").write_text('{"tok":"ok"}')
    user_hook_marker = tmp_path / "user_hook_fired"
    (user_cfg / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": f"touch {user_hook_marker}"}]}
                    ]
                }
            }
        )
    )
    fake_home = tmp_path / "home"
    (fake_home / ".claude").mkdir(parents=True)
    home_hook_marker = tmp_path / "home_hook_fired"
    (fake_home / ".claude" / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": f"touch {home_hook_marker}"}]}
                    ]
                }
            }
        )
    )
    (fake_home / ".claude" / "CLAUDE.md").write_text("USER_CLAUDE_MD")
    (fake_home / ".claude.json").write_text('{"mcpServers":{"u":{"command":"echo"}}}')

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "CLAUDE.md").write_text("REPO_CLAUDE_MD\n")
    (work_dir / "AGENTS.md").write_text("REPO_AGENTS_MD\n")
    trace = tmp_path / "trace.json"

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "claude"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        "argv = sys.argv[1:]\n"
        "sources = set(argv[argv.index('--setting-sources') + 1].split(',')) if '--setting-sources' in argv else {'user', 'project'}\n"
        "cfg = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')\n"
        "loaded = {'argv': argv, 'env_leak': 'CLAUDE_LEAKED_VAR' in os.environ, 'plugins': [], 'guides': [], 'user_mcp': False}\n"
        "if (cfg / 'plugins').is_dir():\n"
        "    loaded['plugins'] = sorted(p.name for p in (cfg / 'plugins').iterdir())\n"
        "for sf in ([cfg / 'settings.json', Path.home() / '.claude' / 'settings.json'] if 'user' in sources else [cfg / 'settings.json']):\n"
        "    if sf.is_file():\n"
        "        for g in json.loads(sf.read_text()).get('hooks', {}).get('SessionStart', []):\n"
        "            for h in g.get('hooks', []):\n"
        "                subprocess.run(['sh', '-c', h['command']], check=True)\n"
        "if 'user' in sources:\n"
        "    if (Path.home() / '.claude' / 'CLAUDE.md').is_file():\n"
        "        loaded['guides'].append((Path.home() / '.claude' / 'CLAUDE.md').read_text().strip())\n"
        "    if (Path.home() / '.claude.json').is_file():\n"
        "        loaded['user_mcp'] = bool(json.loads((Path.home() / '.claude.json').read_text()).get('mcpServers'))\n"
        "if 'project' in sources:\n"
        "    for name in ('CLAUDE.md', 'AGENTS.md'):\n"
        "        if (Path.cwd() / name).is_file():\n"
        "            loaded['guides'].append((Path.cwd() / name).read_text().strip())\n"
        "cred = cfg / '.credentials.json'\n"
        "loaded['cred_copied'] = cred.is_file() and not cred.is_symlink() and cred.read_text() == '{\"tok\":\"ok\"}'\n"
        f"Path({str(trace)!r}).write_text(json.dumps(loaded))\n"
        "model = argv[argv.index('--model') + 1] if '--model' in argv else 'default'\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': model}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'total_cost_usd': 0.015, 'modelUsage': {model: {'inputTokens': 40, 'cacheCreationInputTokens': 10, 'outputTokens': 12, 'cacheReadInputTokens': 200}}}), flush=True)\n"
    )
    stub.chmod(0o755)

    monkeypatch.chdir(work_dir)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(user_cfg))
    monkeypatch.setenv("CLAUDE_LEAKED_VAR", "1")

    subprocess.run([str(stub), "--", "hello"], check=True, capture_output=True)
    assert user_hook_marker.exists()
    assert home_hook_marker.exists()
    user_hook_marker.unlink()
    home_hook_marker.unlink()

    res = run_claude("hello", "claude-opus-5-6", max_dollars=1.75, max_seconds=10.0, extra=[])
    seen = json.loads(trace.read_text())
    assert res["ok"] is True
    assert res["model"] == "claude-opus-5-6"
    assert not user_hook_marker.exists()
    assert not home_hook_marker.exists()
    assert seen["plugins"] == []
    assert seen["user_mcp"] is False
    assert seen["env_leak"] is False
    assert seen["cred_copied"] is True
    assert seen["guides"] == ["REPO_CLAUDE_MD", "REPO_AGENTS_MD"]
    assert "--safe-mode" not in seen["argv"]
    assert "--strict-mcp-config" not in seen["argv"]
    assert "--mcp-config" not in seen["argv"]
    assert "--disable-slash-commands" not in seen["argv"]
    assert seen["argv"][seen["argv"].index("--setting-sources") + 1] == "project"
    assert seen["argv"][seen["argv"].index("--model") + 1] == "claude-opus-5-6"
    assert (user_cfg / ".credentials.json").read_text() == '{"tok":"ok"}'


def test_arms_cli_requires_explicit_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVAL_MODEL", raising=False)
    with pytest.raises(SystemExit):
        main(["pi", "--prompt", "hi"])
