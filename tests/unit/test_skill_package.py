"""Unit tests verifying the universal multi-Agent Skill package structure, frontmatter, references, and sync."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_SKILL_DIR = REPO_ROOT / ".agents" / "skills" / "zhibu-layout"
CLAUDE_SKILL_DIR = REPO_ROOT / ".claude" / "skills" / "zhibu-layout"


def _parse_frontmatter(skill_md: Path) -> tuple[dict[str, object], str]:
    text = skill_md.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{skill_md} must start with YAML frontmatter"
    parts = text.split("---\n", 2)
    assert len(parts) == 3, f"{skill_md} frontmatter not closed cleanly"
    meta = yaml.safe_load(parts[1]) or {}
    return meta, parts[2]


def test_canonical_skill_frontmatter_and_discovery_hygiene() -> None:
    skill_md = CANONICAL_SKILL_DIR / "SKILL.md"
    assert skill_md.is_file(), "Canonical .agents/skills/zhibu-layout/SKILL.md missing"

    meta, body = _parse_frontmatter(skill_md)
    assert meta.get("name") == "zhibu-layout"

    desc = str(meta.get("description") or "").strip()
    assert desc.startswith("Use when "), f"description must start with 'Use when ': {desc!r}"
    assert len(desc) <= 500, f"description too long ({len(desc)} chars)"
    assert len(f"name: {meta['name']}\ndescription: {desc}") <= 1024

    # Description must describe triggering conditions ONLY, never summarize workflow steps
    forbidden_workflow_leaks = ["validate-plan", "prepare ->", "step 1", "then build", "reopen in fresh"]
    low_desc = desc.lower()
    for leak in forbidden_workflow_leaks:
        assert leak not in low_desc, f"description leaks workflow summary ({leak!r}): {desc!r}"

    # Body must reference core exoskeleton atomic CLI commands and both reference files
    for token in (
        "doctor",
        "profile",
        "rules",
        "place",
        "silkscreen",
        "audit",
        "easyeda-cli",
        "build",
        "preview.png",
        "L3_FALLBACK",
    ):
        assert token in body, f"SKILL.md body missing required workflow token: {token}"


def test_skill_references_exist_and_links_resolve() -> None:
    skill_md = CANONICAL_SKILL_DIR / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")

    expected_refs = [
        CANONICAL_SKILL_DIR / "references" / "plan-schema-guide.md",
        CANONICAL_SKILL_DIR / "references" / "engineering-profile-guide.md",
    ]
    for ref in expected_refs:
        assert ref.is_file(), f"Missing skill reference file: {ref}"

    # Verify every relative markdown link inside SKILL.md resolves inside the skill folder
    rel_links = re.findall(r"\[[^\]]+\]\((references/[^)#]+)\)", text)
    assert len(rel_links) >= 2, "SKILL.md must link to its references/ files"
    for rel in rel_links:
        assert (CANONICAL_SKILL_DIR / rel).is_file(), f"Broken relative link in SKILL.md: {rel}"


def test_claude_skill_copy_matches_canonical_skill_byte_for_byte() -> None:
    assert CANONICAL_SKILL_DIR.is_dir()
    assert CLAUDE_SKILL_DIR.is_dir(), "Missing .claude/skills/zhibu-layout mirror directory"

    canonical_files = sorted(p.relative_to(CANONICAL_SKILL_DIR) for p in CANONICAL_SKILL_DIR.rglob("*") if p.is_file())
    claude_files = sorted(p.relative_to(CLAUDE_SKILL_DIR) for p in CLAUDE_SKILL_DIR.rglob("*") if p.is_file())
    assert canonical_files == claude_files, f"File tree drift: {canonical_files} != {claude_files}"

    for rel in canonical_files:
        c_bytes = (CANONICAL_SKILL_DIR / rel).read_bytes()
        m_bytes = (CLAUDE_SKILL_DIR / rel).read_bytes()
        assert c_bytes == m_bytes, f"Content drift detected between .agents and .claude copy: {rel}"


def test_multi_client_repo_adapters_exist_and_point_to_canonical_skill() -> None:
    adapters = [
        REPO_ROOT / "AGENTS.md",
        REPO_ROOT / "CLAUDE.md",
        REPO_ROOT / ".cursor" / "rules" / "zhibu-layout.mdc",
    ]
    for path in adapters:
        assert path.is_file(), f"Missing multi-client adapter: {path}"
        txt = path.read_text(encoding="utf-8")
        assert "zhibu-layout" in txt
        assert ".agents/skills/zhibu-layout/SKILL.md" in txt or ".claude/skills/zhibu-layout/SKILL.md" in txt
