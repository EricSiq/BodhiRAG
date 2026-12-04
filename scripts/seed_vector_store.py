"""
BodhiRAG Multi-Source Vector Store & Knowledge Graph Seeder
===========================================================
Fetches peer-reviewed and preprint space biology research from:
  1. NCBI PubMed Central (NASA OSDR sample_data.csv)
  2. Europe PMC REST API (2024-2026 Open Access)
  3. NASA Technical Reports Server (NTRS API)
  4. arXiv Atom API (q-bio & physics.med-ph)

Applies quality gates, cross-source deduplication, sentence-aligned chunking,
Granite 30M embeddings, and records build provenance via ManifestManager.

Usage:
    py -3.12 scripts/seed_vector_store.py
"""

import json
import sys
import time
from collections import Counter
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.data_ingestion.sources import (
    PMCSource,
    EuropePMCSource,
    NTRSSource,
    ArxivSource,
)
from src.data_ingestion.quality_filter import (
    passes_quality_gate,
    deduplicate_papers,
    chunk_sentences,
)
from src.data_ingestion.knowledge_extractor import _mock_extract
from src.pipeline.manifest_manager import ManifestManager

PERSIST_DIR = project_root / "data" / "chroma_preseeded"
TRIPLES_PATH = project_root / "data" / "preseeded_triples.json"
COLLECTION_NAME = "nasa_publications"
CHUNK_SIZE = 900


def seed_vector_store():
    """Fetch, filter, deduplicate, embed, and persist multi-source corpus."""
    print("[INFO] BodhiRAG Multi-Source Seeder")
    print("=" * 55)

    import chromadb
    from chromadb.config import Settings
    from sentence_transformers import SentenceTransformer

    # 1. Fetch from all academic sources
    sources = [
        ("NCBI PMC", PMCSource(project_root / "sample_data.csv"), 80),
        ("Europe PMC", EuropePMCSource(), 60),
        ("NASA NTRS", NTRSSource(min_year=2022), 40),
        ("arXiv", ArxivSource(min_year=2022), 25),
    ]

    raw_papers = []
    for label, src, limit in sources:
        print(f"\n[FETCH] {label} (target up to {limit})...")
        fetched = src.fetch_papers(max_docs=limit)
        print(f"   Retrieved {len(fetched)} papers from {label}")
        raw_papers.extend(fetched)

    # 2. Quality gates & cross-source deduplication
    quality_papers = [p for p in raw_papers if passes_quality_gate(p)]
    rejected = len(raw_papers) - len(quality_papers)
    unique_papers = deduplicate_papers(quality_papers)
    dupes = len(quality_papers) - len(unique_papers)

    print(f"\n[QUALITY] Raw: {len(raw_papers)} | Rejected: {rejected} | Deduped: {dupes} | Final: {len(unique_papers)}")
    source_counts = Counter(p.source_db for p in unique_papers)
    print(f"[SOURCES] {dict(source_counts)}")

    if not unique_papers:
        print("[WARN] No papers passed quality gates. Aborting seed.")
        return

    # 3. Initialize ChromaDB & Granite embeddings
    PERSIST_DIR.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(
        path=str(PERSIST_DIR),
        settings=Settings(anonymized_telemetry=False),
    )
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass

    collection = client.create_collection(
        name=COLLECTION_NAME,
        metadata={
            "hnsw:space": "cosine",
            "description": "NASA Space Biology Multi-Source Publications",
        },
    )

    print("\n[INFO] Loading ibm-granite/granite-embedding-30m-english...")
    model = SentenceTransformer("ibm-granite/granite-embedding-30m-english", device="cpu")

    # 4. Chunk, embed, and extract triples
    all_docs, all_embeddings, all_metadatas, all_ids = [], [], [], []
    all_triples = []

    for paper in unique_papers:
        chunks = chunk_sentences(paper.text, chunk_size=CHUNK_SIZE)
        for j, chunk in enumerate(chunks):
            chunk_id = f"{paper.doc_id}_chunk_{j:03d}"
            all_docs.append(chunk)
            all_metadatas.append({
                "source_title": paper.title,
                "source_url": paper.url,
                "doc_id": paper.doc_id,
                "chunk_id": chunk_id,
                "source_db": paper.source_db,
                "pub_year": str(paper.pub_year) if paper.pub_year else "",
                "doi": paper.doi or "",
                "journal": paper.journal or "",
                "content_length": len(chunk),
            })
            all_ids.append(chunk_id)

            for t in _mock_extract(chunk).get("triples", []):
                all_triples.append({
                    **t,
                    "evidence_span": chunk[:240],
                    "source_title": paper.title,
                    "source_url": paper.url,
                })

    print(f"[INFO] Encoding {len(all_docs)} chunks in batches...")
    all_embeddings = model.encode(all_docs, batch_size=32, show_progress_bar=False).tolist()

    batch_size = 100
    for start in range(0, len(all_docs), batch_size):
        end = start + batch_size
        collection.add(
            documents=all_docs[start:end],
            embeddings=all_embeddings[start:end],
            metadatas=all_metadatas[start:end],
            ids=all_ids[start:end],
        )

    final_count = collection.count()
    print(f"[PASS] Indexed {final_count} chunks across {len(unique_papers)} papers")

    # 5. Persist preseeded triples
    with open(TRIPLES_PATH, "w", encoding="utf-8") as f:
        json.dump(all_triples, f, indent=2)
    print(f"[PASS] Saved {len(all_triples)} KG triples to {TRIPLES_PATH}")

    # 6. Write seed_manifest.json & ManifestManager provenance
    manifest_data = {
        "seeded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_chunks": final_count,
        "papers_processed": len(unique_papers),
        "sources": dict(source_counts),
        "triples_extracted": len(all_triples),
        "embedding_model": "ibm-granite/granite-embedding-30m-english",
        "collection_name": COLLECTION_NAME,
    }
    with open(PERSIST_DIR / "seed_manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest_data, f, indent=2)

    mgr = ManifestManager(manifest_dir=str(project_root / "data" / "manifests"))
    run_manifest = mgr.create_staging_manifest(
        input_sources=len(raw_papers),
        parser_name="multi_source_academic_seeder",
        embedding_model="ibm-granite/granite-embedding-30m-english",
    )
    run_manifest.sources_processed = len(unique_papers)
    run_manifest.sources_failed = rejected
    run_manifest.chunks_created = final_count
    run_manifest.triples_extracted = len(all_triples)
    mgr.publish()
    print(f"[PASS] Published provenance manifest: {run_manifest.build_id}")


if __name__ == "__main__":
    seed_vector_store()
