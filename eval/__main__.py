import argparse, json
from pathlib import Path

from eval.report import format_report, summarize
from eval.runner import run_suite

def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="eval")
    p.add_argument("--tasks", required=True, type=Path)
    p.add_argument("--arm", action="append", required=True)
    p.add_argument("-k", "--repeats", type=int, default=3)
    for flag in ("--run-dollars", "--run-seconds", "--suite-dollars", "--suite-seconds"):
        p.add_argument(flag, type=float, required=True)
    p.add_argument("--loc-path", type=Path)
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    suite = run_suite(json.loads(a.tasks.read_text()), dict(s.split("=", 1) for s in a.arm), a.repeats, a.run_dollars, a.run_seconds, a.suite_dollars, a.suite_seconds)
    summary = summarize(suite, a.loc_path)
    if a.out:
        a.out.write_text(json.dumps({"suite": suite, "summary": summary}, indent=2))
    print(format_report(summary))

if __name__ == "__main__":
    main()
