"""WebSocket frame decoder package."""
from .stream import (
    SchemaError,
    WebSocketFrameDecoder,
    decode_chunks,
    decode_stream,
    evaluate_case,
    evaluate_operation,
)
from .wire import (
    OPCODE_NAMES,
    WebSocketProtocolError,
    decode_single_frame,
    is_valid_close_code,
    validate_close_payload,
)

__all__ = [
    "WebSocketProtocolError",
    "SchemaError",
    "OPCODE_NAMES",
    "is_valid_close_code",
    "validate_close_payload",
    "decode_single_frame",
    "WebSocketFrameDecoder",
    "decode_stream",
    "decode_chunks",
    "evaluate_operation",
    "evaluate_case",
]
