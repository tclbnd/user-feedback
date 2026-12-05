"""treechunk: Hierarchical RAG document chunker."""
from .parser import ChunkSchemaError, parse_document, parse_sections
from .chunker import (
    chunk_document,
    evaluate_case,
    validate_config,
    word_aligned_windows,
    split_atomic_overflow,
)

__all__ = [
    "ChunkSchemaError",
    "parse_sections",
    "parse_document",
    "chunk_document",
    "evaluate_case",
    "validate_config",
    "word_aligned_windows",
    "split_atomic_overflow",
]
