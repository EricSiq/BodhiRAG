"""Unit tests for data quality gates, cross-source deduplication, and sentence chunking."""

import unittest

from src.data_ingestion.sources import AcademicPaper
from src.data_ingestion.quality_filter import (
    passes_quality_gate,
    deduplicate_papers,
    chunk_sentences,
)


def _make_paper(**overrides) -> AcademicPaper:
    base = {
        "doc_id": "PMC100",
        "title": "Microgravity Effects on Trabecular Bone",
        "text": "Spaceflight induces rapid bone mineral density loss via osteoclastic resorption. " * 4,
        "url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC100/",
        "source_db": "NCBI PMC",
        "pub_year": 2025,
        "doi": "10.1000/bone.2025",
    }
    base.update(overrides)
    return AcademicPaper(**base)


class TestQualityFilter(unittest.TestCase):
    def test_quality_gate_accepts_valid_and_rejects_short_or_gibberish(self):
        self.assertTrue(passes_quality_gate(_make_paper()))
        self.assertFalse(passes_quality_gate(_make_paper(text="Too short.")))
        self.assertFalse(passes_quality_gate(_make_paper(text="12345 67890 !@# " * 20)))
        self.assertFalse(passes_quality_gate(_make_paper(text="No abstract available for this paper. " * 6)))

    def test_deduplicate_by_doi_and_title(self):
        p1 = _make_paper(doc_id="PMC100", doi="10.1000/abc", source_db="NCBI PMC")
        p2 = _make_paper(doc_id="PMC100_EPMC", doi="10.1000/ABC", source_db="Europe PMC", text="Different text " * 20)
        p3 = _make_paper(doc_id="NTRS999", doi=None, title="Microgravity Effects on Trabecular Bone!", text="Other text " * 20)
        p4 = _make_paper(doc_id="ARXIV1", doi=None, title="Distinct Gut Microbiome Paper", text="Gut microbiome changes in spaceflight astronauts. " * 6)
        deduped = deduplicate_papers([p1, p2, p3, p4])
        self.assertEqual([p.doc_id for p in deduped], ["PMC100", "ARXIV1"])

    def test_chunk_sentences_preserves_sentence_boundaries(self):
        text = "First sentence about bone loss. Second sentence about osteoclasts. Third sentence about exercise."
        chunks = chunk_sentences(text, chunk_size=70)
        self.assertGreaterEqual(len(chunks), 2)
        for c in chunks:
            self.assertTrue(c[0].isupper())


if __name__ == "__main__":
    unittest.main()
