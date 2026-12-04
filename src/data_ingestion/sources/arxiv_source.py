"""
arXiv Atom API scraper for recent q-bio and medical physics space biology preprints.
"""

import logging
import re
import xml.etree.ElementTree as ET
from typing import List, Optional

from .base_source import AcademicPaper, BaseAcademicSource, clean_academic_text

logger = logging.getLogger(__name__)

ARXIV_API_URL = "https://export.arxiv.org/api/query"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}

DEFAULT_ARXIV_QUERY = (
    '(cat:q-bio* OR cat:physics.med-ph) AND '
    '(microgravity OR spaceflight OR "space radiation" OR astronaut)'
)


class ArxivSource(BaseAcademicSource):
    """Fetches recent space biology preprints from arXiv Atom API."""

    source_name = "arXiv"
    min_interval_sec = 1.0  # Polite arXiv API rate limit

    def __init__(self, search_query: str = DEFAULT_ARXIV_QUERY, min_year: int = 2022):
        super().__init__()
        self.search_query = search_query
        self.min_year = min_year

    def parse_atom(self, xml_bytes: bytes) -> List[AcademicPaper]:
        """Parse arXiv Atom XML response into AcademicPaper records."""
        root = ET.fromstring(xml_bytes)
        papers: List[AcademicPaper] = []

        for entry in root.findall("atom:entry", ATOM_NS):
            id_text = (entry.findtext("atom:id", "", ATOM_NS) or "").strip()
            title = clean_academic_text(entry.findtext("atom:title", "", ATOM_NS) or "")
            summary = clean_academic_text(entry.findtext("atom:summary", "", ATOM_NS) or "")
            published = (entry.findtext("atom:published", "", ATOM_NS) or "").strip()

            if not id_text or not title or not summary:
                continue

            year_match = re.search(r"(19|20)\d{2}", published)
            pub_year = int(year_match.group(0)) if year_match else None
            if pub_year is not None and pub_year < self.min_year:
                continue

            arxiv_id = id_text.rstrip("/").split("/")[-1]
            # Strip version suffix for canonical doc_id
            canonical_id = re.sub(r"v\d+$", "", arxiv_id)
            doi_el = entry.find("arxiv:doi", ATOM_NS)
            doi = doi_el.text.strip() if doi_el is not None and doi_el.text else None

            papers.append(
                AcademicPaper(
                    doc_id=f"ARXIV{canonical_id}",
                    title=title,
                    text=summary,
                    url=f"https://arxiv.org/abs/{canonical_id}",
                    source_db=self.source_name,
                    pub_year=pub_year,
                    doi=doi,
                    journal="arXiv Preprint",
                )
            )

        return papers

    def fetch_papers(self, max_docs: int = 25) -> List[AcademicPaper]:
        """Query arXiv Atom API sorted by submission date descending."""
        try:
            resp = self._get(
                ARXIV_API_URL,
                params={
                    "search_query": self.search_query,
                    "start": 0,
                    "max_results": min(max_docs * 2, 60),
                    "sortBy": "submittedDate",
                    "sortOrder": "descending",
                },
            )
            return self.parse_atom(resp.content)[:max_docs]
        except Exception as e:
            logger.warning(f"arXiv query failed: {e}")
            return []
