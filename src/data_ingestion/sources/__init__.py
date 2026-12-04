"""Academic source scrapers for BodhiRAG."""

from .base_source import AcademicPaper, BaseAcademicSource, clean_academic_text
from .europepmc_source import EuropePMCSource
from .ntrs_source import NTRSSource
from .arxiv_source import ArxivSource
from .pmc_source import PMCSource

__all__ = [
    "AcademicPaper",
    "BaseAcademicSource",
    "clean_academic_text",
    "EuropePMCSource",
    "NTRSSource",
    "ArxivSource",
    "PMCSource",
]
