# DeskFlow (In Progress)

Open-source, local-first **Hybrid Windows Desktop + Web Automation Engine & Auto-Documentation Studio**.

- **Zero database:** Workflows, screenshots, and run reports live as Git-friendly JSON + local folders under `workflows/<slug>/`.
- **100% deterministic core:** Zero paid APIs required for recording, coalescing, redaction, or exports.
- **Fault-isolated hybrid engine:** Python core orchestrator + `0.97 MB` C# `.NET 8` Windows sidecar (`FlaUI.UIA3` + Win32 hooks).

## Documentation
Full documentation lives in the **[DeskFlow GitHub Wiki](https://github.com/JehanPatel/deskflow/wiki)**:
- [Features & Progress](https://github.com/JehanPatel/deskflow/wiki/Features-and-Progress)
- [Architecture](https://github.com/JehanPatel/deskflow/wiki/Architecture) *(source ADR: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md))*
- [Selector Scoring](https://github.com/JehanPatel/deskflow/wiki/Selector-Scoring)
- [RAM & Footprint](https://github.com/JehanPatel/deskflow/wiki/RAM-and-Footprint)
- [Quickstart](https://github.com/JehanPatel/deskflow/wiki/Quickstart)

## Roadmap
- [x] **Milestone 1** — Architecture ADR, Canonical Workflow IR, C# `.NET 8` sidecar, async `SidecarClient`, live smoke test.
- [x] **Milestone 2** — Global desktop recorder, event coalescer, screenshot redaction + `dHash` anchors, `uia_path` playback, UIPI detection, hardened `ToUnicodeEx` keystrokes, RAM optimizations.
- [ ] **Milestone 3** — Web Bridge (CDP/Playwright) & Hybrid Playback Engine.
- [ ] **Milestone 4** — Auto-Documentation Suite (`.md`, `.html`, `.docx`, Mermaid) & standalone Python exporter.
- [ ] **Milestone 5** — FastAPI server, React flat dark-mode Studio UI, WebView2 desktop shell, and `start.bat`.

## License
MIT
