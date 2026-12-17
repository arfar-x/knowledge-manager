"""Protocols the use cases depend on. Implementations live in `kb.adapters`."""

from .clock import Clock, SystemClock
from .entry_store import EntryStore
from .extractor import ExtractionDraft, RelationExtractor
from .graph_store import GraphStore
from .knowledge_source import KnowledgeSource, SourceDocument
from .summarizer import Summarizer, SummaryDraft

__all__ = [
    "Clock",
    "SystemClock",
    "EntryStore",
    "ExtractionDraft",
    "GraphStore",
    "KnowledgeSource",
    "SourceDocument",
    "RelationExtractor",
    "Summarizer",
    "SummaryDraft",
]
