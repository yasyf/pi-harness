import json
import os
from pathlib import Path
import shlex
import signal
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
                        "cost": {"cacheWrite": 0.004, "total": 0.01},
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
                        "cost": {"cacheWrite": 0.001, "total": 0.005},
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
    assert totals["cache_write_tokens"] == 35
    assert totals["cache_write_dollars"] == pytest.approx(0.005)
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
        "cache_write_tokens": 25,
        "cache_write_dollars": pytest.approx(0.0),
        "dollars": pytest.approx(0.042),
    }


def test_parse_claude_cache_write_bedrock_and_1h_ttl() -> None:
    events = [
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "total_cost_usd": 0.25,
                "modelUsage": {
                    "us.anthropic.claude-sonnet-5-5": {
                        "canonicalModel": "claude-sonnet-5-5",
                        "inputTokens": 100,
                        "cacheCreationInputTokens": 60000,
                        "cacheCreationEphemeral1hInputTokens": 10000,
                        "outputTokens": 50,
                        "cacheReadInputTokens": 1000,
                    }
                },
            }
        )
    ]
    totals, ok, _, _ = parse_claude_jsonl(events)
    assert ok is True
    assert totals["cache_write_tokens"] == 60000
    assert totals["cache_write_dollars"] == pytest.approx((50000 * 2.5 + 10000 * 4.0) / 1e6)

    wall_killed = [
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "id": "m1",
                    "model": "us.anthropic.claude-opus-5-6",
                    "usage": {
                        "input_tokens": 1000,
                        "cache_creation_input_tokens": 20000,
                        "cache_creation": {"ephemeral_1h_input_tokens": 5000},
                        "output_tokens": 100,
                        "cache_read_input_tokens": 0,
                    },
                },
            }
        )
    ]
    wtotals, wok, _, _ = parse_claude_jsonl(wall_killed)
    assert wok is False
    expected_cw = (15000 * 5 + 5000 * 8) / 1e6
    assert wtotals["cache_write_tokens"] == 20000
    assert wtotals["cache_write_dollars"] == pytest.approx(expected_cw)
    assert wtotals["dollars"] == pytest.approx((1000 * 4 + 100 * 20) / 1e6 + expected_cw)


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
        "cache_write_tokens": 5000,
        "cache_write_dollars": pytest.approx(5000 * 5 / 1e6),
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
        "cache_write_tokens": 20,
        "cache_write_dollars": pytest.approx(0.0),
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
    stream_file = tmp_path / "pi.jsonl"
    res = run_pi(
        "do work",
        "claude-opus-5-6",
        str(profile),
        max_dollars=0.05,
        extra=["--offline"],
        stream_path=stream_file,
    )
    assert res["ok"] is False
    assert res["killed"] == "dollars"
    assert res["model"] == "claude-opus-5-6"
    assert res["dollars"] == pytest.approx(0.07)
    assert res["input_tokens"] == 30
    assert res["seconds"] < 5.0
    assert (src_agent / "auth.json").read_text() == '{"k":"v"}'
    stream_lines = stream_file.read_text().splitlines()
    assert len(stream_lines) == 2
    assert json.loads(stream_lines[0])["type"] == "message_end"
    cmd_argv = shlex.split(res["command"])
    assert cmd_argv[0] == "pi"
    assert cmd_argv[cmd_argv.index("--model") + 1] == "claude-opus-5-6"
    assert "--offline" in cmd_argv
    assert cmd_argv[-2:] == ["--", "do work"]


def test_run_claude_wall_kill_records_measured_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    pidfile = tmp_path / "claude.pid"
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, os, signal, sys\n"
        "from pathlib import Path\n"
        f"Path({str(pidfile)!r}).write_text(str(os.getpid()))\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': 'claude-opus-5-6'}), flush=True)\n"
        "print(json.dumps({'type': 'assistant', 'message': {'id': 'm1', 'model': 'claude-opus-5-6', 'usage': {'input_tokens': 50000, 'cache_creation_input_tokens': 10000, 'output_tokens': 2000, 'cache_read_input_tokens': 100000}}}), flush=True)\n"
        "print('READY', file=sys.stderr, flush=True)\n"
        "signal.pause()\n"
    )
    fake_claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty_cfg"))
    root = str(Path(__file__).resolve().parent.parent.parent)
    stream_file = tmp_path / "claude.jsonl"
    env = os.environ | {
        "PYTHONPATH": os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), root))),
        "EVAL_STREAM_PATH": str(stream_file),
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "eval.arms",
            "claude",
            "--model",
            "claude-opus-5-6",
            "--prompt",
            "hi",
            "--max-dollars",
            "5",
        ],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    assert proc.stderr is not None
    line = ""
    while (line := proc.stderr.readline()) and line.strip() != "READY":
        pass
    assert line.strip() == "READY"
    os.killpg(proc.pid, signal.SIGTERM)
    out, _ = proc.communicate(timeout=10)
    assert proc.returncode == 0
    res = json.loads(out.strip().splitlines()[-1])
    assert res["ok"] is False
    assert res["killed"] == "wall"
    assert res["model"] == "claude-opus-5-6"
    assert res["cache_write_tokens"] == 10000
    assert res["cache_write_dollars"] == pytest.approx(10000 * 5 / 1e6)
    assert res["dollars"] == pytest.approx((50000 * 4 + 10000 * 5 + 2000 * 20 + 100000 * 0.2) / 1e6)
    stream_events = [json.loads(s) for s in stream_file.read_text().splitlines()]
    assert [e["type"] for e in stream_events] == ["system", "assistant"]
    cmd_argv = shlex.split(res["command"])
    assert cmd_argv[cmd_argv.index("--setting-sources") + 1] == "project"
    assert cmd_argv[cmd_argv.index("--max-budget-usd") + 1] == "5"
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)


def test_run_claude_isolation_drops_user_config_and_keeps_repo_guides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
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
    (work_dir / ".claude").mkdir(parents=True)
    repo_hook_marker = tmp_path / "repo_hook_fired"
    (work_dir / ".claude" / "settings.json").write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash(pytest:*)"]},
                "env": {"REPO_SETTING": "applied"},
                "hooks": {
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": f"touch {repo_hook_marker}"}]}
                    ]
                },
            }
        )
    )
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
        "cfg_json = json.loads((cfg / '.claude.json').read_text()) if (cfg / '.claude.json').is_file() else {}\n"
        "trusted = bool(cfg_json.get('projects', {}).get(str(Path.cwd().resolve()), {}).get('hasTrustDialogAccepted'))\n"
        "loaded = {'argv': argv, 'env_leak': 'CLAUDE_LEAKED_VAR' in os.environ, 'plugins': [], 'guides': [], 'user_mcp': bool(cfg_json.get('mcpServers')), 'trusted': trusted, 'repo_allow': [], 'repo_env': {}}\n"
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
        "        loaded['user_mcp'] = loaded['user_mcp'] or bool(json.loads((Path.home() / '.claude.json').read_text()).get('mcpServers'))\n"
        "if 'project' in sources:\n"
        "    for name in ('CLAUDE.md', 'AGENTS.md'):\n"
        "        if (Path.cwd() / name).is_file():\n"
        "            loaded['guides'].append((Path.cwd() / name).read_text().strip())\n"
        "    proj_sf = Path.cwd() / '.claude' / 'settings.json'\n"
        "    if proj_sf.is_file():\n"
        "        proj = json.loads(proj_sf.read_text())\n"
        "        if trusted:\n"
        "            loaded['repo_allow'] = proj.get('permissions', {}).get('allow', [])\n"
        "            loaded['repo_env'] = proj.get('env', {})\n"
        "            for g in proj.get('hooks', {}).get('SessionStart', []):\n"
        "                for h in g.get('hooks', []):\n"
        "                    subprocess.run(['sh', '-c', h['command']], check=True)\n"
        "        else:\n"
        "            print('Ignoring permissions.allow entries from .claude/settings.json: this workspace has not been trusted', file=sys.stderr)\n"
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

    untrusted = subprocess.run(
        [str(stub), "--", "hello"], check=True, capture_output=True, text=True
    )
    assert user_hook_marker.exists()
    assert home_hook_marker.exists()
    assert not repo_hook_marker.exists()
    assert "has not been trusted" in untrusted.stderr
    user_hook_marker.unlink()
    home_hook_marker.unlink()

    res = run_claude("hello", "claude-opus-5-6", max_dollars=5.0, extra=[])
    seen = json.loads(trace.read_text())
    assert res["ok"] is True
    assert res["model"] == "claude-opus-5-6"
    assert capsys.readouterr().err == ""
    assert not user_hook_marker.exists()
    assert not home_hook_marker.exists()
    assert repo_hook_marker.exists()
    assert seen["trusted"] is True
    assert seen["repo_allow"] == ["Bash(pytest:*)"]
    assert seen["repo_env"] == {"REPO_SETTING": "applied"}
    assert seen["plugins"] == []
    assert seen["user_mcp"] is False
    assert seen["env_leak"] is False
    assert seen["cred_copied"] is True
    assert seen["guides"] == ["REPO_CLAUDE_MD", "REPO_AGENTS_MD"]
    assert seen["argv"][seen["argv"].index("--setting-sources") + 1] == "project"
    assert seen["argv"][seen["argv"].index("--model") + 1] == "claude-opus-5-6"
    assert (user_cfg / ".credentials.json").read_text() == '{"tok":"ok"}'


def test_run_claude_empty_settings_ignores_project_settings_and_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    user_cfg = tmp_path / "user_cfg"
    user_cfg.mkdir()
    (user_cfg / ".credentials.json").write_text('{"tok":"ok"}')

    work_dir = tmp_path / "work"
    (work_dir / ".claude").mkdir(parents=True)
    repo_hook_marker = tmp_path / "repo_hook_fired"
    (work_dir / ".claude" / "settings.json").write_text(
        json.dumps(
            {
                "effortLevel": "xhigh",
                "alwaysThinkingEnabled": True,
                "permissions": {"allow": ["Bash(pytest:*)"]},
                "env": {"REPO_SETTING": "applied"},
                "hooks": {
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": f"touch {repo_hook_marker}"}]}
                    ]
                },
            }
        )
    )
    (work_dir / ".mcp.json").write_text('{"mcpServers":{"proj":{"command":"echo"}}}')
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
        "cfg_json = json.loads((cfg / '.claude.json').read_text()) if (cfg / '.claude.json').is_file() else {}\n"
        "trusted = bool(cfg_json.get('projects', {}).get(str(Path.cwd().resolve()), {}).get('hasTrustDialogAccepted'))\n"
        "strict_mcp = '--strict-mcp-config' in argv\n"
        "project_mcp = (not strict_mcp) and (Path.cwd() / '.mcp.json').is_file()\n"
        "loaded = {'argv': argv, 'trusted': trusted, 'strict_mcp': strict_mcp, 'project_mcp': project_mcp, 'repo_allow': [], 'repo_env': {}}\n"
        "if 'project' in sources:\n"
        "    proj_sf = Path.cwd() / '.claude' / 'settings.json'\n"
        "    if proj_sf.is_file() and trusted:\n"
        "        proj = json.loads(proj_sf.read_text())\n"
        "        loaded['repo_allow'] = proj.get('permissions', {}).get('allow', [])\n"
        "        loaded['repo_env'] = proj.get('env', {})\n"
        "        for g in proj.get('hooks', {}).get('SessionStart', []):\n"
        "            for h in g.get('hooks', []):\n"
        "                subprocess.run(['sh', '-c', h['command']], check=True)\n"
        f"Path({str(trace)!r}).write_text(json.dumps(loaded))\n"
        "model = argv[argv.index('--model') + 1]\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': model}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'total_cost_usd': 0.01, 'modelUsage': {model: {'inputTokens': 20, 'cacheCreationInputTokens': 0, 'outputTokens': 5, 'cacheReadInputTokens': 50}}}), flush=True)\n"
    )
    stub.chmod(0o755)

    monkeypatch.chdir(work_dir)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(user_cfg))
    stream_file = tmp_path / "empty.jsonl"
    main(
        [
            "claude",
            "--model",
            "claude-opus-5-6",
            "--prompt",
            "hello",
            "--max-dollars",
            "5",
            "--empty-settings",
            "--stream-path",
            str(stream_file),
        ]
    )
    res = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    seen = json.loads(trace.read_text())
    assert res["ok"] is True
    assert not repo_hook_marker.exists()
    assert seen["trusted"] is False
    assert seen["strict_mcp"] is True
    assert seen["project_mcp"] is False
    assert seen["repo_allow"] == []
    assert seen["repo_env"] == {}
    assert seen["argv"][seen["argv"].index("--setting-sources") + 1] == ""
    cmd_argv = shlex.split(res["command"])
    assert cmd_argv[cmd_argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in cmd_argv
    events = [json.loads(s) for s in stream_file.read_text().splitlines()]
    assert [e["type"] for e in events] == ["system", "result"]


def test_arms_cli_requires_explicit_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVAL_MODEL", raising=False)
    with pytest.raises(SystemExit):
        main(["pi", "--prompt", "hi"])
