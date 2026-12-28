import math, statistics
from pathlib import Path
from typing import Any

EXTS = {".py", ".ts", ".tsx", ".js", ".mjs", ".go", ".sh"}
SKIP = {"tests", "test", "__pycache__", "node_modules", ".git", "dist", ".venv"}
MED_KEYS = ("seconds", "input_tokens", "output_tokens", "cache_read_tokens", "dollars")

def pass_pow_k(outcomes: dict[str, list[bool]], k: int) -> float | None:
    eligible = [v for v in outcomes.values() if len(v) >= k]
    return sum(math.comb(sum(v), k) / math.comb(len(v), k) for v in eligible) / len(eligible) if eligible else None

def pair_flip(a: dict[str, bool], b: dict[str, bool]) -> float | None:
    shared = a.keys() & b.keys()
    return sum(a[t] != b[t] for t in shared) / len(shared) if shared else None

def rerun_flip_rate(runs: list[dict[str, bool]]) -> float | None:
    rates = [r for i in range(len(runs)) for j in range(i + 1, len(runs)) if (r := pair_flip(runs[i], runs[j])) is not None]
    return sum(rates) / len(rates) if rates else None

def arm_flip_rate(runs: list[dict[str, bool]], baseline: list[dict[str, bool]]) -> float | None:
    rates = [r for a in runs for b in baseline if (r := pair_flip(a, b)) is not None]
    return sum(rates) / len(rates) if rates else None

def count_loc(path: Path) -> int:
    if path.is_file():
        return len(path.read_text().splitlines())
    return sum(
        len(p.read_text().splitlines()) for p in path.rglob("*")
        if p.is_file() and p.suffix in EXTS and not (SKIP & set(p.relative_to(path).parts[:-1]))
        and not p.name.startswith("test_") and not p.name.endswith(("_test.go", ".test.ts", ".test.tsx", ".test.js"))
    )

def summarize(suite: dict[str, Any], loc_path: Path | None = None) -> dict[str, Any]:
    k, arm_names = int(suite["k"]), list(suite["arms"])
    by_arm = {a: [r for r in suite["trials"] if r["arm"] == a] for a in arm_names}
    arm_runs = {a: [run for i in range(k) if (run := {r["task"]: r["ok"] for r in by_arm[a] if r["trial"] == i})] for a in arm_names}
    base, rows = arm_runs[arm_names[0]] if arm_names else [], []
    for i, arm in enumerate(arm_names):
        ts = by_arm[arm]
        outcomes = {t: [bool(r["ok"]) for r in ts if r["task"] == t] for t in {r["task"] for r in ts}}
        rows.append({
            "arm": arm, "trials": len(ts), "pass_1": pass_pow_k(outcomes, 1), "pass_k": pass_pow_k(outcomes, k),
            "flip_rate": None if i == 0 else arm_flip_rate(arm_runs[arm], base), "rerun_flip_rate": rerun_flip_rate(arm_runs[arm]),
            **{f"median_{m}": float(statistics.median(r[m] for r in ts)) if ts else 0.0 for m in MED_KEYS},
            "total_dollars": round(sum(r["dollars"] for r in ts), 6), "killed": sum(1 for r in ts if r["killed"]),
        })
    out = {"k": k, "tasks": len(suite["tasks"]), "spent_dollars": suite["spent_dollars"], "elapsed_seconds": suite["elapsed_seconds"], "stopped": suite["stopped"], "arms": rows}
    return out | ({"loc_path": str(loc_path), "loc": count_loc(loc_path)} if loc_path is not None else {})

def _pct(v: float | None) -> str:
    return "-" if v is None else f"{v * 100:.1f}%"

def format_report(summary: dict[str, Any]) -> str:
    k = summary["k"]
    lines = [
        f"| arm | pass^1 | pass^{k} | flip | rerun | med_s | med_in | med_out | med_cache | med_$ | total_$ |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        *(f"| {r['arm']} | {_pct(r['pass_1'])} | {_pct(r['pass_k'])} | {_pct(r['flip_rate'])} | {_pct(r['rerun_flip_rate'])} | {r['median_seconds']:.1f}s | {r['median_input_tokens']:.0f} | {r['median_output_tokens']:.0f} | {r['median_cache_read_tokens']:.0f} | ${r['median_dollars']:.4f} | ${r['total_dollars']:.4f} |" for r in summary["arms"]),
    ]
    foot = f"suite: ${summary['spent_dollars']:.4f} in {summary['elapsed_seconds']:.1f}s (k={k}, tasks={summary['tasks']})" + (f", loc({summary['loc_path']})={summary['loc']}" if "loc" in summary else "") + (f", stopped={summary['stopped']}" if summary["stopped"] else "")
    return "\n".join([*lines, foot])
