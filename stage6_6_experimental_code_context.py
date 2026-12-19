"""
Code channel v3: how the project's code files are stored and sent.

The memory selection alone delivers at most 5 records in about 350 tokens and cuts model replies over
220 characters to 240-character summaries, so on coding work the model would never see the code it
wrote. This module adds, without editing context_gate.py or blackbox.py:

- Record type code_file: every file version the model writes is stored in the blackbox under
  a separate task id ("<task>::files"), with version numbers, and supersedes the previous
  version of the same file. A deleted file gets a code_file_deleted record. The separate task
  id keeps these records out of the memory selection.
- Delivery rule, relevance first: files the turn is about (named in the turn, with build
  errors, using a type named in the turn, or changed last turn) are delivered in full first,
  most relevant first, or as an outline if the full file cannot fit. Then every other file is
  added as an outline of its public declarations, then upgraded to full while room remains.
  The budget leaves room for the answer.
- The latest build and test result is delivered in full (trimmed only if it alone would use
  more than half the budget). Older results are left to the gate.

A file that contains a number of two or more digits that the turn names gets a
relevance point ("contains a value named in the turn"), and ties are broken by how recently the
file changed instead of by name. So "the default stack limit is 64, not 99" finds
the file that holds the 99, although it names no file.
"""
import math
import re
from pathlib import Path
from typing import Any

import code_languages as languages
import code_outline
from blackbox import SQLiteBlackbox

CODE_CONTEXT_VERSION = "stage6.6.experimental_code_context.v3"
OUTPUT_SHARE = 0.40        # share of num_ctx kept free for the model's answer
CHARS_PER_TOKEN = 3.5      # estimate for C#; the gate's estimate_tokens is tuned for prose
MIN_BUDGET_TOKENS = 200
FILE_SOURCE_PREFIX = "file:Core/"

IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
DECLARED_TYPE_RE = re.compile(r"\b(?:class|struct|enum|interface|record)\s+([A-Za-z_][A-Za-z0-9_]*)")
ERROR_FILE_RE = re.compile(r"(?:Core/)?([A-Za-z_][A-Za-z0-9_.-]*\." + languages.EXT_RE + r")\(\d+,\d+\): error")
BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
LINE_COMMENT_RE = re.compile(r"//[^\n]*")
STRING_RE = re.compile(r'@?"(?:[^"\\\n]|\\.)*"')
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_.])\d{2,}(?![A-Za-z0-9_])")
DECL_START = ("public ", "internal ", "protected ")
ACCESSOR_RE = re.compile(r"\{\s*(?:(?:public|private|protected|internal)\s+)?(?:get|set|init)\b[^}]*\}")


def files_task_id(task_id: str) -> str:
    return task_id + "::files"


def estimate_code_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def code_budget(num_ctx: int, other_messages: list[dict[str, str]]) -> int:
    """Tokens left for the code channel after the other messages and the answer reserve."""
    used = sum(estimate_code_tokens(m["content"]) for m in other_messages)
    return max(MIN_BUDGET_TOKENS, int(num_ctx * (1.0 - OUTPUT_SHARE)) - used)


def strip_comments(code: str) -> str:
    """Remove comments and string literals, keeping line breaks, so prose is not read as code."""
    code = BLOCK_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), code)
    code = LINE_COMMENT_RE.sub("", code)
    return STRING_RE.sub('""', code)


# ----------------------------------------------------------------------
# Record type code_file: versioned file records
# ----------------------------------------------------------------------

def _current_file_records(store: SQLiteBlackbox, task_id: str) -> dict[str, dict[str, Any]]:
    """Latest non-superseded record per file name, including deletion records."""
    current: dict[str, dict[str, Any]] = {}
    for rec in store.get_all_records():
        if rec["task_id"] != files_task_id(task_id) or int(rec.get("is_superseded", 0)) == 1:
            continue
        source = rec.get("source") or ""
        if source.startswith(FILE_SOURCE_PREFIX):
            name = source[len(FILE_SOURCE_PREFIX):]
            if name not in current or int(rec.get("version", 0)) >= int(current[name].get("version", 0)):
                current[name] = rec
    return current


def store_file_versions(conv_db: Path, task_id: str, exchange_id: str, parsed: dict[str, Any]) -> list[str]:
    """Store each written or deleted file as a new version that supersedes the previous one."""
    store = SQLiteBlackbox(db_path=conv_db)
    current = _current_file_records(store, task_id)
    changes = [(name, code, "code_file") for name, code in parsed["files"].items()]
    changes += [(name, "(deleted)", "code_file_deleted") for name in parsed["deletes"]]
    stored: list[str] = []
    for name, content, info_type in changes:
        prev = current.get(name)
        if info_type == "code_file_deleted" and (prev is None or prev["info_type"] != "code_file"):
            continue                       # nothing to delete
        if prev is not None and prev["original_content"] == content and prev["info_type"] == info_type:
            continue                       # unchanged
        version = int(prev["version"]) + 1 if prev is not None else 1
        rec = store.store_record(
            exchange_id=exchange_id,
            original_content=content,
            source=FILE_SOURCE_PREFIX + name,
            origin="model",
            info_type=info_type,
            epistemic_status="uncertain",
            task_id=files_task_id(task_id),
            version=version,
            priority_score=0.5,
        )
        if prev is not None:
            store.supersede_record(prev["record_id"], rec["record_id"])
            store.add_relationship(rec["record_id"], prev["record_id"], "supersedes")
        current[name] = rec
        stored.append(f"{name} v{version}" + (" (deleted)" if info_type == "code_file_deleted" else ""))
    return stored


# ----------------------------------------------------------------------
# Delivery rule: relevant files in full first, the rest as outlines
# ----------------------------------------------------------------------

def _outline_member(stripped: str) -> str:
    """One public declaration line with its body dropped."""
    accessors = ACCESSOR_RE.search(stripped)
    if accessors:                                      # property with accessor list: keep it
        return stripped[: accessors.end()]
    arrow = stripped.find("=>")
    if arrow >= 0:
        before = stripped[:arrow].rstrip()
        eq = before.find(" = ")
        paren = before.find("(")
        if eq >= 0 and (paren < 0 or eq < paren):      # field initialised with a lambda (not a default parameter)
            return before[:eq] + ";"
        if "(" in before:                              # expression-bodied method
            return before + ";"
        return before + " { get; }"                    # expression-bodied property
    if "{" in stripped:
        head = stripped.partition("{")[0]
        if re.search(r"\benum\b", head):               # one-line enum: keep its members
            return stripped
        return head.rstrip()
    return stripped


def outline(code: str) -> str:
    """Public declarations only, bodies dropped. Constants keep their values; enum and
    interface members are kept."""
    lines = []
    member_block = 0          # > 0 while inside a multi-line enum or interface body
    pending_block = False     # an enum/interface was declared; its "{" may be on the next line
    for raw in strip_comments(code).splitlines():
        line = raw.rstrip()
        stripped = line.lstrip()
        if not stripped:
            continue
        indent = line[: len(line) - len(stripped)]
        if member_block or pending_block:
            if pending_block and stripped.startswith("{"):
                pending_block = False
                member_block = 1
                stripped = stripped[1:].strip()
                if not stripped:
                    continue
            if member_block:
                if not stripped.startswith("}"):
                    lines.append(indent + stripped)
                member_block += stripped.count("{") - stripped.count("}")
                if member_block <= 0:
                    member_block = 0
                continue
        if not stripped.startswith(DECL_START):
            continue
        head = stripped.split("{", 1)[0]
        is_block = re.search(r"\b(?:enum|interface)\b", head) is not None
        lines.append(indent + _outline_member(stripped))
        if is_block:
            opens, closes = stripped.count("{"), stripped.count("}")
            if opens == 0:
                pending_block = True
            elif opens > closes:
                member_block = opens - closes
    return "\n".join(lines) + "\n"


def rank_files(files: dict[str, str], prompt: str, feedback: str, last_written: list[str],
               recency: dict[str, int] | None = None) -> list[tuple[str, int, list[str]]]:
    prompt_ids = set(IDENT_RE.findall(prompt))
    prompt_numbers = set(NUMBER_RE.findall(prompt))
    recency = recency or {}
    error_files = set(ERROR_FILE_RE.findall(feedback or ""))
    code_only = {name: strip_comments(code) if name.endswith(".cs") else code_outline.mask(code, languages.of_file(name).id) for name, code in files.items()}
    declared = {name: set(DECLARED_TYPE_RE.findall(code)) if name.endswith(".cs") else code_outline.declared(files[name], languages.of_file(name).id)
                for name, code in code_only.items()}
    named_types = {t for types in declared.values() for t in types if t in prompt_ids}
    ranked = []
    for name in files:
        score, reasons = 0, []
        if name.rsplit(".", 1)[0] in prompt_ids or declared[name] & prompt_ids or (not name.endswith(".cs") and name in prompt):
            score += 4
            reasons.append("named in the turn")
        if name in error_files:
            score += 3
            reasons.append("has build errors")
        if named_types and not (declared[name] & named_types) and set(IDENT_RE.findall(code_only[name])) & named_types:
            score += 2
            reasons.append("uses a named type")
        if name in last_written:
            score += 1
            reasons.append("changed last turn")
        if prompt_numbers & set(NUMBER_RE.findall(code_only[name])):
            score += 1
            reasons.append("contains a value named in the turn")
        ranked.append((name, score, reasons))
    ranked.sort(key=lambda item: (-item[1], -recency.get(item[0], -1), item[0]))
    return ranked


def _render(head: str, feedback_block: str, ranked: list[tuple[str, int, list[str]]], form: dict[str, str],
            full_blocks: dict[str, str], outline_blocks: dict[str, str], any_files: bool) -> str:
    parts = [head, feedback_block]
    if not any_files:
        parts.append("\nNo files exist yet under Core/.\n")
    parts += [full_blocks[n] for n, _, _ in ranked if form[n] == "full"]
    parts += [outline_blocks[n] for n, _, _ in ranked if form[n] == "outline"]
    omitted = [n for n, _, _ in ranked if form[n] == "omitted"]
    if omitted:
        parts.append("\nNot shown for lack of space: " + ", ".join("Core/" + n for n in omitted) + ".\n")
    return "".join(parts)


def build_code_channel(conv_db: Path, task_id: str, prompt: str, last_feedback: str,
                       last_written: list[str], budget_tokens: int) -> dict[str, Any]:
    store = SQLiteBlackbox(db_path=conv_db)
    current = {name: rec for name, rec in _current_file_records(store, task_id).items()
               if rec["info_type"] == "code_file"}
    files = {name: rec["original_content"] for name, rec in current.items()}

    head = ("PROJECT STATE: current file versions from the blackbox. Older versions are superseded. "
            "Edit against these versions.\n")
    feedback = last_feedback or ""
    # The feedback block may use at most half the budget; trim its tail if needed.
    max_feedback_chars = int(budget_tokens * CHARS_PER_TOKEN / 2)
    if len(feedback) > max_feedback_chars:
        feedback = feedback[:max_feedback_chars].rstrip() + "\n... (trimmed)"
    feedback_block = f"\nLATEST BUILD AND TEST RESULT\n{feedback}\n" if feedback else ""

    by_age = sorted(current, key=lambda n: (current[n]["created_at_utc"], int(current[n].get("version", 0))))
    recency = {name: i for i, name in enumerate(by_age) if name in files}
    ranked = rank_files(files, prompt, last_feedback, last_written, recency)
    full_blocks = {name: f"\n### Core/{name} (version {current[name]['version']}, full)\n```csharp\n{files[name]}```\n"
                   for name in files}
    outline_blocks = {name: f"\n### Core/{name} (version {current[name]['version']}, outline: public declarations only)\n"
                            f"```csharp\n{outline(files[name])}```\n" for name in files}

    form = {name: "omitted" for name in files}

    def fits() -> bool:
        text = _render(head, feedback_block, ranked, form, full_blocks, outline_blocks, bool(files))
        return estimate_code_tokens(text) <= budget_tokens

    # 1. Files the turn is about, most relevant first: in full if it fits, else as an outline.
    for name, score, _ in ranked:
        if score <= 0:
            continue
        for choice in ("full", "outline"):
            form[name] = choice
            if fits():
                break
            form[name] = "omitted"
    # 2. Every other file as an outline, while it fits.
    for name, _, _ in ranked:
        if form[name] == "omitted":
            form[name] = "outline"
            if not fits():
                form[name] = "omitted"
    # 3. Upgrade outlines to full, most relevant first, while it fits.
    for name, _, _ in ranked:
        if form[name] == "outline":
            form[name] = "full"
            if not fits():
                form[name] = "outline"

    text = _render(head, feedback_block, ranked, form, full_blocks, outline_blocks, bool(files))
    return {
        "version": CODE_CONTEXT_VERSION,
        "text": text,
        "tokens_est": estimate_code_tokens(text),
        "budget": budget_tokens,
        "full": [n for n, _, _ in ranked if form[n] == "full"],
        "outlined": [n for n, _, _ in ranked if form[n] == "outline"],
        "omitted": [n for n, _, _ in ranked if form[n] == "omitted"],
        "feedback_trimmed": len(feedback) != len(last_feedback or ""),
        "ranking": [{"file": n, "score": s, "reasons": r} for n, s, r in ranked],
    }


def inject_code_channel(messages: list[dict[str, str]], channel_text: str) -> list[dict[str, str]]:
    """Insert the code channel as a user message just before the final message (the turn's prompt)."""
    block = {"role": "user", "content": channel_text}
    if not messages:
        return [block]
    return messages[:-1] + [block, messages[-1]]
