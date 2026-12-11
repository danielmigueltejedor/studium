"""Shared fail-closed grounding and secondary-agent audit engine for studio artifacts.

Just like ``studium.authoring.audit``, a secondary agent's opinion alone is
never accepted as evidence. Every studio audit must bind to stored project
evidence (excerpts, paragraphs, problems, figures) and the current
deterministic objective-check fingerprint, and an author agent cannot approve
its own artifact.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from studium.authoring.blueprint import current_sections
from studium.authoring.excerpts import excerpts_by_id
from studium.authoring.support import paragraph_citation_blockers
from studium.storage.locking import ProjectLocked, project_lock
from studium.storage.migrate import utc_now
from studium.storage.records import (
    FIGURES,
    FLASHCARD_DECKS,
    FLASHCARDS,
    PARAGRAPHS,
    PODCASTS,
    PROBLEMS,
    STUDIO_AUDITS,
    VIDEOS,
    allocate_id,
    append_jsonl,
    fold_by_id,
)

_OPINION_ERROR = "a second model opinion is not a source of truth"

AUDIT_ROLES: frozenset[str] = frozenset(
    {
        "podcast-script-auditor",
        "flashcard-pedagogy-auditor",
        "video-storyboard-auditor",
        "subject-specialist",
        "quantitative-verifier",
        "adversarial-critic",
        "accessibility-localization",
        "evidence-reviewer",
        "scientific-editor",
    }
)


def content_fingerprint(payload: object) -> str:
    """Stable SHA-256 hex digest of a canonical JSON-serializable studio artifact."""
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _stored_id_set(root: Path, relpath: str) -> set[str]:
    return {str(row["id"]) for row in fold_by_id(root / relpath) if isinstance(row.get("id"), str)}


def validate_grounding_refs(
    root: Path,
    *,
    excerpts: list[str] | None = None,
    paragraphs: list[str] | None = None,
    problems: list[str] | None = None,
    figures: list[str] | None = None,
    require_any: bool = True,
) -> dict[str, object]:
    """Deterministically verify that cited project records exist and pass citation policy."""
    evd_refs = [item.strip() for item in (excerpts or []) if isinstance(item, str) and item.strip()]
    par_refs = [item.strip() for item in (paragraphs or []) if isinstance(item, str) and item.strip()]
    prb_refs = [item.strip() for item in (problems or []) if isinstance(item, str) and item.strip()]
    fig_refs = [item.strip() for item in (figures or []) if isinstance(item, str) and item.strip()]

    issues: list[dict[str, object]] = []
    if require_any and not (evd_refs or par_refs or prb_refs):
        issues.append(
            {
                "type": "missing_grounding",
                "severity": "ERROR",
                "evidence": "no excerpts, paragraphs, or problems cited",
                "method": "record_lookup",
                "suggestion": "Cite at least one stored EVD-, PAR-, or PRB- record to ground this teaching unit.",
            }
        )

    known_excerpts = excerpts_by_id(root)
    missing_evd = [ref for ref in evd_refs if ref not in known_excerpts]
    if missing_evd:
        issues.append(
            {
                "type": "missing_excerpt",
                "severity": "ERROR",
                "evidence": missing_evd,
                "method": "record_lookup",
                "suggestion": "Replace unstored EVD- references with excerpts recorded via studium_excerpt_record.",
            }
        )

    valid_evd = [ref for ref in evd_refs if ref in known_excerpts]
    if valid_evd:
        blockers = paragraph_citation_blockers(root, valid_evd)
        if blockers:
            issues.append(
                {
                    "type": "citation_blocked",
                    "severity": "ERROR",
                    "evidence": blockers,
                    "method": "citation_policy",
                    "suggestion": "Resolve source citation policy blockers (unauthorized or rejected sources cannot ground studio outputs).",
                }
            )

    known_paragraphs = _stored_id_set(root, PARAGRAPHS)
    missing_par = [ref for ref in par_refs if ref not in known_paragraphs]
    if missing_par:
        issues.append(
            {
                "type": "missing_paragraph",
                "severity": "ERROR",
                "evidence": missing_par,
                "method": "record_lookup",
                "suggestion": "Reference only stored PAR- paragraph identifiers.",
            }
        )

    known_problems = _stored_id_set(root, PROBLEMS)
    missing_prb = [ref for ref in prb_refs if ref not in known_problems]
    if missing_prb:
        issues.append(
            {
                "type": "missing_problem",
                "severity": "ERROR",
                "evidence": missing_prb,
                "method": "record_lookup",
                "suggestion": "Reference only stored PRB- problem identifiers.",
            }
        )

    known_figures_map = {
        str(row["id"]): row for row in fold_by_id(root / FIGURES) if isinstance(row.get("id"), str)
    }
    missing_fig = [ref for ref in fig_refs if ref not in known_figures_map]
    if missing_fig:
        issues.append(
            {
                "type": "missing_figure",
                "severity": "ERROR",
                "evidence": missing_fig,
                "method": "record_lookup",
                "suggestion": "Reference only stored FIG- figure identifiers.",
            }
        )
    failed_fig = [
        ref
        for ref in fig_refs
        if ref in known_figures_map and str(known_figures_map[ref].get("status") or "").lower() == "failed"
    ]
    if failed_fig:
        issues.append(
            {
                "type": "failed_figure_reference",
                "severity": "ERROR",
                "evidence": failed_fig,
                "method": "figure_status_check",
                "suggestion": "Repair or re-check the referenced FIG- diagram before embedding it in studio content.",
            }
        )

    # Collect distinct underlying source IDs from cited excerpts (and cited paragraphs' excerpts)
    source_ids: set[str] = set()
    for ref in valid_evd:
        src = known_excerpts[ref].get("source_id")
        if isinstance(src, str):
            source_ids.add(src)
    if par_refs:
        par_map = {str(row["id"]): row for row in fold_by_id(root / PARAGRAPHS) if isinstance(row.get("id"), str)}
        for ref in par_refs:
            row = par_map.get(ref)
            if not isinstance(row, dict):
                continue
            raw_evds = row.get("excerpts")
            if isinstance(raw_evds, list):
                for evd in raw_evds:
                    if isinstance(evd, str) and evd in known_excerpts:
                        src = known_excerpts[evd].get("source_id")
                        if isinstance(src, str):
                            source_ids.add(src)

    return {
        "ok": not any(item["severity"] == "ERROR" for item in issues),
        "issues": issues,
        "distinct_sources": sorted(source_ids),
        "counts": {
            "excerpts": len(evd_refs),
            "paragraphs": len(par_refs),
            "problems": len(prb_refs),
            "figures": len(fig_refs),
        },
    }


def check_blueprint_section(root: Path, section: object) -> dict[str, object] | None:
    """Return a WARNING finding if the project has a blueprint and ``section`` is not in it."""
    if not isinstance(section, str) or not section.strip():
        return None
    sections = current_sections(root)
    if not sections:
        return None
    known = {str(item.get("id")) for item in sections if isinstance(item.get("id"), str)}
    if section.strip() in known:
        return None
    return {
        "type": "unknown_blueprint_section",
        "severity": "WARNING",
        "evidence": f"section '{section.strip()}' not found in blueprint ({sorted(known)[:8]})",
        "method": "blueprint_lookup",
        "suggestion": "Link this studio artifact to an existing blueprint section id or omit section.",
    }


def _find_studio_target(root: Path, target_id: str) -> tuple[str, dict[str, object]] | None:
    tables = (
        ("podcast", PODCASTS),
        ("deck", FLASHCARD_DECKS),
        ("flashcard", FLASHCARDS),
        ("video", VIDEOS),
    )
    for kind, relpath in tables:
        for row in fold_by_id(root / relpath):
            if row.get("id") == target_id:
                return kind, row
    return None


def _current_target_fingerprint(root: Path, kind: str, row: dict[str, object]) -> str:
    if kind == "deck":
        deck_id = str(row["id"])
        cards = [c for c in fold_by_id(root / FLASHCARDS) if c.get("deck_id") == deck_id]
        return content_fingerprint({"deck": row, "cards": cards})
    return content_fingerprint(row)


def record_studio_audit(
    root: Path,
    *,
    target: object,
    role: object,
    reviewer_agent: object,
    objective_check_sha256: object,
    verdict: object = "approved",
    excerpts: object = None,
    paragraphs: object = None,
    problems: object = None,
    figures: object = None,
    findings: object = None,
    note: object = None,
) -> dict[str, object]:
    """Record an evidence-bound secondary-agent audit for a podcast, deck, card, or video.

    Fail-closed rules:
    1. Target must exist in stored studio records.
    2. Opinion-only audits without objective fingerprint AND evidence refs are rejected.
    3. ``reviewer_agent`` must not equal the artifact's ``author_agent`` (no self-approval).
    4. Passing audit never certifies human approval or moves a project to RELEASED.
    """
    if not isinstance(target, str) or not target.strip():
        return {"status": "mcp.invalid_input", "message": "target studio id (POD-, DCK-, CRD-, VID-) is required"}
    found = _find_studio_target(root, target.strip())
    if found is None:
        return {"status": "mcp.invalid_input", "message": f"unknown studio target: {target}"}
    target_kind, record = found

    if not isinstance(role, str) or role not in AUDIT_ROLES:
        return {"status": "mcp.invalid_input", "message": f"role must be one of: {', '.join(sorted(AUDIT_ROLES))}"}
    if not isinstance(reviewer_agent, str) or not reviewer_agent.strip() or len(reviewer_agent) > 120:
        return {"status": "mcp.invalid_input", "message": "reviewer_agent must be a non-empty string (max 120)"}
    if verdict not in {"approved", "changes_requested", "rejected"}:
        return {"status": "mcp.invalid_input", "message": "verdict must be approved, changes_requested, or rejected"}

    # Reject opinion-only audits lacking objective check digest
    if not isinstance(objective_check_sha256, str) or len(objective_check_sha256.strip()) < 16:
        if isinstance(note, str) and note.strip():
            return {"status": "audit.opinion_rejected", "message": _OPINION_ERROR}
        return {
            "status": "mcp.invalid_input",
            "message": "objective_check_sha256 from studium_*_check is required",
        }

    evd_list = excerpts if isinstance(excerpts, list) else []
    par_list = paragraphs if isinstance(paragraphs, list) else []
    prb_list = problems if isinstance(problems, list) else []
    fig_list = figures if isinstance(figures, list) else []
    grounding = validate_grounding_refs(
        root,
        excerpts=[str(x) for x in evd_list if isinstance(x, str)],
        paragraphs=[str(x) for x in par_list if isinstance(x, str)],
        problems=[str(x) for x in prb_list if isinstance(x, str)],
        figures=[str(x) for x in fig_list if isinstance(x, str)],
        require_any=True,
    )
    if not grounding["ok"]:
        if isinstance(note, str) and note.strip() and not (evd_list or par_list or prb_list):
            return {"status": "audit.opinion_rejected", "message": _OPINION_ERROR}
        return {
            "status": "audit.rejected",
            "message": "secondary-agent audit requires valid stored evidence references",
            "issues": grounding["issues"],
        }

    # Independence guard: reject self-approval when author_agent matches reviewer_agent
    author_agent = record.get("author_agent")
    if (
        verdict == "approved"
        and isinstance(author_agent, str)
        and author_agent.strip()
        and author_agent.strip().casefold() == reviewer_agent.strip().casefold()
    ):
        return {
            "status": "audit.self_review_rejected",
            "message": "author_agent cannot self-approve its own studio artifact; use an independent secondary agent",
            "author_agent": author_agent,
            "reviewer_agent": reviewer_agent.strip(),
        }

    structured_findings: list[str] = []
    if isinstance(findings, list):
        structured_findings = [str(item).strip() for item in findings if isinstance(item, str) and item.strip()][:50]

    target_fp = _current_target_fingerprint(root, target_kind, record)
    try:
        with project_lock(root):
            audit_record: dict[str, object] = {
                "schema_version": "1.0.0",
                "id": allocate_id(root, "MAU"),
                "target": target.strip(),
                "target_kind": target_kind,
                "target_fingerprint": target_fp,
                "objective_check_sha256": objective_check_sha256.strip(),
                "role": role,
                "reviewer_agent": reviewer_agent.strip(),
                "author_agent": author_agent,
                "verdict": verdict,
                "evidence": {
                    "excerpts": [str(x) for x in evd_list if isinstance(x, str)],
                    "paragraphs": [str(x) for x in par_list if isinstance(x, str)],
                    "problems": [str(x) for x in prb_list if isinstance(x, str)],
                    "figures": [str(x) for x in fig_list if isinstance(x, str)],
                    "distinct_sources": grounding["distinct_sources"],
                },
                "findings": structured_findings,
                "human_review_required": True,
                "recorded_at": utc_now(),
            }
            append_jsonl(root / STUDIO_AUDITS, audit_record)
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}

    return {
        "status": "recorded",
        "audit": audit_record,
        "audit_passed": verdict == "approved",
        "human_review_required": True,
        "academic_review": "not_established",
    }


def list_studio_audits(root: Path, *, target: str | None = None) -> list[dict[str, object]]:
    """List recorded studio secondary-agent audits, optionally filtered by target id."""
    rows = fold_by_id(root / STUDIO_AUDITS)
    if target is not None:
        return [row for row in rows if row.get("target") == target]
    return rows


def latest_studio_audit(
    root: Path,
    *,
    target_id: str,
    target_kind: str,
    record: dict[str, object],
    objective_check_sha256: str,
) -> dict[str, object]:
    """Return freshness and verdict of the latest secondary-agent audit for ``target_id``."""
    audits = list_studio_audits(root, target=target_id)
    if not audits:
        return {
            "present": False,
            "current": False,
            "verdict": None,
            "audit_id": None,
            "reason": "no secondary-agent audit recorded",
        }
    latest = audits[-1]
    expected_fp = _current_target_fingerprint(root, target_kind, record)
    fp_matches = latest.get("target_fingerprint") == expected_fp
    obj_matches = latest.get("objective_check_sha256") == objective_check_sha256
    current = fp_matches and obj_matches
    reason = "current" if current else ("content changed since audit" if not fp_matches else "objective check changed since audit")
    return {
        "present": True,
        "current": current,
        "verdict": latest.get("verdict"),
        "role": latest.get("role"),
        "reviewer_agent": latest.get("reviewer_agent"),
        "audit_id": latest.get("id"),
        "reason": reason,
    }
