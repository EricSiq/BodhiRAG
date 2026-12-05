"""
Unit tests for KnowledgeGraphConnector (in-memory NetworkX fallback),
HybridRAGAgent routing/telemetry, and EvidenceFormatter.
"""

import unittest
from unittest.mock import MagicMock

from src.graph_rag.graph_connector import KnowledgeGraphConnector
from src.graph_rag.agent_router import HybridRAGAgent
from src.ui.evidence_formatter import EvidenceFormatter, format_status_bar


class TestKnowledgeGraphFallback(unittest.TestCase):
    """Tests for in-memory NetworkX fallback in KnowledgeGraphConnector."""

    def setUp(self):
        self.kg = KnowledgeGraphConnector(password="")

    def test_connect_without_password_returns_false(self):
        self.assertFalse(self.kg.connect())
        self.assertIsNone(self.kg.driver)

    def test_in_memory_graph_loaded_from_preseeded_triples(self):
        self.assertGreater(len(self.kg._in_memory_triples), 0)
        stats = self.kg.export_graph_stats()
        self.assertGreater(stats["total_entities"], 0)
        self.assertGreater(len(stats["relationship_types"]), 0)

    def test_query_relationships_returns_matches(self):
        results = self.kg.query_relationships("microgravity")
        self.assertGreater(len(results), 0)
        first = results[0]
        self.assertIn("subject", first)
        self.assertIn("relationship", first)
        self.assertIn("object", first)
        keys = [(r["subject"], r["relationship"], r["object"]) for r in results]
        self.assertEqual(len(keys), len(set(keys)))

    def test_get_entity_network_fallback(self):
        net = self.kg.get_entity_network("bone loss")
        self.assertEqual(net["central_entity"], "bone loss")
        self.assertIsInstance(net["relationships"], list)

    def test_populate_graph_without_driver_returns_safe_summary(self):
        summary = self.kg.populate_graph([])
        self.assertEqual(summary["entities_created"], 0)
        self.assertEqual(summary["relationships_created"], 0)


class TestHybridRAGAgent(unittest.TestCase):
    """Tests for HybridRAGAgent routing, n_results, and telemetry."""

    def setUp(self):
        self.mock_kg = MagicMock()
        self.mock_kg.query_relationships.return_value = [
            {
                "subject": "Microgravity",
                "relationship": "causes",
                "object": "Bone Loss",
                "evidence": "Microgravity accelerates bone resorption.",
            }
        ]
        self.mock_vs = MagicMock()
        self.mock_vs.semantic_search.return_value = [
            {
                "content": "Spaceflight induces bone mineral density loss.",
                "metadata": {
                    "source_title": "NASA Bone Study",
                    "source_url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC123456/",
                    "doc_id": "PMC_123456",
                },
                "score": 0.91,
            }
        ]
        self.agent = HybridRAGAgent(self.mock_kg, self.mock_vs)
        self.agent._llm_generate = lambda q, kg, vs: "Microgravity causes bone loss [S1]."

    def test_classify_query_intent(self):
        self.assertEqual(self.agent.classify_query_intent("What causes bone loss?"), "kg_primary")
        self.assertEqual(self.agent.classify_query_intent("Describe space biology"), "vs_primary")
        self.assertEqual(self.agent.classify_query_intent("Astronaut countermeasures"), "hybrid")

    def test_route_query_propagates_n_results_and_telemetry(self):
        res = self.agent.route_query("What causes bone loss?", use_kg=True, use_vector=True, n_results=7)
        self.mock_vs.semantic_search.assert_called_once_with("What causes bone loss?", 7)
        self.assertEqual(res["final_answer"], "Microgravity causes bone loss [S1].")
        stats = res["retrieval_stats"]
        self.assertIn("kg_latency_ms", stats)
        self.assertIn("vs_latency_ms", stats)
        self.assertIn("generation_latency_ms", stats)
        self.assertIn("total_latency_ms", stats)
        self.assertGreaterEqual(stats["kg_relationships"], 1)
        self.assertEqual(stats["vs_documents"], 1)


class TestEvidenceFormatter(unittest.TestCase):
    """Tests for EvidenceFormatter PMC linkouts and status bar."""

    def test_format_retrieval_results_with_pmc_linkout(self):
        formatter = EvidenceFormatter()
        kg = [{"subject": "Microgravity", "relationship": "causes", "object": "Bone Loss", "evidence": "Test span"}]
        vs = [{
            "content": "Bone loss passage content.",
            "metadata": {
                "source_title": "Spaceflight Bone Study",
                "source_url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC999999/",
                "doc_id": "PMC_999999",
                "source_db": "Europe PMC",
                "pub_year": "2025",
            },
            "score": 0.88,
        }]
        md = formatter.format_retrieval_results(kg, vs, route="hybrid")
        self.assertIn("PMC999999", md)
        self.assertIn("Europe PMC | 2025", md)
        self.assertIn("relevance: 88%", md)
        self.assertIn("Microgravity", md)

    def test_format_retrieval_results_does_not_truncate_at_six(self):
        formatter = EvidenceFormatter()
        vs = [
            {
                "content": f"Passage content {i}.",
                "metadata": {"source_title": f"Paper {i}", "doc_id": f"PMC{100 + i}"},
                "score": 0.85,
            }
            for i in range(8)
        ]
        md = formatter.format_retrieval_results([], vs, route="semantic")
        self.assertEqual(len(formatter.literature_cards), 8)
        self.assertIn("[S8]", md)

    def test_format_status_bar_qwen35(self):
        html_out = format_status_bar(
            vector_available=True,
            graph_available=False,
            generation_available=True,
            vector_count=170,
            graph_count=171,
            model_name="Qwen-3.5-9B-Instruct",
            operating_mode="demo",
        )
        self.assertIn("Qwen 3.5", html_out)
        self.assertIn("170 literature chunks", html_out)
        self.assertIn("171 KG relationships (In-Memory)", html_out)

    def test_health_manager_reports_in_memory_kg_count(self):
        from src.services.health_manager import ServiceHealthManager
        hm = ServiceHealthManager()
        kg = KnowledgeGraphConnector(password="")
        available = hm.check_graph(kg)
        self.assertFalse(available)
        self.assertGreater(hm.get_health().graph_entity_count, 0)


if __name__ == "__main__":
    unittest.main()
