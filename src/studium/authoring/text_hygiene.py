"""Deterministic typography, math-syntax, locale, and spoken-text hygiene checks.

This module inspects stored educational text (book paragraphs, problems,
flashcards, podcast scripts, and video narrations) without invoking an LLM or
modifying stored records. Code regions stay opaque via ``literals.mask_code``.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path

from studium.authoring.languages import book_language
from studium.authoring.literals import mask_code
from studium.storage.records import PARAGRAPHS, PROBLEMS, fold_by_id

_UNICODE_SUP = re.compile(r"[²³⁴⁵⁶⁷⁸⁹]")
_MATH_ID = re.compile(r"(?:\\\(|(?<!\\)\$)\s*[A-Z]{1,4}\d{2,4}(?:-\d{2,4})?(?:-[A-Z])?\b")
_BROKEN_EXP_SPLIT = re.compile(r"\^\{[^}]*\}\$\.\d+")
_PLACEHOLDER = re.compile(
    r"(?:\b(?:TODO|FIXME|TBD|LOREM\s+IPSUM)\b|\bconcepts\s+planned\b|\[(?:INSERT|COMPLETAR|PENDIENTE)[^\]]*\])",
    re.IGNORECASE,
)
_OVERPRECISE_FLOAT = re.compile(r"(?<![A-Za-z0-9.])\d+[.,]\d{7,}(?!\d|\.\d)")
_KNOWN_EXACT_CONSTANTS = frozenset(
    {
        "8.314462618",
        "8,314462618",
        "0.45359237",
        "0,45359237",
        "4.448221615",
        "4,448221615",
        "3.14159265",
        "3,14159265",
        "3.1415926535",
        "3,1415926535",
        "1.602176634",
        "1,602176634",
        "6.62607015",
        "6,62607015",
    }
)
_BARE_GREEK_LONG = re.compile(
    r"(?<![A-Za-z\\])(alpha|beta|gamma|delta|epsilon|varepsilon|zeta|eta|theta|kappa|lambda|rho|sigma|tau|phi|varphi|psi|omega)(?![A-Za-z])"
)
_BARE_GREEK_SHORT = re.compile(r"(?<!\\)(?:(?<=[\s(/=+\-_,])(?:mu|nu)(?=[\s)/=+\-_,.]|$))")
_MATH_REGION = re.compile(
    r"((?<!\\)\$\$.*?(?<!\\)\$\$"
    r"|\\\[.*?\\\]"
    r"|\\\(.*?\\\)"
    r"|(?<!\\)\$(?!\$)(?:\\.|[^$\\])+(?<!\\)\$)",
    re.DOTALL,
)
_TEXT_MACRO = re.compile(r"\\(?:mathrm|text|textrm|textbf|textit|operatorname|label|ref|eqref|cite|url|href)\{[^}]*\}")
_DIM_MACRO = re.compile(
    r"\\(?:hspace|vspace|scalebox|resizebox|rule|kern|mkern|raisebox|setlength|addtolength)\{[^}]*$"
)
_SPOKEN_LATEX = re.compile(
    r"\\(?:frac|int|sum|prod|sqrt|begin|end|left|right|alpha|beta|gamma|delta|theta|sigma|omega|lambda|cdot|times|neq|leq|geq|approx|pm|infty|partial|nabla)\b"
    r"|(?<!\\)\$(?!\s*\d)[^$\n]+\$"
    r"|\\\([^)]+\\\)"
    r"|[A-Za-z][_^]\{[^}]+\}"
)
_SPOKEN_URL = re.compile(r"https?://\S+")

_COMMA_DECIMAL_LANGUAGES = frozenset({"es", "spanish", "fr", "french", "de", "german", "it", "italian", "pt", "portuguese"})


def _find_sci_notation(text: str) -> str | None:
    """Find raw computer scientific notation (e.g. ``1.007e-06``) in linear time."""
    length = len(text)
    index = 0
    while index < length:
        if text[index] in "eE" and index + 2 < length and text[index + 1] in "+-" and text[index + 2].isdigit():
            exp_end = index + 2
            while exp_end < length and text[exp_end].isdigit():
                exp_end += 1
            if exp_end == length or not (text[exp_end].isalnum() or text[exp_end] == "_"):
                mant_start = index
                while mant_start > 0 and text[mant_start - 1].isdigit():
                    mant_start -= 1
                if mant_start < index:
                    if mant_start >= 2 and text[mant_start - 1] in ".," and text[mant_start - 2].isdigit():
                        mant_start -= 2
                        while mant_start > 0 and text[mant_start - 1].isdigit():
                            mant_start -= 1
                    before = text[mant_start - 1] if mant_start > 0 else ""
                    if not before or (not before.isascii() or (not before.isalnum() and before != "\\")):
                        return text[mant_start:exp_end]
            index = exp_end
            continue
        index += 1
    return None


def _find_corrupted_subscript(text: str) -> str | None:
    """Find corrupted ``word\\(_subscript`` sequences in linear time."""
    length = len(text)
    pos = 0
    while True:
        idx = text.find("\\(_", pos)
        if idx < 0:
            return None
        if idx > 0 and text[idx - 1].isalpha() and idx + 3 < length and text[idx + 3].isascii() and text[idx + 3].isalnum():
            start = idx - 1
            while start > 0 and text[start - 1].isalpha():
                start -= 1
            return text[max(0, start - 6) : idx + 15].strip()
        pos = idx + 3


def _unbalanced_math(text: str) -> str | None:
    if _BROKEN_EXP_SPLIT.search(text):
        return "split exponent across math delimiter"
    # Count unescaped single '$' (ignoring '$$')
    without_double = re.sub(r"(?<!\\)\$\$", "", text)
    single_dollars = re.findall(r"(?<!\\)\$", without_double)
    if len(single_dollars) % 2 != 0:
        return "odd number of unescaped '$' math delimiters"
    open_inline = len(re.findall(r"(?<!\\)\\\(", text))
    close_inline = len(re.findall(r"(?<!\\)\\\)", text))
    if open_inline != close_inline:
        return f"mismatched inline math delimiters: {open_inline} '\\(' vs {close_inline} '\\)'"
    open_display = len(re.findall(r"(?<!\\)\\\[", text))
    close_display = len(re.findall(r"(?<!\\)\\\]", text))
    if open_display != close_display:
        return f"mismatched display math delimiters: {open_display} '\\[' vs {close_display} '\\]'"
    return None


def inspect_text_hygiene(
    text: str,
    *,
    language: str = "es",
    mode: str = "prose",
) -> list[dict[str, object]]:
    """Return deterministic hygiene findings for one text block.

    ``mode`` is ``"prose"`` (books, problems, flashcards, on-screen text) or
    ``"spoken"`` (podcast scripts and video voiceover narrations).
    """
    if not text or not text.strip():
        return []
    masked = mask_code(text)
    findings: list[dict[str, object]] = []

    def add(kind: str, severity: str, match: str, suggestion: str) -> None:
        findings.append(
            {
                "type": kind,
                "severity": severity,
                "evidence": match[:120],
                "method": "deterministic_text_hygiene",
                "suggestion": suggestion,
            }
        )

    if mode == "spoken":
        latex_hit = _SPOKEN_LATEX.search(masked)
        if latex_hit:
            add(
                "unpronounceable_latex_in_speech",
                "ERROR",
                latex_hit.group(0),
                "Rewrite mathematical expressions in natural spoken language for audio/TTS and put symbols in pronunciation_notes or on-screen text.",
            )
        url_hit = _SPOKEN_URL.search(masked)
        if url_hit:
            add(
                "raw_url_in_speech",
                "WARNING",
                url_hit.group(0),
                "Do not read raw URLs aloud; move URLs to show notes or citation metadata.",
            )
    else:
        unbalanced = _unbalanced_math(masked)
        if unbalanced is not None:
            add(
                "unbalanced_math_delimiters",
                "ERROR",
                unbalanced,
                "Balance all math delimiters ($...$, \\(...\\), \\[...\\]) and avoid splitting exponents across '$'.",
            )

    sci_hit = _find_sci_notation(masked)
    if sci_hit is not None:
        add(
            "raw_scientific_notation",
            "WARNING",
            sci_hit,
            "Replace raw computer scientific notation (e.g. 1.007e-06) with typeset powers of ten or spoken phrasing.",
        )

    uni_hit = _UNICODE_SUP.search(masked)
    if uni_hit:
        add(
            "raw_unicode_superscript",
            "WARNING",
            masked[max(0, uni_hit.start() - 10) : uni_hit.end() + 10].strip(),
            "Use LaTeX exponents in written math (e.g. $\\mathrm{m^2}$) or spoken words in audio instead of raw Unicode superscripts.",
        )

    sub_hit = _find_corrupted_subscript(masked)
    if sub_hit is not None:
        add(
            "corrupted_math_subscript",
            "ERROR",
            sub_hit,
            "Fix corrupted word\\(_subscript\\) syntax; put the full symbol inside math mode or use plain prose.",
        )

    id_hit = _MATH_ID.search(masked)
    if id_hit:
        add(
            "math_mode_identifier",
            "WARNING",
            id_hit.group(0),
            "Render record/problem identifiers in upright text (e.g. \\textbf{C01-01-R}), not inside math mode.",
        )

    ph_hit = _PLACEHOLDER.search(masked)
    if ph_hit:
        add(
            "placeholder_leak",
            "ERROR",
            ph_hit.group(0),
            "Replace unresolved placeholder text before auditing or exporting.",
        )

    for flt in _OVERPRECISE_FLOAT.finditer(masked):
        token = flt.group(0)
        if token not in _KNOWN_EXACT_CONSTANTS:
            add(
                "overprecise_float",
                "WARNING",
                token,
                "Round numerical outputs to physically meaningful significant figures consistent with the input data.",
            )
            break

    if mode != "spoken":
        lang_key = language.strip().lower().split("-")[0]
        check_comma = lang_key in _COMMA_DECIMAL_LANGUAGES
        for match in _MATH_REGION.finditer(masked):
            segment = match.group(0)
            cleaned = _TEXT_MACRO.sub("", segment)
            greek_hit = _BARE_GREEK_LONG.search(cleaned) or _BARE_GREEK_SHORT.search(cleaned)
            if greek_hit:
                add(
                    "bare_greek_in_math",
                    "ERROR",
                    segment,
                    f"Add a leading backslash to Greek letter '{greek_hit.group(0).strip()}' inside math mode.",
                )
            if check_comma:
                for dot in re.finditer(r"(?<![A-Za-z0-9.])\d+\.\d+(?![.\d])", cleaned):
                    prefix = cleaned[max(0, dot.start() - 25) : dot.start()]
                    suffix = cleaned[dot.end() : dot.end() + 10]
                    if _DIM_MACRO.search(prefix) or re.match(r"^(?:em|ex|pt|bp|mm|cm|in|\\linewidth)", suffix):
                        continue
                    add(
                        "locale_decimal_dot_in_math",
                        "WARNING",
                        dot.group(0),
                        "Use the Spanish/European decimal comma ({,}) inside math expressions for consistency with the book language.",
                    )
                    break

    return findings


def _project_language_code(root: Path) -> str:
    info = book_language(root)
    return info.tag if info is not None else "es"


def book_text_hygiene(root: Path) -> dict[str, object]:
    """Run deterministic text hygiene checks across stored paragraphs and problems."""
    language = _project_language_code(root)
    issues: list[dict[str, object]] = []
    sentence_counts: Counter[str] = Counter()
    sentence_records: dict[str, list[str]] = {}

    for record in fold_by_id(root / PARAGRAPHS):
        text = str(record.get("text") or "")
        record_id = str(record.get("id") or "")
        section = record.get("section")
        for finding in inspect_text_hygiene(text, language=language, mode="prose"):
            issues.append({"record": record_id, "section": section, **finding})
        for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
            normalized = " ".join(sentence.split())
            if len(normalized.split()) >= 15:
                sentence_counts[normalized] += 1
                sentence_records.setdefault(normalized, []).append(record_id)

    for record in fold_by_id(root / PROBLEMS):
        record_id = str(record.get("id") or "")
        section = record.get("section")
        fields = [str(record.get("statement") or ""), str(record.get("answer") or "")]
        solution = record.get("solution")
        if isinstance(solution, dict):
            for key in ("development", "result", "interpretation", "model"):
                if isinstance(solution.get(key), str):
                    fields.append(str(solution[key]))
        joined = "\n".join(part for part in fields if part.strip())
        for finding in inspect_text_hygiene(joined, language=language, mode="prose"):
            issues.append({"record": record_id, "section": section, **finding})

    for sentence, count in sentence_counts.items():
        if count >= 4:
            issues.append(
                {
                    "record": sentence_records[sentence][0],
                    "section": None,
                    "type": "repetitive_boilerplate",
                    "severity": "WARNING",
                    "evidence": f"Repeated {count} times: {sentence[:90]}",
                    "method": "deterministic_text_hygiene",
                    "suggestion": "Move repeated disclaimers or boilerplate once into the preface/methodology section.",
                }
            )

    fingerprint = hashlib.sha256(
        "\n".join(f"{item['record']}:{item['type']}:{item['evidence']}" for item in issues).encode("utf-8")
    ).hexdigest()
    errors = sum(1 for item in issues if item["severity"] == "ERROR")
    warnings = sum(1 for item in issues if item["severity"] == "WARNING")
    return {
        "status": "ok",
        "language": language,
        "passed": errors == 0,
        "errors": errors,
        "warnings": warnings,
        "issues": issues,
        "fingerprint": fingerprint,
    }
