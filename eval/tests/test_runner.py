import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import pytest

from eval.runner import run_suite, run_trial


def _make_repo(tmp_path: Path) -> tuple[Path, str]:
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
    subprocess.run([*git, "checkout", "-q", "main"], check=True)
    return repo, sha


def _assert_dead(pid: int, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)
    pytest.fail(f"process {pid} is still alive")


def test_grading_pass_fail_isolation_and_branch_ref(tmp_path: Path) -> None:
    repo, sha = _make_repo(tmp_path)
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
    rec = run_trial("a", pass_tpl, task, 0, max_dollars=1.0, max_seconds=10.0)
    assert rec["ok"] is True
    assert rec["command"] == pass_tpl
    assert rec["model"] == "m-test"
    assert rec["input_tokens"] == 10
    assert rec["output_tokens"] == 5
    assert rec["cache_read_tokens"] == 2
    assert rec["dollars"] == pytest.approx(0.01)
    assert rec["killed"] is None
    assert (repo / "data.txt").read_text() == "initial\n"

    sentinel.unlink()
    no_edit_tpl = f'{py} -c "import json; print(json.dumps(dict(ok=True, dollars=0.01)))"'
    rec_fail = run_trial("a", no_edit_tpl, task, 0, max_dollars=1.0, max_seconds=10.0)
    assert rec_fail["ok"] is False
    assert sentinel.exists()

    sentinel.unlink()
    arm_fail_tpl = f'{py} -c "import json; print(json.dumps(dict(ok=False, dollars=0.01)))"'
    rec_arm_fail = run_trial("a", arm_fail_tpl, task, 0, max_dollars=1.0, max_seconds=10.0)
    assert rec_arm_fail["ok"] is False
    assert not sentinel.exists()

    alt_task = task | {"ref": "alt", "check": '[ "$(cat data.txt)" = alt ]'}
    rec_alt = run_trial("a", no_edit_tpl, alt_task, 0, max_dollars=1.0, max_seconds=10.0)
    assert rec_alt["ok"] is True


def test_wall_budget_kill_and_no_orphaned_children(tmp_path: Path) -> None:
    repo, sha = _make_repo(tmp_path)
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
    rec = run_trial("a", tpl, task, 0, max_dollars=1.0, max_seconds=0.8)
    assert rec["ok"] is False
    assert rec["killed"] == "wall"
    assert pidfile.exists()
    _assert_dead(int(pidfile.read_text()))


def test_normal_exit_kills_detached_background_children(tmp_path: Path) -> None:
    repo, sha = _make_repo(tmp_path)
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
    rec = run_trial("a", tpl, task, 0, max_dollars=1.0, max_seconds=5.0)
    assert rec["ok"] is True
    assert child_pid.exists() and grandchild_pid.exists()
    _assert_dead(int(child_pid.read_text()))
    _assert_dead(int(grandchild_pid.read_text()))


def test_nested_arm_sigterm_kills_inner_pgid_and_preserves_partial_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sha = _make_repo(tmp_path)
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
    task = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
    tpl = f"{shlex.quote(sys.executable)} -m eval.arms pi"
    rec = run_trial("pi", tpl, task, 0, max_dollars=1.0, max_seconds=1.5)
    assert rec["ok"] is False
    assert rec["killed"] == "wall"
    assert rec["model"] == "m-pi"
    assert rec["dollars"] == pytest.approx(0.04)
    assert rec["input_tokens"] == 123
    assert pidfile.exists()
    _assert_dead(int(pidfile.read_text()))


def test_dollar_budget_kill_mid_run(tmp_path: Path) -> None:
    repo, sha = _make_repo(tmp_path)
    pidfile = tmp_path / "spender.pid"
    arm_script = tmp_path / "spender.py"
    arm_script.write_text(
        "import json, os, signal, sys\n"
        "from pathlib import Path\n"
        "Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        "print(json.dumps({'dollars': 0.02}), flush=True)\n"
        "print(json.dumps({'dollars': 0.08}), flush=True)\n"
        "signal.pause()\n"
    )
    task = {"id": "t1", "repo": str(repo), "ref": sha, "prompt": "p", "check": "true"}
    tpl = (
        f"{shlex.quote(sys.executable)} {shlex.quote(str(arm_script))} {shlex.quote(str(pidfile))}"
    )
    rec = run_trial("a", tpl, task, 0, max_dollars=0.05, max_seconds=10.0)
    assert rec["ok"] is False
    assert rec["killed"] == "dollars"
    assert rec["dollars"] == pytest.approx(0.08)
    assert rec["seconds"] < 5.0
    _assert_dead(int(pidfile.read_text()))


def test_suite_dollar_and_wall_budgets(tmp_path: Path) -> None:
    repo, sha = _make_repo(tmp_path)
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
        run_dollars=0.5,
        run_seconds=10.0,
        suite_dollars=0.10,
        suite_seconds=60.0,
    )
    assert suite["stopped"] == "suite_dollars"
    assert suite["arms"] == {"a": spend_tpl, "b": spend_tpl}
    assert len(suite["trials"]) == 3
    assert [r["ok"] for r in suite["trials"]] == [True, True, False]
    assert suite["trials"][2]["killed"] == "dollars"
    assert suite["spent_dollars"] == pytest.approx(0.12)

    slow_tpl = f'{py} -c "import json, time; time.sleep(0.4); print(json.dumps(dict(ok=True, dollars=0.01)))"'
    suite_w = run_suite(
        tasks,
        {"a": slow_tpl},
        k=2,
        run_dollars=1.0,
        run_seconds=5.0,
        suite_dollars=10.0,
        suite_seconds=0.5,
    )
    assert suite_w["stopped"] == "suite_seconds"
    assert len(suite_w["trials"]) < 6
