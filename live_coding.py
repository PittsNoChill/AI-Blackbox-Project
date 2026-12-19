"""
Live coding mode: write C# with the local model through the gate. Also started by main.py --code --task <name>.
Ctrl-C or end of input at the apply question is a recorded rejection; Ctrl-C while the model is working cancels the turn.

One turn:
  1. Sync: every Core/*.cs file in the workspace whose text differs from its latest stored
     version is stored as a new code_file version, so hand edits reach the model.
  2. Gate: the prompt goes through the live gate.process_prompt unchanged (analysis, storage,
     memory selection, lifecycle logging, exchange log) under the installed profile.
  3. Code channel: just before the model call, the format system prompt is put first and the code
     channel (stage6_6_code_context_v4) goes in as a user message before the prompt. The call itself is the live send_chat (think false,
     num_ctx at least config.MODEL_WINDOW, num_predict 6,144).
  4. Stage: the reply's FILE and DELETE blocks are applied to a copy of the workspace. Only .cs
     files directly under Core/ are allowed; Core/Core.csproj is never written.
  5. Build and test in the copy: dotnet builds Core; the user's own tests in Tests/, if any, are
     built and run with NUnitLite. The model cannot write tests.
  6. Approve or reject. Only approved files reach the workspace and are stored as versions.
  7. The result, with the decision, is stored as an external tool_output record and becomes the
     next turn's build and test result.

The steps above name C#. The other languages take the same steps; what differs is in code_languages.py.

Nothing here edits a core module. gate.send_chat is swapped only for the duration of one model
call and restored in a finally block.

Usage:
  python3 live_coding.py --task inventory --db PATH  interactive session on a given database
  python3 live_coding.py --task inventory --live     the same on the live data/blackbox.db
  python3 live_coding.py --task shop --live --language python   a new project in another language
  python3 live_coding.py --list                      list workspaces
Session commands: /files, /diff, /build, /help, /quit. Anything else is a prompt.
"""
import argparse
import difflib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import code_languages as languages  # noqa: E402
import config  # noqa: E402
import gate  # noqa: E402
import stage6_6_experimental_code_context as codectx  # noqa: E402
import stage6_6_code_context_v4 as codectx4  # noqa: E402
import stage7_v5_followup as followup  # noqa: E402
from baseline import FACTS_HEADER  # noqa: E402
from blackbox import SQLiteBlackbox  # noqa: E402

LIVE_CODING_VERSION = "live_coding.v1.8"          # more languages, see code_languages.py
KIT = ROOT / "coding_workload"
WORKSPACES = ROOT / "workspaces"
CODING_LOG = config.LOGS_DIR / "live_coding.jsonl"
NUGET_CACHE = KIT / ".nuget_cache"
BUILD_TIMEOUT_SEC = 120
TEST_TIMEOUT_SEC = 60
MAX_ERROR_LINES = 15
MAX_FAILING_NAMES = 10
TOOL_SOURCE = "live_coding"

SYSTEM_PROMPT_TEMPLATE = """You are a C# developer working with the user on their project, over many turns.

The project:
- All code is plain C# 9 in namespace `{namespace}`, in `.cs` files under `Core/`.
- `Core/Core.csproj` targets .NET Standard 2.1 and is fixed. Do not change or send it.
- Implicit usings are off: write every `using` you need.

How to reply:
- For each file you create or change, write a line `### FILE: Core/<Name>.cs`, then the complete file in one fenced `csharp` block. Always send whole files, never diffs or fragments.
- To delete a file, write a line `### DELETE: Core/<Name>.cs`.
- You may only write or delete `.cs` files directly under `Core/`. Anything else is ignored.
- Send only the files that change this turn. Files you do not send stay as they are.
- If the user only asks a question, answer it without sending files.
- Keep any explanation short and put it after the files.

After each turn your files are built, the user's tests are run, and the user decides whether to apply your changes. The result is shown to you on the next turn.
"""

# ----------------------------------------------------------------------
# Reply parsing
# ----------------------------------------------------------------------

FILE_RE = re.compile(r"^#{2,4}[ \t]*FILE:[ \t]*`?([^`\s]+)`?[ \t]*$", re.M)
DELETE_RE = re.compile(r"^#{2,4}[ \t]*DELETE:[ \t]*`?([^`\s]+)`?[ \t]*$", re.M)
FENCE_RE = re.compile(r"```[A-Za-z#+]*[ \t]*\n(.*?)\n[ \t]*```", re.S)
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*\.cs$")
ERROR_RE = re.compile(r"((?:Core|Tests)[\\/][^\\/(\s]+\.cs)\((\d+),(\d+)\): error (\w+): (.*?)(?: \[[^\]]*\])?$")
TEST_COUNT_RE = re.compile(r"Test Count: (\d+), Passed: (\d+), Failed: (\d+)")
FAILED_NAME_RE = re.compile(r"^\s*\d+\) (?:Failed|Error) : (\S+)", re.M)
ROOT_NS_RE = re.compile(r"<RootNamespace>([^<]+)</RootNamespace>")


def normalize_path(raw: str, lang: languages.Language = languages.CSHARP) -> str | None:
    """'Core/X.cs', './Core/X.cs', 'Core\\X.cs' or 'X.cs' -> 'X.cs'. Anything else -> None."""
    path = raw.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if path.startswith("Core/"):
        path = path[len("Core/"):]
    allowed = NAME_RE.match(path) if lang is languages.CSHARP else any(path.endswith(e) and re.fullmatch(lang.stem, path[:-len(e)]) for e in lang.exts)
    if "/" in path or not allowed:
        return None
    return path


UNLABELLED_PATH_RE = re.compile(r"(?:^|[\s`*#:(])((?:\./)?(?:Core/)?(?:[\w.-]+/)*[A-Za-z_][\w.]*\.cs)[`*:)\s]*$")
WHOLE_FILE_RE = re.compile(r"^[ \t]*namespace[ \t]+[\w.]+", re.M)
PUBLIC_TYPE_RE = re.compile(r"^[ \t]*public\s+(?:(?:static|sealed|abstract|readonly|partial)\s+)*(?:class|struct|enum|interface|record)\s+(\w+)", re.M)


def label_other_files(reply: str, lang: languages.Language) -> str:
    """label_files for the other languages: only a block in that language, with nothing but the file's path on the line before it."""
    path = re.compile(r"^[\s#*`]*(?:FILE:\s*)?`?((?:\./)?(?:Core/)?[A-Za-z_][\w.-]*(?:" + "|".join(map(re.escape, lang.exts)) + r"))[`*:\s]*$", re.I)
    out, at = [], 0
    for block in re.finditer(r"```([A-Za-z0-9#+]*)[ \t]*\n(.*?)\n[ \t]*```", reply, re.S):
        before = reply[at:block.start()]
        m = path.match(before.rstrip().rsplit("\n", 1)[-1])
        if not m or block.group(1).lower() not in ("", lang.fence, *lang.tags):
            continue
        out += [before, "" if before.endswith("\n") else "\n", f"### FILE: {m.group(1)}\n"]
        at = block.start()
    return "".join(out) + reply[at:] if out else reply


def label_files(reply: str, prompt: str, lang: languages.Language = languages.CSHARP) -> str:
    """The reply with a `### FILE:` line in front of every whole file that came without one. Nothing else is changed.

    Only a reply with no FILE line at all, and only a block with a namespace in it, so an example or a piece of a file is never taken for a
    file. The path is the one written just before the block ("### Core/X.cs"), or else the one .cs file the user named that has the name of
    a public type in the block. A file sent twice gets two labels, and the last one counts, as with FILE lines."""
    if FILE_RE.search(reply) or DELETE_RE.search(reply) or "\n>>>>>>> REPLACE" in reply:
        return reply
    if lang is not languages.CSHARP:
        return label_other_files(reply, lang)
    named = {p.rsplit("/", 1)[-1]: p for p in re.findall(r"(?:[\w.-]+/)*[A-Za-z_][\w.]*\.cs\b", prompt)}
    out, at = [], 0
    for block in FENCE_RE.finditer(reply):
        if not WHOLE_FILE_RE.search(block.group(1)):
            continue
        before = reply[at:block.start()]
        line = before.rstrip().rsplit("\n", 1)[-1]
        m = UNLABELLED_PATH_RE.search(line)
        path = m.group(1) if m else next((named[t + ".cs"] for t in PUBLIC_TYPE_RE.findall(block.group(1)) if t + ".cs" in named), None)
        if not path:
            continue
        out += [before, "" if not before or before.endswith("\n") else "\n", f"### FILE: {path}\n"]
        at = block.start()
    return "".join(out) + reply[at:] if out else reply


def parse_reply(text: str, lang: languages.Language = languages.CSHARP) -> dict[str, Any]:
    files: dict[str, str] = {}
    deletes: list[str] = []
    ignored: list[str] = []
    unfinished: list[str] = []
    heads = list(FILE_RE.finditer(text))
    for i, head in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        fence = FENCE_RE.search(text, head.end(), end)
        name = normalize_path(head.group(1), lang)
        if name is None:
            ignored.append(head.group(1))
            continue
        if fence is None:                               # a good path, but the file was cut off or sent without a block
            unfinished.append(name)
            continue
        files[name] = fence.group(1) + "\n"
    for match in DELETE_RE.finditer(text):
        name = normalize_path(match.group(1), lang)
        if name is None:
            ignored.append(match.group(1))
        elif name not in files and name not in deletes:
            deletes.append(name)
    return {"files": files, "deletes": deletes, "ignored": ignored, "unfinished": [n for n in unfinished if n not in files]}


# ----------------------------------------------------------------------
# Workspace and dotnet
# ----------------------------------------------------------------------

def detect_tfm() -> str:
    out = subprocess.run(["dotnet", "--list-sdks"], capture_output=True, text=True, timeout=120).stdout
    lines = [line for line in out.splitlines() if line.strip() and line.strip()[0].isdigit()]
    if not lines:
        raise RuntimeError("No .NET SDK found: 'dotnet --list-sdks' printed no versions.")
    return "net" + lines[-1].split(".")[0].strip() + ".0"


def safe_task_dir(task_id: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", task_id).strip("._")
    if not name:
        raise ValueError(f"Task name {task_id!r} has no usable characters.")
    return name


def shares_folder_with(db_path: Path, task_id: str) -> str | None:
    """Another task whose stored code belongs to the folder this task would use ("my app" and "my_app"), or None."""
    suffix = codectx.files_task_id("")
    con = sqlite3.connect(db_path)
    try:
        tasks = [t[:-len(suffix)] for (t,) in con.execute("SELECT DISTINCT task_id FROM context_records") if t.endswith(suffix)]
    finally:
        con.close()
    mine = safe_task_dir(task_id)
    for t in sorted(tasks):
        try:
            if t != task_id and safe_task_dir(t) == mine:
                return t
        except ValueError:                              # a task that only ever ran with --workspace
            continue
    return None


def create_workspace(path: Path) -> None:
    """A new workspace from the template: Core/Core.csproj and Tests/."""
    if path.exists():
        raise FileExistsError(path)
    shutil.copytree(KIT / "template", path)


def base_coding_messages(system_prompt: str, messages: list[dict[str, str]], db_path: Path, task_id: str,
                         prompt: str, last_feedback: str, last_written: list[str]) -> tuple[list[dict[str, str]], int, dict[str, Any]]:
    """The messages for a coding turn: the format system prompt first, the gate's messages, and code channel v4
    just before the prompt. num_ctx is raised (to at most the model window) while the code budget would be under 3,000
    tokens."""
    base = [{"role": "system", "content": system_prompt}] + list(messages)
    num_ctx = codectx4.coding_num_ctx(config.MODEL_NUM_CTX, base,
                                      codectx4.relevant_file_count(db_path, task_id, prompt, last_feedback, last_written))
    budget = codectx4.code_budget(num_ctx, base)
    memory = "\n".join(m["content"].partition(FACTS_HEADER)[0] for m in messages[:-1] if m.get("role") == "system")     # facts about the language name no file
    channel = codectx4.build_code_channel(db_path, task_id, prompt, last_feedback, last_written, budget,
                                          query_extra=memory)
    return codectx4.inject_code_channel(base, channel["text"]), num_ctx, channel


def build_coding_messages(system_prompt: str, messages: list[dict[str, str]], db_path: Path, task_id: str,
                          prompt: str, last_feedback: str, last_written: list[str]) -> tuple[list[dict[str, str]], int, dict[str, Any]]:
    """base_coding_messages, plus the last attempt when the user rejected it (gate profile stage7_v5 and later)."""
    final, num_ctx, channel = base_coding_messages(system_prompt, messages, db_path, task_id, prompt, last_feedback, last_written)
    if gate.GATE_PROFILE in ("stage7_v5", "stage7_v6", "stage7_v7", "stage7_v8"):
        return followup.with_last_attempt(final, num_ctx, channel, db_path, task_id, last_feedback)
    return final, num_ctx, channel


def workspace_namespace(path: Path) -> str:
    match = ROOT_NS_RE.search((path / "Core" / "Core.csproj").read_text(encoding="utf-8"))
    return match.group(1).strip() if match else "Project.Core"


def core_files(root: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for e in languages.of_workspace(root).exts for p in sorted((root / "Core").glob("*" + e))}


def user_test_files(root: Path) -> list[Path]:
    return [p for p in sorted((root / "Tests").glob("*.cs")) if p.name != "Program.cs"]


class Builder:
    """Builds Core and runs the user's tests in a given folder. The first build downloads the packages from nuget.org."""

    def __init__(self, tfm: str) -> None:
        self.tfm = tfm
        self.env = dict(os.environ)
        self.env.update({
            "DOTNET_CLI_TELEMETRY_OPTOUT": "1",
            "DOTNET_NOLOGO": "1",
            "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
            "NUGET_PACKAGES": str(NUGET_CACHE),
        })

    def _run(self, root: Path, args: list[str], timeout: int) -> tuple[bool, str]:
        try:
            proc = subprocess.run(args, cwd=root, env=self.env, capture_output=True, text=True, timeout=timeout)
            return proc.returncode == 0, proc.stdout + proc.stderr
        except subprocess.TimeoutExpired:
            return False, f"error TIMEOUT: timed out after {timeout} seconds"

    @staticmethod
    def _errors(root: Path, output: str) -> list[str]:
        found: list[str] = []
        for line in output.splitlines():
            line = line.strip()
            match = ERROR_RE.search(line)
            if match:
                text = (f"{match.group(1).replace(chr(92), '/')}({match.group(2)},{match.group(3)}): "
                        f"error {match.group(4)}: {match.group(5)}")
            elif "error" in line.lower() and (": error " in line or line.startswith("error")):
                text = re.sub(r"\s*\[[^\]]*\]$", "", line).replace(str(root) + "/", "")
            else:
                continue
            if text not in found:
                found.append(text)
        return found

    def build_core(self, root: Path) -> dict[str, Any]:
        t0 = time.perf_counter()
        ok, out = self._run(root, ["dotnet", "build", "Core/Core.csproj", "-nologo", "-v", "q"], BUILD_TIMEOUT_SEC)
        errors = self._errors(root, out)
        if not ok and not errors:
            errors = [out.strip()[-500:] or "build failed with no output"]
        return {"ok": ok, "errors": errors, "seconds": round(time.perf_counter() - t0, 1)}

    def run_tests(self, root: Path) -> dict[str, Any] | None:
        if not user_test_files(root):
            return None
        t0 = time.perf_counter()
        ok, out = self._run(root, ["dotnet", "build", "Tests/Tests.csproj", "-nologo", "-v", "q",
                                   f"-p:TestTfm={self.tfm}"], BUILD_TIMEOUT_SEC)
        if not ok:
            return {"built": False, "total": 0, "passed": 0, "failed": 0, "failing": [],
                    "errors": self._errors(root, out) or [out.strip()[-500:]],
                    "seconds": round(time.perf_counter() - t0, 1)}
        asm = re.search(r"<AssemblyName>([^<]+)</AssemblyName>", (root / "Tests" / "Tests.csproj").read_text(encoding="utf-8"))
        dll = f"Tests/bin/Debug/{self.tfm}/{asm.group(1) if asm else 'Project.Tests'}.dll"
        _, out = self._run(root, ["dotnet", dll, "--noheader", "--noresult"], TEST_TIMEOUT_SEC)
        counts = TEST_COUNT_RE.search(out)
        if counts is None:
            return {"built": True, "total": 0, "passed": 0, "failed": 0, "failing": [],
                    "errors": [out.strip()[-500:] or "test run produced no summary"],
                    "seconds": round(time.perf_counter() - t0, 1)}
        return {"built": True, "total": int(counts.group(1)), "passed": int(counts.group(2)),
                "failed": int(counts.group(3)), "failing": FAILED_NAME_RE.findall(out), "errors": [],
                "seconds": round(time.perf_counter() - t0, 1)}


# ----------------------------------------------------------------------
# Feedback text: what the model sees as the last build and test result
# ----------------------------------------------------------------------

def feedback_text(turn: int, parsed: dict[str, Any], build: dict[str, Any], tests: dict[str, Any] | None,
                  decision: str, lang: languages.Language = languages.CSHARP) -> str:
    cs = lang is languages.CSHARP
    lines = [f"[Tool output after turn {turn}]"]
    if parsed["files"]:
        lines.append("Files sent: " + ", ".join("Core/" + n for n in sorted(parsed["files"])) + ".")
    if parsed["deletes"]:
        lines.append("Files to delete: " + ", ".join("Core/" + n for n in parsed["deletes"]) + ".")
    if parsed["ignored"]:
        lines.append(f"Ignored (only {' and '.join(lang.exts)} files directly under Core/ are allowed): " + ", ".join(parsed["ignored"]) + ".")
    if parsed.get("unfinished"):
        lines.append("Not used, because the reply held no complete code block for it: "
                     + ", ".join("Core/" + n for n in parsed["unfinished"]) + ".")
    if not parsed["files"] and not parsed["deletes"]:
        lines.append("No files were found in the reply, so nothing changed.")
        return "\n".join(lines)
    if build["ok"]:
        lines.append("Build: succeeded." if cs else f"Check: {build['label']}" if build.get("checked") else "Check: not done on this computer.")
    else:
        errors = build["errors"]
        lines.append(f"{'Build' if cs else 'Check'}: failed with {len(errors)} error(s):")
        lines.extend(errors[:MAX_ERROR_LINES])
        if len(errors) > MAX_ERROR_LINES:
            lines.append(f"... and {len(errors) - MAX_ERROR_LINES} more.")
    if tests is not None:
        if not tests["built"]:
            lines.append("User tests: the tests did not build against your code:")
            lines.extend(tests["errors"][:5])
        else:
            lines.append(f"User tests: {tests['passed']} of {tests['total']} passed.")
            if tests["failing"]:
                lines.append("Failing: " + ", ".join(n.split(".", 1)[-1] if cs else n for n in tests["failing"][:MAX_FAILING_NAMES]) + ".")
            if tests["errors"]:
                lines.extend(tests["errors"][:3])
    if decision == "applied":
        lines.append("Applied: the user approved these changes; they are now the current files.")
    else:
        lines.append("Not applied: the user rejected these changes; the files are as they were before this turn.")
    return "\n".join(lines)


def file_diff(before: dict[str, str], parsed: dict[str, Any]) -> str:
    out: list[str] = []
    for name in sorted(parsed["files"]):
        old = before.get(name, "")
        out.extend(difflib.unified_diff(old.splitlines(keepends=True), parsed["files"][name].splitlines(keepends=True),
                                        fromfile=f"a/Core/{name}" if name in before else "/dev/null",
                                        tofile=f"b/Core/{name}"))
    for name in parsed["deletes"]:
        out.extend(difflib.unified_diff(before.get(name, "").splitlines(keepends=True), [],
                                        fromfile=f"a/Core/{name}", tofile="/dev/null"))
    return "".join(line if line.endswith("\n") else line + "\n" for line in out)


# ----------------------------------------------------------------------
# The session
# ----------------------------------------------------------------------

class FilesChanged(Exception):
    """Files in the workspace changed between the reply and the user's yes. Nothing was written."""

    def __init__(self, names: list[str]) -> None:
        self.names = names
        super().__init__("Changed since this reply: " + ", ".join("Core/" + n for n in names) + ". Nothing was written, and your "
                         "version is stored. The changes shown are now against your version.")


class CodingSession:
    def __init__(self, task_id: str, db_path: Path | None = None, workspace: Path | None = None,
                 log_file: Path = CODING_LOG, exchange_log: Path = config.EXCHANGE_LOG_FILE,
                 tfm: str | None = None, create: bool = True, language: str | None = None) -> None:
        self.task_id = task_id
        self.db_path = Path(db_path) if db_path else config.BLACKBOX_DB_FILE
        self.store = SQLiteBlackbox(db_path=self.db_path)
        other = None if workspace else shares_folder_with(self.db_path, task_id)
        if other:
            raise ValueError(f"The code of task {other!r} is already kept in the folder this name would use. Pick another task name.")
        self.workspace = Path(workspace) if workspace else WORKSPACES / safe_task_dir(task_id)
        if not self.workspace.exists():
            if not create:
                raise FileNotFoundError(self.workspace)
            if language in (None, languages.CSHARP.id):
                create_workspace(self.workspace)
            else:
                languages.create_workspace(self.workspace, languages.get(language))
        self.lang = languages.of_workspace(self.workspace)
        if language and language != self.lang.id:
            raise ValueError(f"This project is already in {self.lang.name}. Use another project for {languages.get(language).name}.")
        self.log_file = log_file
        self.exchange_log = exchange_log
        if self.lang is languages.CSHARP:
            self.builder = Builder(tfm or detect_tfm())
            self.system_prompt = SYSTEM_PROMPT_TEMPLATE.format(namespace=workspace_namespace(self.workspace))
        else:
            self.builder = languages.Checker(self.lang)
            self.system_prompt = languages.system_prompt(self.lang)
        self.turn = self._turns_so_far()
        self.last_feedback, self.last_written = self._last_result()

    # -- state carried between sessions --------------------------------
    def _tool_records(self) -> list[dict[str, Any]]:
        recs = [r for r in self.store.get_all_records()
                if r["task_id"] == self.task_id and r.get("source") == TOOL_SOURCE and r["info_type"] == "tool_output"]
        return sorted(recs, key=lambda r: r["created_at_utc"])

    def _turns_so_far(self) -> int:
        return len(self._tool_records())

    def _last_result(self) -> tuple[str, list[str]]:
        recs = self._tool_records()
        if not recs:
            return "", []
        text = recs[-1]["original_content"]
        written: list[str] = []
        if "\nApplied:" in text:
            m = re.search(r"^Files sent: (.*)\.$", text, re.M)
            if m:
                written = [p.strip().removeprefix("Core/") for p in m.group(1).split(",")]
        return text, written

    # -- step 1: sync hand edits ---------------------------------------
    def sync_workspace(self, exchange_id: str = "workspace_sync") -> list[str]:
        current = {name: rec for name, rec in codectx._current_file_records(self.store, self.task_id).items()}
        on_disk = core_files(self.workspace)
        changed = {n: t for n, t in on_disk.items()
                   if n not in current or current[n]["info_type"] != "code_file" or current[n]["original_content"] != t}
        gone = [n for n, rec in current.items() if rec["info_type"] == "code_file" and n not in on_disk]
        if not changed and not gone:
            return []
        stored = codectx.store_file_versions(self.db_path, self.task_id, exchange_id,
                                             {"files": changed, "deletes": gone})
        # Hand edits are the user's: mark the new versions as user-origin, confirmed.
        con = sqlite3.connect(self.db_path)
        try:
            for name in list(changed) + gone:
                con.execute("UPDATE context_records SET origin='user', epistemic_status='confirmed' "
                            "WHERE task_id=? AND source=? AND exchange_id=? AND is_superseded=0",
                            (codectx.files_task_id(self.task_id), codectx.FILE_SOURCE_PREFIX + name, exchange_id))
            con.commit()
        finally:
            con.close()
        return stored

    # -- steps 2-5: one model turn, staged ------------------------------
    def run_turn(self, prompt: str) -> dict[str, Any]:
        self.turn += 1
        n = self.turn
        synced = self.sync_workspace()
        before = core_files(self.workspace)             # ahead of the reply, so an edit made meanwhile is noticed too
        sent: dict[str, Any] = {}
        real_send = gate.send_chat

        def coding_send(messages, model=config.DEFAULT_MODEL, **kw):
            final, num_ctx, channel = build_coding_messages(self.system_prompt, messages, self.db_path, self.task_id,
                                                            prompt, self.last_feedback, self.last_written)
            sent["messages"] = final
            sent["num_ctx"] = num_ctx
            sent["code_channel"] = {k: v for k, v in channel.items() if k != "text"}
            res = real_send(final, model=model, num_ctx=num_ctx, **kw)
            return dict(res, assistant_content=label_files(res["assistant_content"], prompt, self.lang))

        gate.send_chat = coding_send
        try:
            result = gate.process_prompt(prompt, task_id=self.task_id, blackbox=self.store, log_file=self.exchange_log)
        finally:
            gate.send_chat = real_send

        reply = result["assistant_content"]
        parsed = parse_reply(reply, self.lang)
        parsed["deletes"] = [d for d in parsed["deletes"] if d in before]
        staged = {"turn": n, "prompt": prompt, "exchange_id": result["exchange_id"], "reply": reply,
                  "parsed": parsed, "before": before, "synced": synced, "sent": sent, "gate_meta": result.get("gate_meta"),
                  "telemetry": result.get("telemetry"), "build": None, "tests": None, "diff": ""}
        if not parsed["files"] and not parsed["deletes"]:
            return staged
        staged["diff"] = file_diff(before, parsed)
        stage_dir = Path(tempfile.mkdtemp(prefix="live_coding_stage_"))
        try:
            root = stage_dir / "ws"
            shutil.copytree(self.workspace, root, ignore=shutil.ignore_patterns("bin", "obj", "out", "node_modules"))
            for name, code in parsed["files"].items():
                (root / "Core" / name).write_text(code, encoding="utf-8")
            for name in parsed["deletes"]:
                (root / "Core" / name).unlink(missing_ok=True)
            staged["build"] = self.builder.build_core(root)
            staged["tests"] = self.builder.run_tests(root) if staged["build"]["ok"] else None
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
        return staged

    # -- steps 6-7: decide and record ----------------------------------
    def finish_turn(self, staged: dict[str, Any], approve: bool) -> dict[str, Any]:
        parsed = staged["parsed"]
        has_changes = bool(parsed["files"] or parsed["deletes"])
        decision = "applied" if (approve and has_changes) else ("rejected" if has_changes else "no_files")
        stored_versions: list[str] = []
        if decision == "applied":
            now = core_files(self.workspace)
            changed = sorted(n for n in [*parsed["files"], *parsed["deletes"]] if now.get(n) != staged["before"].get(n))
            if changed:
                staged["synced"] = staged["synced"] + self.sync_workspace()
                staged["before"], staged["diff"] = now, file_diff(now, parsed)
                raise FilesChanged(changed)
            core = self.workspace / "Core"
            for name, code in parsed["files"].items():
                (core / name).write_text(code, encoding="utf-8")
            for name in parsed["deletes"]:
                (core / name).unlink(missing_ok=True)
            stored_versions = codectx.store_file_versions(self.db_path, self.task_id, staged["exchange_id"], parsed)
        build = staged["build"] or {"ok": True, "errors": [], "seconds": 0}
        feedback = feedback_text(staged["turn"], parsed, build, staged["tests"], decision, self.lang)
        rec = self.store.store_record(
            exchange_id=staged["exchange_id"],
            original_content=feedback,
            source=TOOL_SOURCE,
            origin="external",
            info_type="tool_output",
            epistemic_status="confirmed",
            task_id=self.task_id,
            priority_score=0.6,
        )
        self.last_feedback = feedback
        self.last_written = sorted(parsed["files"]) if decision == "applied" else []
        entry = {
            "version": LIVE_CODING_VERSION,
            "code_context_version": codectx4.CODE_CONTEXT_V4_VERSION,
            "gate_profile": gate.GATE_PROFILE,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "task_id": self.task_id,
            "workspace": str(self.workspace),
            "turn": staged["turn"],
            "exchange_id": staged["exchange_id"],
            "prompt": staged["prompt"],
            "messages_sent": staged["sent"].get("messages"),
            "code_channel": staged["sent"].get("code_channel"),
            "reply": staged["reply"],
            "files": sorted(parsed["files"]),
            "deletes": parsed["deletes"],
            "ignored": parsed["ignored"],
            "unfinished": parsed["unfinished"],
            "synced_hand_edits": staged["synced"],
            "build": staged["build"],
            "tests": staged["tests"],
            "decision": decision,
            "stored_versions": stored_versions,
            "tool_output_record_id": rec["record_id"],
            "feedback": feedback,
            "telemetry": staged.get("telemetry"),
        }
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.log_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry


# ----------------------------------------------------------------------
# Interactive session
# ----------------------------------------------------------------------

def show_staged(staged: dict[str, Any], out: Callable[[str], None] = print) -> None:
    parsed = staged["parsed"]
    reply = staged["reply"]
    prose = FILE_RE.split(reply)[0].strip() if FILE_RE.search(reply) else reply.strip()
    tail = reply[FENCE_RE.search(reply).end():] if parsed["files"] and FENCE_RE.search(reply) else ""
    out("")
    out("--- Model reply (files shown as a diff below) ---" if parsed["files"] else "--- Model reply ---")
    out(prose if parsed["files"] else reply.strip())
    if parsed["files"] and tail.strip() and FENCE_RE.search(tail) is None:
        out(tail.strip())
    if parsed["ignored"]:
        out("Ignored paths: " + ", ".join(parsed["ignored"]))
    if parsed["unfinished"]:
        out("No complete code block, not used: " + ", ".join("Core/" + n for n in parsed["unfinished"]))
    if not parsed["files"] and not parsed["deletes"]:
        return
    out("")
    out("--- Proposed changes ---")
    for name in sorted(parsed["files"]):
        out(f"  write  Core/{name}")
    for name in parsed["deletes"]:
        out(f"  delete Core/{name}")
    build = staged["build"]
    out("Not checked: " + build.get("note", "no files") if not build.get("checked", True) else
        "Build: " + ("succeeded" if build["ok"] else f"FAILED ({len(build['errors'])} errors)") + f" in {build['seconds']} s")
    for line in build["errors"][:MAX_ERROR_LINES]:
        out("  " + line)
    tests = staged["tests"]
    if tests is None:
        out("Tests: " + ("none in Tests/" if build["ok"] else "not run (build failed)"))
    elif not tests["built"]:
        out("Tests: did not build")
        for line in tests["errors"][:5]:
            out("  " + line)
    else:
        out(f"Tests: {tests['passed']} of {tests['total']} passed" +
            (" | failing: " + ", ".join(tests["failing"][:MAX_FAILING_NAMES]) if tests["failing"] else ""))


def interactive(session: CodingSession) -> int:
    print(f"Live coding {LIVE_CODING_VERSION} | task {session.task_id} | workspace {session.workspace}")
    print(f"Database {session.db_path} | gate profile {gate.GATE_PROFILE} | turns so far {session.turn}")
    print("Type a request, or /files, /diff, /build, /help, /quit.")
    last_diff = ""
    while True:
        try:
            prompt = input("\ncode> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not prompt:
            continue
        if prompt in ("/quit", "/exit"):
            return 0
        if prompt == "/help":
            print(__doc__)
            continue
        if prompt == "/files":
            files = core_files(session.workspace)
            for name, text in files.items():
                print(f"  Core/{name}  {len(text.splitlines())} lines")
            if not files:
                print("  (no files in Core/ yet)")
            continue
        if prompt == "/diff":
            print(last_diff or "(no proposed changes yet)")
            continue
        if prompt == "/build":
            b = session.builder.build_core(session.workspace)
            print("Build: " + ("succeeded" if b["ok"] else "FAILED"), *b["errors"][:MAX_ERROR_LINES], sep="\n  ")
            t = session.builder.run_tests(session.workspace) if b["ok"] else None
            if t:
                print(f"Tests: {t['passed']} of {t['total']} passed", *t["failing"][:MAX_FAILING_NAMES], sep="\n  ")
            continue
        print("Thinking...", flush=True)
        try:
            staged = session.run_turn(prompt)
        except KeyboardInterrupt:  # cancelled before anything was staged
            print("\nCancelled; nothing was staged.")
            session.turn -= 1
            continue
        except Exception as exc:  # the model call failed; nothing was staged
            print(f"Error: {type(exc).__name__}: {exc}")
            session.turn -= 1
            continue
        last_diff = staged["diff"]
        show_staged(staged)
        entry = None
        while entry is None:
            approve = False
            if staged["parsed"]["files"] or staged["parsed"]["deletes"]:
                try:
                    while True:
                        ans = input("Apply these changes? [y]es / [n]o / [d]iff: ").strip().lower()
                        if ans in ("d", "diff"):
                            print(staged["diff"])
                            continue
                        approve = ans in ("y", "yes")
                        if approve and not staged["build"]["ok"]:
                            approve = input("The build FAILED. Apply anyway? [y/N]: ").strip().lower() in ("y", "yes")
                        break
                except (EOFError, KeyboardInterrupt):  # an interrupted answer is a recorded rejection
                    print("\nInterrupted: not applied.")
                    approve = False
            try:
                entry = session.finish_turn(staged, approve)
            except FilesChanged as exc:             # ask again, against the file as it is now
                print(exc)
                last_diff = staged["diff"]
        print({"applied": "Applied.", "rejected": "Not applied.", "no_files": "(No files in the reply.)"}[entry["decision"]])


def main() -> int:
    ap = argparse.ArgumentParser(description="Live coding mode v1: code with the local model through the live gate.")
    ap.add_argument("--language", choices=list(languages.BY_ID), help="Language of a new project (default: csharp). It can't be changed later.")
    ap.add_argument("--task", help="Task name; the workspace is workspaces/<task>/.")
    ap.add_argument("--db", type=Path, help="Database to use, e.g. a throwaway copy.")
    ap.add_argument("--live", action="store_true",
                    help="Use the live data/blackbox.db. Required when --db is not given, so the live "
                         "database is only written to on purpose.")
    ap.add_argument("--workspace", type=Path, help="Workspace folder (default: workspaces/<task>/).")
    ap.add_argument("--list", action="store_true", help="List workspaces and exit.")
    args = ap.parse_args()
    if args.list:
        for p in sorted(WORKSPACES.glob("*")) if WORKSPACES.exists() else []:
            print(f"{p.name}: {len(core_files(p))} files in Core/, {languages.of_workspace(p).name}")
        return 0
    if not args.task:
        ap.error("--task is required")
    if args.db is None and not args.live:
        ap.error("give --db PATH (e.g. a throwaway copy) or --live to write to the live data/blackbox.db")
    try:
        session = CodingSession(args.task, db_path=args.db, workspace=args.workspace, language=args.language)
    except ValueError as exc:
        ap.error(str(exc))
    return interactive(session)


if __name__ == "__main__":
    raise SystemExit(main())
