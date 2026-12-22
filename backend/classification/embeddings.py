"""Embedding options for clustering comparison (P2).

- LocalHashingEmbedder: deterministic, offline character n-gram hashing vectors.
  Used only for the dev-set comparison and as an offline fallback; no network.
- RemoteEmbeddingProvider: OpenAI-compatible /embeddings client. Strictly
  opt-in: requires embedding.enabled, a configured model, an API key and the
  task consent scope ``remote_embedding``. Disabled by default.
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Protocol, Sequence

from backend.classification.normalize import normalize_label
from backend.config import AppConfig, EmbeddingConfig, load_credential

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

LOCAL_HASH_VERSION = "local-hash-embed-v1"
REMOTE_VERSION = "openai-compatible-embed-v1"


class EmbeddingProvider(Protocol):
    name: str
    version: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class LocalHashingEmbedder:
    name = "local_hashing"
    version = LOCAL_HASH_VERSION

    def __init__(self, dim: int = 256) -> None:
        if dim <= 0:
            raise ValueError("dim must be positive")
        self.dim = dim

    def _grams(self, text: str) -> list[str]:
        t = normalize_label(text)
        if not t:
            return []
        grams: list[str] = []
        # ASCII words
        grams.extend(re.findall(r"[a-z0-9][a-z0-9_\-]{1,}", t))
        for seg in re.findall(r"[^\s,，。;；:：/|()（）\[\]【】]+", t):
            if all(_CJK.match(ch) for ch in seg):
                for n in (1, 2):
                    if len(seg) >= n:
                        grams.extend(seg[i : i + n] for i in range(len(seg) - n + 1))
            else:
                for n in (1, 2, 3):
                    if len(seg) >= n:
                        grams.extend(seg[i : i + n] for i in range(len(seg) - n + 1))
        return grams

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for g in self._grams(text):
                digest = hashlib.blake2b(g.encode("utf-8"), digest_size=8).digest()
                h = int.from_bytes(digest, "big")
                idx = h % self.dim
                sign = 1.0 if (h >> 63) & 1 else -1.0
                vec[idx] += sign
            norm = math.sqrt(sum(v * v for v in vec))
            if norm > 0:
                vec = [v / norm for v in vec]
            out.append(vec)
        return out


class RemoteEmbeddingProvider:
    name = "remote"
    version = REMOTE_VERSION

    def __init__(self, cfg: EmbeddingConfig, *, api_key: str, client: Any | None = None) -> None:
        self.cfg = cfg
        self._api_key = api_key
        self._client = client
        self.calls = 0

    def _get_client(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                api_key=self._api_key,
                base_url=self.cfg.base_url or None,
                timeout=self.cfg.timeout_s,
                max_retries=0,
            )
        return self._client

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        client = self._get_client()
        out: list[list[float]] = []
        for start in range(0, len(texts), 64):
            batch = texts[start : start + 64]
            self.calls += 1
            resp = client.embeddings.create(model=self.cfg.model, input=batch, timeout=self.cfg.timeout_s)
            data = sorted(resp.data, key=lambda d: d.index)
            out.extend([float(x) for x in d.embedding] for d in data)
        return out


def build_embedding_provider(
    cfg: AppConfig,
    *,
    remote_consent: bool = False,
    api_key: str | None = None,
    client: Any | None = None,
) -> tuple[EmbeddingProvider | None, str]:
    """Return (provider, reason). Remote embeddings never run without opt-in + consent."""
    ecfg = cfg.embedding
    if not ecfg.enabled:
        return None, "EMBEDDING_DISABLED"
    if ecfg.provider != "openai_compatible":
        return None, "EMBEDDING_PROVIDER_UNSUPPORTED"
    if not ecfg.model:
        return None, "EMBEDDING_MODEL_NOT_CONFIGURED"
    if not remote_consent:
        return None, "REMOTE_EMBEDDING_CONSENT_REQUIRED"
    key = api_key if api_key is not None else load_credential(ecfg.api_key_env, cfg.credentials_path)
    if not key and client is None:
        return None, "EMBEDDING_API_KEY_MISSING"
    return RemoteEmbeddingProvider(ecfg, api_key=key or "", client=client), "REMOTE_EMBEDDING_ENABLED"


def embedding_text_redacted(texts: Sequence[str], redact: Any) -> list[str]:
    out = []
    hits = 0
    for t in texts:
        r, n = redact(t)
        out.append(r)
        hits += n
    return out
