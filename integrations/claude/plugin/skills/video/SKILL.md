---
name: video
description: Author, objectively verify, independently audit, and export an evidence-grounded educational video storyboard (WebVTT, Storyboard JSON, Production Markdown) in Studium.
---

Plan the video with `studium_agent_plan` using `objective="video"` and gather stored `EVD-`, `PAR-`, `PRB-`, and verified `FIG-` records. Author timed scenes with natural spoken narration, concise on-screen visual anchors, concrete `visual_spec`, and accessible `alt_text`, and store the project with `studium_video_record` using an explicit `author_agent`.

Run `studium_video_check` to verify grounding, stored `FIG-` references, audio-visual WPM sync, Mayer redundancy and on-screen load, visual variety, spoken vs display math hygiene, and accessibility. Resolve every `ERROR` finding.

Invoke an independent secondary agent (`video-storyboard-auditor`) to record `studium_studio_audit` bound to `objective_check_sha256` and verified evidence IDs. Export WebVTT captions, Storyboard JSON, and Production Script Markdown with `studium_video_export` only after both objective checks and secondary-agent audit pass.
