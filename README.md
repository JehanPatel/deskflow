# DeskFlow

Open-source, local-first **Hybrid Windows Desktop + Web Automation Engine & Auto-Documentation Studio**.

- **Zero database:** Workflows, screenshots, and run reports live as Git-friendly JSON + local folders under `workflows/<slug>/`.
- **Zero paid APIs required:** Recording, playback, coalescing, redaction, and doc exports are 100% deterministic.
- **Fault-isolated hybrid architecture:** Python core orchestrator + compiled C# `.NET 8` Windows desktop sidecar (`FlaUI.UIA3` + Win32 hooks) over stdio JSON-RPC 2.0.

## Roadmap Status
- [x] **Milestone 1** — Architecture ADR ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)), Canonical Workflow IR (`schema.py`), C# `.NET 8` sidecar (`Inspector`, `Recorder`, `Player`), `SidecarClient` with timeout/auto-restart, live CLI smoke test.
- [x] **Milestone 2** — Global desktop recorder (`record_cli.py`), deterministic event coalescer (`coalescer.py`), screenshot annotation + secret redaction + perceptual-hash anchors (`capture.py`), plus `uia_path` playback, UIPI `is_elevated` detection, hardened `ToUnicodeEx` keystroke capture, and zero-compromise RAM optimizations (`0.97 MB` single-file sidecar, idle auto-shutdown).
- [ ] **Milestone 3** — Web Bridge (CDP/Playwright) & Hybrid Playback Engine (`web_bridge.py`, `runner.py`).
- [ ] **Milestone 4** — Deterministic Auto-Documentation Suite (`.md`, `.html`, `.docx` PDD, Mermaid) & standalone Python exporter (`docgen.py`, `codegen.py`).
- [ ] **Milestone 5** — FastAPI server, React flat dark-mode Studio UI, WebView2 desktop shell, and `start.bat`.

## Quickstart (Windows PowerShell)

### 1. Build / Publish the C# Sidecar
```powershell
dotnet build sidecar --nologo
dotnet publish sidecar -c Release -r win-x64 --self-contained false -p:PublishSingleFile=true -o sidecar/dist --nologo
```

### 2. Run Unit Tests
```powershell
cd engine
python -m pytest -v
```

### 3. Live Desktop Inspection Smoke Test
```powershell
cd engine
python -m deskflow.cli_smoke
```

### 4. Record a Live Desktop Workflow
```powershell
cd engine
python -m deskflow.record_cli --slug my-demo --name "My Demo" --max-steps 5
```

## License
MIT (open-source).
