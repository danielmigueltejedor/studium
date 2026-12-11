"""Discipline-aware agent planning and resumable, evidence-neutral coordination.

This module does not invoke an LLM or certify academic work. MCP clients execute
the tasks and use Studium's existing evidence, verification and publishing tools.
"""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import TypedDict

from studium.storage.init_project import load_project_toml
from studium.storage.locking import ProjectLocked, project_lock
from studium.storage.migrate import utc_now
from studium.storage.records import (
    AUDITS,
    CLAIMS,
    DERIVATIONS,
    EXCERPTS,
    FIGURES,
    FLASHCARD_DECKS,
    FLASHCARDS,
    PARAGRAPHS,
    PODCASTS,
    PROBLEMS,
    PUBLIC_BIBLIOGRAPHY,
    STUDIO_AUDITS,
    VIDEOS,
    atomic_write_text,
    fold_by_id,
)

_WORKFLOW = ".studium/agent-workflow.json"

# Domain-specific tasks are *not* interchangeable: e.g. history requires
# primary-source interpretation, not a numerical worked problem.
class DisciplineSpec(TypedDict):
    terms: tuple[str, ...]
    specialist: str
    activity: str
    checker: str


_DISCIPLINES: dict[str, DisciplineSpec] = {
    "history": {
        "terms": ("historia", "history", "historiografia", "medieval", "antigua", "modern history"),
        "specialist": "historiador del periodo",
        "activity": "comentario comparado de fuentes y análisis causal",
        "checker": "crítica documental e historiográfica; contrastar fuentes primarias",
    },
    "biology": {
        "terms": ("biologia", "biology", "genetica", "ecologia", "botanica", "bioquimica", "medicina", "medicine", "fisiologia"),
        "specialist": "biólogo o especialista en ciencias de la vida",
        "activity": "interpretación de experimentos, procesos y estudios de caso",
        "checker": "contraste con evidencia experimental y métodos del estudio",
    },
    "politics": {
        "terms": ("politica", "politics", "political", "gobierno", "democracia", "politologia", "economia", "economics", "sociologia"),
        "specialist": "especialista en ciencias políticas o sociales",
        "activity": "análisis de instituciones y comparación de políticas públicas",
        "checker": "contraste de datos, perspectivas y calidad metodológica",
    },
    "mathematics": {
        "terms": ("matematic", "mathemat", "algebra", "calculo", "calculus", "geometria", "estadistica", "statistics", "probabilidad"),
        "specialist": "matemático de la especialidad",
        "activity": "ejercicios graduados y demostraciones justificadas",
        "checker": "demostración independiente, contraejemplos y verificación simbólica",
    },
    "engineering": {
        "terms": (
            "ingenier",
            "engineering",
            "fisica",
            "physics",
            "fluid",
            "fluidos",
            "termodinamica",
            "aeroespacial",
            "aerospace",
            "estructuras",
            "turbomaquinas",
            "cohete",
            "quimica",
            "chemistry",
            "materiales",
        ),
        "specialist": "ingeniero o físico de la especialidad",
        "activity": "problemas de modelado con hipótesis y unidades explícitas",
        "checker": "reproducción independiente, dimensiones, conservación y validación física",
    },
    "programming": {
        "terms": ("programac", "programming", "software", "informatica", "rust", "python", "algoritm"),
        "specialist": "ingeniero de software del área",
        "activity": "ejercicios de código, depuración y proyectos graduales",
        "checker": "revisión de código, pruebas reproducibles y seguridad",
    },
    "languages": {
        "terms": ("idioma", "language", "ingles", "english", "frances", "linguistic", "linguistica"),
        "specialist": "lingüista y docente de la lengua",
        "activity": "comprensión, conversación, escritura y corrección guiada",
        "checker": "rúbricas de competencia y retroalimentación lingüística",
    },
    "humanities": {
        "terms": ("filosofia", "philosophy", "literatura", "literature", "arte", "art history"),
        "specialist": "especialista de humanidades",
        "activity": "lectura crítica, análisis textual y argumentación",
        "checker": "crítica de fuentes e interpretaciones justificadas",
    },
    "general": {
        "terms": (),
        "specialist": "especialista en el tema específico",
        "activity": "actividades ajustadas a las competencias, sin exigir problemas numéricos",
        "checker": "contrastar las afirmaciones con fuentes y métodos pertinentes",
    },
}

_PROFILE_DEFAULT = {
    "STEM": "engineering",
    "LIFE_SCIENCES": "biology",
    "SOCIAL_SCIENCES": "politics",
    "HUMANITIES": "humanities",
    "LAW": "humanities",
    "COMPUTER_SCIENCE": "programming",
    "GENERAL": "general",
}
_OBJECTIVES = frozenset(
    {"book", "chapter", "activity", "edition", "review", "podcast", "flashcards", "video", "study_pack"}
)
_STUDIO_OBJECTIVES = frozenset({"podcast", "flashcards", "video", "study_pack"})
_AUTHORING_TASK_IDS = frozenset({"theory", "activities", "script", "cards", "storyboard"})
_REVIEW_TASK_IDS = frozenset(
    {
        "independent_review",
        "source_audit",
        "final_review",
        "podcast_audit",
        "flashcard_audit",
        "video_audit",
        "accessibility_review",
    }
)
_PREFIX_TABLES: dict[str, str] = {
    "SRC": PUBLIC_BIBLIOGRAPHY,
    "EVD": EXCERPTS,
    "PAR": PARAGRAPHS,
    "PRB": PROBLEMS,
    "FIG": FIGURES,
    "REV": AUDITS,
    "CLM": CLAIMS,
    "DER": DERIVATIONS,
    "POD": PODCASTS,
    "DCK": FLASHCARD_DECKS,
    "CRD": FLASHCARDS,
    "VID": VIDEOS,
    "MAU": STUDIO_AUDITS,
}


def _normal(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in value if not unicodedata.combining(char))


def _discipline(root: Path, requested: object) -> tuple[str, str] | None:
    document = load_project_toml(root)
    course = document.get("course")
    course = course if isinstance(course, dict) else {}
    label = str(course.get("name") or "")
    if requested is not None and (not isinstance(requested, str) or not requested.strip() or len(requested) > 120):
        return None
    text = requested.strip() if isinstance(requested, str) else label
    normalized = _normal(text)
    for key, spec in _DISCIPLINES.items():
        if key != "general" and any(term in normalized for term in spec["terms"]):
            return key, text
    if requested is not None:
        return "general", text
    profile = str(course.get("domain_profile") or "GENERAL")
    return _PROFILE_DEFAULT.get(profile, "general"), text


def _depend(task: dict[str, object], dependency: str) -> None:
    """Add one DAG prerequisite to an existing planned task."""
    links = task.get("depends_on")
    if isinstance(links, list):
        links.append(dependency)


def _studio_tasks(objective: str, spec: DisciplineSpec, key: str) -> list[dict[str, object]]:
    """Build a discipline-aware secondary-agent DAG for podcast, flashcards, video, or study_pack."""
    tasks: list[dict[str, object]] = [
        {
            "id": "research",
            "role": "investigador de fuentes",
            "recommended_agent": "bibliography-researcher",
            "depends_on": [],
            "deliverable": "fuentes verificables, fragmentos EVD- y pasajes PAR-/PRB- de respaldo",
        },
        {
            "id": "domain",
            "role": str(spec["specialist"]),
            "recommended_agent": "subject-specialist",
            "depends_on": ["research"],
            "deliverable": "objetivos de aprendizaje, rigor conceptual y errores típicos a abordar",
        },
    ]
    audit_deps: list[str] = []
    if objective in {"podcast", "study_pack"}:
        tasks.extend(
            [
                {
                    "id": "script",
                    "role": "guionista educativo de podcast",
                    "recommended_agent": "learning-designer",
                    "depends_on": ["domain"],
                    "deliverable": "episodio POD- estructurado en segmentos con citas EVD-/PAR- y lenguaje oral natural",
                    "objective_tool": "studium_podcast_record",
                },
                {
                    "id": "podcast_objective_check",
                    "role": "verificador objetivo de podcast",
                    "depends_on": ["script"],
                    "deliverable": "ejecutar studium_podcast_check (citas, WPM, ausencia de LaTeX crudo en voz, estructura didáctica)",
                    "objective_tool": "studium_podcast_check",
                },
                {
                    "id": "podcast_audit",
                    "role": "auditor secundario de guion de podcast",
                    "recommended_agent": "podcast-script-auditor",
                    "depends_on": ["podcast_objective_check"],
                    "deliverable": "auditoría independiente MAU- con citas y huella objetiva (sin autoaprobación)",
                    "objective_tool": "studium_studio_audit",
                },
            ]
        )
        audit_deps.append("podcast_audit")
    if objective in {"flashcards", "study_pack"}:
        tasks.extend(
            [
                {
                    "id": "cards",
                    "role": "diseñador de tarjetas de estudio",
                    "recommended_agent": "assessment-architect",
                    "depends_on": ["domain"],
                    "deliverable": "mazo DCK- y tarjetas CRD- atómicas de recuerdo activo con progresión Bloom y citas",
                    "objective_tool": "studium_flashcard_add",
                },
                {
                    "id": "flashcard_objective_check",
                    "role": "verificador objetivo de tarjetas",
                    "depends_on": ["cards"],
                    "deliverable": "ejecutar studium_flashcard_check (atomicidad, fuga de respuesta, duplicados, higiene matemática y citas)",
                    "objective_tool": "studium_flashcard_check",
                },
                {
                    "id": "flashcard_audit",
                    "role": "auditor secundario de tarjetas de estudio",
                    "recommended_agent": "flashcard-pedagogy-auditor",
                    "depends_on": ["flashcard_objective_check"],
                    "deliverable": "auditoría independiente MAU- sobre rigor disciplinar y calidad de recuerdo activo",
                    "objective_tool": "studium_studio_audit",
                },
            ]
        )
        audit_deps.append("flashcard_audit")
    if objective in {"video", "study_pack"}:
        tasks.extend(
            [
                {
                    "id": "storyboard",
                    "role": "arquitecto de guion y storyboard de vídeo",
                    "recommended_agent": "learning-designer",
                    "depends_on": ["domain"],
                    "deliverable": "proyecto VID- escena a escena con locución, texto en pantalla, FIG- y alt_text",
                    "objective_tool": "studium_video_record",
                },
                {
                    "id": "video_objective_check",
                    "role": "verificador objetivo de vídeo",
                    "depends_on": ["storyboard"],
                    "deliverable": "ejecutar studium_video_check (sincronía audio-escena, principio de redundancia Mayer, citas, FIG- y accesibilidad)",
                    "objective_tool": "studium_video_check",
                },
                {
                    "id": "video_audit",
                    "role": "auditor secundario de storyboard y vídeo",
                    "recommended_agent": "video-storyboard-auditor",
                    "depends_on": ["video_objective_check"],
                    "deliverable": "auditoría independiente MAU- de rigor científico, carga cognitiva y accesibilidad",
                    "objective_tool": "studium_studio_audit",
                },
            ]
        )
        audit_deps.append("video_audit")

    if key in {"mathematics", "engineering", "programming"}:
        tasks.append(
            {
                "id": "independent_review",
                "role": "revisor cuantitativo independiente",
                "recommended_agent": "quantitative-verifier",
                "depends_on": list(audit_deps),
                "deliverable": str(spec["checker"]),
            }
        )
        final_deps = ["independent_review"]
    else:
        tasks.append(
            {
                "id": "independent_review",
                "role": "crítico adversarial y revisor de disciplina",
                "recommended_agent": "adversarial-critic",
                "depends_on": list(audit_deps),
                "deliverable": str(spec["checker"]),
            }
        )
        final_deps = ["independent_review"]

    tasks.append(
        {
            "id": "accessibility_review",
            "role": "revisor de accesibilidad y localización",
            "recommended_agent": "accessibility-localization",
            "depends_on": list(audit_deps),
            "deliverable": "subtítulos, texto alternativo, idioma consistente y claridad de lectura",
        }
    )
    final_deps.append("accessibility_review")
    tasks.append(
        {
            "id": "final_review",
            "role": "editor y auditor final multimodal",
            "recommended_agent": "scientific-editor",
            "depends_on": final_deps,
            "deliverable": "verificación de artefactos y exportación tras superar controles objetivos y auditoría MAU-",
            "objective_tool": "studium_agent_workflow_verify",
        }
    )
    return tasks


def agent_plan(
    root: Path, *, objective: object = "book", discipline: object = None, level: object = None
) -> dict[str, object]:
    """Return a plan, not a claim that agents have been executed."""
    if not isinstance(objective, str) or objective not in _OBJECTIVES:
        return {"status": "mcp.invalid_input", "message": "unsupported objective"}
    if level is not None and (not isinstance(level, str) or len(level) > 100 or not level.strip()):
        return {"status": "mcp.invalid_input", "message": "level must be non-empty text"}
    chosen = _discipline(root, discipline)
    if chosen is None:
        return {"status": "mcp.invalid_input", "message": "discipline must be non-empty text (max 120)"}
    key, topic = chosen
    spec = _DISCIPLINES[key]
    if objective in _STUDIO_OBJECTIVES:
        tasks = _studio_tasks(objective, spec, key)
        return {
            "status": "ok",
            "objective": objective,
            "discipline": key,
            "topic": topic,
            "level": level or "adaptar al proyecto y al estudiante",
            "activity": spec["activity"],
            "verification": spec["checker"],
            "tasks": tasks,
            "execution": "external_client_required",
            "academic_review": "not_established",
            "instructions": (
                "Los agentes redactan y auditan con evidencia; solo las herramientas deterministas y las revisiones "
                "humanas documentadas asignan estados de verificación. No aprobar la propia salida ni omitir citas."
            ),
        }
    tasks: list[dict[str, object]] = [
        {"id": "research", "role": "investigador de fuentes", "depends_on": [],
         "deliverable": "fuentes abiertas y fragmentos verificables con procedencia"},
        {"id": "domain", "role": str(spec["specialist"]), "depends_on": ["research"],
         "deliverable": "alcance, conceptos y supuestos específicos del tema"},
        {"id": "theory", "role": "autor de teoría", "depends_on": ["domain"],
         "deliverable": "explicación progresiva basada en evidencia y objetivos"},
        {"id": "activities", "role": "diseñador de actividades", "depends_on": ["domain"],
         "deliverable": str(spec["activity"])},
        {"id": "independent_review", "role": "revisor independiente de la disciplina",
         "depends_on": ["theory", "activities"], "deliverable": str(spec["checker"])},
        {"id": "source_audit", "role": "contrastador de fuentes", "depends_on": ["theory"],
         "deliverable": "trazabilidad por afirmación, discrepancias y datos insuficientes"},
        {"id": "pedagogy", "role": "experto en didáctica", "depends_on": ["activities", "independent_review"],
         "deliverable": "progresión, claridad, objetivos y evaluación apropiada"},
        {"id": "final_review", "role": "editor y auditor final",
         "depends_on": ["independent_review", "source_audit", "pedagogy"],
         "deliverable": "informe de bloqueos y pasos pendientes en los quality gates de Studium"},
    ]
    if objective == "review":
        # An existing work review inspects rather than generating new theory,
        # exercises and pedagogy. This is the cheapest independent audit plan.
        research, domain, _, _, reviewer, source_audit, _, final = tasks
        reviewer["depends_on"] = ["domain"]
        source_audit["depends_on"] = ["research"]
        final["depends_on"] = ["independent_review", "source_audit"]
        tasks = [research, domain, reviewer, source_audit, final]

    # Optional specialist stages are selected by scope and discipline rather
    # than launching every available Claude agent for every request. The stable
    # base tasks above remain backward compatible with existing MCP clients.
    by_id = {str(item["id"]): item for item in tasks}
    extra: list[dict[str, object]] = []
    if objective in {"book", "edition"}:
        curriculum: dict[str, object] = {
            "id": "curriculum",
            "role": "arquitecto curricular",
            "recommended_agent": "curriculum-architect",
            "depends_on": ["domain"],
            "deliverable": "objetivos, prerrequisitos y progresión por capítulos",
        }
        extra.append(curriculum)
        for task_id in ("theory", "activities"):
            _depend(by_id[task_id], "curriculum")
        if objective == "edition":
            extra.append({
                "id": "edition_analysis",
                "role": "analista de evolución de ediciones",
                "recommended_agent": "edition-evolution-analyst",
                "depends_on": ["domain"],
                "deliverable": "cambios concretos que mejoran la edición sin sobrescribir la anterior",
            })
            _depend(curriculum, "edition_analysis")
    if objective in {"book", "chapter", "edition"}:
        extra.append({
            "id": "concept_map",
            "role": "revisor de conceptos y prerrequisitos",
            "recommended_agent": "concept-map-auditor",
            "depends_on": ["theory"],
            "deliverable": "mapa de conceptos, saltos y confusiones entre contenidos",
        })
        _depend(by_id["final_review"], "concept_map")
        if key in {"history", "biology", "mathematics", "engineering", "politics", "humanities"}:
            extra.append({
                "id": "figure_audit",
                "role": "revisor de figuras y visualizaciones",
                "recommended_agent": "figure-visualization-auditor",
                "depends_on": ["theory"],
                "deliverable": "revisar figuras necesarias, procedencia, legibilidad y datos",
            })
            _depend(by_id["final_review"], "figure_audit")
    if objective in {"book", "chapter", "edition", "activity"}:
        extra.append({
            "id": "assessment_review",
            "role": "arquitecto de evaluaciones",
            "recommended_agent": "assessment-architect",
            "depends_on": ["activities"],
            "deliverable": "alineación de objetivos, actividades y rúbricas",
        })
        _depend(by_id["pedagogy"], "assessment_review")
        if key in {"mathematics", "engineering", "programming"}:
            extra.append({
                "id": "independent_solution",
                "role": "resolutor independiente",
                "recommended_agent": "independent-solver",
                "depends_on": ["activities"],
                "deliverable": "solución independiente y discrepancias antes de leer la respuesta original",
            })
            _depend(by_id["independent_review"], "independent_solution")
    if objective in {"book", "edition"}:
        extra.append({
            "id": "cross_chapter_review",
            "role": "auditor de coherencia global",
            "recommended_agent": "cross-chapter-consistency",
            "depends_on": ["source_audit", "pedagogy", "concept_map"],
            "deliverable": "inconsistencias, duplicidades y contradicciones entre capítulos",
        })
        _depend(by_id["final_review"], "cross_chapter_review")
    if objective in {"book", "chapter", "edition"}:
        extra.append({
            "id": "accessibility_review",
            "role": "revisor de accesibilidad y localización",
            "recommended_agent": "accessibility-localization",
            "depends_on": ["pedagogy"],
            "deliverable": "estructura, textos alternativos, terminología e idioma accesibles",
        })
        _depend(by_id["final_review"], "accessibility_review")
    tasks = [*tasks[:-1], *extra, tasks[-1]]
    return {
        "status": "ok",
        "objective": objective,
        "discipline": key,
        "topic": topic,
        "level": level or "adaptar al proyecto y al estudiante",
        "activity": spec["activity"],
        "verification": spec["checker"],
        "tasks": tasks,
        "execution": "external_client_required",
        "academic_review": "not_established",
        "instructions": (
            "Los agentes redactan y contrastan; solo las herramientas deterministas y las revisiones "
            "humanas documentadas asignan estados de verificación. No inventar citas ni aprobar la propia salida."
        ),
    }


def workflow_start(root: Path, *, objective: object = "book", discipline: object = None,
                   level: object = None) -> dict[str, object]:
    plan = agent_plan(root, objective=objective, discipline=discipline, level=level)
    if plan["status"] != "ok":
        return plan
    target = root / _WORKFLOW
    try:
        with project_lock(root):
            if target.exists():
                return {"status": "workflow.exists", "message": "A workflow already exists. Resume it first."}
            raw_tasks = plan["tasks"]
            task_list = raw_tasks if isinstance(raw_tasks, list) else []
            document = {
                **plan,
                "created_at": utc_now(),
                "tasks": [{**t, "status": "pending", "artifacts": []} for t in task_list if isinstance(t, dict)],
            }
            # Carry the original improvement request across MCP sessions. The
            # edition copy contains its own local metadata, not a shared queue.
            if objective == "edition":
                metadata_path = root / ".studium" / "edition.json"
                if metadata_path.is_file():
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                    document["edition_request"] = str(metadata.get("request") or "")
                    document["source_project"] = metadata.get("source_project")
                    document["target_version"] = metadata.get("version")
            atomic_write_text(target, json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}
    return {"status": "created", "workflow": document, "next_tool": "studium_agent_workflow_next"}


def workflow_next(root: Path) -> dict[str, object]:
    target = root / _WORKFLOW
    if not target.is_file():
        return {"status": "workflow.not_found", "message": "Start a workflow first."}
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return {"status": "workflow.invalid", "message": "Malformed workflow record."}
    tasks = data["tasks"]
    completed = {str(t.get("id")) for t in tasks if isinstance(t, dict) and t.get("status") == "submitted"}
    ready = [t for t in tasks if isinstance(t, dict) and t.get("status") == "pending"
             and all(dep in completed for dep in t.get("depends_on", []))]
    pending = [t for t in tasks if isinstance(t, dict) and t.get("status") == "pending"]
    return {"status": "ok", "objective": data.get("objective"), "discipline": data.get("discipline"),
            "edition_request": data.get("edition_request"),
            "source_project": data.get("source_project"), "target_version": data.get("target_version"),
            "ready": ready, "pending_count": len(pending), "all_submitted": not pending,
            "academic_review": "not_established",
            "note": "Submitted tasks are reports, not verified facts. Apply existing Studium audits before rendering."}


def workflow_submit(
    root: Path,
    *,
    task_id: object,
    artifacts: object,
    actor_agent: object = None,
    objective_fingerprint: object = None,
) -> dict[str, object]:
    if not isinstance(task_id, str) or not task_id:
        return {"status": "mcp.invalid_input", "message": "task_id required"}
    if (not isinstance(artifacts, list) or not artifacts or len(artifacts) > 50
            or not all(isinstance(a, str) and a.strip() and len(a) <= 250 for a in artifacts)):
        return {"status": "mcp.invalid_input", "message": "artifact IDs required (non-empty list)"}
    if actor_agent is not None and (not isinstance(actor_agent, str) or not actor_agent.strip() or len(actor_agent) > 120):
        return {"status": "mcp.invalid_input", "message": "actor_agent must be a non-empty string (max 120)"}
    if objective_fingerprint is not None and (
        not isinstance(objective_fingerprint, str) or not objective_fingerprint.strip() or len(objective_fingerprint) > 128
    ):
        return {"status": "mcp.invalid_input", "message": "objective_fingerprint must be a non-empty string"}
    target = root / _WORKFLOW
    try:
        with project_lock(root):
            if not target.is_file():
                return {"status": "workflow.not_found", "message": "Start a workflow first."}
            data = json.loads(target.read_text(encoding="utf-8"))
            tasks = data.get("tasks", [])
            found = next((t for t in tasks if isinstance(t, dict) and t.get("id") == task_id), None)
            if found is None or found.get("status") != "pending":
                return {"status": "workflow.invalid_task", "message": "Task unavailable or already submitted."}
            completed = {str(t.get("id")) for t in tasks if t.get("status") == "submitted"}
            if not all(dep in completed for dep in found.get("depends_on", [])):
                return {"status": "workflow.blocked", "message": "Prerequisite tasks are not submitted."}
            found["status"] = "submitted"
            found["artifacts"] = list(artifacts)
            if isinstance(actor_agent, str):
                found["actor_agent"] = actor_agent.strip()
            if isinstance(objective_fingerprint, str):
                found["objective_fingerprint"] = objective_fingerprint.strip()
            found["submitted_at"] = utc_now()
            atomic_write_text(target, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    except ProjectLocked:
        return {"status": "storage.locked", "message": "project is locked"}
    return {"status": "recorded", "task": task_id, "verification": "not_established",
            "next_tool": "studium_agent_workflow_next"}


def _stored_ids_by_prefix(root: Path) -> dict[str, set[str]]:
    known: dict[str, set[str]] = {}
    for prefix, relpath in _PREFIX_TABLES.items():
        ids: set[str] = set()
        for row in fold_by_id(root / relpath):
            identifier = row.get("id")
            if isinstance(identifier, str):
                ids.add(identifier)
        known[prefix] = ids
    # Also include user-uploaded sources from sources/manifest.jsonl if present
    manifest = root / "sources" / "manifest.jsonl"
    if manifest.is_file():
        for row in fold_by_id(manifest):
            identifier = row.get("id")
            if isinstance(identifier, str):
                known.setdefault("SRC", set()).add(identifier)
    return known


def workflow_verify(root: Path) -> dict[str, object]:
    """Cross-check submitted workflow artifacts against stored records and actor independence."""
    target = root / _WORKFLOW
    if not target.is_file():
        return {"status": "workflow.not_found", "message": "Start a workflow first."}
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return {"status": "workflow.invalid", "message": "Malformed workflow record."}
    known = _stored_ids_by_prefix(root)
    studio_audits = {
        str(row["id"]): row for row in fold_by_id(root / STUDIO_AUDITS) if isinstance(row.get("id"), str)
    }
    verified: list[dict[str, str]] = []
    phantom: list[dict[str, str]] = []
    untyped: list[dict[str, str]] = []
    rejected_audits: list[dict[str, str]] = []
    author_actors: dict[str, str] = {}
    reviewer_actors: dict[str, str] = {}

    for task in data["tasks"]:
        if not isinstance(task, dict) or task.get("status") != "submitted":
            continue
        tid = str(task.get("id") or "")
        actor = task.get("actor_agent")
        if isinstance(actor, str) and actor.strip():
            if tid in _AUTHORING_TASK_IDS:
                author_actors[tid] = actor.strip()
            elif tid in _REVIEW_TASK_IDS:
                reviewer_actors[tid] = actor.strip()
        for artifact in task.get("artifacts", []):
            if not isinstance(artifact, str):
                continue
            prefix = artifact.split("-", 1)[0] if "-" in artifact else ""
            if prefix in _PREFIX_TABLES:
                if artifact in known.get(prefix, set()):
                    if prefix == "MAU" and studio_audits.get(artifact, {}).get("verdict") != "approved":
                        rejected_audits.append(
                            {
                                "task": tid,
                                "artifact": artifact,
                                "verdict": str(studio_audits.get(artifact, {}).get("verdict") or "unknown"),
                            }
                        )
                    else:
                        verified.append({"task": tid, "artifact": artifact})
                else:
                    phantom.append({"task": tid, "artifact": artifact})
            else:
                untyped.append({"task": tid, "artifact": artifact})

    independence_warnings: list[dict[str, str]] = []
    for rev_task, rev_actor in reviewer_actors.items():
        for auth_task, auth_actor in author_actors.items():
            if rev_actor.casefold() == auth_actor.casefold():
                independence_warnings.append(
                    {
                        "author_task": auth_task,
                        "review_task": rev_task,
                        "actor_agent": rev_actor,
                        "message": "Same agent authored and reviewed; independent secondary-agent review required.",
                    }
                )

    pending = [t for t in data["tasks"] if isinstance(t, dict) and t.get("status") == "pending"]
    passed = not phantom and not rejected_audits and not independence_warnings and not pending
    return {
        "status": "ok",
        "objective": data.get("objective"),
        "passed": passed,
        "pending_count": len(pending),
        "verified_artifacts": verified,
        "phantom_artifacts": phantom,
        "rejected_audits": rejected_audits,
        "untyped_artifacts": untyped,
        "independence_warnings": independence_warnings,
        "human_review_required": True,
        "academic_review": "not_established",
    }
