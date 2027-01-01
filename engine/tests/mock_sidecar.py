"""Mock JSON-RPC 2.0 sidecar used by pytest unit tests."""

from __future__ import annotations

import json
import os
import sys
import time


def send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if method == "ping":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"status": "ok", "version": "mock-1.0", "pid": os.getpid(), "dpi_awareness": "per_monitor_v2"},
            })
        elif method == "inspect_point":
            x = int(params.get("x", 0))
            y = int(params.get("y", 0))
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "app_context": {"process_name": "notepad", "window_title": "Untitled - Notepad", "url": None},
                    "name": "Text Editor",
                    "automation_id": "15",
                    "control_type": "Document",
                    "class_name": "RichEditD2DPT",
                    "is_password": False,
                    "bounds": {"x": x, "y": y, "width": 400, "height": 300},
                    "selectors": [
                        {"strategy": "automation_id", "value": "15", "score": 0.95},
                        {"strategy": "control_type+name", "value": "Document[name=\"Text Editor\"]", "score": 0.85},
                    ],
                },
            })
        elif method == "start_recording":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"recording": True}})
            send({
                "jsonrpc": "2.0",
                "method": "event.click",
                "params": {
                    "timestamp": "2027-01-01T00:00:00Z",
                    "button": "left",
                    "click_count": 1,
                    "x": 120,
                    "y": 240,
                },
            })
        elif method == "stop_recording":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"recording": False}})
        elif method == "execute_step":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "ok": True,
                    "matched_selector": (params.get("selectors") or [{}])[0],
                    "bounds": {"x": 10, "y": 20, "width": 100, "height": 30},
                    "elapsed_ms": 12,
                },
            })
        elif method == "check_selector":
            send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "found": True,
                    "matched_selector": (params.get("selectors") or [{}])[0],
                    "bounds": {"x": 10, "y": 20, "width": 100, "height": 30},
                    "match_count": 1,
                },
            })
        elif method == "hang":
            time.sleep(10)
            send({"jsonrpc": "2.0", "id": req_id, "result": {"late": True}})
        elif method == "noise_then_ping":
            sys.stdout.write("NON-JSON DEBUG LINE\n")
            sys.stdout.flush()
            send({"jsonrpc": "2.0", "id": req_id, "result": {"status": "ok"}})
        elif method == "fail":
            send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32001, "message": "Element not found"}})
        elif method == "shutdown":
            send({"jsonrpc": "2.0", "id": req_id, "result": {"ok": True}})
            break
        else:
            send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


if __name__ == "__main__":
    main()
