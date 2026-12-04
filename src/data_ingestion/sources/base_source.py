"""
Base academic source connector and shared Pydantic paper contract.
"""

import hashlib
import html
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator

from src.core.security import safe_http_get

logger = logging.getLogger(__name__)


def clean_academic_text(raw: str) -> str:
    """Strip HTML/XML tags, decode entities, and normalize whitespace."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split()).strip()


class AcademicPaper(BaseModel):
    """Normalized academic paper record across all ingestion sources."""
    doc_id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    text: str = Field(..., min_length=1)
    url: str = Field(..., min_length=1)
    source_db: str = Field(..., min_length=1)
    pub_year: Optional[int] = None
    doi: Optional[str] = None
    journal: Optional[str] = None
    content_hash: str = ""

    @model_validator(mode="after")
    def _ensure_hash(self) -> "AcademicPaper":
        if not self.content_hash:
            self.content_hash = hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:16]
        return self


class BaseAcademicSource(ABC):
    """Rate-limited, allowlist-enforced base class for academic API scrapers."""

    source_name: str = "Unknown"
    min_interval_sec: float = 0.4

    def __init__(self):
        self._last_request_ts: float = 0.0

    def _respect_rate_limit(self):
        elapsed = time.time() - self._last_request_ts
        if elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)
        self._last_request_ts = time.time()

    def _get(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        retries: int = 2,
    ):
        """Perform rate-limited, allowlist-checked GET with simple backoff."""
        last_err = None
        for attempt in range(retries + 1):
            self._respect_rate_limit()
            try:
                return safe_http_get(url, params=params, headers=headers, timeout=30)
            except Exception as e:
                last_err = e
                if attempt < retries:
                    time.sleep(1.0 * (attempt + 1))
        raise last_err

    @abstractmethod
    def fetch_papers(self, max_docs: int = 25) -> List[AcademicPaper]:
        """Fetch normalized papers from this academic source."""
