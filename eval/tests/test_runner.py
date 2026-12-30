from datetime import UTC, datetime
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import pytest

from eval.__main__ import main as eval_main
from eval.runner import run_suite, run_trial, stream_api_seconds


def _make_repo(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "data.txt").write_text("initial\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    subprocess.run([*git, "checkout", "-q", "-b", "alt"], check=True)
    (repo / "data.txt").write_text("alt\n")
    subprocess.run([*git, "commit", "-q", "-am", "alt"], check=True)
    alt_sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    subprocess.run([*git, "checkout", "-q", "main"], check=True)
    return repo, sha, alt_sha


def _assert_dead(pid: int, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)
    pytest.fail(f"process {pid} is still alive")


def test_grading_pass_fail_isolation_and_pinned_commit(tmp_path: Path) -> None:
    repo, sha, alt_sha = _make_repo(tmp_path)
    run_dir = tmp_path / "run"
    sentinel = tmp_path / "check_ran"
    task = {
        "id": "t1",
        "repo": str(repo),
        "ref": sha,
        "prompt": "fix data.txt",
        "check": f'touch {shlex.quote(str(sentinel))} && [ "$(cat data.txt)" = fixed ]',
    }
    py = shlex.quote(sys.executable)
    pass_tpl = (
        f'{py} -c "import json, os; from pathlib import Path; '
        "assert 'EVAL_CHECK' not in os.environ; "
        "assert 'EVAL_CALLER_CWD' not in os.environ; "
        "Path('data.txt').write_text('fixed\\n'); "
        "print(json.dumps(dict(ok=True, model='m-test', seconds=0.1, input_tokens=10, output_tokens=5, cache_read_tokens=2, dollars=0.01)))\""
    )
    rec = run_trial("a", pass_tpl, task, 0, max_dollars=1.0, max_seconds=10.0, run_dir=run_dir)
    assert rec["ok"] is True
    assert rec["command"] == pass_tpl
    assert rec["model"] == "m-test"
    assert rec["input_tokens"] == 10
    assert rec["output_tokens"] == 5
    assert rec["cache_read_tokens"] == 2
    assert rec["dollars"] == pytest.approx(0.01)
    assert rec["killed"] is None
    assert rec["check_rc"] == 0
    assert rec["check_timed_out"] is False
    assert (repo / "data.txt").read_text() == "initial\n"

    sentinel.unlink()
    no_edit_tpl = f'{py} -c "import json; print(json.dumps(dict(ok=True, dollars=0.01)))"'
    rec_fail = run_trial(
        "a", no_edit_tpl, task, 0, max_dollars=1.0, max_seconds=10.0, run_dir=run_dir
    )
    assert rec_fail["ok"] is False
    assert rec_fail["check_rc"] == 1
    assert sentinel.exists()

    sentinel.unlink()
    arm_fail_tpl = (
        f"{py} -c \"import json, sys; print('boom', file=sys.stderr); "
        'print(json.dumps(dict(ok=False, dollars=0.01)))"'
    )
    rec_arm_fail = run_trial(
        "a", arm_fail_tpl, task, 0, max_dollars=1.0, max_seconds=10.0, run_dir=run_dir
    )
    assert rec_arm_fail["ok"] is False
    assert rec_arm_fail["check_rc"] is None
    assert "boom" in rec_arm_fail["stderr"]
    assert "boom" in Path(rec_arm_fail["stderr_path"]).read_text()
    assert Path(rec_arm_fail["stream_path"]).is_file()
    assert not sentinel.exists()

    alt_task = task | {"ref": alt_sha, "check": '[ "$(cat data.txt)" = alt ]'}
    rec_alt = run_trial(
        "a", no_edit_tpl, alt_task, 0, max_dollars=1.0, max_seconds=10.0, run_dir=run_dir
    )
    assert rec_alt["ok"] is True


def test_check_distinguishes_compile_error_test_failure_and_timeout(tmp_path: Path) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    run_dir = tmp_path / "run"
    py = shlex.quote(sys.executable)
    ok_tpl = f'{py} -c "import json; print(json.dumps(dict(ok=True, dollars=0.01)))"'
    base = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "p"}

    rec_compile = run_trial(
        "a",
        ok_tpl,
        base | {"check": "echo 'compile error: syntax' >&2; exit 2"},
        0,
        1.0,
        5.0,
        run_dir,
    )
    assert rec_compile["ok"] is False
    assert rec_compile["check_rc"] == 2
    assert rec_compile["check_timed_out"] is False
    assert "compile error: syntax" in rec_compile["check_output"]

    rec_test = run_trial(
        "a", ok_tpl, base | {"check": "echo 'FAIL: TestCase'; exit 1"}, 0, 1.0, 5.0, run_dir
    )
    assert rec_test["ok"] is False
    assert rec_test["check_rc"] == 1
    assert rec_test["check_timed_out"] is False
    assert "FAIL: TestCase" in rec_test["check_output"]

    rec_to = run_trial(
        "a",
        ok_tpl,
        base
        | {"check": f"{py} -c \"import signal; print('hanging', flush=True); signal.pause()\""},
        0,
        1.0,
        0.5,
        run_dir,
    )
    assert rec_to["ok"] is False
    assert rec_to["killed"] is None
    assert rec_to["check_timed_out"] is True
    assert rec_to["check_rc"] != 0
    assert "hanging" in rec_to["check_output"]


def test_template_handles_literal_braces(tmp_path: Path) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    py = shlex.quote(sys.executable)
    task = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "hi", "check": "true"}
    tpl = (
        f"""echo '{{' >/dev/null && {py} -c 'import json, sys; """
        """payload = {"ok": True, "dollars": 0.01, "model": sys.argv[1]}; """
        "print(json.dumps(payload))' {id}"
    )
    rec = run_trial("a", tpl, task, 0, max_dollars=1.0, max_seconds=5.0, run_dir=tmp_path / "run")
    assert rec["ok"] is True
    assert rec["model"] == "t1"


def test_wall_budget_kill_and_no_orphaned_children(tmp_path: Path) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    pidfile = tmp_path / "grandchild.pid"
    arm_script = tmp_path / "stubborn.py"
    arm_script.write_text(
        "import signal, subprocess, sys\n"
        "from pathlib import Path\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); signal.pause()'], start_new_session=True)\n"
        "Path(sys.argv[1]).write_text(str(p.pid))\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "signal.pause()\n"
    )
    task = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
    tpl = (
        f"{shlex.quote(sys.executable)} {shlex.quote(str(arm_script))} {shlex.quote(str(pidfile))}"
    )
    rec = run_trial("a", tpl, task, 0, max_dollars=1.0, max_seconds=0.8, run_dir=tmp_path / "run")
    assert rec["ok"] is False
    assert rec["killed"] == "wall"
    assert pidfile.exists()
    _assert_dead(int(pidfile.read_text()))


def test_normal_exit_kills_detached_background_children(tmp_path: Path) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    child_pid = tmp_path / "detached.pid"
    grandchild_pid = tmp_path / "detached_grandchild.pid"
    arm_script = tmp_path / "leaker.py"
    arm_script.write_text(
        "import json, subprocess, sys\n"
        "from pathlib import Path\n"
        "inner = (\n"
        "    'import os, signal, subprocess, sys; from pathlib import Path; '\n"
        "    'signal.signal(signal.SIGTERM, signal.SIG_IGN); '\n"
        '    \'g = subprocess.Popen([sys.executable, "-c", "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); signal.pause()"], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); \'\n'
        "    'tmp = sys.argv[1] + \".tmp\"; Path(tmp).write_text(str(g.pid)); os.replace(tmp, sys.argv[1]); '\n"
        "    'signal.pause()'\n"
        ")\n"
        "p = subprocess.Popen([sys.executable, '-c', inner, sys.argv[2]], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "Path(sys.argv[1]).write_text(str(p.pid))\n"
        "while not Path(sys.argv[2]).exists(): pass\n"
        "print(json.dumps({'ok': True, 'dollars': 0.01}), flush=True)\n"
    )
    task = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
    tpl = f"{shlex.quote(sys.executable)} {shlex.quote(str(arm_script))} {shlex.quote(str(child_pid))} {shlex.quote(str(grandchild_pid))}"
    rec = run_trial("a", tpl, task, 0, max_dollars=1.0, max_seconds=5.0, run_dir=tmp_path / "run")
    assert rec["ok"] is True
    assert child_pid.exists() and grandchild_pid.exists()
    _assert_dead(int(child_pid.read_text()))
    _assert_dead(int(grandchild_pid.read_text()))


def test_nested_arm_sigterm_kills_inner_pgid_and_preserves_partial_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    pidfile = tmp_path / "inner_pi.pid"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_pi = bin_dir / "pi"
    fake_pi.write_text(
        f"#!{sys.executable}\n"
        "import json, os, signal\n"
        "from pathlib import Path\n"
        f"Path({str(pidfile)!r}).write_text(str(os.getpid()))\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'm-pi', 'stopReason': 'toolUse', 'usage': {'input': 123, 'output': 45, 'cacheRead': 67, 'cost': {'total': 0.04}}}}), flush=True)\n"
        "signal.pause()\n"
    )
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "empty_agent"))
    run_dir = (tmp_path / "run").resolve()
    task = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
    tpl = f"{shlex.quote(sys.executable)} -m eval.arms pi --model m-pi"
    rec = run_trial("pi", tpl, task, 0, max_dollars=1.0, max_seconds=1.5, run_dir=run_dir)
    assert rec["ok"] is False
    assert rec["killed"] == "wall"
    assert rec["model"] == "m-pi"
    assert rec["dollars"] == pytest.approx(0.04)
    assert rec["input_tokens"] == 123
    assert Path(rec["stream_path"]).is_relative_to(run_dir)
    assert Path(rec["stderr_path"]).is_relative_to(run_dir)
    assert json.loads(Path(rec["stream_path"]).read_text().splitlines()[0])["type"] == "message_end"
    assert rec["arm_command"] == tpl
    assert pidfile.exists()
    _assert_dead(int(pidfile.read_text()))

    claude_pid = tmp_path / "inner_claude.pid"
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, os, signal, sys\n"
        "from pathlib import Path\n"
        f"Path({str(claude_pid)!r}).write_text(str(os.getpid()))\n"
        "def on_int(*_):\n"
        "    print(json.dumps({'type': 'result', 'subtype': 'error_during_execution', 'total_cost_usd': 0.19, 'modelUsage': {'claude-opus-5-6': {'inputTokens': 200, 'cacheCreationInputTokens': 50, 'outputTokens': 30, 'cacheReadInputTokens': 400}}}), flush=True)\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGINT, on_int)\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': 'claude-opus-5-6'}), flush=True)\n"
        "signal.pause()\n"
    )
    fake_claude.chmod(0o755)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty_claude"))
    cl_tpl = f"{shlex.quote(sys.executable)} -m eval.arms claude --model claude-opus-5-6"
    rec_cl = run_trial("claude", cl_tpl, task, 0, max_dollars=5.0, max_seconds=1.0, run_dir=run_dir)
    assert rec_cl["ok"] is False
    assert rec_cl["killed"] == "wall"
    assert rec_cl["model"] == "claude-opus-5-6"
    assert rec_cl["dollars"] == pytest.approx(0.19)
    assert rec_cl["input_tokens"] == 250
    cl_events = [json.loads(s) for s in Path(rec_cl["stream_path"]).read_text().splitlines()]
    assert [e["type"] for e in cl_events[:-1]] == ["system", "result"]
    assert cl_events[-1]["dollars"] == pytest.approx(0.19)
    assert Path(rec_cl["stream_path"]).is_relative_to(run_dir)
    assert Path(rec_cl["stderr_path"]).is_relative_to(run_dir)
    assert rec_cl["arm_command"] == cl_tpl
    assert claude_pid.exists()
    _assert_dead(int(claude_pid.read_text()))


def test_dollar_budget_kill_mid_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    run_dir = tmp_path / "run"
    pidfile = tmp_path / "spender.pid"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_pi = bin_dir / "pi"
    fake_pi.write_text(
        f"#!{sys.executable}\n"
        "import json, os, signal\n"
        "from pathlib import Path\n"
        f"Path({str(pidfile)!r}).write_text(str(os.getpid()))\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'm-pi', 'stopReason': 'toolUse', 'usage': {'input': 10, 'output': 5, 'cacheRead': 0, 'cost': {'total': 0.03}}}}), flush=True)\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'm-pi', 'stopReason': 'toolUse', 'usage': {'input': 20, 'output': 5, 'cacheRead': 0, 'cost': {'total': 0.05}}}}), flush=True)\n"
        "signal.pause()\n"
    )
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "empty_agent"))
    task = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
    tpl = f"{shlex.quote(sys.executable)} -m eval.arms pi --model m-pi"
    rec = run_trial("pi", tpl, task, 0, max_dollars=0.05, max_seconds=10.0, run_dir=run_dir)
    assert rec["ok"] is False
    assert rec["killed"] == "dollars"
    assert rec["dollars"] == pytest.approx(0.08)
    assert rec["seconds"] < 5.0
    _assert_dead(int(pidfile.read_text()))

    overshoot = f'{shlex.quote(sys.executable)} -c "import json; print(json.dumps(dict(ok=True, dollars=0.06)))"'
    rec_over = run_trial(
        "custom", overshoot, task, 0, max_dollars=0.05, max_seconds=10.0, run_dir=run_dir
    )
    assert rec_over["ok"] is False
    assert rec_over["killed"] == "dollars"
    assert rec_over["check_rc"] is None


def test_suite_stops_before_underfunded_trial_and_reports_not_run(tmp_path: Path) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    tasks = [
        {"id": f"t{i}", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
        for i in range(3)
    ]
    py = shlex.quote(sys.executable)
    spend_tpl = f'{py} -c "import json; print(json.dumps(dict(ok=True, dollars=0.04)))"'
    suite = run_suite(
        tasks,
        {"a": spend_tpl, "b": spend_tpl},
        k=2,
        caps={
            "run_dollars": 0.05,
            "run_seconds": 10.0,
            "suite_dollars": 0.12,
            "suite_seconds": 60.0,
        },
        run_dir=tmp_path / "run_d",
    )
    assert suite["stopped"] == "suite_dollars"
    assert suite["arms"] == {"a": spend_tpl, "b": spend_tpl}
    assert len(suite["trials"]) == 2
    assert all(r["ok"] and r["killed"] is None for r in suite["trials"])
    assert len(suite["not_run"]) == 10
    assert suite["spent_dollars"] == pytest.approx(0.08)

    slow_tpl = f'{py} -c "import json, time; time.sleep(0.8); print(json.dumps(dict(ok=True, dollars=0.01)))"'
    suite_w = run_suite(
        tasks,
        {"a": slow_tpl},
        k=2,
        caps={
            "run_dollars": 0.05,
            "run_seconds": 3.0,
            "suite_dollars": 10.0,
            "suite_seconds": 3.6,
        },
        run_dir=tmp_path / "run_s",
    )
    assert suite_w["stopped"] == "suite_seconds"
    assert len(suite_w["trials"]) == 1
    assert suite_w["trials"][0]["ok"] is True
    assert suite_w["trials"][0]["killed"] is None
    assert len(suite_w["not_run"]) == 5
    assert suite_w["elapsed_seconds"] < 3.6


def test_cli_report_json_records_caps_full_commands_and_persists_trial_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_claude = bin_dir / "claude"
    fake_claude.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "print('claude-stderr-line', file=sys.stderr, flush=True)\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': 'claude-opus-5-6'}), flush=True)\n"
        "print(json.dumps({'type': 'assistant', 'message': {'id': 'm1', 'model': 'claude-opus-5-6', 'content': [{'type': 'tool_use', 'name': 'Read'}], 'usage': {'input_tokens': 10, 'output_tokens': 4}}}), flush=True)\n"
        "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'total_cost_usd': 0.02, 'modelUsage': {'claude-opus-5-6': {'inputTokens': 10, 'cacheCreationInputTokens': 0, 'outputTokens': 4, 'cacheReadInputTokens': 0}}}), flush=True)\n"
    )
    fake_claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty_claude"))

    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(
        json.dumps(
            [{"id": "t1", "repo": str(repo), "ref": sha, "prompt": "fix data.txt", "check": "true"}]
        )
    )
    py = shlex.quote(sys.executable)
    claude_tpl = (
        f"{py} -m eval.arms claude --model claude-opus-5-6 --setting-sources '' --strict-mcp-config"
    )
    custom_tpl = (
        f"{py} -c \"import json, sys; print('custom-err', file=sys.stderr); "
        'print(json.dumps(dict(ok=True, model=sys.argv[1], dollars=0.01)))" {id}'
    )
    monkeypatch.chdir(tmp_path)
    run_dir = (tmp_path / "artifacts").resolve()
    out_file = tmp_path / "out" / "report.json"
    eval_main(
        [
            "--tasks",
            str(tasks_file),
            "--arm",
            f"claude-empty={claude_tpl}",
            "--arm",
            f"custom={custom_tpl}",
            "-k",
            "1",
            "--run-dollars",
            "5",
            "--run-seconds",
            "30",
            "--suite-dollars",
            "40",
            "--suite-seconds",
            "300",
            "--run-dir",
            "artifacts",
            "--out",
            str(out_file),
        ]
    )
    report = json.loads(out_file.read_text())
    expected_caps = {
        "run_dollars": 5.0,
        "run_seconds": 30.0,
        "suite_dollars": 40.0,
        "suite_seconds": 300.0,
    }
    assert report["suite"]["caps"] == expected_caps
    assert report["suite"]["run_dir"] == str(run_dir)
    assert report["suite"]["arms"] == {"claude-empty": claude_tpl, "custom": custom_tpl}

    claude_trial, custom_trial = report["suite"]["trials"]
    assert claude_trial["command"] == claude_tpl
    assert claude_trial["arm_command"] == claude_tpl
    cl_stream = Path(claude_trial["stream_path"])
    cl_stderr = Path(claude_trial["stderr_path"])
    assert cl_stream.is_relative_to(run_dir)
    assert cl_stderr.is_relative_to(run_dir)
    cl_events = [json.loads(s) for s in cl_stream.read_text().splitlines()]
    assert [e["type"] for e in cl_events[:-1]] == ["system", "assistant", "result"]
    assert cl_events[-1]["dollars"] == pytest.approx(0.02)
    assert "claude-stderr-line" in cl_stderr.read_text()

    assert custom_trial["command"] == custom_tpl
    assert custom_trial["arm_command"].endswith(" t1")
    assert Path(custom_trial["stream_path"]).is_relative_to(run_dir)
    assert json.loads(Path(custom_trial["stream_path"]).read_text().strip())["model"] == "t1"
    assert "custom-err" in Path(custom_trial["stderr_path"]).read_text()

    stdout_lines = capsys.readouterr().out.strip().splitlines()
    page_file = run_dir / "report.page.json"
    assert page_file.is_file()
    assert stdout_lines[0].startswith("| arm | model | pass^1 |")
    assert stdout_lines[-1] == f"page: {page_file}"
    page = json.loads(page_file.read_text())
    assert page["glance"]["tone"] == "good"
    assert page["blocks"][0]["kind"] == "table"
    assert [row[0] for row in page["blocks"][0]["rows"]] == ["claude-empty", "custom"]
    dol_chart = next(b for b in page["blocks"] if b.get("title") == "Median dollars")
    assert dol_chart["data"] == [
        {"x": "claude-empty", "y": 0.02},
        {"x": "custom", "y": 0.01},
    ]

    # Killed arm in CLI produces a warn page beside the Markdown report
    killed_tpl = (
        f"{py} -c \"import json; print(json.dumps(dict(ok=False, dollars=0.9, killed='dollars')))\""
    )
    kill_dir = (tmp_path / "killed_artifacts").resolve()
    eval_main(
        [
            "--tasks",
            str(tasks_file),
            "--arm",
            f"ok={custom_tpl}",
            "--arm",
            f"over={killed_tpl}",
            "-k",
            "1",
            "--run-dollars",
            "0.5",
            "--run-seconds",
            "30",
            "--suite-dollars",
            "5",
            "--suite-seconds",
            "300",
            "--run-dir",
            str(kill_dir),
        ]
    )
    kill_out = capsys.readouterr().out.strip().splitlines()
    kill_page_file = kill_dir / "report.page.json"
    assert kill_out[-1] == f"page: {kill_page_file}"
    kill_page = json.loads(kill_page_file.read_text())
    assert kill_page["glance"]["tone"] == "warn"
    ok_row, over_row = kill_page["blocks"][0]["rows"]
    assert isinstance(ok_row, list) and ok_row[0] == "ok"
    assert (
        isinstance(over_row, dict) and over_row["tone"] == "warn" and over_row["cells"][0] == "over"
    )

    with pytest.raises(SystemExit):
        eval_main(
            [
                "--tasks",
                str(tasks_file),
                "--arm",
                f"custom={custom_tpl}",
                "-k",
                "1",
                "--run-dollars",
                "5",
                "--run-seconds",
                "30",
                "--suite-dollars",
                "40",
                "--suite-seconds",
                "300",
                "--out",
                str(tmp_path / "default_out" / "r2.json"),
            ]
        )


def test_stream_api_seconds_pi_and_claude_variants() -> None:
    end_ts = datetime(2026, 12, 28, 10, 0, 30, tzinfo=UTC).timestamp()
    pi_events = [
        json.dumps({"type": "session", "timestamp": "2026-12-28T10:00:00.000Z"}),
        json.dumps(
            {
                "type": "message_start",
                "message": {"role": "assistant", "timestamp": 1798452001000},
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {"role": "assistant", "timestamp": 1798452001000, "durationMs": 4000},
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {"role": "toolResult", "timestamp": 1798452005000, "durationMs": 9000},
            }
        ),
        json.dumps(
            {
                "type": "turn_end",
                "message": {"role": "assistant", "timestamp": 1798452001000, "durationMs": 4000},
            }
        ),
        json.dumps({"type": "tool_execution_end", "durationMs": 10000}),
        json.dumps({"type": "auto_retry_start", "delayMs": 5000}),
        json.dumps(
            {
                "type": "message_start",
                "message": {"role": "assistant", "timestamp": 1798452020000},
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {"role": "assistant", "timestamp": 1798452020000, "durationMs": 3500},
            }
        ),
    ]
    assert stream_api_seconds(pi_events, end_ts) == pytest.approx(7.5)

    pi_parallel = [
        json.dumps(
            {
                "type": "message_end",
                "message": {"role": "assistant", "timestamp": 1798452001000, "durationMs": 4000},
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {"role": "assistant", "timestamp": 1798452001000, "durationMs": 3500},
            }
        ),
    ]
    assert stream_api_seconds(pi_parallel, end_ts) == pytest.approx(7.5)

    pi_mid_kill = [
        json.dumps(
            {
                "type": "message_start",
                "message": {"role": "assistant", "timestamp": 1798452001000},
            }
        ),
        json.dumps(
            {
                "type": "message_end",
                "message": {"role": "assistant", "timestamp": 1798452001000, "durationMs": 2000},
            }
        ),
        json.dumps(
            {
                "type": "message_start",
                "message": {"role": "assistant", "timestamp": 1798452010000},
            }
        ),
    ]
    assert stream_api_seconds(pi_mid_kill, end_ts) == pytest.approx(22.0)

    cl_result = [
        json.dumps({"type": "system", "subtype": "init"}),
        json.dumps({"type": "result", "subtype": "success", "duration_api_ms": 1646}),
    ]
    assert stream_api_seconds(cl_result, end_ts) == pytest.approx(1.646)
    assert stream_api_seconds(
        [json.dumps({"type": "result", "subtype": "error", "duration_api_ms": 0})], end_ts
    ) == pytest.approx(0.0)

    cl_killed = [
        json.dumps({"type": "system", "subtype": "init", "timestamp": "2026-12-28T10:00:00.000Z"}),
        json.dumps({"type": "assistant", "timestamp": "2026-12-28T10:00:03.000Z"}),
        json.dumps({"type": "user", "timestamp": "2026-12-28T10:00:25.000Z"}),
    ]
    assert stream_api_seconds(cl_killed, end_ts) is None

    assert stream_api_seconds([json.dumps({"ok": True, "dollars": 0.01})], end_ts) is None


def test_run_trial_derives_api_seconds_and_cache_write_from_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_pi = bin_dir / "pi"
    fake_pi.write_text(
        f"#!{sys.executable}\n"
        "import json, time\n"
        "t0 = int(time.time() * 1000)\n"
        "print(json.dumps({'type': 'message_start', 'message': {'role': 'assistant', 'timestamp': t0}}), flush=True)\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'claude-opus-5-6', 'stopReason': 'toolUse', 'timestamp': t0, 'durationMs': 30000, 'usage': {'input': 40, 'cacheWrite': 1500, 'output': 20, 'cacheRead': 100, 'cost': {'cacheWrite': 0.0075, 'total': 0.02}}}}), flush=True)\n"
        "print(json.dumps({'type': 'message_end', 'message': {'role': 'assistant', 'model': 'claude-opus-5-6', 'stopReason': 'stop', 'timestamp': t0, 'durationMs': 25000, 'usage': {'input': 60, 'cacheWrite': 2500, 'output': 30, 'cacheRead': 100, 'cost': {'cacheWrite': 0.0125, 'total': 0.03}}}}), flush=True)\n"
    )
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "empty_agent"))
    task = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
    run_dir = tmp_path / "run"
    tpl = f"{shlex.quote(sys.executable)} -m eval.arms pi --model claude-opus-5-6"
    rec = run_trial("pi", tpl, task, 0, max_dollars=1.0, max_seconds=10.0, run_dir=run_dir)
    assert rec["ok"] is True
    assert rec["api_seconds"] == pytest.approx(55.0)
    assert rec["api_seconds"] > rec["seconds"]
    assert rec["cache_write_tokens"] == 4000
    assert rec["cache_write_dollars"] == pytest.approx(0.02)

    custom_tpl = f'{shlex.quote(sys.executable)} -c "import json; print(json.dumps(dict(ok=True, dollars=0.01)))"'
    rec_c = run_trial(
        "custom", custom_tpl, task, 0, max_dollars=1.0, max_seconds=10.0, run_dir=run_dir
    )
    assert rec_c["api_seconds"] is None


def test_run_suite_alternates_arm_order_per_task_and_repeat(tmp_path: Path) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    tasks = [
        {"id": f"t{i}", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
        for i in range(3)
    ]
    py = shlex.quote(sys.executable)
    tpl = f'{py} -c "import json; print(json.dumps(dict(ok=True, dollars=0.01)))"'
    caps = {
        "run_dollars": 0.05,
        "run_seconds": 10.0,
        "suite_dollars": 10.0,
        "suite_seconds": 60.0,
    }
    suite = run_suite(tasks, {"a": tpl, "b": tpl}, k=2, caps=caps, run_dir=tmp_path / "run2")
    assert list(suite["arms"]) == ["a", "b"]
    order = [(r["trial"], r["task"], r["arm"]) for r in suite["trials"]]
    assert order == [
        (0, "t0", "a"),
        (0, "t0", "b"),
        (0, "t1", "b"),
        (0, "t1", "a"),
        (0, "t2", "a"),
        (0, "t2", "b"),
        (1, "t0", "b"),
        (1, "t0", "a"),
        (1, "t1", "a"),
        (1, "t1", "b"),
        (1, "t2", "b"),
        (1, "t2", "a"),
    ]

    suite3 = run_suite(
        tasks, {"a": tpl, "b": tpl, "c": tpl}, k=1, caps=caps, run_dir=tmp_path / "run3"
    )
    assert list(suite3["arms"]) == ["a", "b", "c"]
    assert [(r["task"], r["arm"]) for r in suite3["trials"]] == [
        ("t0", "a"),
        ("t0", "b"),
        ("t0", "c"),
        ("t1", "b"),
        ("t1", "c"),
        ("t1", "a"),
        ("t2", "c"),
        ("t2", "a"),
        ("t2", "b"),
    ]


def test_run_trial_preserves_extra_arm_fields_without_overwriting_builtins(tmp_path: Path) -> None:
    repo, sha, _ = _make_repo(tmp_path)
    run_dir = (tmp_path / "run").resolve()
    py = shlex.quote(sys.executable)
    payload = {
        "ok": True,
        "dollars": 0.01,
        "model": "m-wrap",
        "driver": "custom",
        "host": "remote",
        "effort": "high",
        "turns": 4,
        "wakes": 2,
        "arm": "spoof-arm",
        "command": "spoof-cmd",
        "arm_command": "spoof-arm-cmd",
        "task": "spoof-task",
        "trial": 99,
        "seconds": 999.0,
        "api_seconds": 999.0,
        "stderr": "spoof-stderr",
        "stream_path": "/spoof/stream",
        "stderr_path": "/spoof/stderr",
        "check_rc": 0,
        "check_timed_out": True,
        "check_output": "spoof-check",
    }
    arm_script = tmp_path / "wrap.py"
    arm_script.write_text(
        f"import json, sys\nprint('real-err', file=sys.stderr)\nprint(json.dumps({payload!r}))\n"
    )
    tpl = f"{py} {shlex.quote(str(arm_script))}"
    task = {
        "id": "t1",
        "repo": str(repo),
        "ref": sha,
        "prompt": "p",
        "check": "echo check-fail; exit 1",
    }
    rec = run_trial("wrap", tpl, task, 0, max_dollars=1.0, max_seconds=10.0, run_dir=run_dir)
    assert rec["driver"] == "custom"
    assert rec["host"] == "remote"
    assert rec["effort"] == "high"
    assert rec["turns"] == 4
    assert rec["wakes"] == 2
    assert rec["model"] == "m-wrap"
    assert rec["arm"] == "wrap"
    assert rec["command"] == tpl
    assert rec["arm_command"] == tpl
    assert rec["task"] == "t1"
    assert rec["trial"] == 0
    assert rec["ok"] is False
    assert rec["seconds"] < 10.0
    assert rec["api_seconds"] is None
    assert "real-err" in rec["stderr"]
    assert Path(rec["stream_path"]).is_relative_to(run_dir)
    assert Path(rec["stderr_path"]).is_relative_to(run_dir)
    assert rec["check_rc"] == 1
    assert rec["check_timed_out"] is False
    assert "check-fail" in rec["check_output"]

    over_script = tmp_path / "over.py"
    over_script.write_text(
        "import json\nprint(json.dumps({'ok': True, 'dollars': 0.5, 'killed': None, 'turns': 7}))\n"
    )
    over_tpl = f"{py} {shlex.quote(str(over_script))}"
    rec_over = run_trial(
        "wrap",
        over_tpl,
        task | {"check": "true"},
        1,
        max_dollars=0.1,
        max_seconds=10.0,
        run_dir=run_dir,
    )
    assert rec_over["killed"] == "dollars"
    assert rec_over["ok"] is False
    assert rec_over["turns"] == 7
