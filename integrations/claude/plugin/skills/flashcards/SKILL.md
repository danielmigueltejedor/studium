---
name: flashcards
description: Build, objectively verify, independently audit, and export an evidence-grounded study flashcard deck (Anki TSV, SM-2 JSON, Markdown) in Studium.
---

Plan the deck with `studium_agent_plan` using `objective="flashcards"` and create the deck via `studium_flashcard_deck_create` with an explicit `author_agent`. Create atomic active-recall cards (`basic_qa`, `cloze`, `formula_recall`, `concept_discrimination`, `error_spotting`, `worked_step`) grounded in stored `EVD-`, `PAR-`, or `PRB-` records using `studium_flashcard_add`.

Run `studium_flashcard_check` to catch non-atomic cards, leaked answers, invalid cloze deletions, near-duplicates, rote-only imbalance, and typography/math hygiene issues. Fix every `ERROR` finding.

Delegate independent verification to a distinct secondary agent (`flashcard-pedagogy-auditor`) to record `studium_studio_audit` bound to `objective_check_sha256` and verified evidence IDs. Export Anki TSV, SM-2 SRS JSON, and Markdown via `studium_flashcard_export` only after both objective checks and independent audit pass.
