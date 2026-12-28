import math
from pathlib import Path
import statistics

EXTS = {".py", ".ts", ".tsx", ".js", ".mjs", ".go", ".sh"}
SKIP = {"tests", "test", "__pycache__", "node_modules", ".git", "dist", ".venv"}
MED = "seconds input_tokens output_tokens cache_read_tokens cache_write_tokens dollars".split()


def _med(vals, default=0.0):
    return float(statistics.median(vals)) if vals else default


def pass_pow_k(outcomes, k):
    vals = [v for v in outcomes.values() if len(v) >= k]
    if not vals:
        return None
    return sum(math.comb(sum(v), k) / math.comb(len(v), k) for v in vals) / len(vals)


def flip_rate(runs, baseline=None):
    pairs = (
        ((a, b) for i, a in enumerate(runs) for b in runs[i + 1 :])
        if baseline is None
        else ((a, b) for a in runs for b in baseline)
    )
    rates = [
        sum(a[t] != b[t] for t in shared) / len(shared)
        for a, b in pairs
        if (shared := a.keys() & b.keys())
    ]
    return sum(rates) / len(rates) if rates else None


def count_loc(path):
    if path.is_file():
        return len(path.read_text().splitlines())
    return sum(
        len(p.read_text().splitlines())
        for p in path.rglob("*")
        if p.is_file()
        and p.suffix in EXTS
        and not (SKIP & set(p.relative_to(path).parts[:-1]))
        and not p.name.startswith("test_")
        and not p.name.endswith(("_test.go", ".test.ts", ".test.tsx", ".test.js"))
    )


def summarize(suite, loc_path=None):
    k, arms, task_ids = int(suite["k"]), dict(suite["arms"]), list(suite["tasks"])
    base, rows = None, []
    for arm, cmd in arms.items():
        ts = [r for r in suite["trials"] if r["arm"] == arm]
        graded = [r for r in ts if not r["killed"]]
        runs = [
            run
            for i in range(k)
            if (run := {r["task"]: bool(r["ok"]) for r in graded if r["trial"] == i})
        ]
        outcomes = {t: [bool(r["ok"]) for r in graded if r["task"] == t] for t in task_ids}
        models = sorted({str(r["model"]) for r in ts if r.get("model")})
        total_dollars = round(sum(r["dollars"] for r in ts), 6)
        cw_dollars = round(sum(r.get("cache_write_dollars", 0.0) for r in ts), 6)
        cw_share = cw_dollars / total_dollars if total_dollars > 0 else None
        rows.append(
            {
                "arm": arm,
                "command": cmd,
                "model": ",".join(models) or None,
                "trials": len(ts),
                "graded": len(graded),
                "killed": len(ts) - len(graded),
                "not_run": k * len(task_ids) - len(ts),
                "pass_1": pass_pow_k(outcomes, 1),
                "pass_k": pass_pow_k(outcomes, k),
                "incomplete_tasks": [t for t in task_ids if len(outcomes[t]) < k],
                "flip_rate": None if base is None else flip_rate(runs, base),
                "rerun_flip_rate": flip_rate(runs),
                **{f"median_{m}": _med([r.get(m, 0) for r in ts]) for m in MED},
                **{
                    f"median_{m}": _med([r[m] for r in ts if r.get(m) is not None], None)
                    for m in ("active_seconds", "idle_seconds")
                },
                "cache_write_dollars": cw_dollars,
                "cache_write_dollar_share": cw_share,
                "total_dollars": total_dollars,
            }
        )
        if base is None:
            base = runs
    out = {
        "k": k,
        "tasks": len(task_ids),
        "spent_dollars": suite["spent_dollars"],
        "elapsed_seconds": suite["elapsed_seconds"],
        "stopped": suite["stopped"],
        "arms": rows,
    }
    extras = {key: suite[key] for key in ("run_dir", "caps") if key in suite}
    if loc_path is not None:
        extras |= {"loc_path": str(loc_path), "loc": count_loc(loc_path)}
    return out | extras


def format_report(summary):
    k = summary["k"]

    def pct(v):
        return "-" if v is None else f"{v * 100:.1f}%"

    def sec(v):
        return "-" if v is None else f"{v:.1f}s"

    pk_hdr = "" if k == 1 else f" pass^{k} |"
    pk_sep = "" if k == 1 else " --- |"
    lines = [
        f"| arm | model | pass^1 |{pk_hdr} killed | not_run | flip | rerun"
        " | med_s | med_act | med_idle | med_in | med_out | med_cache | med_cw | cw_$% | med_$ | total_$ |",
        f"| --- | --- | --- |{pk_sep}" + " --- |" * 14,
    ]
    for r in summary["arms"]:
        pk_val = "" if k == 1 else f" {pct(r['pass_k'])} |"
        lines.append(
            f"| {r['arm']} | {r['model'] or '-'} | {pct(r['pass_1'])} |{pk_val}"
            f" {r['killed']} | {r['not_run']} | {pct(r['flip_rate'])} | {pct(r['rerun_flip_rate'])}"
            f" | {r['median_seconds']:.1f}s | {sec(r.get('median_active_seconds'))}"
            f" | {sec(r.get('median_idle_seconds'))} | {r['median_input_tokens']:.0f}"
            f" | {r['median_output_tokens']:.0f} | {r['median_cache_read_tokens']:.0f}"
            f" | {r['median_cache_write_tokens']:.0f} | {pct(r.get('cache_write_dollar_share'))}"
            f" | ${r['median_dollars']:.4f} | ${r['total_dollars']:.4f} |"
        )
    parts = [
        f"suite: ${summary['spent_dollars']:.4f} in {summary['elapsed_seconds']:.1f}s (k={k}, tasks={summary['tasks']})",
        *([] if "loc" not in summary else [f"loc({summary['loc_path']})={summary['loc']}"]),
        *([] if not summary["stopped"] else [f"stopped={summary['stopped']}"]),
    ]
    lines.append(", ".join(parts))
    lines.extend(f"arm {r['arm']} ({r['model'] or '-'}): {r['command']}" for r in summary["arms"])
    lines.extend(
        f"incomplete {r['arm']} (<{k} graded): {', '.join(r['incomplete_tasks'])}"
        for r in summary["arms"]
        if r["incomplete_tasks"]
    )
    return "\n".join(lines)
