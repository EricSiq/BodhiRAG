"""
Security helpers for outbound academic API and document fetching.
Enforces HTTPS, SSRF protection, domain allowlisting, and response size bounds.
"""

import ipaddress
import logging
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import requests

from src.core.config import settings

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = "BodhiRAG-AcademicFetcher/1.0 (+https://huggingface.co/spaces/EricSiq/BodhiRAG)"
DEFAULT_MAX_BYTES = 5 * 1024 * 1024  # 5 MB cap per response


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def validate_outbound_url(url: str, allowed_patterns: Optional[str] = None) -> bool:
    """
    Validate that an outbound URL uses HTTPS, is not a local/IP target,
    and matches the configured academic domain allowlist.
    """
    if not url or not isinstance(url, str):
        return False

    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        return False

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host in {"localhost", "127.0.0.1", "0.0.0.0"}:
        return False
    if host.endswith(".local") or host.endswith(".internal") or _is_ip_literal(host):
        return False

    patterns_str = allowed_patterns if allowed_patterns is not None else settings.allowed_url_patterns
    allowed = [p.strip().lower().lstrip(".") for p in patterns_str.split(",") if p.strip()]
    return any(host == domain or host.endswith("." + domain) for domain in allowed)


def safe_http_get(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 30,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> requests.Response:
    """
    Perform a bounded HTTPS GET request only to allowlisted academic domains.
    """
    if not validate_outbound_url(url):
        raise ValueError(f"Blocked outbound URL not in allowlist: {url}")

    req_headers = {"User-Agent": DEFAULT_USER_AGENT}
    if headers:
        req_headers.update(headers)

    response = requests.get(
        url,
        params=params,
        headers=req_headers,
        timeout=timeout,
        allow_redirects=True,
    )

    # Re-validate final URL after any redirects to prevent open-redirect SSRF
    if response.url and not validate_outbound_url(response.url):
        raise ValueError(f"Blocked redirect target not in allowlist: {response.url}")

    content_len = len(response.content or b"")
    if content_len > max_bytes:
        raise ValueError(f"Response exceeds max size ({content_len} > {max_bytes} bytes)")

    response.raise_for_status()
    return response
