"""Educational podcast creation, deterministic verification, and production export.

Generates verified, evidence-grounded audio scripts ready for TTS engines
(SSML, JSON production manifest, WebVTT transcript, and cited show notes)
while enforcing Studium's objective checks and secondary-agent audit contract.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from studium.authoring.languages import book_language
from studium.authoring.text_hygiene import inspect_text_hygiene
from studium.storage.locking import ProjectLocked, project_lock
from studium.storage.migrate import utc_now
from studium.storage.records import PODCASTS, allocate_id, append_jsonl, atomic_write_text, fold_by_id
from studium.studio.verification import (
    check_blueprint_section,
    content_fingerprint,
    latest_studio_audit,
    validate_grounding_refs,
)

PODCAST_FORMATS: frozenset[str] = frozenset(
    {"solo_explainer", "dialogue_host_expert", "socratic_interview", "exam_debrief"}
)
SEGMENT_KINDS: frozenset[str] = frozenset(
    {"hook", "concept", "worked_example", "misconception_alert", "active_recall_prompt", "recap", "outro"}
)
_SUBSTANTIVE_KINDS: frozenset[str] = frozenset(
    {"concept", "worked_example", "misconception_alert", "active_recall_prompt", "recap"}
)
_DEFAULT_WPM = 145.0
_MAX_DIALOGUE_TURN_WORDS = 260
_MAX_AVG_SENTENCE_WORDS = 28.0


def _format_vtt_time(seconds: float) -> str:
    total_ms = max(0, round(seconds * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def _clean_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _validate_segments(raw_segments: object) -> tuple[list[dict[str, object]], str | None]:
    if not isinstance(raw_segments, list) or not raw_segments:
        return [], "segments must be a non-empty list of segment objects"
    if len(raw_segments) > 60:
        return [], "segments cannot exceed 60 entries"
    cleaned: list[dict[str, object]] = []
    for idx, seg in enumerate(raw_segments, 1):
        if not isinstance(seg, dict):
            return [], f"segment {idx} must be an object"
        kind = seg.get("kind")
        if not isinstance(kind, str) or kind not in SEGMENT_KINDS:
            return [], f"segment {idx} kind must be one of: {', '.join(sorted(SEGMENT_KINDS))}"
        speaker = seg.get("speaker")
        if not isinstance(speaker, str) or not speaker.strip():
            return [], f"segment {idx} speaker is required"
        spoken_text = seg.get("spoken_text")
        if not isinstance(spoken_text, str) or not spoken_text.strip():
            return [], f"segment {idx} spoken_text is required"
        pause_after = seg.get("pause_after_seconds", 0.8)
        if (
            not isinstance(pause_after, int | float)
            or isinstance(pause_after, bool)
            or not math.isfinite(float(pause_after))
            or pause_after < 0
            or pause_after > 15
        ):
            return [], f"segment {idx} pause_after_seconds must be a finite number between 0 and 15"
        cleaned.append(
            {
                "id": str(seg.get("id") or f"SEG-{idx:02d}"),
                "kind": kind,
                "speaker": speaker.strip(),
                "spoken_text": spoken_text.strip(),
                "pronunciation_notes": _clean_str_list(seg.get("pronunciation_notes")),
                "pause_after_seconds": float(pause_after),
                "excerpts": _clean_str_list(seg.get("excerpts")),
                "paragraphs": _clean_str_list(seg.get("paragraphs")),
                "problems": _clean_str_list(seg.get("problems")),
            }
        )
    return cleaned, None


def record_podcast(
    root: Path,
    *,
    title: object,
    segments: object,
    section: object = None,
    format_kind: object = "dialogue_host_expert",
    target_duration_minutes: object = 8.0,
    audience_level: object = "university",
    learning_objectives: object = None,
    speakers: object = None,
    author_agent: object = None,
    podcast_id: object = None,
) -> dict[str, object]:
    """Store a new or updated educational podcast episode (POD-XXXX)."""
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        return {"status": "mcp.invalid_input", "message": "title must be a non-empty string (max 200)"}
    if not isinstance(format_kind, str) or format_kind not in PODCAST_FORMATS:
        return {"status": "mcp.invalid_input", "message": f"format must be one of: {', '.join(sorted(PODCAST_FORMATS))}"}
    if (
        not isinstance(target_duration_minutes, int | float)
        or isinstance(target_duration_minutes, bool)
        or not math.isfinite(float(target_duration_minutes))
        or target_duration_minutes <= 0
        or target_duration_minutes > 120
    ):
        return {"status": "mcp.invalid_input", "message": "target_duration_minutes must be a finite number between 0 and 120"}
    cleaned_segments, seg_error = _validate_segments(segments)
    if seg_error is not None:
        return {"status": "mcp.invalid_input", "message": seg_error}

    lang_info = book_language(root)
    language = lang_info.tag if lang_info is not None else "es"
    objectives = _clean_str_list(learning_objectives)
    speaker_profiles: list[dict[str, str]] = []
    if isinstance(speakers, list):
        for spk in speakers:
            if isinstance(spk, dict) and isinstance(spk.get("name"), str) and spk["name"].strip():
                speaker_profiles.append(
                    {
                        "name": spk["name"].strip(),
                        "role": str(spk.get("role") or "speaker").strip(),
                        "voice_hint": str(spk.get("voice_hint") or "neutral").strip(),
                    }
                )
    if not speaker_profiles:
        seen = dict.fromkeys(str(seg["speaker"]) for seg in cleaned_segments)
        speaker_profiles = [{"name": name, "role": "speaker", "voice_hint": "neutral"} for name in seen]

    try:
        with project_lock(root):
            if isinstance(podcast_id, str) and podcast_id.strip():
                existing = {row.get("id") for row in fold_by_id(root / PODCASTS)}
                if podcast_id.strip() not in existing:
                    return {"status": "mcp.invalid_input", "message": f"unknown podcast_id: {podcast_id}"}
                assigned_id = podcast_id.strip()
            else:
                assigned_id = allocate_id(root, "POD")
            record: dict[str, object] = {
                "schema_version": "1.0.0",
                "id": assigned_id,
                "title": title.strip(),
                "section": section.strip() if isinstance(section, str) and section.strip() else None,
                "language": language,
                "format": format_kind,
                "target_duration_minutes": float(target_duration_minutes),
                "audience_level": str(audience_level).strip() if isinstance(audience_level, str) and audience_level.strip() else "university",
                "learning_objectives": objectives,
                "speakers": speaker_profiles,
                "segments": cleaned_segments,
                "author_agent": author_agent.strip() if isinstance(author_agent, str) and author_agent.strip() else None,
                "recorded_at": utc_now(),
            }
            append_jsonl(root / PODCASTS, record)
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}

    check = check_podcast(root, assigned_id)
    return {
        "status": "recorded",
        "podcast": record,
        "objective_check": check,
        "next_tool": "studium_studio_audit",
    }


def list_podcasts(root: Path) -> dict[str, object]:
    """Return summaries of all stored podcast episodes."""
    rows = fold_by_id(root / PODCASTS)
    summaries = [
        {
            "id": row.get("id"),
            "title": row.get("title"),
            "section": row.get("section"),
            "format": row.get("format"),
            "segments": len(segs) if isinstance((segs := row.get("segments")), list) else 0,
            "target_duration_minutes": row.get("target_duration_minutes"),
        }
        for row in rows
    ]
    return {"status": "ok", "count": len(summaries), "podcasts": summaries}


def get_podcast(root: Path, podcast_id: str) -> dict[str, object] | None:
    """Return one stored podcast episode by id, or None."""
    for row in fold_by_id(root / PODCASTS):
        if row.get("id") == podcast_id:
            return row
    return None


def check_podcast(root: Path, podcast_id: object, *, wpm: object = _DEFAULT_WPM) -> dict[str, object]:
    """Run deterministic objective checks on a stored podcast episode."""
    if not isinstance(podcast_id, str) or not podcast_id.strip():
        return {"status": "mcp.invalid_input", "message": "podcast_id is required"}
    if not isinstance(wpm, int | float) or isinstance(wpm, bool) or not math.isfinite(float(wpm)) or not (60.0 <= float(wpm) <= 260.0):
        return {"status": "mcp.invalid_input", "message": "wpm must be a finite number between 60 and 260"}
    wpm_val = float(wpm)
    record = get_podcast(root, podcast_id.strip())
    if record is None:
        return {"status": "mcp.invalid_input", "message": f"unknown podcast_id: {podcast_id}"}

    issues: list[dict[str, object]] = []
    sec_warn = check_blueprint_section(root, record.get("section"))
    if sec_warn is not None:
        issues.append({"segment": None, **sec_warn})
    segments = record.get("segments")
    seg_list = [s for s in segments if isinstance(s, dict)] if isinstance(segments, list) else []
    language = str(record.get("language") or "es")
    format_kind = str(record.get("format") or "dialogue_host_expert")
    objectives = record.get("learning_objectives")
    if not isinstance(objectives, list) or not objectives:
        issues.append(
            {
                "type": "missing_learning_objectives",
                "severity": "WARNING",
                "segment": None,
                "evidence": "learning_objectives is empty",
                "method": "podcast_pedagogy_check",
                "suggestion": "Declare 1-4 measurable learning objectives so the episode stays focused.",
            }
        )

    total_words = 0
    total_seconds = 0.0
    all_sources: set[str] = set()
    kinds_present: set[str] = set()
    distinct_speakers: set[str] = set()

    for seg in seg_list:
        seg_id = str(seg.get("id") or "")
        kind = str(seg.get("kind") or "")
        speaker = str(seg.get("speaker") or "")
        spoken = str(seg.get("spoken_text") or "")
        kinds_present.add(kind)
        distinct_speakers.add(speaker)
        words = len(spoken.split())
        total_words += words
        pause = float(seg.get("pause_after_seconds", 0.8))
        total_seconds += (words / wpm_val) * 60.0 + pause

        # 1. Grounding check (mandatory for substantive segments)
        grounding = validate_grounding_refs(
            root,
            excerpts=_clean_str_list(seg.get("excerpts")),
            paragraphs=_clean_str_list(seg.get("paragraphs")),
            problems=_clean_str_list(seg.get("problems")),
            require_any=kind in _SUBSTANTIVE_KINDS,
        )
        grounding_issues = grounding["issues"]
        if isinstance(grounding_issues, list):
            for item in grounding_issues:
                if isinstance(item, dict):
                    issues.append({"segment": seg_id, **item})
        grounding_sources = grounding["distinct_sources"]
        if isinstance(grounding_sources, list):
            all_sources.update(str(s) for s in grounding_sources)

        # 2. Spoken-audio hygiene check (no raw LaTeX, no placeholders, no URLs)
        for hygiene in inspect_text_hygiene(spoken, language=language, mode="spoken"):
            issues.append({"segment": seg_id, **hygiene})

        # 3. Oral clarity: sentence length and dialogue turn limits
        sentences = [s.strip() for s in re.split(r"[.!?]+", spoken) if s.strip()]
        if sentences:
            avg_len = words / len(sentences)
            if avg_len > _MAX_AVG_SENTENCE_WORDS:
                issues.append(
                    {
                        "type": "long_spoken_sentences",
                        "severity": "WARNING",
                        "segment": seg_id,
                        "evidence": f"average {avg_len:.1f} words/sentence (limit {_MAX_AVG_SENTENCE_WORDS:.0f})",
                        "method": "oral_readability_check",
                        "suggestion": "Break long academic sentences into shorter spoken phrases for listening comprehension.",
                    }
                )
        if format_kind in {"dialogue_host_expert", "socratic_interview"} and words > _MAX_DIALOGUE_TURN_WORDS:
            issues.append(
                {
                    "type": "monolithic_dialogue_turn",
                    "severity": "WARNING",
                    "segment": seg_id,
                    "evidence": f"{words} words in one dialogue turn (limit {_MAX_DIALOGUE_TURN_WORDS})",
                    "method": "podcast_pacing_check",
                    "suggestion": "Split long monologues into back-and-forth turns or clarifying questions.",
                }
            )

    if format_kind in {"dialogue_host_expert", "socratic_interview"} and len(distinct_speakers) < 2:
        issues.append(
            {
                "type": "dialogue_single_speaker",
                "severity": "ERROR",
                "segment": None,
                "evidence": f"format '{format_kind}' has only {len(distinct_speakers)} speaker(s)",
                "method": "podcast_structure_check",
                "suggestion": "Add at least two distinct speakers or switch format to solo_explainer.",
            }
        )

    if "concept" not in kinds_present:
        issues.append(
            {
                "type": "missing_core_concept",
                "severity": "ERROR",
                "segment": None,
                "evidence": sorted(kinds_present),
                "method": "podcast_pedagogy_check",
                "suggestion": "Include at least one 'concept' teaching segment.",
            }
        )
    if "recap" not in kinds_present:
        issues.append(
            {
                "type": "missing_recap",
                "severity": "WARNING",
                "segment": None,
                "evidence": sorted(kinds_present),
                "method": "podcast_pedagogy_check",
                "suggestion": "Add a closing 'recap' segment summarizing the key takeaways.",
            }
        )
    if not (kinds_present & {"active_recall_prompt", "misconception_alert", "worked_example"}):
        issues.append(
            {
                "type": "missing_active_pedagogy",
                "severity": "WARNING",
                "segment": None,
                "evidence": sorted(kinds_present),
                "method": "podcast_pedagogy_check",
                "suggestion": "Add an 'active_recall_prompt', 'misconception_alert', or 'worked_example' segment.",
            }
        )

    raw_target = record.get("target_duration_minutes", 8.0)
    target_seconds = (float(raw_target) if isinstance(raw_target, int | float) else 8.0) * 60.0
    ratio = total_seconds / target_seconds if target_seconds > 0 else 1.0
    if ratio < 0.55 or ratio > 1.45:
        issues.append(
            {
                "type": "duration_mismatch",
                "severity": "WARNING",
                "segment": None,
                "evidence": f"estimated {total_seconds / 60.0:.1f} min vs target {target_seconds / 60.0:.1f} min ({ratio:.2f}x)",
                "method": "podcast_pacing_check",
                "suggestion": "Adjust script length or target_duration_minutes so pacing matches the episode goal.",
            }
        )

    errors = sum(1 for item in issues if item["severity"] == "ERROR")
    warnings = sum(1 for item in issues if item["severity"] == "WARNING")
    objective_sha = content_fingerprint({"podcast_id": record["id"], "record": record, "issues": issues})
    audit_state = latest_studio_audit(
        root,
        target_id=str(record["id"]),
        target_kind="podcast",
        record=record,
        objective_check_sha256=objective_sha,
    )
    return {
        "status": "checked",
        "podcast_id": record["id"],
        "passed": errors == 0,
        "ready_for_production": errors == 0 and audit_state["current"] and audit_state["verdict"] == "approved",
        "errors": errors,
        "warnings": warnings,
        "metrics": {
            "segment_count": len(seg_list),
            "total_words": total_words,
            "estimated_duration_seconds": round(total_seconds, 1),
            "estimated_duration_minutes": round(total_seconds / 60.0, 2),
            "distinct_speakers": len(distinct_speakers),
            "distinct_sources": sorted(all_sources),
        },
        "issues": issues,
        "objective_check_sha256": objective_sha,
        "secondary_agent_audit": audit_state,
        "human_review_required": True,
    }


def export_podcast(
    root: Path,
    podcast_id: object,
    *,
    allow_draft: bool = False,
    wpm: object = _DEFAULT_WPM,
) -> dict[str, object]:
    """Export SSML, TTS JSON manifest, WebVTT captions, and Markdown show notes.

    Fail-closed by default: refuses export when objective checks fail or when
    no current approved secondary-agent audit exists unless ``allow_draft=True``
    (in which case outputs are explicitly watermarked as DRAFT_UNVERIFIED).
    """
    check = check_podcast(root, podcast_id, wpm=wpm)
    if check["status"] != "checked":
        return check
    wpm_val = float(wpm) if isinstance(wpm, int | float) and not isinstance(wpm, bool) else _DEFAULT_WPM
    if not check["passed"]:
        return {
            "status": "export.blocked",
            "message": "Podcast failed deterministic objective checks; fix all ERROR findings before export.",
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

    record = get_podcast(root, str(podcast_id).strip())
    assert record is not None
    pid = str(record["id"])
    export_dir = root / "studio" / "exports"
    banner = "AUDIT_PASSED (HUMAN_REVIEW_PENDING)" if verified_by_secondary else "DRAFT_UNVERIFIED"
    raw_segments = record.get("segments")
    segments = [s for s in raw_segments if isinstance(s, dict)] if isinstance(raw_segments, list) else []
    raw_metrics = check.get("metrics")
    metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
    est_min = metrics.get("estimated_duration_minutes", 0)
    tot_words = metrics.get("total_words", 0)

    # 1. SSML
    ssml_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f"<!-- Studium Podcast {pid} | Status: {banner} | Check: {check['objective_check_sha256']} -->",
        f'<speak version="1.1" xml:lang="{xml_escape(str(record["language"]), {chr(34): "&quot;"})}">',
    ]
    # 2. WebVTT + 3. TTS JSON + 4. Markdown show notes
    vtt_lines = ["WEBVTT", "", f"NOTE Studium Podcast {pid} | {banner}", ""]
    tts_turns: list[dict[str, object]] = []
    md_lines = [
        f"# {record['title']} ({pid})",
        "",
        f"- **Estado de verificación:** `{banner}`",
        f"- **Formato:** `{record['format']}` | **Idioma:** `{record['language']}`",
        f"- **Duración estimada:** {est_min} min ({tot_words} palabras)",
        f"- **Huella objetiva:** `{check['objective_check_sha256']}`",
        "",
    ]
    raw_objectives = record.get("learning_objectives")
    if isinstance(raw_objectives, list) and raw_objectives:
        md_lines.append("## Objetivos de aprendizaje")
        for obj in raw_objectives:
            md_lines.append(f"- {obj}")
        md_lines.append("")
    md_lines.append("## Guion y referencias")
    md_lines.append("")

    cursor = 0.0
    for idx, seg in enumerate(segments, 1):
        speaker = str(seg["speaker"])
        spoken = str(seg["spoken_text"])
        pause = float(seg.get("pause_after_seconds", 0.8))
        dur = (len(spoken.split()) / wpm_val) * 60.0
        start_s = cursor
        end_s = cursor + dur
        cursor = end_s + pause

        ssml_lines.append(f'  <voice name="{xml_escape(speaker, {chr(34): "&quot;"})}">')
        ssml_lines.append(f"    <p>{xml_escape(spoken)}</p>")
        if pause > 0:
            ssml_lines.append(f'    <break time="{round(pause * 1000)}ms"/>')
        ssml_lines.append("  </voice>")

        vtt_lines.append(f"{idx}")
        vtt_lines.append(f"{_format_vtt_time(start_s)} --> {_format_vtt_time(end_s)}")
        vtt_lines.append(f"<v {speaker}>{spoken}</v>")
        vtt_lines.append("")

        refs = [*seg.get("excerpts", []), *seg.get("paragraphs", []), *seg.get("problems", [])]
        tts_turns.append(
            {
                "segment_id": seg["id"],
                "kind": seg["kind"],
                "speaker": speaker,
                "start_seconds": round(start_s, 2),
                "end_seconds": round(end_s, 2),
                "pause_after_seconds": pause,
                "spoken_text": spoken,
                "pronunciation_notes": seg.get("pronunciation_notes", []),
                "evidence_refs": refs,
            }
        )

        ref_tag = f" *(Evidencia: {', '.join(refs)})*" if refs else ""
        md_lines.append(f"### {seg['id']} · `{seg['kind']}` · {speaker} ({_format_vtt_time(start_s)}){ref_tag}")
        md_lines.append("")
        md_lines.append(spoken)
        md_lines.append("")

    ssml_lines.append("</speak>")
    tts_manifest = {
        "schema_version": "1.0.0",
        "podcast_id": pid,
        "title": record["title"],
        "language": record["language"],
        "status": banner,
        "objective_check_sha256": check["objective_check_sha256"],
        "secondary_agent_audit": audit_state,
        "speakers": record["speakers"],
        "turns": tts_turns,
    }

    ssml_path = export_dir / f"{pid}.ssml"
    tts_path = export_dir / f"{pid}.tts.json"
    vtt_path = export_dir / f"{pid}.vtt"
    md_path = export_dir / f"{pid}.md"
    try:
        with project_lock(root):
            atomic_write_text(ssml_path, "\n".join(ssml_lines) + "\n")
            atomic_write_text(tts_path, json.dumps(tts_manifest, ensure_ascii=False, indent=2) + "\n")
            atomic_write_text(vtt_path, "\n".join(vtt_lines) + "\n")
            atomic_write_text(md_path, "\n".join(md_lines) + "\n")
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}

    return {
        "status": "exported",
        "podcast_id": pid,
        "verification_banner": banner,
        "files": {
            "ssml": str(ssml_path.relative_to(root)),
            "tts_json": str(tts_path.relative_to(root)),
            "vtt": str(vtt_path.relative_to(root)),
            "markdown": str(md_path.relative_to(root)),
        },
        "objective_check_sha256": check["objective_check_sha256"],
        "human_review_required": True,
    }
