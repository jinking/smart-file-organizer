"""Client for the user-authorized PaddleOCR-VL cloud API (PDF OCR path).

The API token is read from environment or the local 0600 credentials file and
is never logged, persisted in the repository, or included in reports.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

import requests

from backend.config import AppConfig, load_credential


class OCRCloudError(Exception):
    def __init__(self, message: str, code: str = "OCR_CLOUD_FAILED") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class OcrCloudResult:
    pages: list[str] = field(default_factory=list)
    job_id: str = ""
    model: str = ""
    elapsed_s: float = 0.0
    raw_page_count: int = 0


class PaddleOCRCloudClient:
    def __init__(self, cfg: AppConfig, token: str | None = None) -> None:
        self.cfg = cfg
        self._token = token or load_credential(cfg.ocr_cloud.token_env, cfg.credentials_path)

    @property
    def available(self) -> bool:
        return bool(self._token)

    def _headers(self) -> dict[str, str]:
        if not self._token:
            raise OCRCloudError("PaddleOCR cloud token is not configured", code="OCR_CLOUD_NO_TOKEN")
        return {"Authorization": f"bearer {self._token}"}

    def recognize_file(self, file_path: str | Path) -> OcrCloudResult:
        path = Path(file_path)
        if not path.is_file():
            raise OCRCloudError(f"file not found: {path}", code="OCR_CLOUD_BAD_INPUT")
        with path.open("rb") as fh:
            return self.recognize_fileobj(fh, path.name)

    def recognize_fileobj(self, fileobj: BinaryIO, filename: str) -> OcrCloudResult:
        """Same as recognize_file but reads from an already opened binary stream."""
        cfg = self.cfg.ocr_cloud
        optional_payload = {
            "useDocOrientationClassify": False,
            "useDocUnwarping": False,
            "useChartRecognition": False,
        }
        t0 = time.monotonic()
        try:
            resp = requests.post(
                cfg.base_url,
                headers=self._headers(),
                data={"model": cfg.model, "optionalPayload": json.dumps(optional_payload)},
                files={"file": (filename, fileobj)},
                timeout=cfg.timeout_s,
            )
        except requests.RequestException as exc:
            raise OCRCloudError(f"submit failed: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise OCRCloudError(f"submit HTTP {resp.status_code}")
        try:
            job_id = resp.json()["data"]["jobId"]
        except (ValueError, KeyError) as exc:
            raise OCRCloudError("unexpected submit response") from exc

        deadline = time.monotonic() + cfg.max_poll_s
        result_url = None
        while True:
            if time.monotonic() > deadline:
                raise OCRCloudError("poll timeout", code="OCR_CLOUD_TIMEOUT")
            try:
                jr = requests.get(f"{cfg.base_url}/{job_id}", headers=self._headers(), timeout=cfg.timeout_s)
            except requests.RequestException as exc:
                raise OCRCloudError(f"poll failed: {type(exc).__name__}") from exc
            if jr.status_code != 200:
                raise OCRCloudError(f"poll HTTP {jr.status_code}")
            data = jr.json().get("data", {})
            state = data.get("state")
            if state == "done":
                result_url = (data.get("resultUrl") or {}).get("jsonUrl")
                if not result_url:
                    raise OCRCloudError("missing result url")
                break
            if state == "failed":
                raise OCRCloudError(f"job failed: {data.get('errorMsg', 'unknown')}")
            time.sleep(cfg.poll_interval_s)

        try:
            rr = requests.get(result_url, timeout=cfg.timeout_s)
        except requests.RequestException as exc:
            raise OCRCloudError(f"result download failed: {type(exc).__name__}") from exc
        if rr.status_code != 200:
            raise OCRCloudError(f"result HTTP {rr.status_code}")
        pages: list[str] = []
        for line in rr.text.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            for pr in obj.get("result", {}).get("layoutParsingResults", []):
                pages.append(pr.get("markdown", {}).get("text", ""))
        return OcrCloudResult(
            pages=pages,
            job_id=str(job_id),
            model=cfg.model,
            elapsed_s=round(time.monotonic() - t0, 2),
            raw_page_count=len(pages),
        )
