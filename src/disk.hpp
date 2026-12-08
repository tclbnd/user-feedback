#pragma once

#include "lsm.hpp"

#include <string_view>

namespace lsm::disk {

constexpr std::uint32_t wal_magic = 0x314c4157;
constexpr std::uint32_t max_frame = 8 * 1024 * 1024;
constexpr std::size_t frame_header = 12;

class File {
public:
    File() = default;
    File(const std::filesystem::path& path, int flags);
    ~File();
    File(File&& other) noexcept;
    File& operator=(File&& other) noexcept;
    File(const File&) = delete;
    File& operator=(const File&) = delete;

    int fd() const { return fd_; }
    std::uint64_t size() const;
    std::string read(std::uint64_t offset, std::size_t size) const;
    void write(std::string_view bytes) const;
    void truncate(std::uint64_t size) const;
    void sync() const;

private:
    int fd_ = -1;
};

void sync_directory(const std::filesystem::path& directory);
void publish(const std::filesystem::path& path, std::string_view bytes);

void append32(std::string& out, std::uint32_t number);
void append64(std::string& out, std::uint64_t number);
std::uint32_t crc32(std::string_view bytes);
std::string encode_batch(std::uint64_t first, const std::vector<Mutation>& batch);

class Decoder {
public:
    explicit Decoder(std::string_view bytes) : bytes_(bytes) {}
    std::uint32_t u32();
    std::uint64_t u64();
    std::string_view take(std::size_t count);
    std::size_t remaining() const { return bytes_.size() - position_; }

private:
    std::string_view bytes_;
    std::size_t position_ = 0;
};

}  // namespace lsm::disk
