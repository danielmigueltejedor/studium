"""Study flashcard decks, spaced-repetition checks, and Anki/SRS/Markdown export.

Enforces evidence grounding, SuperMemo-style atomicity, cloze validation,
answer-leakage detection, near-duplicate detection, Bloom progression, text/math
hygiene, and independent secondary-agent audit before production export.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from studium.authoring.languages import book_language
from studium.authoring.text_hygiene import inspect_text_hygiene
from studium.storage.locking import ProjectLocked, project_lock
from studium.storage.migrate import utc_now
from studium.storage.records import (
    FLASHCARD_DECKS,
    FLASHCARDS,
    allocate_id,
    append_jsonl,
    atomic_write_text,
    fold_by_id,
)
from studium.studio.verification import (
    check_blueprint_section,
    content_fingerprint,
    latest_studio_audit,
    validate_grounding_refs,
)

CARD_TYPES: frozenset[str] = frozenset(
    {"basic_qa", "cloze", "formula_recall", "concept_discrimination", "error_spotting", "worked_step"}
)
DIFFICULTIES: frozenset[str] = frozenset({"basic", "intermediate", "advanced", "exam"})
BLOOM_LEVELS: frozenset[str] = frozenset({"remember", "understand", "apply", "analyze", "evaluate"})
_CLOZE_PATTERN = re.compile(r"\{\{c(\d+)::([^}]+)\}\}")
_MAX_FRONT_WORDS = 45
_MAX_BACK_WORDS = 65
_DUPLICATE_JACCARD = 0.82


def _clean_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _tokens(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-zA-Z0-9áéíóúÁÉÍÓÚñÑ]+", text.casefold()) if len(tok) > 2}


def create_deck(
    root: Path,
    *,
    title: object,
    section: object = None,
    description: object = "",
    author_agent: object = None,
) -> dict[str, object]:
    """Create a new study flashcard deck (DCK-XXXX)."""
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        return {"status": "mcp.invalid_input", "message": "title must be a non-empty string (max 200)"}
    lang_info = book_language(root)
    language = lang_info.tag if lang_info is not None else "es"
    try:
        with project_lock(root):
            deck_id = allocate_id(root, "DCK")
            record: dict[str, object] = {
                "schema_version": "1.0.0",
                "id": deck_id,
                "title": title.strip(),
                "section": section.strip() if isinstance(section, str) and section.strip() else None,
                "description": description.strip() if isinstance(description, str) else "",
                "language": language,
                "author_agent": author_agent.strip() if isinstance(author_agent, str) and author_agent.strip() else None,
                "recorded_at": utc_now(),
            }
            append_jsonl(root / FLASHCARD_DECKS, record)
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}
    return {"status": "created", "deck": record, "next_tool": "studium_flashcard_add"}


def _get_deck(root: Path, deck_id: str) -> dict[str, object] | None:
    for row in fold_by_id(root / FLASHCARD_DECKS):
        if row.get("id") == deck_id:
            return row
    return None


def add_flashcard(
    root: Path,
    *,
    deck_id: object,
    front: object,
    back: object,
    card_type: object = "basic_qa",
    section: object = None,
    hint: object = None,
    explanation: object = None,
    difficulty: object = "intermediate",
    bloom_level: object = "understand",
    tags: object = None,
    excerpts: object = None,
    paragraphs: object = None,
    problems: object = None,
    author_agent: object = None,
    card_id: object = None,
) -> dict[str, object]:
    """Add or update an evidence-grounded study flashcard (CRD-XXXX) in a stored deck."""
    if not isinstance(deck_id, str) or not deck_id.strip():
        return {"status": "mcp.invalid_input", "message": "deck_id is required"}
    deck = _get_deck(root, deck_id.strip())
    if deck is None:
        return {"status": "mcp.invalid_input", "message": f"unknown deck_id: {deck_id}"}
    if card_id is not None and (not isinstance(card_id, str) or not card_id.strip()):
        return {"status": "mcp.invalid_input", "message": "card_id must be a non-empty string when provided"}
    if not isinstance(front, str) or not front.strip():
        return {"status": "mcp.invalid_input", "message": "front is required"}
    if not isinstance(back, str) or not back.strip():
        return {"status": "mcp.invalid_input", "message": "back is required"}
    if not isinstance(card_type, str) or card_type not in CARD_TYPES:
        return {"status": "mcp.invalid_input", "message": f"card_type must be one of: {', '.join(sorted(CARD_TYPES))}"}
    if not isinstance(difficulty, str) or difficulty not in DIFFICULTIES:
        return {"status": "mcp.invalid_input", "message": f"difficulty must be one of: {', '.join(sorted(DIFFICULTIES))}"}
    if not isinstance(bloom_level, str) or bloom_level not in BLOOM_LEVELS:
        return {"status": "mcp.invalid_input", "message": f"bloom_level must be one of: {', '.join(sorted(BLOOM_LEVELS))}"}

    evd_refs = _clean_str_list(excerpts)
    par_refs = _clean_str_list(paragraphs)
    prb_refs = _clean_str_list(problems)
    grounding = validate_grounding_refs(root, excerpts=evd_refs, paragraphs=par_refs, problems=prb_refs, require_any=True)
    if not grounding["ok"]:
        return {
            "status": "flashcard.grounding_failed",
            "message": "Flashcard must cite at least one valid, unblocked EVD-, PAR-, or PRB- record.",
            "issues": grounding["issues"],
        }

    try:
        with project_lock(root):
            sm2_state: object = {"ease_factor": 2.5, "interval_days": 0, "repetitions": 0}
            if isinstance(card_id, str) and card_id.strip():
                requested_id = card_id.strip()
                existing_cards = {str(row.get("id")): row for row in fold_by_id(root / FLASHCARDS)}
                existing = existing_cards.get(requested_id)
                if existing is None:
                    return {"status": "mcp.invalid_input", "message": f"unknown card_id: {card_id}"}
                if existing.get("deck_id") != deck["id"]:
                    return {
                        "status": "mcp.invalid_input",
                        "message": f"card_id {requested_id} belongs to deck {existing.get('deck_id')}, not {deck['id']}",
                    }
                assigned_id = requested_id
                if isinstance(existing.get("sm2"), dict):
                    sm2_state = existing["sm2"]
            else:
                assigned_id = allocate_id(root, "CRD")
            record: dict[str, object] = {
                "schema_version": "1.0.0",
                "id": assigned_id,
                "deck_id": deck["id"],
                "section": section.strip() if isinstance(section, str) and section.strip() else deck.get("section"),
                "card_type": card_type,
                "front": front.strip(),
                "back": back.strip(),
                "hint": hint.strip() if isinstance(hint, str) and hint.strip() else None,
                "explanation": explanation.strip() if isinstance(explanation, str) and explanation.strip() else None,
                "difficulty": difficulty,
                "bloom_level": bloom_level,
                "tags": _clean_str_list(tags),
                "excerpts": evd_refs,
                "paragraphs": par_refs,
                "problems": prb_refs,
                "author_agent": author_agent.strip() if isinstance(author_agent, str) and author_agent.strip() else deck.get("author_agent"),
                "sm2": sm2_state,
                "recorded_at": utc_now(),
            }
            append_jsonl(root / FLASHCARDS, record)
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}
    return {"status": "recorded", "card": record, "next_tool": "studium_flashcard_check"}


def list_decks(root: Path) -> dict[str, object]:
    """List all flashcard decks with card counts."""
    decks = fold_by_id(root / FLASHCARD_DECKS)
    cards = fold_by_id(root / FLASHCARDS)
    counts: dict[str, int] = {}
    for card in cards:
        did = str(card.get("deck_id") or "")
        counts[did] = counts.get(did, 0) + 1
    rows = [
        {
            "id": d.get("id"),
            "title": d.get("title"),
            "section": d.get("section"),
            "card_count": counts.get(str(d.get("id") or ""), 0),
        }
        for d in decks
    ]
    return {"status": "ok", "count": len(rows), "decks": rows}


def list_flashcards(root: Path, *, deck_id: str | None = None) -> dict[str, object]:
    """List stored flashcards, optionally filtered by deck_id."""
    cards = fold_by_id(root / FLASHCARDS)
    if deck_id is not None:
        cards = [c for c in cards if c.get("deck_id") == deck_id]
    return {"status": "ok", "count": len(cards), "cards": cards}


def check_deck(root: Path, deck_id: object) -> dict[str, object]:
    """Run deterministic pedagogical, grounding, duplicate, and hygiene checks on a deck."""
    if not isinstance(deck_id, str) or not deck_id.strip():
        return {"status": "mcp.invalid_input", "message": "deck_id is required"}
    deck = _get_deck(root, deck_id.strip())
    if deck is None:
        return {"status": "mcp.invalid_input", "message": f"unknown deck_id: {deck_id}"}

    cards = [c for c in fold_by_id(root / FLASHCARDS) if c.get("deck_id") == deck["id"]]
    language = str(deck.get("language") or "es")
    issues: list[dict[str, object]] = []
    sec_warn = check_blueprint_section(root, deck.get("section"))
    if sec_warn is not None:
        issues.append({"card": None, **sec_warn})

    if not cards:
        issues.append(
            {
                "type": "empty_deck",
                "severity": "ERROR",
                "card": None,
                "evidence": "0 cards stored in deck",
                "method": "flashcard_structure_check",
                "suggestion": "Add evidence-grounded flashcards with studium_flashcard_add before checking or exporting.",
            }
        )

    all_sources: set[str] = set()
    bloom_counts: dict[str, int] = {}
    difficulty_counts: dict[str, int] = {}
    token_sets: list[tuple[str, set[str]]] = []

    for card in cards:
        cid = str(card.get("id") or "")
        ctype = str(card.get("card_type") or "basic_qa")
        front = str(card.get("front") or "")
        back = str(card.get("back") or "")
        hint = str(card.get("hint") or "")
        explanation = str(card.get("explanation") or "")
        bloom = str(card.get("bloom_level") or "understand")
        diff = str(card.get("difficulty") or "intermediate")
        bloom_counts[bloom] = bloom_counts.get(bloom, 0) + 1
        difficulty_counts[diff] = difficulty_counts.get(diff, 0) + 1

        # 1. Grounding check
        grounding = validate_grounding_refs(
            root,
            excerpts=_clean_str_list(card.get("excerpts")),
            paragraphs=_clean_str_list(card.get("paragraphs")),
            problems=_clean_str_list(card.get("problems")),
            require_any=True,
        )
        grounding_issues = grounding["issues"]
        if isinstance(grounding_issues, list):
            for item in grounding_issues:
                if isinstance(item, dict):
                    issues.append({"card": cid, **item})
        grounding_sources = grounding["distinct_sources"]
        if isinstance(grounding_sources, list):
            all_sources.update(str(s) for s in grounding_sources)

        # 2. Text & math hygiene across all card text fields
        for field_name, field_val in (("front", front), ("back", back), ("hint", hint), ("explanation", explanation)):
            if not field_val:
                continue
            for hygiene in inspect_text_hygiene(field_val, language=language, mode="prose"):
                issues.append({"card": cid, "field": field_name, **hygiene})

        # 3. Atomicity (Minimum Information Principle)
        f_words = len(front.split())
        b_words = len(back.split())
        if f_words > _MAX_FRONT_WORDS:
            issues.append(
                {
                    "type": "non_atomic_front",
                    "severity": "WARNING",
                    "card": cid,
                    "evidence": f"{f_words} words on front (limit {_MAX_FRONT_WORDS})",
                    "method": "active_recall_atomicity",
                    "suggestion": "Split compound prompts into atomic flashcards testing one clear retrieval target.",
                }
            )
        if b_words > _MAX_BACK_WORDS:
            issues.append(
                {
                    "type": "non_atomic_back",
                    "severity": "WARNING",
                    "card": cid,
                    "evidence": f"{b_words} words on back (limit {_MAX_BACK_WORDS})",
                    "method": "active_recall_atomicity",
                    "suggestion": "Keep the core answer concise and move extended rationale into the 'explanation' field.",
                }
            )

        # 4. Cloze syntax check (requires cN >= 1 and non-empty deletion text)
        if ctype == "cloze":
            matches = _CLOZE_PATTERN.findall(front)
            valid_matches = [
                (num, body.split("::", 1)[0].strip())
                for num, body in matches
                if int(num) >= 1 and body.split("::", 1)[0].strip()
            ]
            if not matches or len(valid_matches) != len(matches):
                issues.append(
                    {
                        "type": "invalid_cloze_syntax",
                        "severity": "ERROR",
                        "card": cid,
                        "evidence": front[:80],
                        "method": "cloze_validator",
                        "suggestion": "Cloze cards must use valid {{c1::answer}} deletions with index >= 1 and non-empty text.",
                    }
                )
            else:
                hidden_words = sum(len(answer.split()) for _, answer in valid_matches)
                if f_words > 0 and (hidden_words / f_words) > 0.60:
                    issues.append(
                        {
                            "type": "overmasked_cloze",
                            "severity": "WARNING",
                            "card": cid,
                            "evidence": f"{hidden_words}/{f_words} words masked (>60%)",
                            "method": "cloze_validator",
                            "suggestion": "Mask only the key term or parameter so enough context remains for active recall.",
                        }
                    )

        # 5. Trivial answer leakage check
        if ctype in {"basic_qa", "formula_recall"}:
            norm_back = " ".join(back.casefold().split())
            norm_front = " ".join(front.casefold().split())
            if len(norm_back) >= 8 and norm_back in norm_front:
                issues.append(
                    {
                        "type": "answer_leaked_in_front",
                        "severity": "ERROR",
                        "card": cid,
                        "evidence": f"back '{back[:50]}' appears verbatim in front",
                        "method": "active_recall_leakage",
                        "suggestion": "Rewrite the prompt so it cues retrieval without giving away the answer.",
                    }
                )

        # 6. Near-duplicate detection across the deck
        cur_tokens = _tokens(front)
        if cur_tokens:
            for prev_id, prev_tokens in token_sets:
                union = cur_tokens | prev_tokens
                if union and (len(cur_tokens & prev_tokens) / len(union)) >= _DUPLICATE_JACCARD:
                    issues.append(
                        {
                            "type": "near_duplicate_card",
                            "severity": "WARNING",
                            "card": cid,
                            "evidence": f"front highly similar to {prev_id}",
                            "method": "jaccard_duplicate_check",
                            "suggestion": f"Merge or differentiate {cid} and {prev_id} so each card tests a distinct cue.",
                        }
                    )
                    break
            token_sets.append((cid, cur_tokens))

    # 7. Bloom progression balance on decks with >= 6 cards
    if len(cards) >= 6 and bloom_counts.get("remember", 0) == len(cards):
        issues.append(
            {
                "type": "rote_only_deck",
                "severity": "WARNING",
                "card": None,
                "evidence": f"all {len(cards)} cards are Bloom level 'remember'",
                "method": "bloom_balance_check",
                "suggestion": "Include 'understand', 'apply', or 'analyze' cards (e.g. error_spotting, concept_discrimination).",
            }
        )

    errors = sum(1 for item in issues if item["severity"] == "ERROR")
    warnings = sum(1 for item in issues if item["severity"] == "WARNING")
    objective_sha = content_fingerprint({"deck": deck, "cards": cards, "issues": issues})
    audit_state = latest_studio_audit(
        root,
        target_id=str(deck["id"]),
        target_kind="deck",
        record=deck,
        objective_check_sha256=objective_sha,
    )
    return {
        "status": "checked",
        "deck_id": deck["id"],
        "passed": errors == 0,
        "ready_for_production": errors == 0 and audit_state["current"] and audit_state["verdict"] == "approved",
        "errors": errors,
        "warnings": warnings,
        "metrics": {
            "card_count": len(cards),
            "bloom_distribution": bloom_counts,
            "difficulty_distribution": difficulty_counts,
            "distinct_sources": sorted(all_sources),
        },
        "issues": issues,
        "objective_check_sha256": objective_sha,
        "secondary_agent_audit": audit_state,
        "human_review_required": True,
    }


def export_deck(root: Path, deck_id: object, *, allow_draft: bool = False) -> dict[str, object]:
    """Export Anki TSV, SM-2 SRS JSON, and Markdown study sheet for a verified deck."""
    check = check_deck(root, deck_id)
    if check["status"] != "checked":
        return check
    if not check["passed"]:
        return {
            "status": "export.blocked",
            "message": "Flashcard deck failed deterministic objective checks; resolve all ERROR findings first.",
            "check": check,
        }
    audit_state = check["secondary_agent_audit"]
    verified_by_secondary = (
        isinstance(audit_state, dict) and bool(audit_state.get("current")) and audit_state.get("verdict") == "approved"
    )
    if not verified_by_secondary and not allow_draft:
        return {
            "status": "export.audit_required",
            "message": "Secondary-agent audit (studium_studio_audit) is required before production export (or pass allow_draft=true for watermarked draft).",
            "objective_check_sha256": check["objective_check_sha256"],
            "secondary_agent_audit": audit_state,
        }

    deck = _get_deck(root, str(deck_id).strip())
    assert deck is not None
    did = str(deck["id"])
    cards = [c for c in fold_by_id(root / FLASHCARDS) if c.get("deck_id") == did]
    banner = "AUDIT_PASSED (HUMAN_REVIEW_PENDING)" if verified_by_secondary else "DRAFT_UNVERIFIED"
    export_dir = root / "studio" / "exports"

    # 1. Anki TSV (importable directly into Anki with #separator:tab header)
    def tsv_escape(val: str) -> str:
        return val.replace("\t", " ").replace("\r\n", "<br>").replace("\n", "<br>")

    tsv_lines = [
        "#separator:tab",
        "#html:true",
        f"#deck:{tsv_escape(str(deck['title']))}",
        "#tags column:4",
    ]
    md_lines = [
        f"# {deck['title']} ({did})",
        "",
        f"- **Estado de verificación:** `{banner}`",
        f"- **Tarjetas:** {len(cards)} | **Huella objetiva:** `{check['objective_check_sha256']}`",
        "",
    ]

    for card in cards:
        cid = str(card["id"])
        front = str(card["front"])
        back = str(card["back"])
        hint = str(card.get("hint") or "")
        explanation = str(card.get("explanation") or "")
        refs = [
            *_clean_str_list(card.get("excerpts")),
            *_clean_str_list(card.get("paragraphs")),
            *_clean_str_list(card.get("problems")),
        ]
        tags = [
            *_clean_str_list(card.get("tags")),
            f"type::{card['card_type']}",
            f"bloom::{card['bloom_level']}",
            f"diff::{card['difficulty']}",
        ]
        full_back = back
        if explanation:
            full_back += f"<br><br><i>{explanation}</i>"
        if refs:
            full_back += f"<br><small>Studium {cid} · {', '.join(refs)}</small>"
        full_front = f"{front}<br><small>Pista: {hint}</small>" if hint else front
        tsv_lines.append("\t".join([tsv_escape(full_front), tsv_escape(full_back), cid, " ".join(tags)]))

        md_lines.append(f"## {cid} · `{card['card_type']}` · `{card['bloom_level']}` · `{card['difficulty']}`")
        md_lines.append(f"**Anverso:** {front}")
        if hint:
            md_lines.append(f"**Pista:** {hint}")
        md_lines.append(f"**Reverso:** {back}")
        if explanation:
            md_lines.append(f"**Explicación:** {explanation}")
        if refs:
            md_lines.append(f"**Evidencia:** {', '.join(refs)}")
        md_lines.append("")

    srs_payload = {
        "schema_version": "1.0.0",
        "deck_id": did,
        "title": deck["title"],
        "language": deck["language"],
        "status": banner,
        "objective_check_sha256": check["objective_check_sha256"],
        "secondary_agent_audit": audit_state,
        "cards": cards,
    }

    anki_path = export_dir / f"{did}.anki.tsv"
    srs_path = export_dir / f"{did}.srs.json"
    md_path = export_dir / f"{did}.md"
    try:
        with project_lock(root):
            atomic_write_text(anki_path, "\n".join(tsv_lines) + "\n")
            atomic_write_text(srs_path, json.dumps(srs_payload, ensure_ascii=False, indent=2) + "\n")
            atomic_write_text(md_path, "\n".join(md_lines) + "\n")
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}

    return {
        "status": "exported",
        "deck_id": did,
        "verification_banner": banner,
        "files": {
            "anki_tsv": str(anki_path.relative_to(root)),
            "srs_json": str(srs_path.relative_to(root)),
            "markdown": str(md_path.relative_to(root)),
        },
        "objective_check_sha256": check["objective_check_sha256"],
        "human_review_required": True,
    }
