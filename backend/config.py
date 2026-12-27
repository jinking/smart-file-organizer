"""Application configuration (TOML + environment variables, never stores secrets)."""
from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def default_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "smart-file-organizer"
    return Path.home() / ".local" / "share" / "smart-file-organizer"


def default_credentials_path() -> Path:
    return Path.home() / ".config" / "smart-file-organizer" / "credentials.env"


@dataclass
class ExtractionConfig:
    markitdown_enabled: bool = True
    ocr_provider: str = "paddleocr_cloud"  # PaddleOCR-VL cloud API (user-provided script)
    ocr_page_budget: int = 4
    pdf_min_valid_chars: int = 100
    pdf_max_garbled_ratio: float = 0.05
    pdf_page_min_chars: int = 20
    max_file_size_bytes: int = 200 * 1024 * 1024
    max_text_bytes: int = 1_000_000
    # Concurrent extraction workers (I/O bound: OCR cloud polling, PDF parsing).
    max_workers: int = 4


@dataclass
class LLMConfig:
    # OpenAI-compatible chat completions (MiniMax M3.1 Flash by default).
    provider: str = "openai_compatible"
    model: str = "MiniMax-M3.1-Flash"
    base_url: str = "https://api.minimaxi.com/v1"
    api_key_env: str = "MINIMAX_API_KEY"
    # MiniMax M3.1 Flash always thinks and defaults to the "max" effort tier
    # when the field is omitted (~3.8k reasoning tokens / ~45 s per profile).
    # "medium" cuts latency ~3x while keeping schema/evidence quality; allowed
    # values: low | medium | high | xhigh | max. Empty string omits the field.
    reasoning_effort: str = "medium"
    input_token_budget: int = 2500
    # P2 finding: taxonomy drafts with 9-12 categories + reasoning reached ~7k
    # completion tokens; 8192 was truncated mid-JSON on real runs, so raise it.
    max_output_tokens: int = 16384
    # Taxonomy/classification calls on 15 profiles took 110-130 s end to end.
    timeout_s: float = 180.0
    max_retries: int = 3
    # Concurrent remote model calls (profiling / classification); each call is
    # 20-60 s of network latency, so running a few in parallel dominates.
    # 6 concurrent calls were observed to trigger MiniMax 429 on the default
    # plan (docs/12_P5_BLIND.md); 4 keeps a margin while staying parallel.
    max_concurrency: int = 4


@dataclass
class OCRCloudConfig:
    base_url: str = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
    model: str = "PaddleOCR-VL-1.8"
    token_env: str = "PADDLEOCR_API_TOKEN"
    timeout_s: float = 120.0
    poll_interval_s: float = 2.0
    max_poll_s: float = 300.0


@dataclass
class ClassificationConfig:
    # Structured-feature baseline first; thresholds are experiment values (docs/06).
    clustering_threshold: float = 0.62
    max_clustering_items: int = 1500
    max_taxonomy_depth: int = 3
    max_taxonomy_categories: int = 40
    max_candidates: int = 3
    rule_min_score: float = 0.15
    rule_margin: float = 0.12
    max_payload_profiles: int = 40
    summary_preview_chars: int = 180


@dataclass
class EmbeddingConfig:
    # Optional remote embedding is opt-in: requires enabled=true, a configured
    # model and explicit remote_embedding consent. Disabled by default (P2 dev
    # comparison did not justify enabling it; see docs/09).
    enabled: bool = False
    provider: str = "openai_compatible"
    model: str = ""
    base_url: str = ""
    api_key_env: str = "EMBEDDING_API_KEY"
    timeout_s: float = 30.0
    consent_scope: str = "remote_embedding"
    local_hash_dim: int = 256


@dataclass
class NamingConfig:
    max_component_length: int = 120
    max_path_length: int = 240


@dataclass
class AppConfig:
    data_dir: Path = field(default_factory=default_data_dir)
    credentials_path: Path = field(default_factory=default_credentials_path)
    # Directory *names* (not paths) excluded from scanning at any depth, e.g.
    # machine backups or app-private dumps that must not be organized or sent
    # to the remote model. Case-insensitive exact match on the entry name.
    scan_exclude_dir_names: list[str] = field(default_factory=list)
    extraction: ExtractionConfig = field(default_factory=ExtractionConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    ocr_cloud: OCRCloudConfig = field(default_factory=OCRCloudConfig)
    classification: ClassificationConfig = field(default_factory=ClassificationConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    naming: NamingConfig = field(default_factory=NamingConfig)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "organizer.sqlite"


def _apply_table(obj: Any, table: dict[str, Any]) -> None:
    for key, value in table.items():
        if hasattr(obj, key):
            setattr(obj, key, value)


def load_config(path: str | Path | None = None) -> AppConfig:
    cfg = AppConfig()
    candidate = Path(path).expanduser() if path else Path(
        os.environ.get("ORGANIZER_CONFIG", "configs/config.toml")
    )
    if candidate.is_file():
        with candidate.open("rb") as fh:
            raw = tomllib.load(fh)
        if "app" in raw:
            app_tbl = raw["app"]
            if "data_dir" in app_tbl:
                cfg.data_dir = Path(os.path.expanduser(app_tbl["data_dir"]))
            if "credentials_path" in app_tbl:
                cfg.credentials_path = Path(os.path.expanduser(app_tbl["credentials_path"]))
            if "scan_exclude_dir_names" in app_tbl:
                cfg.scan_exclude_dir_names = [str(x) for x in app_tbl["scan_exclude_dir_names"]]
        if "extraction" in raw:
            _apply_table(cfg.extraction, raw["extraction"])
        if "llm" in raw:
            _apply_table(cfg.llm, raw["llm"])
        if "ocr_cloud" in raw:
            _apply_table(cfg.ocr_cloud, raw["ocr_cloud"])
        if "classification" in raw:
            _apply_table(cfg.classification, raw["classification"])
        if "embedding" in raw:
            _apply_table(cfg.embedding, raw["embedding"])
        if "naming" in raw:
            _apply_table(cfg.naming, raw["naming"])
    env_data = os.environ.get("ORGANIZER_DATA_DIR")
    if env_data:
        cfg.data_dir = Path(os.path.expanduser(env_data))
    return cfg


def load_credential(env_name: str, credentials_path: Path | None = None) -> str | None:
    """Read a secret from environment first, then the local 0600 credentials file.

    Never log or return the value to reports.
    """
    value = os.environ.get(env_name)
    if value:
        return value.strip()
    path = credentials_path or default_credentials_path()
    try:
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                if key.strip() == env_name:
                    return val.strip().strip('"').strip("'")
    except OSError:
        return None
    return None
