"""Canonical Workflow IR (Pydantic v2) for DeskFlow.

All workflows are stored as Git-friendly JSON under:
    workflows/<slug>/workflow.json
alongside screenshots/ and runs/.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


TargetType = Literal["desktop", "web", "wait", "human_gate", "assert"]

ActionType = Literal[
    "click",
    "double_click",
    "right_click",
    "type",
    "hotkey",
    "select",
    "navigate",
    "wait_for_file",
    "wait_for_element",
    "pause_human",
]

OnErrorPolicy = Literal["fail", "skip", "pause_human"]


class Selector(BaseModel):
    """A single ranked selector candidate for locating a UI element."""

    strategy: str = Field(..., min_length=1, description="e.g. automation_id, control_type+name, aria_role_name, css")
    value: str = Field(..., min_length=1)
    score: float = Field(..., ge=0.0, le=1.0, description="Confidence/resilience score from 0.0 to 1.0")


class Bounds(BaseModel):
    """Bounding box in physical screen coordinates."""

    x: int = 0
    y: int = 0
    width: int = Field(0, ge=0)
    height: int = Field(0, ge=0)


class RedactionBox(BaseModel):
    """Manual blur/redaction rectangle defined relative to a screenshot."""

    x: int = Field(..., ge=0)
    y: int = Field(..., ge=0)
    w: int = Field(..., ge=1)
    h: int = Field(..., ge=1)


class AppContext(BaseModel):
    """Application/window context in which a step was recorded or runs."""

    process_name: str = ""
    window_title: str = ""
    url: Optional[str] = None
    is_elevated: bool = False


class StepPolicy(BaseModel):
    """Execution retry and failure-handling policy for a step."""

    timeout_ms: int = Field(10000, ge=100, le=300000)
    retries: int = Field(1, ge=0, le=10)
    on_error: OnErrorPolicy = "fail"


class Step(BaseModel):
    """Canonical representation of a single workflow step."""

    id: str = Field(default_factory=lambda: f"step_{uuid.uuid4().hex[:8]}")
    order: int = Field(..., ge=0)
    target_type: TargetType
    action: ActionType
    app_context: AppContext = Field(default_factory=AppContext)
    selectors: list[Selector] = Field(default_factory=list)
    value: Optional[str] = None
    is_secret: bool = False
    bounds: Bounds = Field(default_factory=Bounds)
    screenshot_raw: Optional[str] = None
    screenshot_annotated: Optional[str] = None
    screenshot_thumb: Optional[str] = None
    anchor_phash: Optional[str] = None
    manual_redactions: list[RedactionBox] = Field(default_factory=list)
    description: str = ""
    policy: StepPolicy = Field(default_factory=StepPolicy)

    @field_validator("selectors")
    @classmethod
    def sort_selectors_desc(cls, selectors: list[Selector]) -> list[Selector]:
        """Always keep selectors ranked descending by score."""
        return sorted(selectors, key=lambda s: s.score, reverse=True)


class WorkflowMetadata(BaseModel):
    """High-level metadata for documentation and audit exports."""

    author: str = ""
    version: str = "1.0.0"
    tags: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class Workflow(BaseModel):
    """Canonical root document saved at workflows/<slug>/workflow.json."""

    schema_version: str = "1.0"
    id: str = Field(default_factory=lambda: f"wf_{uuid.uuid4().hex[:8]}")
    slug: str = Field(..., min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
    name: str = Field(..., min_length=1)
    description: str = ""
    variables: dict[str, str] = Field(default_factory=dict)
    metadata: WorkflowMetadata = Field(default_factory=WorkflowMetadata)
    steps: list[Step] = Field(default_factory=list)

    @field_validator("steps")
    @classmethod
    def sort_steps_by_order(cls, steps: list[Step]) -> list[Step]:
        return sorted(steps, key=lambda s: s.order)

    def save(self, base_dir: Path | str = "workflows") -> Path:
        """Persist workflow.json and ensure screenshots/ and runs/ folders exist."""
        wf_dir = Path(base_dir) / self.slug
        (wf_dir / "screenshots").mkdir(parents=True, exist_ok=True)
        (wf_dir / "runs").mkdir(parents=True, exist_ok=True)
        self.metadata.updated_at = datetime.now(timezone.utc).isoformat()
        wf_path = wf_dir / "workflow.json"
        wf_path.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        return wf_path

    @classmethod
    def load(cls, path: Path | str) -> "Workflow":
        """Load a Workflow from a workflow.json file path or workflow directory."""
        p = Path(path)
        if p.is_dir():
            p = p / "workflow.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        return cls.model_validate(data)
