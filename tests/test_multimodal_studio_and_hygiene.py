"""Tests for text hygiene, evidence-bound agent workflows, and multimodal studio modules."""

from __future__ import annotations

import json
from pathlib import Path

from studium.agents.adaptive import agent_plan, workflow_start, workflow_submit, workflow_verify
from studium.authoring.excerpts import record_excerpt
from studium.authoring.paragraphs import record_paragraph
from studium.authoring.quality_audit import book_quality_audit
from studium.authoring.text_hygiene import book_text_hygiene, inspect_text_hygiene
from studium.cli.app import main as cli_main
from studium.mcp.server import dispatch, open_workspace
from studium.research.public_sources import mark_open_supplement, record_public_source
from studium.storage.init_project import build_create_request, create_project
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
    list_podcasts,
    list_videos,
    record_podcast,
    record_studio_audit,
    record_video,
)


def _make_seeded_project(tmp_path: Path, slug: str = "aero-studio") -> tuple[Path, str, str]:
    request, _missing = build_create_request(
        slug=slug,
        parent=tmp_path,
        course="Mecánica de Fluidos Aeroespacial",
        university="Universidad de León",
        degree="Grado en Ingeniería Aeroespacial",
        language="es",
        profile="STEM",
    )
    created = create_project(request)
    assert created.root is not None
    root = created.root
    url = "https://example.edu/fluidos"
    quote = "En flujo estacionario, incompresible y no viscoso a lo largo de una línea de corriente, p + 1/2 rho v^2 + rho g z permanece constante."
    src = record_public_source(
        root,
        title="Fundamentos de Dinámica de Fluidos",
        url=url,
        authors=["F. M. White"],
        year=2021,
        text=quote,
    )
    assert src["status"] == "recorded"
    source_id = str(src["candidate"]["id"])
    marked = mark_open_supplement(root, source_id=source_id, open_supplement=True, open_licensed=True)
    assert marked["status"] in {"audited", "checked", "ok", "recorded", "updated"}
    evd = record_excerpt(
        root,
        source_id=source_id,
        url=url,
        locator="p. 112",
        text=quote,
    )
    assert evd["status"] == "recorded"
    evd_id = str(evd["excerpt"]["id"])
    return root, source_id, evd_id


def test_text_hygiene_detects_real_defects_and_ignores_code_blocks():
    sample = (
        "En el cálculo se obtiene $eta_{t} = 0.89$ y $\\nu = 1.007e-06$ en $S = 29$ m². "
        "Además alma\\(_derecha\\) y \\(C01-01-R \\cdot\\) dan 1156,696969697. TODO revisar."
    )
    findings = inspect_text_hygiene(sample, language="es", mode="prose")
    types = {str(item["type"]) for item in findings}
    assert {
        "bare_greek_in_math",
        "locale_decimal_dot_in_math",
        "raw_scientific_notation",
        "raw_unicode_superscript",
        "corrupted_math_subscript",
        "math_mode_identifier",
        "overprecise_float",
        "placeholder_leak",
    } <= types

    # Split exponent and unbalanced math
    unbalanced = inspect_text_hygiene("Empuje 9500 $sigma^{0}$.8 N", language="es", mode="prose")
    assert any(item["type"] == "unbalanced_math_delimiters" for item in unbalanced)

    # Known exact constants are not flagged as overprecise floats
    clean_const = inspect_text_hygiene("Usamos $R = 8{,}314462618\\,\\mathrm{J/(mol\\,K)}$.", language="es", mode="prose")
    assert not any(item["type"] == "overprecise_float" for item in clean_const)

    # Code blocks stay opaque
    code_only = "```python\nx = 1.007e-06  # TODO: keep $eta_{t} m²\n```"
    assert inspect_text_hygiene(code_only, language="es", mode="prose") == []

    # Spoken mode flags raw LaTeX and raw URLs
    spoken = inspect_text_hygiene(
        "La presión dinámica vale \\frac{1}{2} \\rho v^2 según https://example.edu/fluidos.",
        language="es",
        mode="spoken",
    )
    spoken_types = {str(item["type"]) for item in spoken}
    assert "unpronounceable_latex_in_speech" in spoken_types
    assert "raw_url_in_speech" in spoken_types


def test_book_text_hygiene_and_quality_audit_integration(tmp_path: Path):
    root, _src_id, evd_id = _make_seeded_project(tmp_path)
    repeated = "Las sustituciones registradas se reproducen con herramientas simbólicas pero esto no sustituye revisión experta humana independiente."
    from studium.authoring.blueprint import store_blueprint

    store_blueprint(root, sections=[{"id": "ch-01", "title": "Introducción"}])
    for idx in range(4):
        res = record_paragraph(
            root,
            section="ch-01",
            text=f"Párrafo {idx} con $eta_{{t}} = 0.85$ y valor $1.007e-06$. {repeated}",
            excerpts=[evd_id],
        )
        assert res["status"] == "recorded"

    report = book_text_hygiene(root)
    assert report["passed"] is False
    issue_types = {str(item["type"]) for item in report["issues"]}
    assert "bare_greek_in_math" in issue_types
    assert "raw_scientific_notation" in issue_types
    assert "repetitive_boilerplate" in issue_types

    qa = book_quality_audit(root)
    qa_types = {str(item["type"]) for item in qa["issues"]}
    assert "bare_greek_in_math" in qa_types


def test_adaptive_multimodal_plans_and_workflow_verify(tmp_path: Path):
    root, _src_id, evd_id = _make_seeded_project(tmp_path)

    for obj in ("podcast", "flashcards", "video", "study_pack"):
        plan = agent_plan(root, objective=obj, discipline="Ingeniería aeroespacial")
        assert plan["status"] == "ok"
        assert plan["discipline"] == "engineering"
        task_ids = {str(t["id"]) for t in plan["tasks"]}
        assert {"research", "domain", "independent_review", "accessibility_review", "final_review"} <= task_ids

    started = workflow_start(root, objective="podcast", discipline="Ingeniería aeroespacial")
    assert started["status"] == "created"
    assert workflow_submit(root, task_id="research", artifacts=[evd_id], actor_agent="researcher-1")["status"] == "recorded"
    assert workflow_submit(root, task_id="domain", artifacts=[evd_id], actor_agent="specialist-1")["status"] == "recorded"
    # Submit a phantom POD-9999 and same actor for authoring and auditing
    assert workflow_submit(root, task_id="script", artifacts=["POD-9999"], actor_agent="agent-A")["status"] == "recorded"
    assert workflow_submit(root, task_id="podcast_objective_check", artifacts=["POD-9999"], actor_agent="tool-runner")["status"] == "recorded"
    assert workflow_submit(root, task_id="podcast_audit", artifacts=["MAU-9999"], actor_agent="agent-A")["status"] == "recorded"

    verified = workflow_verify(root)
    assert verified["status"] == "ok"
    assert verified["passed"] is False
    assert any(item["artifact"] == "POD-9999" for item in verified["phantom_artifacts"])
    assert any(item["artifact"] == "MAU-9999" for item in verified["phantom_artifacts"])
    assert len(verified["independence_warnings"]) == 1
    assert verified["independence_warnings"][0]["actor_agent"] == "agent-A"


def test_podcast_full_dual_verification_and_fail_closed_export(tmp_path: Path):
    root, _src_id, evd_id = _make_seeded_project(tmp_path)

    # Bad podcast: raw LaTeX in speech, single speaker in dialogue, missing grounding
    bad = record_podcast(
        root,
        title="Bernoulli defectuoso",
        format_kind="dialogue_host_expert",
        target_duration_minutes=1.0,
        author_agent="writer-agent",
        segments=[
            {
                "kind": "concept",
                "speaker": "Ana",
                "spoken_text": "La ecuación es \\frac{1}{2} \\rho v^2 sin citas.",
            }
        ],
    )
    assert bad["status"] == "recorded"
    assert bad["objective_check"]["passed"] is False
    bad_types = {str(i["type"]) for i in bad["objective_check"]["issues"]}
    assert {"missing_grounding", "unpronounceable_latex_in_speech", "dialogue_single_speaker"} <= bad_types
    blocked_export = export_podcast(root, bad["podcast"]["id"])
    assert blocked_export["status"] == "export.blocked"

    # Good podcast: grounded, two speakers, spoken language, pedagogical arc
    good = record_podcast(
        root,
        title="Bernoulli sin trampas",
        format_kind="dialogue_host_expert",
        target_duration_minutes=1.0,
        learning_objectives=["Distinguir cuándo se aplica Bernoulli y cuándo exige pérdidas de carga."],
        author_agent="podcast-author-1",
        segments=[
            {
                "kind": "hook",
                "speaker": "Elena",
                "spoken_text": "Hoy resolvemos una duda clásica en examen: por qué la presión baja cuando un fluido acelera en un estrechamiento.",
            },
            {
                "kind": "concept",
                "speaker": "Carlos",
                "spoken_text": "La clave está en conservar la energía mecánica por unidad de volumen a lo largo de una línea de corriente. Esto exige flujo estacionario, incompresible y sin viscosidad dominante.",
                "excerpts": [evd_id],
            },
            {
                "kind": "misconception_alert",
                "speaker": "Elena",
                "spoken_text": "Muchos estudiantes aplican esta igualdad atravesando una bomba o una válvula. Eso falla porque una bomba aporta energía y una válvula la disipa.",
                "excerpts": [evd_id],
            },
            {
                "kind": "active_recall_prompt",
                "speaker": "Carlos",
                "spoken_text": "Antes de seguir, piensa diez segundos: si el número de Mach supera cero coma tres en aire, ¿sigue siendo válida la forma incompresible?",
                "pause_after_seconds": 3.0,
                "excerpts": [evd_id],
            },
            {
                "kind": "recap",
                "speaker": "Elena",
                "spoken_text": "En resumen: comprueba siempre régimen estacionario, incompresible, no viscoso y ausencia de máquinas antes de escribir la suma de presiones.",
                "excerpts": [evd_id],
            },
        ],
    )
    pid = str(good["podcast"]["id"])
    check = check_podcast(root, pid)
    assert check["passed"] is True
    assert check["ready_for_production"] is False
    obj_sha = str(check["objective_check_sha256"])

    # Production export blocked until secondary-agent audit exists
    need_audit = export_podcast(root, pid)
    assert need_audit["status"] == "export.audit_required"

    # Watermarked draft export works when explicitly requested
    draft_exp = export_podcast(root, pid, allow_draft=True)
    assert draft_exp["status"] == "exported"
    assert draft_exp["verification_banner"] == "DRAFT_UNVERIFIED"

    # Opinion-only audit rejected
    opinion_rej = record_studio_audit(
        root,
        target=pid,
        role="podcast-script-auditor",
        reviewer_agent="auditor-2",
        objective_check_sha256="",
        note="Me parece muy bueno",
    )
    assert opinion_rej["status"] == "audit.opinion_rejected"

    # Self-approval rejected
    self_rej = record_studio_audit(
        root,
        target=pid,
        role="podcast-script-auditor",
        reviewer_agent="podcast-author-1",
        objective_check_sha256=obj_sha,
        excerpts=[evd_id],
    )
    assert self_rej["status"] == "audit.self_review_rejected"

    # Independent secondary-agent audit succeeds
    ok_audit = record_studio_audit(
        root,
        target=pid,
        role="podcast-script-auditor",
        reviewer_agent="podcast-auditor-independent",
        objective_check_sha256=obj_sha,
        excerpts=[evd_id],
        findings=["Verificada fidelidad con EVD-0001 y lenguaje oral sin LaTeX crudo."],
    )
    assert ok_audit["status"] == "recorded"
    assert ok_audit["audit_passed"] is True

    # Now production export succeeds with AUDIT_PASSED banner and produces all 4 files
    prod_exp = export_podcast(root, pid)
    assert prod_exp["status"] == "exported"
    assert "AUDIT_PASSED" in str(prod_exp["verification_banner"])
    for rel in prod_exp["files"].values():
        assert (root / str(rel)).is_file()
    assert "<speak" in (root / prod_exp["files"]["ssml"]).read_text(encoding="utf-8")
    assert "WEBVTT" in (root / prod_exp["files"]["vtt"]).read_text(encoding="utf-8")
    assert list_podcasts(root)["count"] == 2


def test_flashcards_dual_verification_checks_and_export(tmp_path: Path):
    root, _src_id, evd_id = _make_seeded_project(tmp_path)
    deck = create_deck(root, title="Fluidos · Bernoulli y conservación", section="ch-01", author_agent="card-author-1")
    assert deck["status"] == "created"
    deck_id = str(deck["deck"]["id"])

    # Ungrounded flashcard rejected immediately
    ungrounded = add_flashcard(root, deck_id=deck_id, front="¿Qué es Bernoulli?", back="Conservación de energía")
    assert ungrounded["status"] == "flashcard.grounding_failed"

    # Add valid cards (basic_qa + cloze + error_spotting)
    c1 = add_flashcard(
        root,
        deck_id=deck_id,
        card_type="basic_qa",
        front="¿Qué cuatro hipótesis exige la ecuación de Bernoulli incompresible?",
        back="Flujo estacionario, incompresible, no viscoso y a lo largo de una línea de corriente.",
        explanation="Sin máquinas de eje ni intercambio térmico relevante.",
        bloom_level="remember",
        difficulty="basic",
        excerpts=[evd_id],
    )
    c2 = add_flashcard(
        root,
        deck_id=deck_id,
        card_type="cloze",
        front="En Bernoulli incompresible, la suma $p + \\frac{1}{2}\\rho v^2 + {{c1::\\rho g z}}$ se conserva.",
        back="$\\rho g z$ (energía potencial gravitatoria por unidad de volumen).",
        bloom_level="understand",
        difficulty="intermediate",
        excerpts=[evd_id],
    )
    c3 = add_flashcard(
        root,
        deck_id=deck_id,
        card_type="error_spotting",
        front="Un alumno aplica Bernoulli entre entrada y salida de una bomba centrífuga. ¿Cuál es el error?",
        back="Omitir el trabajo de eje aportado por la bomba ($H_B > 0$) y las pérdidas viscosas.",
        bloom_level="analyze",
        difficulty="exam",
        excerpts=[evd_id],
    )
    assert c1["status"] == c2["status"] == c3["status"] == "recorded"

    chk = check_deck(root, deck_id)
    assert chk["passed"] is True
    assert export_deck(root, deck_id)["status"] == "export.audit_required"

    # Independent audit -> export
    aud = record_studio_audit(
        root,
        target=deck_id,
        role="flashcard-pedagogy-auditor",
        reviewer_agent="card-reviewer-2",
        objective_check_sha256=str(chk["objective_check_sha256"]),
        excerpts=[evd_id],
    )
    assert aud["status"] == "recorded"
    exp = export_deck(root, deck_id)
    assert exp["status"] == "exported"
    anki_text = (root / exp["files"]["anki_tsv"]).read_text(encoding="utf-8")
    assert "#separator:tab" in anki_text
    assert "CRD-0001" in anki_text
    assert list_decks(root)["count"] == 1

    # Adding a broken cloze card with answer leakage invalidates the audit and fails objective checks
    bad_deck = create_deck(root, title="Mazo defectuoso", author_agent="card-author-1")
    bd_id = str(bad_deck["deck"]["id"])
    add_flashcard(
        root,
        deck_id=bd_id,
        card_type="cloze",
        front="Sin huecos de cloze válidos.",
        back="Respuesta",
        excerpts=[evd_id],
    )
    add_flashcard(
        root,
        deck_id=bd_id,
        card_type="basic_qa",
        front="¿Por qué flujo estacionario incompresible es necesario?",
        back="flujo estacionario incompresible",
        excerpts=[evd_id],
    )
    bad_chk = check_deck(root, bd_id)
    assert bad_chk["passed"] is False
    bad_types = {str(i["type"]) for i in bad_chk["issues"]}
    assert "invalid_cloze_syntax" in bad_types
    assert "answer_leaked_in_front" in bad_types


def test_video_storyboard_dual_verification_sync_mayer_and_export(tmp_path: Path):
    root, _src_id, evd_id = _make_seeded_project(tmp_path)

    # Bad video: overflows scene duration, missing alt_text, missing figure_id, Mayer redundancy
    bad = record_video(
        root,
        title="Vídeo desincronizado",
        author_agent="video-author-1",
        scenes=[
            {
                "title": "Escena saturada",
                "duration_seconds": 3.0,
                "narration": "Esta locución es muchísimo más larga que tres segundos porque contiene demasiadas palabras explicando la ecuación de Bernoulli con detalle completo para comprobar que el verificador detecta desincronización temporal.",
                "on_screen_text": "Esta locución es muchísimo más larga que tres segundos porque contiene demasiadas palabras explicando la ecuación de Bernoulli con detalle completo.",
                "visual_type": "figure_ref",
                "visual_spec": "Mostrar figura inexistente",
                "alt_text": "",
                "excerpts": [evd_id],
            }
        ],
    )
    assert bad["objective_check"]["passed"] is False
    bad_types = {str(i["type"]) for i in bad["objective_check"]["issues"]}
    assert {
        "figure_ref_without_id",
        "narration_overflows_scene",
        "mayer_redundancy_violation",
        "missing_alt_text",
    } <= bad_types

    # Good video
    good = record_video(
        root,
        title="Bernoulli explicado visualmente",
        style="manim_math",
        aspect_ratio="16:9",
        target_duration_minutes=1.0,
        author_agent="video-author-1",
        scenes=[
            {
                "title": "Portada",
                "duration_seconds": 6.0,
                "narration": "Veamos cómo cambia la presión en un estrechamiento.",
                "on_screen_text": "Ecuación de Bernoulli",
                "visual_type": "title_card",
                "visual_spec": "Título limpio sobre esquema de conducto convergente",
                "alt_text": "Portada con el título Ecuación de Bernoulli y un conducto convergente.",
            },
            {
                "title": "Balance energético",
                "duration_seconds": 14.0,
                "narration": "A lo largo de una línea de corriente, si el flujo es estacionario, incompresible y no viscoso, el aumento de energía cinética se compensa con una caída de presión estática.",
                "on_screen_text": "$p + \\frac{1}{2}\\rho v^2 + \\rho g z = \\mathrm{cte}$",
                "visual_type": "equation_animation",
                "visual_spec": "Animar cada término energético al pasar una partícula por la garganta",
                "alt_text": "Animación de la ecuación de Bernoulli con la presión disminuyendo en la garganta.",
                "excerpts": [evd_id],
            },
            {
                "title": "Resumen visual",
                "duration_seconds": 10.0,
                "narration": "Comprueba siempre las cuatro hipótesis antes de usar esta fórmula en examen.",
                "on_screen_text": "Estacionario · Incompresible · No viscoso · Línea de corriente",
                "visual_type": "recap_card",
                "visual_spec": "Cuatro iconos verificados en pantalla",
                "alt_text": "Tarjeta resumen con las cuatro hipótesis de Bernoulli.",
                "excerpts": [evd_id],
            },
        ],
    )
    vid_id = str(good["video"]["id"])
    chk = check_video(root, vid_id)
    assert chk["passed"] is True
    assert export_video(root, vid_id)["status"] == "export.audit_required"

    aud = record_studio_audit(
        root,
        target=vid_id,
        role="video-storyboard-auditor",
        reviewer_agent="video-auditor-2",
        objective_check_sha256=str(chk["objective_check_sha256"]),
        excerpts=[evd_id],
    )
    assert aud["status"] == "recorded"
    exp = export_video(root, vid_id)
    assert exp["status"] == "exported"
    assert "AUDIT_PASSED" in str(exp["verification_banner"])
    storyboard = json.loads((root / exp["files"]["storyboard_json"]).read_text(encoding="utf-8"))
    assert len(storyboard["scenes"]) == 3
    assert storyboard["scenes"][1]["start_seconds"] == 6.0
    assert storyboard["scenes"][1]["end_seconds"] == 20.0
    assert list_videos(root)["count"] == 2


def test_mcp_and_cli_expose_hygiene_workflow_verify_and_studio_tools(tmp_path: Path, capsys):
    root, _src_id, evd_id = _make_seeded_project(tmp_path)
    session = open_workspace(str(tmp_path))
    session.active = root

    # MCP dispatch round-trip
    hygiene = dispatch("studium_text_hygiene_check", {"text": "Valor $1.007e-06$", "language": "es"}, session=session)
    assert hygiene["status"] == "ok"
    assert hygiene["warnings"] >= 1

    deck = dispatch("studium_flashcard_deck_create", {"title": "Mazo MCP", "author_agent": "mcp-author"}, session=session)
    assert deck["status"] == "created"
    did = str(deck["deck"]["id"])
    card = dispatch(
        "studium_flashcard_add",
        {
            "deck_id": did,
            "front": "¿Qué ocurre con la presión al aumentar la velocidad en un Venturi ideal?",
            "back": "La presión estática disminuye al aumentar la energía cinética.",
            "excerpts": [evd_id],
        },
        session=session,
    )
    assert card["status"] == "recorded"
    chk = dispatch("studium_flashcard_check", {"deck_id": did}, session=session)
    assert chk["passed"] is True
    aud = dispatch(
        "studium_studio_audit",
        {
            "target": did,
            "role": "flashcard-pedagogy-auditor",
            "reviewer_agent": "mcp-auditor",
            "objective_check_sha256": chk["objective_check_sha256"],
            "excerpts": [evd_id],
        },
        session=session,
    )
    assert aud["status"] == "recorded"
    exp = dispatch("studium_flashcard_export", {"deck_id": did}, session=session)
    assert exp["status"] == "exported"

    # CLI round-trip
    assert cli_main(["agent-plan", "--objective", "study_pack", "--project", str(root)]) == 0
    assert cli_main(["hygiene", "--project", str(root)]) == 0
    assert cli_main(["flashcards", "list", "--project", str(root)]) == 0
    capsys.readouterr()
