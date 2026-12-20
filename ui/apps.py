"""Context Gate page, the gate behind a person's normal AI app. Standard Python only.

An app talks to this address as if it were Ollama or an OpenAI-style service. An ordinary chat message goes through the gate: it picks
from memory, the AI the app chose answers, and the reply is passed on as it is written. Everything else goes straight through, unchanged:
tools, pictures, lists of models, and any message the gate stumbles over. So an app never stops working because of the gate.
A chat is remembered once it continues; a question that stands alone is never stored.
It uses the installed gate as it is. Only the function that reaches the AI is replaced, as the page does too."""
from __future__ import annotations

import copy
import hashlib
import http.client
import json
import re
import shutil
import sqlite3
import ssl
import tempfile
import threading
import time
import traceback
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import engine as eng
from engine import config, gate

PROJECT = "Everyday"                # where app chats go until another project is picked
WAIT = 120                          # seconds a message waits for the gate; after that it goes straight through
CATCH_UP = 2                        # this many unknown exchanges at the end of a chat are filed from the app's own list
OWN_LIMIT = 24_000                  # characters of the chat's own last exchange that still go along when the gate left it out
KEEP_CHATS, KEEP_ACTIVITY = 300, 30
MAX_CHAT_BODY = 32_000_000
TIMEOUT = 900
OUTSIDE = {k: a for k, (_, a) in eng.api.SERVICES.items() if a}
OUT_RE = re.compile(r"^/(" + "|".join(OUTSIDE) + r")(?:/v1)?(/.*)$")
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade", "host", "content-length"}
LOCAL = ("127.0.0.1", "localhost", "::1", "host.docker.internal")
APP_SCHEMES = ("app", "file", "tauri", "capacitor", "vscode-webview", "vscode-file")          # programs, not web sites
BACKGROUND = re.compile(r"^\s*#{1,4}\s*Task:|\btitle for (?:this|the|our) (?:chat|conversation)\b", re.I)
THINK = re.compile(r"<think>.*?</think>\s*", re.S)
UA_PARTS = {"Mozilla", "AppleWebKit", "Chrome", "Safari", "Electron", "Gecko", "Firefox", "Edg", "Version", "Mobile"}
NO_TEL = {k: None for k in ("client_elapsed_ms", "total_duration_ns", "load_duration_ns", "prompt_eval_count", "prompt_eval_cached_count",
                            "prompt_eval_duration_ns", "eval_count", "eval_duration_ns", "tokens_per_second", "done_reason")}


class Straight(Exception):
    """This message is not for the gate. The text says why, for the page."""


class Background(Straight):
    """A question the app asks for itself, such as a title for the chat."""


class Gone(Exception):
    """The app closed the connection, for example because the person pressed stop."""


def app_name(agent: str) -> str:
    """"Name/1.0 ..." gives Name. Programs built on a browser hide theirs among the browser's."""
    names = re.findall(r"([A-Za-z][\w .-]{0,38}?)/\d", agent)
    own = [n.strip() for n in names if n.strip() not in UA_PARTS]
    return own[0] if own else "A browser app" if names else (re.split(r"[/(]", agent)[0].strip()[:40] or "An app")


def words(content: Any) -> str:
    """The text of a message, or Straight when there is more in it than text."""
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    if isinstance(content, list) and all(isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str) for p in content):
        return "\n".join(p["text"] for p in content)
    raise Straight("Holds more than text")


def read(body: dict[str, Any]) -> tuple[list[str], list[tuple[str, str]], str]:
    """The app's own instructions, its earlier exchanges, and the new message."""
    if any(body.get(k) for k in ("tools", "functions", "response_format", "format", "logprobs", "audio", "modalities")) or body.get("n") not in (None, 1):
        raise Straight("Uses tools or a fixed format")
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs or not isinstance(body.get("model"), str):
        raise Straight("Not a chat message")
    system, turns, users, replies = [], [], [], []
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in ("system", "developer", "user", "assistant") or m.get("tool_calls") or m.get("function_call"):
            raise Straight("Holds tool results")
        if m.get("images"):
            raise Straight("Holds pictures")
        text = words(m.get("content"))
        if m["role"] in ("system", "developer"):
            system.append(text)
        elif m["role"] == "assistant":
            if not users:
                raise Straight("Starts with a reply")
            replies.append(text)
        else:
            if replies:
                turns.append(("\n\n".join(users), "\n\n".join(replies)))
                users, replies = [], []
            users.append(text)
    new = "\n\n".join(users)
    if replies or not new.strip():
        raise Straight("No new message in it")
    if BACKGROUND.search(new[:2000]):
        raise Background("A question from the app itself")
    if len(new) > 400_000:
        raise Straight("Too long for the gate")
    return system, turns, new


def prints(turns: list[tuple[str, str]]) -> list[str]:
    """Recognizes a chat by its messages: one mark per exchange, each standing for everything up to there.
    Of a reply only the start counts, because apps tidy up what they show."""
    out, h = [], hashlib.sha256()
    for user, reply in turns:
        start = re.sub(r"\W+", "", THINK.sub("", reply))[:80]
        h.update(json.dumps([user.strip(), start]).encode())
        out.append(h.hexdigest())
    return out


class Gateway:
    def __init__(self, app: Any, local: str | None = None, outside: dict[str, str] | None = None) -> None:
        self.app, self.local, self.outside = app, (local or config.OLLAMA_BASE_URL).rstrip("/"), outside or dict(OUTSIDE)
        self.activity: deque[dict[str, Any]] = deque(maxlen=KEEP_ACTIVITY)
        self.seen: set[str] = set()
        self.port: int | None = None
        self.file = self.e.settings_file.with_name("app_chats.json")
        try:
            self.chats: list[dict[str, Any]] = json.loads(self.file.read_text())
        except (OSError, ValueError):
            self.chats = []

    @property
    def e(self) -> Any:
        return self.app.e

    # -- for the page ------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        return {"on": True, "project": PROJECT, "forget": []} | self.e._settings().get("apps", {})

    def state(self) -> dict[str, Any]:
        s = self.settings()
        waiting = {c["id"] for c in list(self.chats) if c.get("id") and c["turns"] and not c["turns"][0]["exchange"]}
        return {"on": s["on"], "project": s["project"], "port": self.port,
                "outside": [{"name": eng.api.SERVICES[k][0], "path": f"/{k}/v1"} for k in self.outside],
                "recent": [a | {"can_keep": a["chat"] in waiting} for a in reversed(list(self.activity))],
                "apps": [{"name": n, "remember": n not in s["forget"]} for n in sorted(set(self.seen) | set(s["forget"]))]}

    def change(self, on: Any, project: Any) -> dict[str, Any]:
        s = self.settings()
        if on is not None:
            s["on"] = bool(on)
        if project is not None:
            s["project"] = project if project == PROJECT else self.e._known(project)
        self.e._save(apps=s)
        return self.state()

    def remember(self, name: Any, on: Any) -> dict[str, Any]:
        if not isinstance(name, str) or not name:
            raise eng.UserError("That app is not known.")
        s = self.settings()
        s["forget"] = sorted((set(s["forget"]) - {name}) | (set() if on else {name[:40]}))
        self.e._save(apps=s)
        return self.state()

    def keep(self, item: Any) -> dict[str, Any]:
        """Stores a question that stood alone, because the person asked for it on the page."""
        a = next((x for x in self.activity if x["id"] == item), None)
        chat = next((c for c in self.chats if a and c.get("id") == a["chat"] and c["turns"] and not c["turns"][0]["exchange"]), None)
        if not chat:
            raise eng.UserError("That question is no longer there.")
        self.e._no_decision_waiting()
        snap, before = self.e.snapshot(f"Kept from {a['app']}: {a['text']}", chat["project"]), copy.deepcopy(self.chats)
        try:
            self._project(chat["project"])
            self._file_open(chat)
        except BaseException:
            self.e._restore(snap)
            self.chats = before
            raise
        a["what"], a["kept"] = "Kept", True
        self._save_chats()
        self.e.autosave(chat["project"])
        return self.state()

    def note(self, app: str, text: str, what: str, project: str | None = None, kept: bool = False, chat: str | None = None) -> None:
        self.activity.append({"id": uuid.uuid4().hex, "at": eng.now(), "app": app, "text": " ".join(text.split())[:90], "what": what,
                              "project": project, "kept": kept, "chat": chat})

    # -- chats the gate knows ----------------------------------------------
    def _save_chats(self) -> None:
        """Only marks and numbers are written down, never the text of a question that wasn't kept."""
        full = [{"project": c["project"], "turns": c["turns"]} for c in self.chats if c["turns"] and all(t["exchange"] for t in c["turns"])]
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(full))
        tmp.replace(self.file)

    def _find(self, marks: list[str]) -> tuple[dict[str, Any] | None, int]:
        """The chat that begins like this one, and how many of its exchanges match. What was taken back on the page still counts as known,
        so it isn't stored a second time."""
        for k in range(len(marks), 0, -1):
            for c in reversed(self.chats):
                if len(c["turns"]) >= k and c["turns"][k - 1]["print"] == marks[k - 1]:
                    return c, k
        return None, 0

    def _project(self, name: str) -> None:
        if name not in {p["name"] for p in self.e.projects()}:
            self.e.new_project(name)

    @staticmethod
    def _file(store: Any, log: Path, project: str, user: str, reply: str) -> str:
        """Stores an exchange that already happened, through the gate itself, without asking an AI."""
        real = gate.send_chat
        gate.send_chat = lambda messages, model=None, **_: {"model": "app", "assistant_content": reply, "assistant_thinking": "",
                                                            "telemetry": dict(NO_TEL), "raw_response": {}}
        try:
            return gate.process_prompt(user, task_id=project, blackbox=store, log_file=log)["exchange_id"]
        finally:
            gate.send_chat = real

    def _file_open(self, chat: dict[str, Any]) -> None:
        for t in chat["turns"]:
            if not t["exchange"]:
                user, reply = t.pop("text")
                t["exchange"] = self._file(self.e.store, self.e.log, chat["project"], user, THINK.sub("", reply))

    def _forget(self, ids: list[str]) -> None:
        """Takes exchanges out of the memory that the person replaced in the app, and brings back what they had corrected."""
        if not ids:
            return
        con = sqlite3.connect(self.e.db)
        try:
            with con:
                q = ",".join("?" * len(ids))
                recs = [r[0] for r in con.execute(f"select record_id from context_records where exchange_id in ({q})", ids)]
                r = ",".join("?" * len(recs))
                con.execute("update context_records set is_superseded=0, superseded_by_id=null, lifecycle_state='active', lifecycle_reason=null "
                            f"where superseded_by_id in ({r})", recs)
                con.execute(f"delete from record_relationships where from_record_id in ({r}) or to_record_id in ({r})", recs + recs)
                con.execute(f"delete from context_transformations where source_record_id in ({r})", recs)
                con.execute(f"delete from lifecycle_events where record_id in ({r})", recs)
                for t in eng.TABLES_BY_EXCHANGE:
                    con.execute(f"delete from {t} where exchange_id in ({q})", ids)
                con.execute(f"delete from context_records where exchange_id in ({q})", ids)
        finally:
            con.close()
        self.e._open()

    # -- one message through the gate ----------------------------------------
    def through_gate(self, call: "Call") -> None:
        """Answers the app, or raises Straight while nothing has been sent to it yet."""
        s = self.settings()
        if not s["on"]:
            raise Straight("The gate is switched off for apps")
        system, turns, new = read(call.body)
        if not self.app.lock.acquire(timeout=WAIT):
            raise Straight("The gate was busy")
        try:
            self._answer(call, s, system, turns, new)
        finally:
            self.app.lock.release()

    def _answer(self, call: "Call", s: dict[str, Any], system: list[str], turns: list[tuple[str, str]], new: str) -> None:
        e = self.e
        if e.staged:
            raise Straight("Files are waiting for your OK on the page")
        marks = prints(turns)
        chat, k = self._find(marks)
        if len(turns) - k > CATCH_UP:
            raise Straight("The chat began without the gate")
        remember = call.app not in s["forget"]
        store_it = bool(turns) and remember
        project = chat["project"] if chat else s["project"]
        own, before, out = (turns[-1] if turns else None), copy.deepcopy(self.chats), {}

        def send(messages: list[dict[str, str]], model: Any = None, **_: Any) -> dict[str, Any]:
            sent = [dict(m) for m in messages]
            if own and len(own[0]) + len(own[1]) <= OWN_LIMIT and not any(m["role"] == "user" and m["content"].strip() == own[0].strip() for m in sent[:-1]):
                sent[-1:-1] = [{"role": "user", "content": own[0]}, {"role": "assistant", "content": THINK.sub("", own[1])}]      # another chat came in between
            head = "\n\n".join(x for x in [*system, *(m["content"] for m in sent if m["role"] == "system")] if x.strip())         # one system message: Gemini loses the first of two
            out["messages"] = ([{"role": "system", "content": head}] if head else []) + [m for m in sent if m["role"] != "system"]
            out["result"] = call.ask(out["messages"], None if e.ai_default else e.window)
            return out["result"]

        e.look_up_window(None if call.service else call.body["model"], self.local, call.own_window())
        snap = tmp = None
        real = gate.send_chat
        try:
            if store_it:
                snap = e.snapshot(f"{call.app}: " + " ".join(new.split())[:80], project)
                self._project(project)
                if chat is None:
                    chat = {"project": project, "turns": []}
                    self.chats.append(chat)
                self._forget([t["exchange"] for t in chat["turns"][k:] if t["exchange"]])      # tried again or edited in the app
                del chat["turns"][k:]
                chat["turns"] += [{"print": marks[i], "exchange": None, "text": turns[i]} for i in range(k, len(turns))]
                self._file_open(chat)
                store, log = e.store, e.log
            else:                                              # on a copy that is thrown away
                tmp = Path(tempfile.mkdtemp(prefix="gate-app-"))
                eng.copy_db(e.db, tmp / "blackbox.db")
                store, log = eng.SQLiteBlackbox(db_path=tmp / "blackbox.db"), tmp / "log.jsonl"
                for user, reply in turns[-3:]:
                    self._file(store, log, project, user, THINK.sub("", reply))
            gate.send_chat = send
            if eng.gate_rules:
                eng.gate_rules.OUTSIDE_CONTEXT = "\n".join(system)      # a rule the app's own instructions already hold isn't added twice
            try:
                r = gate.process_prompt(new, task_id=project, blackbox=store, log_file=log)
            finally:
                gate.send_chat = real
                if eng.gate_rules:
                    eng.gate_rules.OUTSIDE_CONTEXT = ""
            answer = out["result"]["assistant_content"]
            mark = prints([*turns, (new, answer)])[-1]
            if store_it:
                chat["turns"].append({"print": mark, "exchange": r["exchange_id"]})
                e._record(project, r["exchange_id"], "", out["messages"], r.get("telemetry") or {}, False, {"outside": call.host, "model": call.body["model"]})
                self.note(call.app, new, "Memory used, kept", project, True)
            elif turns or not remember:
                self.note(call.app, new, "Memory used, not kept", project)
            else:                                              # asked again: the newest answer counts
                self.chats = [c for c in self.chats if not (len(c["turns"]) == 1 and c["turns"][0].get("text", ("",))[0] == new)]
                self.chats.append({"id": uuid.uuid4().hex, "project": project, "turns": [{"print": mark, "exchange": None, "text": (new, answer)}]})
                self.note(call.app, new, "Memory used, kept if the chat goes on", project, False, self.chats[-1]["id"])
            if not store_it:
                e._rules_note(project, None, out["messages"])
            e.rules_sent(project)
            self.chats = self.chats[-KEEP_CHATS:]
            self._save_chats()
            if store_it:
                e.autosave(project)
        except BaseException as exc:
            if snap is not None:
                e._restore(snap)
            self.chats = before
            if isinstance(exc, Gone):
                self.note(call.app, new, "Stopped in the app, not kept", project)
                raise
            if not isinstance(exc, Straight):
                traceback.print_exc()
            if call.handler.begun:                             # the app has its answer, or the start of it; only the memory is put back
                self.note(call.app, new, "Not kept because of an error", project)
                raise Gone() from None
            if isinstance(exc, Straight):
                raise
            raise Straight("The gate had an error") from None
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)


def connect(address: str) -> tuple[http.client.HTTPConnection, str]:
    u = urlsplit(address)
    if u.scheme == "https":
        return http.client.HTTPSConnection(u.netloc, timeout=TIMEOUT, context=ssl.create_default_context()), u.path
    return http.client.HTTPConnection(u.netloc, timeout=TIMEOUT), u.path


class Call:
    """A chat message from an app, and the AI it is meant for. kind is the app's language: "ollama" or "openai"."""

    def __init__(self, gw: Gateway, handler: Any, app: str, kind: str, service: str | None, body: dict[str, Any]) -> None:
        self.gw, self.handler, self.app, self.kind, self.service, self.body = gw, handler, app, kind, service, body
        self.host = urlsplit(gw.outside[service]).netloc if service else None
        self.stream = bool(body.get("stream", kind == "ollama"))
        self.id, self.made = "chatcmpl-" + uuid.uuid4().hex, int(time.time())

    def own_window(self) -> int:
        """The window the app itself asks for, or 0. Only Ollama's own language has one."""
        opts = self.body.get("options") if self.kind == "ollama" else None
        n = opts.get("num_ctx") if isinstance(opts, dict) else None
        return n if isinstance(n, int) and n > 0 else 0

    def ask(self, messages: list[dict[str, Any]], window: int | None) -> dict[str, Any]:
        """Sends the messages with the app's own settings, and passes the reply on while it comes in. window None: no size is added."""
        start = time.perf_counter()
        if self.service:
            address, body = self.gw.outside[self.service] + "/chat/completions", self.body | {"messages": messages}
        else:
            address, body = self.gw.local + "/api/chat", self._ollama(messages, window)
        con, path = connect(address)
        heads = {k: v for k, v in self.handler.headers.items() if k.lower() not in HOP | {"accept-encoding", "content-type", "origin", "referer"}}
        try:
            try:
                con.request("POST", path, json.dumps(body).encode(), heads | {"Content-Type": "application/json", "Accept-Encoding": "identity"})
                r = con.getresponse()
            except (OSError, http.client.HTTPException):
                raise Straight("The AI could not be reached") from None
            if r.status != 200:
                raise Straight(f"The AI refused it (error {r.status})")
            text, end = (self._live if self.stream else self._whole)(r)
        finally:
            con.close()
        tel = NO_TEL | {"client_elapsed_ms": round((time.perf_counter() - start) * 1000, 2)} | end
        if tel["eval_count"] and tel["eval_duration_ns"]:
            tel["tokens_per_second"] = round(tel["eval_count"] / (tel["eval_duration_ns"] / 1e9), 2)
        return {"model": self.body["model"], "assistant_content": THINK.sub("", text), "assistant_thinking": "", "telemetry": tel, "raw_response": {}}

    def _ollama(self, messages: list[dict[str, Any]], window: int | None) -> dict[str, Any]:
        """Ollama's own language, also for an app that speaks the other one: only there the window can be set. Without it Ollama may cut the text."""
        b = self.body
        if self.kind == "ollama":
            body, opts = dict(b), dict(b.get("options") or {})
        else:
            body = {"model": b["model"], "stream": self.stream}
            opts = {k: b[k] for k in ("temperature", "top_p", "seed", "presence_penalty", "frequency_penalty") if b.get(k) is not None}
            most = b.get("max_completion_tokens") or b.get("max_tokens")
            if most:
                opts["num_predict"] = most
            if b.get("stop"):
                opts["stop"] = [b["stop"]] if isinstance(b["stop"], str) else b["stop"]
            if b.get("reasoning_effort"):
                body["think"] = b["reasoning_effort"] != "none"
        if window is None:                                     # "Default" on the page: the size set in Ollama, or the app's own
            return body | {"messages": messages, "options": opts}
        need = sum(len(words(m.get("content"))) for m in messages) // 3 + max(int(opts.get("num_predict") or 0), config.MODEL_NUM_PREDICT)
        if b["model"].removesuffix(":latest") != config.DEFAULT_MODEL.removesuffix(":latest"):
            window = -(-need // 8192) * 8192
        opts["num_ctx"] = max(int(opts.get("num_ctx") or 0), window, need)     # the page's size for the page's model, so it isn't loaded again
        return body | {"messages": messages, "options": opts}

    # -- the reply, in the app's language --------------------------------------
    def _event(self, choices: list[dict[str, Any]], **more: Any) -> bytes:
        return b"data: " + json.dumps({"id": self.id, "object": "chat.completion.chunk", "created": self.made, "model": self.body["model"],
                                       "choices": choices} | more, ensure_ascii=False).encode() + b"\n\n"

    def _delta(self, delta: dict[str, Any], finish: str | None = None) -> bytes:
        return self._event([{"index": 0, "delta": delta, "finish_reason": finish}])

    @staticmethod
    def _tel(d: dict[str, Any]) -> dict[str, Any]:
        return {"total_duration_ns": d.get("total_duration"), "load_duration_ns": d.get("load_duration"), "prompt_eval_count": d.get("prompt_eval_count"),
                "prompt_eval_duration_ns": d.get("prompt_eval_duration"), "eval_count": d.get("eval_count"), "eval_duration_ns": d.get("eval_duration"),
                "done_reason": d.get("done_reason")}

    @staticmethod
    def _usage(d: dict[str, Any]) -> dict[str, int]:
        i, o = d.get("prompt_eval_count") or 0, d.get("eval_count") or 0
        return {"prompt_tokens": i, "completion_tokens": o, "total_tokens": i + o}

    def _live(self, r: http.client.HTTPResponse) -> tuple[str, dict[str, Any]]:
        h, text, end, done = self.handler, [], {}, False
        for raw in iter(r.readline, b""):
            if self.service:                                    # an OpenAI-style service: passed on as it is
                data = raw[5:].strip() if raw.startswith(b"data:") else b""
                if data == b"[DONE]":
                    done = True
                elif data:
                    d = json.loads(data)
                    for c in d.get("choices") or []:
                        text.append((c.get("delta") or {}).get("content") or "")
                        if c.get("finish_reason"):
                            end["done_reason"], done = c["finish_reason"], True
                    if d.get("usage"):
                        end |= {"prompt_eval_count": d["usage"].get("prompt_tokens"), "eval_count": d["usage"].get("completion_tokens")}
                h.begin("text/event-stream")
                h.piece(raw)
                continue
            if not raw.strip():                                 # Ollama: one JSON object a line
                continue
            d = json.loads(raw)
            if d.get("error"):
                raise Straight("The AI stopped with an error")
            m = d.get("message") or {}
            text.append(m.get("content") or "")
            if d.get("done"):
                end, done = self._tel(d), True
            if self.kind == "ollama":
                h.begin("application/x-ndjson")
                h.piece(raw)
                continue
            h.begin("text/event-stream")
            if m.get("thinking"):
                h.piece(self._delta({"role": "assistant", "content": "", "reasoning": m["thinking"]}))
            if m.get("content"):
                h.piece(self._delta({"role": "assistant", "content": m["content"]}))
            if d.get("done"):
                h.piece(self._delta({}, "length" if d.get("done_reason") == "length" else "stop"))
                if (self.body.get("stream_options") or {}).get("include_usage"):
                    h.piece(self._event([], usage=self._usage(d)))
                h.piece(b"data: [DONE]\n\n")
        if not done:
            raise RuntimeError("the reply ended too early")
        h.end_pieces()
        return "".join(text), end

    def _whole(self, r: http.client.HTTPResponse) -> tuple[str, dict[str, Any]]:
        raw = r.read()
        d = json.loads(raw)
        if self.service:
            c = d["choices"][0]
            text, u = words(c["message"].get("content")), d.get("usage") or {}
            end = {"done_reason": c.get("finish_reason"), "prompt_eval_count": u.get("prompt_tokens"), "eval_count": u.get("completion_tokens")}
        else:
            m = d.get("message") or {}
            text, end = m.get("content") or "", self._tel(d)
            if self.kind == "openai":
                say = {"role": "assistant", "content": text} | ({"reasoning": m["thinking"]} if m.get("thinking") else {})
                raw = json.dumps({"id": self.id, "object": "chat.completion", "created": self.made, "model": self.body["model"], "usage": self._usage(d),
                                  "choices": [{"index": 0, "message": say, "finish_reason": "length" if d.get("done_reason") == "length" else "stop"}]},
                                 ensure_ascii=False).encode()
        self.handler.answer(200, raw)
        return text, end


def make_handler(gw: Gateway) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version, protocol_version, timeout = "ContextGate", "", "HTTP/1.1", 300
        begun = False

        def log_message(self, *a: Any) -> None:
            pass

        # -- writing to the app; when it is gone, Gone stops the work behind it
        def _write(self, raw: bytes) -> None:
            try:
                self.wfile.write(raw)
                self.wfile.flush()
            except OSError:
                self.close_connection = True
                raise Gone() from None

        def _head(self, code: int, *heads: tuple[str, str]) -> None:
            self.begun = True
            self.send_response(code)
            for k, v in heads:
                self.send_header(k, v)
            if self.headers.get("Origin") and code != 403:
                self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
                self.send_header("Vary", "Origin")
            try:
                self.end_headers()
            except OSError:
                self.close_connection = True
                raise Gone() from None

        def answer(self, code: int, raw: bytes) -> None:
            self._head(code, ("Content-Type", "application/json"), ("Content-Length", str(len(raw))))
            self._write(raw)

        def begin(self, kind: str) -> None:
            if not self.begun:
                self._head(200, ("Content-Type", kind), ("Cache-Control", "no-cache"), ("Transfer-Encoding", "chunked"))

        def piece(self, raw: bytes) -> None:
            if raw:
                self._write(b"%x\r\n" % len(raw) + raw + b"\r\n")

        def end_pieces(self) -> None:
            self._write(b"0\r\n\r\n")

        # -- what may ask
        def allowed(self) -> bool:
            if (urlsplit("//" + self.headers.get("Host", "")).hostname or "") not in LOCAL:      # another name pointed at this machine
                return False
            if self.headers.get("Origin") is None:
                return True
            u = urlsplit(self.headers["Origin"])
            return u.scheme in APP_SCHEMES or (u.scheme in ("http", "https") and u.hostname in LOCAL)

        def body_bytes(self) -> bytes | None:
            if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                out = bytearray()
                while n := int(self.rfile.readline(100).split(b";")[0], 16):
                    out += self.rfile.read(n)
                    self.rfile.readline(10)
                while self.rfile.readline(1000).strip():
                    pass
                return bytes(out)
            n = self.headers.get("Content-Length")
            return None if n is None else self.rfile.read(int(n))

        def route(self) -> None:
            self.begun = False
            try:
                if not self.allowed():
                    self.close_connection = True
                    return self.answer(403, b'{"error":"Web sites can\'t use the Context Gate."}')
                data, m = self.body_bytes(), OUT_RE.match(self.path)
                service, rest = (m[1], m[2]) if m else (None, self.path)
                at = rest.split("?")[0].rstrip("/")
                kind = "openai" if at == ("/chat/completions" if service else "/v1/chat/completions") else "ollama" if at == "/api/chat" and not service else None
                if self.command == "POST" and kind and self._chat(kind, service, data or b""):
                    return None
                return self._straight(service, rest, data)
            except (Gone, OSError, ValueError):
                self.close_connection = True

        def _chat(self, kind: str, service: str | None, data: bytes) -> bool:
            """True when the app has its answer; False sends the message straight through."""
            app, text = app_name(self.headers.get("User-Agent") or ""), ""
            gw.seen.add(app)
            try:
                try:
                    body = json.loads(data) if len(data) <= MAX_CHAT_BODY else None
                except ValueError:
                    body = None
                if not isinstance(body, dict):
                    raise Straight("Not a chat message")
                if isinstance(body.get("messages"), list) and body["messages"] and isinstance(body["messages"][-1], dict) and body["messages"][-1].get("role") == "user":
                    c = body["messages"][-1].get("content")
                    text = c if isinstance(c, str) else ""
                call = Call(gw, self, app, kind, service, body)
                try:
                    gw.through_gate(call)
                    return True
                except Background as exc:
                    gw.note(app, text, "Straight through: " + str(exc)[0].lower() + str(exc)[1:])
                    if service:
                        return False
                    try:                                        # the same messages; only the window is set, so Qwen isn't loaded again for a title
                        call.ask(body["messages"], None if gw.e.ai_default else gw.e.window)
                        return True
                    except (Straight, RuntimeError, ValueError):
                        if self.begun:
                            raise Gone() from None
                        return False
            except Straight as exc:
                gw.note(app, text, "Straight through: " + str(exc)[0].lower() + str(exc)[1:])
            except (Gone, OSError):
                raise
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                if self.begun:
                    raise Gone() from None
                gw.note(app, text, "Straight through: the gate had an error")
            return False

        def _straight(self, service: str | None, rest: str, data: bytes | None) -> None:
            """Unchanged to the AI, and unchanged back."""
            con, base = connect(gw.outside[service] if service else gw.local)
            try:
                try:
                    con.request(self.command, base + rest, data, {k: v for k, v in self.headers.items() if k.lower() not in HOP})
                    r = con.getresponse()
                except (OSError, http.client.HTTPException):
                    who = urlsplit(gw.outside[service]).netloc if service else "Ollama"
                    return self.answer(502, json.dumps({"error": f"The Context Gate can't reach {who}."}).encode())
                self.begun = True
                self.send_response_only(r.status, r.reason)
                for k, v in r.getheaders():
                    if k.lower() not in HOP - {"content-length"}:
                        self.send_header(k, v)
                known = r.getheader("Content-Length") is not None or self.command == "HEAD" or r.status in (204, 304)
                if not known:
                    self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                if self.command == "HEAD":
                    return None
                while part := r.read1(65536):
                    self._write(part) if known else self.piece(part)
                if not known:
                    self.end_pieces()
            except http.client.HTTPException:
                raise Gone() from None
            finally:
                con.close()

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = do_PATCH = route
    return Handler


def serve(gw: Gateway, port: int) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(gw))
    srv.daemon_threads = True
    gw.port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
