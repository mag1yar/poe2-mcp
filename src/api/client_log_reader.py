"""
Live PoE2 game-state reader — tails the client log (Client.txt).

The PoE2 client appends a structured, timestamped event stream to
`logs/Client.txt` while the game runs (verified via ProcMon: ~450 WriteFile
ops per session). This is a LOCAL data source — no API, no network — and the
only way to know the player's *current* character / zone without poe.ninja
(which is broken for patch 0.5 per CLAUDE.md CRITICAL #4).

Data flow:
    Client.txt (118MB+, append-only)
        -> _read_tail()        # seek to EOF, read last N bytes only (never the whole file)
        -> parse_line()        # regex each line into a typed event dict
        -> get_recent_events() # newest-first list of parsed events
        -> get_current_state() # current game session only (since LOG FILE OPENING)

Line format (after the timestamp/uptime/hash/level prefix):
    2026/06/04 10:51:25 77406656 3ef23347 [INFO Client 29396] : Name (Class) is now level 66
    2026/06/13 22:35:09 1836213359 3ef23347 [INFO Client 46448] : Name (Класс) достигает 93 уровня

System messages follow the client language (English and Russian are handled).
Party members' level-ups and deaths are logged in the same format as your own.
"""

from __future__ import annotations

import mmap
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Candidate install locations. Steam is the common case on this machine; the
# standalone client and a couple of alternate Steam library roots are included
# so the reader works on other users' boxes without configuration.
_DEFAULT_LOG_CANDIDATES = [
    r"C:\Program Files (x86)\Steam\steamapps\common\Path of Exile 2\logs\Client.txt",
    r"C:\Program Files\Steam\steamapps\common\Path of Exile 2\logs\Client.txt",
    r"C:\Program Files (x86)\Grinding Gear Games\Path of Exile 2\logs\Client.txt",
    r"C:\Program Files\Grinding Gear Games\Path of Exile 2\logs\Client.txt",
    r"D:\SteamLibrary\steamapps\common\Path of Exile 2\logs\Client.txt",
    r"E:\SteamLibrary\steamapps\common\Path of Exile 2\logs\Client.txt",
]

# The shared line prefix: date, uptime-ms counter, hex hash, [LEVEL Client PID].
# We capture the timestamp and the trailing message body for further matching.
_PREFIX_RE = re.compile(
    r"^(?P<ts>\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}) "
    r"\d+ [0-9a-fA-F]+ \[(?P<level>\w+) Client \d+\] (?P<body>.*)$"
)

# Message-body patterns, mapped to an event "kind". Order matters: the first
# match wins, so put the most specific patterns first.
_EVENT_PATTERNS = [
    # ": TomawarTheSeventh (Infernalist) is now level 66"
    # ": Ezeram (Тактик) достигает 93 уровня"
    (
        "level_up",
        re.compile(
            r"^: (?P<character>[^\s(]+) \((?P<klass>[^)]+)\) "
            r"(?:is now level|достигает) (?P<level>\d+)"
        ),
    ),
    # "[WARN Client 1] Character Ezeram has unknown build of path: None"
    ("character", re.compile(r"^Character (?P<character>\S+) has unknown build of path")),
    # Someone else entering/leaving your area -- used to ignore their level-ups.
    (
        "other_player",
        re.compile(
            r"^: (?P<who>\S+) (?:has (?:joined|left) the area|присоединил(?:ся|ась)|покинула? область)"
        ),
    ),
    # 'Generating level 62 area "P2_1" with seed 3720906296'
    (
        "area_change",
        re.compile(
            r'Generating level (?P<area_level>\d+) area "(?P<area_code>[^"]+)" with seed (?P<seed>\d+)'
        ),
    ),
    # "Connecting to instance server at 64.87.33.204:21360"
    ("instance_connect", re.compile(r"Connecting to instance server at (?P<server>[\d.]+:\d+)")),
    # ": TomawarTheSeventh has been slain."
    (
        "death",
        re.compile(r"^: (?P<character>[^\s(]+) (?:has been slain|был[а]? повержена?)\."),
    ),
    # ": AFK mode is now ON. ..." / ": AFK mode is now OFF."
    (
        "afk",
        re.compile(r'^: (?:AFK mode is now|Режим "отошёл") (?P<afk_state>ON|OFF|включён|выключен)'),
    ),
    # "@From blightblot: text"  /  "@To someone: text"
    ("whisper", re.compile(r"^@(?P<direction>From|To) (?P<who>[^:]+): (?P<text>.*)$")),
    # ": 7 Items identified"
    ("items_identified", re.compile(r"^: (?P<count>\d+) Items? identified")),
    ("items_identified", re.compile(r"^: Предметов опознано: (?P<count>\d+)")),
]

# Written by the client on every launch: the game-session boundary.
_SESSION_MARKER = b"***** LOG FILE OPENING *****"


class ClientLogReader:
    """Tail-and-parse reader for the PoE2 client log.

    Stateless w.r.t. file position: every call re-reads a bounded tail window,
    so it is safe to construct once and call repeatedly. It never loads the
    full multi-hundred-MB log into memory (only the current game session).
    """

    def __init__(
        self, log_path: Optional[str | Path] = None, default_tail_bytes: int = 1_048_576
    ) -> None:
        """
        Args:
            log_path: explicit path to Client.txt. If None, auto-discovers.
            default_tail_bytes: how many trailing bytes to scan by default
                (1 MiB ~= several thousand lines, comfortably covers a play
                session's recent zone/level/death events).
        """
        self.default_tail_bytes = default_tail_bytes
        self.log_path: Optional[Path] = Path(log_path) if log_path else self._discover_log_path()

    @staticmethod
    def _discover_log_path() -> Optional[Path]:
        """Return the first existing candidate Client.txt, or None."""
        for candidate in _DEFAULT_LOG_CANDIDATES:
            p = Path(candidate)
            if p.exists():
                return p
        return None

    def is_available(self) -> bool:
        """True if a Client.txt was located and is readable."""
        return self.log_path is not None and self.log_path.exists()

    def _read_tail(self, max_bytes: Optional[int] = None) -> List[str]:
        """Read the last `max_bytes` of the log as decoded lines.

        Seeks to EOF-max_bytes and reads forward, dropping the (likely
        partial) first line. Decodes with errors='replace' because the log is
        UTF-8 but can contain stray bytes from chat.
        """
        if not self.is_available():
            return []
        max_bytes = max_bytes or self.default_tail_bytes
        try:
            size = self.log_path.stat().st_size
            start = max(0, size - max_bytes)
            with open(self.log_path, "rb") as f:
                f.seek(start)
                chunk = f.read()
        except OSError:
            return []

        text = chunk.decode("utf-8", errors="replace")
        lines = text.splitlines()
        # Drop the first fragment if we started mid-file (it's a partial line).
        if start > 0 and lines:
            lines = lines[1:]
        return lines

    @staticmethod
    def parse_line(line: str) -> Optional[Dict[str, Any]]:
        """Parse one raw log line into a typed event dict, or None if it isn't
        one of the events we track."""
        pm = _PREFIX_RE.match(line)
        if not pm:
            return None
        body = pm.group("body")
        for kind, pattern in _EVENT_PATTERNS:
            m = pattern.search(body)
            if not m:
                continue
            event: Dict[str, Any] = {
                "kind": kind,
                "timestamp": pm.group("ts"),
                "log_level": pm.group("level"),
            }
            event.update(m.groupdict())
            # Normalize numeric fields where present.
            for num_key in ("level", "area_level", "seed", "count"):
                if num_key in event and event[num_key] is not None:
                    try:
                        event[num_key] = int(event[num_key])
                    except (TypeError, ValueError):
                        pass
            return event
        return None

    def get_recent_events(
        self, limit: int = 50, kinds: Optional[List[str]] = None, max_bytes: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """Return up to `limit` most-recent parsed events (newest first).

        Args:
            limit: max events to return.
            kinds: optional whitelist of event kinds to include.
            max_bytes: tail window size override.
        """
        kind_filter = set(kinds) if kinds else None
        events: List[Dict[str, Any]] = []
        for line in self._read_tail(max_bytes):
            ev = self.parse_line(line)
            if ev is None:
                continue
            if kind_filter and ev["kind"] not in kind_filter:
                continue
            events.append(ev)
        events.reverse()  # newest first
        return events[:limit]

    def get_current_state(self) -> Dict[str, Any]:
        """Collapse the current game session into the player's current state.

        Only lines after the last LOG FILE OPENING count (without that line,
        the tail window). Later events overwrite earlier ones.

        Returns a dict with: available, log_path, session_start, character,
        ascendancy_or_class, level, identity_time, previous (identity from
        before this session, only when the session has no level), area_code,
        area_level, area_seed, instance_server, afk, deaths_in_session,
        last_event_time, event_count.
        """
        if not self.is_available():
            return {
                "available": False,
                "reason": "Client.txt not found. Game install not at a known "
                "path — pass an explicit log_path.",
                "log_path": None,
            }

        session, before = self._read_session()
        # The marker line is "<date> <time> ***** LOG FILE OPENING *****".
        marked = bool(session) and _SESSION_MARKER.decode() in session[0]
        state: Dict[str, Any] = {
            "available": True,
            "log_path": str(self.log_path),
            "session_start": session[0][:19] if marked else None,
            "previous": None,
            "area_code": None,
            "area_level": None,
            "area_seed": None,
            "instance_server": None,
            "afk": None,
            "last_event_time": None,
            "event_count": 0,
        }

        events = [ev for ev in map(self.parse_line, session) if ev]
        for ev in events:
            state["event_count"] += 1
            state["last_event_time"] = ev["timestamp"]

            kind = ev["kind"]
            if kind == "area_change":
                state["area_code"] = ev["area_code"]
                state["area_level"] = ev["area_level"]
                state["area_seed"] = ev["seed"]
            elif kind == "instance_connect":
                state["instance_server"] = ev["server"]
            elif kind == "afk":
                state["afk"] = ev["afk_state"] in ("ON", "включён")

        state.update(self._identity(events))
        if state["level"] is None:
            previous = self._identity([ev for ev in map(self.parse_line, before) if ev])
            if previous["character"]:
                state["previous"] = previous
        others = {ev["who"] for ev in events if ev["kind"] == "other_player"}
        state["deaths_in_session"] = sum(
            ev["kind"] == "death" and ev["character"] not in others for ev in events
        )
        return state

    def _read_session(self) -> Tuple[List[str], List[str]]:
        """(lines of the current game session, up to one tail window before it).

        ponytail: re-reads the session on every call (largest seen: 13 MB);
        cache by (size, mtime) if that gets slow.
        """
        try:
            # nested, not 'with (a, b):' - that form is not Python 3.9
            with open(self.log_path, "rb") as f:
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
                    marker = m.rfind(_SESSION_MARKER)
                    if marker < 0:
                        return self._read_tail(), []
                    start = m.rfind(b"\n", 0, marker) + 1
                    session = m[start:].decode("utf-8", errors="replace").splitlines()
                    before = m[max(0, start - self.default_tail_bytes) : start]
        except (OSError, ValueError):  # ValueError: mmap of an empty file
            return [], []
        return session, before.decode("utf-8", errors="replace").splitlines()

    @staticmethod
    def _identity(events: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Latest own character/class/level from chronological events.

        ponytail: "own" = never seen joining/leaving the area in these events.
        A party member with no such line would be taken for the player.
        """
        others = {ev["who"] for ev in events if ev["kind"] == "other_player"}
        who: Dict[str, Any] = dict.fromkeys(
            ("character", "ascendancy_or_class", "level", "identity_time")
        )
        for ev in events:
            name = ev.get("character")
            if not name or name in others:
                continue
            if name != who["character"]:
                who.update(character=name, ascendancy_or_class=None, level=None)
            who["identity_time"] = ev["timestamp"]
            if ev["kind"] == "level_up":
                who.update(ascendancy_or_class=ev["klass"], level=ev["level"])
        return who

    @staticmethod
    def _parse_ts(ts: str) -> Optional[datetime]:
        """Parse the log timestamp 'YYYY/MM/DD HH:MM:SS' into a datetime."""
        try:
            return datetime.strptime(ts, "%Y/%m/%d %H:%M:%S")
        except (TypeError, ValueError):
            return None
