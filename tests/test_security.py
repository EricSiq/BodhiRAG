"""Unit tests for SSRF-safe outbound URL validation and bounded HTTP fetching."""

import unittest
from unittest.mock import MagicMock, patch

from src.core.security import validate_outbound_url, safe_http_get


class TestSecurityAllowlist(unittest.TestCase):
    def test_allows_valid_academic_https_urls(self):
        self.assertTrue(validate_outbound_url("https://www.ebi.ac.uk/europepmc/webservices/rest/search"))
        self.assertTrue(validate_outbound_url("https://ntrs.nasa.gov/api/citations/search"))
        self.assertTrue(validate_outbound_url("https://export.arxiv.org/api/query"))
        self.assertTrue(validate_outbound_url("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"))

    def test_blocks_non_https_and_ssrf_targets(self):
        self.assertFalse(validate_outbound_url("http://export.arxiv.org/api/query"))
        self.assertFalse(validate_outbound_url("https://localhost:8000/secret"))
        self.assertFalse(validate_outbound_url("https://127.0.0.1/admin"))
        self.assertFalse(validate_outbound_url("https://169.254.169.254/latest/meta-data"))
        self.assertFalse(validate_outbound_url("https://evil-nasa.gov.attacker.com/payload"))
        self.assertFalse(validate_outbound_url(""))

    def test_safe_http_get_rejects_disallowed_url_before_network(self):
        with self.assertRaises(ValueError):
            safe_http_get("https://example.com/untrusted")

    @patch("src.core.security.requests.get")
    def test_safe_http_get_blocks_disallowed_redirect_and_oversized(self, mock_get):
        redirect_resp = MagicMock()
        redirect_resp.url = "https://evil.com/steal"
        redirect_resp.content = b"ok"
        mock_get.return_value = redirect_resp
        with self.assertRaises(ValueError):
            safe_http_get("https://ntrs.nasa.gov/api/citations")

        big_resp = MagicMock()
        big_resp.url = "https://ntrs.nasa.gov/api/citations"
        big_resp.content = b"x" * 200
        mock_get.return_value = big_resp
        with self.assertRaises(ValueError):
            safe_http_get("https://ntrs.nasa.gov/api/citations", max_bytes=100)


if __name__ == "__main__":
    unittest.main()
