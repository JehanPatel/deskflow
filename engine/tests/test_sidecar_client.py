"""Unit tests for SidecarClient using tests/mock_sidecar.py."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from deskflow.sidecar_client import (
    SidecarClient,
    SidecarRpcError,
    SidecarTimeoutError,
    make_python_sidecar_command,
)

MOCK_SCRIPT = Path(__file__).parent / "mock_sidecar.py"


def test_ping_and_inspect_point() -> None:
    async def run() -> None:
        async with SidecarClient(make_python_sidecar_command(MOCK_SCRIPT)) as client:
            pong = await client.ping()
            assert pong["status"] == "ok"
            assert pong["pid"] == client.pid

            info = await client.inspect_point(320, 480)
            assert info["app_context"]["process_name"] == "notepad"
            assert info["bounds"]["x"] == 320
            assert info["bounds"]["y"] == 480
            assert info["selectors"][0]["strategy"] == "automation_id"

    asyncio.run(run())


def test_recording_notification_event() -> None:
    async def run() -> None:
        events: list[tuple[str, dict]] = []
        async with SidecarClient(
            make_python_sidecar_command(MOCK_SCRIPT),
            on_event=lambda name, params: events.append((name, params)),
        ) as client:
            started = await client.start_recording()
            assert started["recording"] is True
            await asyncio.sleep(0.1)
            stopped = await client.stop_recording()
            assert stopped["recording"] is False

        assert len(events) == 1
        assert events[0][0] == "event.click"
        assert events[0][1]["x"] == 120

    asyncio.run(run())


def test_rpc_error_raises_typed_exception() -> None:
    async def run() -> None:
        async with SidecarClient(make_python_sidecar_command(MOCK_SCRIPT)) as client:
            with pytest.raises(SidecarRpcError) as exc_info:
                await client.call("fail")
            assert exc_info.value.code == -32001

    asyncio.run(run())


def test_malformed_stdout_line_ignored() -> None:
    async def run() -> None:
        async with SidecarClient(make_python_sidecar_command(MOCK_SCRIPT)) as client:
            res = await client.call("noise_then_ping")
            assert res["status"] == "ok"

    asyncio.run(run())


def test_timeout_triggers_clean_restart() -> None:
    async def run() -> None:
        async with SidecarClient(
            make_python_sidecar_command(MOCK_SCRIPT),
            default_timeout=0.3,
            auto_restart=True,
        ) as client:
            first_pid = client.pid
            with pytest.raises(SidecarTimeoutError):
                await client.call("hang", timeout=0.25)

            assert client.restart_count == 1
            assert client.is_running
            assert client.pid != first_pid

            pong = await client.ping(timeout=2.0)
            assert pong["status"] == "ok"

    asyncio.run(run())


def test_execute_and_check_selector() -> None:
    async def run() -> None:
        async with SidecarClient(make_python_sidecar_command(MOCK_SCRIPT)) as client:
            selectors = [{"strategy": "automation_id", "value": "btnOk", "score": 0.95}]
            check = await client.check_selector(selectors, window_title="Dialog")
            assert check["found"] is True
            assert check["match_count"] == 1

            exec_res = await client.execute_step("click", selectors, window_title="Dialog")
            assert exec_res["ok"] is True

    asyncio.run(run())


def test_idle_timeout_stops_and_auto_respawns() -> None:
    async def run() -> None:
        async with SidecarClient(
            make_python_sidecar_command(MOCK_SCRIPT),
            idle_timeout_s=0.18,
            auto_restart=True,
        ) as client:
            first_pid = client.pid
            assert first_pid is not None
            for _ in range(20):
                if not client.is_running:
                    break
                await asyncio.sleep(0.1)
            assert not client.is_running

            # Next RPC transparently restarts the sidecar.
            pong = await client.ping(timeout=2.0)
            assert pong["status"] == "ok"
            assert client.is_running
            assert client.pid != first_pid

    asyncio.run(run())
