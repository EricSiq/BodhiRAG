"""
Europe PMC REST API scraper for recent (2024-2026) open-access space biology research.
"""

import logging
from typing import List, Optional

from .base_source import AcademicPaper, BaseAcademicSource, clean_academic_text

logger = logging.getLogger(__name__)

EUROPEPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"

DEFAULT_QUERIES = [
    '(microgravity OR spaceflight) AND (bone OR muscle OR osteoblast OR osteoclast) AND OPEN_ACCESS:y AND PUB_YEAR:[2024 TO 2026]',
    '("space radiation" OR "cosmic radiation") AND ("DNA damage" OR "oxidative stress") AND OPEN_ACCESS:y AND PUB_YEAR:[2024 TO 2026]',
    '(spaceflight OR microgravity) AND (cardiovascular OR immune OR neuro-ocular OR microbiome) AND OPEN_ACCESS:y AND PUB_YEAR:[2024 TO 2026]',
]


class EuropePMCSource(BaseAcademicSource):
    """Fetches peer-reviewed open-access 2024-2026 articles from Europe PMC."""

    source_name = "Europe PMC"
    min_interval_sec = 0.35

    def __init__(self, queries: Optional[List[str]] = None):
        super().__init__()
        self.queries = queries or DEFAULT_QUERIES

    def parse_response(self, data: dict) -> List[AcademicPaper]:
        """Parse Europe PMC JSON response into AcademicPaper records."""
        results = (data.get("resultList") or {}).get("result") or []
        papers: List[AcademicPaper] = []

        for item in results:
            title = clean_academic_text(item.get("title", ""))
            abstract = clean_academic_text(item.get("abstractText", ""))
            if not title or not abstract:
                continue

            pmcid = (item.get("pmcid") or "").strip()
            pmid = (item.get("pmid") or "").strip()
            doi = (item.get("doi") or "").strip() or None

            if pmcid:
                doc_id = pmcid if pmcid.upper().startswith("PMC") else f"PMC{pmcid}"
                url = f"https://www.ncbi.nlm.nih.gov/pmc/articles/{doc_id}/"
            elif pmid:
                doc_id = f"PMID{pmid}"
                url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
            else:
                continue

            pub_year_raw = item.get("pubYear")
            pub_year = int(pub_year_raw) if str(pub_year_raw).isdigit() else None

            papers.append(
                AcademicPaper(
                    doc_id=doc_id,
                    title=title,
                    text=abstract,
                    url=url,
                    source_db=self.source_name,
                    pub_year=pub_year,
                    doi=doi,
                    journal=clean_academic_text(item.get("journalTitle", "")) or None,
                )
            )

        return papers

    def fetch_papers(self, max_docs: int = 60) -> List[AcademicPaper]:
        """Query Europe PMC across space biology topic queries up to max_docs."""
        collected: List[AcademicPaper] = []
        seen_ids = set()
        per_query = max(10, (max_docs // len(self.queries)) + 5)

        for q in self.queries:
            if len(collected) >= max_docs:
                break
            try:
                resp = self._get(
                    EUROPEPMC_SEARCH_URL,
                    params={
                        "query": q,
                        "format": "json",
                        "resultType": "core",
                        "pageSize": min(per_query, 50),
                        "sort": "P_PDATE_D desc",
                    },
                )
                for paper in self.parse_response(resp.json()):
                    if paper.doc_id not in seen_ids:
                        seen_ids.add(paper.doc_id)
                        collected.append(paper)
                        if len(collected) >= max_docs:
                            break
            except Exception as e:
                logger.warning(f"Europe PMC query failed: {e}")

        return collected[:max_docs]
