"""Multimodal educational studio: podcasts, study flashcards, and educational videos.

Every studio artifact follows Studium's fail-closed verification contract:
stored evidence grounding, deterministic objective checks, and independent
secondary-agent audits bound to content fingerprints.
"""

from studium.studio.flashcards import (
    add_flashcard,
    check_deck,
    create_deck,
    export_deck,
    list_decks,
    list_flashcards,
)
from studium.studio.podcasts import (
    check_podcast,
    export_podcast,
    get_podcast,
    list_podcasts,
    record_podcast,
)
from studium.studio.verification import (
    latest_studio_audit,
    list_studio_audits,
    record_studio_audit,
)
from studium.studio.videos import (
    check_video,
    export_video,
    get_video,
    list_videos,
    record_video,
)

__all__ = [
    "add_flashcard",
    "check_deck",
    "check_podcast",
    "check_video",
    "create_deck",
    "export_deck",
    "export_podcast",
    "export_video",
    "get_podcast",
    "get_video",
    "latest_studio_audit",
    "list_decks",
    "list_flashcards",
    "list_podcasts",
    "list_studio_audits",
    "list_videos",
    "record_podcast",
    "record_studio_audit",
    "record_video",
]
