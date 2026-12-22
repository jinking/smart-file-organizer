"""Request models for the local API. Extra fields are rejected (INVALID_SCHEMA);
booleans and integers are strict so JSON strings like "yes" never satisfy an
explicit confirmation flag.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskCreateIn(StrictModel):
    source_root: str
    goal: str = ""
    # Explicit remote-processing consent checked in the UI form; stored on the task so
    # the subsequent analyze call keeps the user's choice (never inferred implicitly).
    consent_remote: StrictBool = False


class AnalyzeIn(StrictModel):
    revision: StrictInt
    consent_remote: StrictBool = False


class TaxonomyGenerateIn(StrictModel):
    revision: StrictInt
    user_goal: str | None = None


class TaxonomyEditIn(StrictModel):
    expected_revision: StrictInt
    primary_dimension: str | None = None
    rationale: str | None = None
    categories: list[dict[str, Any]] | None = None
    unresolved_file_ids: list[str] | None = None


class TaxonomyConfirmIn(StrictModel):
    revision: StrictInt
    taxonomy_version: StrictInt


class ClassifyIn(StrictModel):
    revision: StrictInt
    use_model: StrictBool = True


class ReviewPatchIn(StrictModel):
    revision: StrictInt
    action: str
    file_ids: list[str] | None = None
    category_id: str | None = None
    name: str | None = None


class NamingPolicyIn(StrictModel):
    revision: StrictInt
    templates: dict[str, list[str]] | None = None
    separator: str | None = None
    fallback_rules: dict[str, Any] | None = None
    limits: dict[str, Any] | None = None


class PlanCreateIn(StrictModel):
    revision: StrictInt
    target_root: str | None = None


class ConfirmIn(StrictModel):
    revision: StrictInt
    digest: str
    confirmation: StrictBool = False


class RemainingPlanIn(StrictModel):
    target_root: str | None = None


class CleanupIn(StrictModel):
    confirmation: StrictBool = False
