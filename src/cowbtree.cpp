#include <algorithm>
#include <array>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iterator>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <thread>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

namespace {
using Id = uint32_t;
using Gen = uint64_t;
using Value = std::optional<std::string>;
using Rows = std::vector<std::pair<std::string, std::string>>;

constexpr size_t page_size = 4096;
constexpr size_t page_header = 8;
constexpr size_t payload_size = page_size - page_header;
constexpr size_t key_limit = 96;
constexpr size_t value_limit = 900;
using Page = std::array<unsigned char, page_size>;

struct ByteLess {
    bool operator()(const std::string& a, const std::string& b) const {
        return a.compare(b) < 0;
    }
};
using Writes = std::map<std::string, Value, ByteLess>;

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

template <typename U>
U read_le(const unsigned char* p) {
    U result = 0;
    for (size_t i = 0; i < sizeof(U); ++i) {
        result = static_cast<U>(result | (static_cast<uint64_t>(p[i]) << (8 * i)));
    }
    return result;
}

template <typename U>
void write_le(unsigned char* p, U value) {
    for (size_t i = 0; i < sizeof(U); ++i) {
        p[i] = static_cast<unsigned char>(value >> (8 * i));
    }
}

uint32_t crc32(const unsigned char* bytes, size_t count) {
    static const auto table = [] {
        std::array<uint32_t, 256> result{};
        for (uint32_t i = 0; i < result.size(); ++i) {
            uint32_t crc = i;
            for (int bit = 0; bit < 8; ++bit) {
                crc = (crc >> 1) ^ (crc & 1 ? 0xedb88320u : 0u);
            }
            result[i] = crc;
        }
        return result;
    }();
    uint32_t crc = 0xffffffffu;
    for (size_t i = 0; i < count; ++i) {
        crc = table[(crc ^ bytes[i]) & 0xff] ^ (crc >> 8);
    }
    return crc ^ 0xffffffffu;
}

uint64_t offset(Id id) {
    return static_cast<uint64_t>(id) * page_size;
}

class File {
    int fd_;
    uint64_t written_ = 0;

    [[noreturn]] static void fail(const char* call) {
        throw std::system_error(errno, std::generic_category(), call);
    }

public:
    explicit File(const std::filesystem::path& dir) {
        std::filesystem::create_directories(dir);
        fd_ = ::open((dir / "btree.dat").c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0666);
        if (fd_ < 0) fail("open btree.dat");
        if (::flock(fd_, LOCK_EX | LOCK_NB) != 0) {
            const int error = errno;
            ::close(fd_);
            throw std::system_error(error, std::generic_category(), "lock btree.dat");
        }
    }

    ~File() { ::close(fd_); }
    File(const File&) = delete;
    File& operator=(const File&) = delete;

    uint64_t size() const {
        struct stat st {};
        if (::fstat(fd_, &st) != 0) fail("fstat");
        return static_cast<uint64_t>(st.st_size);
    }

    void resize(uint64_t bytes) {
        while (::ftruncate(fd_, static_cast<off_t>(bytes)) != 0) {
            if (errno != EINTR) fail("ftruncate");
        }
    }

    Page read(Id id) const {
        Page page;
        size_t pos = 0;
        while (pos < page.size()) {
            const ssize_t n = ::pread(fd_, page.data() + pos, page.size() - pos,
                                      static_cast<off_t>(offset(id) + pos));
            if (n < 0 && errno == EINTR) continue;
            if (n < 0) fail("pread");
            require(n != 0, "short page read");
            pos += static_cast<size_t>(n);
        }
        return page;
    }

    void write(uint64_t start, const unsigned char* data, size_t count) {
        size_t pos = 0;
        while (pos < count) {
            const ssize_t n = ::pwrite(fd_, data + pos, count - pos, static_cast<off_t>(start + pos));
            if (n < 0 && errno == EINTR) continue;
            if (n < 0) fail("pwrite");
            require(n != 0, "short page write");
            pos += static_cast<size_t>(n);
            written_ += static_cast<size_t>(n);
        }
    }

    void write(Id id, const Page& page) { write(offset(id), page.data(), page.size()); }

    void sync() {
        while (::fsync(fd_) != 0) {
            if (errno != EINTR) fail("fsync");
        }
    }

    static void sync_directory(const std::filesystem::path& dir) {
        const int fd = ::open(dir.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
        if (fd < 0) fail("open database directory");
        int result;
        do {
            result = ::fsync(fd);
        } while (result != 0 && errno == EINTR);
        const int error = errno;
        ::close(fd);
        if (result != 0) throw std::system_error(error, std::generic_category(), "fsync database directory");
    }

    uint64_t written() const { return written_; }
};

struct Meta {
    Gen gen = 0;
    Id root = 2;
    Id inventory = 0;
    uint64_t count = 0;
    Id total = 3;
    uint32_t height = 1;
};

Page encode(const Meta& meta) {
    Page page{};
    std::memcpy(page.data(), "CWB1", 4);
    write_le<uint32_t>(page.data() + 4, 1);
    write_le(page.data() + 8, meta.gen);
    write_le(page.data() + 16, meta.root);
    write_le(page.data() + 20, meta.inventory);
    write_le(page.data() + 24, meta.count);
    write_le(page.data() + 32, meta.total);
    write_le(page.data() + 36, meta.height);
    write_le(page.data() + page_size - 4, crc32(page.data(), page_size - 4));
    return page;
}

std::optional<Meta> decode_meta(const Page& page, uint64_t file_bytes) {
    const auto* p = page.data();
    if (std::memcmp(p, "CWB1", 4) != 0 || read_le<uint32_t>(p + 4) != 1 ||
        read_le<uint32_t>(p + page_size - 4) != crc32(p, page_size - 4)) {
        return std::nullopt;
    }
    Meta meta{read_le<Gen>(p + 8), read_le<Id>(p + 16), read_le<Id>(p + 20),
              read_le<uint64_t>(p + 24), read_le<Id>(p + 32), read_le<uint32_t>(p + 36)};
    if (offset(meta.total) > file_bytes || meta.root < 2 || meta.root >= meta.total ||
        (meta.inventory != 0 && (meta.inventory < 2 || meta.inventory >= meta.total)) ||
        meta.height == 0 || meta.height > 32) {
        return std::nullopt;
    }
    return meta;
}

struct Entry {
    std::string key;
    std::string value;
    Id child = 0;
};

struct Node {
    bool leaf = true;
    std::vector<Entry> entries;

    size_t limit() const { return leaf ? 48 : 32; }
    size_t entry_size(const Entry& entry) const {
        return (leaf ? 4 + entry.value.size() : 6) + entry.key.size();
    }
    size_t used() const {
        size_t bytes = 0;
        for (const auto& entry : entries) bytes += entry_size(entry);
        return bytes;
    }
    bool fits() const { return entries.size() <= limit() && used() <= payload_size; }
    bool sparse() const { return entries.size() < limit() / 2 && used() < payload_size / 4; }

    size_t route(const std::string& key) const {
        auto it = std::upper_bound(entries.begin(), entries.end(), key,
                                   [](const auto& k, const Entry& e) { return ByteLess{}(k, e.key); });
        return it == entries.begin() ? 0 : static_cast<size_t>(it - entries.begin() - 1);
    }

    auto lower(const std::string& key) const {
        return std::lower_bound(entries.begin(), entries.end(), key,
                                [](const Entry& e, const auto& k) { return ByteLess{}(e.key, k); });
    }
};

Page encode(const Node& node) {
    require(node.fits(), "node exceeds page");
    Page page{};
    page[0] = node.leaf ? 'L' : 'I';
    write_le<uint16_t>(page.data() + 2, static_cast<uint16_t>(node.entries.size()));
    auto* p = page.data() + page_header;
    for (const auto& entry : node.entries) {
        write_le<uint16_t>(p, static_cast<uint16_t>(entry.key.size()));
        p += 2;
        if (node.leaf) {
            write_le<uint16_t>(p, static_cast<uint16_t>(entry.value.size()));
            p += 2;
        } else {
            write_le(p, entry.child);
            p += 4;
        }
        std::memcpy(p, entry.key.data(), entry.key.size());
        p += entry.key.size();
        if (node.leaf) {
            std::memcpy(p, entry.value.data(), entry.value.size());
            p += entry.value.size();
        }
    }
    return page;
}

Node decode_node(const Page& page) {
    require(page[0] == 'L' || page[0] == 'I', "invalid tree page type");
    Node node{page[0] == 'L', {}};
    const size_t count = read_le<uint16_t>(page.data() + 2);
    require(count <= node.limit() && (node.leaf || count != 0), "invalid node fanout");
    const auto* p = page.data() + page_header;
    const auto* end = page.data() + page.size();
    node.entries.reserve(count);
    for (size_t i = 0; i < count; ++i) {
        require(static_cast<size_t>(end - p) >= (node.leaf ? 4u : 6u), "truncated entry header");
        const size_t ks = read_le<uint16_t>(p);
        p += 2;
        size_t vs = 0;
        Id child = 0;
        if (node.leaf) {
            vs = read_le<uint16_t>(p);
            p += 2;
        } else {
            child = read_le<Id>(p);
            p += 4;
            require(child >= 2, "invalid child page");
        }
        require(ks != 0 && ks <= key_limit && vs <= value_limit &&
                static_cast<size_t>(end - p) >= ks + vs, "invalid entry length");
        const auto* text = reinterpret_cast<const char*>(p);
        node.entries.push_back({std::string(text, ks), std::string(text + ks, vs), child});
        require(i == 0 || ByteLess{}(node.entries[i - 1].key, node.entries[i].key),
                "unordered entries");
        p += ks + vs;
    }
    return node;
}

class Cache {
    struct Cell {
        Id id = 0;
        std::shared_ptr<const Node> node;
    };
    mutable std::array<Cell, 768> table_;
    mutable std::mutex mutex_;

public:
    std::shared_ptr<const Node> get(const File& file, Id id) const {
        auto& cell = table_[id % table_.size()];
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (cell.id == id) return cell.node;
        }
        auto loaded = std::make_shared<const Node>(decode_node(file.read(id)));
        std::lock_guard<std::mutex> lock(mutex_);
        cell = {id, loaded};
        return loaded;
    }

    void invalidate(Id id) {
        std::lock_guard<std::mutex> lock(mutex_);
        auto& cell = table_[id % table_.size()];
        if (cell.id == id) cell = {};
    }
};

struct Stats {
    uint64_t count;
    uint32_t height;
    Id total;
    size_t free;
};

class Store {
public:
    class Pin {
    public:
        const Meta meta;
        explicit Pin(Meta view) : meta(view) {}
        Pin(const Pin&) = delete;
        Pin& operator=(const Pin&) = delete;
    };

private:
    File file_;
    Cache cache_;
    std::mutex mutex_;
    Meta current_;

    const Meta& current() const { return current_; }

    std::shared_ptr<const Node> load(Id id) const { return cache_.get(file_, id); }

    static void check_id(Id id, const Meta& view) {
        require(id >= 2 && id < view.total, "page outside the view");
    }

    class Edit {
        Store& store_;
        std::map<Id, Node> dirty_;

        struct Change {
            Id left;
            Id right = 0;
        };

        Id allocate() {
            require(meta.total < std::numeric_limits<Id>::max(), "page number exhausted");
            return meta.total++;
        }

        Id add(Node node) {
            const Id id = allocate();
            dirty_.emplace(id, std::move(node));
            return id;
        }

        Id edit_page(Id id) {
            if (!dirty_.count(id)) dirty_.emplace(id, *store_.load(id));
            return id;
        }

        void discard(Id id) { dirty_.erase(id); }

        std::string first(Id id) const {
            const auto it = dirty_.find(id);
            if (it != dirty_.end()) {
                const auto& entries = it->second.entries;
                return entries.empty() ? std::string{} : entries.front().key;
            }
            auto node = store_.load(id);
            return node->entries.empty() ? std::string{} : node->entries.front().key;
        }

        static Node split(Node& left) {
            const size_t total = left.used();
            const size_t count = left.entries.size();
            const size_t limit = left.limit();
            size_t prefix = 0;
            size_t cut = 0;
            size_t best = std::numeric_limits<size_t>::max();
            for (size_t i = 1; i < count; ++i) {
                prefix += left.entry_size(left.entries[i - 1]);
                const size_t larger_bytes = std::max(prefix, total - prefix);
                const size_t larger_count = std::max(i, count - i);
                if (larger_bytes > payload_size || larger_count > limit) continue;
                const size_t score = std::max(larger_bytes * limit, larger_count * payload_size);
                if (score < best) {
                    best = score;
                    cut = i;
                }
            }
            require(cut != 0, "node cannot split");
            auto middle = left.entries.begin() + static_cast<std::ptrdiff_t>(cut);
            Node right{left.leaf, {}};
            right.entries.assign(std::make_move_iterator(middle), std::make_move_iterator(left.entries.end()));
            left.entries.erase(middle, left.entries.end());
            return right;
        }

        void rebalance(Node& parent, size_t child) {
            const size_t l = child == 0 ? 0 : child - 1;
            const size_t r = l + 1;
            const Id left_id = edit_page(parent.entries[l].child);
            const Id right_id = parent.entries[r].child;
            Node& left = dirty_.at(left_id);
            const auto it = dirty_.find(right_id);
            if (it == dirty_.end()) {
                auto right = store_.load(right_id);
                left.entries.insert(left.entries.end(), right->entries.begin(), right->entries.end());
            } else {
                auto& entries = it->second.entries;
                left.entries.insert(left.entries.end(), std::make_move_iterator(entries.begin()),
                                    std::make_move_iterator(entries.end()));
            }
            if (left.fits()) {
                discard(right_id);
                parent.entries.erase(parent.entries.begin() + static_cast<std::ptrdiff_t>(r));
            } else {
                Node right = split(left);
                const Id writable_right = edit_page(right_id);
                dirty_.at(writable_right) = std::move(right);
                parent.entries[r] = {first(writable_right), {}, writable_right};
            }
            parent.entries[l] = {first(left_id), {}, left_id};
        }

        Change update(Id id, const std::string& key, const Value& value) {
            id = edit_page(id);
            Node& node = dirty_.at(id);
            if (node.leaf) {
                const auto index = node.lower(key) - node.entries.cbegin();
                auto pos = node.entries.begin() + index;
                if (!value) node.entries.erase(pos);
                else if (pos != node.entries.end() && pos->key == key) pos->value = *value;
                else node.entries.insert(pos, {key, *value, 0});
            } else {
                const size_t pos = node.route(key);
                const Change changed = update(node.entries[pos].child, key, value);
                node.entries[pos] = {first(changed.left), {}, changed.left};
                if (changed.right != 0) {
                    node.entries.insert(node.entries.begin() + static_cast<std::ptrdiff_t>(pos + 1),
                                        {first(changed.right), {}, changed.right});
                } else if (node.entries.size() > 1 && dirty_.at(changed.left).sparse()) {
                    rebalance(node, pos);
                }
            }
            if (node.fits()) return {id, 0};
            return {id, add(split(node))};
        }

    public:
        Meta meta;

        explicit Edit(Store& store) : store_(store), meta(store.current()) {
            require(meta.gen != std::numeric_limits<Gen>::max(), "generation exhausted");
            ++meta.gen;
        }

        void apply(const std::string& key, const Value& value, const Value& before) {
            if (value == before) return;
            if (!before) ++meta.count;
            if (!value) --meta.count;
            auto [left, right] = update(meta.root, key, value);
            meta.root = left;
            if (right != 0) {
                meta.root = add(Node{false, {{first(left), {}, left}, {first(right), {}, right}}});
                ++meta.height;
            }
            while (meta.height > 1 && dirty_.at(meta.root).entries.size() == 1) {
                const Id former = meta.root;
                meta.root = dirty_.at(former).entries.front().child;
                discard(former);
                --meta.height;
                if (!dirty_.count(meta.root)) break;
            }
        }

        void flush() {
            std::map<Id, Page> pages;
            for (const auto& [id, node] : dirty_) pages.emplace(id, encode(node));
            constexpr size_t max_run = 64;
            std::vector<unsigned char> batch;
            batch.reserve(max_run * page_size);
            auto it = pages.begin();
            while (it != pages.end()) {
                const Id first = it->first;
                Id next = first;
                batch.clear();
                do {
                    const auto& [id, page] = *it++;
                    store_.cache_.invalidate(id);
                    batch.insert(batch.end(), page.begin(), page.end());
                    ++next;
                } while (it != pages.end() && it->first == next && next - first < max_run);
                store_.file_.write(offset(first), batch.data(), batch.size());
            }
            if (store_.file_.size() < offset(meta.total)) store_.file_.resize(offset(meta.total));
            store_.file_.sync();
        }
    };

    void collect(const Meta& view, Id id, uint32_t level, const Value& lo, const Value& hi,
                 Rows& rows) const {
        check_id(id, view);
        const auto node = load(id);
        require(node->leaf == (level == 1), "page at wrong tree level");
        if (node->leaf) {
            auto it = lo ? node->lower(*lo) : node->entries.begin();
            for (; it != node->entries.end() && (!hi || ByteLess{}(it->key, *hi)); ++it) {
                rows.emplace_back(it->key, it->value);
            }
            return;
        }
        size_t pos = lo ? node->route(*lo) : 0;
        for (; pos < node->entries.size(); ++pos) {
            const auto& edge = node->entries[pos];
            if (hi && !ByteLess{}(edge.key, *hi)) break;
            collect(view, edge.child, level - 1, lo, hi, rows);
        }
    }

public:
    explicit Store(const std::filesystem::path& dir) : file_(dir) {
        uint64_t length = file_.size();
        if (length == 0) {
            Meta empty;
            file_.write(empty.root, encode(Node{}));
            file_.sync();
            file_.write(0, encode(empty));
            file_.sync();
            File::sync_directory(dir);
            length = offset(empty.total);
        }
        require(length >= page_size, "short superpage");
        const auto meta = decode_meta(file_.read(0), length);
        require(meta.has_value(), "no valid superpage");
        current_ = *meta;
    }

    std::unique_ptr<Pin> pin(bool = false) {
        std::lock_guard<std::mutex> lock(mutex_);
        return std::make_unique<Pin>(current());
    }

    Value get(const Meta& view, const std::string& key) const {
        Id id = view.root;
        for (uint32_t level = view.height; level > 0; --level) {
            check_id(id, view);
            const auto node = load(id);
            require(node->leaf == (level == 1), "page at wrong tree level");
            if (node->leaf) {
                auto it = node->lower(key);
                if (it != node->entries.end() && it->key == key) return it->value;
                return std::nullopt;
            }
            id = node->entries[node->route(key)].child;
        }
        throw std::runtime_error("invalid tree height");
    }

    Rows scan(const Meta& view, const Value& lo = {}, const Value& hi = {}) const {
        Rows rows;
        if (!lo || !hi || ByteLess{}(*lo, *hi)) collect(view, view.root, view.height, lo, hi, rows);
        return rows;
    }

    bool commit(const Pin&, const Writes& writes) {
        std::lock_guard<std::mutex> lock(mutex_);
        Edit edit(*this);
        for (const auto& [key, value] : writes) edit.apply(key, value, get(current(), key));
        edit.flush();
        file_.write(0, encode(edit.meta));
        file_.sync();
        current_ = edit.meta;
        return true;
    }

    std::pair<size_t, Stats> reclaim() {
        std::lock_guard<std::mutex> lock(mutex_);
        return {0, stats_locked()};
    }

    Stats stats() {
        std::lock_guard<std::mutex> lock(mutex_);
        return stats_locked();
    }

    Stats stats_locked() const {
        return {current().count, current().height, current().total, 0};
    }

    uint64_t written() const { return file_.written(); }

    void damage_super() {
        Page page = file_.read(0);
        for (size_t i = 8; i < 32; ++i) page[i] ^= 0x5a;
        file_.write(8, page.data() + 8, 24);
        file_.sync();
    }

    void append_fragment() {
        std::array<unsigned char, 1703> fragment{};
        fragment.fill(0xa7);
        file_.write(file_.size(), fragment.data(), fragment.size());
        file_.sync();
    }
};

std::string digest(const Rows& rows) {
    uint64_t hash = 14695981039346656037ull;
    const auto feed = [&hash](const std::string& field) {
        for (unsigned char byte : field) {
            hash ^= byte;
            hash *= 1099511628211ull;
        }
        hash *= 1099511628211ull;
    };
    for (const auto& [key, value] : rows) {
        feed(key);
        feed(value);
    }
    std::ostringstream out;
    out << std::hex << std::setw(16) << std::setfill('0') << hash;
    return out.str();
}

std::string json(const std::string& value) {
    const char hex[] = "0123456789abcdef";
    std::string out = "\"";
    for (unsigned char c : value) {
        if (c == '"' || c == '\\') {
            out += '\\';
            out += static_cast<char>(c);
        } else if (c < 0x20) {
            out += "\\u00";
            out += hex[c >> 4];
            out += hex[c & 15];
        } else {
            out += static_cast<char>(c);
        }
    }
    out += '"';
    return out;
}

struct Transaction {
    std::unique_ptr<Store::Pin> view;
    Writes writes;
};

Value lookup(Store& store, const Transaction& tx, const std::string& key) {
    const auto it = tx.writes.find(key);
    if (it != tx.writes.end()) return it->second;
    return store.get(tx.view->meta, key);
}

Rows range(Store& store, const Transaction& tx, const Value& lo, const Value& hi) {
    Rows base = store.scan(tx.view->meta, lo, hi);
    Rows rows;
    auto overlay = lo ? tx.writes.lower_bound(*lo) : tx.writes.begin();
    auto old = base.begin();
    while (old != base.end() || (overlay != tx.writes.end() &&
                                 (!hi || ByteLess{}(overlay->first, *hi)))) {
        const bool in_range = overlay != tx.writes.end() && (!hi || ByteLess{}(overlay->first, *hi));
        if (!in_range || (old != base.end() && ByteLess{}(old->first, overlay->first))) {
            rows.push_back(std::move(*old++));
        } else {
            if (old != base.end() && old->first == overlay->first) ++old;
            if (overlay->second) rows.emplace_back(overlay->first, *overlay->second);
            ++overlay;
        }
    }
    return rows;
}

void print_get(const char* op, const char* id_field, uint64_t id,
               const std::string& key, const Value& value) {
    std::cout << "{\"op\":\"" << op << "\",\"" << id_field << "\":" << id
              << ",\"key\":" << json(key) << ",\"found\":" << bool(value)
              << ",\"val\":" << json(value.value_or("")) << "}\n";
}

void print_scan(const char* op, const char* id_field, uint64_t id, const Rows& rows) {
    std::cout << "{\"op\":\"" << op << "\",\"" << id_field << "\":" << id << ",\"rows\":[";
    const char* sep = "";
    for (const auto& [key, value] : rows) {
        std::cout << sep << '[' << json(key) << ',' << json(value) << ']';
        sep = ",";
    }
    std::cout << "]}\n";
}

void print_stats(const Stats& stats) {
    std::cout << ",\"height\":" << stats.height << ",\"total_pages\":" << stats.total
              << ",\"free_pages\":" << stats.free;
}

void print_dump(Store& store) {
    const auto view = store.pin();
    const auto rows = store.scan(view->meta);
    const auto stats = store.stats();
    std::cout << "{\"op\":\"dump\",\"ok\":" << (rows.size() == stats.count)
              << ",\"count\":" << rows.size() << ",\"digest\":\"" << digest(rows) << '"';
    print_stats(stats);
    std::cout << "}\n";
}

void valid_token(const std::string& field, size_t limit) {
    require(!field.empty() && field.size() <= limit && field.find('\0') == std::string::npos,
            "invalid key or value length");
}

Value bound(const std::string& text) {
    if (text == "*") return std::nullopt;
    valid_token(text, key_limit);
    return text;
}

void script(const std::filesystem::path& dir, const std::filesystem::path& ops) {
    auto store = std::make_unique<Store>(dir);
    std::map<uint64_t, Transaction> txs;
    std::map<uint64_t, std::unique_ptr<Store::Pin>> snapshots;
    std::ifstream input(ops);
    require(bool(input), "cannot open script");
    const auto reopen = [&] {
        txs.clear();
        snapshots.clear();
        store.reset();
        store = std::make_unique<Store>(dir);
    };
    std::string line;
    size_t number = 0;
    while (std::getline(input, line)) {
        ++number;
        std::istringstream words(line);
        std::vector<std::string> args;
        for (std::string word; words >> word;) args.push_back(std::move(word));
        if (args.empty() || args[0][0] == '#') continue;
        const auto& cmd = args[0];
        auto arity = [&](size_t n) { require(args.size() == n, "wrong argument count"); };
        auto id = [&](bool zero_ok = false) -> uint64_t {
            require(!args[1].empty() && args[1].find_first_not_of("0123456789") == std::string::npos,
                    "invalid id");
            const uint64_t value = std::stoull(args[1]);
            require(zero_ok || value != 0, "invalid zero id");
            return value;
        };
        try {
            if (cmd == "BEGIN") {
                arity(2);
                const auto tx = id();
                require(!txs.count(tx), "transaction already open");
                txs.emplace(tx, Transaction{store->pin(true), {}});
            } else if (cmd == "PUT" || cmd == "DEL") {
                arity(cmd == "PUT" ? 4 : 3);
                valid_token(args[2], key_limit);
                Value value;
                if (cmd == "PUT") {
                    valid_token(args[3], value_limit);
                    value = args[3];
                }
                txs.at(id()).writes[args[2]] = std::move(value);
            } else if (cmd == "COMMIT") {
                arity(2);
                const auto tx = id();
                const auto it = txs.find(tx);
                require(it != txs.end(), "transaction is not open");
                const bool ok = store->commit(*it->second.view, it->second.writes);
                txs.erase(it);
                std::cout << "{\"op\":\"commit\",\"tx\":" << tx << ",\"ok\":" << ok
                          << ",\"conflict\":" << !ok << "}\n";
            } else if (cmd == "ABORT") {
                arity(2);
                require(txs.erase(id()) == 1, "transaction is not open");
            } else if (cmd == "GET" || cmd == "SCAN") {
                arity(cmd == "GET" ? 3 : 4);
                const auto tx = id(true);
                std::optional<Transaction> latest;
                if (tx == 0) latest.emplace(Transaction{store->pin(), {}});
                const auto& view = tx == 0 ? *latest : txs.at(tx);
                if (cmd == "GET") {
                    valid_token(args[2], key_limit);
                    print_get("get", "tx", tx, args[2], lookup(*store, view, args[2]));
                } else {
                    print_scan("scan", "tx", tx, range(*store, view, bound(args[2]), bound(args[3])));
                }
            } else if (cmd == "SNAP_OPEN") {
                arity(2);
                const auto sid = id();
                require(!snapshots.count(sid), "snapshot already open");
                snapshots.emplace(sid, store->pin());
            } else if (cmd == "SNAP_CLOSE") {
                arity(2);
                require(snapshots.erase(id()) == 1, "snapshot is not open");
            } else if (cmd == "SNAP_GET" || cmd == "SNAP_SCAN") {
                arity(cmd == "SNAP_GET" ? 3 : 4);
                const auto sid = id();
                const auto& view = snapshots.at(sid)->meta;
                if (cmd == "SNAP_GET") {
                    valid_token(args[2], key_limit);
                    print_get("snap_get", "sid", sid, args[2], store->get(view, args[2]));
                } else {
                    print_scan("snap_scan", "sid", sid, store->scan(view, bound(args[2]), bound(args[3])));
                }
            } else if (cmd == "RECLAIM") {
                arity(1);
                const auto [released, stats] = store->reclaim();
                std::cout << "{\"op\":\"reclaim\",\"reclaimed\":" << released;
                print_stats(stats);
                std::cout << "}\n";
            } else if (cmd == "DUMP") {
                arity(1);
                print_dump(*store);
            } else if (cmd == "CRASH_REOPEN" || cmd == "DOUBLE_CRASH_REOPEN" ||
                       cmd == "CRASH_TORN_SUPER" || cmd == "CRASH_ORPHAN_TAIL") {
                arity(1);
                if (cmd == "CRASH_TORN_SUPER") store->damage_super();
                if (cmd == "CRASH_ORPHAN_TAIL") store->append_fragment();
                reopen();
                if (cmd == "DOUBLE_CRASH_REOPEN") reopen();
            } else {
                throw std::runtime_error("unknown command");
            }
        } catch (const std::exception& e) {
            throw std::runtime_error("script line " + std::to_string(number) + ": " + e.what());
        }
    }
    require(input.eof(), "script read failed");
}

constexpr int writer_count = 4;
constexpr int rows_per_writer = 3000;
constexpr int updated_rows = 2500;
constexpr int reinserted_rows = 2000;
constexpr int batch_size = 500;
constexpr size_t bench_value_size = 320;

std::string bench_key(int writer, int index) {
    return "w" + std::to_string(writer) + "-" + std::to_string(index + 10000).substr(1);
}

void bench(const std::filesystem::path& dir) {
    using Clock = std::chrono::steady_clock;
    const auto start = Clock::now();
    auto store = std::make_unique<Store>(dir);
    std::map<std::string, std::string, ByteLess> expected;
    {
        const auto view = store->pin();
        const auto rows = store->scan(view->meta);
        expected.insert(rows.begin(), rows.end());
    }
    const std::string inserted(bench_value_size, 'a');
    const std::string updated(bench_value_size, 'b');
    const std::string reinserted(bench_value_size, 'c');
    for (int writer = 0; writer < writer_count; ++writer) {
        for (int i = 0; i < rows_per_writer; ++i) {
            const auto key = bench_key(writer, i);
            if (i < reinserted_rows) expected[key] = reinserted;
            else if (i < updated_rows) expected.erase(key);
            else expected[key] = inserted;
        }
    }

    std::atomic<int> readers_ready{0};
    std::atomic<int> remaining{writer_count};
    std::mutex error_mutex;
    std::exception_ptr error;
    auto record_error = [&] {
        std::lock_guard<std::mutex> lock(error_mutex);
        if (!error) error = std::current_exception();
    };
    std::array<uint64_t, writer_count> counts{};
    std::array<uint64_t, writer_count> logical{};
    std::vector<std::thread> threads;
    for (int reader = 0; reader < 2; ++reader) {
        threads.emplace_back([&, reader] {
            bool ready = false;
            try {
                int iteration = 0;
                do {
                    const auto view = store->pin();
                    if (!ready) {
                        ++readers_ready;
                        ready = true;
                    }
                    const int low = (iteration * 127) % (rows_per_writer - 80);
                    const int writer = (iteration + reader) % writer_count;
                    const auto lo = bench_key(writer, low);
                    const auto hi = bench_key(writer, low + 80);
                    const auto rows = store->scan(view->meta, lo, hi);
                    std::this_thread::sleep_for(std::chrono::milliseconds(1));
                    require(store->scan(view->meta, lo, hi) == rows, "snapshot changed during scan");
                    ++iteration;
                } while (remaining != 0);
            } catch (...) {
                if (!ready) ++readers_ready;
                record_error();
            }
        });
    }

    for (int writer = 0; writer < writer_count; ++writer) {
        threads.emplace_back([&, writer] {
            try {
                while (readers_ready != 2) std::this_thread::yield();
                const auto phase = [&](int end, const Value& value) {
                    for (int first = 0; first < end; first += batch_size) {
                        Writes writes;
                        for (int i = first; i < std::min(first + batch_size, end); ++i) {
                            auto key = bench_key(writer, i);
                            logical[writer] += key.size() + (value ? value->size() : 0);
                            ++counts[writer];
                            writes.emplace(std::move(key), value);
                        }
                        {
                            const auto tx = store->pin(true);
                            require(store->commit(*tx, writes), "unexpected benchmark conflict");
                        }
                        store->reclaim();
                    }
                };
                phase(rows_per_writer, inserted);
                phase(updated_rows, updated);
                phase(updated_rows, std::nullopt);
                phase(reinserted_rows, reinserted);
            } catch (...) {
                record_error();
            }
            --remaining;
        });
    }
    for (auto& thread : threads) thread.join();
    if (error) std::rethrow_exception(error);
    store->reclaim();
    {
        const auto tx = store->pin(true);
        require(store->commit(*tx, {}), "cannot publish final inventory");
    }
    const auto written = store->written();
    const auto before = store->stats();
    store.reset();
    store = std::make_unique<Store>(dir);
    const auto view = store->pin();
    const auto rows = store->scan(view->meta);
    const auto after = store->stats();
    const auto expected_rows = Rows(expected.begin(), expected.end());
    const bool ok = rows == expected_rows && after.count == expected_rows.size() &&
                    before.height == after.height && before.total == after.total && before.free == after.free;
    const auto hash = digest(rows);
    uint64_t ops = 0;
    uint64_t logical_bytes = 0;
    for (int i = 0; i < writer_count; ++i) {
        ops += counts[i];
        logical_bytes += logical[i];
    }
    const double seconds = std::chrono::duration<double>(Clock::now() - start).count();
    std::cout << std::fixed << std::setprecision(9) << "{\"ok\":" << ok << ",\"ops\":" << ops
              << ",\"seconds\":" << seconds << ",\"bytes_written\":" << written
              << ",\"logical_bytes\":" << logical_bytes
              << ",\"write_amp\":" << static_cast<double>(written) / logical_bytes
              << ",\"count\":" << after.count << ",\"digest\":\"" << hash << '"';
    print_stats(after);
    std::cout << "}\n";
    require(ok, "benchmark recovery mismatch");
}
} // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cout << std::boolalpha;
    try {
        if (argc == 4 && std::string(argv[1]) == "script") script(argv[2], argv[3]);
        else if (argc == 3 && std::string(argv[1]) == "bench") bench(argv[2]);
        else throw std::runtime_error("usage: cowbtree script <db_dir> <ops.txt> | bench <db_dir>");
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "cowbtree: " << e.what() << '\n';
        return 1;
    }
}
