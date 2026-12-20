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
import urllib.parse
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PARENT = Path(__file__).resolve().parent.parent         # this folder sits inside the gate's
GATE_DIR = Path(os.environ.get("CONTEXT_GATE_DIR") or (_PARENT if (_PARENT / "gate.py").exists() else Path.home() / "context-gate"))
sys.path.insert(0, str(GATE_DIR))
sys.dont_write_bytecode = True          # leave nothing behind in the gate's folder

import baseline  # noqa: E402
import code_context  # noqa: E402
import config  # noqa: E402
import gate  # noqa: E402
import live_coding  # noqa: E402
import ollama_client  # noqa: E402
from blackbox import SQLiteBlackbox  # noqa: E402
import api_client as api  # noqa: E402

import gate_rules  # noqa: E402
import hold  # noqa: E402

UI_VERSION = "context_gate_ui.v5"
WINDOW_MIN, WINDOW_MAX = 8192, 1048576
DEFAULT_WINDOW = config.MODEL_WINDOW
AI_DEFAULT = "default"                    # send no window: the size set in Ollama counts
BASE_NUM_CTX, ATTEMPT_MAX = config.MODEL_NUM_CTX, code_context.ATTEMPT_NUM_CTX_MAX
KEEP_SNAPSHOTS = 50
KEEP_REPLACED = 10
AUTOSAVE, SAVE_ENDING = "autosave", ".gatesave"
NOT_SAVED = {"bin", "obj", "out", "packages", "node_modules", "__pycache__"}     # made again when needed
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
        self.saves_dir, self.saves_trash, self.save_problem = data / "saves", data / "saves_trash", ""
        for d in (self.snap_dir, self.sent_dir, self.files_dir, self.trash_dir, self.saves_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.replaced_dir = data / "workspaces_replaced"
        self.settings_file, self.projects_file = data / "settings.json", data / "projects.json"
        self.rules_log_file = data / "rules_sent.json"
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
        self.ai_default, self.window_seen, self.looked_s = False, 0, 0.0
        s = self._settings()
        self.set_window(AI_DEFAULT if s.get("window_ai_default") else s.get("window", DEFAULT_WINDOW), save=False)
        if gate_rules:
            gate_rules.RULES_DIR = (Path(config.DATA_DIR) if live else data) / "rules"       # the rules stay with the memory they belong to
            try:
                self.set_hold(self._settings().get("hold_mb", getattr(config, "GATE_HOLD_MB", hold.DEFAULT_MB)), save=False)
            except UserError:
                self.set_hold(hold.DEFAULT_MB, save=False)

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

    def set_window(self, tokens: Any, save: bool = True) -> Any:
        """A size in tokens, which is sent with every message, or "default": then none is sent."""
        if tokens == AI_DEFAULT:
            self.ai_default = True
            self._fit(self.window_seen)
            if save:
                self._save(window_ai_default=True)         # beside the number, so an older version still starts
            return AI_DEFAULT
        if isinstance(tokens, bool) or not isinstance(tokens, int) or not WINDOW_MIN <= tokens <= WINDOW_MAX:
            raise UserError(f"The window must be a whole number from {WINDOW_MIN:,} to {WINDOW_MAX:,} tokens.")
        self.ai_default = False
        self._fit(tokens)
        if save:
            self._save(window=tokens, window_ai_default=False)
        return tokens

    def _fit(self, tokens: int) -> None:
        """Sizes the gate's own text to the window. self.window is 0 while the size is not known; the gate then stays small."""
        self.window, size, own = tokens, tokens or WINDOW_MIN, self.ai_default
        config.MODEL_SEND_WINDOW = ollama_client.MODEL_SEND_WINDOW = not own
        config.MODEL_WINDOW = ollama_client.MODEL_WINDOW = size
        config.MODEL_NUM_CTX = min(BASE_NUM_CTX, size) if own else BASE_NUM_CTX
        code_context.NUM_CTX_MAX = size if own else max(16384, size)     # the same rule as in the gate; a size that isn't sent can't grow
        code_context.ATTEMPT_NUM_CTX_MAX = min(ATTEMPT_MAX, size) if own else ATTEMPT_MAX

    def look_up_window(self, model: str | None = None, address: str | None = None, asked: int = 0) -> None:
        """With "Default" on: finds out which window the AI has, before the gate picks. model None: an outside AI, whose size isn't known here.
        asked: the size an app itself asks for."""
        self.looked_s = 0.0
        if not self.ai_default:
            return
        if model is None or asked:
            return self._fit(asked or DEFAULT_WINDOW)
        start = time.perf_counter()
        size = ollama_client.model_window(model, address or config.OLLAMA_BASE_URL)
        self.looked_s = time.perf_counter() - start        # the model is loaded here, not in the message
        if model.removesuffix(":latest") == config.DEFAULT_MODEL.removesuffix(":latest"):
            self.window_seen = size
        self._fit(size)

    def set_hold(self, mb: Any, save: bool = True) -> int:
        """The limit on the RAM the gate takes as a whole. Not the model's window, and not how much is sent."""
        if not hold:
            raise UserError("This gate has no such setting.")
        if isinstance(mb, bool) or not isinstance(mb, int) or not hold.MIN_MB <= mb <= hold.MAX_MB:
            raise UserError(f"The gate's RAM limit must be a whole number from {hold.MIN_MB} to {hold.MAX_MB:,} MB.")
        config.GATE_HOLD_MB = mb
        if save:
            self._save(hold_mb=mb)
        return mb

    def hold_state(self) -> dict[str, Any] | None:
        if not hold:
            return None
        gate_mb, measured = hold.gate_now_mb()
        return {"mb": config.GATE_HOLD_MB, "default_mb": hold.DEFAULT_MB, "min_mb": hold.MIN_MB, "max_mb": hold.MAX_MB, "gate_mb": gate_mb, "measured": measured,
                "now": hold.seen(self.store)}

    # -- the user's rules ----------------------------------------------------
    def _rules_on(self, project: Any) -> str:
        if not gate_rules:
            raise UserError("This gate has no rules list yet.")
        return self._known(project)

    def rules(self, project: Any) -> dict[str, Any]:
        """The project's rules as the user left them."""
        project = self._rules_on(project)
        return gate_rules.state(project) | {"last": self._rules_log()["projects"].get(project)}

    def save_rules(self, project: Any, data: Any) -> dict[str, Any]:
        """The only way a rule is written: the user, on the page."""
        project = self._rules_on(project)
        try:
            gate_rules.save(project, data)
        except gate_rules.RulesError as exc:
            raise UserError(str(exc)) from None
        return self.rules(project)

    def rules_once(self, project: Any, on: Any) -> dict[str, Any]:
        """The next message of this project carries every rule that is switched on."""
        project = self._rules_on(project)
        if not isinstance(on, bool):
            raise UserError("Choose on or off.")
        (gate_rules.ONCE.add if on else gate_rules.ONCE.discard)(project)
        return {"once": on}

    def rules_sent(self, project: str) -> None:
        """After a message got its answer: "send with my next message" is used up."""
        if gate_rules:
            gate_rules.ONCE.discard(project)

    def _rules_log(self) -> dict[str, Any]:
        """The page's own note of when rules went out. It holds no rule text."""
        try:
            log = json.loads(self.rules_log_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log = {}
        return {"projects": log.get("projects") or {}, "exchanges": log.get("exchanges") or {}}

    def _rules_note(self, project: str, exchange: str | None, messages: list[dict[str, str]]) -> dict[str, Any]:
        """Reads from the request itself whether the user's rules went along, and notes it for the page."""
        if not gate_rules:
            return {}
        asked = project in gate_rules.ONCE
        sent = sum(gate_rules.count(gate_rules.split(m["content"])[1]) for m in messages if m["role"] == "system")
        on = sum(r["on"] for r in gate_rules.load(project)["rules"]) if asked else 0
        log = self._rules_log()
        last = log["projects"].get(project) or {"at": None, "since": 0}
        if asked or sent:
            last = {"at": now(), "exchange": exchange, "sent": sent, "left_out": max(0, on - sent), "since": 0}
            if exchange and sent:
                log["exchanges"][exchange] = sent
        else:
            last["since"] = int(last.get("since") or 0) + 1
        log["projects"][project] = last
        self.rules_log_file.write_text(json.dumps(log), encoding="utf-8")
        return {"rules_asked": asked, "rules_sent": sent, "rules_left_out": max(0, on - sent)}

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
            "select task_id, count(*), max(created_at_utc) from context_records where coalesce(source,'') not like 'baseline:%' group by task_id") if not t.endswith(FILES_SUFFIX)}
        for name in self._empty_projects():
            rows.setdefault(name, {"name": name, "records": 0, "last": ""})
        for r in rows.values():
            r["context_files"] = len(self.context_files(r["name"])) if PROJECT_RE.match(r["name"]) else 0
            r["code"] = self._has_code(r["name"])
            lang = self._language(r["name"])
            r["language"], r["checked"] = lang.name, lang.checked
            r["rules"] = sum(x["on"] for x in gate_rules.load(r["name"])["rules"]) if gate_rules else 0
            r["rules_once"] = bool(gate_rules) and r["name"] in gate_rules.ONCE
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

    def new_project(self, name: Any, start: Any = None) -> str:
        name = name.strip() if isinstance(name, str) else ""
        if not PROJECT_RE.match(name):
            raise UserError("Use letters, numbers, spaces, - and _ for the name, up to 60 characters.")
        if name.lower() in {p["name"].lower() for p in self.projects()}:
            raise UserError("A project with that name already exists.")
        same = next((p["name"] for p in self.projects() if self._folder(p["name"]) == self._folder(name)), None)
        if same:
            raise UserError(f'"{same}" already uses the folder this name would get. Pick a different name.')
        files = []
        if start:
            files = next((c["files"] for c in baseline.choices() if c["id"] == start), None)
            if files is None:
                raise UserError("Pick what to start with from the list.")
        self.projects_file.write_text(json.dumps(self._empty_projects() + [name]))
        if files:
            try:
                baseline.load(self.store, name, files)
            except baseline.BaselineError as exc:
                self.projects_file.write_text(json.dumps([p for p in self._empty_projects() if p != name]))
                raise UserError(f"A context file has a mistake: {exc}") from None
        return name

    def history(self, project: str) -> list[dict[str, Any]]:
        self._known(project)
        out: dict[str, dict[str, Any]] = {}
        went = self._rules_log()["exchanges"] if gate_rules else {}        # the messages the user's rules went along with
        for ex, origin, text, at, kind in self._query(
                "select exchange_id, origin, original_content, created_at_utc, info_type from context_records "
                "where task_id=? and coalesce(source,'') not like 'baseline:%' order by created_at_utc, rowid", (project,)):
            e = out.setdefault(ex, {"exchange_id": ex, "at": at, "user": "", "reply": "", "result": "",
                                    "sent": (self.sent_dir / f"{ex}.json").exists(), "rules": went.get(ex, 0)})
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
        self.autosave(snaps[-1]["project"])
        return snaps[-1]

    def clear_project(self, project: str) -> None:
        self._known(project)
        self._no_decision_waiting()
        self.snapshot("Clear project", project)
        files = baseline.loaded(self.store, project)
        con = sqlite3.connect(self.db)
        try:
            with con:
                self._forget(con, project)
        finally:
            con.close()
        if self._has_code(project) and not live_coding.shares_folder_with(self.db, project):
            shutil.rmtree(self.workspaces / live_coding.safe_task_dir(project))
        self.projects_file.write_text(json.dumps(sorted(set(self._empty_projects()) | {project})))
        self._open()
        if files:                                          # it starts again as it once did
            baseline.load(self.store, project, files)

    @staticmethod
    def _both(con: sqlite3.Connection, project: str) -> tuple[tuple[str, str], list[str], list[str]]:
        """The two names a project has in the memory, its records, and the exchanges that are only its own."""
        both = (project, project + FILES_SUFFIX)
        return (both, [r[0] for r in con.execute("select record_id from context_records where task_id in (?,?)", both)],
                [r[0] for r in con.execute("select distinct exchange_id from context_records where task_id in (?,?) and "
                                           "exchange_id not in (select exchange_id from context_records where task_id not in (?,?))", both + both)])

    def _forget(self, con: sqlite3.Connection, project: str) -> None:
        both, ids, exs = self._both(con, project)
        for i in ids:
            con.execute("delete from record_relationships where from_record_id=? or to_record_id=?", (i, i))
            con.execute("delete from context_transformations where source_record_id=?", (i,))
        for t in TABLES_BY_EXCHANGE:
            con.executemany(f"delete from {t} where exchange_id=?", [(e,) for e in exs])
        con.execute("delete from structured_summaries where task_id in (?,?)", both)
        con.execute("delete from context_records where task_id in (?,?)", both)

    # -- save files ----------------------------------------------------------
    # One file per project, "autosave", is written again after every step. The others are made by the Save button and never change.
    # A file holds the project's part of the memory and its code, so it can be opened again on its own.
    def _save_folder(self, project: str) -> Path:
        return self.saves_dir / urllib.parse.quote(project, safe=" ").replace(".", "%2E")

    def _save_path(self, project: str, name: Any) -> Path:
        self._known(project)
        if not isinstance(name, str) or not FILENAME_RE.match(name) or name.endswith((" ", ".")):
            raise UserError("Use letters, numbers, spaces, dots, - and _ for the name, up to 100 characters.")
        return self._save_folder(project) / (name + SAVE_ENDING)

    def _write_save(self, project: str, path: Path) -> None:
        con = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            both, ids, exs = self._both(con, project)
            rows = lambda sql, args: [dict(r) for r in con.execute(sql, args)]  # noqa: E731
            tables = {"context_records": rows("select * from context_records where task_id in (?,?) order by rowid", both),
                      "structured_summaries": rows("select * from structured_summaries where task_id in (?,?) order by rowid", both)}
            for t, key, keys in [("record_relationships", "from_record_id", ids), ("context_transformations", "source_record_id", ids)] + [
                    (t, "exchange_id", exs) for t in TABLES_BY_EXCHANGE]:
                tables[t] = [r for k in keys for r in rows(f"select * from {t} where {key}=? order by rowid", (k,))]
        finally:
            con.close()
        messages = sum(r["origin"] == "user" and r["task_id"] == project for r in tables["context_records"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("save.json", json.dumps({"version": 1, "project": project, "at": now(), "messages": messages}))
            z.writestr("memory.json", json.dumps(tables, ensure_ascii=False))
            code = self.workspaces / (self._folder_name(project) or "?")
            for p in sorted(code.rglob("*")) if code.is_dir() else []:
                part = p.relative_to(code)
                if p.is_file() and not p.is_symlink() and not NOT_SAVED & set(part.parts):
                    z.write(p, "code/" + part.as_posix())
        os.replace(tmp, path)                              # the old file stays whole until the new one is

    @staticmethod
    def _folder_name(project: str) -> str | None:
        try:
            return live_coding.safe_task_dir(project)
        except ValueError:
            return None

    def autosave(self, project: str) -> None:
        """Writes the project's one automatic file again. It never stops the step it follows; the page says when it didn't work."""
        try:
            if self._query("select 1 from context_records where task_id=? and origin='user' limit 1", (project,)):
                self._write_save(project, self._save_folder(project) / (AUTOSAVE + SAVE_ENDING))
            self.save_problem = ""
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.save_problem = f"The automatic save file could not be written: {exc}"

    def save(self, project: str, name: Any = None) -> dict[str, Any]:
        """A new save file. It never replaces one that exists."""
        self._known(project)
        self._no_decision_waiting()
        name = name.strip() if isinstance(name, str) and name.strip() else time.strftime("%Y-%m-%d %H.%M")
        if name.lower() == AUTOSAVE:
            raise UserError("The gate uses that name for its own file. Pick another one.")
        path, n = self._save_path(project, name), 1
        while path.exists():
            n += 1
            path = self._save_path(project, f"{name} - {n}")
        try:
            self._write_save(project, path)
        except OSError as exc:
            raise UserError(f"The file could not be saved: {exc}") from None
        return {"name": path.name[:-len(SAVE_ENDING)]}

    @staticmethod
    def _read_save(path: Path) -> dict[str, Any]:
        try:
            with zipfile.ZipFile(path) as z:
                return json.loads(z.read("save.json"))
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            return {"at": "", "messages": None}            # listed, so it can be removed, but it can't be opened

    def saves(self, project: str) -> dict[str, Any]:
        self._known(project)
        d = self._save_folder(project)
        found = []
        for p in d.glob("*" + SAVE_ENDING) if d.is_dir() else []:
            info = self._read_save(p)
            name = p.name[:-len(SAVE_ENDING)]
            found.append({"name": name, "auto": name == AUTOSAVE, "at": info.get("at", ""), "messages": info.get("messages"), "bytes": p.stat().st_size})
        return {"folder": str(d.resolve()), "saves": sorted(found, key=lambda s: (s["auto"], s["at"]), reverse=True), "problem": self.save_problem}

    def load_save(self, project: str, name: Any) -> None:
        """Puts a project back as it was in a save file. Undo takes it back."""
        path = self._save_path(project, name)
        self._no_decision_waiting()
        if not path.exists():
            raise UserError("That save file does not exist.")
        both = (project, project + FILES_SUFFIX)
        try:
            with zipfile.ZipFile(path) as z:
                info, tables = json.loads(z.read("save.json")), json.loads(z.read("memory.json"))
                code = [n for n in z.namelist() if n.startswith("code/") and not n.endswith("/")]
                if info["version"] != 1 or info["project"] != project or any(r["task_id"] not in both for t in ("context_records", "structured_summaries") for r in tables[t]):
                    raise ValueError("another project's file")
                if any({"", ".."} & set(n.split("/")) or "\\" in n or ":" in n for n in code):     # "" also stops a path that starts at the root
                    raise ValueError("a file outside the project")
                texts = {n[5:]: z.read(n) for n in code}
        except (OSError, KeyError, ValueError, TypeError, zipfile.BadZipFile) as exc:
            raise UserError(f"That save file can't be opened ({exc}). Nothing was changed.") from None
        snap = self.snapshot(f"Open save file: {name}", project)
        try:
            con = sqlite3.connect(self.db)
            try:
                with con:
                    self._forget(con, project)
                    for t in ("context_records", "record_relationships", "context_transformations", "structured_summaries", *TABLES_BY_EXCHANGE):
                        have = {r[1] for r in con.execute(f"pragma table_info({t})")}
                        for row in tables.get(t, []):
                            cols = [c for c in row if c in have]
                            con.execute(f"insert into {t} ({','.join(cols)}) values ({','.join('?' * len(cols))})", [row[c] for c in cols])
            finally:
                con.close()
            folder = self._folder_name(project)
            if folder and (self.workspaces / folder).exists():
                shutil.rmtree(self.workspaces / folder)
            if folder and texts:
                for part, data in texts.items():
                    p = self.workspaces / folder / part
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(data)
                for d in ("Core", "Tests"):
                    (self.workspaces / folder / d).mkdir(exist_ok=True)
                if (live_coding.KIT / "packages").is_dir() and (self.workspaces / folder / "NuGet.config").exists():      # C#, when they came with the gate
                    shutil.copytree(live_coding.KIT / "packages", self.workspaces / folder / "packages", dirs_exist_ok=True)
            self.projects_file.write_text(json.dumps(sorted(set(self._empty_projects()) | {project})))
            self._open()
        except BaseException:
            self._restore(snap)
            raise

    def remove_save(self, project: str, name: Any) -> None:
        path = self._save_path(project, name)
        if not path.exists():
            raise UserError("That save file does not exist.")
        self.saves_trash.mkdir(exist_ok=True)
        shutil.move(str(path), str(self.saves_trash / f"{time.time_ns()}_{path.name}"))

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
        self.look_up_window(None if self.ai()["use"] == "api" else config.DEFAULT_MODEL)
        snap = self.snapshot(("Coding message: " if coding else "Message: ") + " ".join(text.split())[:80], project)
        try:
            out = self._coding(project, text) if coding else self._chat(project, text)
            self.rules_sent(project)
            self.autosave(project)
            return out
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

    def _language(self, project: str) -> Any:
        """The language of a project's code: that of the code it has, or else of the facts it started with. C# without either."""
        ws = self.workspaces / (self._folder_name(project) or "?")
        if ws.is_dir():
            return live_coding.languages.of_workspace(ws)
        had = {r[0].partition(":")[2] for r in self._query("select distinct source from context_records where task_id=? and source like 'baseline:%'", (project,))}
        return live_coding.languages.get(next((i for i in ("typescript", *live_coding.languages.BY_ID) if i in had), "csharp"))

    def _session(self, project: str) -> live_coding.CodingSession:
        s = live_coding.CodingSession(project, db_path=self.db, workspace=self.workspaces / live_coding.safe_task_dir(project), language=self._language(project).id,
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
        self.autosave(held["project"])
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
            elif coding and i == 0:
                kind = "instructions"
            elif coding and m["role"] == "user":
                kind = "attempt" if m["content"].startswith(code_context.ATTEMPT_HEADER) else "code"
            before, rules, rest = gate_rules.split(m["content"]) if gate_rules and kind in ("memory", "instructions") else (m["content"], "", "")
            if rules:                                         # the user's rules, shown as their own part; the pieces together are the message as sent
                out += [{"kind": k, "role": m["role"], "content": c} for k, c in ((kind, before), ("rules", rules)) if c]
                m = dict(m, content=rest)
                if not rest:
                    continue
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
        older = self._query("select count(*) from context_records where task_id=? and exchange_id<>? and coalesce(source,'') not like 'baseline:%'", (project, exchange))[0][0]
        ns = lambda k: round((tel.get(k) or 0) / 1e9, 1)  # noqa: E731
        ai = self.ai()
        outside = ai["use"] == "api"
        if via:                                            # an app chose its own AI
            ai, outside = {"host": via["outside"], "model": via["model"]}, True
        info = {"exchange_id": exchange, "outside": (ai["host"] or None) if outside else None, "model": ai["model"] if outside else config.DEFAULT_MODEL,
                "seconds": round((tel.get("client_elapsed_ms") or 0) / 1000, 1), "project": project, "coding": coding, "older": older, "at": now(), "window": self.window,
                "prompt_tokens": total, "counted": bool(tel.get("prompt_eval_count")), "used": used,
                "reply_room": api.REPLY_LIMIT if outside and ai["host"] else config.MODEL_NUM_PREDICT, "reply_tokens": tel.get("eval_count"), "read_s": ns("prompt_eval_duration_ns"),
                "load_s": round(ns("load_duration_ns") + self.looked_s, 1), "tokens_per_second": tel.get("tokens_per_second"), "done_reason": tel.get("done_reason")}
        info |= self._rules_note(project, exchange, messages)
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
