"""Context Gate page, connection to an outside AI.

Takes the place of the gate's send_chat and returns the same shape, so the gate works as before: it picks what to send, and
this file only carries it. The format is the OpenAI-style one (POST <address>/chat/completions), which many services accept.
The key goes to the address it was typed for and nowhere else: it is kept per address, never follows a redirect, never
travels unencrypted, and is taken out of every error text. Nothing falls back to another AI by itself."""
from __future__ import annotations

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SERVICES = {"openai": ("OpenAI", "https://api.openai.com/v1"),
            "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
            "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1"),
            "other": ("Another service", "")}
KEYS_FILE = Path.home() / ".config" / "context-gate" / "keys.json"
REPLY_LIMIT = 16384          # tokens, also the most one reply can cost. Higher than the local 6,144: here thinking counts too
TIMEOUT = 600
MAX_REPLY_BYTES = 20_000_000
LOCAL_NAMES = ("127.0.0.1", "localhost", "::1")
KEY_RE = re.compile(r"^[\x21-\x7e]{1,500}\Z")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}\Z")


class ApiError(Exception):
    """A problem with the service, in words for the user. Never holds the key."""


def clean_address(address: Any) -> str:
    a = address.strip().rstrip("/") if isinstance(address, str) else ""
    a = a.removesuffix("/chat/completions").rstrip("/")
    try:
        u = urlsplit(a)
        host, _ = u.hostname, u.port
    except ValueError:
        host = None
    if not host or not re.match(r"^[\x21-\x7e]+\Z", a) or len(a) > 500:
        raise ApiError("Type the service's address, for example https://api.example.com/v1.")
    if u.username is not None or u.password is not None or u.query or u.fragment:
        raise ApiError("The address can't hold a name, password or key. Type the key in its own box.")
    if u.scheme != "https" and not (u.scheme == "http" and host in LOCAL_NAMES):
        raise ApiError("The address must start with https://, so your key and messages are encrypted.")
    return a


def host_of(address: str) -> str:
    return urlsplit(address).netloc


def needs_key(address: str) -> bool:
    return urlsplit(address).hostname not in LOCAL_NAMES


class Keys:
    """One key per address, in a file only this user can read, outside the memory and outside this program's folder."""

    def __init__(self, path: Path = KEYS_FILE) -> None:
        self.path = Path(path)

    def _all(self) -> dict[str, str]:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, address: str) -> str | None:
        return self._all().get(address)

    def put(self, address: str, key: Any) -> None:
        if not isinstance(key, str) or not KEY_RE.match(key.strip()):
            raise ApiError("That key has spaces or characters a key can't have. Copy it again.")
        self._write(self._all() | {address: key.strip()})

    def remove(self, address: str) -> None:
        self._write({a: k for a, k in self._all().items() if a != address})

    def _write(self, keys: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(keys, f)
        os.replace(tmp, self.path)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class Api:
    def __init__(self, address: str, model: str, key: str | None) -> None:
        self.address, self.model, self.key, self.host = clean_address(address), model, key, host_of(address)
        self.limit_name = "max_completion_tokens"      # the current name; older services only know max_tokens

    def _safe(self, text: str) -> str:
        if self.key:
            text = text.replace(self.key, "[key]")
        return " ".join(text.split())[:300]

    def _call(self, path: str, body: dict | None, timeout: int) -> dict:
        head = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "python-client/1.0"}
        if self.key:
            head["Authorization"] = "Bearer " + self.key
        req = urllib.request.Request(self.address + path, None if body is None else json.dumps(body).encode("utf-8"), head)
        try:
            with _OPENER.open(req, timeout=timeout) as r:
                raw = r.read(MAX_REPLY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from None
        except TimeoutError:
            raise ApiError(f"{self.host} gave no answer in {timeout} seconds.") from None
        except (OSError, http.client.HTTPException) as exc:
            raise ApiError(f"Could not reach {self.host}: {self._safe(str(getattr(exc, 'reason', None) or exc))}") from None
        if len(raw) > MAX_REPLY_BYTES:
            raise ApiError(f"The answer from {self.host} was too large.")
        try:
            d = json.loads(raw)
            assert isinstance(d, dict)
        except (ValueError, AssertionError):
            raise ApiError(f"{self.host} answered, but not in the expected format. Is the address right?") from None
        return d

    def _http_error(self, exc: urllib.error.HTTPError) -> ApiError:
        try:
            raw = exc.read(100_000).decode("utf-8", "replace")
        except (OSError, http.client.HTTPException):
            raw = ""
        try:
            d = json.loads(raw)
            d = d[0] if isinstance(d, list) and d else d
            e = d.get("error", d)
            said = e.get("message") or "" if isinstance(e, dict) else str(e)
        except (ValueError, AttributeError):
            said = ""
        why = {401: "It did not accept the key." if self.key else "It needs a key.", 403: "It refused this key or request.", 404: "It does not know this model or address.",
               402: "The account has no credit left.", 413: "The message is too long for it.", 429: "Its limit was reached, or the account has no credit left."}.get(exc.code)
        if 300 <= exc.code < 400:
            why = "It pointed to another address. That was not followed, to keep your key safe."
        elif exc.code >= 500:
            why = "It has a problem on its side. Try again later."
        err = ApiError(f"{self.host}: {why or f'It refused the message (error {exc.code}).'}" + (f" It said: {self._safe(str(said))}" if said else ""))
        err.code, err.said = exc.code, str(said)
        return err

    def models(self) -> list[str]:
        """The names this service offers. Costs nothing."""
        d = self._call("/models", None, 30).get("data")
        if not isinstance(d, list):
            raise ApiError(f"{self.host} answered, but gave no list of models. You can still type the model's name.")
        return sorted({m["id"] for m in d if isinstance(m, dict) and isinstance(m.get("id"), str) and MODEL_RE.match(m["id"])})

    def send_chat(self, messages: list[dict[str, str]], model: Any = None, num_ctx: Any = None, **_: Any) -> dict[str, Any]:
        """Same call and same result as the gate's send_chat. Its model and num_ctx belong to the local model and are not used."""
        start = time.perf_counter()
        body = {"model": self.model, "messages": messages, "stream": False}
        try:
            d = self._call("/chat/completions", body | {self.limit_name: REPLY_LIMIT}, TIMEOUT)
        except ApiError as exc:
            if getattr(exc, "code", 0) not in (400, 422) or self.limit_name not in getattr(exc, "said", ""):
                raise
            self.limit_name = "max_tokens"
            d = self._call("/chat/completions", body | {self.limit_name: REPLY_LIMIT}, TIMEOUT)
        ms = round((time.perf_counter() - start) * 1000, 2)
        try:
            choice = d["choices"][0]
            text = choice["message"].get("content") or ""
            assert isinstance(text, str)
        except (KeyError, IndexError, TypeError, AttributeError, AssertionError):
            raise ApiError(f"{self.host} answered, but without a reply in the expected format.") from None
        use = d.get("usage") if isinstance(d.get("usage"), dict) else {}
        count = lambda k: use.get(k) if isinstance(use.get(k), int) else None  # noqa: E731
        reason = choice.get("finish_reason")
        if not text.strip():
            why = {"length": f"It used all {REPLY_LIMIT:,} tokens on thinking.", "content_filter": "It blocked the reply."}.get(reason, "")
            raise ApiError(f"{self.host} sent back no text. {why} It may still have charged for this message.".replace("  ", " "))
        cached = use.get("prompt_tokens_details")
        tel = {"client_elapsed_ms": ms, "total_duration_ns": None, "load_duration_ns": None, "prompt_eval_count": count("prompt_tokens"),
               "prompt_eval_cached_count": cached.get("cached_tokens") if isinstance(cached, dict) else None, "prompt_eval_duration_ns": None,
               "eval_count": count("completion_tokens"), "eval_duration_ns": None, "tokens_per_second": None, "done_reason": reason}
        return {"model": f"{self.host}/{self.model}", "assistant_content": text, "assistant_thinking": "", "telemetry": tel, "raw_response": d}
