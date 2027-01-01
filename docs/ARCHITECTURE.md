# DeskFlow Architecture Decision Record (ADR)

**Status:** Accepted (Milestone 1 Baseline)  
**Scope:** Hybrid Windows Desktop + Web Automation Engine & Auto-Documentation Studio

---

## 1. System Overview

DeskFlow is a local-first, zero-database automation and auto-documentation engine designed specifically for Windows desktops and Chromium/Edge web applications. All state lives as Git-friendly JSON/YAML files and local asset folders under `workflows/<slug>/`.

```
+------------------------------------------------------------------------+
|  Studio UI (React 18 + TypeScript + Vite + Tailwind, flat dark mode)   |
|  HTTP REST + WebSocket  <--->  localhost:8765                          |
+------------------------------------------------------------------------+
                                    |
                                    v
+------------------------------------------------------------------------+
|  Python Core Engine (engine/deskflow/)                                 |
|  - schema.py        : Canonical Workflow IR (Pydantic v2)              |
|  - sidecar_client.py: Async JSON-RPC 2.0 supervisor (timeout/restart)  |
|  - web_bridge.py    : Playwright / CDP tab attachment (Milestone 3)    |
|  - coalescer.py     : Keystroke merge, noise pruning (Milestone 2)     |
|  - capture.py       : mss + Pillow screenshots, PII blur (Milestone 2) |
|  - runner.py        : Hybrid playback, CSV loops, gates (Milestone 3)  |
|  - docgen.py        : .md / .html / .docx PDD / Mermaid (Milestone 4)  |
|  - codegen.py       : Standalone Python exporter (Milestone 4)         |
|  - server.py        : FastAPI + WebSocket hub (Milestone 5)            |
+------------------------------------------------------------------------+
                 |                                      |
   stdio JSON-RPC 2.0 (NDJSON)                   CDP / Playwright
                 v                                      v
+-------------------------------+       +--------------------------------+
| C# .NET 8 Windows Sidecar     |       | Chromium / Edge Browser        |
| (sidecar/DeskFlow.Sidecar.exe)|       | (remote debugging port)        |
| - FlaUI.UIA3 + Win32 Hooks    |       | - ARIA / data-testid / CSS     |
| - STA Thread + Msg Pump       |       |                                |
+-------------------------------+       +--------------------------------+
```

### Key Architectural Constraints
- **Zero database:** Workflows, screenshots, and run reports are stored under `workflows/<slug>/`.
- **100% deterministic core:** Recording, playback, coalescing, redaction, and `.md`/`.html`/`.docx`/`.py` generation require zero paid APIs. Optional BYOK LLM prose polishing is strictly opt-in and disabled by default.
- **Fault isolation:** Windows UI Automation (UIA) calls into legacy Win32/MFC/Delphi/WPF apps can hang indefinitely. Isolating UIA and Win32 hooks inside a separate C# process allows Python to enforce hard per-call timeouts and kill/restart the sidecar cleanly without crashing the FastAPI server or Studio UI.

---

## 2. Canonical Workflow IR (`workflows/<slug>/workflow.json`)

Every workflow directory has the layout:

```text
workflows/<slug>/
├── workflow.json
├── screenshots/
│   ├── step_001_raw.png
│   └── step_001_annotated.png
└── runs/
    └── <run_id>/
        ├── report.json
        └── failures/
```

Each `Step` carries:
- `id`, `order`
- `target_type`: `"desktop" | "web" | "wait" | "human_gate" | "assert"`
- `action`: `"click" | "double_click" | "right_click" | "type" | "hotkey" | "select" | "navigate" | "wait_for_file" | "wait_for_element" | "pause_human"`
- `app_context`: `{ process_name, window_title, url? }`
- `selectors`: ranked list of `{ strategy, value, score }` (sorted descending by `score`)
- `value?`: supports `{{variable}}` templates (e.g., `{{customer_email}}`)
- `is_secret`: `bool` (when `true`, value is masked/excluded from docs and screenshots auto-blur)
- `bounds`: `{ x, y, width, height }` in physical screen coordinates
- `screenshot_raw`, `screenshot_annotated`
- `manual_redactions`: list of `{ x, y, w, h }`
- `description`: deterministic human-readable label (user-editable)
- `policy`: `{ timeout_ms, retries, on_error: "fail" | "skip" | "pause_human" }`

---

## 3. Stdio JSON-RPC 2.0 IPC Protocol

### Transport Rules
- Python spawns `DeskFlow.Sidecar.exe` with redirected `stdin`, `stdout`, and `stderr` (UTF-8, no BOM).
- **Strict framing:** One compact JSON object per line (newline-delimited JSON / NDJSON) on `stdin` and `stdout`.
- **Logging isolation:** Sidecar logs go **strictly to `stderr`**. Nothing non-JSON-RPC may ever be written to `stdout`.
- **Protocol version:** `"jsonrpc": "2.0"`.
- **Request/Response correlation:** Every request carries an integer `id`. Responses echo that `id` with either `result` or `error` (`{ code, message, data? }`).
- **Notifications (events):** Messages without `id` pushed from sidecar to Python during recording.

### Methods (Python -> Sidecar)

| Method | Params | Result |
| :--- | :--- | :--- |
| `ping` | `{}` | `{ status: "ok", version, pid, dpi_awareness }` |
| `inspect_point` | `{ x: int, y: int }` | `ElementInfo` (metadata, ranked `selectors`, `bounds`, `is_password`, `app_context`) |
| `start_recording` | `{}` | `{ recording: true }` |
| `stop_recording` | `{}` | `{ recording: false }` |
| `execute_step` | `{ action, selectors, value?, window_title?, timeout_ms? }` | `{ ok: true, matched_selector, bounds, elapsed_ms }` |
| `check_selector` | `{ selectors, window_title?, timeout_ms? }` | `{ found: bool, matched_selector?, bounds?, match_count }` |
| `shutdown` | `{}` | `{ ok: true }` (sidecar exits gracefully) |

### Server-Push Notifications (Sidecar -> Python)

| Event `method` | Payload (`params`) |
| :--- | :--- |
| `event.click` | `{ timestamp, button, click_count, x, y, element: ElementInfo }` |
| `event.key` | `{ timestamp, vk_code, key, char?, is_password, modifiers, app_context }` |
| `event.hotkey` | `{ timestamp, keys: string[], is_password, app_context }` |

### Standard Error Codes
- `-32700` Parse error
- `-32600` Invalid request
- `-32601` Method not found
- `-32602` Invalid params
- `-32603` Internal error
- `-32001` Element not found
- `-32002` Window not found
- `-32003` Action unsupported / failed
- `-32004` UIA operation timed out

---

## 4. Multi-Selector Scoring Rules

DeskFlow never relies on a single brittle selector. Every inspected/recorded element produces a ranked list sorted descending by `score` (`0.0` to `1.0`).

### Desktop (Windows UIA via `FlaUI.UIA3`)

| Strategy | Score | Rationale |
| :--- | :---: | :--- |
| `automation_id` | `0.95` | Developer-assigned stable identifier (highest resilience) |
| `control_type+name` | `0.85` | Combined ControlType + accessible Name (e.g., `Button[name="Save"]`) |
| `name` | `0.70` | Accessible Name alone (readable, may collide) |
| `class_name+control_type` | `0.55` | Useful fallback for Win32/WPF controls without AutomationId |
| `uia_path` | `0.45` | Structural path from top-level window (e.g., `Window/Pane[0]/Button[2]`) |
| `bounds_ratio` | `0.25` | Relative window coordinates (`rx,ry`) as last-resort fallback |

Score adjustments:
- Dynamic/GUID-like `automation_id` (e.g., hex/UUID fragments or pure digits > 6 chars) is downgraded from `0.95` to `0.50`.
- Empty values are never emitted.
- Duplicate `(strategy, value)` pairs are deduplicated keeping the highest score.

### Web (Playwright / CDP — Milestone 3)

| Strategy | Score | Rationale |
| :--- | :---: | :--- |
| `data_testid` | `0.95` | Explicit test contract attribute |
| `aria_role_name` | `0.90` | Accessible role + name (`role=button[name="Submit"]`) |
| `id` | `0.85` | Stable DOM id (downgraded if dynamic hash/UUID) |
| `label` | `0.80` | Associated `<label>` text for form inputs |
| `css` | `0.60` | Short structural CSS selector |
| `xpath` | `0.40` | Last-resort DOM path |

---

## 5. Threading Model & Timeout / Restart Strategy

### C# Sidecar Threading
1. **Main Thread (stdin reader):** Reads NDJSON lines asynchronously from `Console.In`, parses JSON-RPC requests, and dispatches work.
2. **Stdout Writer Lock:** A dedicated `SemaphoreSlim` / lock serializes all NDJSON writes to `Console.Out` so responses and recording events never interleave.
3. **UIA Worker (STA Thread):** COM/UIA calls execute on a dedicated `ApartmentState.STA` thread via a bounded work queue (`BlockingCollection`). Each request checks a cancellation/deadline before executing.
4. **Hook Thread (Dedicated Win32 Message Pump):** `Recorder.cs` installs `WH_MOUSE_LL` and `WH_KEYBOARD_LL` on its own thread running `GetMessage`/`DispatchMessage` so Windows hook callbacks stay sub-millisecond and never block on UIA. On mouse click, the hook captures `(x, y, button, timestamp)` and immediately enqueues UIA inspection onto the worker thread.

### Python `SidecarClient` Fault Tolerance
- Maintains a single active subprocess and an `asyncio` reader task demultiplexing responses (by `id` via `asyncio.Future`) and notifications (via registered callbacks / `asyncio.Queue`).
- Every RPC call wraps `asyncio.wait_for(future, timeout=timeout_s)`.
- **On timeout or unexpected EOF:**
  1. Fail all pending futures with `SidecarTimeoutError` / `SidecarDisconnectedError`.
  2. Terminate (and force-kill if needed) the hung sidecar process.
  3. Automatically spawn a fresh sidecar and verify with `ping` on the next call (or immediately when `auto_restart=True`).
  4. If recording was active before a crash, surface a warning event to listeners so the Studio UI can notify the user.
- **No crash propagation:** FastAPI handlers catch typed `SidecarError` exceptions and return structured HTTP/WS errors.

---

## 6. Failure Modes & Mitigations

| Failure Mode | Mitigation |
| :--- | :--- |
| Legacy Win32/MFC app hangs UIA tree walk | Per-call timeout in `SidecarClient` -> kill & restart sidecar cleanly |
| High-DPI / multi-monitor coordinate mismatch | Sidecar calls `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)` on startup so Win32 hook, UIA `BoundingRectangle`, and `mss` share physical pixels |
| Elevated (Admin) target window blocks hooks/clicks (UIPI) | Detect access denied errors, surface clear error message explaining elevation requirement |
| Password field leaked in logs or screenshots | Check UIA `IsPassword` property; replace keystroke text with `""` / flag `is_password: true` in events; auto-blur bounding box in `capture.py` |
| Sidecar writes stray text to stdout | Custom `stderr` logger only; `SidecarClient` logs malformed stdout lines to stderr without crashing the read loop |
| Brittle single selector breaks after UI update | Ranked multi-selector list tried in descending score order with configurable `timeout_ms` and `retries` |

---

## 7. Memory & Packaging Strategy (Zero Success-Rate Compromise)

DeskFlow prioritizes **automation success rate and crash isolation** over raw minimal RAM:
- **Process boundary kept:** `DeskFlow.Sidecar.exe` stays isolated so hung legacy UIA calls never crash the Studio UI or lose recorded steps.
- **Workstation GC + immediate page return:** `DeskFlow.Sidecar.csproj` sets `ServerGarbageCollection=false`, `ConcurrentGarbageCollection=true`, `RetainVMGarbageCollection=false`, and `TieredPGO=true` so unused heap pages return to Windows without altering UIA behavior.
- **`FindFirstDescendant` for playback:** `Player.cs` uses `FindFirstDescendant` during `execute_step` (exact same match semantics, avoids materializing full descendant arrays on large Electron/browser trees) while keeping `FindAllDescendants` in `check_selector` for accurate `match_count`.
- **On-demand idle shutdown:** `SidecarClient(idle_timeout_s=...)` stops the sidecar when idle and not recording, reclaiming its RAM and transparently respawning on the next call.
- **Disk-first screenshot buffers:** `capture.py` explicitly closes intermediate Pillow `Image` objects and skips redundant RGB copies so full-screen buffers are freed immediately.
- **Playwright retained for Milestone 3 web playback:** Auto-wait actionability, iframe, and shadow-DOM piercing provide higher real-world success rate than raw CDP alone.
- **Desktop packaging target (Milestone 5):** Compiled `DeskFlow.Sidecar.exe` (`PublishSingleFile=true --self-contained false`) paired with FastAPI + static React Studio rendered inside Windows' built-in Edge WebView2 / `--app=` shell (no Electron).
