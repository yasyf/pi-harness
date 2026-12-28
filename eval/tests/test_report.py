from pathlib import Path

import pytest

from eval.report import (
    arm_flip_rate,
    count_loc,
    format_report,
    pair_flip,
    pass_pow_k,
    rerun_flip_rate,
    summarize,
)


def test_pass_pow_k() -> None:
    outcomes = {"a": [True, True, True], "b": [True, False, True], "c": [False, False, False]}
    assert pass_pow_k(outcomes, 1) == pytest.approx(5 / 9)
    assert pass_pow_k(outcomes, 2) == pytest.approx(4 / 9)
    assert pass_pow_k(outcomes, 3) == pytest.approx(1 / 3)
    assert pass_pow_k(outcomes, 4) == pytest.approx(0.0)
    assert pass_pow_k({"a": [True, True], "b": [True]}, 2) == pytest.approx(0.5)
    assert pass_pow_k({}, 2) is None


def test_flip_rates() -> None:
    assert pair_flip({"t1": True, "t2": False}, {"t1": True, "t2": True}) == pytest.approx(0.5)
    assert pair_flip({"t1": True}, {"t2": False}) is None
    runs = [{"t1": True, "t2": True}, {"t1": True, "t2": False}, {"t1": False, "t2": False}]
    assert rerun_flip_rate(runs[:1]) is None
    assert rerun_flip_rate(runs) == pytest.approx(2 / 3)
    base = [{"t1": True, "t2": True}, {"t1": True, "t2": True}]
    cand = [{"t1": True, "t2": False}, {"t1": False, "t2": False}]
    assert arm_flip_rate(cand, base) == pytest.approx(0.75)


def test_count_loc(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\ny = 2\nz = 3\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.ts").write_text("export const a = 1\nexport const b = 2\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("a\n" * 10)
    (tmp_path / "test_root.py").write_text("a\n" * 10)
    (tmp_path / "x_test.go").write_text("a\n" * 10)
    (tmp_path / "x.test.ts").write_text("a\n" * 10)
    (tmp_path / "README.md").write_text("a\n" * 10)
    assert count_loc(tmp_path) == 5
    assert count_loc(tmp_path / "a.py") == 3


def test_summarize_and_format(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "mod.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\n")
    suite = {
        "k": 2,
        "arms": {"base": "python -m eval.arms pi", "cand": "python -m eval.arms claude"},
        "tasks": ["t1", "t2"],
        "spent_dollars": 0.14,
        "elapsed_seconds": 12.5,
        "stopped": "suite_dollars",
        "trials": [
            {
                "arm": "base",
                "command": "python -m eval.arms pi",
                "model": "m-pi",
                "task": "t1",
                "trial": 0,
                "ok": True,
                "seconds": 2.0,
                "input_tokens": 100,
                "output_tokens": 20,
                "cache_read_tokens": 50,
                "dollars": 0.02,
                "killed": None,
            },
            {
                "arm": "base",
                "command": "python -m eval.arms pi",
                "model": "m-pi",
                "task": "t2",
                "trial": 0,
                "ok": False,
                "seconds": 4.0,
                "input_tokens": 200,
                "output_tokens": 40,
                "cache_read_tokens": 100,
                "dollars": 0.04,
                "killed": "wall",
            },
            {
                "arm": "base",
                "command": "python -m eval.arms pi",
                "model": "m-pi",
                "task": "t1",
                "trial": 1,
                "ok": True,
                "seconds": 6.0,
                "input_tokens": 300,
                "output_tokens": 60,
                "cache_read_tokens": 150,
                "dollars": 0.06,
                "killed": None,
            },
            {
                "arm": "base",
                "command": "python -m eval.arms pi",
                "model": "m-pi",
                "task": "t2",
                "trial": 1,
                "ok": True,
                "seconds": 8.0,
                "input_tokens": 400,
                "output_tokens": 80,
                "cache_read_tokens": 200,
                "dollars": 0.08,
                "killed": None,
            },
            {
                "arm": "cand",
                "command": "python -m eval.arms claude",
                "model": "m-claude",
                "task": "t1",
                "trial": 0,
                "ok": True,
                "seconds": 1.0,
                "input_tokens": 80,
                "output_tokens": 10,
                "cache_read_tokens": 40,
                "dollars": 0.01,
                "killed": None,
            },
            {
                "arm": "cand",
                "command": "python -m eval.arms claude",
                "model": "m-claude",
                "task": "t2",
                "trial": 0,
                "ok": True,
                "seconds": 3.0,
                "input_tokens": 120,
                "output_tokens": 30,
                "cache_read_tokens": 60,
                "dollars": 0.03,
                "killed": None,
            },
            {
                "arm": "cand",
                "command": "python -m eval.arms claude",
                "model": "m-claude",
                "task": "t1",
                "trial": 1,
                "ok": True,
                "seconds": 5.0,
                "input_tokens": 160,
                "output_tokens": 50,
                "cache_read_tokens": 80,
                "dollars": 0.05,
                "killed": None,
            },
            {
                "arm": "cand",
                "command": "python -m eval.arms claude",
                "model": "m-claude",
                "task": "t2",
                "trial": 1,
                "ok": True,
                "seconds": 7.0,
                "input_tokens": 200,
                "output_tokens": 70,
                "cache_read_tokens": 100,
                "dollars": 0.07,
                "killed": None,
            },
        ],
    }
    summary = summarize(suite, pkg)
    assert summary["loc"] == 4
    base_row, cand_row = summary["arms"]
    assert base_row["command"] == "python -m eval.arms pi"
    assert base_row["model"] == "m-pi"
    assert base_row["incomplete_tasks"] == []
    assert base_row["pass_1"] == pytest.approx(0.75)
    assert base_row["pass_k"] == pytest.approx(0.5)
    assert base_row["flip_rate"] is None
    assert base_row["rerun_flip_rate"] == pytest.approx(0.5)
    assert base_row["median_seconds"] == pytest.approx(5.0)
    assert base_row["median_input_tokens"] == pytest.approx(250.0)
    assert base_row["killed"] == 1
    assert cand_row["command"] == "python -m eval.arms claude"
    assert cand_row["model"] == "m-claude"
    assert cand_row["pass_1"] == pytest.approx(1.0)
    assert cand_row["pass_k"] == pytest.approx(1.0)
    assert cand_row["flip_rate"] == pytest.approx(0.25)
    assert cand_row["rerun_flip_rate"] == pytest.approx(0.0)
    assert cand_row["total_dollars"] == pytest.approx(0.16)
    text = format_report(summary)
    assert "| arm | model | pass^1 | pass^2 | flip | rerun |" in text
    assert "| base | m-pi | 75.0% | 50.0% | - | 50.0% |" in text
    assert "| cand | m-claude | 100.0% | 100.0% | 25.0% | 0.0% |" in text
    assert f"loc({pkg})=4" in text
    assert "stopped=suite_dollars" in text
    assert "arm base (m-pi): python -m eval.arms pi" in text
    assert "arm cand (m-claude): python -m eval.arms claude" in text


def test_incomplete_tasks_counted_as_failures_and_reported_by_name() -> None:
    suite = {
        "k": 2,
        "arms": {"base": "cmd-a"},
        "tasks": ["alpha", "beta", "gamma"],
        "spent_dollars": 0.05,
        "elapsed_seconds": 3.0,
        "stopped": "suite_dollars",
        "trials": [
            {
                "arm": "base",
                "command": "cmd-a",
                "model": "m1",
                "task": "alpha",
                "trial": 0,
                "ok": True,
                "seconds": 1.0,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "dollars": 0.02,
                "killed": None,
            },
            {
                "arm": "base",
                "command": "cmd-a",
                "model": "m1",
                "task": "alpha",
                "trial": 1,
                "ok": True,
                "seconds": 1.0,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "dollars": 0.02,
                "killed": None,
            },
            {
                "arm": "base",
                "command": "cmd-a",
                "model": "m1",
                "task": "beta",
                "trial": 0,
                "ok": True,
                "seconds": 1.0,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "dollars": 0.01,
                "killed": None,
            },
        ],
    }
    summary = summarize(suite)
    row = summary["arms"][0]
    assert row["pass_1"] == pytest.approx(2 / 3)
    assert row["pass_k"] == pytest.approx(1 / 3)
    assert row["incomplete_tasks"] == ["beta", "gamma"]
    text = format_report(summary)
    assert "incomplete base (<2 trials): beta, gamma" in text
