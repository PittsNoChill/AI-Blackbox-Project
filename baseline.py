"""Context files: plain text facts that a new project starts with, so it doesn't start empty. Version below.

What it does: every paragraph of a file in baseline/ becomes one ordinary record in the project's memory, before the first message. A fact
is only sent when it fits the message. No AI is involved, and the files are only read.
 - The user's messages come first. They are picked exactly as without the facts (selection.py); then facts() adds the facts that match
   best, at most FACTS_MAX and FACTS_MAX_TOKENS, under a heading that says they aren't from the user.
 - A fact that talks about something the user clearly corrected isn't sent.
 - Entries are filed as plain statements with origin "external", and the analyzer leaves them out, so they can't become rules, and the user's
   messages are never filed as repeats or contradictions of them.
 - Each file can have a starting priority below 1 ("# priority: 0.44"). It is stored, but the gate doesn't use it.
Usage:  python3 baseline.py check FILE ...            what is wrong with a file, entry by entry
        python3 baseline.py load TASK FILE ... [--db PATH]   fill a project that has no messages yet
"""
from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path
from typing import Any

import code_languages as languages

from analyzer import compute_similarity
from config import SIMILARITY_REDUNDANCY_THRESHOLD
from filing import SESSION_RULE_RE, STANDING_CUES, analyze_message

BASELINE_VERSION = "baseline.v4"
SOURCE_PREFIX = "baseline:"
MAX_CHARS = 220                     # the gate sends records up to this length unchanged
MAX_ENTRIES = 200
DEFAULT_PRIORITY = 0.44
FOLDER = Path(__file__).resolve().parent / "baseline"
FACTS_MAX, FACTS_MAX_TOKENS, FACTS_FLOOR = 5, 350, 0.25          # the floor: at least this much of the best match
WORDS_MARK = "\n~ "               # what follows helps to find the fact and is never sent
# In a short file of facts an everyday word is rare, so it would count as much as a name. These don't count.
FILLER = frozenset("""able actually again all almost already also although always another any anybody anymore anyone anything anyway around ask asked away
back bad because before behind below best better between bit both bunch came cannot cant check come comes complete completely correct could couldnt day did
didnt different does doesnt doing done dont down each either else end enough even ever every everyone everything exactly explain far few figure fine first fix
found gave gets getting give gives given go goes going gone good got great happen happened happening happens hasnt havent having he help her here him his
homework idea inside instead isnt keep keeps kind knows last least let lets little long look looks lot made main make makes making maybe mean means might mine most
much must myself never new next nice nothing now okay once one ones only other others own part people perfectly piece play played pretty probably problem project
program put puts question quite rather real really reason right run running runs said same saw say says second see seem seems set several she should
shouldnt show shown shows side simple simply since small someone something sometimes still stuff such suddenly supposed sure take takes telling than thats
thing things think though thought three through time times tiny tried tries try trying turn turns two under understand until upon us use used uses
using usually wasnt way weird well went werent whats whatever whole whose without wont work worked working works worse worst wouldnt write writes writing written
wrong wrote yes yet youre""".split())
FACTS_HEADER = "=== GENERAL FACTS ==="
FACTS_TEXT = FACTS_HEADER + "\nGeneral facts that came with this project. The user didn't say them, and what the user says counts more.\n"
PRIORITY_RE = re.compile(r"^#\s*priority:\s*([0-9.]+)\s*$", re.I | re.M)


CODE = {"csharp": "C#", "cpp": "C++", "java": "Java", "javascript": "JavaScript", "python": "Python", "typescript": "TypeScript"}


class BaselineError(ValueError):
    pass


def choices() -> list[dict[str, Any]]:
    """What a new project can start with, for the page. TypeScript gets JavaScript's facts too, and each science the general research words."""
    out = []
    for name, shown in CODE.items():
        files = [FOLDER / f"{name}.txt"] + ([FOLDER / "javascript.txt"] if name == "typescript" else [])
        out.append({"id": name, "name": f"Code: {shown}", "files": files})
    out.append({"id": "work", "name": "Work: email, contracts, business", "files": [FOLDER / "work.txt"]})
    general = FOLDER / "research" / "general.txt"
    for p in sorted((FOLDER / "research").glob("*.txt")):
        if p != general:
            out.append({"id": f"research-{p.stem}", "name": f"Research: {p.stem}", "files": [general, p]})
    return [c for c in out if all(p.exists() for p in c["files"])]


def read_file(path: Path) -> tuple[list[str], float]:
    """The entries of a file, in order, and its starting priority."""
    text = Path(path).read_text(encoding="utf-8")
    m = PRIORITY_RE.search(text)
    priority = float(m.group(1)) if m else DEFAULT_PRIORITY
    if not 0.1 <= priority <= 0.5:
        raise BaselineError(f"{Path(path).name}: priority must be 0.1 to 0.5, so the user's own messages come first")
    body = "\n".join("" if line.startswith("#") else line for line in text.splitlines())
    entries = []
    for part in re.split(r"\n\s*\n", body):
        lines = [x.strip() for x in part.splitlines() if x.strip()]
        text, words = " ".join(x for x in lines if not x.startswith("~")), " ".join(x[1:].strip() for x in lines if x.startswith("~"))
        if text:
            entries.append(" ".join(text.split()) + (WORDS_MARK + words if words else ""))
    return entries, priority


def shown(entry: str) -> str:
    """The fact itself, without the words that only help to find it."""
    return entry.partition(WORDS_MARK)[0]


def check_entries(entries: list[str], others: list[str] = ()) -> list[str]:
    """Every reason an entry would not behave as a plain, quiet fact. Empty when all is well."""
    problems = []
    if len(entries) + len(others) > MAX_ENTRIES:
        problems.append(f"{len(entries) + len(others)} entries; the most is {MAX_ENTRIES}")
    entries, others = [shown(e) for e in entries], [shown(e) for e in others]
    for i, e in enumerate(entries):
        low, why = e.lower(), []
        if len(e) > MAX_CHARS:
            why.append(f"{len(e)} characters, over {MAX_CHARS}")
        if any(c in low for c in STANDING_CUES) or SESSION_RULE_RE.search(e):
            why.append("has a phrase that pins a rule")
        res = analyze_message(content=e, origin="user", active_same_task_records=[])
        if res["info_type"] in ("question", "boilerplate", "correction", "reference"):
            why.append(f"would be filed as a {res['info_type']}")
        if res["claims"]:
            why.append(f"would be read as a value the user set: {res['claims']}")
        for other in list(others) + entries[:i]:
            s = compute_similarity(e, other)["combined"]
            if s >= SIMILARITY_REDUNDANCY_THRESHOLD:
                why.append(f"too much like: {other[:50]}")
        problems += [f"{e[:60]!r}: {w}" for w in why]
    return problems


def load(store: Any, task_id: str, paths: list[Path]) -> dict[str, Any]:
    """Fill an empty project from the files. All or nothing: a file with a problem loads nothing."""
    if any(r["task_id"] == task_id for r in store.get_all_records()):
        raise BaselineError(f"{task_id!r} already has messages; a baseline goes in before the first one")
    files, seen = [], []
    for p in paths:
        entries, priority = read_file(p)
        problems = check_entries(entries, seen)
        if problems:
            raise BaselineError(f"{Path(p).name}: " + "; ".join(problems[:5]))
        name = Path(p).relative_to(FOLDER).with_suffix("").as_posix() if Path(p).is_relative_to(FOLDER) else Path(p).stem
        files.append((name, entries, priority))
        seen += entries
    count = 0
    for name, entries, priority in files:
        exchange = f"baseline-{uuid.uuid4()}"
        for e in entries:
            store.store_record(exchange_id=exchange, original_content=e, source=SOURCE_PREFIX + name, origin="external",
                               info_type="statement", epistemic_status="confirmed", task_id=task_id, priority_score=priority)
            count += 1
        store.log_management_event(event_type="baseline_loaded", exchange_id=exchange,
                                   details={"task_id": task_id, "file": name, "entries": len(entries), "version": BASELINE_VERSION})
    return {"task_id": task_id, "entries": count, "files": [f[0] for f in files]}


def for_language(language: str) -> list[Path]:
    """The context files of a language of Code."""
    return [p for p in (FOLDER / f"{name}.txt" for name in languages.get(language).facts) if p.exists()]


def facts(records: list[dict[str, Any]], query: str, newer: list) -> list[dict[str, Any]]:
    """The facts that fit the message, best first. newer: the user's clear corrections, as selection.py finds them."""
    import selection                                        # here, because selection.py imports this file
    query = " ".join(w for w in selection.WORD_RE.findall(query.lower()) if w.replace("'", "") not in FILLER)
    words = selection.Counter(selection.words_of(query))
    records = [r for r in records if is_baseline(r) and not int(r.get("is_superseded", 0))]
    tables = [selection.counts_of(r["original_content"]) for r in records]
    _, rare, average = selection.rarity(tables, words)
    score = [sum(selection.worth(w, t, words, rare, average) for w in words if w in t[0]) for t in tables]
    picked, used = [], 0
    for i in sorted(range(len(records)), key=lambda i: (score[i], records[i]["created_at_utc"]), reverse=True):
        if not score[i] or len(picked) == FACTS_MAX or score[i] < FACTS_FLOOR * max(score):
            break
        rec = records[i]
        own = set(selection.words_of(shown(rec["original_content"])))
        if any(selection.names(a, own) for _, _, attrs in newer for a in attrs):
            continue
        cost = selection.estimate_tokens(shown(rec["original_content"])) + 2
        if used + cost <= FACTS_MAX_TOKENS:
            picked.append(rec)
            used += cost
    return picked


def is_baseline(record: dict[str, Any]) -> bool:
    return str(record.get("source", "")).startswith(SOURCE_PREFIX)


def loaded(store: Any, task_id: str) -> list[Path]:
    """The files a project was started with, as far as they still exist."""
    names = dict.fromkeys(r["source"][len(SOURCE_PREFIX):] for r in store.get_all_records() if r["task_id"] == task_id and is_baseline(r))
    return [p for p in (FOLDER / f"{n}.txt" for n in names) if p.exists()]


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "check":
        bad, seen = 0, []
        for p in argv[1:]:
            entries, priority = read_file(Path(p))
            problems = check_entries(entries, seen)
            seen += entries
            print(f"{p}: {len(entries)} entries, priority {priority}, {len(problems)} problems")
            for x in problems:
                print("  ", x)
            bad += len(problems)
        return 1 if bad else 0
    if len(argv) >= 3 and argv[0] == "load":
        from blackbox import SQLiteBlackbox
        db = None
        if "--db" in argv:
            i = argv.index("--db")
            db = Path(argv[i + 1])
            argv = argv[:i] + argv[i + 2:]
        try:
            print(load(SQLiteBlackbox(db_path=db) if db else SQLiteBlackbox(), argv[1], [Path(p) for p in argv[2:]]))
        except BaselineError as e:
            print("Nothing loaded.", e)
            return 1
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
