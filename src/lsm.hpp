#pragma once

#include <cstdint>
#include <filesystem>
#include <memory>
#include <optional>
#include <string>
#include <vector>

namespace lsm {

struct Mutation {
    std::string key;
    std::optional<std::string> value;
};

struct Stats {
    std::uint64_t sequence = 0;
    std::uint64_t logical_bytes = 0;
    std::uint64_t wal_bytes = 0;
    std::uint64_t table_bytes = 0;
    std::uint64_t manifest_bytes = 0;
    std::uint64_t compactions = 0;
    std::size_t l0_files = 0;
    std::size_t l1_files = 0;
};

class Snapshot {
public:
    Snapshot() = default;

private:
    friend class Store;
    std::weak_ptr<const int> owner_;
    std::shared_ptr<const std::uint64_t> sequence_;
};

class Store {
public:
    explicit Store(const std::filesystem::path& directory);
    ~Store();
    Store(const Store&) = delete;
    Store& operator=(const Store&) = delete;

    void commit(const std::vector<Mutation>& batch);
    Snapshot snapshot();
    std::optional<std::string> get(const std::string& key, const Snapshot* view = nullptr) const;
    void flush();
    void wait();
    Stats stats() const;

private:
    class Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace lsm
