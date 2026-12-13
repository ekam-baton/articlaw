"""Keeps the safe-landing protocol and the handoff template from drifting apart (docs only)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


REQUIRED_TEMPLATE_FIELDS = [
    "Task ID and title",
    "Task description",
    "Outcome",
    "Branch",
    "Latest pushed commit SHA",
    "Saved to GitHub",
    "Files changed",
    "Work completed",
    "Work pending",
    "Tests run",
    "Test results",
    "Known errors and unresolved issues",
    "Exact next steps for the next Claude account",
    "Decisions and assumptions",
]


def test_handoff_template_has_every_required_field() -> None:
    template = read("docs/agent_handoff/TEMPLATE.md")
    for field in REQUIRED_TEMPLATE_FIELDS:
        assert f"**{field}:**" in template, field
    assert "PARTIAL" in template


def test_agents_md_has_the_mandatory_rule_and_points_to_the_procedure() -> None:
    agents = read("AGENTS.md")
    assert "90% safe-landing protocol" in agents
    assert "docs/RESUME.md" in agents
    for phrase in ("PARTIAL", "Never merge", "cannot see a usage percentage"):
        assert phrase in agents, phrase


def test_resume_md_contains_the_full_procedure() -> None:
    resume = read("docs/RESUME.md")
    for phrase in (
        "Safe landing",
        "Stop new work",
        "git ls-remote",
        "WIP(T-0xx):",
        "If GitHub writing is unavailable",
        "Continuing a PARTIAL task",
        "Limits of usage monitoring",
        "Never merge",
    ):
        assert phrase in resume, phrase


def test_no_document_asks_for_a_local_computer_or_claims_a_visible_meter() -> None:
    resume = read("docs/RESUME.md")
    assert "No local computer, terminal or Git installation is needed by the owner" in resume
    assert "do not show the agent a usage meter" in resume
