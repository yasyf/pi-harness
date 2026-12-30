from pathlib import Path

import pytest

from eval.report import _usd, count_loc, flip_rate, format_report, pass_pow_k, report_page, summarize


def test_pass_pow_k() -> None:
    outcomes = {"a": [True, True, True], "b": [True, False, True], "c": [False, False, False]}
    assert pass_pow_k(outcomes, 1) == pytest.approx(5 / 9)
    assert pass_pow_k(outcomes, 2) == pytest.approx(4 / 9)
    assert pass_pow_k(outcomes, 3) == pytest.approx(1 / 3)
    assert pass_pow_k(outcomes, 4) is None
    assert pass_pow_k({"a": [True, True], "b": [True]}, 2) == pytest.approx(1.0)
    assert pass_pow_k({"a": [True], "b": []}, 1) == pytest.approx(1.0)
    assert pass_pow_k({}, 2) is None


def test_flip_rate() -> None:
    assert flip_rate([{"t1": True, "t2": False}], [{"t1": True, "t2": True}]) == pytest.approx(0.5)
    assert flip_rate([{"t1": True}], [{"t2": False}]) is None
    runs = [{"t1": True, "t2": True}, {"t1": True, "t2": False}, {"t1": False, "t2": False}]
    assert flip_rate(runs[:1]) is None
    assert flip_rate(runs) == pytest.approx(2 / 3)
    base = [{"t1": True, "t2": True}, {"t1": True, "t2": True}]
    cand = [{"t1": True, "t2": False}, {"t1": False, "t2": False}]
    assert flip_rate(cand, base) == pytest.approx(0.75)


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
        "run_dir": str(tmp_path / "run"),
        "caps": {
            "run_dollars": 5.0,
            "run_seconds": 1200.0,
            "suite_dollars": 40.0,
            "suite_seconds": 14400.0,
        },
        "arms": {"base": "python -m eval.arms pi", "cand": "python -m eval.arms claude"},
        "tasks": ["t1", "t2"],
        "spent_dollars": 0.36,
        "elapsed_seconds": 12.5,
        "stopped": None,
        "trials": [
            {
                "arm": "base",
                "command": "python -m eval.arms pi",
                "model": "m-shared",
                "task": "t1",
                "trial": 0,
                "ok": True,
                "seconds": 2.0,
                "api_seconds": 1.5,
                "input_tokens": 100,
                "output_tokens": 20,
                "cache_read_tokens": 50,
                "cache_write_tokens": 40,
                "cache_write_dollars": 0.01,
                "dollars": 0.02,
                "killed": None,
            },
            {
                "arm": "base",
                "command": "python -m eval.arms pi",
                "model": "m-shared",
                "task": "t2",
                "trial": 0,
                "ok": False,
                "seconds": 4.0,
                "api_seconds": 3.0,
                "input_tokens": 200,
                "output_tokens": 40,
                "cache_read_tokens": 100,
                "cache_write_tokens": 80,
                "cache_write_dollars": 0.02,
                "dollars": 0.04,
                "killed": None,
            },
            {
                "arm": "base",
                "command": "python -m eval.arms pi",
                "model": "m-shared",
                "task": "t1",
                "trial": 1,
                "ok": True,
                "seconds": 6.0,
                "api_seconds": 4.5,
                "input_tokens": 300,
                "output_tokens": 60,
                "cache_read_tokens": 150,
                "cache_write_tokens": 120,
                "cache_write_dollars": 0.03,
                "dollars": 0.06,
                "killed": None,
            },
            {
                "arm": "base",
                "command": "python -m eval.arms pi",
                "model": "m-shared",
                "task": "t2",
                "trial": 1,
                "ok": True,
                "seconds": 8.0,
                "api_seconds": 6.0,
                "input_tokens": 400,
                "output_tokens": 80,
                "cache_read_tokens": 200,
                "cache_write_tokens": 160,
                "cache_write_dollars": 0.04,
                "dollars": 0.08,
                "killed": None,
            },
            {
                "arm": "cand",
                "command": "python -m eval.arms claude",
                "model": "m-shared",
                "task": "t1",
                "trial": 0,
                "ok": True,
                "seconds": 1.0,
                "api_seconds": 0.8,
                "input_tokens": 80,
                "output_tokens": 10,
                "cache_read_tokens": 40,
                "cache_write_tokens": 10,
                "cache_write_dollars": 0.002,
                "dollars": 0.01,
                "killed": None,
            },
            {
                "arm": "cand",
                "command": "python -m eval.arms claude",
                "model": "m-shared",
                "task": "t2",
                "trial": 0,
                "ok": False,
                "seconds": 3.0,
                "api_seconds": 2.2,
                "input_tokens": 120,
                "output_tokens": 30,
                "cache_read_tokens": 60,
                "cache_write_tokens": 30,
                "cache_write_dollars": 0.006,
                "dollars": 0.03,
                "killed": "wall",
            },
            {
                "arm": "cand",
                "command": "python -m eval.arms claude",
                "model": "m-shared",
                "task": "t1",
                "trial": 1,
                "ok": True,
                "seconds": 5.0,
                "api_seconds": 3.8,
                "input_tokens": 160,
                "output_tokens": 50,
                "cache_read_tokens": 80,
                "cache_write_tokens": 50,
                "cache_write_dollars": 0.01,
                "dollars": 0.05,
                "killed": None,
            },
            {
                "arm": "cand",
                "command": "python -m eval.arms claude",
                "model": "m-shared",
                "task": "t2",
                "trial": 1,
                "ok": True,
                "seconds": 7.0,
                "api_seconds": 5.2,
                "input_tokens": 200,
                "output_tokens": 70,
                "cache_read_tokens": 100,
                "cache_write_tokens": 70,
                "cache_write_dollars": 0.014,
                "dollars": 0.07,
                "killed": None,
            },
        ],
    }
    summary = summarize(suite, pkg)
    assert summary["loc"] == 4
    base_row, cand_row = summary["arms"]
    assert base_row["command"] == "python -m eval.arms pi"
    assert base_row["model"] == "m-shared"
    assert base_row["incomplete_tasks"] == []
    assert base_row["pass_1"] == pytest.approx(0.75)
    assert base_row["pass_k"] == pytest.approx(0.5)
    assert base_row["killed"] == 0
    assert base_row["not_run"] == 0
    assert base_row["flip_rate"] is None
    assert base_row["rerun_flip_rate"] == pytest.approx(0.5)
    assert base_row["median_seconds"] == pytest.approx(5.0)
    assert base_row["median_api_seconds"] == pytest.approx(3.75)
    assert base_row["median_input_tokens"] == pytest.approx(250.0)
    assert base_row["median_cache_write_tokens"] == pytest.approx(100.0)
    assert base_row["cache_write_dollars"] == pytest.approx(0.10)
    assert base_row["cache_write_dollar_share"] == pytest.approx(0.5)
    assert cand_row["graded"] == 3
    assert cand_row["killed"] == 1
    assert cand_row["not_run"] == 0
    assert cand_row["pass_1"] == pytest.approx(1.0)
    assert cand_row["pass_k"] == pytest.approx(1.0)
    assert cand_row["incomplete_tasks"] == ["t2"]
    assert cand_row["flip_rate"] == pytest.approx(0.125)
    assert cand_row["rerun_flip_rate"] == pytest.approx(0.0)
    assert cand_row["median_api_seconds"] == pytest.approx(3.0)
    assert cand_row["median_cache_write_tokens"] == pytest.approx(40.0)
    assert cand_row["cache_write_dollars"] == pytest.approx(0.032)
    assert cand_row["cache_write_dollar_share"] == pytest.approx(0.2)
    assert cand_row["total_dollars"] == pytest.approx(0.16)
    text = format_report(summary)
    table_lines = [line for line in text.splitlines() if line.startswith("|")]
    assert len({line.count("|") for line in table_lines}) == 1
    assert "| arm | model | pass^1 | pass^2 | killed | not_run | flip | rerun |" in text
    assert "| med_s | med_api | med_in | med_out | med_cache | med_cw | cw_$% |" in text
    assert "| base | m-shared | 75.0% | 50.0% | 0 | 0 | - | 50.0% |" in text
    assert "| 5.0s | 3.8s | 250 | 50 | 125 | 100 | 50.0% | $0.0500 | $0.2000 |" in text
    assert "| cand | m-shared | 100.0% | 100.0% | 1 | 0 | 12.5% | 0.0% |" in text
    assert "| 4.0s | 3.0s | 140 | 40 | 70 | 40 | 20.0% | $0.0400 | $0.1600 |" in text
    assert f"loc({pkg})=4" in text
    assert "arm base (m-shared): python -m eval.arms pi" in text
    assert "arm cand (m-shared): python -m eval.arms claude" in text
    assert "incomplete cand (<2 graded): t2" in text


def test_killed_and_not_run_never_counted_as_failures() -> None:
    suite = {
        "k": 2,
        "arms": {"base": "cmd-a", "all_killed": "cmd-b"},
        "tasks": ["alpha", "beta", "gamma"],
        "spent_dollars": 0.15,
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
            {
                "arm": "base",
                "command": "cmd-a",
                "model": "m1",
                "task": "beta",
                "trial": 1,
                "ok": False,
                "seconds": 1.0,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "dollars": 0.05,
                "killed": "dollars",
            },
            {
                "arm": "all_killed",
                "command": "cmd-b",
                "model": "m1",
                "task": "alpha",
                "trial": 0,
                "ok": False,
                "seconds": 1.0,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "dollars": 0.05,
                "killed": "wall",
            },
        ],
    }
    summary = summarize(suite)
    base_row, killed_row = summary["arms"]
    assert base_row["graded"] == 3
    assert base_row["killed"] == 1
    assert base_row["not_run"] == 2
    assert base_row["pass_1"] == pytest.approx(1.0)
    assert base_row["pass_k"] == pytest.approx(1.0)
    assert base_row["incomplete_tasks"] == ["beta", "gamma"]
    assert killed_row["graded"] == 0
    assert killed_row["killed"] == 1
    assert killed_row["not_run"] == 5
    assert killed_row["pass_1"] is None
    assert killed_row["pass_k"] is None
    text = format_report(summary)
    assert "| base | m1 | 100.0% | 100.0% | 1 | 2 |" in text
    assert "| all_killed | m1 | - | - | 1 | 5 |" in text
    assert "incomplete base (<2 graded): beta, gamma" in text


def test_format_report_k1_omits_duplicate_pass1_column() -> None:
    suite = {
        "k": 1,
        "arms": {"pi": "cmd-a", "claude": "cmd-b"},
        "tasks": ["t1"],
        "spent_dollars": 0.1,
        "elapsed_seconds": 2.0,
        "stopped": None,
        "trials": [
            {
                "arm": "pi",
                "command": "cmd-a",
                "model": "m1",
                "task": "t1",
                "trial": 0,
                "ok": True,
                "seconds": 1.0,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "dollars": 0.04,
                "killed": None,
            },
            {
                "arm": "claude",
                "command": "cmd-b",
                "model": "m1",
                "task": "t1",
                "trial": 0,
                "ok": False,
                "seconds": 1.0,
                "input_tokens": 10,
                "output_tokens": 5,
                "cache_read_tokens": 0,
                "dollars": 0.06,
                "killed": None,
            },
        ],
    }
    summary = summarize(suite)
    pi_row, claude_row = summary["arms"]
    assert pi_row["median_api_seconds"] is None
    assert pi_row["cache_write_dollar_share"] == pytest.approx(0.0)
    assert claude_row["cache_write_dollar_share"] == pytest.approx(0.0)
    text = format_report(summary)
    table_lines = [line for line in text.splitlines() if line.startswith("|")]
    assert len(table_lines) == 4
    assert table_lines[0].startswith("| arm | model | pass^1 | killed | not_run |")
    assert table_lines[0].count("pass^1") == 1
    assert len({line.count("|") for line in table_lines}) == 1
    assert "| pi | m1 | 100.0% | 0 | 0 | - | - | 1.0s | - |" in table_lines[2]
    assert "| claude | m1 | 0.0% | 0 | 0 | 100.0% | - | 1.0s | - |" in table_lines[3]

    zero_suite = suite | {
        "spent_dollars": 0.0,
        "trials": [t | {"dollars": 0.0, "cache_write_dollars": 0.0} for t in suite["trials"]],
    }
    zero_summary = summarize(zero_suite)
    assert zero_summary["arms"][0]["cache_write_dollar_share"] is None
    assert "| 0 | - | $0.0000 | $0.0000 |" in format_report(zero_summary)


def test_report_page_decisions_and_failure_modes() -> None:
    # Clean k=2 suite: good glance, plain rows, pass^2 column and multi-series pass-rate chart
    clean = summarize(
        {
            "k": 2,
            "arms": {"base": "cmd-a", "cand": "cmd-b"},
            "tasks": ["t1"],
            "spent_dollars": 0.1,
            "elapsed_seconds": 4.0,
            "stopped": None,
            "trials": [
                {
                    "arm": "base",
                    "model": "m1",
                    "task": "t1",
                    "trial": 0,
                    "ok": True,
                    "seconds": 1.0,
                    "dollars": 0.02,
                    "killed": None,
                },
                {
                    "arm": "base",
                    "model": "m1",
                    "task": "t1",
                    "trial": 1,
                    "ok": False,
                    "seconds": 3.0,
                    "dollars": 0.04,
                    "killed": None,
                },
                {
                    "arm": "cand",
                    "model": "m1",
                    "task": "t1",
                    "trial": 0,
                    "ok": True,
                    "seconds": 2.0,
                    "dollars": 0.02,
                    "killed": None,
                },
                {
                    "arm": "cand",
                    "model": "m1",
                    "task": "t1",
                    "trial": 1,
                    "ok": True,
                    "seconds": 2.0,
                    "dollars": 0.02,
                    "killed": None,
                },
            ],
        }
    )
    page = report_page(clean)
    assert page["glance"]["tone"] == "good"
    assert page["glance"]["next"]
    tbl = next(b for b in page["blocks"] if b["kind"] == "table")
    assert "pass^2" in tbl["columns"]
    assert page["title"] == "Eval: base 0.0%, cand 100.0%"
    assert all(isinstance(row, list) and len(row) == len(tbl["columns"]) for row in tbl["rows"])
    pass_chart = next(b for b in page["blocks"] if b.get("title") == "Pass rate")
    assert pass_chart["data"] == [
        {"x": "base", "y": 50.0, "series": "pass^1"},
        {"x": "base", "y": 0.0, "series": "pass^2"},
        {"x": "cand", "y": 100.0, "series": "pass^1"},
        {"x": "cand", "y": 100.0, "series": "pass^2"},
    ]

    # Killed + not_run + stopped suite: warn glance, warned rows, ungraded arm omitted from pass chart
    partial = summarize(
        {
            "k": 2,
            "arms": {"ok_arm": "cmd-a", "killed_arm": "cmd-b"},
            "tasks": ["t1", "t2"],
            "spent_dollars": 0.15,
            "elapsed_seconds": 3.0,
            "stopped": "suite_dollars",
            "trials": [
                {
                    "arm": "ok_arm",
                    "model": "m1",
                    "task": "t1",
                    "trial": 0,
                    "ok": True,
                    "seconds": 1.0,
                    "dollars": 0.02,
                    "killed": None,
                },
                {
                    "arm": "killed_arm",
                    "model": "m1",
                    "task": "t1",
                    "trial": 0,
                    "ok": False,
                    "seconds": 1.0,
                    "dollars": 0.05,
                    "killed": "wall",
                },
            ],
        }
    )
    warn_page = report_page(partial)
    assert warn_page["glance"]["tone"] == "warn"
    assert "stopped=suite_dollars" in warn_page["glance"]["status"]
    assert "1 killed" in warn_page["glance"]["status"]
    assert "not_run" in warn_page["glance"]["status"]
    w_tbl = next(b for b in warn_page["blocks"] if b["kind"] == "table")
    assert all(isinstance(row, dict) and row["tone"] == "warn" for row in w_tbl["rows"])
    assert all(len(row["cells"]) == len(w_tbl["columns"]) for row in w_tbl["rows"])
    # killed_arm has pass_1=None; must not be plotted as 0% failure
    w_pass = next(b for b in warn_page["blocks"] if b.get("title") == "Pass rate")
    assert {pt["x"] for pt in w_pass["data"]} == {"ok_arm"}
    callouts = [b for b in warn_page["blocks"] if b["kind"] == "callout"]
    assert len(callouts) == 1 and callouts[0]["tone"] == "warn"
    assert "ok_arm (<2 graded): t1, t2" in callouts[0]["text"]

    # Every arm all-killed: omit pass-rate chart so chart data is never empty
    all_killed = summarize(
        {
            "k": 1,
            "arms": {"a": "cmd-a", "b": "cmd-b"},
            "tasks": ["t1"],
            "spent_dollars": 0.1,
            "elapsed_seconds": 2.0,
            "stopped": None,
            "trials": [
                {
                    "arm": "a",
                    "model": "m1",
                    "task": "t1",
                    "trial": 0,
                    "ok": False,
                    "seconds": 1.0,
                    "dollars": 0.05,
                    "killed": "wall",
                },
                {
                    "arm": "b",
                    "model": "m1",
                    "task": "t1",
                    "trial": 0,
                    "ok": False,
                    "seconds": 1.0,
                    "dollars": 0.05,
                    "killed": "dollars",
                },
            ],
        }
    )
    ak_page = report_page(all_killed)
    assert ak_page["glance"]["tone"] == "warn"
    assert "Pass rate" not in {b.get("title") for b in ak_page["blocks"] if b["kind"] == "chart"}

    # k=1 omits pass^1 duplicate column and chart series key
    k1_page = report_page(
        summarize(
            {
                "k": 1,
                "arms": {"pi": "cmd-a", "claude": "cmd-b"},
                "tasks": ["t1"],
                "spent_dollars": 0.1,
                "elapsed_seconds": 2.0,
                "stopped": None,
                "trials": [
                    {
                        "arm": "pi",
                        "model": "m1",
                        "task": "t1",
                        "trial": 0,
                        "ok": True,
                        "seconds": 1.0,
                        "dollars": 0.04,
                        "killed": None,
                    },
                    {
                        "arm": "claude",
                        "model": "m1",
                        "task": "t1",
                        "trial": 0,
                        "ok": False,
                        "seconds": 2.0,
                        "dollars": 0.06,
                        "killed": None,
                    },
                ],
            }
        )
    )
    k1_tbl = next(b for b in k1_page["blocks"] if b["kind"] == "table")
    k1_pass = next(b for b in k1_page["blocks"] if b.get("title") == "Pass rate")
    assert k1_tbl["columns"].count("pass^1") == 1
    assert "series" not in k1_pass["data"][0]

    # Title respects 150-char schema cap
    many = {f"very-long-arm-name-{i}": f"cmd-{i}" for i in range(10)}
    long_page = report_page(
        summarize(
            {
                "k": 1,
                "arms": many,
                "tasks": ["t1"],
                "spent_dollars": 0.0,
                "elapsed_seconds": 1.0,
                "stopped": None,
                "trials": [
                    {
                        "arm": a,
                        "model": "m1",
                        "task": "t1",
                        "trial": 0,
                        "ok": True,
                        "seconds": 1.0,
                        "dollars": 0.0,
                        "killed": None,
                    }
                    for a in many
                ],
            }
        )
    )
    assert len(long_page["title"]) <= 150 and long_page["title"].endswith("...")


def test_report_page_honest_pass_k_glance_and_columns(tmp_path: Path) -> None:
    pkg = tmp_path / "local-pkg"
    pkg.mkdir()
    (pkg / "a.py").write_text("x = 1\ny = 2\n")
    suite = {
        "k": 2,
        "arms": {"base": "cmd-a", "cand": "cmd-b"},
        "tasks": ["t1", "t2"],
        "spent_dollars": 0.3764,
        "elapsed_seconds": 12.5,
        "stopped": None,
        "trials": [
            {"arm": "base", "model": "m1", "task": "t1", "trial": 0, "ok": True, "seconds": 2.0, "dollars": 0.00042, "killed": None},
            {"arm": "base", "model": "m1", "task": "t1", "trial": 1, "ok": True, "seconds": 2.0, "dollars": 0.00042, "killed": None},
            {"arm": "base", "model": "m1", "task": "t2", "trial": 0, "ok": False, "seconds": 4.0, "dollars": 0.00042, "killed": None},
            {"arm": "base", "model": "m1", "task": "t2", "trial": 1, "ok": True, "seconds": 4.0, "dollars": 0.00042, "killed": None},
            {"arm": "cand", "model": "m2", "task": "t1", "trial": 0, "ok": True, "seconds": 1.0, "dollars": 0.08, "killed": None},
            {"arm": "cand", "model": "m2", "task": "t1", "trial": 1, "ok": True, "seconds": 1.0, "dollars": 0.08, "killed": None},
            {"arm": "cand", "model": "m2", "task": "t2", "trial": 0, "ok": False, "seconds": 3.0, "dollars": 0.10, "killed": "wall"},
            {"arm": "cand", "model": "m2", "task": "t2", "trial": 1, "ok": True, "seconds": 3.0, "dollars": 0.10, "killed": None},
        ],
    }
    page = report_page(summarize(suite, pkg))
    status = page["glance"]["status"]
    assert "$0.38" in status and "$0.3764" not in status
    assert "2 LOC" in status and str(pkg) not in status
    assert "not_run" not in status
    tbl, models, incomplete = page["blocks"][:3]
    assert tbl["columns"] == ["arm", "pass^2", "med_$", "total_$", "graded", "pass^1", "med_s"]
    base_cells, cand_row = tbl["rows"]
    assert base_cells == ["base", "50.0%", "$0.00042", "$0.0017", "2/2 tasks", "75.0%", "3.0s"]
    assert cand_row["cells"] == ["cand", "100.0%", "$0.09", "$0.36", "1/2 tasks", "100.0%", "2.0s"]
    assert models == {"kind": "text", "text": "base: m1\ncand: m2"}
    assert incomplete["kind"] == "callout" and incomplete["title"] == "Incomplete tasks"
    assert _usd(0.000995) == "$0.0010"
