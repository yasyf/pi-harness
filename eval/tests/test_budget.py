from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent
SOURCES = [path for path in PACKAGE.rglob("*.py") if "tests" not in path.relative_to(PACKAGE).parts]


def test_the_package_stays_within_its_line_budget() -> None:
    assert sum(len(path.read_text().splitlines()) for path in SOURCES) <= 287


def test_nothing_sleeps_or_polls() -> None:
    offenders = [path.name for path in SOURCES if "sleep(" in path.read_text()]
    assert offenders == []
