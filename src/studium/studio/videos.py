"""Educational video script & storyboard creation, objective verification, and export.

Applies Studium's fail-closed evidence grounding, audio-visual timing sync,
Mayer's multimedia redundancy & cognitive-load checks, stored figure linkage,
accessibility alt-text checks, and independent secondary-agent audit.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path

from studium.authoring.languages import book_language
from studium.authoring.text_hygiene import inspect_text_hygiene
from studium.storage.locking import ProjectLocked, project_lock
from studium.storage.migrate import utc_now
from studium.storage.records import VIDEOS, allocate_id, append_jsonl, atomic_write_text, fold_by_id
from studium.studio.verification import (
    check_blueprint_section,
    content_fingerprint,
    latest_studio_audit,
    validate_grounding_refs,
)

VIDEO_STYLES: frozenset[str] = frozenset(
    {"explainer_whiteboard", "manim_math", "slides_voiceover", "lab_walkthrough", "exam_solution"}
)
ASPECT_RATIOS: frozenset[str] = frozenset({"16:9", "9:16", "1:1"})
VISUAL_TYPES: frozenset[str] = frozenset(
    {"title_card", "diagram", "equation_animation", "code_walkthrough", "comparison_table", "figure_ref", "concept_map", "worked_derivation", "recap_card"}
)
_EXEMPT_GROUNDING_VISUALS: frozenset[str] = frozenset({"title_card"})
_DEFAULT_WPM = 140.0
_MAX_ONSCREEN_WORDS = 35
_REDUNDANCY_OVERLAP = 0.80


def _clean_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _tokens(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-zA-Z0-9áéíóúÁÉÍÓÚñÑ]+", text.casefold()) if len(tok) > 2}


def _format_vtt_time(seconds: float) -> str:
    total_ms = max(0, round(seconds * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def _validate_scenes(raw_scenes: object) -> tuple[list[dict[str, object]], str | None]:
    if not isinstance(raw_scenes, list) or not raw_scenes:
        return [], "scenes must be a non-empty list of scene objects"
    if len(raw_scenes) > 80:
        return [], "scenes cannot exceed 80 entries"
    cleaned: list[dict[str, object]] = []
    for idx, scene in enumerate(raw_scenes, 1):
        if not isinstance(scene, dict):
            return [], f"scene {idx} must be an object"
        title = scene.get("title")
        if not isinstance(title, str) or not title.strip():
            return [], f"scene {idx} title is required"
        duration = scene.get("duration_seconds")
        if (
            not isinstance(duration, int | float)
            or isinstance(duration, bool)
            or not math.isfinite(float(duration))
            or duration <= 0
            or duration > 600
        ):
            return [], f"scene {idx} duration_seconds must be a finite number between 0 and 600"
        narration = scene.get("narration")
        if not isinstance(narration, str) or not narration.strip():
            return [], f"scene {idx} narration is required"
        visual_type = scene.get("visual_type")
        if not isinstance(visual_type, str) or visual_type not in VISUAL_TYPES:
            return [], f"scene {idx} visual_type must be one of: {', '.join(sorted(VISUAL_TYPES))}"
        visual_spec = scene.get("visual_spec")
        if not isinstance(visual_spec, str) or not visual_spec.strip():
            return [], f"scene {idx} visual_spec is required"
        on_screen = scene.get("on_screen_text", "")
        if not isinstance(on_screen, str):
            return [], f"scene {idx} on_screen_text must be a string"
        alt_text = scene.get("alt_text", "")
        if not isinstance(alt_text, str):
            return [], f"scene {idx} alt_text must be a string"
        cleaned.append(
            {
                "id": str(scene.get("id") or f"SCN-{idx:02d}"),
                "title": title.strip(),
                "duration_seconds": float(duration),
                "narration": narration.strip(),
                "on_screen_text": on_screen.strip(),
                "visual_type": visual_type,
                "visual_spec": visual_spec.strip(),
                "alt_text": alt_text.strip(),
                "figure_ids": _clean_str_list(scene.get("figure_ids")),
                "excerpts": _clean_str_list(scene.get("excerpts")),
                "paragraphs": _clean_str_list(scene.get("paragraphs")),
                "problems": _clean_str_list(scene.get("problems")),
            }
        )
    return cleaned, None


def record_video(
    root: Path,
    *,
    title: object,
    scenes: object,
    section: object = None,
    style: object = "explainer_whiteboard",
    aspect_ratio: object = "16:9",
    target_duration_minutes: object = 6.0,
    audience_level: object = "university",
    learning_objectives: object = None,
    author_agent: object = None,
    video_id: object = None,
) -> dict[str, object]:
    """Store a new or updated educational video script & storyboard (VID-XXXX)."""
    if not isinstance(title, str) or not title.strip() or len(title) > 200:
        return {"status": "mcp.invalid_input", "message": "title must be a non-empty string (max 200)"}
    if not isinstance(style, str) or style not in VIDEO_STYLES:
        return {"status": "mcp.invalid_input", "message": f"style must be one of: {', '.join(sorted(VIDEO_STYLES))}"}
    if not isinstance(aspect_ratio, str) or aspect_ratio not in ASPECT_RATIOS:
        return {"status": "mcp.invalid_input", "message": f"aspect_ratio must be one of: {', '.join(sorted(ASPECT_RATIOS))}"}
    if (
        not isinstance(target_duration_minutes, int | float)
        or isinstance(target_duration_minutes, bool)
        or not math.isfinite(float(target_duration_minutes))
        or target_duration_minutes <= 0
        or target_duration_minutes > 90
    ):
        return {"status": "mcp.invalid_input", "message": "target_duration_minutes must be a finite number between 0 and 90"}
    cleaned_scenes, scene_err = _validate_scenes(scenes)
    if scene_err is not None:
        return {"status": "mcp.invalid_input", "message": scene_err}

    lang_info = book_language(root)
    language = lang_info.tag if lang_info is not None else "es"

    try:
        with project_lock(root):
            if isinstance(video_id, str) and video_id.strip():
                existing = {row.get("id") for row in fold_by_id(root / VIDEOS)}
                if video_id.strip() not in existing:
                    return {"status": "mcp.invalid_input", "message": f"unknown video_id: {video_id}"}
                assigned_id = video_id.strip()
            else:
                assigned_id = allocate_id(root, "VID")
            record: dict[str, object] = {
                "schema_version": "1.0.0",
                "id": assigned_id,
                "title": title.strip(),
                "section": section.strip() if isinstance(section, str) and section.strip() else None,
                "language": language,
                "style": style,
                "aspect_ratio": aspect_ratio,
                "target_duration_minutes": float(target_duration_minutes),
                "audience_level": str(audience_level).strip() if isinstance(audience_level, str) and audience_level.strip() else "university",
                "learning_objectives": _clean_str_list(learning_objectives),
                "scenes": cleaned_scenes,
                "author_agent": author_agent.strip() if isinstance(author_agent, str) and author_agent.strip() else None,
                "recorded_at": utc_now(),
            }
            append_jsonl(root / VIDEOS, record)
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}

    check = check_video(root, assigned_id)
    return {
        "status": "recorded",
        "video": record,
        "objective_check": check,
        "next_tool": "studium_studio_audit",
    }


def list_videos(root: Path) -> dict[str, object]:
    """List summaries of all stored educational video projects."""
    rows = fold_by_id(root / VIDEOS)
    summaries = [
        {
            "id": row.get("id"),
            "title": row.get("title"),
            "section": row.get("section"),
            "style": row.get("style"),
            "aspect_ratio": row.get("aspect_ratio"),
            "scenes": len(sc) if isinstance((sc := row.get("scenes")), list) else 0,
        }
        for row in rows
    ]
    return {"status": "ok", "count": len(summaries), "videos": summaries}


def get_video(root: Path, video_id: str) -> dict[str, object] | None:
    """Return one stored video project by id, or None."""
    for row in fold_by_id(root / VIDEOS):
        if row.get("id") == video_id:
            return row
    return None


def check_video(root: Path, video_id: object, *, wpm: object = _DEFAULT_WPM) -> dict[str, object]:
    """Run deterministic grounding, audio-visual sync, cognitive-load, and accessibility checks."""
    if not isinstance(video_id, str) or not video_id.strip():
        return {"status": "mcp.invalid_input", "message": "video_id is required"}
    if not isinstance(wpm, int | float) or isinstance(wpm, bool) or not math.isfinite(float(wpm)) or not (60.0 <= float(wpm) <= 260.0):
        return {"status": "mcp.invalid_input", "message": "wpm must be a finite number between 60 and 260"}
    wpm_val = float(wpm)
    record = get_video(root, video_id.strip())
    if record is None:
        return {"status": "mcp.invalid_input", "message": f"unknown video_id: {video_id}"}

    issues: list[dict[str, object]] = []
    sec_warn = check_blueprint_section(root, record.get("section"))
    if sec_warn is not None:
        issues.append({"scene": None, **sec_warn})
    raw_scenes = record.get("scenes")
    scenes = [s for s in raw_scenes if isinstance(s, dict)] if isinstance(raw_scenes, list) else []
    language = str(record.get("language") or "es")
    total_allocated_s = 0.0
    total_speech_s = 0.0
    total_words = 0
    all_sources: set[str] = set()
    visual_counts: Counter[str] = Counter()

    for scene in scenes:
        sid = str(scene.get("id") or "")
        vtype = str(scene.get("visual_type") or "")
        visual_counts[vtype] += 1
        allocated = float(scene.get("duration_seconds", 0.0))
        narration = str(scene.get("narration") or "")
        on_screen = str(scene.get("on_screen_text") or "")
        alt_text = str(scene.get("alt_text") or "")
        fig_ids = _clean_str_list(scene.get("figure_ids"))
        words = len(narration.split())
        speech_s = (words / wpm_val) * 60.0
        total_allocated_s += allocated
        total_speech_s += speech_s
        total_words += words

        # 1. Grounding & figure reference check
        grounding = validate_grounding_refs(
            root,
            excerpts=_clean_str_list(scene.get("excerpts")),
            paragraphs=_clean_str_list(scene.get("paragraphs")),
            problems=_clean_str_list(scene.get("problems")),
            figures=fig_ids,
            require_any=vtype not in _EXEMPT_GROUNDING_VISUALS,
        )
        grounding_issues = grounding["issues"]
        if isinstance(grounding_issues, list):
            for item in grounding_issues:
                if isinstance(item, dict):
                    issues.append({"scene": sid, **item})
        grounding_sources = grounding["distinct_sources"]
        if isinstance(grounding_sources, list):
            all_sources.update(str(s) for s in grounding_sources)

        if vtype == "figure_ref" and not fig_ids:
            issues.append(
                {
                    "type": "figure_ref_without_id",
                    "severity": "ERROR",
                    "scene": sid,
                    "evidence": "visual_type='figure_ref' has empty figure_ids",
                    "method": "video_figure_binding",
                    "suggestion": "Bind at least one stored FIG- identifier in figure_ids or choose another visual_type.",
                }
            )

        # 2. Narration spoken hygiene (no raw LaTeX in voiceover) + on-screen prose/math hygiene
        for hygiene in inspect_text_hygiene(narration, language=language, mode="spoken"):
            issues.append({"scene": sid, "field": "narration", **hygiene})
        if on_screen:
            for hygiene in inspect_text_hygiene(on_screen, language=language, mode="prose"):
                issues.append({"scene": sid, "field": "on_screen_text", **hygiene})

        # 3. Audio-visual timing sync check
        if allocated > 0:
            sync_ratio = speech_s / allocated
            if sync_ratio > 1.30:
                issues.append(
                    {
                        "type": "narration_overflows_scene",
                        "severity": "ERROR",
                        "scene": sid,
                        "evidence": f"narration needs ~{speech_s:.1f}s ({words} words) vs allocated {allocated:.1f}s ({sync_ratio:.2f}x)",
                        "method": "av_sync_check",
                        "suggestion": "Shorten narration or increase scene duration_seconds to avoid rushed voiceover.",
                    }
                )
            elif sync_ratio < 0.35 and allocated >= 15.0:
                issues.append(
                    {
                        "type": "excessive_dead_air",
                        "severity": "WARNING",
                        "scene": sid,
                        "evidence": f"narration takes ~{speech_s:.1f}s vs allocated {allocated:.1f}s ({sync_ratio:.2f}x)",
                        "method": "av_sync_check",
                        "suggestion": "Trim scene duration_seconds or add narration unless an intentional silent animation is documented.",
                    }
                )

        # 4. Mayer's multimedia cognitive-load & redundancy checks
        on_words = len(on_screen.split())
        if on_words > _MAX_ONSCREEN_WORDS:
            issues.append(
                {
                    "type": "onscreen_text_overload",
                    "severity": "WARNING",
                    "scene": sid,
                    "evidence": f"{on_words} words on screen (limit {_MAX_ONSCREEN_WORDS})",
                    "method": "mayer_cognitive_load",
                    "suggestion": "Keep on-screen text to concise visual anchors, equations, or keywords.",
                }
            )
        if on_words >= 15:
            nar_tok = _tokens(narration)
            scr_tok = _tokens(on_screen)
            if scr_tok and (len(scr_tok & nar_tok) / len(scr_tok)) >= _REDUNDANCY_OVERLAP:
                issues.append(
                    {
                        "type": "mayer_redundancy_violation",
                        "severity": "WARNING",
                        "scene": sid,
                        "evidence": "on_screen_text duplicates >=80% of narration tokens",
                        "method": "mayer_redundancy_check",
                        "suggestion": "Avoid karaoke walls of text; show diagrams, key equations, or short cues while speaking.",
                    }
                )

        # 5. Accessibility alt_text check
        if not alt_text:
            issues.append(
                {
                    "type": "missing_alt_text",
                    "severity": "ERROR",
                    "scene": sid,
                    "evidence": "scene alt_text is empty",
                    "method": "accessibility_check",
                    "suggestion": "Provide concise alt_text describing the visual content for screen-reader and transcript accessibility.",
                }
            )

    if len(scenes) >= 4:
        top_type, top_count = visual_counts.most_common(1)[0]
        if (top_count / len(scenes)) > 0.75:
            issues.append(
                {
                    "type": "low_visual_variety",
                    "severity": "WARNING",
                    "scene": None,
                    "evidence": f"{top_count}/{len(scenes)} scenes use visual_type '{top_type}'",
                    "method": "storyboard_variety_check",
                    "suggestion": "Alternate diagrams, equation animations, worked derivations, or comparison tables to sustain visual engagement.",
                }
            )

    errors = sum(1 for item in issues if item["severity"] == "ERROR")
    warnings = sum(1 for item in issues if item["severity"] == "WARNING")
    objective_sha = content_fingerprint({"video_id": record["id"], "record": record, "issues": issues})
    audit_state = latest_studio_audit(
        root,
        target_id=str(record["id"]),
        target_kind="video",
        record=record,
        objective_check_sha256=objective_sha,
    )
    return {
        "status": "checked",
        "video_id": record["id"],
        "passed": errors == 0,
        "ready_for_production": errors == 0 and audit_state["current"] and audit_state["verdict"] == "approved",
        "errors": errors,
        "warnings": warnings,
        "metrics": {
            "scene_count": len(scenes),
            "total_words": total_words,
            "total_duration_seconds": round(total_allocated_s, 1),
            "estimated_speech_seconds": round(total_speech_s, 1),
            "visual_types": dict(visual_counts),
            "distinct_sources": sorted(all_sources),
        },
        "issues": issues,
        "objective_check_sha256": objective_sha,
        "secondary_agent_audit": audit_state,
        "human_review_required": True,
    }


def export_video(
    root: Path,
    video_id: object,
    *,
    allow_draft: bool = False,
    wpm: object = _DEFAULT_WPM,
) -> dict[str, object]:
    """Export timecoded WebVTT captions, Storyboard JSON, and Production Script Markdown."""
    check = check_video(root, video_id, wpm=wpm)
    if check["status"] != "checked":
        return check
    if not check["passed"]:
        return {
            "status": "export.blocked",
            "message": "Video failed deterministic objective checks; fix all ERROR findings before export.",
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

    record = get_video(root, str(video_id).strip())
    assert record is not None
    vid = str(record["id"])
    banner = "AUDIT_PASSED (HUMAN_REVIEW_PENDING)" if verified_by_secondary else "DRAFT_UNVERIFIED"
    export_dir = root / "studio" / "exports"
    raw_export_scenes = record.get("scenes")
    scenes = [s for s in raw_export_scenes if isinstance(s, dict)] if isinstance(raw_export_scenes, list) else []
    raw_metrics = check.get("metrics")
    metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
    total_dur = metrics.get("total_duration_seconds", 0.0)

    vtt_lines = ["WEBVTT", "", f"NOTE Studium Video {vid} | {banner}", ""]
    storyboard_scenes: list[dict[str, object]] = []
    md_lines = [
        f"# {record['title']} ({vid})",
        "",
        f"- **Estado de verificación:** `{banner}`",
        f"- **Estilo:** `{record['style']}` | **Formato:** `{record['aspect_ratio']}` | **Idioma:** `{record['language']}`",
        f"- **Duración total:** {total_dur} s | **Huella objetiva:** `{check['objective_check_sha256']}`",
        "",
        "## Guion técnico escena por escena",
        "",
        "| Escena | Tiempo | Visual | Texto en pantalla | Locución | Evidencia |",
        "|---|---|---|---|---|---|",
    ]

    cursor = 0.0
    for idx, scene in enumerate(scenes, 1):
        dur = float(scene["duration_seconds"])
        start_s = cursor
        end_s = cursor + dur
        cursor = end_s
        narration = str(scene["narration"])
        on_screen = str(scene.get("on_screen_text") or "")
        refs = [*scene.get("excerpts", []), *scene.get("paragraphs", []), *scene.get("problems", []), *scene.get("figure_ids", [])]

        vtt_lines.append(f"{idx}")
        vtt_lines.append(f"{_format_vtt_time(start_s)} --> {_format_vtt_time(end_s)}")
        vtt_lines.append(narration)
        vtt_lines.append("")

        storyboard_scenes.append(
            {
                "scene_id": scene["id"],
                "title": scene["title"],
                "start_seconds": round(start_s, 2),
                "end_seconds": round(end_s, 2),
                "duration_seconds": dur,
                "visual_type": scene["visual_type"],
                "visual_spec": scene["visual_spec"],
                "on_screen_text": on_screen,
                "alt_text": scene["alt_text"],
                "narration": narration,
                "figure_ids": scene.get("figure_ids", []),
                "evidence_refs": refs,
            }
        )

        def cell(val: str) -> str:
            return val.replace("|", "\\|").replace("\n", " ")

        time_span = f"{_format_vtt_time(start_s)[:8]}--{_format_vtt_time(end_s)[:8]}"
        md_lines.append(
            f"| {cell(str(scene['id']))} ({cell(str(scene['title']))}) | {time_span} | "
            f"`{scene['visual_type']}`: {cell(str(scene['visual_spec']))} | {cell(on_screen)} | "
            f"{cell(narration)} | {cell(', '.join(refs))} |"
        )

    storyboard_doc = {
        "schema_version": "1.0.0",
        "video_id": vid,
        "title": record["title"],
        "language": record["language"],
        "style": record["style"],
        "aspect_ratio": record["aspect_ratio"],
        "status": banner,
        "objective_check_sha256": check["objective_check_sha256"],
        "secondary_agent_audit": audit_state,
        "scenes": storyboard_scenes,
    }

    vtt_path = export_dir / f"{vid}.vtt"
    json_path = export_dir / f"{vid}.storyboard.json"
    md_path = export_dir / f"{vid}.md"
    try:
        with project_lock(root):
            atomic_write_text(vtt_path, "\n".join(vtt_lines) + "\n")
            atomic_write_text(json_path, json.dumps(storyboard_doc, ensure_ascii=False, indent=2) + "\n")
            atomic_write_text(md_path, "\n".join(md_lines) + "\n")
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}

    return {
        "status": "exported",
        "video_id": vid,
        "verification_banner": banner,
        "files": {
            "vtt": str(vtt_path.relative_to(root)),
            "storyboard_json": str(json_path.relative_to(root)),
            "markdown": str(md_path.relative_to(root)),
        },
        "objective_check_sha256": check["objective_check_sha256"],
        "human_review_required": True,
    }
