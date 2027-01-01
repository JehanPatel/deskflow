"""Deterministic event coalescer for recorded desktop & web events.

Transforms a raw stream of sidecar notifications (`event.click`, `event.key`,
`event.hotkey`) into clean, grouped Canonical Workflow IR `Step` objects:
- Merges consecutive printable keystrokes (handling Backspace) into a single `type` step.
- Promotes rapid duplicate left-clicks on the same target into `double_click`.
- Drops noise (standalone modifiers, empty key events without printable chars/commands).
- Masks `is_password == True` inputs (`is_secret=True`, value="", safe description).
- Provides `group_steps_by_context()` for grouping consecutive steps by window/URL.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from deskflow.schema import AppContext, Bounds, Selector, Step

DOUBLE_CLICK_MAX_MS = 500
DOUBLE_CLICK_MAX_PX = 8
NOISE_KEYS = {
    "Shift",
    "Control",
    "Alt",
    "LWin",
    "RWin",
    "CapsLock",
    "NumLock",
    "ScrollLock",
}


def _parse_ts(raw: Optional[str]) -> Optional[float]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.timestamp() * 1000.0
    except ValueError:
        return None


def _app_context_from_dict(data: Optional[dict[str, Any]]) -> AppContext:
    d = data or {}
    return AppContext(
        process_name=str(d.get("process_name") or ""),
        window_title=str(d.get("window_title") or ""),
        url=d.get("url"),
        is_elevated=bool(d.get("is_elevated", False)),
    )


def _bounds_from_dict(data: Optional[dict[str, Any]]) -> Bounds:
    d = data or {}
    return Bounds(
        x=int(d.get("x", 0) or 0),
        y=int(d.get("y", 0) or 0),
        width=max(0, int(d.get("width", 0) or 0)),
        height=max(0, int(d.get("height", 0) or 0)),
    )


def _selectors_from_list(raw: Optional[list[dict[str, Any]]]) -> list[Selector]:
    result: list[Selector] = []
    for item in raw or []:
        strategy = str(item.get("strategy") or "").strip()
        value = str(item.get("value") or "").strip()
        if not strategy or not value:
            continue
        score = float(item.get("score", 0.0))
        score = max(0.0, min(1.0, score))
        result.append(Selector(strategy=strategy, value=value, score=score))
    return result


def _element_label(element: dict[str, Any]) -> str:
    name = str(element.get("name") or "").strip()
    control_type = str(element.get("control_type") or "").strip()
    if name and control_type:
        return f'"{name}" ({control_type})'
    if name:
        return f'"{name}"'
    if control_type:
        return f"{control_type} control"
    return "element"


def _same_context(a: AppContext, b: AppContext) -> bool:
    return (
        a.process_name.lower() == b.process_name.lower()
        and a.window_title == b.window_title
        and (a.url or "") == (b.url or "")
    )


@dataclass
class _TypingBuffer:
    chars: list[str] = field(default_factory=list)
    is_secret: bool = False
    has_input: bool = False
    app_context: AppContext = field(default_factory=AppContext)
    selectors: list[Selector] = field(default_factory=list)
    bounds: Bounds = field(default_factory=Bounds)
    element_label: str = "field"
    screenshot_raw: Optional[str] = None
    screenshot_annotated: Optional[str] = None
    screenshot_thumb: Optional[str] = None
    anchor_phash: Optional[str] = None


@dataclass
class StepGroup:
    """Consecutive steps sharing the same app window or URL."""

    app_context: AppContext
    steps: list[Step] = field(default_factory=list)


class EventCoalescer:
    """Stateful deterministic coalescer turning raw events into `Step` objects."""

    def __init__(self) -> None:
        self._steps: list[Step] = []
        self._typing: Optional[_TypingBuffer] = None
        self._last_click_meta: Optional[dict[str, Any]] = None
        self._last_element: dict[str, Any] = {}

    def ingest(self, event_name: str, params: dict[str, Any]) -> None:
        if event_name == "event.click":
            self._handle_click(params)
        elif event_name == "event.key":
            self._handle_key(params)
        elif event_name == "event.hotkey":
            self._handle_hotkey(params)
        # Unknown events are intentionally ignored.

    def _flush_typing(self) -> None:
        buf = self._typing
        self._typing = None
        if buf is None or not buf.has_input:
            return
        if not buf.is_secret and not buf.chars:
            return

        if buf.is_secret:
            value = ""
            description = f"Type secret into {buf.element_label}"
        else:
            value = "".join(buf.chars)
            preview = value if len(value) <= 40 else value[:37] + "..."
            description = f'Type "{preview}" into {buf.element_label}'

        self._append_step(
            Step(
                order=len(self._steps) + 1,
                target_type="web" if buf.app_context.url else "desktop",
                action="type",
                app_context=buf.app_context,
                selectors=buf.selectors,
                value=value,
                is_secret=buf.is_secret,
                bounds=buf.bounds,
                screenshot_raw=buf.screenshot_raw,
                screenshot_annotated=buf.screenshot_annotated,
                screenshot_thumb=buf.screenshot_thumb,
                anchor_phash=buf.anchor_phash,
                description=description,
            )
        )

    def _append_step(self, step: Step) -> None:
        step.order = len(self._steps) + 1
        self._steps.append(step)

    def _handle_click(self, params: dict[str, Any]) -> None:
        self._flush_typing()

        button = str(params.get("button") or "left").lower()
        if button == "middle":
            # Middle clicks are generally navigation noise unless explicitly needed.
            return

        x = int(params.get("x", 0) or 0)
        y = int(params.get("y", 0) or 0)
        ts = _parse_ts(params.get("timestamp"))
        element = params.get("element") or {}
        app_ctx = _app_context_from_dict(element.get("app_context") or params.get("app_context"))
        selectors = _selectors_from_list(element.get("selectors"))
        bounds = _bounds_from_dict(element.get("bounds"))
        is_password = bool(element.get("is_password", False))
        label = _element_label(element)

        # Promote rapid duplicate left-clicks at roughly the same coordinate into double_click.
        if (
            button == "left"
            and self._steps
            and self._last_click_meta is not None
            and self._last_click_meta["button"] == "left"
            and self._steps[-1].action == "click"
        ):
            prev = self._last_click_meta
            dt_ok = (
                ts is not None
                and prev["ts"] is not None
                and 0 <= (ts - prev["ts"]) <= DOUBLE_CLICK_MAX_MS
            )
            dist_ok = abs(x - prev["x"]) <= DOUBLE_CLICK_MAX_PX and abs(y - prev["y"]) <= DOUBLE_CLICK_MAX_PX
            if dt_ok and dist_ok:
                self._steps[-1].action = "double_click"
                self._steps[-1].description = f"Double-click {label}"
                self._last_click_meta = {"button": button, "x": x, "y": y, "ts": ts}
                self._last_element = element
                return

        action = "right_click" if button == "right" else "click"
        verb = "Right-click" if action == "right_click" else "Click"

        self._append_step(
            Step(
                order=len(self._steps) + 1,
                target_type="web" if app_ctx.url else "desktop",
                action=action,
                app_context=app_ctx,
                selectors=selectors,
                value=None,
                is_secret=is_password,
                bounds=bounds,
                screenshot_raw=params.get("screenshot_raw"),
                screenshot_annotated=params.get("screenshot_annotated"),
                screenshot_thumb=params.get("screenshot_thumb"),
                anchor_phash=params.get("anchor_phash"),
                description=f"{verb} {label}",
            )
        )
        self._last_click_meta = {"button": button, "x": x, "y": y, "ts": ts}
        self._last_element = element

    def _handle_key(self, params: dict[str, Any]) -> None:
        key = str(params.get("key") or "")
        if key in NOISE_KEYS or not key:
            return

        app_ctx = _app_context_from_dict(params.get("app_context"))
        is_password = bool(params.get("is_password", False))
        ch = params.get("char")

        # Flush typing buffer if focus changed window/URL or secret status toggled.
        if self._typing is not None:
            if (
                not _same_context(self._typing.app_context, app_ctx)
                or self._typing.is_secret != is_password
            ):
                self._flush_typing()

        if key == "Backspace":
            if self._typing is not None and self._typing.chars:
                self._typing.chars.pop()
            return

        if key == "Space" and not ch:
            ch = " "

        # Special navigation / commit keys flush typing and record as hotkey if meaningful.
        if key in {"Enter", "Tab", "Escape", "Delete"}:
            self._flush_typing()
            self._append_step(
                Step(
                    order=len(self._steps) + 1,
                    target_type="web" if app_ctx.url else "desktop",
                    action="hotkey",
                    app_context=app_ctx,
                    value=key.lower(),
                    is_secret=is_password,
                    description=f"Press {key}",
                )
            )
            return

        if (ch and isinstance(ch, str)) or is_password:
            if self._typing is None:
                self._typing = _TypingBuffer(
                    is_secret=is_password,
                    app_context=app_ctx,
                    selectors=_selectors_from_list(self._last_element.get("selectors")),
                    bounds=_bounds_from_dict(self._last_element.get("bounds")),
                    element_label=_element_label(self._last_element) if self._last_element else "field",
                )
            self._typing.has_input = True
            if not is_password and ch:
                self._typing.chars.append(ch)
            return

    def _handle_hotkey(self, params: dict[str, Any]) -> None:
        self._flush_typing()
        keys = [str(k).strip().lower() for k in (params.get("keys") or []) if str(k).strip()]
        if not keys:
            return
        app_ctx = _app_context_from_dict(params.get("app_context"))
        is_password = bool(params.get("is_password", False))
        combo = "+".join(keys)
        self._append_step(
            Step(
                order=len(self._steps) + 1,
                target_type="web" if app_ctx.url else "desktop",
                action="hotkey",
                app_context=app_ctx,
                value=combo,
                is_secret=is_password,
                description=f"Press hotkey {combo}",
            )
        )

    def finalize(self) -> list[Step]:
        """Flush any buffered keystrokes and return the re-indexed list of steps."""
        self._flush_typing()
        for idx, step in enumerate(self._steps, start=1):
            step.order = idx
        return list(self._steps)


def coalesce_events(events: list[tuple[str, dict[str, Any]]]) -> list[Step]:
    """Convenience helper to coalesce a sequence of `(event_name, params)` tuples."""
    coalescer = EventCoalescer()
    for name, params in events:
        coalescer.ingest(name, params)
    return coalescer.finalize()


def group_steps_by_context(steps: list[Step]) -> list[StepGroup]:
    """Group consecutive steps that share the same `(process_name, window_title, url)`."""
    groups: list[StepGroup] = []
    for step in steps:
        if groups and _same_context(groups[-1].app_context, step.app_context):
            groups[-1].steps.append(step)
        else:
            groups.append(StepGroup(app_context=step.app_context, steps=[step]))
    return groups
