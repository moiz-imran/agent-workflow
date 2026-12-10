#!/usr/bin/env python3
"""Write bin/worker-settings.json: lean Claude settings for Orca worker launches.

Keeps only the skills listed in KEEP plus any `worker_keep_skills` from bin/roles.toml
and bin/roles.local.toml (or `--keep`). Hides unused skills and connectors from workers.
Run `python3 -I adapters/orca/worker-settings.py test` for the self-check.
"""
import argparse
import json
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Default client-neutral skills the playbook and pipeline briefs name.
KEEP = {"orchestration", "orca-cli", "review-loop", "be-review", "fe-review", "review-rubric"}
# Built-in or synced skills not stored in ~/.claude/skills.
EXTRA_OFF = [
    "anthropic-skills:" + s
    for s in (
        "artifact-emulator", "built-in-browser", "chrome-browser", "computer-use",
        "deep-research", "docs", "docx", "google-workspace", "import-memory",
        "morning", "pdf", "pptx", "xlsx", "skill-creator",
    )
] + ["orca-native-chat:orca-chat-visuals", "plugin-authoring"]


def roles_keep_skills(roles_path):
    """Read optional `worker_keep_skills` list from roles.toml and sibling roles.local.toml."""
    keep = set()
    for path in (roles_path, roles_path.with_suffix(".local.toml")):
        if path.exists():
            vals = tomllib.loads(path.read_text()).get("worker_keep_skills") or []
            keep.update(str(v) for v in vals)
    return keep


def generate(skills_dir, out_path, keep):
    """Write lean worker-settings.json and return (off_count, kept_count)."""
    names = sorted(p.parent.name for p in Path(skills_dir).glob("*/SKILL.md"))
    missing = sorted(keep - set(names))
    if missing:
        sys.exit(f"kept skills missing from {skills_dir}: {missing}")
    off = [n for n in [*names, *EXTRA_OFF] if n not in keep]
    payload = {
        "disableClaudeAiConnectors": True,
        "disableBundledSkills": True,
        "skillOverrides": {n: "off" for n in off},
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=1) + "\n")
    return len(off), len(keep)


def test():
    with tempfile.TemporaryDirectory() as d:
        td = Path(d)
        skills = td / "skills"
        for name in (*KEEP, "custom-rubric", "unused-skill"):
            (skills / name).mkdir(parents=True)
            (skills / name / "SKILL.md").write_text("---\nname: x\n---\n")
        roles = td / "roles.toml"
        roles.write_text("[builder]\nagent = 'claude'\nmodel = 'm'\n")
        roles.with_suffix(".local.toml").write_text('worker_keep_skills = ["custom-rubric"]\n')
        keep = KEEP | roles_keep_skills(roles)
        out = td / "worker-settings.json"
        off_n, keep_n = generate(skills, out, keep)
        data = json.loads(out.read_text())
        assert data["disableClaudeAiConnectors"] is True and data["disableBundledSkills"] is True
        assert data["skillOverrides"]["unused-skill"] == "off"
        assert "custom-rubric" not in data["skillOverrides"] and "review-loop" not in data["skillOverrides"]
        assert keep_n == len(KEEP) + 1 and off_n == 1 + len(EXTRA_OFF)
    print("ok")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["test"]:
        test()
        return 0
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skills-dir", default=str(Path.home() / ".claude" / "skills"))
    ap.add_argument("--out", default=str(ROOT / "bin" / "worker-settings.json"))
    ap.add_argument("--roles", default=str(ROOT / "bin" / "roles.toml"))
    ap.add_argument("--keep", action="append", default=[], help="extra skill name to keep enabled (repeatable)")
    a = ap.parse_args(argv)
    keep = KEEP | roles_keep_skills(Path(a.roles)) | set(a.keep)
    off_n, keep_n = generate(a.skills_dir, a.out, keep)
    print(f"{a.out}: {off_n} skills off, {keep_n} kept")
    return 0


if __name__ == "__main__":
    sys.exit(main())
