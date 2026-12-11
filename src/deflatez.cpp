// deflatez — zero-dependency, lossless RFC 1951 DEFLATE codec with the
// "DFZ1" container and a fully resumable, chunk-fed adversarial decoder.
//
// Container layout (little-endian):
//   "DFZ1" (4 bytes) | raw RFC1951 DEFLATE bit stream | CRC32 (u32) | raw len (u32)
//
// The decoder is an explicit state machine: every bit read is atomic with
// respect to the bytes currently available, so feeding arbitrary byte
// boundaries (1 byte at a time or cyclic irregular spans) never loses state.

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <queue>
#include <sstream>
#include <string>
#include <vector>

#include <sys/resource.h>

namespace dfz {

// ---------------------------------------------------------------------------
// CRC32 (IEEE 802.3, polynomial 0xEDB88320)
// ---------------------------------------------------------------------------

class Crc32 {
public:
    Crc32() = default;

    void update(const uint8_t* p, size_t n) {
        const uint32_t* table = crcTable();
        for (size_t i = 0; i < n; ++i) {
            crc_ = table[(crc_ ^ p[i]) & 0xFFu] ^ (crc_ >> 8);
        }
    }

    uint32_t value() const { return crc_ ^ 0xFFFFFFFFu; }

private:
    static const uint32_t* crcTable() {
        static uint32_t table[256];
        static bool ready = false;
        if (!ready) {
            for (uint32_t i = 0; i < 256; ++i) {
                uint32_t c = i;
                for (int k = 0; k < 8; ++k) {
                    c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
                }
                table[i] = c;
            }
            ready = true;
        }
        return table;
    }

    uint32_t crc_ = 0xFFFFFFFFu;
};

static uint32_t crc32Bytes(const std::vector<uint8_t>& v) {
    Crc32 c;
    c.update(v.data(), v.size());
    return c.value();
}

static void appendLe32(std::vector<uint8_t>& out, uint32_t v) {
    out.push_back(static_cast<uint8_t>(v & 0xFFu));
    out.push_back(static_cast<uint8_t>((v >> 8) & 0xFFu));
    out.push_back(static_cast<uint8_t>((v >> 16) & 0xFFu));
    out.push_back(static_cast<uint8_t>((v >> 24) & 0xFFu));
}

static uint32_t readLe32(const uint8_t* p) {
    return uint32_t(p[0]) | (uint32_t(p[1]) << 8) |
           (uint32_t(p[2]) << 16) | (uint32_t(p[3]) << 24);
}

static std::string hex8(uint32_t v) {
    static const char* d = "0123456789abcdef";
    std::string s(8, '0');
    for (int i = 0; i < 8; ++i) s[7 - i] = d[(v >> (4 * i)) & 0xFu];
    return s;
}

// ---------------------------------------------------------------------------
// Bit writer: raw integers are written LSB-first (RFC 1951 3.1.1); Huffman
// codes are emitted MSB-first through writeCode().
// ---------------------------------------------------------------------------

class BitWriter {
public:
    void writeBits(uint32_t v, int nbits) {
        if (nbits == 0) return;
        const uint32_t mask = (nbits == 32) ? 0xFFFFFFFFu
                                            : ((1u << nbits) - 1u);
        acc_ |= static_cast<uint64_t>(v & mask) << n_;
        n_ += nbits;
        while (n_ >= 8) {
            out_.push_back(static_cast<uint8_t>(acc_ & 0xFFu));
            acc_ >>= 8;
            n_ -= 8;
        }
    }

    void writeCode(uint32_t code, int len) {
        for (int i = len - 1; i >= 0; --i) {
            writeBits((code >> i) & 1u, 1);
        }
    }

    void align() {
        if (n_ > 0) {
            out_.push_back(static_cast<uint8_t>(acc_ & 0xFFu));
            acc_ = 0;
            n_ = 0;
        }
    }

    void writeRawBytes(const uint8_t* p, size_t n) {
        align();
        out_.insert(out_.end(), p, p + n);
    }

    // Replay another block writer's bit stream into this one.
    void concat(const BitWriter& o) {
        for (size_t i = 0; i < o.out_.size(); ++i) writeBits(o.out_[i], 8);
        if (o.n_ > 0) {
            writeBits(static_cast<uint32_t>(o.acc_ & ((1u << o.n_) - 1u)),
                     o.n_);
        }
    }

    size_t bitPos() const {
        return out_.size() * 8u + static_cast<size_t>(n_);
    }
    const std::vector<uint8_t>& bytes() const { return out_; }

private:
    std::vector<uint8_t> out_;
    uint64_t acc_ = 0;
    int n_ = 0;
};

// ---------------------------------------------------------------------------
// Huffman code-length construction (length-limited).
// ---------------------------------------------------------------------------

// Build canonical code lengths from symbol frequencies: unrestricted Huffman
// tree, then the standard count redistribution enforcing maxLen.  A uniform
// fallback guarantees a valid prefix code.
static bool buildLengths(const std::vector<uint32_t>& freq, int maxLen,
                         std::vector<int>& lengths) {
    const int n = static_cast<int>(freq.size());
    lengths.assign(n, 0);

    std::vector<int> used;
    for (int i = 0; i < n; ++i) {
        if (freq[i] > 0) used.push_back(i);
    }
    if (used.empty()) return true;  // all-zero table (unused distance set)
    if (maxLen < 1 || maxLen > 15) return false;

    const int m = static_cast<int>(used.size());
    if (m == 1) {
        lengths[used[0]] = 1;  // degenerate one-symbol code
        return true;
    }

    // Build an unrestricted Huffman tree; leaves carry their real symbol.
    struct Node {
        uint32_t freq = 0;
        int idx = -1;
        int sym = -1;   // >= 0 for leaves (the actual alphabet symbol)
        int left = -1;  // child node index
        int right = -1; // child node index
    };
    struct Cmp {
        bool operator()(const Node& a, const Node& b) const {
            if (a.freq != b.freq) return a.freq > b.freq;  // min-heap
            return a.idx > b.idx;
        }
    };
    std::vector<Node> nodes;
    nodes.reserve(2 * m);
    std::priority_queue<Node, std::vector<Node>, Cmp> pq;
    for (int s : used) {
        Node nd;
        nd.freq = freq[s];
        nd.sym = s;
        nd.idx = static_cast<int>(nodes.size());
        nodes.push_back(nd);
        pq.push(nd);
    }
    while (pq.size() > 1) {
        Node a = pq.top();
        pq.pop();
        Node b = pq.top();
        pq.pop();
        Node parent;
        parent.freq = a.freq + b.freq;
        parent.left = a.idx;
        parent.right = b.idx;
        parent.idx = static_cast<int>(nodes.size());
        nodes.push_back(parent);
        pq.push(parent);
    }
    int root = pq.top().idx;

    std::vector<int> depth(nodes.size(), 0);
    std::vector<int> stk;
    stk.push_back(root);
    while (!stk.empty()) {
        int id = stk.back();
        stk.pop_back();
        if (nodes[id].sym >= 0) {
            lengths[nodes[id].sym] = depth[id] > 0 ? depth[id] : 1;
            continue;
        }
        int dl = depth[id] + 1;  // every internal node has two children
        depth[nodes[id].left] = dl;
        depth[nodes[id].right] = dl;
        stk.push_back(nodes[id].left);
        stk.push_back(nodes[id].right);
    }

    // Count lengths; clamp over-long leaves to maxLen and repair the count
    // distribution with the standard Kraft-preserving redistribution.
    std::array<int, 16> cnt{};
    int overflow = 0;
    for (int s : used) {
        int l = lengths[s];
        if (l > maxLen) {
            ++overflow;
            l = maxLen;
        }
        if (l < 1) l = 1;
        ++cnt[l];
        lengths[s] = l;
    }
    while (overflow > 0) {
        int bits = maxLen - 1;
        while (bits >= 1 && cnt[bits] == 0) --bits;
        if (bits < 1) {
            int uniform = 1;
            while ((1 << uniform) < m) ++uniform;
            if (uniform > maxLen) uniform = maxLen;
            for (int s : used) lengths[s] = uniform;
            return true;
        }
        --cnt[bits];
        cnt[bits + 1] += 2;
        --cnt[maxLen];
        --overflow;
    }

    // Assign the repaired length multiset to symbols by descending frequency
    // (shortest codes to the most frequent symbols).
    std::vector<int> multiset;
    multiset.reserve(m);
    for (int l = 1; l <= maxLen; ++l) {
        for (int k = 0; k < cnt[l]; ++k) multiset.push_back(l);
    }
    std::vector<int> order = used;
    std::sort(order.begin(), order.end(), [&](int a, int b) {
        if (freq[a] != freq[b]) return freq[a] > freq[b];
        return a < b;
    });
    for (int i = 0; i < m && i < static_cast<int>(multiset.size()); ++i) {
        lengths[order[i]] = multiset[i];
    }

    // Final Kraft verification over the whole vector; uniform fallback.
    uint64_t kraft = 0;
    const uint64_t full = 1ULL << maxLen;
    for (int l : lengths) {
        if (l > 0) kraft += 1ULL << (maxLen - l);
    }
    if (kraft > full) {
        int uniform = 1;
        while ((1 << uniform) < m) ++uniform;
        if (uniform > maxLen) uniform = maxLen;
        for (int s : used) lengths[s] = uniform;
    }
    return true;
}

static void makeCanonicalCodes(const std::vector<int>& lengths, int maxLen,
                               std::vector<uint32_t>& codes) {
    const int n = static_cast<int>(lengths.size());
    codes.assign(n, 0);
    std::array<int, 16> cnt{};
    for (int l : lengths) {
        if (l > 0) ++cnt[l];
    }
    std::array<uint32_t, 16> start{};
    uint32_t code = 0;
    for (int l = 1; l <= maxLen; ++l) {
        code = (code + static_cast<uint32_t>(cnt[l - 1])) << 1;
        start[l] = code;
    }
    std::array<uint32_t, 16> next{};
    for (int l = 1; l <= maxLen; ++l) next[l] = start[l];
    for (int s = 0; s < n; ++s) {
        int l = lengths[s];
        if (l > 0) codes[s] = next[l]++;
    }
}

// RFC 1951 length / distance decoding tables.
static const int kLengthBase[29] = {
    3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
    35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
static const int kLengthExtra[29] = {
    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
    3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
static const int kDistBase[30] = {
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
    257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193,
    12289, 16385, 24577};
static const int kDistExtra[30] = {
    0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
    7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};

// Code-length alphabet transmission permutation (RFC 1951 3.2.7).
static const int kClOrder[19] = {
    16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};

// ---------------------------------------------------------------------------
// Streaming bit reader over the accumulated container buffer.  Positions are
// absolute bit offsets relative to the DEFLATE payload start.  Every read is
// atomic: availability is checked before the position advances, so a
// NeedMore suspension can be re-entered safely.
// ---------------------------------------------------------------------------

struct NeedMore {};
struct Corrupt {};

class BitReader {
public:
    const std::vector<uint8_t>* buf = nullptr;
    size_t base = 0;   // container offset where DEFLATE payload begins
    size_t bitPos = 0; // bits consumed relative to base

    bool hasBits(int nbits) const {
        size_t endBit = bitPos + static_cast<size_t>(nbits);
        size_t bytesNeeded = (endBit + 7u) >> 3;
        return base + bytesNeeded <= buf->size();
    }

    void requireBits(int nbits) {
        if (!hasBits(nbits)) throw NeedMore{};
    }

    uint32_t readBits(int nbits) {
        requireBits(nbits);
        uint32_t v = 0;
        for (int i = 0; i < nbits; ++i) {
            size_t bp = bitPos + static_cast<size_t>(i);
            uint8_t b = (*buf)[base + (bp >> 3)];
            v |= static_cast<uint32_t>((b >> (bp & 7u)) & 1u) << i;
        }
        bitPos += static_cast<size_t>(nbits);
        return v;
    }

    uint32_t readBit() { return readBits(1); }

    // Peek n stream bits without consuming; the first stream bit becomes the
    // most-significant bit of the returned value (Huffman code order).
    uint32_t peekHuff(int n) const {
        uint32_t v = 0;
        for (int i = 0; i < n; ++i) {
            size_t bp = bitPos + static_cast<size_t>(i);
            uint8_t b = (*buf)[base + (bp >> 3)];
            uint32_t bit = static_cast<uint32_t>((b >> (bp & 7u)) & 1u);
            v = (v << 1) | bit;
        }
        return v;
    }

    void skipBits(int n) { bitPos += static_cast<size_t>(n); }

    void alignToByte() { bitPos = (bitPos + 7u) & ~size_t(7); }

    size_t byteOffsetAligned() const { return (bitPos + 7u) >> 3; }

    size_t availableBytesAtBytePos() const {
        size_t p = base + (bitPos >> 3);
        return buf->size() >= p ? buf->size() - p : 0;
    }

    uint8_t byteAt(size_t relByte) const { return (*buf)[base + relByte]; }
};

// Canonical Huffman decoder built from transmitted code lengths.  Codes of
// length <= kFastBits are resolved through a direct prefix lookup table;
// longer codes fall back to the canonical bit-by-bit search.
class DecHuff {
public:
    static constexpr int kFastBits = 12;
    static constexpr int kLutSize = 1 << kFastBits;

    bool build(const std::vector<int>& lengths, int maxLen) {
        len_ = lengths;
        maxLen_ = maxLen;
        cnt_.fill(0);
        symAt_.fill({});
        lutLen_.fill(0);
        const int n = static_cast<int>(len_.size());
        for (int s = 0; s < n; ++s) {
            int l = len_[s];
            if (l < 0 || l > maxLen) return false;
            if (l > 0) {
                ++cnt_[l];
                symAt_[l].push_back(s);
            }
        }
        uint64_t kraft = 0;
        const uint64_t full = 1ULL << maxLen;
        for (int l = 1; l <= maxLen; ++l) {
            kraft += static_cast<uint64_t>(cnt_[l]) << (maxLen - l);
        }
        if (kraft > full) return false;  // over-subscribed dictionary
        start_.fill(0);
        uint32_t code = 0;
        for (int l = 1; l <= maxLen; ++l) {
            code = (code + static_cast<uint32_t>(cnt_[l - 1])) << 1;
            start_[l] = code;
        }
        // Canonical code per symbol and fill the fast prefix table.
        std::array<uint32_t, 16> next{};
        for (int l = 1; l <= maxLen; ++l) next[l] = start_[l];
        for (int s = 0; s < n; ++s) {
            int l = len_[s];
            if (l <= 0) continue;
            uint32_t c = next[l]++;
            if (l <= kFastBits) {
                uint32_t base = c << (kFastBits - l);
                uint32_t tails = 1u << (kFastBits - l);
                for (uint32_t t = 0; t < tails; ++t) {
                    uint32_t idx = base | t;
                    lutSym_[idx] = s;
                    lutLen_[idx] = static_cast<uint8_t>(l);
                }
            }
        }
        ok_ = true;
        return true;
    }

    // Decode one symbol.  The caller guarantees the step's worst-case bit span
    // is present (the HuffBody step requires 48 bits, the RLE step 14), so
    // no suspension happens inside this call.
    int decode(BitReader& br) const {
        uint32_t idx = br.peekHuff(kFastBits);
        int fastLen = lutLen_[idx];
        if (fastLen > 0) {
            br.skipBits(fastLen);
            return lutSym_[idx];
        }
        // Slow path for codes longer than kFastBits (or an invalid prefix).
        uint32_t acc = 0;
        for (int l = 1; l <= maxLen_; ++l) {
            acc = (acc << 1) | br.readBit();
            uint32_t st = start_[l];
            uint32_t c = static_cast<uint32_t>(cnt_[l]);
            if (acc >= st && acc < st + c) {
                return symAt_[l][static_cast<size_t>(acc - st)];
            }
        }
        return -1;
    }

    bool ok() const { return ok_; }

private:
    std::vector<int> len_;
    int maxLen_ = 0;
    bool ok_ = false;
    std::array<int, 16> cnt_{};
    std::array<uint32_t, 16> start_{};
    std::array<std::vector<int>, 16> symAt_;
    std::array<int, kLutSize> lutSym_{};
    std::array<uint8_t, kLutSize> lutLen_{};
};

// ---------------------------------------------------------------------------
// LZ77 matcher: 32 KiB sliding window, 15-bit hash buckets with chained
// previous-position links.  State persists across blocks (the DEFLATE
// dictionary is the whole decoded history).
// ---------------------------------------------------------------------------

struct Tok {
    uint16_t lit;  // literal byte when len == 0
    uint16_t len;  // match length 3..258, 0 for literal
    uint16_t dist; // match distance 1..32768
};

class LzMatcher {
public:
    LzMatcher(const std::vector<uint8_t>& data, int chainMax)
        : data_(data), head_(kHashSize, -1), prev_(kWindow, -1),
          chainMax_(chainMax) {}

    void matchAt(size_t pos, int& bestLen, int& bestDist) {
        bestLen = 0;
        bestDist = 0;
        if (pos + 2 < data_.size()) {
            const uint32_t h = hashAt(pos);
            int cand = head_[h];
            int chain = 0;
            const int limit = static_cast<int>(
                std::min<size_t>(258, data_.size() - pos));
            while (cand >= 0 && chain < chainMax_) {
                if (pos - static_cast<size_t>(cand) > kWindow) break;
                int ml = 0;
                while (ml < limit && data_[pos + ml] == data_[cand + ml]) {
                    ++ml;
                }
                if (ml > bestLen) {
                    bestLen = ml;
                    bestDist = static_cast<int>(pos - static_cast<size_t>(cand));
                    if (bestLen >= 258 || bestLen >= 128) break;
                }
                cand = prev_[static_cast<size_t>(cand) & kWindowMask];
                ++chain;
            }
            // Insert current position AFTER searching so a candidate exactly
            // one window back cannot alias the chain link.
            prev_[pos & kWindowMask] = head_[h];
            head_[h] = static_cast<int>(pos);
        }
    }

private:
    static constexpr int kHashBits = 15;
    static constexpr int kHashSize = 1 << kHashBits;
    static constexpr size_t kWindow = 32768;
    static constexpr size_t kWindowMask = kWindow - 1;

    uint32_t hashAt(size_t p) const {
        uint32_t v = static_cast<uint32_t>(data_[p]) |
                     (static_cast<uint32_t>(data_[p + 1]) << 8) |
                     (static_cast<uint32_t>(data_[p + 2]) << 16);
        return (v * 0x1E35A7BDu) >> (32 - kHashBits);
    }

    const std::vector<uint8_t>& data_;
    std::vector<int> head_;
    std::vector<int> prev_;
    int chainMax_;
};

struct CodeMaps {
    std::vector<int> lenCodeOf;   // length value -> length code index (0..28)
    std::vector<int> distCodeOf;  // distance value -> distance code index (0..29)

    void init() {
        lenCodeOf.assign(259, -1);
        for (int ci = 0; ci < 29; ++ci) {
            int base = kLengthBase[ci];
            int span = 1 << kLengthExtra[ci];
            for (int k = 0; k < span; ++k) lenCodeOf[base + k] = ci;
        }
        distCodeOf.assign(32769, -1);
        for (int ci = 0; ci < 30; ++ci) {
            int base = kDistBase[ci];
            int span = 1 << kDistExtra[ci];
            for (int k = 0; k < span; ++k) distCodeOf[base + k] = ci;
        }
    }
};

struct FixedTables {
    std::vector<int> litLen;
    std::vector<int> distLen;
    std::vector<uint32_t> litCode;
    std::vector<uint32_t> distCode;

    FixedTables() {
        // RFC 1951 fixed Huffman code lengths (the fixed alphabet has 288
        // entries: 0..255 literals, 256 EOB, 257..285 length codes and the
        // two reserved symbols 286/287 which still occupy 8-bit codes).
        litLen.assign(288, 0);
        for (int i = 0; i <= 143; ++i) litLen[i] = 8;   // codes 48..191
        for (int i = 144; i <= 255; ++i) litLen[i] = 9;  // codes 400..511
        for (int i = 256; i <= 279; ++i) litLen[i] = 7;  // codes 0..23
        for (int i = 280; i <= 287; ++i) litLen[i] = 8;  // codes 192..199
        distLen.assign(30, 5);  // fixed distance codes are all 5 bits
        makeCanonicalCodes(litLen, 15, litCode);
        makeCanonicalCodes(distLen, 15, distCode);
    }
};

static const FixedTables& fixedTables() {
    static FixedTables tables;
    return tables;
}

static void writeTokens(const std::vector<Tok>& toks,
                        const std::vector<int>& litLen,
                        const std::vector<uint32_t>& litCodes,
                        const std::vector<int>& distLen,
                        const std::vector<uint32_t>& distCodes,
                        const CodeMaps& maps, BitWriter& bw) {
    for (const Tok& t : toks) {
        if (t.len == 0) {
            bw.writeCode(litCodes[t.lit], litLen[t.lit]);
        } else {
            int ci = maps.lenCodeOf[t.len];
            int sym = 257 + ci;
            bw.writeCode(litCodes[sym], litLen[sym]);
            bw.writeBits(static_cast<uint32_t>(t.len - kLengthBase[ci]),
                         kLengthExtra[ci]);
            int dc = maps.distCodeOf[t.dist];
            bw.writeCode(distCodes[dc], distLen[dc]);
            bw.writeBits(static_cast<uint32_t>(t.dist - kDistBase[dc]),
                         kDistExtra[dc]);
        }
    }
    bw.writeCode(litCodes[256], litLen[256]);  // end-of-block
}

static void writeFixedBlock(const std::vector<Tok>& toks, bool finalBlock,
                            const CodeMaps& maps, BitWriter& bw) {
    const FixedTables& ft = fixedTables();
    bw.writeBits(finalBlock ? 1u : 0u, 1);
    bw.writeBits(1u, 2);  // BTYPE = 01 fixed Huffman
    writeTokens(toks, ft.litLen, ft.litCode, ft.distLen, ft.distCode, maps, bw);
}

struct RleTok {
    int sym;
    int extraN;
    uint32_t extra;
};

// Encode one BTYPE=10 dynamic block (header + RLE code-length dictionary +
// data symbols) into bw.
static void writeDynamicBlock(const std::vector<Tok>& toks, bool finalBlock,
                              const CodeMaps& maps, BitWriter& bw) {
    std::vector<uint32_t> litFreq(286, 0);
    std::vector<uint32_t> distFreq(30, 0);
    litFreq[256] = 1;  // EOB
    for (const Tok& t : toks) {
        if (t.len == 0) {
            ++litFreq[t.lit];
        } else {
            ++litFreq[257 + maps.lenCodeOf[t.len]];
            ++distFreq[maps.distCodeOf[t.dist]];
        }
    }

    std::vector<int> litLen;
    std::vector<int> distLen;
    buildLengths(litFreq, 15, litLen);
    buildLengths(distFreq, 15, distLen);

    int nLit = 257;
    for (int i = 285; i >= 0; --i) {
        if (litLen[i] > 0) {
            nLit = i + 1;
            break;
        }
    }
    int nDist = 1;
    for (int i = 29; i >= 0; --i) {
        if (distLen[i] > 0) {
            nDist = i + 1;
            break;
        }
    }

    std::vector<int> seq;
    seq.reserve(static_cast<size_t>(nLit) + static_cast<size_t>(nDist));
    for (int i = 0; i < nLit; ++i) seq.push_back(litLen[i]);
    for (int i = 0; i < nDist; ++i) seq.push_back(distLen[i]);

    std::vector<RleTok> rle;
    std::vector<uint32_t> clFreq(19, 0);
    auto emitPlain = [&](int v) {
        rle.push_back(RleTok{v, 0, 0});
        ++clFreq[v];
    };

    size_t i = 0;
    while (i < seq.size()) {
        int v = seq[i];
        size_t run = 1;
        while (i + run < seq.size() && seq[i + run] == v) ++run;
        size_t r = run;
        if (v == 0) {
            while (r > 0) {
                if (r >= 11) {
                    size_t c = std::min<size_t>(138, r);
                    rle.push_back(RleTok{18, 7, static_cast<uint32_t>(c - 11)});
                    ++clFreq[18];
                    r -= c;
                } else if (r >= 3) {
                    size_t c = std::min<size_t>(10, r);
                    rle.push_back(RleTok{17, 3, static_cast<uint32_t>(c - 3)});
                    ++clFreq[17];
                    r -= c;
                } else {
                    emitPlain(0);
                    --r;
                }
            }
        } else {
            emitPlain(v);
            --r;
            while (r > 0) {
                if (r >= 3) {
                    size_t c = std::min<size_t>(6, r);
                    rle.push_back(RleTok{16, 2, static_cast<uint32_t>(c - 3)});
                    ++clFreq[16];
                    r -= c;
                } else {
                    emitPlain(v);
                    --r;
                }
            }
        }
        i += run;
    }

    std::vector<int> clLen;
    buildLengths(clFreq, 7, clLen);
    std::vector<uint32_t> clCodes;
    makeCanonicalCodes(clLen, 7, clCodes);

    int permPos[19];
    for (int k = 0; k < 19; ++k) permPos[kClOrder[k]] = k;
    int maxPerm = -1;
    for (int s = 0; s < 19; ++s) {
        if (clLen[s] > 0) maxPerm = std::max(maxPerm, permPos[s]);
    }
    int nCl = std::max(4, maxPerm + 1);  // HCLEN+4, at least the first four

    bw.writeBits(finalBlock ? 1u : 0u, 1);
    bw.writeBits(2u, 2);  // BTYPE = 10 dynamic Huffman
    bw.writeBits(static_cast<uint32_t>(nLit - 257), 5);  // HLIT
    bw.writeBits(static_cast<uint32_t>(nDist - 1), 5);    // HDIST
    bw.writeBits(static_cast<uint32_t>(nCl - 4), 4);      // HCLEN
    for (int k = 0; k < nCl; ++k) {
        bw.writeBits(static_cast<uint32_t>(clLen[kClOrder[k]]), 3);
    }
    for (const RleTok& t : rle) {
        bw.writeCode(clCodes[t.sym], clLen[t.sym]);
        if (t.extraN > 0) bw.writeBits(t.extra, t.extraN);
    }

    std::vector<uint32_t> litCodes;
    std::vector<uint32_t> distCodes;
    makeCanonicalCodes(litLen, 15, litCodes);
    makeCanonicalCodes(distLen, 15, distCodes);
    writeTokens(toks, litLen, litCodes, distLen, distCodes, maps, bw);
}

static void writeStoredBlock(const uint8_t* p, size_t n, bool finalBlock,
                             BitWriter& bw) {
    bw.writeBits(finalBlock ? 1u : 0u, 1);
    bw.writeBits(0u, 2);  // BTYPE = 00 stored
    bw.align();
    bw.writeBits(static_cast<uint32_t>(n), 16);
    bw.writeBits(static_cast<uint32_t>((~n) & 0xFFFFu), 16);
    if (n > 0) bw.writeRawBytes(p, n);
}

enum class CompMode { Dynamic, Fixed, Stored };

static bool parseCompMode(const std::string& s, CompMode& out) {
    if (s == "dynamic") { out = CompMode::Dynamic; return true; }
    if (s == "fixed") { out = CompMode::Fixed; return true; }
    if (s == "stored") { out = CompMode::Stored; return true; }
    return false;
}

static bool compressBuffer(const std::vector<uint8_t>& data, CompMode mode,
                           std::vector<uint8_t>& container) {
    CodeMaps maps;
    maps.init();
    Crc32 crc;
    crc.update(data.data(), data.size());

    container.clear();
    container.insert(container.end(), {'D', 'F', 'Z', '1'});
    BitWriter bw;

    if (mode == CompMode::Stored) {
        if (data.empty()) {
            writeStoredBlock(nullptr, 0, true, bw);
        }
        size_t pos = 0;
        while (pos < data.size()) {
            size_t n = std::min<size_t>(65535, data.size() - pos);
            bool finalBlock = (pos + n >= data.size());
            writeStoredBlock(data.data() + pos, n, finalBlock, bw);
            pos += n;
        }
    } else {
        LzMatcher matcher(data, mode == CompMode::Dynamic ? 64 : 24);
        constexpr size_t kBlockTarget = 60000;  // +257 match tail < 65535
        size_t pos = 0;
        bool done = false;
        while (!done) {
            size_t segStart = pos;
            size_t segEnd = std::min(data.size(), pos + kBlockTarget);
            std::vector<Tok> toks;
            toks.reserve(segEnd - pos + 1);
            while (pos < segEnd) {
                int ml = 0;
                int md = 0;
                matcher.matchAt(pos, ml, md);
                if (ml >= 3) {
                    toks.push_back(Tok{0, static_cast<uint16_t>(ml),
                                       static_cast<uint16_t>(md)});
                    pos += static_cast<size_t>(ml);
                } else {
                    toks.push_back(Tok{static_cast<uint16_t>(data[pos]), 0, 0});
                    ++pos;
                }
            }
            done = (pos >= data.size());

            if (mode == CompMode::Fixed) {
                writeFixedBlock(toks, done, maps, bw);
            } else {
                // Adaptive dynamic: choose the smallest of dynamic / fixed /
                // stored encodings for this segment.  Huffman candidates are
                // pure bit streams and can be concatenated; a stored block
                // carries byte alignment relative to the *absolute* stream
                // position, so its cost is computed at the main writer's
                // current bit offset and, if chosen, it is written directly.
                BitWriter dynW, fixW;
                writeDynamicBlock(toks, done, maps, dynW);
                writeFixedBlock(toks, done, maps, fixW);
                size_t span = pos - segStart;

                size_t p = bw.bitPos();
                size_t afterHeader = p + 3;  // BFINAL + BTYPE
                size_t aligned = (afterHeader + 7u) & ~size_t(7);
                size_t storedBits =
                    3 + (aligned - afterHeader) + 32 + 8u * span;
                size_t dynBits = dynW.bitPos();
                size_t fixBits = fixW.bitPos();

                if (storedBits < dynBits && storedBits < fixBits) {
                    writeStoredBlock(data.data() + segStart, span, done, bw);
                } else if (fixBits < dynBits) {
                    bw.concat(fixW);
                } else {
                    bw.concat(dynW);
                }
            }
        }
    }

    bw.align();
    container.insert(container.end(), bw.bytes().begin(), bw.bytes().end());
    appendLe32(container, crc.value());
    appendLe32(container, static_cast<uint32_t>(data.size()));
    return true;
}

// ---------------------------------------------------------------------------
// Streaming DEFLATE inflater.  Explicit state machine with all header
// progress persisted in members; the BitReader only advances after an atomic
// availability check, so NeedMore suspension is always re-entrant.
// ---------------------------------------------------------------------------

static constexpr size_t kMaxOutputBytes = 512ull * 1024ull * 1024ull;

enum class IState {
    BlockStart,
    StoredAlign,
    StoredLen,
    StoredNlen,
    StoredData,
    DynHlit,
    DynHdist,
    DynHclen,
    DynCllen,
    DynRle,
    HuffBody,
    Done
};

enum class StepResult { Go, NeedMore, Corrupt };
enum class PumpResult { Done, NeedMore, Corrupt };

class Inflater {
public:
    std::vector<uint8_t> out;
    Crc32 crc;
    BitReader br;
    bool finished = false;

    void init(const std::vector<uint8_t>& container, size_t base) {
        br.buf = &container;
        br.base = base;
        br.bitPos = 0;
        state = IState::BlockStart;
        finished = false;
        bfinal = 0;
        btype = 0;
        storedLen = storedGot = 0;
        nLit = nDist = nCl = clIdx = 0;
        clLen.clear();
        lenSeq.clear();
        litHuff = DecHuff();
        distHuff = DecHuff();
        clHuff = DecHuff();
    }

    // Drive the state machine until the block stream finishes, a chunk boundary
    // starves the reader (NeedMore), or a malformed payload is detected.
    PumpResult pump() {
        try {
            while (!finished) {
                StepResult r = step();
                if (r == StepResult::NeedMore) return PumpResult::NeedMore;
                if (r == StepResult::Corrupt) return PumpResult::Corrupt;
            }
            return PumpResult::Done;
        } catch (NeedMore) {
            return PumpResult::NeedMore;  // defensive backstop
        } catch (Corrupt) {
            return PumpResult::Corrupt;
        }
    }

private:
    IState state = IState::BlockStart;
    int bfinal = 0;
    int btype = 0;
    DecHuff litHuff;
    DecHuff distHuff;
    DecHuff clHuff;

    uint32_t storedLen = 0;
    uint32_t storedGot = 0;

    int nLit = 0;
    int nDist = 0;
    int nCl = 0;
    int clIdx = 0;
    std::vector<int> clLen;
    std::vector<int> lenSeq;
    int prevLen = 0;

    void appendByte(uint8_t b) {
        if (out.size() >= kMaxOutputBytes) throw Corrupt{};
        out.push_back(b);
        crc.update(&b, 1);
    }

    void appendBytes(const uint8_t* p, size_t n) {
        if (n > kMaxOutputBytes || out.size() + n > kMaxOutputBytes) {
            throw Corrupt{};
        }
        out.insert(out.end(), p, p + n);
        crc.update(p, n);
    }

    void emitSeqValue(int v) {
        if (static_cast<int>(lenSeq.size()) >= nLit + nDist) throw Corrupt{};
        lenSeq.push_back(v);
    }

    void endOfBlock() {
        if (bfinal) {
            finished = true;
            state = IState::Done;
        } else {
            state = IState::BlockStart;
        }
    }

    void setupFixedTables() {
        const FixedTables& ft = fixedTables();
        if (!litHuff.build(ft.litLen, 15) ||
            !distHuff.build(ft.distLen, 15)) {
            throw Corrupt{};
        }
    }

    StepResult decodeOneSymbol() {
        // One data-symbol step can consume at most: literal/length Huffman
        // code (15) + length extra (5) + distance Huffman code (15) +
        // distance extra (13) = 48 bits.  Check the whole span BEFORE any
        // consumption so a chunk-boundary suspension is always re-entrant at
        // the same symbol start.
        if (!br.hasBits(48)) return StepResult::NeedMore;
        int sym = litHuff.decode(br);
        if (sym < 0) throw Corrupt{};

        if (sym < 256) {
            appendByte(static_cast<uint8_t>(sym));
            return StepResult::Go;
        }
        if (sym == 256) {  // end of block
            endOfBlock();
            return StepResult::Go;
        }
        if (sym >= 286) throw Corrupt{};  // 286/287 reserved/illegal

        int lci = sym - 257;
        if (lci < 0 || lci > 28) throw Corrupt{};
        int lenExtraN = kLengthExtra[lci];
        uint32_t lenExtra = br.readBits(lenExtraN);
        uint32_t length = static_cast<uint32_t>(kLengthBase[lci]) + lenExtra;
        if (length < 3 || length > 258) throw Corrupt{};

        int dsym = distHuff.decode(br);
        if (dsym < 0 || dsym > 29) throw Corrupt{};  // 30/31 illegal
        uint32_t distExtra = br.readBits(kDistExtra[dsym]);
        uint32_t distance =
            static_cast<uint32_t>(kDistBase[dsym]) + distExtra;

        if (distance == 0 ||
            static_cast<size_t>(distance) > out.size()) {
            throw Corrupt{};  // out-of-window back reference
        }
        if (out.size() + static_cast<size_t>(length) > kMaxOutputBytes) {
            throw Corrupt{};
        }

        // Overlap-safe copy (distance < length repeats freshly emitted bytes).
        size_t start = out.size();
        out.resize(start + static_cast<size_t>(length));
        for (uint32_t k = 0; k < length; ++k) {
            out[start + k] = out[start + k - static_cast<size_t>(distance)];
        }
        crc.update(out.data() + start, length);
        return StepResult::Go;
    }

    StepResult step() {
        switch (state) {
            case IState::BlockStart: {
                // BFINAL (1) + BTYPE (2) must be consumed as one atomic step.
                if (!br.hasBits(3)) return StepResult::NeedMore;
                bfinal = static_cast<int>(br.readBits(1));
                btype = static_cast<int>(br.readBits(2));
                if (btype == 3) throw Corrupt{};  // BTYPE=11 forbidden
                if (btype == 0) {
                    state = IState::StoredAlign;
                } else if (btype == 1) {
                    setupFixedTables();
                    state = IState::HuffBody;
                } else {
                    clLen.assign(19, 0);
                    clIdx = 0;
                    state = IState::DynHlit;
                }
                break;
            }

            case IState::StoredAlign:
                br.alignToByte();
                state = IState::StoredLen;
                break;

            case IState::StoredLen:
                if (!br.hasBits(16)) return StepResult::NeedMore;
                storedLen = br.readBits(16);
                state = IState::StoredNlen;
                break;

            case IState::StoredNlen: {
                if (!br.hasBits(16)) return StepResult::NeedMore;
                uint32_t nlen = br.readBits(16);
                if (nlen != (~storedLen & 0xFFFFu)) throw Corrupt{};
                storedGot = 0;
                state = IState::StoredData;
                break;
            }

            case IState::StoredData: {
                if (storedGot >= storedLen) {
                    endOfBlock();  // also handles zero-length stored blocks
                    break;
                }
                size_t avail = br.availableBytesAtBytePos();
                uint32_t want = storedLen - storedGot;
                size_t take = std::min<size_t>(want, avail);
                if (take == 0) return StepResult::NeedMore;
                size_t rel = br.byteOffsetAligned();
                const uint8_t* p = br.buf->data() + br.base + rel;
                appendBytes(p, take);
                br.bitPos += take * 8u;
                storedGot += static_cast<uint32_t>(take);
                if (storedGot == storedLen) endOfBlock();
                break;
            }

            case IState::DynHlit:
                if (!br.hasBits(5)) return StepResult::NeedMore;
                nLit = static_cast<int>(br.readBits(5)) + 257;
                state = IState::DynHdist;
                break;

            case IState::DynHdist:
                if (!br.hasBits(5)) return StepResult::NeedMore;
                nDist = static_cast<int>(br.readBits(5)) + 1;
                state = IState::DynHclen;
                break;

            case IState::DynHclen:
                if (!br.hasBits(4)) return StepResult::NeedMore;
                nCl = static_cast<int>(br.readBits(4)) + 4;
                if (nCl < 4 || nCl > 19) throw Corrupt{};
                clIdx = 0;
                state = IState::DynCllen;
                break;

            case IState::DynCllen: {
                if (!br.hasBits(3)) return StepResult::NeedMore;
                uint32_t l = br.readBits(3);
                clLen[kClOrder[clIdx]] = static_cast<int>(l);
                ++clIdx;
                if (clIdx == nCl) {
                    if (!clHuff.build(clLen, 7)) throw Corrupt{};
                    lenSeq.clear();
                    lenSeq.reserve(static_cast<size_t>(nLit) +
                                   static_cast<size_t>(nDist));
                    prevLen = 0;
                    state = IState::DynRle;
                }
                break;
            }

            case IState::DynRle: {
                // CL code (<=7) plus its run extra bits (<=7) stay atomic.
                if (!br.hasBits(14)) return StepResult::NeedMore;
                int sym = clHuff.decode(br);
                if (sym < 0 || sym > 18) throw Corrupt{};

                int count;
                int value;
                if (sym <= 15) {
                    value = sym;
                    count = 1;
                    prevLen = sym;
                } else if (sym == 16) {
                    uint32_t e = br.readBits(2);
                    count = static_cast<int>(e) + 3;
                    value = prevLen;
                } else if (sym == 17) {
                    uint32_t e = br.readBits(3);
                    count = static_cast<int>(e) + 3;
                    value = 0;
                    prevLen = 0;
                } else {  // 18
                    uint32_t e = br.readBits(7);
                    count = static_cast<int>(e) + 11;
                    value = 0;
                    prevLen = 0;
                }
                for (int k = 0; k < count; ++k) emitSeqValue(value);

                if (static_cast<int>(lenSeq.size()) == nLit + nDist) {
                    std::vector<int> litLens(
                        lenSeq.begin(), lenSeq.begin() + nLit);
                    std::vector<int> distLens(
                        lenSeq.begin() + nLit, lenSeq.end());
                    if (!litHuff.build(litLens, 15) ||
                        !distHuff.build(distLens, 15)) {
                        throw Corrupt{};
                    }
                    state = IState::HuffBody;
                }
                break;
            }

            case IState::HuffBody:
                return decodeOneSymbol();

            case IState::Done:
                break;
        }
        return StepResult::Go;
    }
};

// ---------------------------------------------------------------------------
// DFZ1 container stream: accepts arbitrary byte chunks, drives the inflater,
// and enforces magic / exact trailer placement / CRC32 / length.
// ---------------------------------------------------------------------------

class DfzStream {
public:
    bool feed(const uint8_t* p, size_t n) {
        buf_.insert(buf_.end(), p, p + n);
        if (phase_ == 0) {
            if (buf_.size() < 4) return true;
            if (std::memcmp(buf_.data(), "DFZ1", 4) != 0) {
                return false;  // bad magic
            }
            phase_ = 1;
            inf_.init(buf_, 4);
        }
        if (phase_ == 1) {
            PumpResult pr = inf_.pump();
            if (pr == PumpResult::Corrupt) return false;
            if (inf_.finished) phase_ = 2;
        }
        return true;
    }

    bool finish() {
        if (phase_ == 0 || buf_.size() < 4) return false;  // truncated magic
        if (phase_ == 1) {
            PumpResult pr = inf_.pump();
            if (pr == PumpResult::Corrupt) return false;
            if (!inf_.finished) return false;  // truncated bit stream
            phase_ = 2;
        }
        size_t trailerRel = inf_.br.byteOffsetAligned();
        size_t trailerOff = 4 + trailerRel;
        // Exactly the 8-byte trailer may follow the DEFLATE payload: any short
        // read is truncation, any extra byte is trailing garbage.
        if (buf_.size() != trailerOff + 8) return false;
        uint32_t crcStored = readLe32(buf_.data() + trailerOff);
        uint32_t lenStored = readLe32(buf_.data() + trailerOff + 4);
        if (lenStored != static_cast<uint32_t>(inf_.out.size())) return false;
        if (crcStored != inf_.crc.value()) return false;
        return true;
    }

    const std::vector<uint8_t>& output() const { return inf_.out; }
    uint32_t crc() const { return inf_.crc.value(); }

private:
    std::vector<uint8_t> buf_;
    Inflater inf_;
    int phase_ = 0;  // 0 = magic, 1 = DEFLATE, 2 = trailer
};

// ---------------------------------------------------------------------------
// File I/O and chunk specification parsing.
// ---------------------------------------------------------------------------

static bool readFileAll(const std::string& path, std::vector<uint8_t>& out) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    f.seekg(0, std::ios::end);
    std::streamoff sz = f.tellg();
    if (sz < 0) return false;
    f.seekg(0, std::ios::beg);
    out.resize(static_cast<size_t>(sz));
    if (sz > 0) {
        f.read(reinterpret_cast<char*>(out.data()), sz);
        if (!f) return false;
    }
    return true;
}

static bool writeFileAll(const std::string& path,
                         const std::vector<uint8_t>& data) {
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    if (!f) return false;
    if (!data.empty()) {
        f.write(reinterpret_cast<const char*>(data.data()),
                static_cast<std::streamsize>(data.size()));
    }
    f.close();
    return static_cast<bool>(f);
}

struct ChunkPlan {
    bool full = true;
    std::vector<size_t> sizes;
};

// Accepts "full", a positive integer k, or a cyclic comma list of positive
// integers such as "1,3,11,29".
static bool parseChunkSpec(const std::string& s, ChunkPlan& plan) {
    if (s == "full") {
        plan.full = true;
        plan.sizes.clear();
        return true;
    }
    plan.full = false;
    plan.sizes.clear();
    const size_t maxSize = std::numeric_limits<size_t>::max();
    size_t start = 0;
    while (start <= s.size()) {
        size_t comma = s.find(',', start);
        std::string tok = s.substr(start,
                                    comma == std::string::npos
                                        ? std::string::npos
                                        : comma - start);
        if (tok.empty()) return false;
        size_t val = 0;
        for (char c : tok) {
            if (c < '0' || c > '9') return false;
            size_t digit = static_cast<size_t>(c - '0');
            if (val > (maxSize - digit) / 10u) return false;
            val = val * 10u + digit;
        }
        if (val == 0) return false;  // chunk sizes must be positive
        plan.sizes.push_back(val);
        if (comma == std::string::npos) break;
        start = comma + 1;
        if (start >= s.size()) return false;  // trailing comma
    }
    return !plan.sizes.empty();
}

static void printInvalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
}

static void printCorrupt() {
    std::cout << "{\"ok\":false,\"error\":\"CORRUPT\"}\n";
}

static int printUsage() {
    std::fprintf(stderr,
                 "usage:\n"
                 "  deflatez compress <in_file> <out.dfz> "
                 "[dynamic|fixed|stored]\n"
                 "  deflatez decompress <in.dfz> <out_file> "
                 "[full|k|k,k,...]\n"
                 "  deflatez bench\n");
    return 2;
}

static int runCompress(int argc, char** argv) {
    if (argc < 4 || argc > 5) return printUsage();
    std::string inPath = argv[2];
    std::string outPath = argv[3];
    std::string level = (argc == 5) ? std::string(argv[4]) : std::string("dynamic");

    CompMode mode;
    if (!parseCompMode(level, mode)) {
        printInvalid();
        return 1;
    }
    std::vector<uint8_t> raw;
    if (!readFileAll(inPath, raw)) {
        printInvalid();
        return 1;
    }
    std::vector<uint8_t> dfz;
    try {
        compressBuffer(raw, mode, dfz);
    } catch (const std::bad_alloc&) {
        printInvalid();
        return 1;
    }
    if (!writeFileAll(outPath, dfz)) {
        printInvalid();
        return 1;
    }

    uint32_t crc = crc32Bytes(raw);
    double ratio = raw.empty() ? 0.0
                               : static_cast<double>(raw.size()) /
                                     static_cast<double>(dfz.size());
    std::ostringstream ratioOs;
    ratioOs << std::fixed << std::setprecision(4) << ratio;
    std::cout << "{\"op\":\"compress\",\"ok\":true"
              << ",\"raw_bytes\":" << raw.size()
              << ",\"compressed_bytes\":" << dfz.size()
              << ",\"ratio\":" << ratioOs.str()
              << ",\"crc32\":\"" << hex8(crc) << "\"}\n";
    return 0;
}

static int runDecompress(int argc, char** argv) {
    if (argc < 4 || argc > 5) return printUsage();
    std::string inPath = argv[2];
    std::string outPath = argv[3];
    std::string spec = (argc == 5) ? std::string(argv[4]) : std::string("full");

    ChunkPlan plan;
    if (!parseChunkSpec(spec, plan)) {
        printInvalid();
        return 1;
    }

    DfzStream stream;
    long long chunkCount = 0;
    try {
        if (plan.full) {
            std::vector<uint8_t> blob;
            if (!readFileAll(inPath, blob)) {
                printInvalid();
                return 1;
            }
            if (!stream.feed(blob.data(), blob.size()) || !stream.finish()) {
                printCorrupt();
                return 1;
            }
            chunkCount = 1;
        } else {
            std::ifstream f(inPath, std::ios::binary);
            if (!f) {
                printInvalid();
                return 1;
            }
            std::vector<uint8_t> chunk;
            size_t planIdx = 0;
            for (;;) {
                size_t k = plan.sizes[planIdx % plan.sizes.size()];
                ++planIdx;
                chunk.resize(k);
                f.read(reinterpret_cast<char*>(chunk.data()),
                       static_cast<std::streamsize>(k));
                std::streamsize got = f.gcount();
                if (got <= 0) break;
                if (!stream.feed(chunk.data(), static_cast<size_t>(got))) {
                    printCorrupt();
                    return 1;
                }
                ++chunkCount;
            }
            if (!stream.finish()) {
                printCorrupt();
                return 1;
            }
        }
    } catch (const std::bad_alloc&) {
        printInvalid();
        return 1;
    }

    if (!writeFileAll(outPath, stream.output())) {
        printInvalid();
        return 1;
    }
    std::cout << "{\"op\":\"decompress\",\"ok\":true"
              << ",\"raw_bytes\":" << stream.output().size()
              << ",\"chunks\":" << chunkCount
              << ",\"crc32\":\"" << hex8(stream.crc()) << "\"}\n";
    return 0;
}

// ---------------------------------------------------------------------------
// Built-in 4 MiB mixed benchmark: structured JSON logs + highly repetitive
// records + high-entropy random segment + long-range repeated fragments.
// ---------------------------------------------------------------------------

static std::vector<uint8_t> buildBenchPayload() {
    constexpr size_t kTotal = 4u * 1024u * 1024u;  // 4,194,304
    constexpr size_t kJsonTarget = 2000000;
    constexpr size_t kRepeatTarget = 3300000;
    constexpr size_t kRandomBytes = 600000;
    constexpr size_t kRepeatFrag = 294304;  // sums to exactly kTotal

    std::vector<uint8_t> raw;
    raw.reserve(kTotal);

    uint32_t rng = 0x12345678u;
    auto xorshift = [&]() -> uint32_t {
        rng ^= rng << 13;
        rng ^= rng >> 17;
        rng ^= rng << 5;
        return rng;
    };

    // Section 1: JSON log lines with a stable schema and varying fields.
    char line[256];
    unsigned long long seq = 0;
    while (raw.size() < kJsonTarget) {
        int ss = static_cast<int>(xorshift() % 60);
        int ms = static_cast<int>(xorshift() % 1000);
        int node = static_cast<int>(xorshift() % 16);
        uint32_t crcv = xorshift();
        unsigned bytes = 1024u + static_cast<unsigned>(xorshift() % 65536u);
        int n = std::snprintf(
            line, sizeof(line),
            "{\"ts\":\"2026-12-11T08:57:%02d.%03dZ\",\"level\":\"INFO\","
            "\"node\":\"gw-%02d\",\"msg\":\"archive sync chunk %06llu ok\","
            "\"seq\":%llu,\"bytes\":%u,\"crc\":\"%08x\"}\n",
            ss, ms, node, seq % 1000000ULL, seq, bytes, crcv);
        if (n > 0) raw.insert(raw.end(),
                              reinterpret_cast<uint8_t*>(line),
                              reinterpret_cast<uint8_t*>(line) + n);
        ++seq;
    }
    raw.resize(kJsonTarget);

    // Section 2: one fixed record repeated verbatim.
    static const char kRecord[] =
        "DEFLATEZ|cross-node-sync|archive-block|00000001|";
    const size_t recLen = sizeof(kRecord) - 1;
    while (raw.size() < kRepeatTarget) {
        raw.insert(raw.end(),
                   reinterpret_cast<const uint8_t*>(kRecord),
                   reinterpret_cast<const uint8_t*>(kRecord) + recLen);
    }
    raw.resize(kRepeatTarget);

    // Section 3: high-entropy incompressible bytes.
    size_t randStart = raw.size();
    raw.resize(randStart + kRandomBytes);
    for (size_t i = randStart; i < raw.size(); ++i) {
        raw[i] = static_cast<uint8_t>(xorshift() >> 24);
    }

    // Section 4: a deterministic 4 KiB seed repeated, exercising long matches
    // and distance < length overlap copies.
    constexpr size_t kSeed = 4096;
    std::vector<uint8_t> seed(kSeed);
    uint32_t r2 = 0xABCDEF01u;
    for (uint8_t& b : seed) {
        r2 ^= r2 << 13;
        r2 ^= r2 >> 17;
        r2 ^= r2 << 5;
        b = static_cast<uint8_t>(r2 >> 24);
    }
    size_t fragStart = raw.size();
    raw.resize(fragStart + kRepeatFrag);
    for (size_t i = 0; i < kRepeatFrag; ++i) {
        raw[fragStart + i] = seed[i % kSeed];
    }

    if (raw.size() != kTotal) raw.resize(kTotal);
    return raw;
}

static long peakRssKb() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return -1;
#if defined(__APPLE__)
    return static_cast<long>(ru.ru_maxrss / 1024);  // macOS reports bytes
#else
    return static_cast<long>(ru.ru_maxrss);          // Linux reports KiB
#endif
}

static int runBench() {
    using clock = std::chrono::steady_clock;
    auto t0 = clock::now();

    std::vector<uint8_t> raw = buildBenchPayload();
    uint32_t rawCrc = crc32Bytes(raw);

    std::vector<uint8_t> dfz;
    compressBuffer(raw, CompMode::Dynamic, dfz);
    auto tCompressed = clock::now();

    // Verification pass 1: whole-package streaming decode.
    DfzStream fullStream;
    bool okFull = fullStream.feed(dfz.data(), dfz.size()) &&
                  fullStream.finish() && fullStream.output() == raw;

    // Verification pass 2: cyclic irregular 1,7,23,61 byte feeding.
    DfzStream fragStream;
    const size_t kSpec[4] = {1, 7, 23, 61};
    size_t off = 0;
    size_t specIdx = 0;
    long long fragChunks = 0;
    bool feedOk = true;
    while (off < dfz.size()) {
        size_t k = kSpec[specIdx % 4];
        ++specIdx;
        size_t n = std::min(k, dfz.size() - off);
        if (!fragStream.feed(dfz.data() + off, n)) {
            feedOk = false;
            break;
        }
        off += n;
        ++fragChunks;
    }
    bool okFrag = feedOk && fragStream.finish() &&
                  fragStream.output() == raw;

    auto t1 = clock::now();
    double seconds =
        std::chrono::duration<double>(t1 - t0).count();
    double compressSeconds =
        std::chrono::duration<double>(tCompressed - t0).count();
    double ratio = static_cast<double>(raw.size()) /
                   static_cast<double>(dfz.size());
    long rssKb = peakRssKb();

    bool exactMatch = okFull && okFrag;
    bool pass = exactMatch && raw.size() == 4194304u &&
                ratio >= 3.2 && seconds <= 0.45;

    std::ostringstream secOs, compOs, ratioOs, rssOs;
    secOs << std::fixed << std::setprecision(6) << seconds;
    compOs << std::fixed << std::setprecision(6) << compressSeconds;
    ratioOs << std::fixed << std::setprecision(4) << ratio;
    rssOs << std::fixed << std::setprecision(2)
          << (rssKb >= 0 ? static_cast<double>(rssKb) / 1024.0 : 0.0);

    std::cout << "{\"op\":\"bench\",\"ok\":" << (pass ? "true" : "false")
              << ",\"raw_bytes\":" << raw.size()
              << ",\"compressed_bytes\":" << dfz.size()
              << ",\"ratio\":" << ratioOs.str()
              << ",\"seconds\":" << secOs.str()
              << ",\"compress_seconds\":" << compOs.str()
              << ",\"exact_match\":" << (exactMatch ? "true" : "false")
              << ",\"crc32\":\"" << hex8(rawCrc) << "\""
              << ",\"chunks_fragmented\":" << fragChunks
              << ",\"peak_rss_kb\":" << rssKb
              << ",\"peak_rss_mib\":" << rssOs.str()
              << "}\n";
    return pass ? 0 : 1;
}

}  // namespace dfz

int main(int argc, char** argv) {
    if (argc < 2) return dfz::printUsage();
    std::string cmd = argv[1];
    if (cmd == "bench") {
        if (argc != 2) return dfz::printUsage();
        return dfz::runBench();
    }
    if (cmd == "compress") return dfz::runCompress(argc, argv);
    if (cmd == "decompress") return dfz::runDecompress(argc, argv);
    return dfz::printUsage();
}
