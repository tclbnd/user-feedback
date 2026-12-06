"""treechunk: Hierarchical RAG document chunker."""
from .parser import ChunkSchemaError, parse_document, parse_sections, validate_config
from .chunker import chunk_document, evaluate_case, word_aligned_windows, line_boundary_fragments

__all__ = [
    "ChunkSchemaError",
    "parse_document",
    "parse_sections",
    "validate_config",
    "chunk_document",
    "evaluate_case",
    "word_aligned_windows",
    "line_boundary_fragments",
]
