from pathlib import Path
import subprocess

PACKAGE = Path(__file__).resolve().parent.parent
SOURCES = sorted(
    path for path in PACKAGE.rglob("*.py") if "tests" not in path.relative_to(PACKAGE).parts
)
LINE_CAP = 629


def test_source_files_are_formatted_at_100_cols() -> None:
    res = subprocess.run(
        ["ruff", "format", "--check", "--line-length", "100", *(str(p) for p in SOURCES)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr


def test_the_package_stays_within_its_line_budget() -> None:
    total = 0
    for path in SOURCES:
        formatted = subprocess.check_output(
            ["ruff", "format", "--line-length", "100", "-"],
            input=path.read_text(),
            text=True,
        )
        total += len(formatted.splitlines())
    assert total <= LINE_CAP


def test_nothing_sleeps_or_polls() -> None:
    offenders = [path.name for path in SOURCES if "sleep(" in path.read_text()]
    assert offenders == []
