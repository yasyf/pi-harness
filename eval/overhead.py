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

PROMPT = "Run echo ok and reply done."
PLAN = ("echo ok",)
PROFILES = {"{}": None} | {
    k: str(Path(ROOT) / "profiles" / k) for k in ("remote", "local", "orchestrator")
}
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
    body = requests[0]
    sys_norm = _normalize("\n".join(b["text"] for b in body.get("system") or ()))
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


def measure_profiles(profiles=PROFILES):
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
                    "anthropic/claude-opus-5-6",
                    "--prompt",
                    PROMPT,
                ]
                if profile is not None:
                    cmd.extend(["--profile", str(profile)])
                env = {k: v for k, v in os.environ.items() if k != "PI_OFFLINE"} | {
                    "HOME": str(home),
                    "CAPT_HOOKD_SOCKET": "",
                    "DAEMONKIT_HOME": str(home),
                    "PI_CODING_AGENT_DIR": str(src),
                    "ANTHROPIC_API_KEY": "stub",
                    "PYTHONPATH": py_path,
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": f"url.file://{ROOT}.insteadOf",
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
                results[name] = measure_requests(seen[slug])
    finally:
        srv.shutdown()
        srv.server_close()
    return results


def check_ratchet(measured, baseline):
    errors = []
    for name, row in measured.items():
        for key in METRICS:
            if diff := row[key] - baseline[name][key]:
                errors.append(f"{name}.{key}: {row[key]} != {baseline[name][key]} ({diff:+d})")
    return errors


def main(argv=None):
    p = argparse.ArgumentParser(prog="eval.overhead")
    p.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    p.add_argument("--write-baseline", action="store_true")
    p.add_argument("--profile", action="append")
    a = p.parse_args(argv)
    profiles = (
        {k: (v or None) for k, v in (s.split("=", 1) for s in a.profile)} if a.profile else PROFILES
    )
    measured = measure_profiles(profiles)
    if a.write_baseline:
        a.baseline.write_text(json.dumps(measured, indent=2) + "\n")
        return
    baseline = json.loads(a.baseline.read_text())
    if errors := check_ratchet(measured, baseline):
        print("\n".join(errors), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
