"""Protocols the use cases depend on. Implementations live in `kb.adapters`."""

from .clock import Clock, SystemClock
from .code_extractor import CodeExtractor, ExtractionUnavailable
from .code_gateway import CodeGateway
from .code_graph_store import CodeGraphStore, CodeRebuildReport, ConsumerHit
from .entry_store import EntryStore
from .extractor import ExtractionDraft, RelationExtractor
from .graph_store import GraphStore
from .knowledge_source import KnowledgeSource, SourceDocument
from .summarizer import Summarizer, SummaryDraft

__all__ = [
    "Clock",
    "SystemClock",
    "CodeExtractor",
    "CodeGateway",
    "CodeGraphStore",
    "CodeRebuildReport",
    "ConsumerHit",
    "EntryStore",
    "ExtractionDraft",
    "ExtractionUnavailable",
    "GraphStore",
    "KnowledgeSource",
    "SourceDocument",
    "RelationExtractor",
    "Summarizer",
    "SummaryDraft",
]
