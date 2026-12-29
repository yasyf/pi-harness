import json
from pathlib import Path

import pytest

from eval.overhead import main


def test_real_pi_drifted_profile_fails_ratchet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pkg = tmp_path / "inflater"
    (pkg / "extensions").mkdir(parents=True)
    (pkg / "skills" / "extra-skill").mkdir(parents=True)
    (pkg / "package.json").write_text(
        json.dumps(
            {
                "name": "inflater",
                "version": "0.1.0",
                "type": "module",
                "pi": {"extensions": ["./extensions"], "skills": ["./skills"]},
            }
        )
    )
    (pkg / "skills" / "extra-skill" / "SKILL.md").write_text(
        "---\n"
        "name: extra-skill\n"
        "description: Extra skill added to verify the profile overhead ratchet rejects growth.\n"
        "---\n"
        "body\n"
    )
    (pkg / "extensions" / "extra.ts").write_text(
        "import { Type } from 'typebox';\n"
        "export default function (pi) {\n"
        "  pi.registerTool({\n"
        "    name: 'extra_overhead_tool',\n"
        "    label: 'Extra Overhead Tool',\n"
        "    description: 'Extra tool added to verify the profile overhead ratchet rejects growth.',\n"
        "    parameters: Type.Object({ note: Type.String() }),\n"
        "    async execute() { return { content: [{ type: 'text', text: 'ok' }], details: {} }; },\n"
        "  });\n"
        "}\n"
    )
    prof = tmp_path / "profile"
    prof.mkdir()
    settings = prof / "settings.json"
    settings.write_text("{}")
    baseline = tmp_path / "baseline.json"

    main(["--baseline", str(baseline), "--write-baseline", "--profile", f"cand={prof}"])
    main(["--baseline", str(baseline), "--profile", f"cand={prof}"])

    settings.write_text(json.dumps({"packages": [str(pkg)]}))
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        main(["--baseline", str(baseline), "--profile", f"cand={prof}"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "cand.first_call_input_tokens:" in err
    assert "cand.tool_schemas:" in err
    assert "cand.skills:" in err
    assert "(+" in err

    main(["--baseline", str(baseline), "--write-baseline", "--profile", f"cand={prof}"])
    settings.write_text("{}")
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        main(["--baseline", str(baseline), "--profile", f"cand={prof}"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "cand.first_call_input_tokens:" in err
    assert "cand.tool_schemas:" in err
    assert "cand.skills:" in err
    assert "(-" in err
