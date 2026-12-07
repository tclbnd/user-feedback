"""roaringx: Roaring bitmaps for 32-bit unsigned identifiers (stdlib only).

The implementation follows the Roaring portable format
(https://github.com/RoaringBitmap/RoaringFormatSpec):

* ids are unsigned 32-bit integers (``0..2**32-1``);
* ids are split into a high 16-bit key and a low 16-bit value;
* each key owns one container: ``array`` (sorted uint16 list, at most
  4096 entries), ``bitmap`` (1024 uint64 words = 8192 bytes) or
  ``run`` (pairs of ``(start, length-1)``);
* a run container is retained only when its payload is strictly smaller
  than the array/bitmap alternative;
* serialization reads/writes both portable cookies: ``12346`` (no run
  containers) and ``12347`` (run-marked header with the bitset flag).

Python 3.9+.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
import re
import struct

__all__ = [
    "RoaringBitmap",
    "RoaringError",
    "InvalidFixtureError",
    "InvalidIntegerError",
    "InvalidRangeError",
    "IndexRangeError",
    "InvalidHexError",
    "BadCookieError",
    "BadHeaderError",
    "BadOffsetError",
    "BadContainerError",
    "TruncatedError",
    "TrailingDataError",
    "ArrayContainer",
    "BitmapContainer",
    "RunContainer",
    "deserialize",
    "UINT16_MAX",
    "UINT32_MAX",
    "UINT32_COUNT",
    "KEY_COUNT",
    "ARRAY_MAX_CARD",
    "BITMAP_WORDS",
    "BITMAP_BYTES",
    "COOKIE_NO_RUN",
    "COOKIE_RUN",
    "OPS",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

UINT16_MAX = 0xFFFF
UINT32_MAX = (1 << 32) - 1
UINT32_COUNT = 1 << 32          # 2^32, also the exclusive upper bound for ranges
KEY_COUNT = 1 << 16             # 65536 keys; each key covers 65536 low values
LOW_DOMAIN = 1 << 16            # exclusive upper bound inside one key
MASK64 = (1 << 64) - 1

ARRAY_MAX_CARD = 4096           # array containers hold at most this many
BITMAP_WORDS = 1024             # 65536 bits / 64
BITMAP_BYTES = BITMAP_WORDS * 8

COOKIE_NO_RUN = 12346           # 0x303A: header is cookie + count
COOKIE_RUN = 12347              # 0x303B: high 16 bits pack (count - 1)

OPS = ("AND", "OR", "XOR", "ANDNOT")

_HEX_RE = re.compile(r"[0-9a-fA-F]*\Z")


# ---------------------------------------------------------------------------
# Distinguishable errors (the CLI maps ``code`` to its JSON error code)
# ---------------------------------------------------------------------------

class RoaringError(ValueError):
    """Base class for every roaringx failure."""

    code = "ROARING_ERROR"


class InvalidFixtureError(RoaringError):
    code = "INVALID_FIXTURE"


class InvalidIntegerError(RoaringError):
    """An identifier or rank query is not an integer in ``0..2**32-1``."""

    code = "INVALID_INTEGER"


class InvalidRangeError(RoaringError):
    """A ``[lo, hi)`` range endpoint is malformed or out of ``0..2**32``."""

    code = "INVALID_RANGE"


class IndexRangeError(RoaringError):
    """A ``select`` index is outside the current cardinality."""

    code = "INDEX_RANGE"


class InvalidHexError(RoaringError):
    """A hexadecimal stream string is malformed."""

    code = "INVALID_HEX"


class BadCookieError(RoaringError):
    code = "BAD_COOKIE"


class BadHeaderError(RoaringError):
    code = "BAD_HEADER"


class BadOffsetError(RoaringError):
    code = "BAD_OFFSET"


class BadContainerError(RoaringError):
    code = "BAD_CONTAINER"


class TruncatedError(RoaringError):
    code = "TRUNCATED"


class TrailingDataError(RoaringError):
    code = "TRAILING_DATA"


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _is_int(value):
    # ``bool`` is a subclass of ``int``; fixtures never mean True as id 1.
    return isinstance(value, int) and not isinstance(value, bool)


def check_u32(value, what="identifier"):
    if not _is_int(value):
        raise InvalidIntegerError(
            "%s must be an integer in [0, 2^32-1], got %r" % (what, value))
    if value < 0 or value > UINT32_MAX:
        raise InvalidIntegerError(
            "%s %r is outside the unsigned 32-bit range [0, 2^32-1]"
            % (what, value))
    return value


def check_range_endpoints(lo, hi):
    if not _is_int(lo) or not _is_int(hi):
        raise InvalidRangeError("range endpoints must be integers")
    if lo < 0 or hi < 0 or lo > UINT32_COUNT or hi > UINT32_COUNT:
        raise InvalidRangeError(
            "range endpoints must lie in [0, 2^32] (half-open [lo, hi)): "
            "got lo=%r hi=%r" % (lo, hi))
    if lo > hi:
        raise InvalidRangeError("range start lo=%r is greater than hi=%r" % (lo, hi))
    return lo, hi


def _popcount(word):
    # Python 3.9 has no int.bit_count; bin().count is C-speed.
    return bin(word).count("1")


# ---------------------------------------------------------------------------
# Run-interval algebra. A run is a ``(start, length)`` pair describing the
# half-open low-16 interval ``[start, start + length)``.
# ---------------------------------------------------------------------------

def normalize_runs(runs):
    """Sort runs and merge touching/overlapping intervals."""
    merged = []
    for start, length in sorted(runs, key=lambda r: (r[0], r[1])):
        if length <= 0:
            continue
        end = start + length
        if merged and start <= merged[-1][0] + merged[-1][1]:
            ps, pl = merged[-1]
            pe = ps + pl
            if end > pe:
                merged[-1] = (ps, end - ps)
        else:
            merged.append((start, length))
    return tuple(merged)


def runs_union(a, b):
    """Union of two sorted, normalized run sequences."""
    i = j = 0
    out = []
    while i < len(a) or j < len(b):
        if j >= len(b) or (i < len(a) and a[i][0] <= b[j][0]):
            start, length = a[i]
            i += 1
        else:
            start, length = b[j]
            j += 1
        end = start + length
        if out and start <= out[-1][0] + out[-1][1]:
            ps, pl = out[-1]
            pe = ps + pl
            if end > pe:
                out[-1] = (ps, end - ps)
        else:
            out.append((start, length))
    return tuple(out)


def runs_intersect(a, b):
    """Intersection of two sorted, normalized run sequences."""
    i = j = 0
    out = []
    while i < len(a) and j < len(b):
        sa, la = a[i]
        ea = sa + la
        sb, lb = b[j]
        eb = sb + lb
        lo = sa if sa > sb else sb
        hi = ea if ea < eb else eb
        if lo < hi:
            if out and lo <= out[-1][0] + out[-1][1]:
                ps, pl = out[-1]
                pe = ps + pl
                if hi > pe:
                    out[-1] = (ps, hi - ps)
            else:
                out.append((lo, hi - lo))
        if ea < eb:
            i += 1
        elif eb < ea:
            j += 1
        else:
            i += 1
            j += 1
    return tuple(out)


def runs_difference(a, b):
    """``a - b`` for sorted, normalized run sequences."""
    out = []
    j = 0
    for sa, la in a:
        ea = sa + la
        cur = sa
        # Skip b-runs that end at or before the current cursor.
        while j < len(b) and b[j][0] + b[j][1] <= cur:
            j += 1
        k = j
        while k < len(b):
            sb, lb = b[k]
            eb = sb + lb
            if sb >= ea:
                break
            if eb <= cur:
                k += 1
                continue
            if sb > cur:
                out.append((cur, sb - cur))
            if eb < ea:
                cur = eb
                k += 1
            else:
                cur = ea
                if eb == ea:
                    k += 1
                break
        if cur < ea:
            out.append((cur, ea - cur))
    return normalize_runs(out)


def set_range_words(words, lo, hi):
    """Set all bits in the half-open range ``[lo, hi)`` in a 1024-word bitmap."""
    if lo >= hi:
        return
    first = lo >> 6
    last = (hi - 1) >> 6
    lo_bit = lo & 63
    hi_bit = (hi - 1) & 63
    if first == last:
        mask = ((1 << (hi_bit + 1)) - 1) ^ ((1 << lo_bit) - 1)
        words[first] |= mask & MASK64
        return
    words[first] |= (~((1 << lo_bit) - 1)) & MASK64
    for wi in range(first + 1, last):
        words[wi] = MASK64
    words[last] |= (1 << (hi_bit + 1)) - 1


# ---------------------------------------------------------------------------
# Containers
# ---------------------------------------------------------------------------

class Container:
    kind = "container"

    @property
    def cardinality(self):
        raise NotImplementedError

    def payload_size(self):
        raise NotImplementedError

    def payload(self):
        raise NotImplementedError

    def runs(self):
        """Sorted, normalized ``(start, length)`` runs covering the set."""
        raise NotImplementedError

    def rank_le(self, low):
        """Number of stored low values ``<= low``."""
        raise NotImplementedError

    def select_low(self, k):
        """The ``k``-th (0-based) stored low value."""
        raise NotImplementedError

    def contains_low(self, low):
        raise NotImplementedError

    def iter_lows(self):
        for start, length in self.runs():
            for value in range(start, start + length):
                yield value

    def clone(self):
        raise NotImplementedError


class ArrayContainer(Container):
    """Sorted unique uint16 values; payload is ``2 * cardinality`` bytes."""

    kind = "array"

    __slots__ = ("vals",)

    def __init__(self, vals):
        self.vals = list(vals)

    @property
    def cardinality(self):
        return len(self.vals)

    def payload_size(self):
        return 2 * len(self.vals)

    def payload(self):
        if not self.vals:
            return b""
        return struct.pack("<%dH" % len(self.vals), *self.vals)

    def runs(self):
        if not self.vals:
            return ()
        out = []
        start = prev = self.vals[0]
        length = 1
        for value in self.vals[1:]:
            if value == prev + 1:
                length += 1
            else:
                out.append((start, length))
                start = value
                length = 1
            prev = value
        out.append((start, length))
        return tuple(out)

    def rank_le(self, low):
        return bisect_right(self.vals, low)

    def select_low(self, k):
        return self.vals[k]

    def contains_low(self, low):
        i = bisect_left(self.vals, low)
        return i < len(self.vals) and self.vals[i] == low

    def add_low(self, low):
        i = bisect_left(self.vals, low)
        if i == len(self.vals) or self.vals[i] != low:
            self.vals.insert(i, low)

    def remove_low(self, low):
        i = bisect_left(self.vals, low)
        if i < len(self.vals) and self.vals[i] == low:
            self.vals.pop(i)

    def iter_lows(self):
        return iter(self.vals)

    def clone(self):
        return ArrayContainer(self.vals[:])


class BitmapContainer(Container):
    """65536-bit bitmap stored as 1024 little-endian uint64 words."""

    kind = "bitmap"

    __slots__ = ("words", "_card")

    def __init__(self, words=None):
        if words is None:
            self.words = [0] * BITMAP_WORDS
        else:
            self.words = list(words)
            if len(self.words) != BITMAP_WORDS:
                raise BadContainerError(
                    "bitmap container needs %d words, got %d"
                    % (BITMAP_WORDS, len(self.words)))
        self._card = None

    @classmethod
    def from_lows(cls, lows):
        words = [0] * BITMAP_WORDS
        for low in lows:
            words[low >> 6] |= 1 << (low & 63)
        return cls(words)

    @classmethod
    def from_range(cls, lo, hi):
        words = [0] * BITMAP_WORDS
        set_range_words(words, lo, hi)
        return cls(words)

    @classmethod
    def from_runs(cls, runs):
        words = [0] * BITMAP_WORDS
        for start, length in runs:
            set_range_words(words, start, start + length)
        return cls(words)

    @property
    def cardinality(self):
        if self._card is None:
            self._card = sum(_popcount(word) for word in self.words)
        return self._card

    def payload_size(self):
        return BITMAP_BYTES

    def payload(self):
        return struct.pack("<%dQ" % BITMAP_WORDS, *self.words)

    def runs(self):
        segments = []
        for wi, word in enumerate(self.words):
            base = wi << 6
            remaining = word
            while remaining:
                low_bit = remaining & -remaining
                start_bit = low_bit.bit_length() - 1
                shifted = word >> start_bit
                zero_bits = (~shifted) & MASK64
                if zero_bits == 0:
                    run_len = 64 - start_bit
                else:
                    first_zero = (zero_bits & -zero_bits).bit_length() - 1
                    run_len = first_zero
                segments.append((base + start_bit, run_len))
                clear_mask = ((1 << run_len) - 1) << start_bit
                remaining &= ~clear_mask & MASK64
        return normalize_runs(segments)

    def rank_le(self, low):
        word_index = low >> 6
        bit = low & 63
        total = 0
        for wi in range(word_index):
            total += _popcount(self.words[wi])
        total += _popcount(self.words[word_index] & ((1 << (bit + 1)) - 1))
        return total

    def select_low(self, k):
        for wi, word in enumerate(self.words):
            count = _popcount(word)
            if k >= count:
                k -= count
                continue
            target = word
            for _ in range(k):
                target &= target - 1
            lowest = target & -target
            return (wi << 6) + (lowest.bit_length() - 1)
        raise IndexError("bitmap select index out of range")

    def contains_low(self, low):
        return bool((self.words[low >> 6] >> (low & 63)) & 1)

    def add_low(self, low):
        self.words[low >> 6] |= 1 << (low & 63)
        self._card = None

    def remove_low(self, low):
        self.words[low >> 6] &= ~(1 << (low & 63)) & MASK64
        self._card = None

    def add_range(self, lo, hi):
        set_range_words(self.words, lo, hi)
        self._card = None

    def iter_lows(self):
        for wi, word in enumerate(self.words):
            base = wi << 6
            remaining = word
            while remaining:
                low_bit = remaining & -remaining
                yield base + (low_bit.bit_length() - 1)
                remaining ^= low_bit

    def clone(self):
        return BitmapContainer(self.words[:])


class RunContainer(Container):
    """Compressed consecutive runs; payload is ``4 * number_of_runs`` bytes."""

    kind = "run"

    __slots__ = ("_runs",)

    def __init__(self, runs):
        self._runs = normalize_runs(runs)

    @property
    def cardinality(self):
        return sum(length for _, length in self._runs)

    def payload_size(self):
        return 4 * len(self._runs)

    def payload(self):
        return b"".join(
            struct.pack("<HH", start, length - 1)
            for start, length in self._runs
        )

    def runs(self):
        return self._runs

    def rank_le(self, low):
        total = 0
        for start, length in self._runs:
            end = start + length
            if start > low:
                break
            if end <= low + 1:
                total += length
            else:
                total += low - start + 1
                break
        return total

    def select_low(self, k):
        for start, length in self._runs:
            if k >= length:
                k -= length
            else:
                return start + k
        raise IndexError("run select index out of range")

    def contains_low(self, low):
        for start, length in self._runs:
            if start > low:
                return False
            if low < start + length:
                return True
        return False

    def add_low(self, low):
        self._runs = runs_union(self._runs, ((low, 1),))

    def remove_low(self, low):
        self._runs = runs_difference(self._runs, ((low, 1),))

    def clone(self):
        return RunContainer(self._runs)


# ---------------------------------------------------------------------------
# Representation selection: array/bitmap by the 4096 threshold, and run
# only when the run payload is strictly smaller.
# ---------------------------------------------------------------------------

def container_from_sorted_lows(lows):
    lows = list(lows)
    if len(lows) <= ARRAY_MAX_CARD:
        return ArrayContainer(lows)
    return BitmapContainer.from_lows(lows)


def container_from_runs(runs):
    """Build the canonical array/bitmap container for a run sequence."""
    runs = normalize_runs(runs)
    card = sum(length for _, length in runs)
    if card <= ARRAY_MAX_CARD:
        values = []
        for start, length in runs:
            values.extend(range(start, start + length))
        return ArrayContainer(values)
    return BitmapContainer.from_runs(runs)


def maybe_run_container(runs, canonical):
    """Return a RunContainer when it saves bytes versus ``canonical``."""
    runs = normalize_runs(runs)
    if 4 * len(runs) < canonical.payload_size():
        return RunContainer(runs)
    return canonical


def choose_container_from_runs(runs):
    """Pick the smallest payload representation for a run sequence.

    The Roaring threshold splits array (``card <= 4096``, ``2*card`` bytes)
    from bitmap (``8192`` bytes). A run (``4*runs`` bytes) is chosen only
    when it is strictly smaller than that canonical alternative, so a run
    that merely ties is never retained.
    """
    runs = normalize_runs(runs)
    card = sum(length for _, length in runs)
    run_bytes = 4 * len(runs)
    if card <= ARRAY_MAX_CARD:
        if run_bytes < 2 * card:
            return RunContainer(runs)
        values = []
        for start, length in runs:
            values.extend(range(start, start + length))
        return ArrayContainer(values)
    if run_bytes < BITMAP_BYTES:
        return RunContainer(runs)
    return BitmapContainer.from_runs(runs)


# ---------------------------------------------------------------------------
# Deserialization of the two portable headers
# ---------------------------------------------------------------------------

def _unpack(fmt, buf, offset):
    try:
        return struct.unpack_from(fmt, buf, offset)
    except struct.error as exc:  # bounds are checked by callers
        raise TruncatedError("unexpected end of stream") from exc


def _read_array_payload(buf, off, card, slot_end, total, index):
    size = 2 * card
    if off + size > total:
        raise TruncatedError("container %d: truncated array payload" % index)
    if off + size > slot_end:
        raise BadContainerError("container %d: array payload crosses next offset" % index)
    values = list(_unpack("<%dH" % card, buf, off))
    for i in range(1, card):
        if values[i] <= values[i - 1]:
            raise BadContainerError(
                "container %d: array values are not strictly sorted" % index)
    return ArrayContainer(values)


def _read_bitmap_payload(buf, off, card, slot_end, total, index):
    size = BITMAP_BYTES
    if off + size > total:
        raise TruncatedError("container %d: truncated bitmap payload" % index)
    if off + size > slot_end:
        raise BadContainerError("container %d: bitmap payload crosses next offset" % index)
    words = list(_unpack("<%dQ" % BITMAP_WORDS, buf, off))
    container = BitmapContainer(words)
    if container.cardinality != card:
        raise BadContainerError(
            "container %d: bitmap cardinality %d does not match header %d"
            % (index, container.cardinality, card))
    return container


def _read_run_payload(buf, off, slot_end, card, index):
    raw = buf[off:slot_end]
    if len(raw) % 4 != 0:
        # A run is a sequence of fixed 4-byte pairs; a dangling byte means
        # the stream was cut (or the offset table points at garbage).
        raise TruncatedError(
            "container %d: run payload length %d is not a multiple of 4"
            % (index, len(raw)))
    runs = []
    pos = 0
    while pos < len(raw):
        start, length_minus_one = _unpack("<HH", raw, pos)
        pos += 4
        length = length_minus_one + 1
        if start + length > LOW_DOMAIN:
            raise BadContainerError(
                "container %d: run [%d, %d) leaves the 16-bit key"
                % (index, start, start + length))
        runs.append((start, length))
    cursor_end = -1
    total = 0
    for start, length in runs:
        if start < cursor_end:
            raise BadContainerError("container %d: overlapping run intervals" % index)
        cursor_end = start + length
        total += length
    if total != card:
        raise BadContainerError(
            "container %d: run cardinality %d does not match header %d"
            % (index, total, card))
    return RunContainer(runs)


def decode_portable(data):
    """Decode a Roaring portable stream into a :class:`RoaringBitmap`."""
    if isinstance(data, str):
        raise InvalidHexError("decode_portable expects bytes; use RoaringBitmap.from_hex")
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise BadHeaderError("serialized stream must be bytes-like")
    buf = bytes(data)
    total = len(buf)

    if total < 4:
        raise TruncatedError("stream ends before the 4-byte cookie")
    cookie = _unpack("<I", buf, 0)[0]
    magic = cookie & UINT16_MAX

    if magic == COOKIE_NO_RUN:
        if cookie != COOKIE_NO_RUN:
            raise BadHeaderError("no-run cookie 0x%08x has unexpected high bits" % cookie)
        run_header = False
        if total < 8:
            raise TruncatedError("stream ends before the container count")
        count = _unpack("<I", buf, 4)[0]
        pair_pos = 8
        flags_len = 0
    elif magic == COOKIE_RUN:
        run_header = True
        count = (cookie >> 16) + 1
        pair_pos = 4
        flags_len = (count + 7) // 8
    else:
        raise BadCookieError("unknown Roaring cookie 0x%08x" % cookie)

    pair_bytes = 4 * count
    flags_pos = pair_pos + pair_bytes
    offset_pos = flags_pos + flags_len
    header_len = offset_pos + 4 * count
    if header_len > total:
        raise TruncatedError("stream ends before the complete header/offset table")

    keys = []
    cards = []
    pos = pair_pos
    previous_key = -1
    for i in range(count):
        key, card_minus_one = _unpack("<HH", buf, pos)
        pos += 4
        card = card_minus_one + 1
        if key <= previous_key:
            raise BadHeaderError("container keys must be strictly ascending at index %d" % i)
        previous_key = key
        keys.append(key)
        cards.append(card)

    flags = buf[flags_pos:flags_pos + flags_len]
    run_flags = []
    for i in range(count):
        is_run = run_header and bool((flags[i >> 3] >> (i & 7)) & 1)
        run_flags.append(is_run)

    if count:
        offsets = list(_unpack("<%dI" % count, buf, offset_pos))
    else:
        offsets = []

    for i, offset in enumerate(offsets):
        if offset < header_len:
            raise BadOffsetError("offset[%d]=%d points inside the header" % (i, offset))
        if offset > total:
            raise BadOffsetError("offset[%d]=%d is beyond the %d-byte stream"
                                 % (i, offset, total))
        if i > 0 and offset <= offsets[i - 1]:
            raise BadOffsetError("offsets must be strictly increasing at index %d" % i)

    bitmap = RoaringBitmap()
    for i in range(count):
        key = keys[i]
        card = cards[i]
        offset = offsets[i]
        slot_end = offsets[i + 1] if i + 1 < count else total
        if run_flags[i]:
            container = _read_run_payload(buf, offset, slot_end, card, i)
        elif card <= ARRAY_MAX_CARD:
            container = _read_array_payload(buf, offset, card, slot_end, total, i)
        else:
            container = _read_bitmap_payload(buf, offset, card, slot_end, total, i)
        bitmap._containers[key] = container

    if count == 0:
        if header_len != total:
            raise TrailingDataError("%d trailing byte(s) after empty bitmap header"
                                    % (total - header_len))
        return bitmap

    last_key = keys[-1]
    last = bitmap._containers[last_key]
    last_offset = offsets[-1]
    if last.kind == "run":
        last_end = total  # the final run payload fills to EOF by offset contract
    else:
        last_end = last_offset + last.payload_size()
    if last_end < total:
        raise TrailingDataError("%d trailing byte(s) after the last container"
                                % (total - last_end))
    return bitmap


def deserialize(data):
    """Module-level alias for :meth:`RoaringBitmap.from_bytes`."""
    return decode_portable(data)


# ---------------------------------------------------------------------------
# RoaringBitmap
# ---------------------------------------------------------------------------

class RoaringBitmap:
    """A Roaring bitmap over the full uint32 id space."""

    def __init__(self, values=()):
        self._containers = {}
        if isinstance(values, RoaringBitmap):
            for key, container in values._containers.items():
                self._containers[key] = container.clone()
            return
        groups = {}
        for value in values:
            check_u32(value)
            groups.setdefault(value >> 16, []).append(value & UINT16_MAX)
        for key, lows in groups.items():
            self._containers[key] = container_from_sorted_lows(sorted(set(lows)))

    # -- basic collection protocol -----------------------------------------

    def __len__(self):
        return sum(container.cardinality for container in self._containers.values())

    def __bool__(self):
        return bool(self._containers)

    def __iter__(self):
        return self.iter_values()

    def __eq__(self, other):
        if not isinstance(other, RoaringBitmap):
            return NotImplemented
        return self.to_list() == other.to_list()

    def __repr__(self):
        return "RoaringBitmap(cardinality=%d, containers=%d)" % (
            len(self), len(self._containers))

    @property
    def containers(self):
        """Mapping ``high16 key -> container``."""
        return self._containers

    @property
    def values(self):
        """Compatibility view: the set of all uint32 ids (materialised)."""
        return set(self.iter_values())

    # -- construction / mutation -------------------------------------------

    def add(self, value):
        check_u32(value)
        key = value >> 16
        low = value & UINT16_MAX
        container = self._containers.get(key)
        if container is None:
            self._containers[key] = ArrayContainer([low])
            return self
        container.add_low(low)
        self._reconcile(key)
        return self

    def discard(self, value):
        check_u32(value)
        key = value >> 16
        low = value & UINT16_MAX
        container = self._containers.get(key)
        if container is None:
            return self
        container.remove_low(low)
        if container.cardinality == 0:
            del self._containers[key]
        else:
            self._reconcile(key)
        return self

    # Backwards-friendly alias.
    remove = discard

    def range_add(self, lo, hi):
        """Add every id in the half-open interval ``[lo, hi)``.

        Endpoints may be ``0..2**32``; ``hi == 2**32`` covers ids up to
        ``2**32 - 1``.
        """
        check_range_endpoints(lo, hi)
        if lo == hi:
            return self
        first_key = lo >> 16
        last_key = (hi - 1) >> 16
        for key in range(first_key, last_key + 1):
            base = key << 16
            seg_lo = max(lo, base) - base
            seg_hi = min(hi, base + KEY_COUNT) - base
            self._add_low_range(key, seg_lo, seg_hi)
        return self

    def range_remove(self, lo, hi):
        """Remove every id in the half-open interval ``[lo, hi)``."""
        check_range_endpoints(lo, hi)
        if lo == hi:
            return self
        first_key = lo >> 16
        last_key = (hi - 1) >> 16
        for key in range(first_key, last_key + 1):
            base = key << 16
            seg_lo = max(lo, base) - base
            seg_hi = min(hi, base + KEY_COUNT) - base
            container = self._containers.get(key)
            if container is None:
                continue
            runs = runs_difference(container.runs(), ((seg_lo, seg_hi - seg_lo),))
            if not runs:
                del self._containers[key]
                continue
            canonical = container_from_runs(runs)
            if container.kind == "run":
                canonical = maybe_run_container(runs, canonical)
            self._containers[key] = canonical
        return self

    def _add_low_range(self, key, lo, hi):
        # Bulk interval write: fold through the run algebra and choose the
        # smallest representation (runs only when they strictly save space).
        interval = ((lo, hi - lo),)
        container = self._containers.get(key)
        runs = runs_union(container.runs() if container is not None else (),
                          interval)
        self._containers[key] = choose_container_from_runs(runs)

    def _reconcile(self, key):
        """Restore the canonical representation after a point mutation."""
        container = self._containers[key]
        if container.kind == "array":
            if container.cardinality > ARRAY_MAX_CARD:
                self._containers[key] = BitmapContainer.from_lows(container.vals)
        elif container.kind == "bitmap":
            if container.cardinality <= ARRAY_MAX_CARD:
                self._containers[key] = ArrayContainer(list(container.iter_lows()))
        elif container.kind == "run":
            self._containers[key] = choose_container_from_runs(container.runs())

    def run_optimize(self):
        """Convert containers to run encoding wherever it strictly saves bytes."""
        for key in list(self._containers.keys()):
            self._containers[key] = choose_container_from_runs(
                self._containers[key].runs())
        return self

    def optimize(self):
        return self.run_optimize()

    runOptimize = run_optimize

    # -- set operations -----------------------------------------------------

    def combine(self, op, other):
        """Return a new bitmap with ``op`` applied (``self op other``).

        Supported ops: ``AND``, ``OR``, ``XOR``, ``ANDNOT`` (self minus other).
        """
        if not isinstance(other, RoaringBitmap):
            raise TypeError("combine() expects a RoaringBitmap, got %r" % type(other))
        if op not in OPS:
            raise ValueError("unsupported op %r; expected one of %s" % (op, "/".join(OPS)))

        result = RoaringBitmap()
        keys = sorted(set(self._containers) | set(other._containers))
        for key in keys:
            left = self._containers.get(key)
            right = other._containers.get(key)
            left_runs = left.runs() if left is not None else ()
            right_runs = right.runs() if right is not None else ()

            if op == "AND":
                runs = runs_intersect(left_runs, right_runs)
            elif op == "OR":
                runs = runs_union(left_runs, right_runs)
            elif op == "XOR":
                runs = runs_union(
                    runs_difference(left_runs, right_runs),
                    runs_difference(right_runs, left_runs),
                )
            else:  # ANDNOT
                runs = runs_difference(left_runs, right_runs)

            if not runs:
                continue
            canonical = container_from_runs(runs)
            # The run-saving comparison is only revisited when a run
            # container participated in the operation.
            run_seen = ((left is not None and left.kind == "run")
                        or (right is not None and right.kind == "run"))
            if run_seen:
                canonical = maybe_run_container(runs, canonical)
            result._containers[key] = canonical
        return result

    # Convenience operators.
    def __and__(self, other):
        return self.combine("AND", other)

    def __or__(self, other):
        return self.combine("OR", other)

    def __xor__(self, other):
        return self.combine("XOR", other)

    def __sub__(self, other):
        return self.combine("ANDNOT", other)

    # -- queries ------------------------------------------------------------

    def rank(self, x):
        """Count elements ``<= x`` (x is a uint32 id)."""
        check_u32(x, "rank query")
        key = x >> 16
        low = x & UINT16_MAX
        total = 0
        for chunk_key, container in sorted(self._containers.items()):
            if chunk_key < key:
                total += container.cardinality
            elif chunk_key == key:
                return total + container.rank_le(low)
            else:
                break
        return total

    def select(self, k):
        """Return the ``k``-th (0-based) smallest id."""
        if not _is_int(k):
            raise IndexRangeError("select index must be an integer, got %r" % (k,))
        cardinality = len(self)
        if k < 0 or k >= cardinality:
            raise IndexRangeError(
                "select index %d is out of range [0, %d)" % (k, cardinality))
        for key, container in sorted(self._containers.items()):
            card = container.cardinality
            if k >= card:
                k -= card
            else:
                return (key << 16) | container.select_low(k)
        raise IndexRangeError("select index %d is out of range" % k)  # pragma: no cover

    def contains(self, value):
        check_u32(value)
        container = self._containers.get(value >> 16)
        return container is not None and container.contains_low(value & UINT16_MAX)

    __contains__ = contains

    def iter_values(self):
        for key, container in sorted(self._containers.items()):
            base = key << 16
            for low in container.iter_lows():
                yield base | low

    def to_list(self):
        return list(self.iter_values())

    def groups(self):
        """Compatibility helper: ``[(high_key, [low16, ...]), ...]`` sorted."""
        return [
            (key, list(container.iter_lows()))
            for key, container in sorted(self._containers.items())
        ]

    # -- summary / serialization -------------------------------------------

    def summary(self):
        """Chunk summary sorted by high key: key/type/cardinality/bytes."""
        return [
            {
                "key": key,
                "type": container.kind,
                "cardinality": container.cardinality,
                "bytes": container.payload_size(),
            }
            for key, container in sorted(self._containers.items())
        ]

    def serialize(self):
        """Serialize to the canonical Roaring 32-bit portable stream."""
        items = sorted(self._containers.items())
        count = len(items)
        has_run = any(container.kind == "run" for _, container in items)

        if not has_run:
            out = bytearray(struct.pack("<II", COOKIE_NO_RUN, count))
            for key, container in items:
                out += struct.pack("<HH", key, container.cardinality - 1)
            header_len = len(out) + 4 * count
            offsets = []
            payload = bytearray()
            position = header_len
            for key, container in items:
                offsets.append(position)
                part = container.payload()
                payload += part
                position += len(part)
            if count:
                out += struct.pack("<%dI" % count, *offsets)
            out += payload
            return bytes(out)

        flags_len = (count + 7) // 8
        cookie = COOKIE_RUN | ((count - 1) << 16)
        out = bytearray(struct.pack("<I", cookie))
        for key, container in items:
            out += struct.pack("<HH", key, container.cardinality - 1)
        flags = bytearray(flags_len)
        for i, (_, container) in enumerate(items):
            if container.kind == "run":
                flags[i >> 3] |= 1 << (i & 7)
        out += flags

        header_len = len(out) + 4 * count
        offsets = []
        payload = bytearray()
        position = header_len
        for _, container in items:
            offsets.append(position)
            part = container.payload()
            payload += part
            position += len(part)
        out += struct.pack("<%dI" % count, *offsets)
        out += payload
        return bytes(out)

    def to_bytes(self):
        return self.serialize()

    def to_hex(self):
        return self.serialize().hex()

    @classmethod
    def from_bytes(cls, data):
        return decode_portable(data)

    # Allow RoaringBitmap.deserialize(data) as well.
    deserialize = from_bytes

    @classmethod
    def from_hex(cls, text):
        if not isinstance(text, str):
            raise InvalidHexError("hex stream must be a string")
        if not _HEX_RE.match(text):
            raise InvalidHexError("hex stream contains non-hexadecimal characters")
        try:
            raw = bytes.fromhex(text)
        except ValueError as exc:
            raise InvalidHexError("malformed hex stream: %s" % exc) from exc
        return cls.from_bytes(raw)
