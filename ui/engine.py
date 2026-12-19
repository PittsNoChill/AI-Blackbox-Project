"""Context Gate page, engine. What the page can do, without any web code.

It uses the installed gate as it is and changes no gate file. Settings made here live in this process only.
Memory: this program's own copy of the blackbox (data/blackbox.db), or the live one when started with --live.
Every action that changes the memory takes a snapshot first (memory + coding workspaces), so it can be undone."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PARENT = Path(__file__).resolve().parent.parent         # this folder sits inside the gate's
GATE_DIR = Path(os.environ.get("CONTEXT_GATE_DIR") or (_PARENT if (_PARENT / "gate.py").exists() else Path.home() / "context-gate"))
sys.path.insert(0, str(GATE_DIR))
sys.dont_write_bytecode = True          # leave nothing behind in the gate's folder

import config  # noqa: E402
import gate  # noqa: E402
import live_coding  # noqa: E402
import ollama_client  # noqa: E402
import stage6_6_code_context_v4 as codectx4  # noqa: E402
import stage7_v5_followup as followup  # noqa: E402
from blackbox import SQLiteBlackbox  # noqa: E402
import api_client as api  # noqa: E402

UI_VERSION = "context_gate_ui.v3"
WINDOW_MIN, WINDOW_MAX = 8192, 262144
DEFAULT_WINDOW = config.MODEL_WINDOW
KEEP_SNAPSHOTS = 50
KEEP_REPLACED = 10
MAX_FILE_BYTES = 2_000_000
FILES_SUFFIX = "::files"
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,59}\Z")
FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,99}\Z")
TABLES_BY_EXCHANGE = ("management_events", "lifecycle_events", "lifecycle_turn_outcomes")


class UserError(Exception):
    """Something the user can fix; the text is shown as it is."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def copy_db(src: Path, dst: Path) -> None:
    """A complete copy through SQLite itself; the source is opened read-only."""
    tmp = dst.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(tmp)
    try:
        s.backup(d)
    finally:
        s.close()
        d.close()
    os.replace(tmp, dst)


class Engine:
    def __init__(self, home: Path, live: bool = False, keys_file: Path = api.KEYS_FILE) -> None:
        self.home, self.live, self.keys = Path(home), live, api.Keys(keys_file)
        data = self.home / ("live" if live else "data")
        self.snap_dir, self.sent_dir = data / "snapshots", data / "sent"
        self.files_dir, self.trash_dir = data / "context_files", data / "context_files_trash"
        for d in (self.snap_dir, self.sent_dir, self.files_dir, self.trash_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.replaced_dir = data / "workspaces_replaced"
        self.settings_file, self.projects_file = data / "settings.json", data / "projects.json"
        if live:
            self.db, self.workspaces = config.BLACKBOX_DB_FILE, live_coding.WORKSPACES
        else:
            self.db, self.workspaces = data / "blackbox.db", data / "workspaces"
            if not self.db.exists() and config.BLACKBOX_DB_FILE.exists():     # a fresh clone has no memory yet: start empty
                copy_db(config.BLACKBOX_DB_FILE, self.db)
        self.log, self.coding_log = data / "exchanges.jsonl", data / "live_coding.jsonl"
        self.staged: dict[str, Any] | None = None
        self._open()
        if not live:
            self._copy_code()
        self.set_window(self._settings().get("window", DEFAULT_WINDOW), save=False)

    def _open(self) -> None:
        self.store = SQLiteBlackbox(db_path=self.db)      # a new store, so nothing old stays in its cache

    def _copy_code(self) -> None:
        """The copied memory knows each project's files, so their folders have to come along: a missing one reads as "all deleted"."""
        for (task,) in self._query("select distinct task_id from context_records where info_type='code_file' and is_superseded=0"):
            try:
                name = live_coding.safe_task_dir(task[:-len(FILES_SUFFIX)])
            except ValueError:                           # a task that only ever ran with --workspace
                continue
            src, dst = live_coding.WORKSPACES / name, self.workspaces / name
            if src.is_dir() and not dst.exists():
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("bin", "obj"))

    # -- settings --------------------------------------------------------
    def _settings(self) -> dict[str, Any]:
        return json.loads(self.settings_file.read_text()) if self.settings_file.exists() else {}

    def _save(self, **changes: Any) -> None:
        self.settings_file.write_text(json.dumps(self._settings() | changes))

    def set_window(self, tokens: Any, save: bool = True) -> int:
        if isinstance(tokens, bool) or not isinstance(tokens, int) or not WINDOW_MIN <= tokens <= WINDOW_MAX:
            raise UserError(f"The window must be a whole number from {WINDOW_MIN:,} to {WINDOW_MAX:,} tokens.")
        self.window = tokens
        config.MODEL_WINDOW = ollama_client.MODEL_WINDOW = tokens
        codectx4.NUM_CTX_MAX = max(16384, tokens)         # the same rule as in the gate
        if save:
            self._save(window=tokens)
        return tokens

    # -- which AI answers --------------------------------------------------
    def ai(self) -> dict[str, Any]:
        """The choice, for the page. It says whether a key is saved, never the key."""
        s = {"use": "local", "service": "openai", "address": "", "model": ""} | self._settings().get("ai", {})
        return s | {"host": api.host_of(s["address"]) if s["address"] else "", "has_key": bool(s["address"] and self.keys.get(s["address"])),
                    "services": [{"id": k, "name": n, "address": a, "has_key": bool(a and self.keys.get(a))} for k, (n, a) in api.SERVICES.items()]}

    @staticmethod
    def _address(service: Any, address: Any) -> str:
        if not isinstance(service, str) or service not in api.SERVICES:
            raise UserError("Pick a service from the list.")
        return api.SERVICES[service][1] or api.clean_address(address)

    def use_local(self) -> dict[str, Any]:
        self._save(ai=self._settings().get("ai", {}) | {"use": "local"})
        return self.ai()

    def use_api(self, service: Any, address: Any, model: Any, key: Any = None) -> dict[str, Any]:
        try:
            address = self._address(service, address)
            model = model.strip() if isinstance(model, str) else ""
            if not api.MODEL_RE.match(model):
                raise UserError("Type the model's name as the service writes it. \"Check connection\" lists the names.")
            if key:
                self.keys.put(address, key)
        except api.ApiError as exc:
            raise UserError(str(exc)) from None
        if api.needs_key(address) and not self.keys.get(address):
            raise UserError("Type your key for this service.")
        self._save(ai={"use": "api", "service": service, "address": address, "model": model})
        return self.ai()

    def check_api(self, service: Any, address: Any, key: Any = None) -> dict[str, Any]:
        """Asks the service for its list of models. Sends no message and saves nothing."""
        try:
            address = self._address(service, address)
            if key and not (isinstance(key, str) and api.KEY_RE.match(key.strip())):
                raise UserError("That key has spaces or characters a key can't have. Copy it again.")
            return {"host": api.host_of(address), "models": api.Api(address, "", key.strip() if key else self.keys.get(address)).models()}
        except api.ApiError as exc:
            raise UserError(str(exc)) from None

    def remove_key(self) -> dict[str, Any]:
        a = self.ai()
        if a["address"]:
            self.keys.remove(a["address"])
        return self.use_local()

    def _sender(self, local: Any) -> Any:
        a = self.ai()
        return local if a["use"] != "api" else api.Api(a["address"], a["model"], self.keys.get(a["address"])).send_chat

    # -- projects --------------------------------------------------------
    def _query(self, sql: str, args: tuple = ()) -> list[tuple]:
        con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def _empty_projects(self) -> list[str]:
        return json.loads(self.projects_file.read_text()) if self.projects_file.exists() else []

    def projects(self) -> list[dict[str, Any]]:
        rows = {t: {"name": t, "records": n, "last": last} for t, n, last in self._query(
            "select task_id, count(*), max(created_at_utc) from context_records group by task_id") if not t.endswith(FILES_SUFFIX)}
        for name in self._empty_projects():
            rows.setdefault(name, {"name": name, "records": 0, "last": ""})
        for r in rows.values():
            r["context_files"] = len(self.context_files(r["name"])) if PROJECT_RE.match(r["name"]) else 0
            r["code"] = self._has_code(r["name"])
        return sorted(rows.values(), key=lambda r: r["last"] or "", reverse=True)

    @staticmethod
    def _folder(project: str) -> str | None:
        try:
            return live_coding.safe_task_dir(project).lower()
        except ValueError:
            return None

    def _has_code(self, project: str) -> bool:
        try:
            return (self.workspaces / live_coding.safe_task_dir(project)).exists()
        except ValueError:
            return False

    def _known(self, project: Any) -> str:
        if not isinstance(project, str) or project not in {p["name"] for p in self.projects()}:
            raise UserError("That project does not exist.")
        return project

    def new_project(self, name: Any) -> str:
        name = name.strip() if isinstance(name, str) else ""
        if not PROJECT_RE.match(name):
            raise UserError("Use letters, numbers, spaces, - and _ for the name, up to 60 characters.")
        if name.lower() in {p["name"].lower() for p in self.projects()}:
            raise UserError("A project with that name already exists.")
        same = next((p["name"] for p in self.projects() if self._folder(p["name"]) == self._folder(name)), None)
        if same:
            raise UserError(f'"{same}" already uses the folder this name would get. Pick a different name.')
        self.projects_file.write_text(json.dumps(self._empty_projects() + [name]))
        return name

    def history(self, project: str) -> list[dict[str, Any]]:
        self._known(project)
        out: dict[str, dict[str, Any]] = {}
        for ex, origin, text, at, kind in self._query(
                "select exchange_id, origin, original_content, created_at_utc, info_type from context_records "
                "where task_id=? order by created_at_utc, rowid", (project,)):
            e = out.setdefault(ex, {"exchange_id": ex, "at": at, "user": "", "reply": "", "result": "",
                                    "sent": (self.sent_dir / f"{ex}.json").exists()})
            key = "result" if kind == "tool_output" else "user" if origin == "user" else "reply"
            e[key] = (e[key] + "\n\n" + text).strip()
        return list(out.values())

    # -- snapshots, undo, clear --------------------------------------------
    def snapshots(self) -> list[dict[str, Any]]:
        return [json.loads((d / "info.json").read_text()) for d in sorted(self.snap_dir.iterdir()) if (d / "info.json").exists()]

    def snapshot(self, label: str, project: str) -> Path:
        d = self.snap_dir / f"{time.time_ns():020d}"
        d.mkdir()
        copy_db(self.db, d / "blackbox.db")
        had = self.workspaces.exists()
        if had:
            shutil.copytree(self.workspaces, d / "workspaces", ignore=shutil.ignore_patterns("bin", "obj"))
        empty = self._empty_projects()
        (d / "info.json").write_text(json.dumps({"id": d.name, "at": now(), "label": label, "project": project,
                                                 "workspaces": had, "projects": empty}))
        for old in sorted(p for p in self.snap_dir.iterdir())[:-KEEP_SNAPSHOTS]:
            shutil.rmtree(old)
        return d

    def _restore(self, d: Path) -> None:
        info = json.loads((d / "info.json").read_text())
        for side in ("-journal", "-wal", "-shm"):
            Path(str(self.db) + side).unlink(missing_ok=True)
        copy_db(d / "blackbox.db", self.db)
        if self.workspaces.exists():                       # kept aside, in case files were edited by hand since
            self.replaced_dir.mkdir(exist_ok=True)
            shutil.move(str(self.workspaces), str(self.replaced_dir / f"{time.time_ns():020d}"))
            for old in sorted(self.replaced_dir.iterdir())[:-KEEP_REPLACED]:
                shutil.rmtree(old)
        if info["workspaces"]:
            shutil.copytree(d / "workspaces", self.workspaces)
        self.projects_file.write_text(json.dumps(info["projects"]))
        self.staged = None
        self._open()
        shutil.rmtree(d)

    def undo(self) -> dict[str, Any]:
        snaps = self.snapshots()
        if not snaps:
            raise UserError("There is nothing to undo.")
        self._restore(self.snap_dir / snaps[-1]["id"])
        return snaps[-1]

    def clear_project(self, project: str) -> None:
        self._known(project)
        self._no_decision_waiting()
        self.snapshot("Clear project", project)
        con = sqlite3.connect(self.db)
        try:
            with con:
                both = (project, project + FILES_SUFFIX)
                ids = [r[0] for r in con.execute("select record_id from context_records where task_id in (?,?)", both)]
                exs = [r[0] for r in con.execute("select distinct exchange_id from context_records where task_id in (?,?) and "
                                                 "exchange_id not in (select exchange_id from context_records where task_id not in (?,?))", both + both)]
                for i in ids:
                    con.execute("delete from record_relationships where from_record_id=? or to_record_id=?", (i, i))
                    con.execute("delete from context_transformations where source_record_id=?", (i,))
                for t in TABLES_BY_EXCHANGE:
                    con.executemany(f"delete from {t} where exchange_id=?", [(e,) for e in exs])
                con.execute("delete from structured_summaries where task_id in (?,?)", both)
                con.execute("delete from context_records where task_id in (?,?)", both)
        finally:
            con.close()
        if self._has_code(project) and not live_coding.shares_folder_with(self.db, project):
            shutil.rmtree(self.workspaces / live_coding.safe_task_dir(project))
        self.projects_file.write_text(json.dumps(sorted(set(self._empty_projects()) | {project})))
        self._open()

    # -- messages ----------------------------------------------------------
    def _no_decision_waiting(self) -> None:
        if self.staged:
            raise UserError("Approve or reject the files from the last reply first.")

    def message(self, project: str, text: Any, coding: bool = False) -> dict[str, Any]:
        self._known(project)
        self._no_decision_waiting()
        if not isinstance(text, str) or not text.strip():
            raise UserError("Write a message first.")
        if len(text) > 400_000:
            raise UserError("That message is too long.")
        other = live_coding.shares_folder_with(self.db, project) if coding else None
        if other:
            raise UserError(f'The code of "{other}" is kept in the folder this project would use. Use another project for code.')
        snap = self.snapshot(("Coding message: " if coding else "Message: ") + " ".join(text.split())[:80], project)
        try:
            return self._coding(project, text) if coding else self._chat(project, text)
        except api.ApiError as exc:
            self._restore(snap)
            raise UserError(f"{str(exc).rstrip(' .')}. Your message was taken back.") from None
        except BaseException:
            self._restore(snap)                           # a failed message leaves no half-stored turn behind
            raise

    def _chat(self, project: str, text: str) -> dict[str, Any]:
        seen: dict[str, Any] = {}
        real = gate.send_chat
        target = self._sender(real)

        def send(messages, model=config.DEFAULT_MODEL, **kw):
            seen["messages"] = [dict(m) for m in messages]
            return target(messages=messages, model=model, **kw)

        gate.send_chat = send
        try:
            r = gate.process_prompt(text, task_id=project, blackbox=self.store, log_file=self.log)
        finally:
            gate.send_chat = real
        return self._record(project, r["exchange_id"], r["assistant_content"], seen["messages"], r.get("telemetry") or {}, False)

    def _session(self, project: str) -> live_coding.CodingSession:
        s = live_coding.CodingSession(project, db_path=self.db, workspace=self.workspaces / live_coding.safe_task_dir(project),
                                      log_file=self.coding_log, exchange_log=self.log)
        self.store = s.store                              # one store, one cache
        return s

    def _coding(self, project: str, text: str) -> dict[str, Any]:
        self.workspaces.mkdir(parents=True, exist_ok=True)
        s = self._session(project)
        real = gate.send_chat
        gate.send_chat = self._sender(real)               # live coding wraps whatever stands here
        try:
            st = s.run_turn(text)
        finally:
            gate.send_chat = real
        out = self._record(project, st["exchange_id"], st["reply"], st["sent"]["messages"], st["telemetry"] or {}, True)
        if st["parsed"]["files"] or st["parsed"]["deletes"]:
            self.staged = {"session": s, "staged": st, "project": project}
            out["decision"] = self.waiting()
        else:
            s.finish_turn(st, False)
        return out

    def waiting(self) -> dict[str, Any] | None:
        if not self.staged:
            return None
        st = self.staged["staged"]
        return {"project": self.staged["project"], "exchange_id": st["exchange_id"], "files": sorted(st["parsed"]["files"]),
                "deletes": st["parsed"]["deletes"], "ignored": st["parsed"]["ignored"], "diff": st["diff"],
                "build": st["build"], "tests": st["tests"]}

    def decide(self, approve: Any) -> dict[str, Any]:
        if not self.staged:
            raise UserError("There are no files waiting for a decision.")
        if not isinstance(approve, bool):
            raise UserError("Choose approve or reject.")
        held, self.staged = self.staged, None
        try:
            e = held["session"].finish_turn(held["staged"], approve)
        except live_coding.FilesChanged as exc:              # still waiting, now against the file as it is
            self.staged = held
            raise UserError(str(exc)) from None
        return {"decision": e["decision"], "project": held["project"]}

    # -- what was sent -----------------------------------------------------
    @staticmethod
    def parts(messages: list[dict[str, str]], coding: bool) -> list[dict[str, str]]:
        """Each message that was sent, with the part of the window it belongs to."""
        out = []
        for i, m in enumerate(messages):
            kind = "memory"
            if i == len(messages) - 1:
                kind = "message"
                head, mark, rest = m["content"].partition("\n\n=== MESSAGE ===\n")
                if mark and head.startswith("=== FROM MEMORY ==="):        # gate v6 puts memory in front of the message
                    out.append({"kind": "memory", "role": m["role"], "content": head + "\n\n=== MESSAGE ==="})
                    m = dict(m, content=rest)
            elif coding and i == 0:
                kind = "instructions"
            elif coding and m["role"] == "user":
                kind = "attempt" if m["content"].startswith(followup.ATTEMPT_HEADER) else "code"
            out.append({"kind": kind, "role": m["role"], "content": m["content"]})
        return out

    def _record(self, project: str, exchange: str, reply: str, messages: list[dict[str, str]], tel: dict[str, Any], coding: bool,
                via: dict[str, Any] | None = None) -> dict[str, Any]:
        parts = self.parts(messages, coding)
        chars = sum(len(p["content"]) for p in parts) or 1
        total = tel.get("prompt_eval_count") or round(chars / 4)
        used: dict[str, int] = {}
        for p in parts:
            p["tokens"] = round(total * len(p["content"]) / chars)
            used[p["kind"]] = used.get(p["kind"], 0) + p["tokens"]
        older = self._query("select count(*) from context_records where task_id=? and exchange_id<>?", (project, exchange))[0][0]
        ns = lambda k: round((tel.get(k) or 0) / 1e9, 1)  # noqa: E731
        ai = self.ai()
        outside = ai["use"] == "api"
        if via:                                            # an app chose its own AI
            ai, outside = {"host": via["outside"], "model": via["model"]}, True
        info = {"exchange_id": exchange, "outside": (ai["host"] or None) if outside else None, "model": ai["model"] if outside else config.DEFAULT_MODEL,
                "seconds": round((tel.get("client_elapsed_ms") or 0) / 1000, 1), "project": project, "coding": coding, "older": older, "at": now(), "window": self.window,
                "prompt_tokens": total, "counted": bool(tel.get("prompt_eval_count")), "used": used,
                "reply_room": api.REPLY_LIMIT if outside and ai["host"] else config.MODEL_NUM_PREDICT, "reply_tokens": tel.get("eval_count"), "read_s": ns("prompt_eval_duration_ns"),
                "load_s": ns("load_duration_ns"), "tokens_per_second": tel.get("tokens_per_second"), "done_reason": tel.get("done_reason")}
        (self.sent_dir / f"{exchange}.json").write_text(json.dumps({"info": info, "parts": parts}, ensure_ascii=False), encoding="utf-8")
        return {"info": info, "reply": reply}

    def sent(self, exchange: Any) -> dict[str, Any]:
        try:
            p = self.sent_dir / f"{uuid.UUID(str(exchange))}.json"
        except ValueError:
            raise UserError("That message is not known.") from None
        if not p.exists():
            raise UserError("What was sent is only kept for messages sent from this page.")
        return json.loads(p.read_text(encoding="utf-8"))

    # -- context files (kept on disk only; the gate does not read them yet) --
    def _file(self, project: str, name: Any) -> Path:
        self._known(project)
        if not PROJECT_RE.match(project):
            raise UserError("This project's name can't be used for a folder.")
        if not isinstance(name, str) or not FILENAME_RE.match(name) or ".." in name or name.endswith((" ", ".")):
            raise UserError("Use letters, numbers, spaces, dots, - and _ for a file name, up to 100 characters.")
        p = self.files_dir / project / name
        if p.resolve().parent != (self.files_dir / project).resolve() or p.is_symlink():
            raise UserError("That file name is not allowed.")
        return p

    def context_files(self, project: str) -> list[dict[str, Any]]:
        d = self.files_dir / project
        return [{"name": p.name, "bytes": p.stat().st_size, "tokens": round(p.stat().st_size / 4)}
                for p in sorted(d.iterdir()) if p.is_file() and not p.is_symlink()] if d.is_dir() else []

    def read_file(self, project: str, name: Any) -> str:
        p = self._file(project, name)
        if not p.exists():
            raise UserError("That file does not exist.")
        return p.read_text(encoding="utf-8", errors="replace")

    def save_file(self, project: str, name: Any, text: Any) -> None:
        p = self._file(project, name)
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_FILE_BYTES:
            raise UserError("A context file must be text, up to 2 MB.")
        if p.exists():
            self._to_trash(project, p, move=False)        # the version before the edit
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def remove_file(self, project: str, name: Any) -> None:
        p = self._file(project, name)
        if not p.exists():
            raise UserError("That file does not exist.")
        self._to_trash(project, p, move=True)

    def _to_trash(self, project: str, p: Path, move: bool) -> None:
        d = self.trash_dir / project
        d.mkdir(parents=True, exist_ok=True)
        (shutil.move if move else shutil.copy2)(str(p), str(d / f"{time.time_ns()}_{p.name}"))
