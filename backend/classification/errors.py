"""Business errors for classification, review, naming and planning (analysis-only)."""
from __future__ import annotations

from typing import Any


class ClassificationError(Exception):
    def __init__(self, code: str, message: str, details: Any | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = details

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            out["details"] = self.details
        return out
