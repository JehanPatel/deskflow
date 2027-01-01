# DeskFlow

Open-source, local-first **Hybrid Windows Desktop + Web Automation Engine & Auto-Documentation Studio**.

DeskFlow combines a native Windows UI Automation engine (**C# `.NET 8` + `FlaUI.UIA3` + Win32 hooks**) with a **Python core orchestrator** to record, coalesce, redact, inspect, and replay workflows across Windows desktop applications and (starting in Milestone 3) Chromium/Edge/Brave web apps.

- **Local-first & zero database:** Every workflow, screenshot, thumbnail anchor, and run report lives as Git-friendly JSON and local folders under `workflows/<slug>/`.
- **100% deterministic core:** Recording, event coalescing, secret redaction, perceptual hashing, and upcoming `.md`/`.html`/`.docx`/`.py` exports require **zero paid APIs**. Optional BYOK LLM prose polishing is strictly opt-in.
- **Fault-isolated hybrid engine:** Windows UIA calls into legacy Win32/MFC/ERP apps can hang. Keeping `DeskFlow.Sidecar.exe` in an isolated child process lets Python enforce hard per-call timeouts and silently kill/restart it without crashing the orchestrator or future Studio UI.
- **Lean native footprint:** Single-file Release sidecar is **0.97 MB** (`win-x64`, framework-dependent) with **~34.5 MB working set / ~8.8 MB private RAM** when idle — and **0 MB** when stopped by the idle auto-shutdown watchdog.

---

## Architecture Overview

```text
+------------------------------------------------------------------------+
|  Studio UI (React 18 + TS + Tailwind, flat dark mode)  [Milestone 5]   |
|  HTTP REST + WebSocket  <--->  FastAPI (server.py)                     |
+------------------------------------------------------------------------+
                                    |
                                    v
+------------------------------------------------------------------------+
|  Python Core Engine (engine/deskflow/)                                 |
|  - schema.py        : Pydantic v2 Canonical Workflow IR [Done]         |
|  - sidecar_client.py: Async JSON-RPC 2.0 supervisor     [Done]         |
|  - coalescer.py     : Keystroke merge & noise pruning   [Done]         |
|  - capture.py       : mss + Pillow, blur & dHash        [Done]         |
|  - cli_smoke.py     : Live ping & cursor inspector      [Done]         |
|  - record_cli.py    : Live desktop recorder CLI         [Done]         |
|  - web_bridge.py    : Playwright / CDP tab bridge       [Milestone 3]  |
|  - runner.py        : Hybrid playback, CSV, gates       [Milestone 3]  |
|  - docgen.py        : .md / .html / .docx / Mermaid     [Milestone 4]  |
|  - codegen.py       : Standalone Python exporter        [Milestone 4]  |
+------------------------------------------------------------------------+
                 |                                      |
   stdio JSON-RPC 2.0 (NDJSON)                   CDP / Playwright
                 v                                      v
+-------------------------------+       +--------------------------------+
| C# .NET 8 Windows Sidecar     |       | Chromium / Edge / Brave        |
| (sidecar/DeskFlow.Sidecar.exe)|       | (remote debugging port)        |
| - FlaUI.UIA3 + Win32 Hooks    |       | - ARIA / data-testid / CSS     |
| - STA Worker + Msg Pump       |       |                                |
| - Workstation GC (0.97 MB)    |       |                                |
+-------------------------------+       +--------------------------------+
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the full ADR covering IPC framing, error codes, threading, failure modes, and memory/packaging strategy.

---

## Features & Work Completed

### Milestone 1 — Architecture ADR, Workflow IR & C# Desktop Sidecar (`Done`)

- **Architecture Decision Record ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md))**
  - Documents the stdio JSON-RPC 2.0 NDJSON IPC protocol, Canonical Workflow IR, multi-selector scoring rules (Desktop & Web), threading model (STA UIA worker + dedicated Win32 hook message pump), timeout/restart recovery, failure modes, and memory/packaging strategy.
- **Canonical Workflow IR ([engine/deskflow/schema.py](engine/deskflow/schema.py))**
  - Pydantic v2 models: `Workflow`, `Step`, `Selector`, `Bounds`, `RedactionBox`, `AppContext`, `StepPolicy`, and `WorkflowMetadata`.
  - Automatically keeps `selectors` sorted descending by `score` and `steps` sorted by `order`.
  - Enforces valid filesystem slugs and `0.0–1.0` selector score bounds.
  - `Workflow.save()` / `Workflow.load()` persist `workflows/<slug>/workflow.json` and automatically create `screenshots/` and `runs/`.
- **Async Sidecar Supervisor ([engine/deskflow/sidecar_client.py](engine/deskflow/sidecar_client.py))**
  - Manages `DeskFlow.Sidecar.exe` over newline-delimited JSON-RPC 2.0 (`stdin`/`stdout`), isolating logs strictly to `stderr`.
  - Hard per-call timeout (`asyncio.wait_for`) that terminates and automatically restarts a hung/crashed sidecar.
  - Ignores stray malformed stdout lines instead of crashing the reader loop.
  - Supports pushed recording notifications (`event.click`, `event.key`, `event.hotkey`) via listener callbacks.
  - Typed helpers: `ping`, `inspect_point`, `start_recording`, `stop_recording`, `execute_step`, `check_selector`.
- **C# `.NET 8` Windows Desktop Sidecar ([sidecar/](sidecar/))**
  - [Program.cs](sidecar/Program.cs): Enables `PER_MONITOR_AWARE_V2` DPI awareness, runs a dedicated `ApartmentState.STA` worker queue for FlaUI/COM safety, and handles graceful shutdown.
  - [Protocol.cs](sidecar/Protocol.cs): UTF-8 (no BOM) NDJSON transport, thread-safe stdout writer lock, stderr-only structured logger, and typed DTOs.
  - [Inspector.cs](sidecar/Inspector.cs): Safe UIA property extraction, `IsPassword` detection, process/window resolution, and ranked multi-selector generation.
  - [Recorder.cs](sidecar/Recorder.cs): Global `WH_MOUSE_LL` and `WH_KEYBOARD_LL` hooks on a dedicated Win32 message-pump thread emitting `event.click`, `event.key`, and `event.hotkey`.
  - [Player.cs](sidecar/Player.cs): Window activation (`SW_RESTORE` + `SetForegroundWindow`), ranked selector fallback lookup, `check_selector`, and `click`/`double_click`/`right_click`/`type`/`hotkey`/`select`.
- **Live CLI Smoke Test ([engine/deskflow/cli_smoke.py](engine/deskflow/cli_smoke.py))**
  - Pings the compiled sidecar and inspects the UI element under the current mouse cursor (or `--x` / `--y`).

### Milestone 2 — Global Recorder, Coalescer, Redaction & Hardening (`Done`)

- **Deterministic Event Coalescer ([engine/deskflow/coalescer.py](engine/deskflow/coalescer.py))**
  - Merges consecutive printable keystrokes (with `Backspace` editing) into a single `type` step.
  - Promotes rapid duplicate left-clicks (`<= 500ms`, `<= 8px`) into `double_click`.
  - Drops noise: standalone modifier presses (`Shift`, `Control`, `Alt`, `Win`, locks) and middle-clicks.
  - Preserves password security: `is_password=True` produces `is_secret=True`, `value=""`, and redacted descriptions (`Type secret into ...`).
  - Groups consecutive steps sharing the same `(process_name, window_title, url)` via `group_steps_by_context()`.
- **Screenshot Capture, Annotation & PII Redaction ([engine/deskflow/capture.py](engine/deskflow/capture.py))**
  - Multi-monitor virtual-desktop capture via `mss` + `Pillow`.
  - Draws flat high-contrast bounding-box highlights and numbered step badges (no gradients or drop shadows).
  - Auto-blurs (`GaussianBlur` + `SECRET` badge) password regions in **both** raw and annotated screenshots.
  - Applies user-defined `manual_redactions` boxes (`REDACTED` badge).
  - Saves cropped padded element thumbnails (`screenshot_thumb`) and deterministic 64-bit difference hashes (`anchor_phash` via `compute_dhash` / `hamming_distance`) for future visual-drift checks.
- **Live Desktop Recorder CLI ([engine/deskflow/record_cli.py](engine/deskflow/record_cli.py))**
  - Connects `SidecarClient` + `EventCoalescer` + `capture.py` into a runnable CLI.
  - Live terminal feedback for every `Click`, `Key`, and `Hotkey` (prints `• (secret)` for passwords — never logs secret characters).
  - Prints a clean coalesced step summary right after saving `workflow.json`.
- **Enhancements & Hardening Folded In**
  - **`uia_path` playback parity ([Player.cs](sidecar/Player.cs)):** Added `ResolveUiaPath()` tree walking so legacy Win32 controls without `AutomationId`/`Name` can be replayed deterministically.
  - **UIPI / elevated window detection ([Inspector.cs](sidecar/Inspector.cs), [schema.py](engine/deskflow/schema.py)):** Checks target process elevation (`OpenProcessToken` / `TokenElevation`) and exposes `app_context.is_elevated`.
  - **Hardened Win32 keystroke capture ([Recorder.cs](sidecar/Recorder.cs)):** Replaced per-thread `GetKeyboardState()` with `GetAsyncKeyState` + `GetKeyState(VK_CAPITAL)` + foreground `GetKeyboardLayout` + `ToUnicodeEx(..., 0x04, layout)` (preserves OS dead-key state on Windows 10/11), plus a safe ASCII fallback.
- **Zero-Compromise RAM Optimizations**
  - **Workstation GC & heap return ([DeskFlow.Sidecar.csproj](sidecar/DeskFlow.Sidecar.csproj)):** Configured `ServerGarbageCollection=false`, `ConcurrentGarbageCollection=true`, `RetainVMGarbageCollection=false`, and `TieredPGO=true`.
  - **`FindFirstDescendant` on playback ([Player.cs](sidecar/Player.cs)):** Uses `FindFirstDescendant` during `execute_step` (avoids allocating full descendant arrays on huge Electron/browser windows) while keeping `FindAllDescendants` in `check_selector` for accurate `match_count`.
  - **Idle auto-shutdown ([sidecar_client.py](engine/deskflow/sidecar_client.py)):** Optional `idle_timeout_s` shuts down the sidecar when idle and not recording, transparently respawning it on the next RPC call.
  - **Explicit image cleanup ([capture.py](engine/deskflow/capture.py)):** Closes intermediate Pillow `Image` objects and skips redundant RGB copies so full-screen buffers are released immediately.

### Demo Fixture ([workflows/demo/workflow.json](workflows/demo/workflow.json))
- Includes a tracked 5-step ERP Sign-In demo workflow demonstrating `click` + coalesced `type` + auto-blurred `is_secret` password input + thumbnails + perceptual hashes.

---

## Multi-Selector Scoring Rules

DeskFlow never relies on a single brittle selector. Every inspected or recorded element emits a ranked list sorted descending by `score` (`0.0` to `1.0`).

### Desktop (Windows UIA via `FlaUI.UIA3` — Implemented)

| Strategy | Score | Notes |
| :--- | :---: | :--- |
| `automation_id` | `0.95` | Downgraded to `0.50` if GUID-like or long numeric ID (`> 6` digits) |
| `control_type+name` | `0.85` | e.g. `Button[name="Save"]` |
| `name` | `0.70` | Accessible element name |
| `class_name+control_type` | `0.55` | e.g. `RichEditD2DPT::Document` |
| `uia_path` | `0.45` | Structural path from top-level window (e.g. `Window/Pane[0]/Button[2]`) |
| `bounds_ratio` | `0.25` | Normalized relative window coordinates (`rx,ry`) as last-resort fallback |

### Web (Playwright / CDP — Milestone 3)

| Strategy | Score |
| :--- | :---: |
| `data_testid` | `0.95` |
| `aria_role_name` | `0.90` |
| `id` | `0.85` |
| `label` | `0.80` |
| `css` | `0.60` |
| `xpath` | `0.40` |

---

## Measured Footprint (Current Release Build)

| Metric | Value |
| :--- | :--- |
| Single-file Release sidecar (`sidecar/dist/DeskFlow.Sidecar.exe`) | **`0.97 MB`** (`win-x64`, framework-dependent) |
| Idle working set RAM (sidecar running) | **`34.54 MB`** |
| Idle private memory (sidecar running) | **`8.80 MB`** |
| Idle RAM after `idle_timeout_s` shutdown | **`0 MB`** (auto-respawns on next call) |

---

## Repository Structure

```text
deskflow/
├── docs/
│   └── ARCHITECTURE.md          # ADR: IPC protocol, Workflow IR, scoring, threading & memory
├── sidecar/                     # C# / .NET 8 Windows Desktop Sidecar (stdio JSON-RPC)
│   ├── DeskFlow.Sidecar.csproj  # FlaUI.UIA3 + Workstation GC + win-x64 single-file config
│   ├── Program.cs               # DPI awareness, STA worker loop & JSON-RPC dispatch
│   ├── Protocol.cs              # NDJSON transport, stderr logger & DTOs
│   ├── Inspector.cs             # UIA inspection, selector scoring & UIPI elevation check
│   ├── Recorder.cs              # Win32 global hooks + hardened ToUnicodeEx key capture
│   └── Player.cs                # Window activation, FindFirstDescendant & uia_path playback
├── engine/                      # Python 3.12+ Core Orchestrator
│   ├── pyproject.toml
│   ├── deskflow/
│   │   ├── schema.py            # Pydantic v2 Canonical Workflow IR
│   │   ├── sidecar_client.py    # Async JSON-RPC supervisor + timeout/restart + idle shutdown
│   │   ├── coalescer.py         # Keystroke merge, double-click promotion, grouping
│   │   ├── capture.py           # mss + Pillow capture, badges, blur redaction & dHash
│   │   ├── cli_smoke.py         # Live ping + cursor inspector CLI
│   │   └── record_cli.py        # Live desktop recorder CLI with live keystroke output
│   └── tests/
│       ├── mock_sidecar.py      # Mock JSON-RPC 2.0 sidecar for deterministic tests
│       ├── test_schema.py
│       ├── test_sidecar_client.py
│       ├── test_coalescer.py
│       └── test_capture.py
├── workflows/
│   └── demo/                    # Tracked 5-step demo workflow fixture + screenshots
├── .gitignore
└── README.md
```

---

## Prerequisites

- **Windows 10 / 11 (x64)**
- **.NET 8+ SDK** (`dotnet --version`)
- **Python 3.12+** (`python --version`) with `pydantic`, `PyYAML`, `mss`, `Pillow`, and `pytest`
- **Node.js** (needed starting in Milestone 5 for the React Studio UI)

---

## Quickstart (Windows PowerShell)

### 1. Build / Publish the C# Sidecar

Debug build:
```powershell
dotnet build sidecar --nologo
```

Single-file Release build (`0.97 MB`, Workstation GC):
```powershell
dotnet publish sidecar -c Release -r win-x64 --self-contained false -p:PublishSingleFile=true -o sidecar/dist --nologo
```

### 2. Run the Python Unit Test Suite

```powershell
cd engine
python -m pytest -v
```

Currently **19 unit tests** cover:
- Workflow IR round-trip persistence, slug validation, and selector sorting/bounds (`test_schema.py`)
- JSON-RPC `ping`, `inspect_point`, notifications, typed RPC errors, malformed stdout resilience, timeout/auto-restart, `execute_step`/`check_selector`, and idle auto-shutdown/respawn (`test_sidecar_client.py`)
- Keystroke coalescing, `Backspace`, password masking, `double_click` promotion, noise pruning, and window grouping (`test_coalescer.py`)
- Raw/annotated/thumbnail creation, `dHash` stability, secret blurring in both raw and annotated images, and manual redactions (`test_capture.py`)

### 3. Live Desktop Inspection Smoke Test

Move your mouse over any desktop button, input field, or window and run:
```powershell
cd engine
python -m deskflow.cli_smoke
```

Or inspect a specific screen coordinate:
```powershell
python -m deskflow.cli_smoke --x 500 --y 300
```

### 4. Record a Live Desktop Workflow

```powershell
cd engine
python -m deskflow.record_cli --slug notepad-test --name "Notepad Test" --max-steps 2
```

- Records global clicks + keystrokes into `workflows/<slug>/workflow.json`.
- Use `--max-steps 0 --duration 15` to stop after a fixed time, or press `Ctrl+C`.
- Tip: For typing tests, click inside Notepad → type `hello world` → click elsewhere; the coalescer produces a single `type` step with `value='hello world'`. *(Clicks inside web browser viewports like Brave/Edge/Chrome show up as a single pane until Milestone 3 adds the CDP/Playwright Web Bridge.)*

---

## Roadmap

- [x] **Milestone 1** — Architecture ADR, Canonical Workflow IR (`schema.py`), C# `.NET 8` UIA sidecar, async `SidecarClient`, and live smoke test.
- [x] **Milestone 2** — Global desktop recorder (`record_cli.py`), deterministic event coalescer (`coalescer.py`), screenshot annotation + secret redaction + `dHash` anchors (`capture.py`), `uia_path` playback, UIPI elevation detection, hardened `ToUnicodeEx` keystroke capture, and zero-compromise RAM optimizations.
- [ ] **Milestone 3** — Web Bridge (CDP/Playwright `web_bridge.py`) & Hybrid Playback Engine (`runner.py`: selector fallback, smart waits, CSV/Excel `{{variable}}` loops, `human_gate` pause/resume, visual-drift warnings, before/after failure screenshots).
- [ ] **Milestone 4** — Deterministic Auto-Documentation Suite (`docgen.py`: `.md` + Mermaid, standalone `.html`, enterprise `.docx` PDD, execution audit reports) & standalone Python exporter (`codegen.py`).
- [ ] **Milestone 5** — FastAPI + WebSocket backend (`server.py`), flat dark-mode React/Vite/Tailwind Studio UI (`studio/`), native Edge WebView2 / `--app=` desktop shell, and one-click `start.bat`.

---

## License

Open-source under the **MIT License**.
