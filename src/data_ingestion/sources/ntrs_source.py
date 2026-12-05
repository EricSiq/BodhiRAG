"""
NASA Technical Reports Server (NTRS) API scraper for recent space biology reports.
"""

import logging
import re
from typing import List, Optional

from .base_source import AcademicPaper, BaseAcademicSource, clean_academic_text

logger = logging.getLogger(__name__)

NTRS_SEARCH_URL = "https://ntrs.nasa.gov/api/citations/search"

DEFAULT_NTRS_QUERIES = [
    "microgravity bone loss spaceflight",
    "space radiation biological oxidative stress",
    "spaceflight immune cardiovascular human research",
]


class NTRSSource(BaseAcademicSource):
    """Fetches recent NASA Space Biology technical citations from NTRS."""

    source_name = "NASA NTRS"
    min_interval_sec = 0.4

    def __init__(self, queries: Optional[List[str]] = None, min_year: int = 2022):
        super().__init__()
        self.queries = queries or DEFAULT_NTRS_QUERIES
        self.min_year = min_year

    def parse_response(self, data: dict) -> List[AcademicPaper]:
        """Parse NTRS citations JSON response into AcademicPaper records."""
        results = data.get("results") or []
        papers: List[AcademicPaper] = []

        for item in results:
            ntrs_id = str(item.get("id") or "").strip()
            title = clean_academic_text(item.get("title", ""))
            abstract = clean_academic_text(item.get("abstract", ""))
            if not ntrs_id or not title or not abstract:
                continue

            pub_date = str(
                item.get("publicationDate")
                or item.get("distributionDate")
                or item.get("created")
                or ""
            )
            year_match = re.search(r"(19|20)\d{2}", pub_date)
            pub_year = int(year_match.group(0)) if year_match else None
            if pub_year is not None and pub_year < self.min_year:
                continue

            papers.append(
                AcademicPaper(
                    doc_id=f"NTRS{ntrs_id}",
                    title=title,
                    text=abstract,
                    url=f"https://ntrs.nasa.gov/citations/{ntrs_id}",
                    source_db=self.source_name,
                    pub_year=pub_year,
                    journal="NASA Technical Reports Server",
                )
            )

        return papers

    def fetch_papers(self, max_docs: int = 40) -> List[AcademicPaper]:
        """Query NASA NTRS citations endpoint up to max_docs."""
        collected: List[AcademicPaper] = []
        seen_ids = set()
        per_query = max(15, (max_docs // len(self.queries)) + 10)

        for q in self.queries:
            if len(collected) >= max_docs:
                break
            try:
                resp = self._get(
                    NTRS_SEARCH_URL,
                    params={
                        "q": q,
                        "page.size": min(per_query * 2, 50),
                    },
                    headers={"Accept": "application/json"},
                )
                parsed = self.parse_response(resp.json())
                logger.info(f"NASA NTRS query {q!r}: status={resp.status_code}, kept={len(parsed)}")
                for paper in parsed:
                    if paper.doc_id not in seen_ids:
                        seen_ids.add(paper.doc_id)
                        collected.append(paper)
                        if len(collected) >= max_docs:
                            break
            except Exception as e:
                logger.warning(f"NASA NTRS query failed: {e}")

        return collected[:max_docs]
