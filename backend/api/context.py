"""Shared API context: thread-local SQLite stores, session registry, job manager."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from backend.config import AppConfig
from backend.security.session import LocalSessionStore
from backend.storage import Store


class StorePool:
    """One SQLite connection per thread (WAL + busy_timeout allow concurrent readers / one writer)."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._local = threading.local()

    def get(self) -> Store:
        store = getattr(self._local, "store", None)
        if store is None:
            store = Store(self.db_path)
            self._local.store = store
        return store

    def close_current(self) -> None:
        store = getattr(self._local, "store", None)
        if store is not None:
            store.close()
            self._local.store = None


@dataclass
class ApiContext:
    cfg: AppConfig
    stores: StorePool
    sessions: LocalSessionStore
    jobs: Any
    frontend_dist: Path | None = None
    provider_factory: Callable[[], Any] | None = None
    ocr_client_factory: Callable[[], Any] | None = None
    started_at: str = ""

    @property
    def store(self) -> Store:
        return self.stores.get()

    def make_provider(self) -> Any:
        if self.provider_factory is not None:
            return self.provider_factory()
        from backend.llm.provider import build_llm_provider

        return build_llm_provider(self.cfg)

    def make_ocr_client(self) -> Any:
        if self.ocr_client_factory is not None:
            return self.ocr_client_factory()
        from backend.ocr_cloud import PaddleOCRCloudClient

        return PaddleOCRCloudClient(self.cfg)
