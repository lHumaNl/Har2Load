"""Check the portable recorder skill handoff, not agent judgement or browser behavior."""

import re
import shlex
from pathlib import Path

from har2load.cli import parser

ROOT = Path(__file__).resolve().parents[1] / "skills" / "har2load-record"


def test_record_skill_package_is_self_contained():
    expected = {"SKILL.md", "references/capture.md", "references/review.md",
                "scripts/recorder-common.mjs", "scripts/check-bodies.mjs", "bin/har2load-record",
                "scripts/windows-path.mjs",
                "scripts/mcp-recording.mjs", "scripts/mcp-store.mjs",
                "scripts/mcp-bootstrap.js", "scripts/mcp-actions.mjs",
                "scripts/recorder-cli.mjs", "scripts/finish-recording.mjs",
                "scripts/annotation.mjs", "scripts/body-audit.mjs",
                "references/capture-notes-template.md", "references/recon-notes-template.md",
                "references/start-prompt.md", "references/stage-opening.md"}
    files = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
             if p.is_file() and p.name != ".DS_Store"}  # Finder metadata is not packaged.
    assert files == expected
    launcher = (ROOT / "bin/har2load-record").read_bytes()
    assert launcher.startswith(b"#!/usr/bin/env node\n") and b"\r" not in launcher
    index = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert index.startswith("---\nname: har2load-record\ndescription: ")
    for target in re.findall(r"\]\(([^)]+)\)", index):
        assert target in expected and (ROOT / target).is_file()
    capture = (ROOT / "references/capture.md").read_text(encoding="utf-8")
    assert "har2load-record start --context" in capture and "har2load-record finish --id" in capture
    assert "NTFS" not in capture + index
    legacy = ("recordUC", "startSession", "legacy_adapter", "./record.mjs", "./session.mjs")
    for path in files:
        content = (ROOT / path).read_text(encoding="utf-8")
        assert not any(term in content for term in legacy), path
        if path.startswith(("scripts/", "bin/")):
            assert not any(term in content for term in (
                "HAR2LOAD_RECORD_HOME", "GetAccessControl(", "./context-rpc.mjs",
                "./context-hook.cjs", "./registry.mjs", "child_process",
                "powershell.exe", "mountvol.exe", "windows-project.ps1",
            )), path
    for doc in ROOT.rglob("*.md"):
        content = doc.read_text(encoding="utf-8")
        assert "TODO" not in content and "/Users/" not in content


def test_capture_notes_handoff_is_shared_across_the_two_portable_skills():
    template = "references/capture-notes-template.md"
    assert f"]({template})" in (ROOT / "SKILL.md").read_text(encoding="utf-8")
    for guide in (ROOT / "SKILL.md", ROOT / "references/review.md",
                  ROOT.parent / "har2load/SKILL.md"):
        assert "`capture-notes.md`" in guide.read_text(encoding="utf-8")
    text = (ROOT / template).read_text(encoding="utf-8")
    for field in ("SHA-256", "zero-based", "UI observed", "HAR verified", "hypothesis",
                  "Engineer confirmed", "open question"):
        assert field in text


def test_context_boundaries_survive_standalone_install_and_prompt_generation():
    opening = "references/stage-opening.md"
    assert (ROOT / opening).read_bytes() == (ROOT.parent / "har2load" / opening).read_bytes()
    for guide in (ROOT / "SKILL.md", ROOT.parent / "har2load/SKILL.md",
                  ROOT / "references/start-prompt.md"):
        text = " ".join(guide.read_text(encoding="utf-8").lower().split())
        assert "after every compact" in text and "subsessions" in text
        assert all(stage in text for stage in (
            "discovery", "clean recording", "offline har analysis", "jmx authoring/generation"))
        assert "handoff" in text and "checkpoint" in text
        assert "top-level chat" in text and "ready-to-paste" in text
        assert "prompt-" in text and "inline" in text
        assert "stage-opening.md)" in text
        assert all(name in text for name in (
            "recon-notes.md", "capture-notes.md", "analysis-notes.md", "handoff.md"))
        assert "check-only" in text and "read-only" in text


def test_discovery_card_is_linked_and_usable_without_snapshot_refs() -> None:
    template = "references/recon-notes-template.md"
    assert f"]({template})" in (ROOT / "SKILL.md").read_text(encoding="utf-8")
    text = (ROOT / template).read_text(encoding="utf-8")
    for field in ("Starting state", "Scope", "Reveal and wait", "Target", "Fresh match",
                  "Result and safety", "Synthetic worked card"):
        assert field in text
    assert "fresh snapshot" in text and "not clicked" in text


def test_handoff_recipes_match_installed_cli_contract():
    text = (ROOT / "references/review.md").read_text(encoding="utf-8")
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
