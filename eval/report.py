import math
import statistics

EXTS = {".py", ".ts", ".tsx", ".js", ".mjs", ".go", ".sh"}
SKIP = {"tests", "test", "__pycache__", "node_modules", ".git", "dist", ".venv"}
MED = "seconds input_tokens output_tokens cache_read_tokens cache_write_tokens dollars".split()
COLS = "killed not_run flip rerun med_s med_api med_in med_out med_cache med_cw cw_$% med_$ total_$".split()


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
        runs = [{t["task"]: bool(t["ok"]) for t in graded if t["trial"] == i} for i in range(k)]
        runs = [r for r in runs if r]
        outcomes = {t: [bool(r["ok"]) for r in graded if r["task"] == t] for t in task_ids}
        models = sorted({str(r["model"]) for r in ts if r.get("model")})
        total_dollars = round(sum(r["dollars"] for r in ts), 6)
        cw_dollars = round(sum(r.get("cache_write_dollars", 0.0) for r in ts), 6)
        cw_share = cw_dollars / total_dollars if total_dollars > 0 else None
        api_s = [r["api_seconds"] for r in ts if r.get("api_seconds") is not None]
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
                "median_api_seconds": _med(api_s, None),
                "cache_write_dollars": cw_dollars,
                "cache_write_dollar_share": cw_share,
                "total_dollars": total_dollars,
            }
        )
        if base is None:
            base = runs
    out = {x: suite[x] for x in ("spent_dollars", "elapsed_seconds", "stopped")}
    out |= {"k": k, "tasks": len(task_ids), "arms": rows}
    loc = {"loc_path": str(loc_path), "loc": count_loc(loc_path)} if loc_path is not None else {}
    return out | loc


def _pct(v):
    return "-" if v is None else f"{v * 100:.1f}%"


def _usd(v):
    return f"${v:.{1 - int(f'{v:.1e}'.split('e')[1])}f}" if 0 < v < 0.00995 else f"${v:,.2f}"


def format_report(summary):
    k, s = summary["k"], summary
    cols = ["arm", "model", "pass^1", *([] if k == 1 else [f"pass^{k}"]), *COLS]
    rows = []
    for r in s["arms"]:
        api = "-" if (v := r.get("median_api_seconds")) is None else f"{v:.1f}s"
        pk = [] if k == 1 else [_pct(r["pass_k"])]
        a = [r["arm"], r["model"] or "-", _pct(r["pass_1"]), *pk, str(r["killed"])]
        b = [str(r["not_run"]), _pct(r["flip_rate"]), _pct(r["rerun_flip_rate"])]
        c = [f"{r['median_seconds']:.1f}s", api, *(f"{r[f'median_{m}']:.0f}" for m in MED[1:5])]
        cw = _pct(r.get("cache_write_dollar_share"))
        rows.append(a + b + c + [cw, f"${r['median_dollars']:.4f}", f"${r['total_dollars']:.4f}"])
    parts = [
        f"${s['spent_dollars']:.4f} in {s['elapsed_seconds']:.1f}s (k={k}, tasks={s['tasks']})",
        *([] if "loc" not in s else [f"loc({s['loc_path']})={s['loc']}"]),
        *([] if not s["stopped"] else [f"stopped={s['stopped']}"]),
    ]
    cmds = [f"arm {r['arm']} ({r['model'] or '-'}): {r['command']}" for r in s["arms"]]
    inc = [
        f"incomplete {r['arm']} (<{k} graded): {', '.join(t)}"
        for r in s["arms"]
        if (t := r["incomplete_tasks"])
    ]
    hdr = ["| " + " | ".join(cols) + " |", "| " + " | ".join("---" for _ in cols) + " |"]
    body = [*("| " + " | ".join(r) + " |" for r in rows), f"suite: {', '.join(parts)}"]
    return "\n".join(hdr + body + cmds + inc)


def report_page(summary):
    s = summary
    k, tasks, arms = s["k"], s["tasks"], s["arms"]
    killed, not_run = sum(r["killed"] for r in arms), sum(r["not_run"] for r in arms)
    warn = bool(s["stopped"] or killed or not_run)
    title = f"Eval: {', '.join(f'{r['arm']} {_pct(r['pass_1'])}' for r in arms)}"
    title = title[:147] + "..." if len(title) > 150 else title
    parts = [
        f"{_usd(s['spent_dollars'])} in {s['elapsed_seconds']:.1f}s (k={k}, tasks={tasks})",
        *([] if "loc" not in s else [f"{s['loc']} LOC"]),
        *([] if not s["stopped"] else [f"stopped={s['stopped']}"]),
        *([] if not killed else [f"{killed} killed"]),
        *([] if not not_run else [f"{not_run} not_run"]),
    ]
    nxt = "Inspect killed or skipped trials before comparing arms" if warn else "Compare arms below"
    glance = {"tone": "warn" if warn else "good", "status": ", ".join(parts), "next": nxt}
    p1 = ["pass^1"] if k > 1 else []
    cols = ["arm", f"pass^{k}", "med_$", "total_$", "graded", *p1, "med_s"]
    rows = []
    for r in arms:
        graded = f"{tasks - len(r['incomplete_tasks'])}/{tasks} tasks"
        w = [r["arm"], _pct(r["pass_k"]), _usd(r["median_dollars"]), _usd(r["total_dollars"])]
        w += [graded, *([_pct(r["pass_1"])] if k > 1 else []), f"{r['median_seconds']:.1f}s"]
        rows.append({"cells": w, "tone": "warn"} if r["killed"] or r["not_run"] else w)
    series = (("pass_1", "pass^1"), *((("pass_k", f"pass^{k}"),) if k > 1 else ()))
    pass_d = [
        {"x": r["arm"], "y": round(r[f] * 100, 1), **({"series": lbl} if k > 1 else {})}
        for r in arms
        for f, lbl in series
        if r[f] is not None
    ]
    blocks = [{"kind": "table", "title": "Arms", "columns": cols, "rows": rows}]
    if models := [f"{r['arm']}: {r['model']}" for r in arms if r["model"]]:
        blocks.append({"kind": "text", "text": "\n".join(models)})
    if inc := [
        f"{r['arm']} (<{k} graded): {', '.join(t)}" for r in arms if (t := r["incomplete_tasks"])
    ]:
        note = {"kind": "callout", "title": "Incomplete tasks", "tone": "warn"}
        blocks.append(note | {"text": "\n".join(inc)})
    if pass_d:
        chart = {"kind": "chart", "title": "Pass rate", "chartType": "bar", "yLabel": "%"}
        blocks.append(chart | {"data": pass_d})
    return {"title": title, "glance": glance, "blocks": blocks}
