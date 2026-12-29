import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

import pytest

from eval.overhead import check_ratchet, main, measure_requests
from eval.stub import serve


def test_stub_answers_tool_plan_and_records_requests() -> None:
    srv, seen = serve({"a": ("echo ok",)})
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    try:
        req1 = urllib.request.Request(
            f"{base}/a/v1/messages",
            data=json.dumps(
                {
                    "model": "m1",
                    "tools": [{"name": "bash", "input_schema": {}}],
                    "messages": [{"role": "user", "content": "go"}],
                }
            ).encode(),
            method="POST",
        )
        with urllib.request.urlopen(req1) as resp:
            evs1 = [
                json.loads(line.removeprefix("data: "))
                for line in resp.read().decode().splitlines()
                if line.startswith("data: ")
            ]
        assert evs1[1]["content_block"]["type"] == "tool_use"
        assert json.loads(evs1[2]["delta"]["partial_json"]) == {"command": "echo ok"}

        req2 = urllib.request.Request(
            f"{base}/a/v1/messages",
            data=json.dumps(
                {
                    "model": "m1",
                    "tools": [{"name": "bash", "input_schema": {}}],
                    "messages": [
                        {"role": "user", "content": "go"},
                        {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": "toolu_0", "content": "ok\n"}
                            ],
                        },
                    ],
                }
            ).encode(),
            method="POST",
        )
        with urllib.request.urlopen(req2) as resp:
            raw2 = resp.read().decode()
        assert '"stop_reason": "end_turn"' in raw2
        assert '"text": "done"' in raw2
        assert len(seen["a"]) == 2

        for url in (
            f"{base}/a/v1/messages/count_tokens",
            f"{base}/missing/v1/messages",
        ):
            r = urllib.request.Request(url, data=b'{"messages":[]}', method="POST")
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(r)
            assert exc.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_measure_requests_splits_parts_and_normalizes_host_paths() -> None:
    def make_req(pi_root: str, agent_root: str, cwd: str) -> dict:
        sys_text = (
            "You are pi.\n"
            f"- Main: {pi_root}/@earendil-works/pi-coding-agent/README.md\n"
            "<skills>\n"
            f"  <skill><name>s1</name><location>{agent_root}/git/pkg/SKILL.md</location></skill>\n"
            "</skills>\n"
            f"<cwd>\n{cwd}\n</cwd>"
        )
        return {
            "system": [{"type": "text", "text": sys_text}],
            "tools": [
                {
                    "name": "Agent",
                    "description": f"Loads from {agent_root}/agents/*.md",
                    "input_schema": {"type": "object"},
                }
            ],
            "messages": [{"role": "user", "content": "Run echo ok and reply done."}],
        }

    mac = measure_requests(
        [
            make_req(
                "/Users/alice/.local/share/mise/installs/node/26.7.0/lib/node_modules",
                "/var/folders/xx/000000000000000000000000000000gn/T/eval-pi-abc12345",
                "/private/var/folders/xx/000000000000000000000000000000gn/T/eval-overhead-xyz/work",
            ),
            {},
        ]
    )
    linux = measure_requests(
        [
            make_req(
                "/home/runner/work/pi-harness/pi-harness/node_modules",
                "/tmp/eval-pi-zzzz9999",
                "/tmp/eval-overhead-1/work",
            ),
            {},
        ]
    )
    assert mac == linux
    assert mac["skills"] > 0
    assert mac["system_prompt"] > 0
    assert mac["tool_schemas"] > 0
    assert mac["messages"] > 0
    assert mac["first_call_input_tokens"] == (
        mac["system_prompt"] + mac["tool_schemas"] + mac["skills"] + mac["messages"]
    )
    assert mac["requests_per_task"] == 2


def test_check_ratchet_rejects_growth_and_shrink() -> None:
    base = {
        "remote": {
            "first_call_input_tokens": 100,
            "system_prompt": 40,
            "tool_schemas": 30,
            "skills": 20,
            "messages": 10,
            "requests_per_task": 2,
        }
    }
    assert check_ratchet(base, base) == []

    for key in base["remote"]:
        for delta in (1, -1):
            drifted = {"remote": base["remote"] | {key: base["remote"][key] + delta}}
            errs = check_ratchet(drifted, base)
            assert len(errs) == 1
            assert f"remote.{key}:" in errs[0]
            assert f"({delta:+d})" in errs[0]


def test_ratchet_fails_when_profile_drifts_through_arms_and_stub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_pi = bin_dir / "pi"
    fake_pi.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, urllib.request\n"
        "from pathlib import Path\n"
        "argv = sys.argv[1:]\n"
        "agent_dir = Path(argv[argv.index('--agent-dir') + 1])\n"
        "model = argv[argv.index('--model') + 1].split('/')[-1]\n"
        "prompt = argv[-1]\n"
        "settings = json.loads((agent_dir / 'settings.json').read_text())\n"
        "models = json.loads((agent_dir / 'models.json').read_text())\n"
        "if settings.get('failInstall'):\n"
        "    print('Warning: Extension package \"x\": failed to install', file=sys.stderr)\n"
        "base_url = models['providers']['anthropic']['baseUrl']\n"
        "skills = ''.join(f'<skill><name>{s}</name></skill>' for s in settings.get('extraSkills', []))\n"
        "sys_text = 'base prompt' + settings.get('extraPrompt', '') + (f'<skills>{skills}</skills>' if skills else '')\n"
        "tools = [{'name': 'bash', 'description': 'run bash', 'input_schema': {}}]\n"
        "for t in settings.get('extraTools', []):\n"
        "    tools.append({'name': t, 'description': 'x' * 40, 'input_schema': {}})\n"
        "msgs = [{'role': 'user', 'content': prompt}]\n"
        "def post(ms):\n"
        "    req = urllib.request.Request(\n"
        "        f'{base_url}/v1/messages',\n"
        "        data=json.dumps({'model': model, 'system': [{'type': 'text', 'text': sys_text}], 'tools': tools, 'messages': ms}).encode(),\n"
        "        method='POST',\n"
        "    )\n"
        "    with urllib.request.urlopen(req) as r:\n"
        "        return r.read().decode()\n"
        "raw1 = post(msgs)\n"
        "assert 'tool_use' in raw1\n"
        "msgs.append({'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_0', 'content': 'ok\\n'}]})\n"
        "raw2 = post(msgs)\n"
        "assert 'end_turn' in raw2\n"
        "if settings.get('extraRequest'):\n"
        "    post(msgs)\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': model, 'stopReason': 'stop', 'usage': {'input': 1, 'output': 1, 'cost': {'total': 0.0}}}}), flush=True)\n"
    )
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    prof_dir = tmp_path / "prof"
    prof_dir.mkdir()
    settings = prof_dir / "settings.json"
    settings.write_text("{}")
    baseline = tmp_path / "baseline.json"

    main(["--baseline", str(baseline), "--write-baseline", "--profile", f"p={prof_dir}"])
    main(["--baseline", str(baseline), "--profile", f"p={prof_dir}"])

    settings.write_text(
        json.dumps(
            {
                "extraPrompt": " " + "extra rule " * 20,
                "extraSkills": ["new-skill-with-long-description"],
                "extraTools": ["extra_tool"],
                "extraRequest": True,
            }
        )
    )
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        main(["--baseline", str(baseline), "--profile", f"p={prof_dir}"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    for key in (
        "p.first_call_input_tokens",
        "p.system_prompt",
        "p.tool_schemas",
        "p.skills",
        "p.requests_per_task",
    ):
        assert key in err
        assert "(+" in err

    main(["--baseline", str(baseline), "--write-baseline", "--profile", f"p={prof_dir}"])
    settings.write_text("{}")
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        main(["--baseline", str(baseline), "--profile", f"p={prof_dir}"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    for key in (
        "p.first_call_input_tokens",
        "p.system_prompt",
        "p.tool_schemas",
        "p.skills",
        "p.requests_per_task",
    ):
        assert key in err
        assert "(-" in err

    settings.write_text(json.dumps({"failInstall": True}))
    with pytest.raises(RuntimeError, match="failed to install"):
        main(["--baseline", str(baseline), "--profile", f"p={prof_dir}"])
