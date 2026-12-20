"""
The hold, HOLD_VERSION below. Part of gate v9.

The gate's own context, in RAM. Before v9 the gate read the whole memory from disk for every message. Now the entries stay in RAM between
messages, and only what changed on disk is read again.

The cap is on the gate's RAM allocation as a whole. So what is counted is what the system itself shows for the running gate (Task Manager, ps, top):
the program, the page, the entries it holds and the search tables it builds from them. config.GATE_HOLD_MB, 100 unless the page sets it.

 - While the gate is under its cap, every stored entry is held and is weighed for every message.
 - When the gate passes the cap, the weakest entries are let go until it is back at LOW_WATER of the cap: the ones sent to the AI least
   often first, and among those the oldest first. The search tables are dropped with them and built again for what is still held.
 - Let go means: no longer weighed. Nothing is deleted. The entry stays in the memory on disk, and it comes back when the cap is raised.
 - The project's code files and the facts a project started with are never let go. The user's rules are not in the hold at all.
 - A system may keep RAM that the gate gave back. Then the gate doesn't let go of more just because the number stays up (the wall): the
   freed room is inside the program and is filled again first.

Fixed rules, no model. The choosing itself is in selection.py.
"""
from __future__ import annotations

import gc
import os
import sys
import threading
import weakref
from typing import Any, Callable

import config

HOLD_VERSION = "stage7.v9_hold.v2"
DEFAULT_MB = 100
LOW_WATER = 0.9                     # after letting go, the gate is at 90% of its cap
MIN_MB, MAX_MB = 50, 4096           # the program and the page alone take about 36 MB
SLACK = 0.03                        # how far past the wall the gate may go before it lets go again, as a share of the cap
# For the count of one entry: what it takes besides its text. Measured: with 1,800 the count is what Python really uses.
ENTRY_BYTES = 1800
# Only for a system that doesn't say how much RAM the program takes: the program and page alone, and what an entry takes with its tables.
BASE_BYTES = 36 * 1024 * 1024       # measured on Linux
WORK_FACTOR = 6.0                   # measured there too: RAM per counted byte of an entry that is being weighed
KEPT_ALWAYS = ("code_file",)        # info types that are never let go
KEPT_SOURCES = ("baseline:",)       # the facts a project started with

_holds: "weakref.WeakKeyDictionary[Any, Hold]" = weakref.WeakKeyDictionary()     # one hold per open memory; it goes when the memory object goes
_lock = threading.Lock()
CLEARS: list[Callable[[], Any]] = []    # the search tables of the choosing step; dropped when entries are let go, built again when needed
_program = 0                            # the gate's RAM when the first memory was opened and nothing was held yet: the program and the page


def cap_bytes() -> int:
    mb = getattr(config, "GATE_HOLD_MB", DEFAULT_MB)
    return int(min(MAX_MB, max(MIN_MB, mb)) * 1024 * 1024)


def allocation() -> int | None:
    """The RAM this program takes now, as the system counts it. None when the system doesn't say."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/statm") as f:
                return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                    "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
            c = Counters()
            c.cb = ctypes.sizeof(c)
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.GetCurrentProcess.restype = wintypes.HANDLE
            get = getattr(k, "K32GetProcessMemoryInfo")
            get.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            get.restype = wintypes.BOOL
            return int(c.WorkingSetSize) if get(k.GetCurrentProcess(), ctypes.byref(c), c.cb) else None
        if sys.platform == "darwin":
            import resource
            return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)      # the highest so far; the wall below keeps that from letting go twice
    except Exception:  # noqa: BLE001  never a reason for a message to fail
        pass
    return None


def give_back() -> None:
    """Asks the system to take back RAM the program no longer uses."""
    gc.collect()
    try:
        if sys.platform.startswith("linux"):
            import ctypes
            ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:  # noqa: BLE001
        pass


def _program_bytes() -> int:
    """What the program and the page take without any entry. Read once, before the first memory is read; a later reading would count
    RAM that earlier entries left behind."""
    global _program
    if not _program:
        _program = allocation() or BASE_BYTES
    return _program


def size_of(rec: dict[str, Any]) -> int:
    """The count of one entry, in bytes: its texts as Python keeps them, plus a fixed part for the rest. Its search tables come on top."""
    return ENTRY_BYTES + sum(sys.getsizeof(v) for v in (rec.get("original_content"), rec.get("normalized_content"), rec.get("claims_json")) if isinstance(v, str))


class Hold:
    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}       # held, by id
        self.sizes: dict[str, int] = {}
        self.out: dict[str, int] = {}                      # let go: id -> its size, so the count stays known
        self.used = 0                                      # the count of the held entries
        self.rows = 0                                      # rows on disk at the last look
        self.last_row = 0
        self.last_change = ""
        self.let_go_now = 0                                # let go by the last look
        self.loads = 0                                     # times everything was read from disk
        self.cap_seen = 0
        self.base = 0                                      # the gate's RAM before this hold read anything: the program and the page
        self.now = 0                                       # the gate's RAM at the last look
        self.measured = True                               # False: the system doesn't say, the number is an estimate
        self.wall = 0                                      # the gate's RAM right after the last letting go, when the system kept it
        self._order: list[dict[str, Any]] | None = None

    # -- reading from disk -----------------------------------------------------------------------------------
    @staticmethod
    def _read(store: Any, where: str = "", args: tuple = ()) -> list[dict[str, Any]]:
        with store._connect() as conn:
            return [dict(r) for r in conn.execute(f"SELECT rowid AS _row, * FROM context_records {where} ORDER BY created_at_utc ASC, record_id ASC;", args).fetchall()]

    def _take(self, rows: list[dict[str, Any]]) -> None:
        for r in rows:
            self.last_row = max(self.last_row, r.pop("_row"))
            self.last_change = max(self.last_change, r.get("updated_at_utc") or "")
            rid = r["record_id"]
            if rid in self.out:                            # stays let go; only its bookkeeping is kept up to date
                continue
            self.used += size_of(r) - self.sizes.get(rid, 0)
            self.sizes[rid] = size_of(r)
            self.records[rid] = r
            self._order = None

    def _empty(self) -> None:
        self.records, self.sizes, self.used, self.last_row, self.last_change, self.out, self._order = {}, {}, 0, 0, "", {}, None

    def sync(self, store: Any) -> None:
        """Brings the hold up to date with the memory on disk, then keeps the gate under its cap."""
        with store._connect() as conn:
            rows = conn.execute("SELECT count(*) FROM context_records;").fetchone()[0]
        fresh = self._read(store, "WHERE rowid > ? OR updated_at_utc > ?", (self.last_row, self.last_change)) if self.loads else None
        known = len(self.records) + len(self.out)
        if fresh is None or rows != known + sum(r["record_id"] not in self.records and r["record_id"] not in self.out for r in fresh):
            self.base = _program_bytes()
            self._empty()                                  # first look, or something was taken away
            fresh = self._read(store)
            self.loads += 1
        self._take(fresh)
        self.rows = rows
        self._keep_under_cap(store)

    # -- the cap -----------------------------------------------------------------------------------------------
    @staticmethod
    def _stays(r: dict[str, Any]) -> bool:
        return r.get("info_type") in KEPT_ALWAYS or str(r.get("source") or "").startswith(KEPT_SOURCES)

    def _measure(self) -> int:
        real = allocation()
        self.measured = real is not None
        self.now = real if real is not None else BASE_BYTES + int(self.used * WORK_FACTOR)
        return self.now

    def _keep_under_cap(self, store: Any) -> None:
        cap = cap_bytes()
        self.let_go_now = 0
        if self.out and cap > self.cap_seen:               # the cap was raised: read everything again, and let go again only if it is still too much
            self._empty()
            self._take(self._read(store))
            self.loads += 1
            self.wall = 0
        self.cap_seen = cap
        now = self._measure()
        if now <= cap:
            self.wall = 0
            return
        if self.wall and now <= self.wall + int(cap * SLACK):
            return                                         # the system kept what was given back; that room is free inside the program
        goal = max(int(cap * LOW_WATER), self.wall - int(cap * (1 - LOW_WATER)) if self.wall else 0)
        base = min(self.base or BASE_BYTES, now)
        each = max(1.0, (now - base) / max(1, self.used))  # what a counted byte of an entry really takes here, its tables included
        need = now - goal
        # the weakest first: sent least often, then the oldest
        for r in sorted((r for r in self.records.values() if not self._stays(r)), key=lambda r: (int(r.get("access_count") or 0), r["created_at_utc"], r["record_id"])):
            if need <= 0:
                break
            rid = r["record_id"]
            self.out[rid] = self.sizes.pop(rid)
            self.used -= self.out[rid]
            need -= self.out[rid] * each
            del self.records[rid]
            self.let_go_now += 1
        self._order = None
        for clear in CLEARS:
            clear()
        give_back()
        after = self._measure()
        self.wall = after if after > cap else 0

    # -- for the choosing step and the page ---------------------------------------------------------------------
    def all_records(self, tasks: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        """The held entries, oldest first, as the memory gives them: all of them, or those of the given projects."""
        if self._order is None:
            self._order = sorted(self.records.values(), key=lambda r: (r["created_at_utc"], r["record_id"]))
        return [dict(r) for r in self._order if tasks is None or r["task_id"] in tasks]     # copies: the choosing step may change what it is given

    def state(self) -> dict[str, Any]:
        mb = lambda n: round(n / 1048576, 1)  # noqa: E731
        return {"version": HOLD_VERSION, "cap_mb": mb(cap_bytes()), "now_mb": mb(self.now), "measured": self.measured, "program_mb": mb(min(self.base, self.now)),
                "used_bytes": self.used, "entries_mb": round(self.used / 1048576, 2), "held": len(self.records), "let_go": len(self.out), "let_go_now": self.let_go_now,
                "on_disk": self.rows, "kept_by_system": bool(self.wall)}


def of(store: Any) -> Hold | None:
    """The hold that belongs to this memory. A test stand-in without a database has none; then the caller reads the memory as before."""
    if not hasattr(store, "_connect"):
        return None
    with _lock:
        try:
            h = _holds.get(store)
            if h is None:
                h = _holds[store] = Hold()
        except TypeError:                                   # a memory object that can't be followed
            return None
        h.sync(store)
        return h


def records(store: Any, tasks: tuple[str, ...] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """What the choosing step weighs, and the hold's state for the log."""
    h = of(store)
    if h is None:
        got = store.get_all_records()
        return (got if tasks is None else [r for r in got if r["task_id"] in tasks]), None
    with _lock:                                             # the page may ask at the same time
        return h.all_records(tasks), h.state()


def seen(store: Any) -> dict[str, Any] | None:
    """For the page: the hold as the last message left it, with the gate's RAM as it is now. Reads nothing from disk."""
    with _lock:
        try:
            h = _holds.get(store)
        except TypeError:
            return None
        if h is None:
            return None
        h._measure()
        return h.state()


def gate_now_mb() -> tuple[float, bool]:
    """For the page, before any message: the gate's RAM now, and whether the system gave the number."""
    real = allocation()
    return round((real if real is not None else BASE_BYTES) / 1048576, 1), real is not None
