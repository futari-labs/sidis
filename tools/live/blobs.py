"""Find synthetic Telegram IDs inside LangGraph checkpoint blobs.

`langgraph.checkpoint_blobs.blob` and `checkpoint_writes.blob` are bytea holding msgpack.
A `t::text LIKE` scan sees hex there and can never match, so decode each row first.
A blob of a type the serializer cannot decode is searched for the ID as raw bytes and as a
msgpack integer.
"""

from collections.abc import Callable, Iterable
from typing import Any

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

# msgpack integer markers with their payload widths: uint8/16/32/64, then int8/16/32/64.
MSGPACK_INTS = (
    (0xCC, 1, False),
    (0xCD, 2, False),
    (0xCE, 4, False),
    (0xCF, 8, False),
    (0xD0, 1, True),
    (0xD1, 2, True),
    (0xD2, 4, True),
    (0xD3, 8, True),
)

Query = Callable[[str], list[tuple[Any, ...]]]
BLOB_TABLES = ("checkpoint_blobs", "checkpoint_writes")
SERDE = JsonPlusSerializer()


def contains_id(value: Any, tg_id: int, _depth: int = 0) -> bool:
    """True when the decoded value holds the ID as an int, or inside a string or bytes."""
    if _depth > 50:
        return False
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value == tg_id
    if isinstance(value, str):
        return str(tg_id) in value
    if isinstance(value, bytes | bytearray):
        return str(tg_id).encode() in value
    if isinstance(value, dict):
        return any(contains_id(item, tg_id, _depth + 1) for pair in value.items() for item in pair)
    if isinstance(value, Iterable):
        return any(contains_id(item, tg_id, _depth + 1) for item in value)
    if hasattr(value, "__dict__"):
        return contains_id(vars(value), tg_id, _depth + 1)
    return False


def msgpack_int_patterns(tg_id: int) -> list[bytes]:
    """Every msgpack encoding of the integer, so a blob we cannot decode still gives it away."""
    patterns = []
    for marker, width, signed in MSGPACK_INTS:
        bits = width * 8 - (1 if signed else 0)
        if 0 <= tg_id < 2**bits:
            patterns.append(bytes([marker]) + tg_id.to_bytes(width, "big"))
    return patterns


def blob_matches(type_: str, blob: bytes, tg_id: int) -> bool:
    if str(tg_id).encode() in blob:
        return True
    try:
        decoded = SERDE.loads_typed((type_, blob))
    except Exception:
        return any(pattern in blob for pattern in msgpack_int_patterns(tg_id))
    return contains_id(decoded, tg_id)


def checkpoint_blob_leaks(query: Query, telegram_ids: list[int]) -> list[str]:
    leaks: list[str] = []
    for table in BLOB_TABLES:
        rows = query(f"SELECT type, blob FROM langgraph.{table} WHERE blob IS NOT NULL")
        for tg_id in telegram_ids:
            if any(blob_matches(type_, bytes(blob), tg_id) for type_, blob in rows):
                leaks.append(f"{tg_id} in langgraph.{table} (decoded)")
    return leaks
