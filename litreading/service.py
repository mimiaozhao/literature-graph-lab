"""Compatibility import for the graph-owned reading coordinator.

New callers should use LiteratureLab.reading. The reading parser, validators,
and index worker do not access the graph database.
"""
from litgraph.reading_bridge import ReadingService, read_json, write_json

__all__ = ["ReadingService", "read_json", "write_json"]
