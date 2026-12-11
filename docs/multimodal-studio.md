# Multimodal Educational Studio & Text Hygiene Gates

Studium extends its fail-closed, evidence-first verification architecture beyond
academic books to **educational podcasts**, **study flashcards**, and
**educational videos**, while strengthening text/math hygiene and secondary-agent
workflow verification across all teaching materials.

## 1. Stronger Text, Math & Locale Hygiene (`studium_text_hygiene_check`)

Motivated by real rendering and editorial defects caught in multi-volume
university textbooks, `studium.authoring.text_hygiene` runs deterministically
over stored paragraphs and problems (and integrates automatically into
`studium quality-audit`), keeping code blocks opaque:

- Unbalanced math delimiters (`$`, `\(...\)`, `\[...\]`) and split exponents (`$sigma^{0}$.8`).
- Bare Greek letters inside math mode without a leading backslash (`$eta_{t}$`, `2 mu/3`).
- Corrupted underscore-in-math patterns (`alma\(_derecha\)`, `tau\(_xy\)`).
- Record/problem IDs accidentally wrapped in math mode (`\(C01-01-R \cdot\)`).
- Raw computer scientific notation (`1.007e-06`), raw Unicode superscripts (`²`, `³`), over-precise floating-point noise, unresolved placeholders (`TODO`, `concepts planned`), mixed decimal-dot locale errors in Spanish/European math, and repetitive verbatim boilerplate.
- In `mode="spoken"` (podcasts and video voiceovers): raw unpronounceable LaTeX commands and raw URLs.

## 2. Evidence-Bound Secondary-Agent Workflows (`studium_agent_workflow_verify`)

- `studium_agent_plan` and `studium_agent_workflow_start` now support multimodal objectives: `podcast`, `flashcards`, `video`, and `study_pack` in addition to `book`, `chapter`, `activity`, `edition`, and `review`.
- `studium_agent_workflow_submit` records optional `actor_agent` and `objective_fingerprint`.
- `studium_agent_workflow_verify` cross-checks every submitted artifact ID (`SRC-`, `EVD-`, `PAR-`, `PRB-`, `FIG-`, `REV-`, `POD-`, `DCK-`, `CRD-`, `VID-`, `MAU-`) against actual stored project records, flagging phantom IDs and author/reviewer self-approval.

## 3. Multimodal Studio Modules (Dual Verification: Objective Tools + Secondary Agents)

Every studio module enforces the same two-layer contract before production export:

1. **Deterministic objective verifier** (`studium_podcast_check`, `studium_flashcard_check`, `studium_video_check`) producing a content-bound `objective_check_sha256`.
2. **Independent secondary-agent audit** (`studium_studio_audit` → `MAU-XXXX`), which:
   - rejects opinion-only approvals lacking `objective_check_sha256` and valid stored `EVD-`/`PAR-`/`PRB-`/`FIG-` citations;
   - rejects self-approval when `reviewer_agent == author_agent`;
   - automatically turns stale if the artifact or objective check changes;
   - always preserves `human_review_required: true`.

| Modality | Storage IDs | Objective Checks | Secondary-Agent Auditor | Production Exports (`studio/exports/`) |
|---|---|---|---|---|
| **Educational Podcast** | `POD-` | Citation grounding, spoken LaTeX/URL hygiene, WPM duration, dialogue turn length, sentence length, pedagogical arc | `podcast-script-auditor` | `.ssml`, `.tts.json`, `.vtt`, `.md` |
| **Study Flashcards** | `DCK-`, `CRD-` | Citation grounding, SuperMemo atomicity, cloze syntax, answer-leakage, Jaccard near-duplicates, Bloom balance, math/text hygiene | `flashcard-pedagogy-auditor` | `.anki.tsv`, `.srs.json`, `.md` |
| **Educational Video** | `VID-` | Citation & stored `FIG-` grounding, audio-visual WPM sync, Mayer redundancy & on-screen load, visual variety, `alt_text` accessibility, spoken vs display hygiene | `video-storyboard-auditor` | `.vtt`, `.storyboard.json`, `.md` |

Production exports (`studium_podcast_export`, `studium_flashcard_export`, `studium_video_export`) fail closed until both objective checks and a current approved `studium_studio_audit` exist (unless `allow_draft=true` is explicitly requested, which watermarks every output as `DRAFT_UNVERIFIED`).
