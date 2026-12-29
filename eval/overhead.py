import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from eval.runner import ROOT
from eval.stub import serve

MODEL = "anthropic/claude-opus-5-6"
PROMPT = "Run echo ok and reply done."
PLAN = ("echo ok",)
PROFILES = {"{}": None} | {k: f"profiles/{k}" for k in ("remote", "local", "orchestrator")}
METRICS = (
    "first_call_input_tokens system_prompt tool_schemas skills messages requests_per_task".split()
)
BASELINE_PATH = Path(ROOT) / "eval" / "overhead-baseline.json"


def _tokens(text):
    return (len(text) + 3) // 4


def _normalize(text):
    text = re.sub(r"[^\s\"'<>]*/@earendil-works/pi-coding-agent", "<pi>", text)
    text = re.sub(r"[^\s\"'<>]*/eval-pi-[^\s\"'/<>]+", "<agent>", text)
    return re.sub(r"<cwd>\n.*?\n</cwd>", "<cwd>\n<cwd>\n</cwd>", text, flags=re.S)


def _json_tokens(obj):
    return _tokens(_normalize(json.dumps(obj, separators=(",", ":"), sort_keys=True)))


def measure_requests(requests):
    if not requests:
        raise RuntimeError("no model requests recorded")
    body = requests[0]
    raw_sys = body.get("system") or ""
    sys_text = (
        "\n".join(b.get("text", "") for b in raw_sys if isinstance(b, dict))
        if isinstance(raw_sys, list)
        else str(raw_sys)
    )
    sys_norm = _normalize(sys_text)
    m = re.search(r"<skills>.*?</skills>", sys_norm, re.S)
    skills_text = m.group(0) if m else ""
    prompt_text = sys_norm.replace(skills_text, "") if skills_text else sys_norm
    parts = {
        "system_prompt": _tokens(prompt_text),
        "tool_schemas": _json_tokens(body.get("tools") or []),
        "skills": _tokens(skills_text),
        "messages": _json_tokens(body.get("messages") or []),
    }
    return {
        "first_call_input_tokens": sum(parts.values()),
        **parts,
        "requests_per_task": len(requests),
    }


def measure_profiles(profiles=PROFILES, model=MODEL, repo_root=Path(ROOT)):
    slugs = {name: f"p{i}" for i, name in enumerate(profiles)}
    srv, seen = serve({slug: PLAN for slug in slugs.values()})
    port = srv.server_address[1]
    py_path = os.pathsep.join(filter(None, (os.environ.get("PYTHONPATH"), ROOT)))
    results = {}
    try:
        with tempfile.TemporaryDirectory(prefix="eval-overhead-") as tmp:
            base = Path(tmp)
            home, work = base / "home", base / "work"
            home.mkdir()
            work.mkdir()
            for name, profile in profiles.items():
                slug = slugs[name]
                src = base / f"src-{slug}"
                src.mkdir()
                url = f"http://127.0.0.1:{port}/{slug}"
                (src / "models.json").write_text(
                    json.dumps({"providers": {"anthropic": {"baseUrl": url}}})
                )
                cmd = [
                    sys.executable,
                    "-m",
                    "eval.arms",
                    "pi",
                    "--model",
                    model,
                    "--prompt",
                    PROMPT,
                ]
                if profile is not None:
                    p = Path(profile)
                    cmd.extend(["--profile", str(p if p.is_absolute() else repo_root / p)])
                env = {k: v for k, v in os.environ.items() if k != "PI_OFFLINE"} | {
                    "HOME": str(home),
                    "PI_CODING_AGENT_DIR": str(src),
                    "ANTHROPIC_API_KEY": "stub",
                    "PYTHONPATH": py_path,
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": f"url.file://{repo_root}.insteadOf",
                    "GIT_CONFIG_VALUE_0": "https://github.com/yasyf/pi-harness",
                }
                proc = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True)
                lines = [s for s in proc.stdout.splitlines() if s.strip()]
                res = json.loads(lines[-1]) if lines else {}
                if proc.returncode != 0 or not res.get("ok") or "failed to install" in proc.stderr:
                    raise RuntimeError(
                        f"profile {name} failed (rc={proc.returncode}, ok={res.get('ok')}): "
                        f"{proc.stderr.strip()}"
                    )
                results[name] = measure_requests(seen.get(slug, []))
    finally:
        srv.shutdown()
        srv.server_close()
    return results


def check_ratchet(measured, baseline):
    errors = []
    for name, row in measured.items():
        if name not in baseline:
            errors.append(f"{name}: missing from baseline")
            continue
        for key in METRICS:
            if row[key] > baseline[name][key]:
                diff = row[key] - baseline[name][key]
                errors.append(f"{name}.{key}: {row[key]} > {baseline[name][key]} (+{diff})")
    return errors


def _cell(val, base):
    if base is None or val == base:
        return str(val)
    return f"{val} ({val - base:+d})"


def format_table(measured, baseline=None):
    lines = [
        "| profile | total_in | system | tools | skills | msgs | reqs |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, row in measured.items():
        base = (baseline or {}).get(name, {})
        cells = " | ".join(_cell(row[k], base.get(k)) for k in METRICS)
        lines.append(f"| {name} | {cells} |")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(prog="eval.overhead")
    p.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    p.add_argument("--write-baseline", action="store_true")
    p.add_argument("--model", default=MODEL)
    p.add_argument("--profile", action="append")
    a = p.parse_args(argv)
    profiles = (
        {k: (v or None) for k, v in (s.split("=", 1) for s in a.profile)} if a.profile else PROFILES
    )
    measured = measure_profiles(profiles, model=a.model)
    if a.write_baseline:
        a.baseline.parent.mkdir(parents=True, exist_ok=True)
        a.baseline.write_text(json.dumps({"model": a.model, "profiles": measured}, indent=2) + "\n")
        print(format_table(measured))
        return
    baseline = json.loads(a.baseline.read_text())["profiles"]
    print(format_table(measured, baseline))
    if errors := check_ratchet(measured, baseline):
        print("\n".join(errors), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
