"""Versioned prompt resources (split from specs/prompts.md; version = content SHA-256 prefix)."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

_PROMPT_FILES = {
    "P01_profile": "P01_profile.md",
    "P02_taxonomy": "P02_taxonomy.md",
    "P03_classify": "P03_classify.md",
    "P04_supplement": "P04_supplement.md",
}


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    text: str
    version: str  # e.g. P01_profile@ab12cd34ef56


@lru_cache(maxsize=16)
def load_prompt(name: str) -> PromptTemplate:
    filename = _PROMPT_FILES.get(name)
    if filename is None:
        raise KeyError(f"unknown prompt: {name}")
    path = PROMPTS_DIR / filename
    text = path.read_text(encoding="utf-8").strip() + "\n"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return PromptTemplate(name=name, text=text, version=f"{name}@{digest}")


def list_prompts() -> list[PromptTemplate]:
    return [load_prompt(name) for name in _PROMPT_FILES]
