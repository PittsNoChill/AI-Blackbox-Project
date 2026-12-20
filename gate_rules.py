"""
The user's rules, RULES_VERSION below. Part of gate v9.

One file per project, in RULES_DIR. It holds the rules the user wants the AI to follow.
Only save() writes it, and save() is only called by the page when the user changes something there. Nothing an AI writes can get in:
the gate never calls save(), and it never reads rules from a reply.

When the rules reach the AI:
 - On an ordinary message no rule from this file goes along.
 - When the user has pressed "Send my rules with my next message" (ONCE), the next message of that project carries every rule that is
   switched on, at the very front of the request. After that message it is as before.
 - The gate looks at what the AI is about to get anyway (an app's own instructions, the last exchange, the new message). A rule that
   stands there word for word isn't added a second time; the page says so.

No AI keeps anything between two messages through the gate. What it has of the rules is what stands in the request: the rules block on
the message they were sent with, and after that only as far as that exchange is sent again.
Fixed rules, no model.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import config

RULES_VERSION = "gate_rules.v3"
RULES_DIR = Path(config.DATA_DIR) / "rules"      # the page points this at its own data folder
ONCE: set[str] = set()                           # projects whose next message carries the rules
OUTSIDE_CONTEXT = ""                             # an app's own instructions for the message in hand; read, never changed
MAX_RULES, MAX_RULE_CHARS = 200, 2000
HEADER = "=== RULES FROM THE USER ==="
FOOTER = "=== END OF THE RULES ==="
INTRO = "The user's rules for this project. Follow them in every reply."
ID_RE = re.compile(r"^[0-9a-f]{8,32}\Z")


class RulesError(ValueError):
    """Something the user can fix; the text is shown as it is."""


def _path(project: str) -> Path:
    return Path(RULES_DIR) / (urllib.parse.quote(project, safe=" ").replace(".", "%2E") + ".json")


def empty() -> dict[str, Any]:
    return {"version": 2, "rules": []}


def load(project: str) -> dict[str, Any]:
    """The project's rules as the user left them. A file that can't be read counts as no rules, and is left alone."""
    try:
        return clean(json.loads(_path(project).read_text(encoding="utf-8")))
    except (OSError, ValueError, RulesError):
        return empty()


def clean(data: Any) -> dict[str, Any]:
    """Checks what the page sends, and gives every new rule an id."""
    if not isinstance(data, dict) or not isinstance(data.get("rules", []), list):
        raise RulesError("The rules could not be read.")
    if len(data.get("rules", [])) > MAX_RULES:
        raise RulesError(f"A project can have up to {MAX_RULES} rules.")
    out = {"version": 2, "rules": []}
    seen = set()
    for r in data.get("rules", []):
        if not isinstance(r, dict) or not isinstance(r.get("text"), str):
            raise RulesError("A rule could not be read.")
        text = r["text"].strip()
        if not text:
            continue
        if len(text) > MAX_RULE_CHARS:
            raise RulesError(f"A rule can be up to {MAX_RULE_CHARS:,} characters long.")
        rid = r.get("id") if isinstance(r.get("id"), str) and ID_RE.match(r["id"]) and r["id"] not in seen else uuid.uuid4().hex[:12]
        seen.add(rid)
        out["rules"].append({"id": rid, "text": text, "on": bool(r.get("on", True))})
    return out


def save(project: str, data: Any) -> dict[str, Any]:
    """Only for the page, when the user changes the rules. The gate itself never calls this."""
    data = clean(data)
    p = _path(project)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return data


def _plain(text: str) -> str:
    return " ".join(text.lower().split())


def cost(rule: dict[str, Any]) -> int:
    return (len(rule["text"]) + 3) // 4 + 2


def for_message(project: str, context: str) -> dict[str, Any]:
    """The rules that go out with this message: none, unless the user pressed the button for this project.
    context: everything the AI is about to get anyway."""
    out: dict[str, Any] = {"send": [], "already": [], "asked": project in ONCE, "total": 0}
    if not out["asked"]:
        return out
    data = load(project)
    out["total"] = len(data["rules"])
    have = _plain(context + "\n" + OUTSIDE_CONTEXT)
    for r in data["rules"]:
        if r["on"]:
            out["already" if _plain(r["text"]) in have else "send"].append(r)
    return out


def block(picked: dict[str, Any]) -> str:
    """The text that stands at the very front of the request."""
    if not picked["send"]:
        return ""
    return "\n".join([HEADER, INTRO] + [f"{n}. {r['text']}" for n, r in enumerate(picked["send"], 1)] + [FOOTER])


def split(text: str) -> tuple[str, str, str]:
    """For the page: what stands before the rules, the rules, and what stands after them. Put together they are the text again."""
    a = text.find(HEADER)
    b = text.find(FOOTER, a) if a >= 0 else -1
    if a < 0 or b < 0 or (a and text[a - 1] != "\n"):
        return text, "", ""
    return text[:a], text[a:b + len(FOOTER)], text[b + len(FOOTER):]


def count(block_text: str) -> int:
    """How many rules a rules block holds."""
    n = 0
    for line in block_text.split("\n"):
        if line.startswith(f"{n + 1}. "):
            n += 1
    return n


def state(project: str) -> dict[str, Any]:
    """For the page: the rules, and what sending them costs."""
    data = load(project)
    on = [r for r in data["rules"] if r["on"]]
    return data | {"all_tokens": sum(cost(r) for r in on), "once": project in ONCE, "file": str(_path(project).resolve()),
                   "max_rules": MAX_RULES, "max_chars": MAX_RULE_CHARS}
