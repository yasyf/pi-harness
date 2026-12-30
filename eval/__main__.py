import argparse
import json
from pathlib import Path

from eval.report import format_report, report_page, summarize
from eval.runner import run_suite


def main(argv=None):
    p = argparse.ArgumentParser(prog="eval")
    p.add_argument("--tasks", required=True, type=Path)
    p.add_argument("--arm", action="append", required=True)
    p.add_argument("-k", "--repeats", type=int, default=3)
    cap_keys = ("run_dollars", "run_seconds", "suite_dollars", "suite_seconds")
    for key in cap_keys:
        p.add_argument(f"--{key.replace('_', '-')}", type=float, required=True)
    p.add_argument("--run-dir", required=True, type=Path)
    p.add_argument("--loc-path", type=Path)
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    arms = dict(s.split("=", 1) for s in a.arm)
    tasks = json.loads(a.tasks.read_text())
    caps = {k: getattr(a, k) for k in cap_keys}
    suite = run_suite(tasks, arms, a.repeats, caps, a.run_dir)
    summary = summarize(suite, a.loc_path)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps({"suite": suite, "summary": summary}, indent=2))
    page_path = Path(suite["run_dir"]) / "report.page.json"
    page_path.write_text(json.dumps(report_page(summary), indent=2))
    print(format_report(summary))
    print(f"page: {page_path}")


if __name__ == "__main__":
    main()
