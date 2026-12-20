"""
The project's code: how files are stored, and how they are sent in coding mode. Used by live_coding.py.

Storing. Every version of a file the model writes is kept in the memory under a separate name ("<project>::files"), so the code stays out of
the selection. A new version replaces the one before it.

Sending. The files the message is about come first: named in it, with build errors, or changed last turn. When there is none of those, the
files that use a type it names or hold a number it names, so "the default stack limit is 64, not 99" finds the file with the 99. They go out
in full while that fits. A file that doesn't fit goes as an excerpt: every public member by its declaration and the first line of its
comment, and the members this message most likely needs in full, the best match first. The text says so, and asks the model not to ask for
the rest. Only then come the other files: as an outline when they have to do with the first ones, else by name only. Before v9 every file
got an outline first, and with a dozen files in a project those took the place of the members the message was about.
The latest build and test result goes along, and there is room left for the answer.

Room. coding_num_ctx asks for a larger window, in steps and up to NUM_CTX_MAX, while there would be under 3,000 tokens for a file the
message is about.

The last attempt. When the user didn't apply the files of the last reply, they are shown once more, marked as not applied.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import code_languages as languages
import code_outline
import config
import selection
from blackbox import SQLiteBlackbox


# ----------------------------------------------------------------------------------------------------------
# Files: storing, ranking, outlines
# ----------------------------------------------------------------------------------------------------------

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


def files_about(ranked: list[tuple[str, int, list[str]]]) -> set[str]:
    """The files the turn is about: named in it, with build errors, or changed last turn. Only when there is none, the files that use a
    named type or hold a named value. A type that half the project uses must not make half the project part of the turn."""
    sure = {name for name, _, reasons in ranked if {"named in the turn", "has build errors", "changed last turn"} & set(reasons)}
    return sure or {name for name, score, _ in ranked if score > 0}


def inject_code_channel(messages: list[dict[str, str]], channel_text: str) -> list[dict[str, str]]:
    """Insert the code channel as a user message just before the final message (the turn's prompt)."""
    block = {"role": "user", "content": channel_text}
    if not messages:
        return [block]
    return messages[:-1] + [block, messages[-1]]


# ----------------------------------------------------------------------------------------------------------
# Excerpts, and the part of the message that holds the code
# ----------------------------------------------------------------------------------------------------------

CODE_CONTEXT_VERSION = "code_context.v9b.1"
CODE_FLOOR_TOKENS = 3000
NUM_CTX_STEP = 4096
NUM_CTX_MAX = max(16384, config.MODEL_WINDOW)      # follows the window
DOC_LINE_MAX = 140
FIELD_LINE_MAX = 200
BM25_K1, BM25_B = 1.2, 0.75
CONTAINER_RE = re.compile(r"\b(?:namespace|class|struct|interface|record)\b")
WORD_SPLIT_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
ATTR_RE = re.compile(r"^\s*(?:\[[^\]]*\]\s*)+")
METHOD_NAME_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^()]*>)?\s*\(")
CODE_IDENT_RE = re.compile(r"`([^`\n]+)`|\b([A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+|[a-z]+[A-Z][A-Za-z0-9]*)\b")
KEYWORDS = set("""public private protected internal static readonly const override virtual abstract sealed new
partial async unsafe extern volatile implicit explicit operator event delegate void using namespace class
struct interface record enum this base return if for foreach while switch""".split())
MIN_MEMBER_SCORE = 3.0
STOP = set("""the a an and or of to in on for is are be it this that with as by at from not no
use used uses using can will should must would each every all any its their there than then into
only also new when what which who how why get set var void int bool string float double return public
private static class struct readonly const internal protected override virtual list dictionary""".split())
EXCERPT_HEADER = (
    "Files marked \"excerpt\" are shortened to fit: every public member is shown by its declaration and the first "
    "line of its comment, and the members this turn most likely needs are shown in full. \"// ...\" marks what was "
    "left out. The real files are unchanged and keep their full public API. Write your code against what is shown; "
    "do not ask for the rest of a file.\n")


def coding_num_ctx(base_num_ctx: int, other_messages: list[dict[str, str]], relevant_files: int = 1) -> int:
    """E3: the smallest num_ctx (base, then 4,096 steps, at most NUM_CTX_MAX) that leaves the code channel 3,000 tokens
    per file the turn is about."""
    floor = CODE_FLOOR_TOKENS * max(1, relevant_files)
    n = base_num_ctx
    while code_budget(n, other_messages) < floor and n + NUM_CTX_STEP <= NUM_CTX_MAX:
        n += NUM_CTX_STEP
    return n


def relevant_file_count(conv_db: Path, task_id: str, prompt: str, last_feedback: str, last_written: list[str]) -> int:
    """How many current files the turn is about (files_about), at least 1."""
    store = SQLiteBlackbox(db_path=conv_db)
    files = {name: rec["original_content"] for name, rec in _current_file_records(store, task_id).items()
             if rec["info_type"] == "code_file"}
    ranked = rank_files(files, prompt, last_feedback or "", last_written or [])
    return max(1, len(files_about(ranked)))


def _mask(code: str, strings: bool = True) -> str:
    """Same length as code: comments (and, with strings=True, the insides of string and char literals)
    replaced by spaces, line breaks kept."""
    out = list(code)
    i, n = 0, len(code)

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = code[i]
        if code.startswith("//", i):
            j = code.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif code.startswith("/*", i):
            j = code.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
        elif c == '"' or (c in "@$" and i + 1 < n and code[i + 1] == '"') or code.startswith(("$@\"", "@$\""), i):
            start = i
            verbatim = "@" in code[i:i + 3].split('"')[0]
            i = code.index('"', i) + 1
            while i < n:
                if verbatim and code.startswith('""', i):
                    i += 2
                    continue
                if not verbatim and code[i] == "\\":
                    i += 2
                    continue
                if code[i] == '"' or (not verbatim and code[i] == "\n"):
                    i += 1
                    break
                i += 1
            if strings:
                blank(start + 1, max(start + 1, i - 1))
        elif c == "'":
            j = i + 1
            while j < n and code[j] != "'" and code[j] != "\n":
                j += 2 if code[j] == "\\" else 1
            if strings:
                blank(i + 1, j)
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _match_brace(m: str, i: int) -> int:
    """Index just past the '}' that closes the '{' at i (masked text)."""
    depth = 0
    for k in range(i, len(m)):
        if m[k] == "{":
            depth += 1
        elif m[k] == "}":
            depth -= 1
            if depth == 0:
                return k + 1
    return len(m)


def _next_semicolon(m: str, i: int) -> int:
    """Index just past the next ';' at brace depth 0 from i."""
    depth = 0
    for k in range(i, len(m)):
        if m[k] in "{([":
            depth += 1
        elif m[k] in "})]":
            depth -= 1
        elif m[k] == ";" and depth <= 0:
            return k + 1
    return len(m)


def split_units(code: str) -> list[dict[str, Any]]:
    """Units in file order: 'open' (a namespace/type header and its '{'), 'member', 'close' ('}'), 'tail'.
    Joining every unit's text gives the file back exactly."""
    m = _mask(code)
    units: list[dict[str, Any]] = []
    depth = 0
    i = seg = 0
    n = len(code)
    while i < n:
        c = m[i]
        if c == ";":
            units.append({"kind": "member", "start": seg, "end": i + 1, "depth": depth})
            i = seg = i + 1
        elif c == "{":
            head = m[seg:i]
            if CONTAINER_RE.search(head.split("(")[0]) and "=" not in head.split("(")[0]:
                units.append({"kind": "open", "start": seg, "end": i + 1, "depth": depth})
                depth += 1
                i = seg = i + 1
            else:
                j = _match_brace(m, i)
                rest = m[j:].lstrip()
                if rest[:1] in ("=", ";", ")", ",", "."):
                    j = _next_semicolon(m, j)
                units.append({"kind": "member", "start": seg, "end": j, "depth": depth})
                i = seg = j
        elif c == "}":
            if m[seg:i].strip():                       # code with no ';' before the '}' (rare)
                units.append({"kind": "member", "start": seg, "end": i, "depth": depth})
                seg = i
            units.append({"kind": "close", "start": seg, "end": i + 1, "depth": depth - 1})
            depth = max(0, depth - 1)
            i = seg = i + 1
        else:
            i += 1
    units.append({"kind": "tail", "start": seg, "end": n, "depth": 0})
    for u in units:
        u["text"] = code[u["start"]:u["end"]]
        u["masked"] = m[u["start"]:u["end"]]
        _describe(u)
    return units


def _doc_line(text: str) -> str:
    """First sentence of the leading /// or // comment block of a unit, as one short line."""
    lines = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            if lines:
                break
            continue
        if s.startswith("///") or s.startswith("//"):
            lines.append(s.lstrip("/").strip())
        elif s.startswith("["):
            continue
        else:
            break
    doc = re.sub(r"<see\s+cref=\"([^\"]+)\"\s*/>", r"\1", " ".join(lines))
    doc = re.sub(r"<paramref\s+name=\"([^\"]+)\"\s*/>", r"\1", doc)
    doc = re.sub(r"<[^>]+>", "", doc)
    doc = re.sub(r"\s+", " ", doc).strip()
    if not doc:
        return ""
    cut = re.search(r"(?<=[.!?])\s", doc)
    if cut and cut.start() >= 20:
        doc = doc[:cut.start()]
    if len(doc) > DOC_LINE_MAX:
        doc = doc[:DOC_LINE_MAX - 3].rstrip() + "..."
    return doc


def _describe(u: dict[str, Any]) -> None:
    """Adds name, public, indent, head (one-line declaration) and doc to a unit."""
    masked = u["masked"]
    code_part = ATTR_RE.sub("", masked.strip("\n")).strip()
    first = next((ln for ln in u["text"].splitlines() if ln.strip() and not ln.strip().startswith(("//", "["))), "")
    u["indent"] = first[: len(first) - len(first.lstrip())]
    u["doc"] = _doc_line(u["text"]) if u["kind"] in ("open", "member") else ""
    u["public"] = code_part.startswith(DECL_START) or (u["kind"] == "open" and code_part.startswith("namespace"))
    head_end = len(code_part)
    paren = code_part.find("(")
    brace = code_part.find("{")
    arrow = code_part.find("=>")
    eq = code_part.find("=")
    if eq == arrow:
        eq = -1
    cands = [k for k in (brace, arrow) if k >= 0]
    if eq >= 0 and (paren < 0 or eq < paren) and (arrow < 0 or eq < arrow):
        cands.append(eq)
    if cands:
        head_end = min(cands)
    head = re.sub(r"\s+", " ", code_part[:head_end]).strip().rstrip(";").strip()
    u["head"] = head
    call = next((mm for mm in METHOD_NAME_RE.finditer(head) if mm.group(1) not in KEYWORDS), None)
    u["is_method"] = call is not None
    if call is not None:
        u["name"] = call.group(1)
    else:
        idents = [x for x in IDENT_RE.findall(re.sub(r"<[^<>]*>", "", head)) if x not in KEYWORDS]
        u["name"] = idents[-1] if idents and not head.startswith("using") else ""
    u["accessors"] = (brace >= 0 and not u["is_method"] and (arrow < 0 or brace < arrow)
                      and re.match(r"\{\s*(?:(?:public|private|protected|internal)\s+)?(?:get|set|init)\b",
                                   code_part[brace:]) is not None)
    u["arrow"] = arrow >= 0 and (brace < 0 or arrow < brace)


def _declaration(u: dict[str, Any]) -> str:
    """One-line declaration of a member, body dropped (fields keep their initialiser and trailing comment)."""
    head = u["head"]
    if u["is_method"]:
        return head + ";"
    if u["accessors"]:
        acc = re.search(r"\{[^{}]*\}", u["masked"])
        acc_text = re.sub(r"\s+", " ", acc.group(0)) if acc else "{ get; }"
        return head + " " + acc_text
    if u["arrow"]:
        return head + " { get; }"
    # field, constant, event or enum: the original text without its leading comment block
    lines = u["text"].strip("\n").splitlines()
    nocomment = _mask(u["text"], strings=False).strip("\n").splitlines()
    while lines and (not lines[0].strip() or lines[0].strip().startswith(("//", "["))):
        lines.pop(0)
        nocomment.pop(0)
    if len(lines) == 1:
        whole = lines[0].strip()                       # one line: keep its trailing comment
    else:                                              # several lines: comments removed before joining
        whole = re.sub(r"\s+", " ", " ".join(ln.strip() for ln in nocomment)).strip()
    if re.search(r"\benum\b", head):
        return whole
    if len(whole) <= FIELD_LINE_MAX:
        return whole
    return head + ";"


def _words(text: str) -> list[str]:
    out = []
    for ident in IDENT_RE.findall(text):
        for w in WORD_SPLIT_RE.findall(ident):
            w = w.lower()
            if len(w) >= 3 and w not in STOP:
                out.append(w)
    return out


def code_identifiers(text: str) -> set[str]:
    """Identifiers that look like code in prose: anything in backticks, and camelCase or PascalCase words."""
    out: set[str] = set()
    for tick, word in CODE_IDENT_RE.findall(text):
        out |= set(IDENT_RE.findall(tick)) if tick else {word}
    return out


def rank_members(files_units: dict[str, list[dict[str, Any]]], prompt: str,
                 memory: str = "") -> list[tuple[str, int, float]]:
    """(file, unit index, score) for every member scoring at least MIN_MEMBER_SCORE, best first. Score: 4 if the
    member's name is a query identifier, 1.5 per other query identifier used in the member, plus BM25 over the
    prompt's words. Query identifiers: every identifier in the prompt, and only code-like ones from the memory."""
    q_idents = {x for x in IDENT_RE.findall(prompt) if len(x) >= 2 and x not in KEYWORDS}
    q_idents |= {x for x in code_identifiers(memory) if x not in KEYWORDS}
    q_words = set(_words(prompt))
    docs = []
    for name, units in files_units.items():
        for k, u in enumerate(units):
            if u["kind"] == "member" and u["name"]:
                docs.append((name, k, u, _words(u["text"])))
    if not docs:
        return []
    avg = sum(len(d[3]) for d in docs) / len(docs) or 1.0
    df: dict[str, int] = {}
    for d in docs:
        for w in set(d[3]):
            df[w] = df.get(w, 0) + 1
    ranked = []
    for name, k, u, words in docs:
        tf: dict[str, int] = {}
        for w in words:
            if w in q_words:
                tf[w] = tf.get(w, 0) + 1
        bm = 0.0
        for w, f in tf.items():
            idf = math.log(1 + (len(docs) - df[w] + 0.5) / (df[w] + 0.5))
            bm += idf * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * len(words) / avg))
        used = set(IDENT_RE.findall(u["masked"])) & q_idents
        score = (4.0 if u["name"] in q_idents else 0.0) + 1.5 * len(used - {u["name"]}) + bm
        if score >= MIN_MEMBER_SCORE:
            ranked.append((name, k, round(score, 3)))
    ranked.sort(key=lambda r: (-r[2], r[0], r[1]))
    return ranked


def render_excerpt(units: list[dict[str, Any]], full: set[int], with_docs: bool = True) -> str:
    out: list[str] = []
    left_out = [0]          # per open container: members left out
    for k, u in enumerate(units):
        kind = u["kind"]
        if kind == "open":
            if with_docs and u["doc"] and not u["head"].startswith("namespace"):
                out.append(f"{u['indent']}/// {u['doc']}")
            out.append(f"{u['indent']}{u['head']}")
            out.append(f"{u['indent']}{{")
            left_out.append(0)
        elif kind == "close":
            if left_out and left_out[-1]:
                inner = (u["indent"] or "") + "    "
                out.append(f"{inner}// ... {left_out[-1]} non-public member{'s' if left_out[-1] != 1 else ''} left out")
            if len(left_out) > 1:
                left_out.pop()
            close_line = u["text"].rsplit("\n", 1)[-1]
            out.append(close_line[: len(close_line) - len(close_line.lstrip())] + "}")
        elif kind == "member":
            if k in full:
                out.append(u["text"].strip("\n").rstrip())
            elif u["depth"] == 0 and u["head"].startswith("using"):
                out.append(u["head"] + ";")
            elif u["public"]:
                if with_docs and u["doc"]:
                    out.append(f"{u['indent']}/// {u['doc']}")
                out.append(f"{u['indent']}{_declaration(u)}")
            else:
                left_out[-1] += 1
    return "\n".join(out) + "\n"


def build_code_channel(conv_db: Path, task_id: str, prompt: str, last_feedback: str,
                       last_written: list[str], budget_tokens: int, query_extra: str = "") -> dict[str, Any]:
    """The text with the project's code; files that do not fit in full go as excerpts. query_extra (the memory
    channel's text) is added to the prompt when ranking members."""
    store = SQLiteBlackbox(db_path=conv_db)
    current = {name: rec for name, rec in _current_file_records(store, task_id).items()
               if rec["info_type"] == "code_file"}
    files = {name: rec["original_content"] for name, rec in current.items()}

    head = ("PROJECT STATE: current file versions from the blackbox. Older versions are superseded. "
            "Edit against these versions.\n")
    feedback = last_feedback or ""
    max_feedback_chars = int(budget_tokens * CHARS_PER_TOKEN / 2)
    if len(feedback) > max_feedback_chars:
        feedback = feedback[:max_feedback_chars].rstrip() + "\n... (trimmed)"
    feedback_block = f"\nLATEST BUILD AND TEST RESULT\n{feedback}\n" if feedback else ""

    by_age = sorted(current, key=lambda n: (current[n]["created_at_utc"], int(current[n].get("version", 0))))
    recency = {name: i for i, name in enumerate(by_age) if name in files}
    ranked = rank_files(files, prompt, last_feedback, last_written, recency)
    units = {name: split_units(code) if name.endswith(".cs") else code_outline.split_units(code, languages.of_file(name).id) for name, code in files.items()}
    members = rank_members(units, prompt, query_extra)
    form = {name: "omitted" for name in files}
    full_members: dict[str, set[int]] = {name: set() for name in files}

    def block(name: str) -> str:
        ver = current[name]["version"]
        f = form[name]
        lang = languages.of_file(name)
        if lang is not languages.CSHARP:
            return other_block(name, ver, f, lang)
        if f == "full":
            return f"\n### Core/{name} (version {ver}, full)\n```csharp\n{files[name]}```\n"
        if f in ("excerpt", "excerpt_nodoc"):
            n_full = len(full_members[name])
            n_all = sum(1 for u in units[name] if u["kind"] == "member" and u["name"])
            body = render_excerpt(units[name], full_members[name], with_docs=(f == "excerpt"))
            return (f"\n### Core/{name} (version {ver}, excerpt: {n_full} of {n_all} members in full)\n"
                    f"```csharp\n{body}```\n")
        if f == "outline":
            return (f"\n### Core/{name} (version {ver}, outline: public declarations only)\n"
                    f"```csharp\n{outline(files[name])}```\n")
        return ""

    def other_block(name: str, ver: Any, f: str, lang: languages.Language) -> str:
        if f == "omitted":
            return ""
        if f == "full":
            label, body = "full", files[name]
        elif f == "outline":
            label, body = "outline: declarations only", code_outline.render(units[name], set(), lang.id, with_docs=False, only_main=True)
        else:
            n_all = sum(1 for u in units[name] if u["kind"] == "member" and u["name"])
            label = f"excerpt: {len(full_members[name])} of {n_all} members in full"
            body = code_outline.render(units[name], full_members[name], lang.id, with_docs=(f == "excerpt"))
        return f"\n### Core/{name} (version {ver}, {label})\n```{lang.fence}\n{body}" + ("" if body.endswith("\n") else "\n") + "```\n"

    order = {"full": 0, "excerpt": 1, "excerpt_nodoc": 1, "outline": 2}

    def render() -> str:
        any_excerpt = any(f.startswith("excerpt") for f in form.values())
        header = EXCERPT_HEADER.replace('"// ..."', '"# ..."') if any(n.endswith(".py") for n in files) else EXCERPT_HEADER
        parts = [head + (header if any_excerpt else ""), feedback_block]
        if not files:
            parts.append("\nNo files exist yet under Core/.\n")
        for rank in (0, 1, 2):
            parts += [block(n) for n, _, _ in ranked if form[n] in order and order[form[n]] == rank]
        omitted = [n for n, _, _ in ranked if form[n] == "omitted"]
        if omitted:
            parts.append("\nAlso in the project, not shown: " + ", ".join("Core/" + n for n in omitted) + ".\n")
        return "".join(parts)

    def fits() -> bool:
        return estimate_code_tokens(render()) <= budget_tokens

    about = files_about(ranked)
    # 1a. Every file the turn is about gets a place first, most relevant first: excerpt, else excerpt without
    #     comments, else outline. 1b. Then each is tried in full, most relevant first, so one large
    #     file can't crowd out a second one.
    for name, _, _ in ranked:
        if name not in about:
            continue
        for choice in ("excerpt", "excerpt_nodoc", "outline"):
            form[name] = choice
            if fits():
                break
            form[name] = "omitted"
    for name, _, _ in ranked:
        if name not in about or form[name] == "omitted":
            continue
        prev = form[name]
        form[name] = "full"
        if not fits():
            form[name] = prev
    for name, _, _ in ranked:        # a relevant file with no room even as an outline: full only if that fits
        if name in about and form[name] == "omitted":
            form[name] = "full"
            if not fits():
                form[name] = "omitted"
    # 2. In the excerpts of these files, show members in full, best match first, while it fits. They come before any other file:
    #    an outline of a file the turn isn't about must not take the place of a member it is about.
    def members_in_full(names: set[str]) -> None:
        for name, k, _ in members:
            if name in names and form[name] in ("excerpt", "excerpt_nodoc"):
                full_members[name].add(k)
                if not fits():
                    full_members[name].discard(k)

    members_in_full(about)
    # 3. The other files. Free room is no reason to send one: it goes as an outline when it uses a type or holds a value named in the
    #    turn, or when the files of step 1 use a type it declares; else only its name goes. A turn that points at no file at all gets
    #    every file as an outline, or better, as far as they fit.
    used = {w for name in about for w in IDENT_RE.findall(files[name])}
    for name, score, _ in ranked:
        if form[name] != "omitted" or name in about:
            continue
        types = set(DECLARED_TYPE_RE.findall(files[name]))
        if about and not score and types and not types & used:
            continue
        for choice in ("outline",) if about else ("outline", "excerpt_nodoc", "excerpt"):
            form[name] = choice
            if fits():
                break
            form[name] = "omitted"
    if not about:
        for name, _, _ in ranked:
            for better in ("full", "excerpt"):
                prev = form[name]
                if prev == "omitted":
                    break
                form[name] = better
                if fits():
                    break
                form[name] = prev
        members_in_full(set(files))

    text = render()
    return {
        "version": CODE_CONTEXT_VERSION,
        "text": text,
        "tokens_est": estimate_code_tokens(text),
        "budget": budget_tokens,
        "full": [n for n, _, _ in ranked if form[n] == "full"],
        "excerpted": [n for n, _, _ in ranked if form[n].startswith("excerpt")],
        "excerpt_without_comments": [n for n, _, _ in ranked if form[n] == "excerpt_nodoc"],
        "outlined": [n for n, _, _ in ranked if form[n] == "outline"],
        "omitted": [n for n, _, _ in ranked if form[n] == "omitted"],
        "members_in_full": {n: sorted(units[n][k]["name"] for k in ks) for n, ks in full_members.items() if ks},
        "feedback_trimmed": len(feedback) != len(last_feedback or ""),
        "ranking": [{"file": n, "score": s, "reasons": r} for n, s, r in ranked],
    }


# ----------------------------------------------------------------------------------------------------------
# The last attempt, when the user did not apply it
# ----------------------------------------------------------------------------------------------------------

TOOL_SOURCE = "live_coding"              # the same as live_coding.TOOL_SOURCE
ATTEMPT_NUM_CTX_MAX = 32768
ATTEMPT_HEADER = ("YOUR LAST ATTEMPT (not applied: these files are NOT in the project). It is shown so that you can see what "
                  "the result above and the user's message are about.")


def last_attempt(db_path: Path, task_id: str, last_feedback: str) -> str:
    """The files of the last reply when the user did not apply them, else ''."""
    if "\nNot applied:" not in (last_feedback or ""):
        return ""
    records = [r for r in SQLiteBlackbox(db_path=db_path).get_all_records() if r["task_id"] == task_id]
    results = [r for r in records if r.get("source") == TOOL_SOURCE and r["info_type"] == "tool_output"]
    if not results:
        return ""
    exchange = max(results, key=lambda r: r["created_at_utc"])["exchange_id"]
    reply = next((r["original_content"] for r in records if r["exchange_id"] == exchange and r.get("origin") == "model"), "")
    files: dict[str, str] = {}
    for m in selection.FILES_IN_REPLY_RE.finditer(reply):
        files[m.group(1)] = m.group(0)              # a file sent twice: the last one is what was built
    return ATTEMPT_HEADER + "\n\n" + "\n\n".join(files.values()) if files else ""


def with_last_attempt(final: list[dict[str, str]], num_ctx: int, channel: dict[str, Any], db_path: Path, task_id: str,
                      last_feedback: str) -> tuple[list[dict[str, str]], int, dict[str, Any]]:
    """A coding turn's messages with the rejected files, if any, just before the prompt; num_ctx grows to fit them."""
    attempt = last_attempt(db_path, task_id, last_feedback)
    if attempt:
        final = final[:-1] + [{"role": "user", "content": attempt}, final[-1]]
        need = sum(estimate_code_tokens(m["content"]) for m in final) + config.MODEL_NUM_PREDICT
        while num_ctx < need and num_ctx + NUM_CTX_STEP <= ATTEMPT_NUM_CTX_MAX:
            num_ctx += NUM_CTX_STEP
    return final, num_ctx, dict(channel, last_attempt_chars=len(attempt))
