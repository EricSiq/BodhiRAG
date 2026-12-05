"""
Unit tests for VectorStoreConnector (explicit embedding pass-through)
and LLM inference service (Qwen 3.5 prompt formatting and fallbacks).
"""

import tempfile
import unittest
import numpy as np
from unittest.mock import MagicMock
from langchain_core.documents import Document

from src.graph_rag.vector_connector import VectorStoreConnector
from src.services.llm_inference import (
    build_rag_messages,
    build_rag_prompt,
    get_model_status,
    _template_fallback,
    _fallback_route_classification,
)


class TestVectorStoreConnector(unittest.TestCase):
    """Tests for VectorStoreConnector without network/model downloads."""

    def test_populate_and_search_uses_explicit_embeddings(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            vs = VectorStoreConnector(persist_directory=tmpdir)

            # Mock embedding model to return deterministic 384-d vectors
            mock_model = MagicMock()
            mock_model.encode.side_effect = lambda texts: np.ones((len(texts), 384), dtype=np.float32)
            vs.embedding_model = mock_model

            ok = vs.initialize_store(collection_name="unit_test_col")
            self.assertTrue(ok)

            # Empty input is a safe no-op
            empty_res = vs.populate_store([])
            self.assertEqual(empty_res["documents_added"], 0)

            docs = [
                Document(
                    page_content="Microgravity alters osteoblast differentiation in spaceflight.",
                    metadata={
                        "original_title": "Osteoblast Study",
                        "source_url": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC111222/",
                        "doc_id": "PMC_111222",
                        "chunk_id": "chunk_000",
                        "source_db": "Europe PMC",
                        "pub_year": "2025",
                    },
                )
            ]
            pop_res = vs.populate_store(docs)
            self.assertEqual(pop_res["documents_added"], 1)
            self.assertEqual(pop_res["collection_size"], 1)

            # Verify encode was called for populate_store (not Chroma ONNX default)
            self.assertGreaterEqual(mock_model.encode.call_count, 1)

            results = vs.semantic_search("osteoblast microgravity", n_results=1)
            self.assertEqual(len(results), 1)
            self.assertIn("Osteoblast", results[0]["metadata"]["source_title"])

            pubs = vs.list_indexed_publications()
            self.assertEqual(len(pubs), 1)
            self.assertEqual(pubs[0]["pmc_id"], "111222")
            self.assertEqual(pubs[0]["source_db"], "Europe PMC")
            self.assertEqual(pubs[0]["pub_year"], "2025")
            self.assertEqual(pubs[0]["chunks"], 1)

            filtered = vs.list_indexed_publications(query_filter="osteoblast")
            self.assertEqual(len(filtered), 1)
            self.assertEqual(len(vs.list_indexed_publications(query_filter="nonexistent")), 0)

    def test_concurrent_ensure_runtime_dir_writes_ready_marker(self):
        import threading
        from pathlib import Path

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
            target = Path(tmpdir) / "chroma_race"
            vs1 = VectorStoreConnector(persist_directory=str(target))
            vs2 = VectorStoreConnector(persist_directory=str(target))
            t1 = threading.Thread(target=vs1._ensure_runtime_dir)
            t2 = threading.Thread(target=vs2._ensure_runtime_dir)
            t1.start(); t2.start()
            t1.join(); t2.join()
            self.assertTrue((target / ".ready").exists())
            self.assertTrue((target / "chroma.sqlite3").exists())


class TestLLMInferenceService(unittest.TestCase):
    """Tests for Qwen 3.5 prompt construction and fallbacks."""

    def test_get_model_status_reports_qwen35(self):
        status = get_model_status()
        self.assertIn("Qwen3.5", status["model"])

    def test_build_rag_prompt_qwen_chatml(self):
        kg = [{"subject": "Microgravity", "relationship": "causes", "object": "Bone Loss", "evidence": "Span"}]
        vs = [{"content": "Bone density decreases.", "metadata": {"source_title": "Study 1"}, "score": 0.9}]
        prompt = build_rag_prompt("What causes bone loss?", kg, vs, provider="qwen")
        self.assertIn("<|im_start|>system", prompt)
        self.assertIn("<|im_start|>user", prompt)
        self.assertIn("<|im_start|>assistant", prompt)
        self.assertIn("[S1]", prompt)

    def test_build_rag_messages_has_no_raw_chatml_tags(self):
        kg = [{"subject": "Microgravity", "relationship": "causes", "object": "Bone Loss", "evidence": "Span"}]
        vs = [{"content": "Bone density decreases.", "metadata": {"source_title": "Study 1"}, "score": 0.9}]
        msgs = build_rag_messages("What causes bone loss?", kg, vs, provider="qwen")
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        for m in msgs:
            self.assertNotIn("<|im_start|>", m["content"])
            self.assertNotIn("<|im_end|>", m["content"])
        self.assertIn("[S1]", msgs[1]["content"])

    def test_template_fallback_formats_sources(self):
        kg = [{"subject": "Radiation", "relationship": "causes", "object": "DNA Damage", "evidence": "Breaks"}]
        vs = [{"content": "Cosmic rays induce double-strand breaks.", "metadata": {"source_title": "Rad Study"}}]
        out = _template_fallback("How does radiation affect DNA?", kg, vs)
        self.assertIn("Radiation", out)
        self.assertIn("Rad Study", out)

    def test_fallback_route_classification(self):
        self.assertEqual(_fallback_route_classification("What causes bone loss?")["route"], "hybrid")
        self.assertEqual(_fallback_route_classification("Describe microgravity")["route"], "semantic")
        self.assertEqual(_fallback_route_classification("Astronaut diet")["route"], "hybrid")

    def test_template_fallback_strips_markdown_links_and_headers(self):
        kg = [{
            "subject": "Microgravity",
            "relationship": "causes",
            "object": "Bone Loss",
            "evidence": "# Study Title [Author](https://pubmed.ncbi.nlm.nih.gov/123) Bone resorption increases.",
            "support_count": 3,
        }]
        out = _template_fallback("What causes bone loss?", kg, [])
        self.assertIn("supported by 3 passages", out)
        self.assertNotIn("https://pubmed.ncbi.nlm.nih.gov/123", out)
        self.assertNotIn("# Study Title", out)


if __name__ == "__main__":
    unittest.main()
