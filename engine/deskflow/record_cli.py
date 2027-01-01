"""Live desktop recorder CLI (Milestone 2).

Connects to DeskFlow.Sidecar.exe, listens for global mouse/keyboard events,
captures annotated screenshots with automatic secret redaction, coalesces the
event stream, and saves `workflows/<slug>/workflow.json`.

Usage:
    python -m deskflow.record_cli --slug demo --name "Demo Recording" --max-steps 5
    python -m deskflow.record_cli --slug demo --duration 15
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any

from deskflow.capture import capture_fullscreen, save_step_capture
from deskflow.coalescer import EventCoalescer, group_steps_by_context
from deskflow.schema import Bounds, Workflow
from deskflow.sidecar_client import SidecarClient


async def record_workflow(
    slug: str,
    name: str,
    *,
    output_root: Path = Path("workflows"),
    max_steps: int = 5,
    duration: float = 0.0,
) -> Path:
    wf_dir = output_root / slug
    wf_dir.mkdir(parents=True, exist_ok=True)

    coalescer = EventCoalescer()
    done = asyncio.Event()
    shot_index = 0

    def on_event(event_name: str, params: dict[str, Any]) -> None:
        nonlocal shot_index
        if event_name == "event.click":
            shot_index += 1
            element = params.get("element") or {}
            b = element.get("bounds") or {}
            bounds = Bounds(
                x=int(b.get("x", 0) or 0),
                y=int(b.get("y", 0) or 0),
                width=max(0, int(b.get("width", 0) or 0)),
                height=max(0, int(b.get("height", 0) or 0)),
            )
            is_secret = bool(element.get("is_password", False))
            try:
                img, origin = capture_fullscreen()
                artifacts = save_step_capture(
                    img,
                    wf_dir,
                    step_order=shot_index,
                    bounds=bounds,
                    origin=origin,
                    is_secret=is_secret,
                )
                params["screenshot_raw"] = artifacts.raw_path
                params["screenshot_annotated"] = artifacts.annotated_path
                params["screenshot_thumb"] = artifacts.thumb_path
                params["anchor_phash"] = artifacts.anchor_phash
            except Exception as exc:
                print(f"[record] Warning: screenshot capture failed: {exc}")

        coalescer.ingest(event_name, params)
        if event_name == "event.click":
            el = params.get("element") or {}
            ctx = el.get("app_context") or {}
            print(
                f"[record] Click #{shot_index} at ({params.get('x')}, {params.get('y')}) "
                f"in [{ctx.get('process_name') or '?'}] {el.get('control_type') or 'Element'} "
                f"{el.get('name') or ''}".rstrip()
            )
            if max_steps > 0 and shot_index >= max_steps:
                done.set()
        elif event_name == "event.key":
            if params.get("is_password"):
                print("[record] Key: • (secret)")
            elif params.get("char"):
                print(f"[record] Key: {params.get('char')!r}")
            else:
                print(f"[record] Key: <{params.get('key')}>")
        elif event_name == "event.hotkey":
            keys = "+".join(params.get("keys") or [])
            print(f"[record] Hotkey: {keys}")

    async with SidecarClient(on_event=on_event) as client:
        pong = await client.ping()
        print(f"[record] Connected to DeskFlow.Sidecar v{pong.get('version')} (dpi={pong.get('dpi_awareness')})")
        await client.start_recording()
        print(f"[record] Recording started (slug='{slug}'). Perform your steps now...")
        try:
            if duration > 0:
                try:
                    await asyncio.wait_for(done.wait(), timeout=duration)
                except asyncio.TimeoutError:
                    pass
            else:
                await done.wait()
        finally:
            await client.stop_recording()

    steps = coalescer.finalize()
    groups = group_steps_by_context(steps)
    wf = Workflow(
        slug=slug,
        name=name,
        description=f"Recorded {len(steps)} step(s) across {len(groups)} window group(s).",
        steps=steps,
    )
    saved = wf.save(output_root)
    print(f"[record] Saved {len(steps)} step(s) ({len(groups)} group(s)) -> {saved}")
    for s in steps:
        val_info = " (secret)" if s.is_secret else (f" value={s.value!r}" if s.value is not None else "")
        print(f"  {s.order}. [{s.action}]{val_info} — {s.description}")
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Record a DeskFlow desktop workflow")
    parser.add_argument("--slug", default="demo", help="Workflow folder slug")
    parser.add_argument("--name", default="Demo Workflow", help="Human-readable workflow name")
    parser.add_argument("--output", default="../workflows", help="Root workflows directory")
    parser.add_argument("--max-steps", type=int, default=5, help="Stop after N captured clicks (0 = unlimited)")
    parser.add_argument("--duration", type=float, default=0.0, help="Max recording seconds (0 = until max-steps)")
    args = parser.parse_args()

    try:
        asyncio.run(
            record_workflow(
                args.slug,
                args.name,
                output_root=Path(args.output),
                max_steps=args.max_steps,
                duration=args.duration,
            )
        )
    except KeyboardInterrupt:
        print("\n[record] Recording interrupted.")


if __name__ == "__main__":
    main()
