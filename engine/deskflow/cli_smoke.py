"""Live CLI smoke test for DeskFlow.Sidecar.exe (Milestone 1).

Pings the compiled C# sidecar and inspects the UI element under the current
mouse cursor position.

Usage:
    python -m deskflow.cli_smoke
    python -m deskflow.cli_smoke --x 500 --y 300
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
from ctypes import wintypes

from deskflow.sidecar_client import SidecarClient, default_sidecar_executable


def get_cursor_pos() -> tuple[int, int]:
    pt = wintypes.POINT()
    if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return (0, 0)
    return (int(pt.x), int(pt.y))


async def run_smoke(x: int, y: int) -> None:
    exe = default_sidecar_executable()
    print(f"[smoke] Sidecar executable: {exe}")
    async with SidecarClient() as client:
        pong = await client.ping(timeout=5.0)
        print("[smoke] ping =>", json.dumps(pong, indent=2))

        info = await client.inspect_point(x, y, timeout=5.0)
        print(f"[smoke] inspect_point({x}, {y}) =>", json.dumps(info, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="DeskFlow sidecar live smoke test")
    parser.add_argument("--x", type=int, default=None, help="Screen X coordinate (defaults to cursor X)")
    parser.add_argument("--y", type=int, default=None, help="Screen Y coordinate (defaults to cursor Y)")
    args = parser.parse_args()

    cx, cy = get_cursor_pos()
    x = cx if args.x is None else args.x
    y = cy if args.y is None else args.y
    asyncio.run(run_smoke(x, y))


if __name__ == "__main__":
    main()
