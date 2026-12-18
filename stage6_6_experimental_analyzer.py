from typing import Any

from analyzer import analyze_incoming_message, extract_claims, has_negation

EXP_ANALYZER_VERSION = "stage6.6.experimental_analyzer.v1"

# Sentences that only tell the model HOW to answer, not WHAT is true.
FORMAT_INSTRUCTION_STARTERS = (
    "answer", "reply", "respond", "keep", "be brief", "be concise", "briefly",
    "please answer", "please reply", "please respond", "please keep", "please be",
    "in one", "in two", "in three", "in a few", "use bullet", "use a list",
    "format", "limit", "no more than", "just give", "only give",
)
MAX_TRAILING_INSTRUCTION_WORDS = 25


def _split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    current: list[str] = []
    for ch in text:
        current.append(ch)
        if ch in ".!?":
            s = "".join(current).strip()
            if s:
                sentences.append(s)
            current = []
    tail = "".join(current).strip()
    if tail:
        sentences.append(tail)
    return sentences


def looks_like_question_with_format_instructions(text: str) -> bool:
    """
    True when the message asks a question and everything after the last question mark
    is only an answer-format instruction, for example 'Answer in two short sentences.'
    Conservative: if anything after the last question mark could be a statement of fact,
    the original classification is kept.
    """
    stripped = text.strip()
    if "?" not in stripped or stripped.endswith("?"):
        return False
    trailing = stripped[stripped.rfind("?") + 1:].strip()
    if not trailing:
        return False
    if len(trailing.split()) > MAX_TRAILING_INSTRUCTION_WORDS:
        return False
    if extract_claims(trailing):
        return False
    if has_negation(trailing):
        return False
    for sentence in _split_sentences(trailing):
        lowered = " ".join(sentence.lower().split())
        if not lowered.startswith(FORMAT_INSTRUCTION_STARTERS):
            return False
    return True


def experimental_analyze_incoming_message(
    content: str,
    origin: str,
    active_same_task_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Wraps analyzer.analyze_incoming_message without modifying it.
    Only change: a user question followed solely by answer-format instructions is
    treated as a question (as analyzer.py already does for messages ending in '?'),
    so it is never compared against saved records for contradictions.
    Corrections, boilerplate and real questions are returned unchanged.
    """
    base = analyze_incoming_message(
        content=content,
        origin=origin,
        active_same_task_records=active_same_task_records,
    )
    if origin != "user" or base["info_type"] in ("question", "correction", "boilerplate"):
        base["experimental_reclassified"] = False
        return base
    if not looks_like_question_with_format_instructions(content):
        base["experimental_reclassified"] = False
        return base

    # Mirror analyzer.py's own question branch (priority 0.3, duplicate check only).
    result = dict(base)
    result.update(
        {
            "info_type": "question",
            "claims": {},
            "redundancy_status": "unique",
            "priority_score": 0.3,
            "version": 1,
            "has_conflict": 0,
            "duplicate_of_id": None,
            "duplicate_relation": None,
            "reinforce_target_id": None,
            "contradictions": [],
            "supersede_targets": [],
            "notes": [],
        }
    )
    for rec in active_same_task_records:
        if rec.get("origin") == origin and rec.get("content_hash") == base["content_hash"]:
            result["redundancy_status"] = "redundant_duplicate"
            result["duplicate_of_id"] = rec["record_id"]
            result["duplicate_relation"] = "duplicates"
            result["notes"].append("Exact duplicate question of " + rec["record_id"][:8] + ".")
            break
    result["notes"].append(
        "Stage 6.6 experimental: reclassified as question (question followed only by "
        "answer-format instructions); original type " + str(base["info_type"]) + " and "
        + str(len(base["contradictions"])) + " contradiction(s) discarded."
    )
    result["experimental_reclassified"] = True
    result["original_info_type"] = base["info_type"]
    result["original_contradictions"] = base["contradictions"]
    return result
