#pragma once

#include <algorithm>
#include <array>
#include <cerrno>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fcntl.h>
#include <iomanip>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/stat.h>
#include <unistd.h>
#include <utility>
#include <vector>

namespace fs = std::filesystem;
using u64 = uint64_t;
constexpr size_t Header = 33, MaxKey = 65536, MaxValue = 16 * 1024 * 1024;
constexpr size_t MaxBatch = 64 * 1024 * 1024;
constexpr u64 SegmentSize = 4 * 1024 * 1024;
enum Kind : uint8_t { Put = 1, Del, Begin, Commit };
enum class Cut { None, Partial, Staged, Published };

struct File {
    int fd = -1;
    File(const fs::path& path, int flags) {
        fd = ::open(path.c_str(), flags | O_CLOEXEC | O_NOFOLLOW, 0600);
        if (fd < 0) throw std::runtime_error("open " + path.filename().string());
    }
    File(File&& other) noexcept : fd(std::exchange(other.fd, -1)) {}
    ~File() { if (fd >= 0) ::close(fd); }
    u64 size() const {
        struct stat info{};
        if (::fstat(fd, &info) || info.st_size < 0) throw std::runtime_error("stat");
        return info.st_size;
    }
    void read(u64 offset, char* data, size_t count) const {
        while (count) {
            ssize_t n = ::pread(fd, data, count, static_cast<off_t>(offset));
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) throw std::runtime_error("read");
            data += n;
            count -= n;
            offset += n;
        }
    }
    void write(std::string_view data) const {
        while (!data.empty()) {
            ssize_t n = ::write(fd, data.data(), data.size());
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) throw std::runtime_error("write");
            data = data.substr(n);
        }
    }
    void trim(u64 size) const {
        if (::ftruncate(fd, static_cast<off_t>(size))) throw std::runtime_error("truncate");
    }
    void sync() const {
        if (::fsync(fd)) throw std::runtime_error("sync");
    }
};

inline std::string segment_name(u64 id) {
    std::ostringstream out;
    out << "seg-" << std::setw(6) << std::setfill('0') << id << ".log";
    return out.str();
}

inline void number(std::string& out, u64 n, size_t bytes) {
    for (size_t i = 0; i < bytes; ++i) out.push_back(static_cast<char>(n >> (8 * i)));
}

inline u64 number(const char* p, size_t bytes) {
    u64 n = 0;
    for (size_t i = 0; i < bytes; ++i) n |= u64(static_cast<unsigned char>(p[i])) << (8 * i);
    return n;
}

inline uint32_t crc(uint32_t state, std::string_view bytes) {
    static const auto table = [] {
        std::array<uint32_t, 256> result{};
        for (uint32_t i = 0; i < result.size(); ++i) {
            uint32_t n = i;
            for (int bit = 0; bit < 8; ++bit) n = (n >> 1) ^ (0xedb88320u & (0u - (n & 1)));
            result[i] = n;
        }
        return result;
    }();
    for (unsigned char byte : bytes) state = (state >> 8) ^ table[(state ^ byte) & 255];
    return state;
}

struct Mutation {
    bool del;
    std::string key, value;
};

inline void encode(std::string& out, Kind kind, u64 seq, u64 tx,
                   std::string_view key = {}, std::string_view value = {}) {
    size_t start = out.size();
    out.append("SLG1", 4);
    out.push_back(static_cast<char>(kind));
    number(out, seq, 8);
    number(out, tx, 8);
    number(out, key.size(), 4);
    number(out, value.size(), 4);
    auto sum = crc(~0u, std::string_view(out).substr(start));
    sum = crc(crc(sum, key), value);
    number(out, ~sum, 4);
    out.append(key);
    out.append(value);
}

struct Frame {
    u64 seq, tx;
    Kind kind;
    uint32_t key, value;
    std::string body;
    u64 size() const { return Header + body.size(); }
};

inline bool decode(const File& file, u64 pos, u64 end, Frame& f) {
    if (end - pos < Header) return false;
    std::array<char, Header> h;
    file.read(pos, h.data(), h.size());
    auto kind = static_cast<uint8_t>(h[4]);
    f = {number(h.data() + 5, 8), number(h.data() + 13, 8), static_cast<Kind>(kind),
         static_cast<uint32_t>(number(h.data() + 21, 4)), static_cast<uint32_t>(number(h.data() + 25, 4)), {}};
    if (std::memcmp(h.data(), "SLG1", 4) || !f.seq || kind < Put || kind > Commit ||
        f.key > MaxKey || f.value > MaxValue || (kind != Put && f.value) ||
        (kind <= Del ? !f.key : (f.key || !f.tx)) || u64(f.key) + f.value > end - pos - Header) return false;
    f.body.resize(f.key + f.value);
    file.read(pos + Header, f.body.data(), f.body.size());
    return ~crc(crc(~0u, {h.data(), Header - 4}), f.body) == number(h.data() + Header - 4, 4);
}
