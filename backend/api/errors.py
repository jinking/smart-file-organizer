"""API error type and mapping of core exceptions to HTTP status codes."""
from __future__ import annotations

from typing import Any


class ApiError(Exception):
    """An error that maps directly to an HTTP response body {code,message,details,request_id}."""

    def __init__(self, status_code: int, code: str, message: str, details: Any = None) -> None:
        super().__init__(f"{code}: {message}")
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.details = details

    def to_dict(self, request_id: str | None = None) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "details": self.details if self.details is not None else {},
            "request_id": request_id,
        }


_CLASSIFICATION_CONFLICT = {
    "REVISION_CONFLICT",
    "TAXONOMY_STALE",
    "TAXONOMY_NOT_CONFIRMED",
    "TAXONOMY_INVALID",
    "ANALYSIS_NOT_COMPLETE",
    "INCOMPLETE_DECISIONS",
    "UNRESOLVED_REVIEW",
    "INVALID_REVIEW_STATE",
    "NAME_CONFLICT",
    "PLAN_SCHEMA_INVALID",
    "TARGET_EXISTS",
}


def status_for_classification(code: str) -> int:
    if code.endswith("_NOT_FOUND"):
        return 404
    if code in _CLASSIFICATION_CONFLICT:
        return 409
    if code == "REMOTE_CONSENT_REQUIRED":
        return 403
    if code == "LLM_API_KEY_MISSING":
        return 503
    return 422


_EXECUTION_CONFLICT = {
    "APPROVAL_STALE",
    "APPROVAL_CONSUMED",
    "REVISION_CONFLICT",
    "TARGET_EXISTS",
    "UNRESOLVED_REVIEW",
    "RECOVERY_REQUIRED",
    "INVALID_EXECUTION_STATE",
    "SOURCE_CHANGED",
    "INSUFFICIENT_SPACE",
}


def status_for_execution(code: str) -> int:
    if code.endswith("_NOT_FOUND"):
        return 404
    if code in ("APPROVAL_REQUIRED", "CSRF_INVALID", "ORIGIN_REJECTED", "PATH_OUT_OF_SCOPE"):
        return 403
    if code in _EXECUTION_CONFLICT:
        return 409
    if code in ("INVALID_SCHEMA", "PLAN_SCHEMA_INVALID", "TEMP_EXISTS", "TEMP_VERIFY_FAILED", "VERIFY_FAILED"):
        return 422
    if code.startswith("IO_ERROR"):
        return 500
    return 422


def status_for_task(code: str) -> int:
    if code in ("SOURCE_NOT_FOUND", "TASK_NOT_FOUND"):
        return 404
    return 422
