---
name: podcast
description: Create, objectively verify, independently audit, and export an evidence-grounded educational podcast episode in Studium.
---

Plan the episode with `studium_agent_plan` using `objective="podcast"` and start a resumable workflow with `studium_agent_workflow_start`. Gather verified `EVD-`, `PAR-`, and `PRB-` references first so no factual claim is invented.

Draft the structured spoken segments (`hook`, `concept`, `worked_example` or `misconception_alert`, `active_recall_prompt`, `recap`) in natural spoken language free of raw LaTeX or URLs, and store the episode with `studium_podcast_record` using an explicit `author_agent`.

Run `studium_podcast_check` and fix every `ERROR` finding. Then invoke an independent secondary agent (`podcast-script-auditor`) to verify the script against the cited sources and record `studium_studio_audit` bound to `objective_check_sha256`. Only after objective checks and independent audit pass, export SSML, TTS JSON, WebVTT, and Markdown show notes with `studium_podcast_export` and verify workflow artifacts via `studium_agent_workflow_verify`.
