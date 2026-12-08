#include "disk.hpp"

#include <algorithm>
#include <array>
#include <cerrno>
#include <fcntl.h>
#include <stdexcept>
#include <system_error>
#include <sys/stat.h>
#include <unistd.h>
#include <utility>

namespace lsm::disk {
namespace {
[[noreturn]] void io_error(const std::string& action) {
    throw std::system_error(errno, std::generic_category(), action);
}
}

File::File(const std::filesystem::path& path, int flags) {
    fd_ = ::open(path.c_str(), flags | O_CLOEXEC, 0600);
    if (fd_ < 0) io_error("open " + path.string());
}

File::~File() {
    if (fd_ >= 0) ::close(fd_);
}

File::File(File&& other) noexcept : fd_(std::exchange(other.fd_, -1)) {}

File& File::operator=(File&& other) noexcept {
    std::swap(fd_, other.fd_);
    return *this;
}

std::uint64_t File::size() const {
    struct stat info {};
    if (::fstat(fd_, &info) < 0) io_error("fstat");
    return info.st_size;
}

std::string File::read(std::uint64_t offset, std::size_t size) const {
    std::string bytes(size, '\0');
    std::size_t done = 0;
    while (done < size) {
        const auto count = ::pread(fd_, bytes.data() + done, size - done, offset + done);
        if (count < 0 && errno == EINTR) continue;
        if (count < 0) io_error("pread");
        if (count == 0) throw std::runtime_error("unexpected end of file");
        done += static_cast<std::size_t>(count);
    }
    return bytes;
}

void File::write(std::string_view bytes) const {
    while (!bytes.empty()) {
        const auto count = ::write(fd_, bytes.data(), bytes.size());
        if (count < 0 && errno == EINTR) continue;
        if (count < 0) io_error("write");
        if (count == 0) throw std::runtime_error("empty write");
        bytes.remove_prefix(static_cast<std::size_t>(count));
    }
}

void File::truncate(std::uint64_t size) const {
    if (::ftruncate(fd_, size) < 0) io_error("ftruncate");
}

void File::sync() const {
    while (::fsync(fd_) < 0) {
        if (errno != EINTR) io_error("fsync");
    }
}

void sync_directory(const std::filesystem::path& directory) {
    File(directory, O_RDONLY | O_DIRECTORY).sync();
}

void publish(const std::filesystem::path& path, std::string_view bytes) {
    auto pending = path;
    pending += ".pending";
    File file(pending, O_WRONLY | O_CREAT | O_TRUNC);
    file.write(bytes);
    file.sync();
    std::filesystem::rename(pending, path);
    sync_directory(path.parent_path());
}

void append32(std::string& out, std::uint32_t number) {
    for (unsigned i = 0; i < 32; i += 8) out.push_back(static_cast<char>(number >> i));
}

void append64(std::string& out, std::uint64_t number) {
    for (unsigned i = 0; i < 64; i += 8) out.push_back(static_cast<char>(number >> i));
}

std::string_view Decoder::take(std::size_t count) {
    if (count > remaining()) throw std::runtime_error("invalid record length");
    const auto part = bytes_.substr(position_, count);
    position_ += count;
    return part;
}

std::uint32_t Decoder::u32() {
    auto bytes = take(4);
    std::uint32_t number = 0;
    for (unsigned i = 0; i < 4; ++i) number |= std::uint32_t(std::uint8_t(bytes[i])) << (8 * i);
    return number;
}

std::uint64_t Decoder::u64() {
    auto bytes = take(8);
    std::uint64_t number = 0;
    for (unsigned i = 0; i < 8; ++i) number |= std::uint64_t(std::uint8_t(bytes[i])) << (8 * i);
    return number;
}

std::uint32_t crc32(std::string_view bytes) {
    static const auto table = [] {
        std::array<std::uint32_t, 256> entries {};
        for (std::uint32_t i = 0; i < entries.size(); ++i) {
            auto value = i;
            for (int bit = 0; bit < 8; ++bit) {
                value = (value >> 1) ^ ((value & 1) ? 0xedb88320u : 0u);
            }
            entries[i] = value;
        }
        return entries;
    }();
    std::uint32_t crc = 0xffffffffu;
    for (unsigned char byte : bytes) crc = table[(crc ^ byte) & 255] ^ (crc >> 8);
    return crc ^ 0xffffffffu;
}

std::string encode_batch(std::uint64_t first, const std::vector<Mutation>& batch) {
    std::string record(frame_header, '\0');
    append64(record, first);
    append32(record, static_cast<std::uint32_t>(batch.size()));
    if (batch.empty() || batch.size() > max_frame / 8) throw std::runtime_error("invalid batch size");
    for (const auto& op : batch) {
        const std::size_t size = op.value ? op.value->size() : 0;
        if (op.key.empty() || op.key.size() > 4096 || size > max_frame ||
            record.size() + op.key.size() + size + 8 > max_frame + frame_header) {
            throw std::runtime_error("invalid mutation size");
        }
        append32(record, static_cast<std::uint32_t>(op.key.size()));
        append32(record, op.value ? static_cast<std::uint32_t>(size) : UINT32_MAX);
        record += op.key;
        if (op.value) record += *op.value;
    }
    const std::string_view payload(record.data() + frame_header, record.size() - frame_header);
    std::string header;
    append32(header, wal_magic);
    append32(header, static_cast<std::uint32_t>(payload.size()));
    append32(header, crc32(payload));
    record.replace(0, frame_header, header);
    return record;
}

}  // namespace lsm::disk
