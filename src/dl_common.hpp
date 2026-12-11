#pragma once

#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>
#include <unordered_map>
#include <algorithm>

namespace dl {

// Runtime cell value. Integers keep full int64 range; strings are interned
// and stored by pool id in `n` with kind==1.
struct RVal {
    int64_t n = 0;
    uint8_t kind = 0; // 0 = signed 64-bit integer, 1 = interned string
};

inline bool rvalEq(const RVal& a, const RVal& b) {
    return a.kind == b.kind && a.n == b.n;
}

inline uint64_t mix64(uint64_t x) {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

inline uint64_t hashRVal(const RVal& v) {
    uint64_t x = static_cast<uint64_t>(v.n);
    x ^= static_cast<uint64_t>(v.kind + 1) * 0x9e3779b97f4a7c15ULL;
    return mix64(x);
}

inline uint64_t fnv1a64(const void* data, size_t len,
                        uint64_t h = 0xcbf29ce484222325ULL) {
    const unsigned char* p = static_cast<const unsigned char*>(data);
    for (size_t i = 0; i < len; ++i) {
        h ^= p[i];
        h *= 0x100000001b3ULL;
    }
    return h;
}

inline std::string fnvHex(uint64_t h) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx",
                  static_cast<unsigned long long>(h));
    return std::string(buf, 16);
}

class StringPool {
public:
    uint32_t intern(const std::string& s) {
        auto it = id_.find(s);
        if (it != id_.end()) return it->second;
        uint32_t idx = static_cast<uint32_t>(strs_.size());
        id_.emplace(s, idx);
        strs_.push_back(s);
        return idx;
    }
    const std::string& get(uint32_t id) const { return strs_[id]; }

private:
    std::vector<std::string> strs_;
    std::unordered_map<std::string, uint32_t> id_;
};

// Protocol ordering: every integer column sorts before string columns;
// same type compares numerically / by byte-wise lexicographic order.
inline int compareRVal(const RVal& a, const RVal& b, const StringPool& pool) {
    if (a.kind != b.kind) return a.kind < b.kind ? -1 : 1;
    if (a.kind == 0) {
        if (a.n < b.n) return -1;
        if (a.n > b.n) return 1;
        return 0;
    }
    const std::string& sa = pool.get(static_cast<uint32_t>(a.n));
    const std::string& sb = pool.get(static_cast<uint32_t>(b.n));
    if (sa < sb) return -1;
    if (sa > sb) return 1;
    return 0;
}

struct StrSink {
    std::string s;
    void put(const char* p, size_t n) { s.append(p, n); }
    void ch(char c) { s.push_back(c); }
};

struct FnvSink {
    uint64_t h = 0xcbf29ce484222325ULL;
    void put(const char* p, size_t n) { h = fnv1a64(p, n, h); }
    void ch(char c) { put(&c, 1); }
};

template <class Sink>
inline void writeJsonString(Sink& out, const std::string& s) {
    out.ch('"');
    for (unsigned char c : s) {
        switch (c) {
            case '"': out.put("\\\"", 2); break;
            case '\\': out.put("\\\\", 2); break;
            case '\b': out.put("\\b", 2); break;
            case '\f': out.put("\\f", 2); break;
            case '\n': out.put("\\n", 2); break;
            case '\r': out.put("\\r", 2); break;
            case '\t': out.put("\\t", 2); break;
            default:
                if (c < 0x20) {
                    char buf[7];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out.put(buf, 6);
                } else {
                    out.ch(static_cast<char>(c));
                }
        }
    }
    out.ch('"');
}

template <class Sink>
inline void writeRVal(Sink& out, const RVal& v, const StringPool& pool) {
    if (v.kind != 0) {
        writeJsonString(out, pool.get(static_cast<uint32_t>(v.n)));
    } else {
        char buf[32];
        int n = std::snprintf(buf, sizeof(buf), "%lld",
                              static_cast<long long>(v.n));
        out.put(buf, static_cast<size_t>(n));
    }
}

} // namespace dl
