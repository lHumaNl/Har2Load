"""Check the portable recorder skill handoff, not agent judgement or browser behavior."""

import re
import shlex
from pathlib import Path

from har2load.cli import parser

ROOT = Path(__file__).resolve().parents[1] / "skills" / "har2load-record"


def test_record_skill_package_is_self_contained():
    expected = {"SKILL.md", "references/capture.md", "references/review.md",
                "scripts/recorder-common.mjs", "scripts/check-bodies.mjs", "bin/har2load-record",
                "scripts/context-hook.cjs", "scripts/context-rpc.mjs", "scripts/registry.mjs",
                "scripts/recorder-cli.mjs", "scripts/finish-recording.mjs",
                "scripts/annotation.mjs", "scripts/body-audit.mjs",
                "references/capture-notes-template.md"}
    files = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
             if p.is_file() and p.name != ".DS_Store"}  # Finder metadata is not packaged.
    assert files == expected
    index = (ROOT / "SKILL.md").read_text()
    assert index.startswith("---\nname: har2load-record\ndescription: ")
    for target in re.findall(r"\]\(([^)]+)\)", index):
        assert target in expected and (ROOT / target).is_file()
    capture = (ROOT / "references/capture.md").read_text()
    assert "har2load-record start --context" in capture and "har2load-record finish --id" in capture
    legacy = ("recordUC", "startSession", "legacy_adapter", "./record.mjs", "./session.mjs")
    for path in files:
        content = (ROOT / path).read_text()
        assert not any(term in content for term in legacy), path
    for doc in ROOT.rglob("*.md"):
        assert "TODO" not in doc.read_text() and "/Users/" not in doc.read_text()


def test_capture_notes_handoff_is_shared_across_the_two_portable_skills():
    template = "references/capture-notes-template.md"
    assert f"]({template})" in (ROOT / "SKILL.md").read_text()
    for guide in (ROOT / "SKILL.md", ROOT / "references/review.md",
                  ROOT.parent / "har2load/SKILL.md"):
        assert "`capture-notes.md`" in guide.read_text()
    text = (ROOT / template).read_text()
    for field in ("SHA-256", "zero-based", "UI observed", "HAR verified", "hypothesis",
                  "Engineer confirmed", "open question"):
        assert field in text


def test_handoff_recipes_match_installed_cli_contract():
    text = (ROOT / "references/review.md").read_text()
    commands = [shlex.split(line.strip())[1:] for line in text.splitlines()
                if line.strip().startswith("har2load ")]
    check, write, load, preview, export = [parser().parse_args(cmd) for cmd in commands]
    assert check.operation == write.operation == "annotate"
    assert check.check and not write.check and check.steps == write.steps
    assert check.source == write.source and load.source == write.output
    assert load.operation == "import"
    assert preview.operation == export.operation == "export"
    assert preview.format == export.format == "saz" and preview.check and not export.check
    assert preview.source == export.source == write.output and export.output.suffix == ".saz"
