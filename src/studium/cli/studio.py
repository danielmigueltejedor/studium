"""CLI commands for text hygiene, workflow verification, podcasts, flashcards, videos, and studio audits."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from studium.agents.adaptive import workflow_verify
from studium.authoring.text_hygiene import book_text_hygiene
from studium.cli.paths import OutsideProjectError, resolve_inside_project
from studium.studio import (
    add_flashcard,
    check_deck,
    check_podcast,
    check_video,
    create_deck,
    export_deck,
    export_podcast,
    export_video,
    list_decks,
    list_flashcards,
    list_podcasts,
    list_videos,
    record_podcast,
    record_studio_audit,
    record_video,
)

STUDIO_COMMANDS = frozenset({"hygiene", "workflow-verify", "podcast", "flashcards", "video", "studio-audit"})


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project")
    parser.add_argument("--json", action="store_true")


def register(commands: Any) -> None:
    hygiene = commands.add_parser("hygiene", help=argparse.SUPPRESS)
    _add_common(hygiene)

    wf = commands.add_parser("workflow-verify", help=argparse.SUPPRESS)
    _add_common(wf)

    pod = commands.add_parser("podcast", help=argparse.SUPPRESS)
    pod_sub = pod.add_subparsers(dest="podcast_command")
    pod_create = pod_sub.add_parser("create", help=argparse.SUPPRESS)
    pod_create.add_argument("--file", required=True, help="JSON file defining the podcast episode")
    _add_common(pod_create)
    pod_list = pod_sub.add_parser("list", help=argparse.SUPPRESS)
    _add_common(pod_list)
    pod_check = pod_sub.add_parser("check", help=argparse.SUPPRESS)
    pod_check.add_argument("--id", required=True)
    _add_common(pod_check)
    pod_export = pod_sub.add_parser("export", help=argparse.SUPPRESS)
    pod_export.add_argument("--id", required=True)
    pod_export.add_argument("--allow-draft", action="store_true")
    _add_common(pod_export)

    fc = commands.add_parser("flashcards", help=argparse.SUPPRESS)
    fc_sub = fc.add_subparsers(dest="flashcards_command")
    fc_deck = fc_sub.add_parser("create-deck", help=argparse.SUPPRESS)
    fc_deck.add_argument("--title", required=True)
    fc_deck.add_argument("--section")
    fc_deck.add_argument("--description", default="")
    fc_deck.add_argument("--author-agent")
    _add_common(fc_deck)
    fc_add = fc_sub.add_parser("add", help=argparse.SUPPRESS)
    fc_add.add_argument("--file", required=True, help="JSON file defining the flashcard")
    _add_common(fc_add)
    fc_list = fc_sub.add_parser("list", help=argparse.SUPPRESS)
    fc_list.add_argument("--deck-id")
    _add_common(fc_list)
    fc_check = fc_sub.add_parser("check", help=argparse.SUPPRESS)
    fc_check.add_argument("--deck-id", required=True)
    _add_common(fc_check)
    fc_export = fc_sub.add_parser("export", help=argparse.SUPPRESS)
    fc_export.add_argument("--deck-id", required=True)
    fc_export.add_argument("--allow-draft", action="store_true")
    _add_common(fc_export)

    vid = commands.add_parser("video", help=argparse.SUPPRESS)
    vid_sub = vid.add_subparsers(dest="video_command")
    vid_create = vid_sub.add_parser("create", help=argparse.SUPPRESS)
    vid_create.add_argument("--file", required=True, help="JSON file defining the video storyboard")
    _add_common(vid_create)
    vid_list = vid_sub.add_parser("list", help=argparse.SUPPRESS)
    _add_common(vid_list)
    vid_check = vid_sub.add_parser("check", help=argparse.SUPPRESS)
    vid_check.add_argument("--id", required=True)
    _add_common(vid_check)
    vid_export = vid_sub.add_parser("export", help=argparse.SUPPRESS)
    vid_export.add_argument("--id", required=True)
    vid_export.add_argument("--allow-draft", action="store_true")
    _add_common(vid_export)

    aud = commands.add_parser("studio-audit", help=argparse.SUPPRESS)
    aud.add_argument("--target", required=True)
    aud.add_argument("--role", required=True)
    aud.add_argument("--reviewer", required=True)
    aud.add_argument("--objective-sha", required=True)
    aud.add_argument("--verdict", choices=("approved", "changes_requested", "rejected"), default="approved")
    aud.add_argument("--excerpt", action="append", default=[])
    aud.add_argument("--paragraph", action="append", default=[])
    aud.add_argument("--problem", action="append", default=[])
    aud.add_argument("--figure", action="append", default=[])
    aud.add_argument("--finding", action="append", default=[])
    _add_common(aud)


def _emit(payload: dict[str, object]) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    status = str(payload.get("status", "ok"))
    if status in {"ok", "created", "recorded", "checked", "exported"}:
        if "passed" in payload and payload["passed"] is False:
            return 1
        return 0
    return 1


def _load_json_file(root: Path, path_str: str) -> dict[str, object] | None:
    try:
        path = resolve_inside_project(root, path_str)
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OutsideProjectError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def run(args: argparse.Namespace, root: Path) -> int:
    if args.command == "hygiene":
        return _emit(book_text_hygiene(root))
    if args.command == "workflow-verify":
        return _emit(workflow_verify(root))
    if args.command == "podcast":
        sub = getattr(args, "podcast_command", None)
        if sub == "list":
            return _emit(list_podcasts(root))
        if sub == "check":
            return _emit(check_podcast(root, args.id))
        if sub == "export":
            return _emit(export_podcast(root, args.id, allow_draft=bool(args.allow_draft)))
        if sub == "create":
            data = _load_json_file(root, args.file)
            if data is None:
                return _emit({"status": "mcp.invalid_input", "message": f"could not read JSON object from {args.file}"})
            return _emit(
                record_podcast(
                    root,
                    title=data.get("title"),
                    segments=data.get("segments"),
                    section=data.get("section"),
                    format_kind=data.get("format", "dialogue_host_expert"),
                    target_duration_minutes=data.get("target_duration_minutes", 8.0),
                    audience_level=data.get("audience_level", "university"),
                    learning_objectives=data.get("learning_objectives"),
                    speakers=data.get("speakers"),
                    author_agent=data.get("author_agent"),
                    podcast_id=data.get("podcast_id"),
                )
            )
        return _emit({"status": "mcp.invalid_input", "message": "unknown podcast subcommand"})
    if args.command == "flashcards":
        sub = getattr(args, "flashcards_command", None)
        if sub == "create-deck":
            return _emit(
                create_deck(
                    root,
                    title=args.title,
                    section=args.section,
                    description=args.description,
                    author_agent=args.author_agent,
                )
            )
        if sub == "add":
            data = _load_json_file(root, args.file)
            if data is None:
                return _emit({"status": "mcp.invalid_input", "message": f"could not read JSON object from {args.file}"})
            return _emit(
                add_flashcard(
                    root,
                    deck_id=data.get("deck_id"),
                    front=data.get("front"),
                    back=data.get("back"),
                    card_type=data.get("card_type", "basic_qa"),
                    section=data.get("section"),
                    hint=data.get("hint"),
                    explanation=data.get("explanation"),
                    difficulty=data.get("difficulty", "intermediate"),
                    bloom_level=data.get("bloom_level", "understand"),
                    tags=data.get("tags"),
                    excerpts=data.get("excerpts"),
                    paragraphs=data.get("paragraphs"),
                    problems=data.get("problems"),
                    author_agent=data.get("author_agent"),
                    card_id=data.get("card_id"),
                )
            )
        if sub == "list":
            return _emit(list_flashcards(root, deck_id=args.deck_id) if args.deck_id else list_decks(root))
        if sub == "check":
            return _emit(check_deck(root, args.deck_id))
        if sub == "export":
            return _emit(export_deck(root, args.deck_id, allow_draft=bool(args.allow_draft)))
        return _emit({"status": "mcp.invalid_input", "message": "unknown flashcards subcommand"})
    if args.command == "video":
        sub = getattr(args, "video_command", None)
        if sub == "list":
            return _emit(list_videos(root))
        if sub == "check":
            return _emit(check_video(root, args.id))
        if sub == "export":
            return _emit(export_video(root, args.id, allow_draft=bool(args.allow_draft)))
        if sub == "create":
            data = _load_json_file(root, args.file)
            if data is None:
                return _emit({"status": "mcp.invalid_input", "message": f"could not read JSON object from {args.file}"})
            return _emit(
                record_video(
                    root,
                    title=data.get("title"),
                    scenes=data.get("scenes"),
                    section=data.get("section"),
                    style=data.get("style", "explainer_whiteboard"),
                    aspect_ratio=data.get("aspect_ratio", "16:9"),
                    target_duration_minutes=data.get("target_duration_minutes", 6.0),
                    audience_level=data.get("audience_level", "university"),
                    learning_objectives=data.get("learning_objectives"),
                    author_agent=data.get("author_agent"),
                    video_id=data.get("video_id"),
                )
            )
        return _emit({"status": "mcp.invalid_input", "message": "unknown video subcommand"})
    if args.command == "studio-audit":
        return _emit(
            record_studio_audit(
                root,
                target=args.target,
                role=args.role,
                reviewer_agent=args.reviewer,
                objective_check_sha256=args.objective_sha,
                verdict=args.verdict,
                excerpts=args.excerpt,
                paragraphs=args.paragraph,
                problems=args.problem,
                figures=args.figure,
                findings=args.finding,
            )
        )
    return 3
