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


@dataclass
class LLMConfig:
    # OpenAI-compatible chat completions (MiniMax M3.1 Flash by default).
    provider: str = "openai_compatible"
    model: str = "MiniMax-M3.1-Flash"
    base_url: str = "https://api.minimaxi.com/v1"
    api_key_env: str = "MINIMAX_API_KEY"
    input_token_budget: int = 2500
    max_output_tokens: int = 8192
    timeout_s: float = 60.0
    max_retries: int = 2


@dataclass
class OCRCloudConfig:
    base_url: str = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
    model: str = "PaddleOCR-VL-1.8"
    token_env: str = "PADDLEOCR_API_TOKEN"
    timeout_s: float = 120.0
    poll_interval_s: float = 2.0
    max_poll_s: float = 300.0


@dataclass
class AppConfig:
    data_dir: Path = field(default_factory=default_data_dir)
    credentials_path: Path = field(default_factory=default_credentials_path)
    extraction: ExtractionConfig = field(default_factory=ExtractionConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    ocr_cloud: OCRCloudConfig = field(default_factory=OCRCloudConfig)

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
        if "extraction" in raw:
            _apply_table(cfg.extraction, raw["extraction"])
        if "llm" in raw:
            _apply_table(cfg.llm, raw["llm"])
        if "ocr_cloud" in raw:
            _apply_table(cfg.ocr_cloud, raw["ocr_cloud"])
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
