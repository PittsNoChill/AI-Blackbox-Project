from difflib import SequenceMatcher
import hashlib
import json
import re
from typing import Any

from config import (
    CONFLICT_TOPIC_OVERLAP_THRESHOLD,
    SIMILARITY_REDUNDANCY_THRESHOLD,
    SUPERSESSION_TOPIC_OVERLAP_THRESHOLD,
)

STOPWORDS = {
    "a", "about", "am", "an", "and", "any", "are", "as", "at", "be", "by",
    "can", "could", "did", "do", "does", "for", "from", "get", "had", "has",
    "have", "how", "i", "in", "is", "it", "its", "just", "me", "my", "of",
    "on", "or", "our", "please", "tell", "that", "the", "their", "them",
    "there", "these", "they", "this", "to", "us", "was", "we", "were",
    "what", "when", "where", "which", "who", "why", "will", "with", "would",
    "you", "your",
}

TOKEN_PATTERN = re.compile(r"[a-z0-9]+")

BOILERPLATE_PHRASES = {
    "ok", "okay", "k", "thanks", "thank you", "thanks a lot", "got it",
    "got it thanks", "sounds good", "cool", "sure", "great", "roger",
    "understood", "hi", "hello", "hey", "yep", "yup", "alright", "fine",
    "no problem", "noted", "makes sense", "all good",
}

CORRECTION_CUES = (
    "actually,", "actually ", "correction:", "correction ", "update:",
    "scratch that", "instead of ", "change the ", "change our ",
    "changed to ", "replace ", "revised to ", "revise our ", "make that ",
    "disregard ", "override ", "update our ", "update the ",
)

CONFIRMATION_CUES = (
    "confirmed", "confirming", "confirm that", "locked in", "approved",
    "agreed", "stick with", "keep the ", "keep our ", "yes, keep",
    "final decision", "stay with ",
)

CONSTRAINT_CUES = (
    "must", "never", "always", "hard cap", "budget cap", "hard budget",
    "limit", "at most", "at least", "do not", "don't", "cannot", "can't",
    "required", "strictly", "remember", "make sure", "deadline",
    "must stay", "hard limit",
)

QUESTION_STARTERS = (
    "what ", "how ", "why ", "when ", "where ", "who ", "which ",
    "can you ", "could you ", "is there ", "are there ", "do we ",
    "does ", "should we ", "will ",
)

QUERY_REQUEST_STARTERS = (
    "summarize ", "summary of ", "list ", "show ", "recap ",
    "give me ", "state ", "report ", "compare ", "explain ",
    "describe ", "review ", "in 1 ", "in 2 ", "in one ", "in two ",
)

NEGATION_TOKENS = {
    "not", "never", "no", "dont", "cannot", "cant", "without", "avoid",
    "forbid", "exclude", "excluding",
}

# Backslash-free claim patterns run on whitespace-collapsed lowercase text
BUDGET_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:hard )?(?:budget(?: cap)?|spending cap|cost cap|price cap|cap)"
    r"(?![a-z0-9])[^0-9$]{0,45}[$]? ?([0-9][0-9,]*(?:[.][0-9]+)?)"
)
CODENAME_PATTERN = re.compile(
    r"(?:project )?codename (?:is|changed to|updated to|now|to|=|:) "
    r"([a-z0-9][a-z0-9 _-]{1,35}?)"
    r"(?= (?:and|with|for|but|while|where)(?![a-z0-9])|[.,;!?]|$)"
)
RAM_PATTERN_1 = re.compile(
    r"(?<![a-z0-9])([0-9]+(?:[.][0-9]+)?) ?(gb|tb|mb) (?:of )?(?:system )?ram(?![a-z0-9])"
)
RAM_PATTERN_2 = re.compile(
    r"(?<![a-z0-9])ram(?: (?:target|cap|minimum|min|requirement|size))?"
    r" ?(?:[:=]|is|at|of|to) ?([0-9]+(?:[.][0-9]+)?) ?(gb|tb|mb)"
    r"(?! ?(?:of )?(?:gpu )?vram(?![a-z0-9]))"
)
VRAM_PATTERN_1 = re.compile(
    r"(?<![a-z0-9])([0-9]+(?:[.][0-9]+)?) ?(gb|mb) (?:of )?(?:gpu )?vram(?![a-z0-9])"
)
VRAM_PATTERN_2 = re.compile(
    r"(?<![a-z0-9])vram(?: (?:target|cap|minimum|min|requirement|size))?"
    r" ?(?:[:=]|is|at|of|to) ?([0-9]+(?:[.][0-9]+)?) ?(gb|mb)"
    r"(?! ?(?:of )?(?:system )?ram(?![a-z0-9]))"
)
GENERIC_ATTR_PATTERN = re.compile(
    r"(?<![a-z0-9])(deadline|database|port|region|framework|language|operating system|os) "
    r"(?:is|set to|changed to|updated to|now|to|=|:) "
    r"([a-z0-9][a-z0-9 ._-]{0,30}?)"
    r"(?= (?:and|with|for|but)(?![a-z0-9])|[,;!?]|$)"
)


def normalize_text(text: str) -> str:
    """Lowercase and collapse whitespace for deterministic comparison."""
    collapsed = " ".join(text.lower().split())
    return collapsed.strip(" .,!?;:")


def compute_hash(normalized_text: str) -> str:
    """Compute SHA-256 hash of normalized text for exact duplicate detection."""
    return hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()


def tokenize(text: str) -> set[str]:
    """Extract lowercase search terms from text, excluding short stopwords."""
    raw_tokens = TOKEN_PATTERN.findall(text.lower())
    return {t for t in raw_tokens if len(t) >= 2 and t not in STOPWORDS}


def has_negation(text: str) -> bool:
    """Detect whether a statement contains an explicit negation cue."""
    cleaned = text.lower().replace("'", "")
    words = set(TOKEN_PATTERN.findall(cleaned))
    if words.intersection(NEGATION_TOKENS):
        return True
    return "no longer" in cleaned


def extract_claims(text: str) -> dict[str, str]:
    """
    Extract simple structured attribute claims (e.g., budget_cap, codename, ram, vram)
    for deterministic conflict and correction tracking.
    """
    collapsed = " ".join(text.lower().split())
    claims: dict[str, str] = {}

    budget_match = BUDGET_PATTERN.search(collapsed)
    if budget_match:
        claims["budget_cap"] = budget_match.group(1).replace(",", "")

    codename_match = CODENAME_PATTERN.search(collapsed)
    if codename_match:
        claims["codename"] = codename_match.group(1).strip()

    ram_match = RAM_PATTERN_1.search(collapsed) or RAM_PATTERN_2.search(collapsed)
    if ram_match:
        claims["ram"] = f"{ram_match.group(1)}{ram_match.group(2)}"

    vram_match = VRAM_PATTERN_1.search(collapsed) or VRAM_PATTERN_2.search(collapsed)
    if vram_match:
        claims["vram"] = f"{vram_match.group(1)}{vram_match.group(2)}"

    for match in GENERIC_ATTR_PATTERN.finditer(collapsed):
        key = match.group(1).replace(" ", "_")
        if key == "os":
            key = "operating_system"
        val = match.group(2).strip(" .")
        if val:
            claims[key] = val

    return claims


def classify_message(text: str, origin: str = "user") -> str:
    """
    Classify incoming content into a transparent, auditable type:
    boilerplate, correction, question, confirmation, constraint, statement, or model_response.
    """
    if origin == "model":
        return "model_response"

    stripped = text.strip()
    collapsed = " ".join(stripped.lower().split())
    alpha_only = " ".join(TOKEN_PATTERN.findall(collapsed))

    if len(alpha_only.split()) <= 6 and alpha_only in BOILERPLATE_PHRASES:
        return "boilerplate"

    ends_with_q = stripped.endswith("?")
    if not ends_with_q and any(cue in collapsed for cue in CORRECTION_CUES):
        return "correction"

    if (
        ends_with_q
        or collapsed.startswith(QUESTION_STARTERS)
        or collapsed.startswith(QUERY_REQUEST_STARTERS)
    ):
        return "question"

    if any(cue in collapsed for cue in CONFIRMATION_CUES):
        return "confirmation"

    if any(cue in collapsed for cue in CONSTRAINT_CUES):
        return "constraint"

    return "statement"


def compute_similarity(text_a: str, text_b: str) -> dict[str, float]:
    """
    Compute token Jaccard, token overlap coefficient, and character sequence similarity.
    """
    norm_a = normalize_text(text_a)
    norm_b = normalize_text(text_b)
    tokens_a = tokenize(norm_a)
    tokens_b = tokenize(norm_b)

    if tokens_a and tokens_b:
        inter = len(tokens_a.intersection(tokens_b))
        union = len(tokens_a.union(tokens_b))
        min_len = min(len(tokens_a), len(tokens_b))
        jaccard = inter / union
        overlap_coeff = inter / min_len
    else:
        jaccard = 0.0
        overlap_coeff = 0.0

    seq_ratio = SequenceMatcher(None, norm_a, norm_b).ratio()
    combined = max(jaccard, overlap_coeff * 0.85, seq_ratio)
    return {
        "jaccard": round(jaccard, 3),
        "overlap_coeff": round(overlap_coeff, 3),
        "seq_ratio": round(seq_ratio, 3),
        "combined": round(combined, 3),
    }


def parse_claims_json(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def analyze_incoming_message(
    content: str,
    origin: str,
    active_same_task_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Stage 3/4.1 Management Analysis:
    Inspects an incoming message against active records in the same task to detect:
    1. Exact duplicates and similarity-based redundancy.
    2. Meaningful repetition (reinforced constraints/confirmations) vs unnecessary duplication.
    3. Contradictions (preserved and flagged, never silently resolved).
    4. Explicit corrections (superseding prior records without deleting them).
    """
    normalized = normalize_text(content)
    content_hash = compute_hash(normalized)
    info_type = classify_message(content, origin=origin)
    claims = extract_claims(content) if origin != "model" and info_type != "question" else {}

    result: dict[str, Any] = {
        "normalized_content": normalized,
        "content_hash": content_hash,
        "info_type": info_type,
        "claims": claims,
        "redundancy_status": "unique",
        "priority_score": 1.0,
        "version": 1,
        "has_conflict": 0,
        "duplicate_of_id": None,
        "duplicate_relation": None,
        "reinforce_target_id": None,
        "contradictions": [],
        "supersede_targets": [],
        "notes": [],
    }

    same_origin = [r for r in active_same_task_records if r["origin"] == origin]

    if info_type == "boilerplate":
        result["redundancy_status"] = "unnecessary_boilerplate"
        result["priority_score"] = 0.2
        for rec in same_origin:
            if rec.get("content_hash") == content_hash:
                result["duplicate_of_id"] = rec["record_id"]
                result["duplicate_relation"] = "duplicates"
                break
        result["notes"].append("Classified as low-value boilerplate; retained in audit storage only.")
        return result

    if info_type == "question":
        result["priority_score"] = 0.3
        for rec in same_origin:
            if rec.get("content_hash") == content_hash:
                result["redundancy_status"] = "redundant_duplicate"
                result["duplicate_of_id"] = rec["record_id"]
                result["duplicate_relation"] = "duplicates"
                result["notes"].append(f"Exact duplicate question of {rec['record_id'][:8]}.")
                break
        return result

    substantive_candidates = [
        r for r in same_origin
        if r.get("info_type") not in ("question", "boilerplate")
    ]
    canonical_candidates = [
        r for r in substantive_candidates
        if r.get("redundancy_status")
        not in (
            "unnecessary_boilerplate",
            "redundant_duplicate",
            "reinforced_constraint",
            "reinforced_confirmation",
        )
    ]

    if info_type == "correction":
        max_old_version = 1
        for rec in substantive_candidates:
            rec_claims = parse_claims_json(rec.get("claims_json"))
            shared_keys = sorted(set(claims.keys()).intersection(rec_claims.keys()))
            sim = compute_similarity(content, rec["original_content"])
            if shared_keys or sim["overlap_coeff"] >= SUPERSESSION_TOPIC_OVERLAP_THRESHOLD:
                reason = (
                    f"shared claim key(s): {shared_keys}"
                    if shared_keys
                    else f"topic overlap={sim['overlap_coeff']}"
                )
                result["supersede_targets"].append(
                    {
                        "record_id": rec["record_id"],
                        "reason": reason,
                        "old_version": int(rec.get("version", 1)),
                    }
                )
                max_old_version = max(max_old_version, int(rec.get("version", 1)))

        if result["supersede_targets"]:
            result["redundancy_status"] = "correction"
            result["version"] = max_old_version + 1
            result["priority_score"] = 1.25
            target_ids = [t["record_id"][:8] for t in result["supersede_targets"]]
            result["notes"].append(
                f"Explicit correction supersedes {len(target_ids)} prior record(s) {target_ids} -> version {result['version']}."
            )
            return result

    incoming_neg = has_negation(content)
    incoming_tokens = tokenize(normalized)
    for rec in canonical_candidates:
        rec_claims = parse_claims_json(rec.get("claims_json"))
        conflicting_keys = []
        for key, inc_val in claims.items():
            if key in rec_claims and rec_claims[key] != inc_val:
                conflicting_keys.append(
                    f"{key}: '{rec_claims[key]}' vs '{inc_val}'"
                )

        if conflicting_keys:
            result["contradictions"].append(
                {
                    "record_id": rec["record_id"],
                    "reason": "claim mismatch (" + "; ".join(conflicting_keys) + ")",
                }
            )
            continue

        rec_tokens = tokenize(rec["original_content"])
        shared_tokens = incoming_tokens.intersection(rec_tokens)
        sim = compute_similarity(content, rec["original_content"])
        if (
            len(shared_tokens) >= 3
            and sim["overlap_coeff"] >= CONFLICT_TOPIC_OVERLAP_THRESHOLD
            and incoming_neg != has_negation(rec["original_content"])
        ):
            result["contradictions"].append(
                {
                    "record_id": rec["record_id"],
                    "reason": f"polarity mismatch on shared topic (overlap={sim['overlap_coeff']})",
                }
            )

    if result["contradictions"]:
        result["has_conflict"] = 1
        result["redundancy_status"] = "conflicting"
        result["priority_score"] = 1.15
        conflict_ids = [c["record_id"][:8] for c in result["contradictions"]]
        result["notes"].append(
            f"Contradiction flagged against active record(s) {conflict_ids}; both versions preserved."
        )
        return result

    best_match: tuple[float, str, dict[str, Any], str] | None = None
    for rec in canonical_candidates:
        if rec.get("content_hash") == content_hash:
            best_match = (1.0, "exact_duplicate", rec, "identical normalized text")
            break

        rec_claims = parse_claims_json(rec.get("claims_json"))
        matching_claims = [
            f"{k}={v}" for k, v in claims.items() if rec_claims.get(k) == v
        ]
        sim = compute_similarity(content, rec["original_content"])

        if matching_claims:
            candidate_score = max(sim["combined"], 0.85)
            candidate = (
                candidate_score,
                "claim_repetition",
                rec,
                "matching claim(s): " + ", ".join(matching_claims),
            )
        elif sim["combined"] >= SIMILARITY_REDUNDANCY_THRESHOLD:
            candidate = (
                sim["combined"],
                "similar_redundant",
                rec,
                f"similarity={sim['combined']}",
            )
        else:
            continue

        if best_match is None or candidate[0] > best_match[0]:
            best_match = candidate

    if best_match is not None:
        score, match_kind, target_rec, detail = best_match
        target_id = target_rec["record_id"]

        if info_type == "constraint" or (
            info_type == "confirmation" and target_rec.get("info_type") == "constraint"
        ):
            result["redundancy_status"] = "reinforced_constraint"
            result["reinforce_target_id"] = target_id
            result["priority_score"] = 0.4
            result["notes"].append(
                f"Meaningful repetition: reinforces constraint {target_id[:8]} ({detail})."
            )
        elif info_type == "confirmation":
            result["redundancy_status"] = "reinforced_confirmation"
            result["reinforce_target_id"] = target_id
            result["priority_score"] = 0.4
            result["notes"].append(
                f"Meaningful repetition: reinforces decision {target_id[:8]} ({detail})."
            )
        else:
            result["redundancy_status"] = "redundant_duplicate"
            result["duplicate_of_id"] = target_id
            result["duplicate_relation"] = (
                "duplicates" if match_kind == "exact_duplicate" else "near_duplicate_of"
            )
            result["priority_score"] = 0.35
            result["notes"].append(
                f"Unnecessary duplication ({match_kind}, score={score}) of {target_id[:8]} ({detail}); original preserved."
            )
    else:
        if info_type == "constraint":
            result["priority_score"] = 1.1
        result["notes"].append(f"Unique {info_type} stored cleanly.")

    return result
