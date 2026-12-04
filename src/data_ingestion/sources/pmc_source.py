"""
NCBI PubMed Central E-utilities XML source connector for NASA OSDR publications CSV.
"""

import csv
import logging
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Optional

from .base_source import AcademicPaper, BaseAcademicSource, clean_academic_text

logger = logging.getLogger(__name__)

EUTILS_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"


class PMCSource(BaseAcademicSource):
    """Fetches NASA OSDR / PubMed Central XML abstracts from NCBI E-utilities."""

    source_name = "NCBI PMC"
    min_interval_sec = 0.4

    def __init__(self, csv_path: Optional[Path] = None):
        super().__init__()
        self.csv_path = csv_path or (Path(__file__).parent.parent.parent.parent / "sample_data.csv")

    def parse_xml(self, xml_bytes: bytes, title: str, url: str, doc_id: str) -> Optional[AcademicPaper]:
        """Parse NCBI PMC E-utilities XML into an AcademicPaper."""
        root = ET.fromstring(xml_bytes)

        abstract_parts = []
        for abs_tag in root.findall(".//abstract"):
            abs_text = clean_academic_text("".join(abs_tag.itertext()))
            if abs_text:
                abstract_parts.append(abs_text)

        text = " ".join(abstract_parts)
        if not text:
            body_parts = [
                clean_academic_text("".join(p.itertext()))
                for p in root.findall(".//body//p")[:5]
            ]
            text = " ".join(p for p in body_parts if p)

        if not text:
            return None

        year_el = root.find(".//pub-date/year")
        pub_year = int(year_el.text.strip()) if year_el is not None and year_el.text and year_el.text.strip().isdigit() else None

        doi_el = root.find(".//article-id[@pub-id-type='doi']")
        doi = doi_el.text.strip() if doi_el is not None and doi_el.text else None

        journal_el = root.find(".//journal-title")
        journal = clean_academic_text("".join(journal_el.itertext())) if journal_el is not None else None

        return AcademicPaper(
            doc_id=doc_id,
            title=clean_academic_text(title) or "NASA Space Biology Publication",
            text=text,
            url=url,
            source_db=self.source_name,
            pub_year=pub_year,
            doi=doi,
            journal=journal or None,
        )

    def load_csv_entries(self, max_docs: int) -> List[tuple]:
        """Load unique (title, url, doc_id) entries from CSV (handling UTF-8 BOM)."""
        records = []
        seen_urls = set()
        if not self.csv_path.exists():
            return records

        with open(self.csv_path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                url = (row.get("Link") or "").strip()
                title = (row.get("Title") or "").strip()
                if url.startswith("https://www.ncbi.nlm.nih.gov/pmc/articles/") and url not in seen_urls:
                    pmc_raw = url.rstrip("/").split("/")[-1]
                    doc_id = pmc_raw if pmc_raw.upper().startswith("PMC") else f"PMC{pmc_raw}"
                    records.append((title, url, doc_id))
                    seen_urls.add(url)
                if len(records) >= max_docs:
                    break
        return records

    def fetch_papers(self, max_docs: int = 100) -> List[AcademicPaper]:
        """Fetch XML metadata and abstracts for up to max_docs PMC entries."""
        entries = self.load_csv_entries(max_docs)
        papers: List[AcademicPaper] = []

        for title, url, doc_id in entries:
            pmcid_match = re.search(r"PMC(\d+)", doc_id, re.IGNORECASE)
            if not pmcid_match:
                continue
            try:
                resp = self._get(
                    EUTILS_URL,
                    params={"db": "pmc", "id": pmcid_match.group(1), "retmode": "xml"},
                )
                paper = self.parse_xml(resp.content, title=title, url=url, doc_id=doc_id)
                if paper:
                    papers.append(paper)
            except Exception as e:
                logger.warning(f"NCBI PMC fetch failed for {doc_id}: {e}")

        return papers
