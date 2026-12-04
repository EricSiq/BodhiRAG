"""
Data quality gates, cross-source deduplication, and sentence-aligned chunking
for ingested academic papers.
"""

import re
from typing import List, Set

from src.data_ingestion.sources.base_source import AcademicPaper

_BOILERPLATE_PHRASES = (
    "no abstract available",
    "abstract not available",
    "this article has been withdrawn",
    "retracted article",
)


def _normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())


def passes_quality_gate(paper: AcademicPaper, min_chars: int = 200) -> bool:
    """Validate that an AcademicPaper has sufficient clean scientific prose."""
    title = (paper.title or "").strip()
    text = (paper.text or "").strip()
    if len(title) < 8 or len(text) < min_chars:
        return False

    lower_text = text.lower()
    if any(phrase in lower_text for phrase in _BOILERPLATE_PHRASES) and len(text) < 350:
        return False

    non_space = [ch for ch in text if not ch.isspace()]
    if not non_space:
        return False
    alpha_ratio = sum(1 for ch in non_space if ch.isalpha()) / len(non_space)
    return alpha_ratio >= 0.55


def deduplicate_papers(papers: List[AcademicPaper]) -> List[AcademicPaper]:
    """
    Deduplicate papers across sources by doc_id, DOI, normalized title, and content hash.
    Preserves the first occurrence (prioritizing curated/higher-priority sources).
    """
    seen_ids: Set[str] = set()
    seen_dois: Set[str] = set()
    seen_titles: Set[str] = set()
    seen_hashes: Set[str] = set()
    unique: List[AcademicPaper] = []

    for paper in papers:
        norm_title = _normalize_title(paper.title)
        norm_doi = (paper.doi or "").strip().lower()

        if paper.doc_id in seen_ids:
            continue
        if norm_doi and norm_doi in seen_dois:
            continue
        if norm_title and norm_title in seen_titles:
            continue
        if paper.content_hash in seen_hashes:
            continue

        seen_ids.add(paper.doc_id)
        if norm_doi:
            seen_dois.add(norm_doi)
        if norm_title:
            seen_titles.add(norm_title)
        seen_hashes.add(paper.content_hash)
        unique.append(paper)

    return unique


def chunk_sentences(text: str, chunk_size: int = 900) -> List[str]:
    """Split text into sentence-aligned chunks with 1-sentence overlap."""
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return []

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    if not sentences:
        return [cleaned[:chunk_size]]

    chunks: List[str] = []
    current: List[str] = []
    current_len = 0

    for sent in sentences:
        if current and current_len + len(sent) + 1 > chunk_size:
            chunks.append(" ".join(current))
            overlap = [current[-1]] if len(current[-1]) < chunk_size // 2 else []
            current = overlap + [sent]
            current_len = sum(len(s) + 1 for s in current)
        else:
            current.append(sent)
            current_len += len(sent) + 1

    if current:
        chunks.append(" ".join(current))

    return chunks
