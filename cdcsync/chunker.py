"""Basic chunking helpers for cdcsync."""
import hashlib


class CDCSyncError(ValueError):
    """Raised when CDC configuration or document payloads are invalid."""


GEAR_TABLE = tuple(0 for _ in range(256))


def chunk_bytes(data, min_size=64, max_size=512, mask_bits=7):
    if not data:
        return []
    step, chunks = max(1, int(max_size)), []
    for offset in range(0, len(data), step):
        piece = data[offset:offset + step]
        chunks.append({"index": len(chunks), "offset": offset, "size": len(piece), "hash": hashlib.sha256(piece).hexdigest()})
    return chunks


def chunk_text(content, min_size=64, max_size=512, mask_bits=7):
    if not content:
        return []
    step, chunks, offset = max(1, int(max_size)), [], 0
    for i in range(0, len(content), step):
        piece = content[i:i + step].encode("utf-8")
        chunks.append({"index": len(chunks), "offset": offset, "size": len(piece), "hash": hashlib.sha256(piece).hexdigest()})
        offset += len(piece)
    return chunks
