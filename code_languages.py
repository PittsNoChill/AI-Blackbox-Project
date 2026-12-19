"""
The languages of Code, LANGUAGES_VERSION below. Everything that differs from one language to the next is in this file: which
files the AI may write, what it is told, how its files are checked, and how the user's tests run. C# keeps its own code in live_coding.py.

 - A project has one language. It is written in language.txt in the project's folder; a folder without that file is C#.
 - Files stay directly under Core/ and tests under Tests/, as with C#.
 - Every mistake is reported in the form C# has, "Core/cart.py(3,5): error SyntaxError: ...", so the rest of the gate reads one form.
 - When the tool a check needs isn't installed, the files are passed on as "not checked" and the user still decides.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LANGUAGES_VERSION = "code_languages.v1"
MARKER = "language.txt"
CHECK_TIMEOUT_SEC = 120
TEST_TIMEOUT_SEC = 60


@dataclass(frozen=True)
class Language:
    id: str
    name: str
    exts: tuple[str, ...]            # the files the AI may write; the first one is the usual one
    fence: str
    tags: tuple[str, ...]            # other names for the fence
    stem: str                        # what a file's name may look like
    facts: tuple[str, ...]           # its context files, in baseline/
    project: str = ""                # what the AI is told about the project
    checked: str = "built"           # what happens to its files
    passed: str = "It builds."       # what the page says when all is well
    extra: tuple[tuple[str, str], ...] = ()      # files a new project starts with


_TSCONFIG = json.dumps({"compilerOptions": {"target": "es2022", "module": "nodenext", "moduleResolution": "nodenext", "strict": True, "noEmit": True,
                                            "allowImportingTsExtensions": True, "skipLibCheck": True}, "include": ["Core"]}, indent=2) + "\n"
_PACKAGE = json.dumps({"private": True, "type": "module"}, indent=2) + "\n"

ALL = (
    Language("csharp", "C#", (".cs",), "csharp", ("cs", "c#"), r"[A-Za-z_][A-Za-z0-9_.]*", ("csharp",)),
    Language("cpp", "C++", (".cpp", ".h", ".hpp"), "cpp", ("c++", "cc", "c", "h", "hpp"), r"[A-Za-z_][A-Za-z0-9_.-]*", ("cpp",),
             "- All code is C++17, in `.cpp` and `.h` files under `Core/`, with the standard library only.\n"
             "- Headers start with `#pragma once`. Include the project's own files by name: `#include \"Cart.h\"`.\n"),
    Language("java", "Java", (".java",), "java", (), r"[A-Za-z_][A-Za-z0-9_]*", ("java",),
             "- All code is plain Java 17, in `.java` files under `Core/`, with the standard library only.\n"
             "- Every class is in the default package: write no `package` line. A public class has the name of its file.\n"),
    Language("javascript", "JavaScript", (".js", ".mjs"), "javascript", ("js", "mjs", "node"), r"[A-Za-z_][A-Za-z0-9_.-]*", ("javascript",),
             "- All code is modern JavaScript in ES modules, in `.js` files under `Core/`, without extra packages.\n"
             "- Files import each other with the full file name: `import { Cart } from './cart.js';`.\n",
             "checked for syntax errors", "No syntax errors.", (("package.json", _PACKAGE),)),
    Language("python", "Python", (".py",), "python", ("py", "python3"), r"[A-Za-z_][A-Za-z0-9_]*", ("python",),
             "- All code is Python 3, in `.py` files under `Core/`, with the standard library only.\n"
             "- Files import each other by name, without `Core`: `from cart import Cart`.\n",
             "checked for syntax errors", "No syntax errors."),
    Language("typescript", "TypeScript", (".ts", ".mts"), "typescript", ("ts", "mts"), r"[A-Za-z_][A-Za-z0-9_.-]*", ("typescript", "javascript"),
             "- All code is TypeScript in strict mode and ES modules, in `.ts` files under `Core/`, without extra packages.\n"
             "- Files import each other with the full file name: `import { Cart } from './cart.ts';`. Use `import type` for types.\n"
             "- Node.js runs the files as they are, so write no `enum`, no `namespace` and no `public` or `private` in constructor parameters.\n",
             "checked by the TypeScript compiler", "No type errors.", (("package.json", _PACKAGE), ("tsconfig.json", _TSCONFIG))),
)
BY_ID = {lang.id: lang for lang in ALL}
CSHARP = BY_ID["csharp"]
_BY_EXT = {e: lang for lang in ALL for e in lang.exts}
EXT_RE = "(?:" + "|".join(sorted((re.escape(e[1:]) for e in _BY_EXT), key=lambda e: (-len(e), e))) + ")"      # longest first

SYSTEM_PROMPT = """You are a {name} developer working with the user on their project, over many turns.

The project:
{project}
How to reply:
- For each file you create or change, write a line `### FILE: Core/<name>{ext}`, then the complete file in one fenced `{fence}` block. Always send whole files, never diffs or fragments.
- To delete a file, write a line `### DELETE: Core/<name>{ext}`.
- You may only write or delete {exts} files directly under `Core/`. Anything else is ignored.
- Send only the files that change this turn. Files you do not send stay as they are.
- If the user only asks a question, answer it without sending files.
- Keep any explanation short and put it after the files.

After each turn your files are {checked}, the user's tests are run, and the user decides whether to apply your changes. The result is shown to you on the next turn.
"""


def get(language: str) -> Language:
    if language not in BY_ID:
        raise ValueError(f"Unknown language {language!r}; use one of: " + ", ".join(BY_ID))
    return BY_ID[language]


def of_file(name: str) -> Language:
    """The language of a file, by its ending."""
    return _BY_EXT.get(Path(name).suffix, CSHARP)


def of_workspace(root: Path) -> Language:
    marker = Path(root) / MARKER
    return get(marker.read_text(encoding="utf-8").strip()) if marker.exists() else CSHARP


def endings(lang: Language) -> str:
    parts = [f"`{e}`" for e in lang.exts]
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def system_prompt(lang: Language) -> str:
    return SYSTEM_PROMPT.format(name=lang.name, project=lang.project, ext=lang.exts[0], fence=lang.fence, exts=endings(lang), checked=lang.checked)


def create_workspace(path: Path, lang: Language) -> None:
    """A new project folder for any language but C#."""
    if path.exists():
        raise FileExistsError(path)
    (path / "Core").mkdir(parents=True)
    (path / "Tests").mkdir()
    (path / MARKER).write_text(lang.id + "\n", encoding="utf-8")
    for name, text in lang.extra:
        (path / name).write_text(text, encoding="utf-8")


# ----------------------------------------------------------------------
# Checking the files and running the user's tests
# ----------------------------------------------------------------------

class NoTool(Exception):
    """What a check needs isn't installed. The text is shown to the user."""


_PY_CHECK = r"""
import json, sys, warnings
warnings.simplefilter("ignore")
out = []
for name in sys.argv[1:]:
    try:
        with open("Core/" + name, "rb") as f:
            compile(f.read(), name, "exec", dont_inherit=True)
    except SyntaxError as e:
        out.append([name, e.lineno or 1, e.offset or 1, type(e).__name__, e.msg])
    except ValueError as e:
        out.append([name, 1, 1, "ValueError", str(e)])
print(json.dumps(out))
"""

# unittest classes and plain test_ functions. A file without any test is an error, so it never counts as passed.
_PY_TESTS = r"""
import importlib.util, json, os, sys, unittest
root = os.getcwd()
sys.path[:0] = [os.path.join(root, "Core"), os.path.join(root, "Tests")]
sys.dont_write_bytecode = True
total, failing, errors = 0, [], []
for name in sys.argv[1:]:
    stem = name[:-3]
    try:
        spec = importlib.util.spec_from_file_location(stem, os.path.join(root, "Tests", name))
        module = importlib.util.module_from_spec(spec)
        sys.modules[stem] = module
        spec.loader.exec_module(module)
    except BaseException as e:
        errors.append(f"Tests/{name}: {type(e).__name__}: {e}")
        continue
    found = 0
    result = unittest.TestResult()
    suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    found += suite.countTestCases()
    suite.run(result)
    bad = {t.id().replace(stem + ".", "", 1) for t, _ in result.failures + result.errors} | {t.id() for t in result.unexpectedSuccesses}
    failing += [f"{stem}.{b}" for b in sorted(bad)]
    for key, f in list(vars(module).items()):
        if key.startswith("test") and callable(f) and not isinstance(f, type) and getattr(f, "__module__", "") == stem:
            found += 1
            try:
                f()
            except BaseException:
                failing.append(f"{stem}.{key}")
    total += found
    if not found:
        errors.append(f"Tests/{name}: no tests found")
print("\n@@RESULT@@" + json.dumps([total, failing, errors]))
"""

_HAS_MAIN_RE = re.compile(r"^[ \t]*(?:int|auto)\s+main\s*\(", re.M)


class Checker:
    """Checks the files of a project folder and runs the user's tests. Same two calls and same answers as live_coding.Builder."""

    def __init__(self, lang: Language) -> None:
        self.lang = lang

    # -- running programs
    @staticmethod
    def _tool(names: tuple[str, ...], missing: str) -> str:
        for n in names:
            found = shutil.which(n)
            if found:
                return found
        raise NoTool(missing)

    @staticmethod
    def _run(root: Path, args: list[str], timeout: int) -> tuple[int, str]:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", NO_COLOR="1", LC_ALL="C.UTF-8")
        try:
            p = subprocess.run(args, cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
            return p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired:
            return -1, f"timed out after {timeout} seconds"

    def _files(self, root: Path, folder: str = "Core") -> list[str]:
        return sorted(p.name for p in (root / folder).glob("*") if p.is_file() and p.suffix in self.lang.exts)

    def _tests(self, root: Path) -> list[str]:
        files = self._files(root, "Tests")
        if self.lang.id == "python":                     # helpers may sit next to the tests
            return [f for f in files if f.startswith("test") or f.endswith("_test.py")]
        if self.lang.id in ("javascript", "typescript"):
            named = [f for f in files if re.search(r"[._-](?:test|spec)\.\w+$|^test", f)]
            return named or files
        return [f for f in files if f.endswith((".cpp", ".java"))]

    # -- the check
    def build_core(self, root: Path) -> dict[str, Any]:
        t0 = time.perf_counter()
        root = Path(root)
        files = self._files(root)
        try:
            errors = getattr(self, "_check_" + self.lang.id)(root, files) if files else []
            out = {"ok": not errors, "errors": errors, "checked": bool(files), "label": self.lang.passed}
        except NoTool as exc:
            out = {"ok": True, "errors": [], "checked": False, "note": str(exc)}
        return dict(out, seconds=round(time.perf_counter() - t0, 1))

    def _check_python(self, root: Path, files: list[str]) -> list[str]:
        code, out = self._run(root, [sys.executable, "-I", "-c", _PY_CHECK, *files], CHECK_TIMEOUT_SEC)
        try:
            found = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return [f"error CHECK: {out.strip()[-300:] or code}"]
        return [f"Core/{n}({line},{col}): error {kind}: {msg}" for n, line, col, kind, msg in found]

    def _node(self) -> str:
        return self._tool(("node",), "Node.js isn't installed on this computer")

    def _check_javascript(self, root: Path, files: list[str]) -> list[str]:
        node, errors = self._node(), []
        for name in files:
            code, out = self._run(root, [node, "--check", f"Core/{name}"], CHECK_TIMEOUT_SEC)
            if code == 0:
                continue
            line = re.search(re.escape(name) + r":(\d+)", out)
            msg = re.search(r"^(\w*Error)(?: \[\w+\])?: (.*)$", out, re.M)
            mark = re.search(r"^( *)\^+\s*$", out, re.M)
            errors.append(f"Core/{name}({line.group(1) if line else 1},{len(mark.group(1)) + 1 if mark else 1}): error "
                          + (f"{msg.group(1)}: {msg.group(2)}" if msg else f"CHECK: {out.strip()[-200:]}"))
        return errors

    def _check_typescript(self, root: Path, files: list[str]) -> list[str]:
        tsc = self._tool(("tsc",), "the TypeScript compiler isn't installed on this computer (npm install -g typescript)")
        code, out = self._run(root, [tsc, "-p", "tsconfig.json", "--pretty", "false"], CHECK_TIMEOUT_SEC)
        errors = []
        for line in out.splitlines():
            m = re.match(r"(?:\./)?(Core[\\/][^(]+)\((\d+),(\d+)\): error (TS\d+): (.*)", line.strip())
            if m:
                errors.append(f"{m.group(1).replace(chr(92), '/')}({m.group(2)},{m.group(3)}): error {m.group(4)}: {m.group(5)}")
            elif re.match(r"error TS\d+: ", line):
                errors.append(line.strip())
        return errors or ([] if code == 0 else [f"error CHECK: {out.strip()[-300:]}"])

    def _javac(self, root: Path, sources: list[str]) -> list[str]:
        javac = self._tool(("javac",), "a Java development kit (JDK) isn't installed on this computer")
        code, out = self._run(root, [javac, "-J-Duser.language=en", "-encoding", "UTF-8", "-proc:none", "-nowarn", "-cp", "out", "-d", "out", *sources], CHECK_TIMEOUT_SEC)
        errors, lines = [], out.splitlines()
        for i, line in enumerate(lines):
            m = re.match(r"((?:Core|Tests)[\\/]\S+\.java):(\d+): error: (.*)", line)
            if m:
                mark = next((x.index("^") + 1 for x in lines[i + 1:i + 4] if x.strip() == "^"), 1)
                more = [x.strip() for x in lines[i + 1:i + 6] if re.match(r"\s+(?:symbol|location|required|found|reason):", x)][:2]
                errors.append(f"{m.group(1).replace(chr(92), '/')}({m.group(2)},{mark}): error javac: " + "; ".join([m.group(3), *more]))
        return errors or ([] if code == 0 else [f"error CHECK: {out.strip()[-300:]}"])

    def _check_java(self, root: Path, files: list[str]) -> list[str]:
        shutil.rmtree(root / "out", ignore_errors=True)   # what an earlier check made
        (root / "out").mkdir()
        return self._javac(root, [f"Core/{f}" for f in files])

    def _cxx(self) -> str:
        return self._tool(("g++", "clang++", "c++"), "a C++ compiler (g++ or clang++) isn't installed on this computer")

    @staticmethod
    def _cxx_errors(code: int, out: str) -> list[str]:
        errors = []
        for line in out.splitlines():
            m = re.match(r"(?:\./)?((?:Core|Tests)[\\/][^:]+):(\d+):(\d+): (?:fatal )?error: (.*)", line)
            if m:
                text = f"{m.group(1).replace(chr(92), '/')}({m.group(2)},{m.group(3)}): error c++: {m.group(4)}"
                if text not in errors:                   # a header's mistake comes back with every file that includes it
                    errors.append(text)
        return errors or ([] if code == 0 else [f"error CHECK: {out.strip()[-300:]}"])

    def _check_cpp(self, root: Path, files: list[str]) -> list[str]:
        cxx, errors = self._cxx(), []
        for name in files:
            code, out = self._run(root, [cxx, "-std=c++17", "-fsyntax-only", "-w", "-ICore", "-x", "c++", f"Core/{name}"], CHECK_TIMEOUT_SEC)
            errors += [e for e in self._cxx_errors(code, out) if e not in errors]
        return errors

    # -- the user's tests
    def run_tests(self, root: Path) -> dict[str, Any] | None:
        root = Path(root)
        tests = self._tests(root)
        if not tests:
            return None
        t0 = time.perf_counter()
        out: dict[str, Any] = {"built": True, "total": 0, "passed": 0, "failed": 0, "failing": [], "errors": []}
        try:
            getattr(self, "_test_" + self.lang.id)(root, tests, out)
        except NoTool as exc:
            return None if self.lang.id != "typescript" else dict(out, errors=[str(exc)], seconds=0)
        out["failed"] = len(out["failing"])
        out["passed"] = out["total"] - out["failed"]
        return dict(out, seconds=round(time.perf_counter() - t0, 1))

    def _test_python(self, root: Path, tests: list[str], out: dict[str, Any]) -> None:
        code, text = self._run(root, [sys.executable, "-I", "-c", _PY_TESTS, *tests], TEST_TIMEOUT_SEC)
        _, mark, last = text.partition("@@RESULT@@")
        if not mark:
            out["errors"] = [text.strip()[-300:] or f"the test run ended with code {code}"]
            return
        out["total"], out["failing"], out["errors"] = json.loads(last.splitlines()[0])

    def _each(self, root: Path, tests: list[str], out: dict[str, Any], command: Any) -> None:
        """Each test file is a small program: it passes when it ends without an error."""
        for name in tests:
            out["total"] += 1
            code, text = self._run(root, command(name), TEST_TIMEOUT_SEC)
            if code != 0:
                out["failing"].append(name)
                if code == -1:
                    out["errors"].append(f"Tests/{name}: {text}")

    def _test_javascript(self, root: Path, tests: list[str], out: dict[str, Any]) -> None:
        node = self._node()
        self._each(root, tests, out, lambda n: [node, f"Tests/{n}"])

    def _test_typescript(self, root: Path, tests: list[str], out: dict[str, Any]) -> None:
        node = self._tool(("node",), "The tests need Node.js 22.18 or newer, which isn't installed on this computer")
        _, version = self._run(root, [node, "--version"], 20)
        nums = [int(x) for x in re.findall(r"\d+", version)[:2]] or [0, 0]
        if nums < [22, 18] or [23, 0] <= nums < [23, 6]:
            raise NoTool(f"The tests need Node.js 22.18 or newer; this computer has {version.strip()}")
        self._each(root, tests, out, lambda n: [node, f"Tests/{n}"])

    def _test_java(self, root: Path, tests: list[str], out: dict[str, Any]) -> None:
        errors = self._javac(root, [f"Tests/{t}" for t in tests])
        if errors:
            out["built"], out["errors"] = False, errors
            return
        java = self._tool(("java",), "Java isn't installed on this computer")
        self._each(root, tests, out, lambda n: [java, "-ea", "-cp", "out", n[:-5]])

    def _test_cpp(self, root: Path, tests: list[str], out: dict[str, Any]) -> None:
        cxx = self._cxx()
        parts = [f"Core/{f}" for f in self._files(root) if f.endswith(".cpp")
                 and not _HAS_MAIN_RE.search((root / "Core" / f).read_text(encoding="utf-8", errors="replace"))]      # a test has its own main
        (root / "out").mkdir(exist_ok=True)
        for name in tests:
            code, text = self._run(root, [cxx, "-std=c++17", "-w", "-ICore", f"Tests/{name}", *parts, "-o", self._program(name)], CHECK_TIMEOUT_SEC)
            if code != 0:
                out["built"] = False
                out["errors"] += self._cxx_errors(code, text)[:5]
        if out["built"]:
            self._each(root, tests, out, lambda n: self._start(root, n))

    @staticmethod
    def _program(test: str) -> str:
        return f"out/{Path(test).stem}.exe"

    def _start(self, root: Path, test: str) -> list[str]:
        return [str(root / self._program(test))]
