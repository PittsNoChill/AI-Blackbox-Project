"""Context files: plain text facts a new project can start with, so it doesn't start empty. Version below.

What it does: every paragraph of a file in baseline/ becomes one ordinary record in the project's memory, before the first message. From then
on the gate treats it like anything else in the memory: a fact is sent when it fits the message. No gate file is changed, no AI is involved,
and the files are only read.

 - Entries are filed as plain statements with origin "external", a source the gate already knows. It never takes them for repeats or
   contradictions of the user's messages, and they can't become rules.
 - What the user says later counts more, because the newer of two statements holds.

Usage:  python3 baseline.py check FILE ...            what is wrong with a file, entry by entry
        python3 baseline.py load TASK FILE ... [--db PATH]   fill a project that has no messages yet
"""
from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path
from typing import Any

from analyzer import compute_similarity
from config import SIMILARITY_REDUNDANCY_THRESHOLD
from stage6_6_experimental_selection import STANDING_CUES
from stage7_v4_coding_memory import HOUSE_RE, analyze_incoming_message_v4

BASELINE_VERSION = "baseline.v4"
FOLDER = Path(__file__).resolve().parent / "baseline"
SOURCE_PREFIX = "baseline:"
MAX_CHARS = 220                     # one or two sentences
MAX_ENTRIES = 200
DEFAULT_PRIORITY = 0.44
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
        raise BaselineError(f"{Path(path).name}: priority must be 0.1 to 0.5")
    body = "\n".join("" if line.startswith("#") else line for line in text.splitlines())
    return [" ".join(p.split()) for p in re.split(r"\n\s*\n", body) if p.strip()], priority


def check_entries(entries: list[str], others: list[str] = ()) -> list[str]:
    """Every reason an entry would not behave as a plain, quiet fact. Empty when all is well."""
    problems = []
    if len(entries) + len(others) > MAX_ENTRIES:
        problems.append(f"{len(entries) + len(others)} entries; the most is {MAX_ENTRIES}")
    for i, e in enumerate(entries):
        low, why = e.lower(), []
        if len(e) > MAX_CHARS:
            why.append(f"{len(e)} characters, over {MAX_CHARS}")
        if any(c in low for c in STANDING_CUES) or HOUSE_RE.search(e):
            why.append("has a phrase that pins a rule")
        res = analyze_incoming_message_v4(content=e, origin="user", active_same_task_records=[])
        if res["info_type"] in ("question", "boilerplate", "correction", "reference"):
            why.append(f"would be filed as a {res['info_type']}")
        if res["claims"]:
            why.append(f"would be read as a value the user set: {res['claims']}")
        for other in list(others) + entries[:i]:
            if compute_similarity(e, other)["combined"] >= SIMILARITY_REDUNDANCY_THRESHOLD:
                why.append(f"too much like: {other[:50]}")
        problems += [f"{e[:60]!r}: {w}" for w in why]
    return problems


def is_baseline(record: dict[str, Any]) -> bool:
    return str(record.get("source", "")).startswith(SOURCE_PREFIX)


def load(store: Any, task_id: str, paths: list[Path]) -> dict[str, Any]:
    """Fill a project that has no messages yet. Every file is read before the first entry is stored."""
    mine = [r for r in store.get_all_records() if r["task_id"] == task_id]
    if any(not is_baseline(r) for r in mine):
        raise BaselineError(f"{task_id!r} already has messages; a context file goes in before the first one")
    have = {r["source"] for r in mine}
    files = []
    for p in map(Path, paths):
        name = p.relative_to(FOLDER).with_suffix("").as_posix() if p.is_relative_to(FOLDER) else p.stem
        if SOURCE_PREFIX + name not in have:
            files.append((name, *read_file(p)))
    if len(mine) + sum(len(e) for _, e, _ in files) > MAX_ENTRIES:
        raise BaselineError(f"more than {MAX_ENTRIES} entries")
    for name, entries, priority in files:
        exchange = f"baseline-{uuid.uuid4()}"
        for e in entries:
            store.store_record(exchange_id=exchange, original_content=e, source=SOURCE_PREFIX + name, origin="external",
                               info_type="statement", epistemic_status="confirmed", task_id=task_id, priority_score=priority)
        store.log_management_event(event_type="baseline_loaded", exchange_id=exchange,
                                   details={"task_id": task_id, "file": name, "entries": len(entries), "version": BASELINE_VERSION})
    return {"task_id": task_id, "entries": sum(len(e) for _, e, _ in files), "files": [f[0] for f in files]}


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
            print(f"{p}: {len(entries)} entries, {len(problems)} problems")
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
