"""Unit tests for academic source parsers (Europe PMC, NASA NTRS, arXiv, NCBI PMC)."""

import unittest

from src.data_ingestion.sources import (
    EuropePMCSource,
    NTRSSource,
    ArxivSource,
    PMCSource,
)


class TestAcademicSourceParsers(unittest.TestCase):
    def test_europepmc_parse_response(self):
        src = EuropePMCSource()
        payload = {
            "resultList": {
                "result": [
                    {
                        "title": "<i>Microgravity</i> induces bone loss in mice",
                        "abstractText": "<p>Spaceflight alters osteoblast activity &amp; trabecular bone.</p>",
                        "pmcid": "PMC1234567",
                        "doi": "10.1000/test.2025",
                        "pubYear": "2025",
                        "journalTitle": "npj Microgravity",
                    },
                    {
                        "title": "No abstract entry",
                        "abstractText": "",
                        "pmcid": "PMC9999999",
                    },
                ]
            }
        }
        papers = src.parse_response(payload)
        self.assertEqual(len(papers), 1)
        p = papers[0]
        self.assertEqual(p.doc_id, "PMC1234567")
        self.assertEqual(p.title, "Microgravity induces bone loss in mice")
        self.assertEqual(p.text, "Spaceflight alters osteoblast activity & trabecular bone.")
        self.assertEqual(p.pub_year, 2025)
        self.assertEqual(p.source_db, "Europe PMC")

    def test_ntrs_parse_response_filters_old_years(self):
        src = NTRSSource(min_year=2023)
        payload = {
            "results": [
                {
                    "id": 20250001234,
                    "title": "Spaceflight Immune Adaptation",
                    "abstract": "Recent ISS crew immune profiling demonstrates cytokine shifts.",
                    "publicationDate": "2025-02-10T00:00:00Z",
                },
                {
                    "id": 20150009999,
                    "title": "Legacy Report",
                    "abstract": "Older spaceflight report.",
                    "publicationDate": "2015-01-01T00:00:00Z",
                },
            ]
        }
        papers = src.parse_response(payload)
        self.assertEqual(len(papers), 1)
        self.assertEqual(papers[0].doc_id, "NTRS20250001234")
        self.assertEqual(papers[0].pub_year, 2025)
        self.assertEqual(papers[0].source_db, "NASA NTRS")

    def test_arxiv_parse_atom(self):
        src = ArxivSource(min_year=2023)
        atom_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
          <entry>
            <id>http://arxiv.org/abs/2501.01234v2</id>
            <published>2025-01-05T12:00:00Z</published>
            <title>Cellular Modeling in Microgravity</title>
            <summary>We model fluid shear stress under simulated microgravity.</summary>
            <arxiv:doi>10.48550/arXiv.2501.01234</arxiv:doi>
          </entry>
        </feed>"""
        papers = src.parse_atom(atom_xml)
        self.assertEqual(len(papers), 1)
        self.assertEqual(papers[0].doc_id, "ARXIV2501.01234")
        self.assertEqual(papers[0].pub_year, 2025)
        self.assertEqual(papers[0].source_db, "arXiv")

    def test_pmc_parse_xml(self):
        src = PMCSource()
        pmc_xml = b"""<pmc-articleset><article><front>
          <journal-meta><journal-title-group><journal-title>PLOS ONE</journal-title></journal-title-group></journal-meta>
          <article-meta>
            <article-id pub-id-type="doi">10.1371/journal.pone.0001</article-id>
            <pub-date><year>2024</year></pub-date>
            <abstract><p>Microgravity alters osteoblast differentiation.</p></abstract>
          </article-meta>
        </front></article></pmc-articleset>"""
        p = src.parse_xml(pmc_xml, title="Test PMC", url="https://www.ncbi.nlm.nih.gov/pmc/articles/PMC111/", doc_id="PMC111")
        self.assertIsNotNone(p)
        self.assertEqual(p.pub_year, 2024)
        self.assertEqual(p.journal, "PLOS ONE")
        self.assertEqual(p.doi, "10.1371/journal.pone.0001")


if __name__ == "__main__":
    unittest.main()
