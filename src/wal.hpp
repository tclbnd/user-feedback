#ifndef BTREELOG_WAL_HPP
#define BTREELOG_WAL_HPP

#include <array>
#include <cerrno>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

namespace ledger {

namespace fs = std::filesystem;
using Value = std::optional<std::string>;
using Change = std::pair<std::string, Value>;
using Batch = std::vector<Change>;

constexpr size_t max_key = 65536;
constexpr size_t max_value = 4 * 1024 * 1024;
constexpr size_t max_body = 32 * 1024 * 1024;
constexpr size_t header_size = 20;
constexpr size_t footer_size = 8;
constexpr uint32_t erase_tag = UINT32_MAX;

[[noreturn]] inline void io_error(const char *action) {
    throw std::system_error(errno, std::generic_category(), action);
}

class File {
    int fd_ = -1;
public:
    File() = default;
    File(const fs::path &path, int flags) {
        fd_ = ::open(path.c_str(), flags | O_CLOEXEC, 0644);
        if (fd_ < 0) io_error("open");
    }
    File(const File &) = delete;
    File &operator=(const File &) = delete;
    File(File &&other) noexcept : fd_(std::exchange(other.fd_, -1)) {}
    File &operator=(File &&other) noexcept {
        if (fd_ >= 0) ::close(fd_);
        fd_ = std::exchange(other.fd_, -1);
        return *this;
    }
    ~File() { if (fd_ >= 0) ::close(fd_); }

    void lock() {
        if (::flock(fd_, LOCK_EX | LOCK_NB) != 0) io_error("lock database");
    }
    void write(std::string_view data) {
        while (!data.empty()) {
            ssize_t n = ::write(fd_, data.data(), data.size());
            if (n < 0 && errno == EINTR) continue;
            if (n < 0) io_error("write");
            if (n == 0) throw std::runtime_error("short write");
            data.remove_prefix(static_cast<size_t>(n));
        }
    }
    void sync() {
        int result;
        do { result = ::fsync(fd_); } while (result < 0 && errno == EINTR);
        if (result < 0) io_error("sync");
    }
    void truncate(uint64_t size) {
        if (::ftruncate(fd_, static_cast<off_t>(size)) != 0) io_error("truncate");
    }
};

inline void append_le(std::string &out, uint64_t value, size_t width) {
    for (size_t i = 0; i < width; i++) {
        out.push_back(static_cast<char>(value & 255));
        value >>= 8;
    }
}

inline uint64_t read_le(std::string_view data, size_t offset, size_t width) {
    uint64_t value = 0;
    for (size_t i = 0; i < width; i++)
        value |= uint64_t(static_cast<unsigned char>(data[offset + i])) << (8 * i);
    return value;
}

inline uint32_t checksum(std::string_view first, std::string_view second = {}) {
    static constexpr auto table = [] {
        std::array<uint32_t, 256> result{};
        for (size_t i = 0; i < result.size(); i++) {
            uint32_t x = static_cast<uint32_t>(i);
            for (int bit = 0; bit < 8; bit++) x = (x >> 1) ^ ((x & 1) ? 0xedb88320u : 0u);
            result[i] = x;
        }
        return result;
    }();
    uint32_t crc = UINT32_MAX;
    for (auto part : {first, second})
        for (unsigned char c : part) crc = table[(crc ^ c) & 255] ^ (crc >> 8);
    return ~crc;
}

inline size_t encoded_size(const Change &change) {
    return 8 + change.first.size() + (change.second ? change.second->size() : 0);
}

inline std::string encode(uint64_t seq, const Batch &batch) {
    size_t body = 0;
    for (const auto &change : batch) {
        const auto &[key, value] = change;
        if (key.empty() || key.size() > max_key || (value && value->size() > max_value))
            throw std::invalid_argument("key or value outside supported size");
        size_t bytes = encoded_size(change);
        if (bytes > max_body - body) throw std::invalid_argument("transaction too large");
        body += bytes;
    }
    std::string out;
    out.reserve(header_size + body + footer_size);
    out += "BTL1";
    append_le(out, body, 4);
    append_le(out, seq, 8);
    append_le(out, batch.size(), 4);
    for (const auto &[key, value] : batch) {
        append_le(out, key.size(), 4);
        append_le(out, value ? value->size() : erase_tag, 4);
        out += key;
        if (value) out += *value;
    }
    uint32_t crc = checksum(out);
    out += "DONE";
    append_le(out, crc, 4);
    return out;
}

struct Frame {
    uint64_t sequence = 0;
    uint64_t bytes = 0;
    Batch changes;
};

enum class Read { complete, end, incomplete, invalid };

inline Read read_frame(std::ifstream &input, Frame &frame) {
    frame = {};
    std::array<char, header_size> header{};
    input.read(header.data(), header.size());
    if (input.bad()) throw std::runtime_error("read record header");
    if (input.gcount() == 0 && input.eof()) return Read::end;
    if (input.gcount() != static_cast<std::streamsize>(header.size())) return Read::incomplete;
    std::string_view h(header.data(), header.size());
    if (h.substr(0, 4) != "BTL1") return Read::invalid;
    const size_t body_size = read_le(h, 4, 4);
    const size_t count = read_le(h, 16, 4);
    frame.sequence = read_le(h, 8, 8);
    if (body_size > max_body || count > body_size / 9) return Read::invalid;

    std::string body(body_size, '\0');
    if (body_size && !input.read(body.data(), static_cast<std::streamsize>(body_size))) {
        if (input.bad()) throw std::runtime_error("read record payload");
        return Read::incomplete;
    }
    size_t offset = 0;
    for (size_t i = 0; i < count; i++) {
        if (body_size - offset < 8) return Read::invalid;
        size_t k = read_le(body, offset, 4), v = read_le(body, offset + 4, 4);
        offset += 8;
        if (!k || k > max_key || k > body_size - offset) return Read::invalid;
        std::string key = body.substr(offset, k);
        offset += k;
        Value value;
        if (v != erase_tag) {
            if (v > max_value || v > body_size - offset) return Read::invalid;
            value = body.substr(offset, v);
            offset += v;
        }
        frame.changes.emplace_back(std::move(key), std::move(value));
    }
    if (offset != body_size) return Read::invalid;
    std::array<char, footer_size> footer{};
    if (!input.read(footer.data(), footer.size())) {
        if (input.bad()) throw std::runtime_error("read record footer");
        return Read::incomplete;
    }
    std::string_view f(footer.data(), footer.size());
    if (f.substr(0, 4) != "DONE" || read_le(f, 4, 4) != checksum(h, body)) return Read::invalid;

    frame.bytes = header_size + body_size + footer_size;
    return Read::complete;
}

}  // namespace ledger
#endif
