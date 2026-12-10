// ranscodec: strict block-wise Order-0/Order-1 rANS archive engine.
// C++17, no third-party dependencies. All malformed input is rejected through
// bounded readers; no unchecked pointer arithmetic or fixed-size slot writes.

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cmath>
#include <cerrno>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <queue>
#include <random>
#include <sstream>
#include <string>
#include <vector>
#if defined(__APPLE__)
#include <sys/resource.h>
#else
#include <sys/resource.h>
#endif

namespace rans {

constexpr uint8_t kMagic[8] = {'R', 'N', 'S', 'C', '0', '1', 0, 0};
constexpr uint32_t kScaleBits = 12;
constexpr uint32_t kScale = 1U << kScaleBits;
constexpr uint32_t kScaleMask = kScale - 1U;
constexpr uint32_t kRansL = 1U << 23;
constexpr uint32_t kRenormLimit = (kRansL >> kScaleBits) << 8; // 2^19
constexpr size_t kMaxBlockSize = 1U << 20;
constexpr size_t kMaxTotalDecoded = 256ULL << 20;

enum Mode : uint8_t {
  MODE_RAW = 0,
  MODE_CONST = 1,
  MODE_RANS_O0 = 2,
  MODE_RANS_O1 = 3,
};

enum RequestedMode {
  REQ_AUTO,
  REQ_RAW,
  REQ_O0,
  REQ_O1,
};

uint32_t crc32_update(uint32_t crc, const uint8_t* data, size_t len) {
  static const std::array<uint32_t, 256> table = [] {
    std::array<uint32_t, 256> t{};
    for (uint32_t i = 0; i < 256; ++i) {
      uint32_t c = i;
      for (int b = 0; b < 8; ++b)
        c = (c & 1U) ? (0xEDB88320U ^ (c >> 1)) : (c >> 1);
      t[i] = c;
    }
    return t;
  }();
  uint32_t c = ~crc;
  for (size_t i = 0; i < len; ++i)
    c = table[(c ^ data[i]) & 0xFFU] ^ (c >> 8);
  return ~c;
}

std::string hex32(uint32_t v) {
  static const char kHex[] = "0123456789abcdef";
  std::string s(8, '0');
  for (int i = 7; i >= 0; --i) {
    s[static_cast<size_t>(i)] = kHex[v & 0xFU];
    v >>= 4;
  }
  return s;
}

void put_u8(std::vector<uint8_t>& out, uint8_t v) { out.push_back(v); }
void put_u16(std::vector<uint8_t>& out, uint16_t v) {
  out.push_back(static_cast<uint8_t>(v & 0xFFU));
  out.push_back(static_cast<uint8_t>((v >> 8) & 0xFFU));
}
void put_u32(std::vector<uint8_t>& out, uint32_t v) {
  out.push_back(static_cast<uint8_t>(v & 0xFFU));
  out.push_back(static_cast<uint8_t>((v >> 8) & 0xFFU));
  out.push_back(static_cast<uint8_t>((v >> 16) & 0xFFU));
  out.push_back(static_cast<uint8_t>((v >> 24) & 0xFFU));
}
void put_bytes(std::vector<uint8_t>& out, const uint8_t* p, size_t n) {
  out.insert(out.end(), p, p + n);
}

class Reader {
 public:
  Reader(const uint8_t* data, size_t size) : data_(data), size_(size) {}

  bool ok() const { return ok_; }
  size_t pos() const { return pos_; }
  size_t remaining() const { return size_ - pos_; }
  const uint8_t* data() const { return data_; }

  bool skip(size_t n) {
    if (!ok_ || n > remaining()) { ok_ = false; return false; }
    pos_ += n;
    return true;
  }

  uint8_t get_u8() {
    if (!ok_ || pos_ >= size_) { ok_ = false; return 0; }
    return data_[pos_++];
  }

  uint16_t get_u16() {
    if (!ok_ || remaining() < 2) { ok_ = false; return 0; }
    uint16_t v = static_cast<uint16_t>(data_[pos_]) |
                 (static_cast<uint16_t>(data_[pos_ + 1]) << 8);
    pos_ += 2;
    return v;
  }

  uint32_t get_u32() {
    if (!ok_ || remaining() < 4) { ok_ = false; return 0; }
    uint32_t v = static_cast<uint32_t>(data_[pos_]) |
                 (static_cast<uint32_t>(data_[pos_ + 1]) << 8) |
                 (static_cast<uint32_t>(data_[pos_ + 2]) << 16) |
                 (static_cast<uint32_t>(data_[pos_ + 3]) << 24);
    pos_ += 4;
    return v;
  }

  const uint8_t* get_bytes(size_t n) {
    if (!ok_ || n > remaining()) { ok_ = false; return nullptr; }
    const uint8_t* p = data_ + pos_;
    pos_ += n;
    return p;
  }

 private:
  const uint8_t* data_;
  size_t size_;
  size_t pos_ = 0;
  bool ok_ = true;
};

struct FrequencyTable {
  std::array<uint16_t, 256> freq{};
  std::array<uint16_t, 256> start{};
  uint16_t active = 0;
};

struct ContextStats {
  std::array<uint32_t, 256> byte{};
  std::array<std::array<uint32_t, 256>, 16> ctx{};
  size_t total = 0;
  bool constant = true;
  uint8_t constant_value = 0;
};

void collect_stats(const uint8_t* data, size_t n, ContextStats& st) {
  st = ContextStats{};
  st.total = n;
  if (n == 0) return;
  uint8_t prev = 0;
  for (size_t i = 0; i < n; ++i) {
    uint8_t b = data[i];
    ++st.byte[b];
    uint8_t c = (i == 0) ? 0 : static_cast<uint8_t>(prev & 0x0F);
    ++st.ctx[c][b];
    prev = b;
  }
  int first = -1;
  for (int s = 0; s < 256; ++s) {
    if (st.byte[s] != 0) {
      if (first < 0) first = s;
      else st.constant = false;
    }
  }
  if (first >= 0) st.constant_value = static_cast<uint8_t>(first);
}

namespace {

struct AllocCandidate {
  int sym;
  uint16_t freq;
  long double gain;
};

struct AllocCompare {
  bool operator()(const AllocCandidate& a, const AllocCandidate& b) const {
    // priority_queue is a max-heap; larger marginal coding gain wins.
    if (a.gain != b.gain) return a.gain < b.gain;
    if (a.sym != b.sym) return a.sym > b.sym;
    return a.freq > b.freq;
  }
};

// Allocate exactly kScale frequency slots. Every observed symbol receives at
// least one slot. Greedily assigning the next slot to the largest estimated
// reduction in Shannon code length gives a near-optimal integer model and is
// stable for highly skewed and extremely sparse distributions.
void build_frequency_table(const uint32_t* counts, FrequencyTable& table) {
  table = FrequencyTable{};
  int active = 0;
  std::priority_queue<AllocCandidate, std::vector<AllocCandidate>, AllocCompare> pq;
  for (int s = 0; s < 256; ++s) {
    if (counts[s] == 0) continue;
    table.freq[s] = 1;
    ++active;
    const long double gain =
        static_cast<long double>(counts[s]) *
        std::log2(static_cast<long double>(2.0L)); // log2(2/1)
    pq.push(AllocCandidate{s, 1, gain});
  }
  table.active = static_cast<uint16_t>(active);
  if (active == 0) {
    table = FrequencyTable{};
    return;
  }
  if (active == 1) {
    for (int s = 0; s < 256; ++s) {
      if (counts[s] != 0) {
        table.freq[s] = kScale;
        table.start[s] = 0;
        return;
      }
    }
    return;
  }

  uint32_t allocated = static_cast<uint32_t>(active);
  while (allocated < kScale) {
    AllocCandidate cur = pq.top();
    pq.pop();
    int s = cur.sym;
    uint16_t f = table.freq[s];
    if (f >= kScale) continue;  // Defensive; impossible for a feasible table.
    ++f;
    table.freq[s] = static_cast<uint16_t>(f);
    ++allocated;
    if (allocated < kScale) {
      const long double gain =
          static_cast<long double>(counts[s]) *
          std::log2(static_cast<long double>(f + 1U) /
                    static_cast<long double>(f));
      pq.push(AllocCandidate{s, f, gain});
    }
  }

  uint32_t cum = 0;
  for (int s = 0; s < 256; ++s) {
    if (table.freq[s] == 0) continue;
    table.start[s] = static_cast<uint16_t>(cum);
    cum += table.freq[s];
  }
  // The allocation loop guarantees the exact sum.
  if (cum != kScale) {
    // This cannot happen, but keep the invariant explicit for future edits.
    table = FrequencyTable{};
  }
}

}  // namespace

bool encode_rans_o0(const uint8_t* data, size_t n, const uint32_t* counts,
                    std::vector<uint8_t>& payload) {
  FrequencyTable table;
  build_frequency_table(counts, table);
  if (table.active == 0) return false;

  std::vector<uint8_t> emitted;
  emitted.reserve(n * 2U);
  uint32_t x = kRansL;

  for (size_t idx = n; idx > 0; --idx) {
    size_t i = idx - 1;
    uint8_t sym = data[i];
    uint32_t f = table.freq[sym];
    if (f == 0) return false;
    uint64_t limit = static_cast<uint64_t>(kRenormLimit) * f;
    while (static_cast<uint64_t>(x) >= limit) {
      emitted.push_back(static_cast<uint8_t>(x & 0xFFU));
      x >>= 8;
    }
    uint32_t q = x / f;
    uint32_t r = x % f;
    uint64_t next = (static_cast<uint64_t>(q) << kScaleBits) + r +
                    table.start[sym];
    if (next > 0xFFFFFFFFULL) return false;
    x = static_cast<uint32_t>(next);
  }

  payload.clear();
  payload.reserve(2U + static_cast<size_t>(3U) * table.active + 4U +
                  emitted.size());
  put_u16(payload, table.active);
  for (int s = 0; s < 256; ++s) {
    if (table.freq[s] == 0) continue;
    put_u8(payload, static_cast<uint8_t>(s));
    put_u16(payload, table.freq[s]);
  }
  put_u32(payload, x);
  for (auto it = emitted.rbegin(); it != emitted.rend(); ++it)
    put_u8(payload, *it);
  return true;
}

bool encode_rans_o1(const uint8_t* data, size_t n, const ContextStats& stats,
                    std::vector<uint8_t>& payload) {
  std::array<FrequencyTable, 16> tables{};
  int active_contexts = 0;
  for (int c = 0; c < 16; ++c) {
    build_frequency_table(stats.ctx[c].data(), tables[c]);
    if (tables[c].active != 0) ++active_contexts;
  }
  if (active_contexts == 0) return false;

  std::vector<uint8_t> emitted;
  emitted.reserve(n * 2U);
  uint32_t x = kRansL;

  for (size_t idx = n; idx > 0; --idx) {
    size_t i = idx - 1;
    uint8_t sym = data[i];
    uint8_t ctx = (i == 0) ? 0
                           : static_cast<uint8_t>(data[i - 1] & 0x0FU);
    const FrequencyTable& table = tables[ctx];
    uint32_t f = table.freq[sym];
    if (f == 0) return false;
    uint64_t limit = static_cast<uint64_t>(kRenormLimit) * f;
    while (static_cast<uint64_t>(x) >= limit) {
      emitted.push_back(static_cast<uint8_t>(x & 0xFFU));
      x >>= 8;
    }
    uint32_t q = x / f;
    uint32_t r = x % f;
    uint64_t next = (static_cast<uint64_t>(q) << kScaleBits) + r +
                    table.start[sym];
    if (next > 0xFFFFFFFFULL) return false;
    x = static_cast<uint32_t>(next);
  }

  payload.clear();
  size_t table_bytes = 1U;
  for (int c = 0; c < 16; ++c)
    if (tables[c].active != 0)
      table_bytes += 3U + static_cast<size_t>(3U) * tables[c].active;
  payload.reserve(table_bytes + 4U + emitted.size());
  put_u8(payload, static_cast<uint8_t>(active_contexts));
  for (int c = 0; c < 16; ++c) {
    const FrequencyTable& table = tables[c];
    if (table.active == 0) continue;
    put_u8(payload, static_cast<uint8_t>(c));
    put_u16(payload, table.active);
    for (int s = 0; s < 256; ++s) {
      if (table.freq[s] == 0) continue;
      put_u8(payload, static_cast<uint8_t>(s));
      put_u16(payload, table.freq[s]);
    }
  }
  put_u32(payload, x);
  for (auto it = emitted.rbegin(); it != emitted.rend(); ++it)
    put_u8(payload, *it);
  return true;
}

struct BlockResult {
  uint8_t mode = MODE_RAW;
  std::vector<uint8_t> payload;
  uint32_t crc = 0;
};

bool encode_block(const uint8_t* data, size_t n, RequestedMode requested,
                  BlockResult& result) {
  result = BlockResult{};
  result.crc = crc32_update(0, data, n);
  if (n == 0) {
    result.mode = MODE_RAW;
    return true;
  }

  ContextStats stats;
  collect_stats(data, n, stats);

  if (requested == REQ_AUTO && stats.constant) {
    result.mode = MODE_CONST;
    result.payload.push_back(stats.constant_value);
    return true;
  }
  if (requested == REQ_RAW) {
    result.mode = MODE_RAW;
    result.payload.assign(data, data + n);
    return true;
  }
  if (requested == REQ_O0) {
    result.mode = MODE_RANS_O0;
    return encode_rans_o0(data, n, stats.byte.data(), result.payload);
  }
  if (requested == REQ_O1) {
    result.mode = MODE_RANS_O1;
    return encode_rans_o1(data, n, stats, result.payload);
  }

  // Cheap information-theoretic selection. The chosen encoder is still
  // measured below and falls back to RAW if its complete payload is not
  // smaller than the uncompressed block.
  double o0_bits = 0.0;
  size_t o0_active = 0;
  for (int s = 0; s < 256; ++s) {
    uint32_t c = stats.byte[s];
    if (c == 0) continue;
    ++o0_active;
    o0_bits += static_cast<double>(c) *
               std::log2(static_cast<double>(n) / static_cast<double>(c));
  }
  double o0_estimate = o0_bits / 8.0 +
                      static_cast<double>(2U + 3U * o0_active) + 16.0;

  double o1_bits = 0.0;
  size_t o1_table_bytes = 1U;
  for (int c = 0; c < 16; ++c) {
    uint32_t context_total = 0;
    size_t active_symbols = 0;
    for (int s = 0; s < 256; ++s) {
      context_total += stats.ctx[c][s];
      if (stats.ctx[c][s] != 0) ++active_symbols;
    }
    if (context_total == 0) continue;
    o1_table_bytes += 3U + 3U * active_symbols;
    for (int s = 0; s < 256; ++s) {
      uint32_t count = stats.ctx[c][s];
      if (count == 0) continue;
      o1_bits += static_cast<double>(count) *
                 std::log2(static_cast<double>(context_total) /
                           static_cast<double>(count));
    }
  }
  double o1_estimate = o1_bits / 8.0 +
                      static_cast<double>(o1_table_bytes) + 16.0;

  RequestedMode choice = REQ_RAW;
  double best_estimate = static_cast<double>(n);
  if (o0_estimate < best_estimate) {
    best_estimate = o0_estimate;
    choice = REQ_O0;
  }
  if (o1_estimate < best_estimate) {
    choice = REQ_O1;
  }

  if (choice == REQ_RAW) {
    result.mode = MODE_RAW;
    result.payload.assign(data, data + n);
    return true;
  }

  std::vector<uint8_t> compressed;
  bool encoded = (choice == REQ_O0)
                     ? encode_rans_o0(data, n, stats.byte.data(), compressed)
                     : encode_rans_o1(data, n, stats, compressed);
  if (!encoded) return false;
  if (compressed.size() >= n) {
    result.mode = MODE_RAW;
    result.payload.assign(data, data + n);
    return true;
  }
  result.mode = (choice == REQ_O0) ? MODE_RANS_O0 : MODE_RANS_O1;
  result.payload = std::move(compressed);
  return true;
}

bool encode_archive(const uint8_t* data, size_t length, size_t block_size,
                    RequestedMode requested, std::vector<uint8_t>& out,
                    uint32_t& block_count) {
  if (block_size < 256U || block_size > kMaxBlockSize) return false;
  uint64_t count64 = (length == 0) ? 1ULL
                                   : ((length - 1U) / block_size + 1U);
  if (count64 > std::numeric_limits<uint32_t>::max()) return false;
  uint32_t count = static_cast<uint32_t>(count64);
  block_count = count;

  out.clear();
  out.insert(out.end(), kMagic, kMagic + sizeof(kMagic));
  put_u32(out, count);

  size_t offset = 0;
  for (uint32_t b = 0; b < count; ++b) {
    size_t block_len = (length == 0)
                           ? 0
                           : std::min(block_size, length - offset);
    const uint8_t* block_data = (block_len == 0) ? nullptr : data + offset;
    BlockResult block;
    if (!encode_block(block_data, block_len, requested, block)) return false;
    if (block.payload.size() > std::numeric_limits<uint32_t>::max())
      return false;

    put_u8(out, block.mode);
    put_u32(out, static_cast<uint32_t>(block_len));
    put_u32(out, static_cast<uint32_t>(block.payload.size()));
    put_u32(out, block.crc);
    put_bytes(out, block.payload.data(), block.payload.size());
    offset += block_len;
  }
  return offset == length;
}

struct DecodedTable {
  std::array<uint16_t, 256> freq{};
  std::array<uint16_t, 256> start{};
  std::array<uint8_t, kScale> slot{};
  bool valid = false;
};

bool parse_o0_table(Reader& r, DecodedTable& table) {
  uint16_t active = r.get_u16();
  if (!r.ok() || active == 0 || active > 256) return false;
  std::array<bool, 256> seen{};
  uint32_t sum = 0;
  for (uint16_t i = 0; i < active; ++i) {
    uint8_t sym = r.get_u8();
    uint16_t freq = r.get_u16();
    if (!r.ok() || freq == 0 || freq > kScale || seen[sym]) return false;
    seen[sym] = true;
    if (static_cast<uint64_t>(sum) + freq > kScale) return false;
    table.freq[sym] = freq;
    table.start[sym] = static_cast<uint16_t>(sum);
    for (uint32_t k = 0; k < freq; ++k)
      table.slot[sum + k] = sym;
    sum += freq;
  }
  if (sum != kScale) return false;
  table.valid = true;
  return true;
}

bool parse_o1_tables(Reader& r, std::array<DecodedTable, 16>& tables) {
  uint8_t context_count = r.get_u8();
  if (!r.ok() || context_count == 0 || context_count > 16) return false;
  std::array<bool, 16> seen_context{};
  for (uint8_t ci = 0; ci < context_count; ++ci) {
    uint8_t context = r.get_u8();
    uint16_t active = r.get_u16();
    if (!r.ok() || context >= 16 || seen_context[context] ||
        active == 0 || active > 256)
      return false;
    seen_context[context] = true;

    DecodedTable& table = tables[context];
    std::array<bool, 256> seen_symbol{};
    uint32_t sum = 0;
    for (uint16_t i = 0; i < active; ++i) {
      uint8_t sym = r.get_u8();
      uint16_t freq = r.get_u16();
      if (!r.ok() || freq == 0 || freq > kScale || seen_symbol[sym])
        return false;
      seen_symbol[sym] = true;
      if (static_cast<uint64_t>(sum) + freq > kScale) return false;
      table.freq[sym] = freq;
      table.start[sym] = static_cast<uint16_t>(sum);
      for (uint32_t k = 0; k < freq; ++k)
        table.slot[sum + k] = sym;
      sum += freq;
    }
    if (sum != kScale) return false;
    table.valid = true;
  }
  return true;
}

bool rans_decode_one(Reader& r, const DecodedTable& table, uint32_t& state,
                     uint8_t& symbol) {
  if (!table.valid) return false;
  uint32_t slot = state & kScaleMask;
  uint8_t sym = table.slot[slot];
  uint32_t freq = table.freq[sym];
  if (freq == 0 || slot < table.start[sym]) return false;

  uint64_t next = static_cast<uint64_t>(freq) * (state >> kScaleBits) +
                  slot - table.start[sym];
  if (next > 0xFFFFFFFFULL) return false;
  state = static_cast<uint32_t>(next);
  symbol = sym;

  while (state < kRansL) {
    uint8_t byte = r.get_u8();
    if (!r.ok()) return false;
    state = (state << 8) | static_cast<uint32_t>(byte);
  }
  return true;
}

bool decode_one_block(uint8_t mode, uint32_t raw_len, const uint8_t* payload,
                      size_t payload_len, uint32_t expected_crc,
                      std::vector<uint8_t>& block) {
  if (raw_len > kMaxBlockSize) return false;
  block.assign(raw_len, 0);

  if (mode == MODE_RAW) {
    if (payload_len != raw_len) return false;
    if (raw_len != 0) std::memcpy(block.data(), payload, raw_len);
  } else if (mode == MODE_CONST) {
    if (raw_len == 0 || payload_len != 1) return false;
    block.assign(raw_len, payload[0]);
  } else if (mode == MODE_RANS_O0) {
    Reader r(payload, payload_len);
    DecodedTable table;
    if (!parse_o0_table(r, table)) return false;
    uint32_t state = r.get_u32();
    if (!r.ok()) return false;
    for (uint32_t i = 0; i < raw_len; ++i) {
      uint8_t sym = 0;
      if (!rans_decode_one(r, table, state, sym)) return false;
      block[i] = sym;
    }
    if (!r.ok() || r.pos() != payload_len || state != kRansL) return false;
  } else if (mode == MODE_RANS_O1) {
    Reader r(payload, payload_len);
    std::array<DecodedTable, 16> tables{};
    if (!parse_o1_tables(r, tables)) return false;
    uint32_t state = r.get_u32();
    if (!r.ok()) return false;
    uint8_t previous = 0;
    for (uint32_t i = 0; i < raw_len; ++i) {
      uint8_t context = (i == 0) ? 0
                                 : static_cast<uint8_t>(previous & 0x0FU);
      if (!tables[context].valid) return false;
      uint8_t sym = 0;
      if (!rans_decode_one(r, tables[context], state, sym)) return false;
      block[i] = sym;
      previous = sym;
    }
    if (!r.ok() || r.pos() != payload_len || state != kRansL) return false;
  } else {
    return false;
  }

  uint32_t actual_crc = crc32_update(0, block.data(), block.size());
  return actual_crc == expected_crc;
}

bool decode_archive(const uint8_t* data, size_t length,
                     std::vector<uint8_t>& output) {
  output.clear();
  Reader reader(data, length);
  if (length < sizeof(kMagic) + 4U ||
      std::memcmp(data, kMagic, sizeof(kMagic)) != 0)
    return false;
  reader.skip(sizeof(kMagic));
  uint32_t block_count = reader.get_u32();
  if (!reader.ok()) return false;

  // Every block needs at least its 13-byte header. This also makes the
  // count loop bounded without relying on the untrusted count alone.
  if (block_count > (length - 12U) / 13U) return false;

  uint64_t total_decoded = 0;
  for (uint32_t b = 0; b < block_count; ++b) {
    if (reader.remaining() < 13U) return false;
    uint8_t mode = reader.get_u8();
    uint32_t raw_len = reader.get_u32();
    uint32_t payload_len = reader.get_u32();
    uint32_t crc = reader.get_u32();
    if (!reader.ok()) return false;
    if (payload_len > reader.remaining()) return false;
    const uint8_t* payload = reader.data() + reader.pos();

    std::vector<uint8_t> block;
    if (!decode_one_block(mode, raw_len, payload, payload_len, crc, block))
      return false;
    if (total_decoded + block.size() > kMaxTotalDecoded) return false;
    total_decoded += block.size();
    output.insert(output.end(), block.begin(), block.end());

    if (!reader.skip(payload_len)) return false;
  }
  return reader.ok() && reader.pos() == length;
}

bool read_file(const std::string& path, std::vector<uint8_t>& data) {
  std::ifstream in(path, std::ios::binary);
  if (!in) return false;
  in.seekg(0, std::ios::end);
  std::streamoff size = in.tellg();
  if (size < 0 ||
      static_cast<uint64_t>(size) > std::numeric_limits<size_t>::max())
    return false;
  data.resize(static_cast<size_t>(size));
  if (size > 0) {
    in.seekg(0, std::ios::beg);
    in.read(reinterpret_cast<char*>(data.data()), size);
  }
  return static_cast<bool>(in);
}

bool write_file(const std::string& path, const std::vector<uint8_t>& data) {
  std::ofstream out(path, std::ios::binary | std::ios::trunc);
  if (!out) return false;
  if (!data.empty())
    out.write(reinterpret_cast<const char*>(data.data()),
              static_cast<std::streamsize>(data.size()));
  out.close();
  return !out.fail();
}

bool parse_decimal_u32(const std::string& text, uint32_t& value) {
  if (text.empty() || text.size() > 10) return false;
  for (char c : text)
    if (c < '0' || c > '9') return false;
  errno = 0;
  char* end = nullptr;
  unsigned long parsed = std::strtoul(text.c_str(), &end, 10);
  if (errno == ERANGE || end != text.c_str() + text.size() ||
      parsed > std::numeric_limits<uint32_t>::max())
    return false;
  value = static_cast<uint32_t>(parsed);
  return true;
}

bool parse_requested_mode(const std::string& text, RequestedMode& mode) {
  if (text == "AUTO") mode = REQ_AUTO;
  else if (text == "RAW") mode = REQ_RAW;
  else if (text == "O0") mode = REQ_O0;
  else if (text == "O1") mode = REQ_O1;
  else return false;
  return true;
}

int print_invalid() {
  std::cout << "{\"error\":\"INVALID\"}\n";
  return 1;
}

int run_script(const std::string& script_path) {
  std::ifstream script(script_path);
  if (!script) return print_invalid();

  std::string line;
  while (std::getline(script, line)) {
    if (size_t comment = line.find('#'); comment != std::string::npos)
      line.erase(comment);

    std::vector<std::string> tokens;
    std::string token;
    std::istringstream input(line);
    while (input >> token) tokens.push_back(token);
    if (tokens.empty()) continue;

    const std::string& op = tokens[0];
    if (op == "ENCODE") {
      if (tokens.size() < 3 || tokens.size() > 5) return print_invalid();
      RequestedMode requested = REQ_AUTO;
      size_t block_size = 65536;
      if (tokens.size() >= 4 &&
          !parse_requested_mode(tokens[3], requested))
        return print_invalid();
      if (tokens.size() == 5) {
        uint32_t parsed_size = 0;
        if (!parse_decimal_u32(tokens[4], parsed_size) ||
            parsed_size < 256U || parsed_size > kMaxBlockSize)
          return print_invalid();
        block_size = parsed_size;
      }

      std::vector<uint8_t> input_data;
      if (!read_file(tokens[1], input_data)) return print_invalid();
      std::vector<uint8_t> encoded;
      uint32_t block_count = 0;
      if (!encode_archive(input_data.data(), input_data.size(), block_size,
                          requested, encoded, block_count))
        return print_invalid();
      if (!write_file(tokens[2], encoded)) return print_invalid();

      uint32_t crc = input_data.empty()
                         ? 0U
                         : crc32_update(0, input_data.data(),
                                        input_data.size());
      double ratio = input_data.empty()
                         ? 0.0
                         : static_cast<double>(encoded.size()) /
                               static_cast<double>(input_data.size());
      std::cout << std::fixed << std::setprecision(6)
                << "{\"op\":\"encode\",\"ok\":true,\"raw_bytes\":"
                << input_data.size()
                << ",\"encoded_bytes\":" << encoded.size()
                << ",\"ratio\":" << ratio
                << ",\"blocks\":" << block_count
                << ",\"crc32\":\"" << hex32(crc) << "\"}\n";
    } else if (op == "DECODE") {
      if (tokens.size() != 3) return print_invalid();
      std::vector<uint8_t> input_data;
      std::vector<uint8_t> decoded;
      if (!read_file(tokens[1], input_data) ||
          !decode_archive(input_data.data(), input_data.size(), decoded)) {
        std::cout << "{\"op\":\"decode\",\"ok\":false,\"error\":\"CORRUPT\"}\n";
        continue;
      }
      if (!write_file(tokens[2], decoded)) return print_invalid();
      uint32_t crc = decoded.empty() ? 0U
                                     : crc32_update(0, decoded.data(),
                                                   decoded.size());
      std::cout << "{\"op\":\"decode\",\"ok\":true,\"raw_bytes\":"
                << decoded.size() << ",\"crc32\":\"" << hex32(crc)
                << "\"}\n";
    } else {
      return print_invalid();
    }
  }
  return 0;
}

struct Xorshift64 {
  uint64_t state;
  explicit Xorshift64(uint64_t seed = 0x9E3779B97F4A7C15ULL) : state(seed) {}
  uint64_t next() {
    uint64_t x = state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    state = x;
    return x;
  }
};

void fill_correlated_block(std::vector<uint8_t>& data, size_t block_index,
                           size_t base, size_t block_size) {
  data[base] = static_cast<uint8_t>((block_index & 0x0FU) << 4);
  for (size_t i = 1; i < block_size; ++i) {
    uint8_t context = data[base + i - 1] & 0x0FU;
    uint8_t next_low = static_cast<uint8_t>((context + 1U) & 0x0FU);
    data[base + i] = static_cast<uint8_t>((context << 4) | next_low);
  }
}

void generate_benchmark_input(std::vector<uint8_t>& data) {
  constexpr size_t kBlock = 65536;
  constexpr size_t kBlocks = 256;
  data.assign(kBlock * kBlocks, 0);
  for (size_t b = 0; b < kBlocks; ++b) {
    size_t base = b * kBlock;
    if (b < 32) {
      Xorshift64 rng(0x123456789ABCDEF0ULL ^ (b * 0x9E3779B1ULL + 1));
      for (size_t i = 0; i < kBlock; ++i) {
        uint64_t r = rng.next();
        uint32_t bucket = static_cast<uint32_t>(r % 100000U);
        uint8_t value;
        if (bucket < 99700U) value = 0x00;
        else if (bucket < 99900U)
          value = static_cast<uint8_t>(1U + (r >> 16) % 20U);
        else value = static_cast<uint8_t>(r >> 24);
        data[base + i] = value;
      }
    } else if (b < 64) {
      std::fill(data.begin() + static_cast<std::ptrdiff_t>(base),
                data.begin() + static_cast<std::ptrdiff_t>(base + kBlock),
                static_cast<uint8_t>(0xA5));
    } else if (b < 96) {
      Xorshift64 rng(0xFEDCBA9876543210ULL ^ (b * 0xBF58476D1CE4E5B9ULL));
      for (size_t i = 0; i < kBlock; ++i)
        data[base + i] = static_cast<uint8_t>(rng.next() >> 32);
    } else {
      fill_correlated_block(data, b, base, kBlock);
    }
  }
}

uint64_t peak_rss_bytes() {
  struct rusage usage {};
  if (getrusage(RUSAGE_SELF, &usage) != 0) return 0;
#if defined(__APPLE__)
  return static_cast<uint64_t>(usage.ru_maxrss);
#else
  return static_cast<uint64_t>(usage.ru_maxrss) * 1024ULL;
#endif
}

int run_bench() {
  constexpr size_t kBlock = 65536;
  constexpr size_t kBlocks = 256;
  constexpr size_t kRawBytes = kBlock * kBlocks;

  std::vector<uint8_t> source;
  generate_benchmark_input(source);

  std::vector<uint8_t> encoded;
  std::vector<uint8_t> decoded;
  decoded.reserve(kRawBytes);  // Avoid geometric reallocation peak.
  uint32_t block_count = 0;

  using Clock = std::chrono::steady_clock;
  auto start = Clock::now();
  if (!encode_archive(source.data(), source.size(), kBlock, REQ_AUTO, encoded,
                      block_count)) {
    std::cout << "{\"ok\":false,\"error\":\"ENCODE_FAILED\"}\n";
    return 1;
  }
  auto encoded_at = Clock::now();
  if (!decode_archive(encoded.data(), encoded.size(), decoded)) {
    std::cout << "{\"ok\":false,\"error\":\"DECODE_FAILED\"}\n";
    return 1;
  }
  auto decoded_at = Clock::now();

  bool exact = decoded.size() == source.size() &&
               std::memcmp(decoded.data(), source.data(), source.size()) == 0;

  bool corrupt_rejected = true;
  auto reject_bad = [&](const std::vector<uint8_t>& bad) {
    std::vector<uint8_t> out;
    if (decode_archive(bad.data(), bad.size(), out))
      corrupt_rejected = false;
  };

  size_t trunc_len = std::min(encoded.size(), size_t(4096));
  std::vector<uint8_t> truncated(encoded.begin(),
                                encoded.begin() + trunc_len);
  reject_bad(truncated);

  std::vector<uint8_t> bad_header = encoded;
  if (bad_header.size() >= 17) {
    // First block header begins at byte 12: mode at 12, raw_len at 13..16.
    bad_header[13] = 0xFF;
    bad_header[14] = 0xFF;
    bad_header[15] = 0xFF;
    bad_header[16] = 0xFF;
  }
  reject_bad(bad_header);

  std::vector<uint8_t> flipped = encoded;
  if (!flipped.empty()) flipped[flipped.size() / 2] ^= 0xA5U;
  reject_bad(flipped);

  auto finish = Clock::now();
  double encode_seconds =
      std::chrono::duration<double>(encoded_at - start).count();
  double decode_seconds =
      std::chrono::duration<double>(decoded_at - encoded_at).count();
  double corrupt_seconds =
      std::chrono::duration<double>(finish - decoded_at).count();
  double seconds = std::chrono::duration<double>(finish - start).count();
  uint64_t rss = peak_rss_bytes();
  bool ok = exact && corrupt_rejected;
  double ratio = static_cast<double>(encoded.size()) /
                 static_cast<double>(kRawBytes);

  std::cout << std::fixed << std::setprecision(6)
            << "{\"ok\":" << (ok ? "true" : "false")
            << ",\"raw_bytes\":" << kRawBytes
            << ",\"encoded_bytes\":" << encoded.size()
            << ",\"blocks\":" << block_count
            << ",\"ratio\":" << ratio
            << ",\"seconds\":" << seconds
            << ",\"encode_seconds\":" << encode_seconds
            << ",\"decode_seconds\":" << decode_seconds
            << ",\"corrupt_check_seconds\":" << corrupt_seconds
            << ",\"roundtrip_exact\":" << (exact ? "true" : "false")
            << ",\"corrupt_rejected\":" << (corrupt_rejected ? "true" : "false")
            << ",\"peak_rss_bytes\":" << rss
            << ",\"peak_rss_mib\":" << (static_cast<double>(rss) /
                                       (1024.0 * 1024.0))
            << "}\n";
  return ok ? 0 : 1;
}

bool selftest_roundtrip(const std::vector<uint8_t>& input,
                        RequestedMode requested, size_t block_size,
                        int& case_count) {
  std::vector<uint8_t> encoded;
  std::vector<uint8_t> decoded;
  uint32_t blocks = 0;
  if (!encode_archive(input.data(), input.size(), block_size, requested,
                       encoded, blocks)) {
    std::cerr << "selftest encode failed size=" << input.size() << "\n";
    return false;
  }
  if (!decode_archive(encoded.data(), encoded.size(), decoded)) {
    std::cerr << "selftest decode failed size=" << input.size()
              << " mode=" << static_cast<int>(requested) << "\n";
    return false;
  }
  if (decoded != input) {
    std::cerr << "selftest mismatch size=" << input.size()
              << " mode=" << static_cast<int>(requested) << "\n";
    return false;
  }
  ++case_count;
  return true;
}

int run_selftest() {
  int cases = 0;
  int mutations = 0;

  std::vector<uint8_t> empty;
  std::vector<uint8_t> one(1, 0x7F);
  std::vector<uint8_t> constant(65536, 0x5A);
  std::vector<uint8_t> skew(65536, 0x00);
  for (int i = 0; i < 96; ++i) {
    size_t pos = static_cast<size_t>((i * 1009 + 17) %
                                    static_cast<int>(skew.size()));
    skew[pos] = static_cast<uint8_t>(1 + (i % 255));
  }
  std::vector<uint8_t> random(65536);
  {
    Xorshift64 rng(0xABCDEF0123456789ULL);
    for (auto& b : random) b = static_cast<uint8_t>(rng.next() >> 32);
  }
  std::vector<uint8_t> correlated(65536);
  fill_correlated_block(correlated, 7, 0, correlated.size());
  std::vector<uint8_t> patterned(4096);
  for (size_t i = 0; i < patterned.size(); ++i)
    patterned[i] = static_cast<uint8_t>((i * 17U + i / 3U) & 0xFFU);
  std::vector<uint8_t> all_values(65536);
  for (size_t i = 0; i < all_values.size(); ++i)
    all_values[i] = static_cast<uint8_t>(i & 0xFFU);
  std::vector<uint8_t> repeated(480);
  const char* phrase = "AAABBBCCCDDD";
  for (size_t i = 0; i < repeated.size(); ++i)
    repeated[i] = static_cast<uint8_t>(phrase[i % 12]);

  const std::vector<std::vector<uint8_t>*> inputs = {
      &empty, &one, &constant, &skew, &random, &correlated,
      &patterned, &all_values, &repeated};
  const size_t block_sizes[] = {256, 1024, 4096, 65536};
  const RequestedMode modes[] = {REQ_AUTO, REQ_O0, REQ_O1, REQ_RAW};

  for (const auto* input : inputs) {
    for (size_t bs : block_sizes) {
      if (!selftest_roundtrip(*input, REQ_AUTO, bs, cases)) return 1;
    }
    for (RequestedMode mode : modes) {
      if (!selftest_roundtrip(*input, mode, 4096, cases)) return 1;
    }
  }

  std::vector<uint8_t> valid;
  uint32_t valid_blocks = 0;
  if (!encode_archive(patterned.data(), patterned.size(), 1024, REQ_AUTO,
                      valid, valid_blocks))
    return 1;

  const size_t flip_limit = std::min(valid.size(), size_t(160));
  for (size_t offset = 0; offset < flip_limit; ++offset) {
    std::vector<uint8_t> bad = valid;
    bad[offset] ^= 0x01U;
    std::vector<uint8_t> out;
    if (decode_archive(bad.data(), bad.size(), out)) {
      std::cerr << "selftest accepted flipped byte at " << offset << "\n";
      return 1;
    }
    ++mutations;
  }

  const size_t trunc_lengths[] = {0, 1, 7, 8, 11, 12, 13, 20, 31, 64,
                                  std::min(valid.size(), size_t(256))};
  for (size_t length : trunc_lengths) {
    if (length > valid.size()) continue;
    std::vector<uint8_t> bad(valid.begin(), valid.begin() + length);
    std::vector<uint8_t> out;
    if (decode_archive(bad.data(), bad.size(), out)) {
      std::cerr << "selftest accepted truncation length " << length << "\n";
      return 1;
    }
    ++mutations;
  }

  std::vector<uint8_t> bad_count = valid;
  if (bad_count.size() > 26) {
    // Corrupt the first O0 table's active-symbol count.
    bad_count[25] = 0xFF;
    bad_count[26] = 0x00;
  }
  std::vector<uint8_t> out;
  if (decode_archive(bad_count.data(), bad_count.size(), out)) {
    std::cerr << "selftest accepted corrupted count table\n";
    return 1;
  }
  ++mutations;

  // Broad deterministic mutation fuzzing across every container mode.
  std::vector<std::vector<uint8_t>> seeds;
  seeds.push_back(valid);
  {
    std::vector<uint8_t> seed;
    uint32_t seed_blocks = 0;
    if (!encode_archive(patterned.data(), patterned.size(), 1024, REQ_O0,
                        seed, seed_blocks)) {
      std::cerr << "selftest failed to build O0 seed\n";
      return 1;
    }
    seeds.push_back(std::move(seed));
  }
  {
    std::vector<uint8_t> seed;
    uint32_t seed_blocks = 0;
    if (!encode_archive(correlated.data(), 4096, 1024, REQ_O1, seed,
                        seed_blocks)) {
      std::cerr << "selftest failed to build O1 seed\n";
      return 1;
    }
    seeds.push_back(std::move(seed));
  }
  {
    std::vector<uint8_t> seed;
    uint32_t seed_blocks = 0;
    if (!encode_archive(constant.data(), 1000, 256, REQ_AUTO, seed,
                        seed_blocks)) {
      std::cerr << "selftest failed to build CONST seed\n";
      return 1;
    }
    seeds.push_back(std::move(seed));
  }
  seeds.push_back(std::vector<uint8_t>{});
  {
    std::vector<uint8_t> empty_archive;
    uint32_t seed_blocks = 0;
    if (!encode_archive(empty.data(), empty.size(), 256, REQ_AUTO,
                        empty_archive, seed_blocks)) {
      std::cerr << "selftest failed to build empty seed\n";
      return 1;
    }
    seeds.push_back(std::move(empty_archive));
  }

  auto reject_mutation = [&](const std::vector<uint8_t>& bad,
                             const char* label) -> bool {
    std::vector<uint8_t> decoded;
    if (decode_archive(bad.data(), bad.size(), decoded)) {
      std::cerr << "selftest accepted mutation: " << label
                << " size=" << bad.size() << "\n";
      return false;
    }
    ++mutations;
    return true;
  };

  for (size_t seed_index = 0; seed_index < seeds.size(); ++seed_index) {
    const std::vector<uint8_t>& seed = seeds[seed_index];
    for (size_t offset = 0; offset < seed.size(); ++offset) {
      std::vector<uint8_t> bad = seed;
      bad[offset] ^= 0x01U;
      char label[64];
      std::snprintf(label, sizeof(label), "flip seed=%zu offset=%zu",
                    seed_index, offset);
      if (!reject_mutation(bad, label)) return 1;
    }
    size_t trunc_limit = std::min(seed.size(), size_t(256));
    for (size_t length = 0; length <= trunc_limit && length < seed.size();
         ++length) {
      std::vector<uint8_t> bad(seed.begin(), seed.begin() + length);
      char label[64];
      std::snprintf(label, sizeof(label), "trunc seed=%zu length=%zu",
                    seed_index, length);
      if (!reject_mutation(bad, label)) return 1;
    }
  }

  std::cout << "{\"selftest\":\"ok\",\"roundtrip_cases\":" << cases
            << ",\"mutation_checks\":" << mutations << "}\n";
  return 0;
}

}  // namespace rans

int main(int argc, char** argv) {
  if (argc < 2) return 2;
  std::string command = argv[1];
  if (command == "run" && argc == 3) return rans::run_script(argv[2]);
  if (command == "bench" && argc == 2) return rans::run_bench();
  if (command == "selftest" && argc == 2) return rans::run_selftest();
  std::cerr << "usage: ranscodec run <script> | bench | selftest\n";
  return 2;
}
