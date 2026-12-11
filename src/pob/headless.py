"""Headless PathOfBuilding-PoE2 runner.

A child Python process loads PoB's ``lua51.dll`` (LuaJIT) through ``ctypes``
and runs ``bridge.lua``, which boots PoB's own ``HeadlessWrapper.lua`` and
answers one JSON line per request on stdin/stdout. PoB's prints go to stderr.

Paths:
- ``POB2_PATH``: PathOfBuilding-PoE2 checkout (needs ``src/HeadlessWrapper.lua``).
  Required, no default.
- ``POB2_RUNTIME``: folder with ``lua51.dll``, ``lua-utf8.dll``, ``zlib1.dll``
  and ``lua/``. Default ``<POB2_PATH>/runtime``, else the installed PoB.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

INSTALLED_POB2 = Path(os.environ.get("APPDATA", "")) / "Path of Building Community (PoE2)"
BRIDGE_LUA = Path(__file__).with_name("bridge.lua")
COMMANDS_LUA = (
    Path(__file__).resolve().parents[2]
    / "pob_addon"
    / "src"
    / "Addons"
    / "MCPBridge"
    / "commands.lua"
)
RUNTIME_DLLS = ("lua51.dll", "lua-utf8.dll", "zlib1.dll")


class PobError(RuntimeError):
    """PoB answered with an error, or the bridge could not start."""


class PobTimeout(PobError):
    """PoB did not answer in time; the child was killed."""


class PobProtocolError(PobError):
    """The bridge stream is broken or out of sync; the process is unusable."""


def pob_path() -> Path:
    if not os.environ.get("POB2_PATH"):
        raise PobError("POB2_PATH is not set: point it at a PathOfBuilding-PoE2 git checkout")
    return Path(os.environ["POB2_PATH"])


def runtime_path(root: Optional[Path] = None) -> Path:
    if os.environ.get("POB2_RUNTIME"):
        return Path(os.environ["POB2_RUNTIME"])
    for cand in ((root or pob_path()) / "runtime", INSTALLED_POB2):
        if all((cand / d).is_file() for d in RUNTIME_DLLS):
            return cand
    return (root or pob_path()) / "runtime"


def check_paths(root: Path, runtime: Path) -> None:
    """Raise PobError naming the first missing file and what to do."""
    wrapper = root / "src" / "HeadlessWrapper.lua"
    if not wrapper.is_file():
        raise PobError(f"{wrapper} not found: set POB2_PATH to a PathOfBuilding-PoE2 git checkout")
    for dll in RUNTIME_DLLS:
        if not (runtime / dll).is_file():
            raise PobError(f"{runtime / dll} not found: set POB2_RUNTIME to PoB's runtime folder")


def encode_request(req_id: int, cmd: str, params: Optional[Dict[str, Any]]) -> str:
    return json.dumps({"id": req_id, "cmd": cmd, "params": params or {}}) + "\n"


def decode_response(line: str, req_id: Optional[int]) -> Any:
    """Parse one bridge line; return ``result`` or raise PobError."""
    try:
        msg = json.loads(line)
    except json.JSONDecodeError as e:
        raise PobProtocolError(f"bridge sent non-JSON line: {line[:200]!r}") from e
    if not isinstance(msg, dict) or "ok" not in msg:
        raise PobProtocolError(f"bridge sent malformed message: {line[:200]!r}")
    if req_id is not None and msg.get("id") != req_id:
        raise PobProtocolError(f"response id {msg.get('id')} does not match request {req_id}")
    if not msg["ok"]:
        raise PobError(msg.get("error") or "unknown PoB error")
    return msg.get("result")


class PobHeadless:
    """One long-lived headless PoB child process. Not thread-safe by design:
    PoB holds a single build, so callers serialise access."""

    def __init__(
        self,
        root: Optional[Path] = None,
        runtime: Optional[Path] = None,
        start_timeout: float = 120.0,
        stderr: Any = subprocess.DEVNULL,
    ):
        self.stderr = stderr  # PoB's prints; pass None to see them
        self.root = Path(root or pob_path())
        self.runtime = Path(runtime or runtime_path(self.root))
        self.start_timeout = start_timeout
        self.proc: Optional[subprocess.Popen] = None
        self.version: Optional[str] = None
        self._next_id = 1

    def start(self) -> "PobHeadless":
        check_paths(self.root, self.runtime)
        env = dict(os.environ)
        # HeadlessWrapper turns CI on into continuousIntegrationMode (skips ModCache)
        env.pop("CI", None)
        env.update(
            POB2_RUNTIME=str(self.runtime),
            POB2_MCP_COMMANDS=str(COMMANDS_LUA) if COMMANDS_LUA.is_file() else "",
        )
        self.proc = subprocess.Popen(
            # A venv python.exe on Windows is a launcher that spawns the real
            # interpreter: kill() would orphan it. The child only needs stdlib.
            [
                getattr(sys, "_base_executable", None) or sys.executable,
                "-I",
                str(Path(__file__).resolve()),
                "--child",
                str(BRIDGE_LUA),
            ],
            cwd=str(self.root / "src"),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        try:
            hello = self._read(0, self.start_timeout)
        except PobError:
            self._kill()
            raise
        self.version = (hello or {}).get("version")
        return self

    def call(self, cmd: str, params: Optional[Dict[str, Any]] = None, timeout: float = 60.0) -> Any:
        if not self.proc or self.proc.poll() is not None:
            self._kill()
            raise PobError("PoB bridge is not running")
        req_id = self._next_id
        self._next_id += 1
        try:
            self.proc.stdin.write(encode_request(req_id, cmd, params))
            self.proc.stdin.flush()
        except OSError as e:
            self._kill()
            raise PobError(f"PoB bridge is gone: {e}") from e
        return self._read(req_id, timeout)

    def load_xml(self, xml: str, name: str = "headless") -> Any:
        return self.call("load_xml", {"xml": xml, "name": name}, timeout=120.0)

    def _read(self, req_id: int, timeout: float) -> Any:
        box: Dict[str, str] = {}
        t = threading.Thread(target=lambda: box.setdefault("line", self.proc.stdout.readline()))
        t.daemon = True
        t.start()
        t.join(timeout)
        if t.is_alive():
            self._kill()
            raise PobTimeout(f"PoB did not answer within {timeout:g}s")
        line = box.get("line", "")
        if not line:
            code = self._kill()
            raise PobError(f"PoB bridge exited (code {code})")
        try:
            return decode_response(line, req_id)
        except PobProtocolError:
            self._kill()
            raise

    def _kill(self) -> Optional[int]:
        """Drop a broken or dead child at once; return its exit code."""
        if not self.proc:
            return None
        proc, self.proc = self.proc, None
        if proc.poll() is None:
            proc.kill()
        try:
            return proc.wait(5)
        except subprocess.TimeoutExpired:
            return None

    def close(self) -> None:
        if not self.proc:
            return
        if self.proc.poll() is None:
            try:
                self.proc.stdin.write(encode_request(0, "quit", None))
                self.proc.stdin.flush()
                self.proc.wait(5)
            except (OSError, subprocess.TimeoutExpired):
                self._kill()
        self.proc = None

    def __enter__(self) -> "PobHeadless":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.close()


def _child_main(bridge: str) -> int:
    """Child process: load lua51.dll and run bridge.lua in this process."""
    runtime = os.environ["POB2_RUNTIME"]
    os.add_dll_directory(runtime)
    lua = ctypes.CDLL(os.path.join(runtime, "lua51.dll"))
    lua.luaL_newstate.restype = ctypes.c_void_p
    lua.luaL_openlibs.argtypes = [ctypes.c_void_p]
    lua.luaL_loadfile.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lua.lua_pcall.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lua.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    lua.lua_tolstring.restype = ctypes.c_char_p
    state = lua.luaL_newstate()
    lua.luaL_openlibs(state)
    rc = lua.luaL_loadfile(state, bridge.encode("utf-8"))
    if rc == 0:
        rc = lua.lua_pcall(state, 0, 0, 0)
    if rc != 0:
        err = (lua.lua_tolstring(state, -1, None) or b"?").decode("utf-8", "replace")
        sys.stdout.write(json.dumps({"id": 0, "ok": False, "error": err}) + "\n")
        sys.stdout.flush()
        return 1
    return 0


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--child":
    sys.exit(_child_main(sys.argv[2]))
