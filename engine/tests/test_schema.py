"""Unit tests for the Canonical Workflow IR (deskflow.schema)."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from deskflow.schema import AppContext, Bounds, RedactionBox, Selector, Step, StepPolicy, Workflow


def test_selectors_sorted_descending() -> None:
    step = Step(
        order=1,
        target_type="desktop",
        action="click",
        selectors=[
            Selector(strategy="uia_path", value="Window/Button[0]", score=0.45),
            Selector(strategy="automation_id", value="btnSave", score=0.95),
            Selector(strategy="name", value="Save", score=0.70),
        ],
    )
    assert [s.strategy for s in step.selectors] == ["automation_id", "name", "uia_path"]


def test_workflow_roundtrip_save_and_load(tmp_path: Path) -> None:
    wf = Workflow(
        slug="invoice-entry",
        name="Invoice Entry",
        description="Enters invoice data from CSV into desktop ERP.",
        variables={"invoice_no": "INV-1001"},
        steps=[
            Step(
                order=2,
                target_type="desktop",
                action="type",
                app_context=AppContext(process_name="erp", window_title="ERP - Invoices"),
                selectors=[Selector(strategy="automation_id", value="txtInvoice", score=0.95)],
                value="{{invoice_no}}",
                bounds=Bounds(x=100, y=200, width=220, height=28),
                manual_redactions=[RedactionBox(x=10, y=10, w=50, h=20)],
                description="Type invoice number",
                policy=StepPolicy(timeout_ms=5000, retries=2, on_error="pause_human"),
            ),
            Step(
                order=1,
                target_type="web",
                action="navigate",
                app_context=AppContext(process_name="msedge", window_title="Portal", url="https://example.local"),
                description="Open portal",
            ),
        ],
    )

    saved_path = wf.save(tmp_path)
    assert saved_path == tmp_path / "invoice-entry" / "workflow.json"
    assert (tmp_path / "invoice-entry" / "screenshots").is_dir()
    assert (tmp_path / "invoice-entry" / "runs").is_dir()

    loaded = Workflow.load(saved_path)
    assert loaded.slug == "invoice-entry"
    assert [s.order for s in loaded.steps] == [1, 2]
    assert loaded.steps[1].value == "{{invoice_no}}"
    assert loaded.steps[1].policy.on_error == "pause_human"


def test_invalid_slug_rejected() -> None:
    with pytest.raises(ValidationError):
        Workflow(slug="bad slug with spaces!", name="Bad")


def test_selector_score_bounds() -> None:
    with pytest.raises(ValidationError):
        Selector(strategy="automation_id", value="x", score=1.5)
