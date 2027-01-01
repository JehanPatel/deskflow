"""Async stdio JSON-RPC 2.0 client and process supervisor for DeskFlow.Sidecar.exe.

Key guarantees:
- Newline-delimited JSON-RPC 2.0 over stdin/stdout (logs go strictly to stderr).
- Strict per-call timeout using asyncio.wait_for.
- Automatic kill + clean restart when the sidecar hangs on a legacy UIA app or crashes.
- Event subscription hooks for pushed recording notifications (event.click, event.key, event.hotkey).
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

EventCallback = Callable[[str, dict[str, Any]], Any | Awaitable[Any]]


class SidecarError(RuntimeError):
    """Base error for sidecar IPC failures."""


class SidecarRpcError(SidecarError):
    """Raised when the sidecar returns a JSON-RPC error object."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = code
        self.data = data
        super().__init__(f"Sidecar RPC error {code}: {message}")


class SidecarTimeoutError(SidecarError):
    """Raised when a sidecar call exceeds its timeout (triggers restart)."""


class SidecarDisconnectedError(SidecarError):
    """Raised when the sidecar process terminates unexpectedly."""


def default_sidecar_executable() -> Path:
    """Locate the compiled DeskFlow.Sidecar.exe relative to the repository root."""
    repo_root = Path(__file__).resolve().parents[2]
    candidates = [
        repo_root / "sidecar" / "bin" / "Debug" / "net8.0-windows" / "DeskFlow.Sidecar.exe",
        repo_root / "sidecar" / "bin" / "Release" / "net8.0-windows" / "DeskFlow.Sidecar.exe",
        repo_root / "sidecar" / "bin" / "Debug" / "net8.0-windows" / "win-x64" / "DeskFlow.Sidecar.exe",
        repo_root / "sidecar" / "bin" / "Release" / "net8.0-windows" / "win-x64" / "DeskFlow.Sidecar.exe",
    ]
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


class SidecarClient:
    """Manages the DeskFlow C# sidecar subprocess over stdio JSON-RPC 2.0."""

    def __init__(
        self,
        command: Optional[list[str]] = None,
        *,
        default_timeout: float = 5.0,
        auto_restart: bool = True,
        idle_timeout_s: Optional[float] = None,
        on_event: Optional[EventCallback] = None,
    ) -> None:
        if command is None:
            exe = default_sidecar_executable()
            self.command = [str(exe)]
        else:
            self.command = list(command)

        self.default_timeout = default_timeout
        self.auto_restart = auto_restart
        self.idle_timeout_s = idle_timeout_s
        self._event_callbacks: list[EventCallback] = []
        if on_event is not None:
            self._event_callbacks.append(on_event)

        self._proc: Optional[asyncio.subprocess.Process] = None
        self._stdout_task: Optional[asyncio.Task[None]] = None
        self._stderr_task: Optional[asyncio.Task[None]] = None
        self._idle_task: Optional[asyncio.Task[None]] = None
        self._write_lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self.restart_count = 0
        self.last_activity = time.monotonic()
        self._recording = False
        self._closing = False

    def add_event_listener(self, callback: EventCallback) -> None:
        self._event_callbacks.append(callback)

    def remove_event_listener(self, callback: EventCallback) -> None:
        if callback in self._event_callbacks:
            self._event_callbacks.remove(callback)

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    @property
    def pid(self) -> Optional[int]:
        return self._proc.pid if self._proc is not None else None

    async def start(self) -> None:
        """Start the sidecar subprocess if not already running."""
        async with self._lifecycle_lock:
            if self.is_running:
                return
            self._closing = False
            logger.debug("Starting sidecar: %s", self.command)
            self._proc = await asyncio.create_subprocess_exec(
                *self.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self._stdout_task = asyncio.create_task(self._read_stdout_loop(), name="sidecar-stdout")
            self._stderr_task = asyncio.create_task(self._read_stderr_loop(), name="sidecar-stderr")
            self.last_activity = time.monotonic()
            if self.idle_timeout_s is not None and self.idle_timeout_s > 0:
                self._idle_task = asyncio.create_task(self._idle_watchdog(), name="sidecar-idle")

    async def _idle_watchdog(self) -> None:
        """Release sidecar RAM when idle and not recording; next call transparently restarts it."""
        assert self.idle_timeout_s is not None
        check_interval = min(5.0, max(0.05, self.idle_timeout_s / 3.0))
        try:
            while self.is_running and not self._closing:
                await asyncio.sleep(check_interval)
                if (
                    not self._recording
                    and not self._pending
                    and (time.monotonic() - self.last_activity) >= self.idle_timeout_s
                ):
                    logger.info("Sidecar idle for %.1fs; shutting down to reclaim RAM.", self.idle_timeout_s)
                    await self.stop()
                    return
        except asyncio.CancelledError:
            pass

    async def stop(self) -> None:
        """Gracefully shut down the sidecar process, falling back to terminate/kill."""
        self._closing = True
        if self.is_running:
            try:
                await self._send_raw_request("shutdown", {}, timeout=1.5)
            except Exception:
                pass
        await self._terminate_process()

    async def restart(self) -> None:
        """Force-terminate the current sidecar and start a fresh instance."""
        logger.warning("Restarting DeskFlow sidecar (restart_count=%d)", self.restart_count + 1)
        await self._terminate_process()
        self.restart_count += 1
        await self.start()

    async def _terminate_process(self) -> None:
        async with self._lifecycle_lock:
            proc = self._proc
            self._proc = None
            stdout_task = self._stdout_task
            stderr_task = self._stderr_task
            idle_task = self._idle_task
            self._stdout_task = None
            self._stderr_task = None
            self._idle_task = None
            self._recording = False

        self._fail_all_pending(SidecarDisconnectedError("Sidecar process stopped"))

        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (ProcessLookupError, asyncio.TimeoutError):
                try:
                    proc.kill()
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass

        current = asyncio.current_task()
        for task in (stdout_task, stderr_task, idle_task):
            if task is not None and task is not current and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    def _fail_all_pending(self, exc: BaseException) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(exc)

    async def _read_stderr_loop(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        try:
            while True:
                line = await self._proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    logger.debug("[sidecar stderr] %s", text)
        except asyncio.CancelledError:
            pass

    async def _read_stdout_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                line = await self._proc.stdout.readline()
                if not line:
                    break
                raw = line.decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("Ignoring malformed JSON-RPC stdout line: %s", raw[:200])
                    continue

                if "id" in msg and msg["id"] is not None:
                    req_id = msg["id"]
                    fut = self._pending.pop(req_id, None)
                    if fut is not None and not fut.done():
                        if "error" in msg and msg["error"] is not None:
                            err = msg["error"]
                            fut.set_exception(
                                SidecarRpcError(
                                    code=int(err.get("code", -32000)),
                                    message=str(err.get("message", "Unknown error")),
                                    data=err.get("data"),
                                )
                            )
                        else:
                            fut.set_result(msg.get("result"))
                elif "method" in msg:
                    await self._dispatch_event(str(msg["method"]), msg.get("params") or {})
        except asyncio.CancelledError:
            pass
        finally:
            if not self._closing:
                self._fail_all_pending(SidecarDisconnectedError("Sidecar stdout closed unexpectedly"))

    async def _dispatch_event(self, event_name: str, params: dict[str, Any]) -> None:
        for cb in list(self._event_callbacks):
            try:
                res = cb(event_name, params)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                logger.exception("Error in sidecar event listener for %s", event_name)

    async def _send_raw_request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        if not self.is_running or self._proc is None or self._proc.stdin is None:
            raise SidecarDisconnectedError("Sidecar is not running")

        loop = asyncio.get_running_loop()
        req_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut

        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params,
        }
        encoded = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")

        async with self._write_lock:
            try:
                self._proc.stdin.write(encoded)
                await self._proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                self._pending.pop(req_id, None)
                raise SidecarDisconnectedError(f"Failed writing to sidecar stdin: {exc}") from exc

        effective_timeout = self.default_timeout if timeout is None else timeout
        try:
            return await asyncio.wait_for(fut, timeout=effective_timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(req_id, None)
            raise SidecarTimeoutError(
                f"Sidecar call '{method}' timed out after {effective_timeout:.2f}s"
            ) from exc

    async def call(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
    ) -> Any:
        """Invoke a JSON-RPC method, restarting the sidecar on timeout/disconnect if enabled."""
        if not self.is_running:
            if self.auto_restart:
                await self.start()
            else:
                raise SidecarDisconnectedError("Sidecar is not running")

        try:
            self.last_activity = time.monotonic()
            result = await self._send_raw_request(method, params or {}, timeout=timeout)
            self.last_activity = time.monotonic()
            if method == "start_recording":
                self._recording = True
            elif method == "stop_recording":
                self._recording = False
            return result
        except SidecarTimeoutError:
            if self.auto_restart:
                await self.restart()
            raise
        except SidecarDisconnectedError:
            if self.auto_restart and not self._closing:
                await self.restart()
            raise

    # --- Typed RPC convenience methods ---

    async def ping(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self.call("ping", {}, timeout=timeout)

    async def inspect_point(self, x: int, y: int, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self.call("inspect_point", {"x": int(x), "y": int(y)}, timeout=timeout)

    async def start_recording(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self.call("start_recording", {}, timeout=timeout)

    async def stop_recording(self, *, timeout: Optional[float] = None) -> dict[str, Any]:
        return await self.call("stop_recording", {}, timeout=timeout)

    async def execute_step(
        self,
        action: str,
        selectors: list[dict[str, Any]],
        value: Optional[str] = None,
        window_title: Optional[str] = None,
        timeout_ms: int = 10000,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "action": action,
            "selectors": selectors,
            "value": value,
            "window_title": window_title,
            "timeout_ms": int(timeout_ms),
        }
        # Give the IPC layer a buffer above the sidecar's internal UIA timeout.
        rpc_timeout = max(self.default_timeout, (timeout_ms / 1000.0) + 3.0)
        return await self.call("execute_step", params, timeout=rpc_timeout)

    async def check_selector(
        self,
        selectors: list[dict[str, Any]],
        window_title: Optional[str] = None,
        timeout_ms: int = 5000,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "selectors": selectors,
            "window_title": window_title,
            "timeout_ms": int(timeout_ms),
        }
        rpc_timeout = max(self.default_timeout, (timeout_ms / 1000.0) + 3.0)
        return await self.call("check_selector", params, timeout=rpc_timeout)

    async def __aenter__(self) -> "SidecarClient":
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.stop()


def make_python_sidecar_command(script_path: Path | str) -> list[str]:
    """Helper for tests to launch a Python-based mock sidecar."""
    return [sys.executable, "-u", str(script_path)]
