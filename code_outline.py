"""
Shortening large files in the languages other than C#, OUTLINE_VERSION below. For C# this is stage6_6_code_context_v4.split_units.

split_units cuts a file into pieces that are whole lines: 'open' (the head of a class or namespace), 'member' (a function, a field, an
import), 'close' and 'tail'. Joining the text of all pieces gives the file back exactly. render then shows every piece the rest of the
project can use by its declaration and the first line of its comment, and the pieces the turn most likely needs in full.

Python is read with Python's own parser. The other languages are read by their brackets, with comments and text blanked out first. A file
that can't be read stays one piece.
"""
from __future__ import annotations

import ast
import re
from typing import Any

OUTLINE_VERSION = "code_outline.v1"
DOC_LINE_MAX = 140
SHORT = 120            # a declaration up to this length is shown as it is
LONG = 220

IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
CONTAINER_RE = {
    "cpp": re.compile(r"^(?:[\w:]+\s+)*?(?:class|struct|union|namespace|extern)\b"),
    "java": re.compile(r"\b(?:class|interface|enum|record)\s+\w"),
    "javascript": re.compile(r"\bclass\b"),
    "typescript": re.compile(r"\b(?:class|interface|namespace)\b|^declare\s+(?:module|global)\b"),
}
CPP_ACCESS_RE = re.compile(r"^\s*(public|private|protected)(?:\s+\w+)?\s*:\s*$")
NOT_NAMES = set("if for while switch return catch new delete throw else do try sizeof alignas decltype noexcept function async static public private protected "
                "readonly abstract export default const let var class interface enum type namespace struct union typename template operator".split())


# ----------------------------------------------------------------------
# Blanking out comments and text
# ----------------------------------------------------------------------

def mask(code: str, lang: str, strings: bool = True) -> str:
    """The same length as code: comments, and with strings=True also the inside of texts, are spaces. Line breaks stay."""
    out = list(code)
    n = len(code)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    def quoted(i: int, quote: str) -> int:
        """The place just past a text that starts at i."""
        j = i + len(quote)
        while j < n:
            if code[j] == "\\":
                j += 2
            elif code.startswith(quote, j):
                return j + len(quote)
            elif code[j] == "\n" and len(quote) == 1 and quote != "`":
                return j
            elif quote == "`" and code.startswith("${", j):
                j = script(j + 2)
            else:
                j += 1
        return n

    def script(j: int) -> int:
        """Past the end of a ${...} in a template."""
        depth = 1
        while j < n:
            if code[j] in "\"'`":
                j = quoted(j, code[j])
                continue
            depth += {"{": 1, "}": -1}.get(code[j], 0)
            j += 1
            if not depth:
                return j
        return n

    i, last = 0, "\n"                    # last: the last character of code that isn't a space
    js = lang in ("javascript", "typescript")
    while i < n:
        c = code[i]
        if (lang == "python" and c == "#") or (lang != "python" and code.startswith("//", i)):
            j = code.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
            continue
        if lang != "python" and code.startswith("/*", i):
            j = code.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
            continue
        if c == "'" and lang == "cpp" and last.isalnum() and code[i + 1:i + 2].isalnum():       # 1'000'000
            i += 1
            continue
        if lang == "cpp" and c == '"' and last == "R" and (m := re.match(r'"([^()\\\s]{0,16})\(', code[i:i + 20])):
            end = code.find(")" + m.group(1) + '"', i)
            j = n if end < 0 else end + len(m.group(1)) + 2
            if strings:
                blank(i + 1, j - 1)
            i, last = j, '"'
            continue
        if c in "\"'" or (c == "`" and js):
            quote = c * 3 if (lang == "python" or (lang == "java" and c == '"')) and code.startswith(c * 3, i) else c
            j = quoted(i, quote)
            if strings:
                blank(i + len(quote), max(i + len(quote), j - len(quote)))
            i, last = j, c
            continue
        if c == "/" and js and (last in "(,=:[!&|?{};+-*%~^<>\n" or re.search(r"\b(?:return|typeof|case|in|of|delete|void|throw|new|do|else)\s*$", code[max(0, i - 12):i])):
            m = re.match(r"/(?![*/])(?:[^\\/\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/", code[i:i + 2000])
            if m:
                if strings:
                    blank(i + 1, i + m.end() - 1)
                i, last = i + m.end(), "/"
                continue
        if not c.isspace():
            last = c
        i += 1
    return "".join(out)


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------

def _flat(text: str) -> str:
    return re.sub(r"(?:\\\n|\s)+", " ", text).strip()


def _doc(text: str, lang: str) -> str:
    """The first sentence of the comment in front of a piece, as one short line."""
    lines = []
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            if lines:
                lines = lines if lang == "python" else []      # a note further up belongs to something else
            continue
        if lang == "python":
            if not s.startswith("#") or s.startswith("#!"):
                break
            lines.append(s.lstrip("#").strip())
        elif s.startswith(("//", "/*", "*")):
            lines.append(re.sub(r"^(?:/\*+|\*+/?|/{2,}!?)|\*+/$", "", s).strip())
        else:
            break
    words = _flat(re.sub(r"\{@\w+ ([^}]*)\}|</?\w+>", r"\1", " ".join(x for x in lines if not x.startswith("@"))))
    return _first_sentence(words)


def _first_sentence(text: str) -> str:
    cut = re.search(r"(?<=[.!?])\s", text)
    if cut and cut.start() >= 20:
        text = text[:cut.start()]
    return text if len(text) <= DOC_LINE_MAX else text[:DOC_LINE_MAX - 3].rstrip() + "..."


def _piece(kind: str, a: int, b: int, depth: int, **more: Any) -> dict[str, Any]:
    return dict({"kind": kind, "a": a, "b": b, "depth": depth, "name": "", "public": False, "doc": "", "head": "", "indent": "", "main": False}, **more)


# ----------------------------------------------------------------------
# Python
# ----------------------------------------------------------------------

def _python(code: str) -> list[dict[str, Any]]:
    lines = code.splitlines(keepends=True)
    plain = mask(code, "python", strings=False).splitlines()
    units: list[dict[str, Any]] = []

    def shown(name: str) -> bool:
        return not name.startswith("_") or (name.startswith("__") and name.endswith("__"))

    def head_of(node: Any, body: Any) -> str:
        """`def total(self) -> int:` on one line, with its decorators in front."""
        first = min([node.lineno] + [d.lineno for d in node.decorator_list])
        last = body.lineno - 1 if body.lineno > node.lineno else node.lineno
        if getattr(body, "decorator_list", None):
            last = min(last, min(d.lineno for d in body.decorator_list) - 1)
        text = _flat(" ".join(plain[node.lineno - 1:max(last, node.lineno)]))
        if body.lineno == node.lineno:                                     # def f(): return 1
            text = _flat(plain[node.lineno - 1][:len(lines[node.lineno - 1].encode()[:body.col_offset].decode(errors="ignore"))])
        return "".join(_flat(x) + "\n" for x in plain[first - 1:node.lineno - 1] if x.strip()) + text

    def describe(node: Any, start: int) -> dict[str, Any]:
        doc = _doc("".join(lines[start:node.lineno - 1]), "python")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            said = ast.get_docstring(node)
            head = head_of(node, node.body[0])
            if not isinstance(node, ast.ClassDef):
                head += " ..."
            if node.name == "__init__":                                    # the attributes are part of what others use
                names = []
                for x in ast.walk(node):
                    for t in (x.targets if isinstance(x, ast.Assign) else [x.target] if isinstance(x, ast.AnnAssign) else []):
                        for y in (t.elts if isinstance(t, ast.Tuple) else [t]):
                            if isinstance(y, ast.Attribute) and isinstance(y.value, ast.Name) and y.value.id == "self" and shown(y.attr) and y.attr not in names:
                                names.append(y.attr)
                if names:
                    head += "  # sets " + ", ".join(names)
            return {"name": node.name, "public": shown(node.name), "head": head, "doc": _first_sentence(_flat(said)) if said else doc, "main": True}
        text = _flat(" ".join(plain[node.lineno - 1:node.end_lineno]))
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return {"name": "", "public": True, "head": text if len(text) <= LONG else text[:LONG] + " ..."}
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            t = node.targets[0] if isinstance(node, ast.Assign) else node.target
            name = t.id if isinstance(t, ast.Name) else t.attr if isinstance(t, ast.Attribute) else ""
            return {"name": name, "public": bool(name) and shown(name), "head": text if len(text) <= SHORT or not name else f"{name} = ...", "doc": doc}
        return {"name": "main" if isinstance(node, ast.If) and "__name__" in text[:40] else ""}

    def walk(body: list[Any], start: int, end: int, depth: int) -> None:
        at = start                                                         # lines before this one are done; 0-based
        for node in body:
            if node.end_lineno <= at:                                      # a second statement on the same line
                continue
            first = max(at, min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])]) - 1)
            info = describe(node, at)
            indent = re.match(r"\s*", lines[first]).group(0).strip("\n")
            inner = node.body[1:] if isinstance(node, ast.ClassDef) and ast.get_docstring(node) is not None else getattr(node, "body", [])
            if isinstance(node, ast.ClassDef) and inner and inner[0].lineno > node.lineno:
                head_end = node.body[0].end_lineno if inner is not node.body else min([inner[0].lineno] + [d.lineno for d in getattr(inner[0], "decorator_list", [])]) - 1
                units.append(_piece("open", at, head_end, depth, indent=indent, **info))
                walk(inner, head_end, node.end_lineno, depth + 1)
                units.append(_piece("close", node.end_lineno, node.end_lineno, depth, indent=indent))
            else:
                units.append(_piece("member", at, node.end_lineno, depth, indent=indent, **info))
            at = node.end_lineno
        if at < end:
            units.append(_piece("tail", at, end, depth))

    walk(ast.parse(code).body, 0, len(lines), 0)
    return units


# ----------------------------------------------------------------------
# C++, Java, JavaScript and TypeScript
# ----------------------------------------------------------------------

def _pairs(m: str) -> dict[int, int]:
    """Where each opening bracket is closed."""
    out, open_ = {}, []
    for i, c in enumerate(m):
        if c in "({[":
            open_.append(i)
        elif c in ")}]" and open_:
            out[open_.pop()] = i
    return out


def _brackets(code: str, lang: str) -> list[dict[str, Any]]:
    js = lang in ("javascript", "typescript")
    m = mask(code, lang)
    plain = mask(code, lang, strings=False)
    ml = m.splitlines(keepends=True)
    starts = [0]
    for x in ml:
        starts.append(starts[-1] + len(x))
    net = [sum(x.count(c) for c in "({[") - sum(x.count(c) for c in ")}]") for x in ml]
    code_at = [bool(x.strip()) for x in ml]
    pairs = _pairs(m)
    exports = js and bool(re.search(r"^export\b", m, re.M))
    units: list[dict[str, Any]] = []

    def next_code(k: int, end: int) -> str:
        while k < end and not code_at[k]:
            k += 1
        return ml[k].strip() if k < end else ""

    def done(first: int, k: int, end: int) -> bool:
        """Is the statement that starts at line first complete at line k?"""
        here, ahead = ml[k].strip(), next_code(k + 1, end)
        if not here:
            return False
        if not js:
            if lang == "cpp":
                if here.startswith("#") or ml[first].lstrip().startswith("#"):
                    return not here.endswith("\\")
                if k == first and CPP_ACCESS_RE.match(here):
                    return True
            return here[-1] == ";" or (here[-1] == "}" and ahead[:1] not in (";", "=", ","))
        if all(x.lstrip().startswith("@") or not x.strip() for x in ml[first:k + 1]):         # a decorator
            return not ahead
        if here[-1] in ",=+-*&|?:<(.[" or here.endswith("=>"):
            return False
        return not re.match(r"[.?:,=|)*+{]|&&|(?:extends|implements)\b", ahead) or here[-1] == ";" or (here[-1] == "}" and ahead[:1] == "*")

    def walk(i: int, end: int, depth: int, inside: str, access: str) -> None:
        while i < end:
            first = i
            while first < end and not code_at[first]:
                first += 1
            if first == end:
                units.append(_piece("tail", i, end, depth))
                return
            k, level = first, 0
            while k < end:
                level += net[k]
                if level <= 0 and done(first, k, end):
                    break
                k += 1
            k = min(k, end - 1)
            a, b = starts[first], starts[k + 1]
            text = m[a:b]
            indent = re.match(r"[ \t]*", ml[first]).group(0)
            if lang == "cpp" and first == k and (am := CPP_ACCESS_RE.match(text)):
                access = am.group(1)
                units.append(_piece("member", i, k + 1, depth, indent=indent, label=True, head=_flat(text), public=access != "private"))
                i = k + 1
                continue
            brace = next((a + x for x in reversed(_top(text, "{")) if m[a + x + 1:code.find("\n", a + x)].strip() == ""), -1)
            head = m[a:brace] if brace >= 0 else ""
            bare = re.sub(r"<[^<>]*>", "", re.sub(r"<[^<>]*>", "", re.sub(r"@\w+(?:\([^()]*\))?", "", head)))
            bare = re.sub(r"\([^()]*\)", "", bare) if lang == "java" and "record" in bare else bare
            close = pairs.get(brace, -1)
            is_box = (brace >= 0 and CONTAINER_RE[lang].search(_flat(re.sub(r"\btemplate\b", "", bare))) and "(" not in bare and "=>" not in bare
                      and (lang != "cpp" or "=" not in bare) and close > brace and not m[brace + 1:code.find("\n", brace)].strip()
                      and code.count("\n", a, close) + first == k and not m[starts[k]:close].strip() and m.find("\n", brace) < close)
            if is_box:
                at = first + code.count("\n", a, brace)
                kind = re.search(r"\b(class|struct|union|namespace|extern|interface|enum|record)\b", bare)
                kind = kind.group(1) if kind else "class"
                info = _about(code, plain, m, a, brace, "", lang, js, exports, inside, access, depth)
                units.append(_piece("open", i, at + 1, depth, indent=indent, doc=_doc(code[starts[i]:a], lang),
                                    **dict(info, head=_flat(plain[a:brace]) + " {", main=True)))
                walk(at + 1, k, depth + 1, kind, "private" if kind == "class" else "public")
                units.append(_piece("close", k, k + 1, depth, indent=indent))
            else:
                units.append(_piece("member", i, k + 1, depth, indent=indent, doc=_doc(code[starts[i]:a], lang),
                                    **_about(code, plain, m, a, b, text, lang, js, exports, inside, access, depth, pairs)))
            i = k + 1

    walk(0, len(ml), 0, "", "public")
    return units


def _top(text: str, what: str) -> list[int]:
    """Where a character stands outside of every bracket."""
    out, depth = [], 0
    for i, c in enumerate(text):
        if c == what and depth == 0:
            out.append(i)
        if c in "({[":
            depth += 1
        elif c in ")}]":
            depth -= 1
    return out


def _about(code: str, plain: str, m: str, a: int, b: int, text: str, lang: str, js: bool, exports: bool, inside: str, access: str, depth: int,
           pairs: dict[int, int] | None = None) -> dict[str, Any]:
    """Name, declaration, and whether the rest of the project can use it."""
    text = text or m[a:b]
    flat = _flat(text)
    end = a + len(text.rstrip().rstrip(";,)").rstrip())
    body = next((a + x for x in reversed(_top(text, "{")) if pairs and pairs.get(a + x, -1) + 1 == end), -1) if pairs else -1
    whole = _flat(plain[a:b])
    front = _flat(m[a:body if body >= 0 else b])
    bring_in = bool(re.match(r"(?:import|using|package|module|requires)\b|#\s*(?:include|pragma|if|else|elif|endif|define|undef)|export\s*(?:\*|\{|type\s*\{)", flat))
    name, main = "", False
    if not bring_in:
        bare = re.sub(r"@\w+(?:\([^()]*\))?", "", front).strip()
        if js:
            for pattern in (r"\bfunction\b\s*\*?\s*(\w[\w$]*)", r"\b(?:class|interface|enum|namespace|type)\s+([A-Za-z_$][\w$]*)", r"^(?:export\s+|declare\s+)*(?:const|let|var)\s+([A-Za-z_$][\w$]*)"):
                if found := re.search(pattern, bare.split("=>")[0].split("=")[0] if "const" in pattern else bare.split("(")[0] if "class" in pattern else bare):
                    name = found.group(1)
                    break
            if not name and inside and (found := re.match(r"(?:(?:static|async|get|set|public|private|protected|readonly|abstract|override|declare|accessor)\s+)*\*?\s*(#?[A-Za-z_$][\w$]*)\s*[(<=:;?!]?", bare)):
                name = found.group(1)
            main = bool(re.search(r"\bfunction\b|=>|\b(?:class|interface|type|enum)\b", bare)) or (bool(inside) and "(" in bare)
        else:
            t = re.sub(r"<[^<>]*>", "", re.sub(r"<[^<>]*>", "", bare))
            t = re.sub(r"\b(?:alignas|decltype|noexcept|explicit|__attribute__|requires)\s*\([^()]*\)", "", t)
            if kind := re.search(r"\b(?:class|struct|union|enum(?:\s+(?:class|struct))?|interface|record|namespace)\s+(\w+)", t.split("(")[0]):
                name, main = kind.group(1), True
            elif found := re.search(r"(operator\s*\S{1,3}|~?[A-Za-z_]\w*)\s*\(", t.split("=")[0] if "operator" not in t else t):
                name, main = found.group(1), found.group(1) not in NOT_NAMES
            elif words := [w for w in IDENT_RE.findall(re.split(r"[=;{\[]", t)[0]) if w not in NOT_NAMES]:
                name = words[-1]
    words = set(IDENT_RE.findall(front.split("(")[0].split("=")[0]))
    if bring_in:
        public = True
    elif js:
        public = (not name.startswith("#") and "private" not in words) if inside else (bool(name) and (not exports or front.startswith("export") or front.startswith("declare")))
    elif lang == "java":
        public = "private" not in words
    else:
        public = access != "private" and "friend" not in words and bool(name)
    if js and re.match(r"(?:export\s+|declare\s+)*type\b", front) and len(whole) <= 2 * LONG:
        head = whole                                      # the type itself is what others need
    elif body >= 0 and main:
        head = whole if len(whole) <= SHORT and "\n" not in code[a:b].strip() else _flat(plain[a:body]) + " { ... }"
        if js and inside and name == "constructor":
            names = list(dict.fromkeys(re.findall(r"\bthis\.([A-Za-z_$][\w$]*)\s*=(?!=)", m[body:b])))
            head += ("  // sets " + ", ".join(names)) if names and "// sets" not in head else ""
    elif len(whole) <= (LONG if bring_in or main else SHORT):
        head = whole
    elif "=" in front and name:
        head = _flat(plain[a:a + text.index("=") + 1]) + " ...;"
    elif body >= 0:
        head = _flat(plain[a:body]) + " { ... }"
    else:
        head = whole[:LONG] + " ..."
    return {"name": name.lstrip("#") if name not in NOT_NAMES or name == "constructor" else "", "public": public, "head": head, "main": main or bring_in and lang == "cpp" and "define" in flat[:10]}


# ----------------------------------------------------------------------
# What the rest of the gate uses
# ----------------------------------------------------------------------

def split_units(code: str, lang: str) -> list[dict[str, Any]]:
    lines = code.splitlines(keepends=True)
    try:
        units = _python(code) if lang == "python" else _brackets(code, lang)
        if "".join("".join(lines[u["a"]:u["b"]]) for u in units) != code:
            raise ValueError("the pieces don't add up to the file")
    except (SyntaxError, ValueError, RecursionError, IndexError):
        units = [_piece("member", 0, len(lines), 0, public=True, main=True, head=_plain_outline(lines, lang))]
    masked = mask(code, lang).splitlines(keepends=True)
    at = 0
    for u in units:
        u["text"] = "".join(lines[u["a"]:u["b"]])
        u["masked"] = "".join(masked[u["a"]:u["b"]])
        u["start"], u["end"] = at, at + len(u["text"])
        at = u["end"]
    return units


def _plain_outline(lines: list[str], lang: str) -> str:
    """For a file that can't be read: the lines that look like declarations."""
    starts = (r"\s*(?:async\s+)?(?:def|class)\s" if lang == "python" else
              r"\s*(?:export|function|class|interface|type|public|struct|namespace|enum)\b|\w[\w:<>*& ]*\([^;]*\)\s*\{")
    found = [x.rstrip() for x in lines if re.match(starts, x)]
    return "\n".join(found[:200]) or "(this file could not be shortened)"


def render(units: list[dict[str, Any]], full: set[int], lang: str, with_docs: bool = True, only_main: bool = False) -> str:
    """The shortened file. full: the pieces to show whole. only_main leaves out imports and values, the smallest form."""
    note = "#" if lang == "python" else "//"
    out: list[str] = []
    left = [0]

    def lines(u: dict[str, Any], text: str) -> list[str]:
        return [u["indent"] + x for x in text.split("\n")]

    for k, u in enumerate(units):
        if u["kind"] == "open":
            if with_docs and u["doc"]:
                out.append(f"{u['indent']}{note} {u['doc']}")
            out += lines(u, u["head"])
            left.append(0)
        elif u["kind"] == "close":
            if left[-1]:
                out.append(f"{u['indent']}    {note} ... {left[-1]} more left out")
            if len(left) > 1:
                left.pop()
            if u["text"].strip():
                out.append(u["indent"] + u["masked"].strip())
        elif u["kind"] == "member":
            if k in full:
                out.append(u["text"].strip("\n").rstrip())
            elif u.get("label"):
                if u["public"]:
                    out.append(u["indent"] + u["head"])
            elif u["public"] and u["head"] and (u["main"] or not only_main):
                if with_docs and u["doc"]:
                    out.append(f"{u['indent']}{note} {u['doc']}")
                out += lines(u, u["head"])
            else:
                left[-1] += 1
    if left[0]:
        out.append(f"{note} ... {left[0]} more left out")
    return "\n".join(out) + "\n"


def outline(code: str, lang: str) -> str:
    return render(split_units(code, lang), set(), lang, with_docs=False, only_main=True)


def declared(code: str, lang: str) -> set[str]:
    """Classes and types, and functions and values whose names can't be mistaken for ordinary words ("tax_rate", "addItem", not "add")."""
    out = set()
    for u in split_units(code, lang):
        name = u["name"]
        if name and u["main"] and (re.match(r"[A-Z]\w*[a-z]", name) or "_" in name.strip("_") or re.search(r"[a-z][A-Z]", name)) and not name.startswith("__"):
            out.add(name)
    return out
