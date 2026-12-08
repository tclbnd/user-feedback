#include "lsm.hpp"
#include "disk.hpp"

#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <fcntl.h>
#include <limits>
#include <map>
#include <mutex>
#include <stdexcept>
#include <sys/file.h>
#include <thread>
#include <utility>

namespace lsm {
namespace {

using disk::Decoder;
using disk::File;
using disk::append32;
using disk::append64;
using Sequence = std::uint64_t;
using Value = std::optional<std::string>;
constexpr std::size_t mem_limit = 2 * 1024 * 1024;
constexpr std::string_view manifest_magic = "LSMMAN1";
constexpr std::string_view table_magic = "LSMSST1";

struct Version {
    Sequence sequence;
    Value value;
};

using Rows = std::map<std::string, std::vector<Version>>;

struct IndexEntry {
    std::string key;
    Sequence sequence;
    std::size_t offset;
    std::uint32_t length;
};

struct Table {
    std::uint64_t id;
    File file;
    std::vector<IndexEntry> index;

    Table(std::uint64_t table_id, const std::filesystem::path& path)
        : id(table_id), file(path, O_RDONLY) {
        const auto data = file.read(0, file.size());
        Decoder in(data);
        if (in.take(table_magic.size()) != table_magic) throw std::runtime_error("invalid table");
        while (in.remaining()) {
            const auto seq = in.u64();
            const auto key_len = in.u32();
            const auto length = in.u32();
            if (seq == 0 || key_len == 0 || key_len > 4096) throw std::runtime_error("invalid table entry");
            std::string key(in.take(key_len));
            const auto offset = data.size() - in.remaining();
            if (length != UINT32_MAX) in.take(length);
            if (!index.empty()) {
                const auto& previous = index.back();
                if (previous.key > key || (previous.key == key && previous.sequence >= seq)) {
                    throw std::runtime_error("unsorted table");
                }
            }
            index.push_back({std::move(key), seq, offset, length});
        }
        if (index.empty()) throw std::runtime_error("empty table");
    }

    const std::string& first() const { return index.front().key; }
    const std::string& last() const { return index.back().key; }

    const IndexEntry* lookup(const std::string& key, Sequence seq) const {
        if (key < first() || last() < key) return nullptr;
        const auto it = std::upper_bound(index.begin(), index.end(), seq,
            [&key](Sequence value, const IndexEntry& entry) {
                return key < entry.key || (key == entry.key && value < entry.sequence);
            });
        if (it == index.begin() || std::prev(it)->key != key) return nullptr;
        return &*std::prev(it);
    }

    Value load(const IndexEntry& entry) const {
        if (entry.length == UINT32_MAX) return std::nullopt;
        return file.read(entry.offset, entry.length);
    }

    void merge_into(Rows& rows) const {
        const auto data = file.read(0, file.size());
        for (const auto& entry : index) {
            Value value;
            if (entry.length != UINT32_MAX) value = data.substr(entry.offset, entry.length);
            rows[entry.key].push_back({entry.sequence, std::move(value)});
        }
    }
};

struct TableFile {
    std::shared_ptr<const Table> table;
    unsigned level;
};
using Catalog = std::vector<TableFile>;

std::string table_data(const Rows& rows) {
    std::string data(table_magic);
    for (const auto& [key, versions] : rows) {
        for (const auto& version : versions) {
            append64(data, version.sequence);
            append32(data, static_cast<std::uint32_t>(key.size()));
            append32(data, version.value ? static_cast<std::uint32_t>(version.value->size()) : UINT32_MAX);
            data += key;
            if (version.value) data += *version.value;
        }
    }
    return data;
}

}  // namespace

class Store::Impl {
public:
    explicit Impl(const std::filesystem::path& path)
        : directory(std::filesystem::absolute(path).lexically_normal()) {
        std::filesystem::create_directories(directory);
        lock_file = File(directory / "LOCK", O_CREAT | O_RDWR);
        if (::flock(lock_file.fd(), LOCK_EX | LOCK_NB) < 0) throw std::runtime_error("store already open");
        load_manifest();
        remove_orphans();
        wal = File(directory / "WAL", O_CREAT | O_RDWR | O_APPEND);
        disk::sync_directory(directory);
        disk::sync_directory(directory.parent_path());
        replay();
        worker = std::thread(&Impl::compact, this);
    }

    ~Impl() {
        {
            std::lock_guard<std::mutex> lock(mutex);
            stopping = true;
        }
        changed.notify_all();
        worker.join();
    }

    const std::filesystem::path directory;
    File lock_file;
    File wal;
    mutable std::mutex mutex;
    std::condition_variable changed;
    Rows mem;
    std::size_t mem_bytes = 0;
    Catalog files;
    Catalog writing;
    std::vector<std::weak_ptr<const Sequence>> pins;
    std::shared_ptr<const int> owner = std::make_shared<const int>(0);
    Stats stats;
    Sequence checkpoint = 0;
    std::uint64_t next_id = 1;
    std::exception_ptr failure;
    bool stopping = false;
    std::thread worker;

    void check() const {
        if (failure) std::rethrow_exception(failure);
    }

    std::filesystem::path table_path(std::uint64_t id) const {
        return directory / ("table-" + std::to_string(id) + ".sst");
    }

    void load_manifest() {
        auto path = directory / "MANIFEST";
        if (!std::filesystem::exists(path)) return;
        File manifest(path, O_RDONLY);
        const auto data = manifest.read(0, manifest.size());
        Decoder in(data);
        if (in.take(manifest_magic.size()) != manifest_magic) throw std::runtime_error("invalid manifest");
        checkpoint = stats.sequence = in.u64();
        while (in.remaining()) {
            const auto id = in.u64();
            const auto level = in.u32();
            if (id == 0 || level > 1 ||
                std::any_of(files.begin(), files.end(), [id](const auto& file) { return file.table->id == id; })) {
                throw std::runtime_error("invalid manifest entry");
            }
            files.push_back({std::make_shared<Table>(id, table_path(id)), level});
            next_id = std::max(next_id, id + 1);
        }
    }

    void remove_orphans() const {
        for (const auto& file : std::filesystem::directory_iterator(directory)) {
            const auto name = file.path().filename().string();
            if (name == "MANIFEST.pending") {
                std::filesystem::remove(file.path());
                continue;
            }
            if (name.rfind("table-", 0) != 0) continue;
            const auto dot = name.find('.', 6);
            if (dot == 6 || dot == std::string::npos) continue;
            if (name.find_first_not_of("0123456789", 6) != dot) continue;
            const auto suffix = name.substr(dot);
            if (suffix != ".sst" && suffix != ".sst.pending") continue;
            if (std::none_of(files.begin(), files.end(), [&](const auto& entry) {
                    return table_path(entry.table->id) == file.path();
                })) std::filesystem::remove(file.path());
        }
    }

    void apply(Sequence first, std::vector<Mutation> batch) {
        for (auto& op : batch) {
            const auto bytes = op.key.size() + (op.value ? op.value->size() : 0);
            mem_bytes += bytes + 16;
            mem[std::move(op.key)].push_back({first, std::move(op.value)});
            stats.sequence = first++;
        }
    }

    Sequence apply_record(std::string_view body, Sequence previous) {
        Decoder in(body);
        const Sequence first = in.u64();
        const auto count = in.u32();
        if (!first || !count || count > in.remaining() / 8 ||
            first > std::numeric_limits<Sequence>::max() - count ||
            (previous && first != previous + 1)) {
            throw std::runtime_error("invalid journal sequence");
        }
        const Sequence last = first + count - 1;
        std::vector<Mutation> batch;
        for (std::uint32_t i = 0; i < count; ++i) {
            const auto klen = in.u32();
            const auto vlen = in.u32();
            if (klen == 0 || klen > 4096) throw std::runtime_error("invalid journal key");
            Mutation op{std::string(in.take(klen)), std::nullopt};
            if (vlen != UINT32_MAX) op.value = std::string(in.take(vlen));
            batch.push_back(std::move(op));
        }
        if (in.remaining()) throw std::runtime_error("invalid journal batch");
        if (last <= checkpoint) return last;
        if (first != stats.sequence + 1) throw std::runtime_error("journal crosses checkpoint or has a gap");
        apply(first, std::move(batch));
        return last;
    }

    void replay() {
        const auto total = wal.size();
        std::uint64_t pos = 0;
        Sequence previous = 0;
        std::uint64_t good_end = 0;
        bool damaged_tail = false;
        while (pos < total) {
            try {
                if (total - pos < disk::frame_header) {
                    damaged_tail = true;  // incomplete frame header
                    break;
                }
                const auto header = wal.read(pos, disk::frame_header);
                Decoder in(header);
                if (in.u32() != disk::wal_magic) {
                    damaged_tail = true;  // corrupt marker
                    break;
                }
                const auto length = in.u32();
                const auto checksum = in.u32();
                if (length < 12 || length > disk::max_frame) {
                    damaged_tail = true;
                    break;
                }
                const auto end = pos + disk::frame_header + length;
                if (end > total) {
                    damaged_tail = true;  // half-written record
                    break;
                }
                const auto body = wal.read(pos + disk::frame_header, length);
                if (disk::crc32(body) != checksum) {
                    damaged_tail = true;  // checksum mismatch in tail
                    break;
                }
                previous = apply_record(body, previous);
                pos = end;
                good_end = pos;
            } catch (const std::exception&) {
                // Any decode/sequence failure in the append-only tail means the
                // last frame is incomplete or damaged. Keep the validated prefix
                // and truncate the bad tail so the store always boots.
                damaged_tail = true;
                break;
            }
        }
        if (damaged_tail && good_end < total) {
            wal.truncate(good_end);
            wal.sync();
        }
    }

    void publish_catalog(const Catalog& catalog, Sequence persisted) {
        std::string data(manifest_magic);
        append64(data, persisted);
        for (const auto& entry : catalog) {
            append64(data, entry.table->id);
            append32(data, entry.level);
        }
        disk::publish(directory / "MANIFEST", data);
        stats.manifest_bytes += data.size();
    }

    std::shared_ptr<const Table> write_table(std::uint64_t id, const Rows& rows, std::size_t& bytes) const {
        const auto data = table_data(rows);
        bytes = data.size();
        const auto path = table_path(id);
        disk::publish(path, data);
        return std::make_shared<Table>(id, path);
    }

    void flush_locked() {
        if (mem.empty()) return;
        auto updated = files;
        std::size_t bytes = 0;
        updated.push_back({write_table(next_id++, mem, bytes), 0});
        publish_catalog(updated, stats.sequence);
        files = std::move(updated);
        checkpoint = stats.sequence;
        stats.table_bytes += bytes;
        wal.truncate(0);
        wal.sync();
        mem.clear();
        mem_bytes = 0;
        changed.notify_all();
    }

    void write(const std::vector<Mutation>& batch) {
        if (batch.empty()) return;
        std::lock_guard<std::mutex> lock(mutex);
        check();
        if (batch.size() >= std::numeric_limits<Sequence>::max() - stats.sequence) {
            throw std::runtime_error("sequence exhausted");
        }
        const auto first = stats.sequence + 1;
        const auto record = disk::encode_batch(first, batch);
        try {
            wal.write(record);
            wal.sync();
            apply(first, batch);
            stats.wal_bytes += record.size();
            for (const auto& op : batch) stats.logical_bytes += op.key.size() + (op.value ? op.value->size() : 0);
            if (mem_bytes >= mem_limit) flush_locked();
        } catch (...) {
            failure = std::current_exception();
            changed.notify_all();
            throw;
        }
    }

    bool has_l0() const {
        return std::any_of(files.begin(), files.end(), [](const auto& entry) { return entry.level == 0; });
    }

    Sequence oldest() {
        Sequence floor = stats.sequence;
        pins.erase(std::remove_if(pins.begin(), pins.end(), [&](const auto& weak) {
            const auto pin = weak.lock();
            if (pin) floor = std::min(floor, *pin);
            return !pin;
        }), pins.end());
        return floor;
    }

    Catalog inputs() const {
        return files;
    }

    static bool selected(const Catalog& inputs, const TableFile& candidate) {
        return std::any_of(inputs.begin(), inputs.end(), [&](const auto& entry) { return entry.table == candidate.table; });
    }

    static Rows merge(const Catalog& inputs, Sequence floor) {
        Rows rows;
        for (const auto& file : inputs) file.table->merge_into(rows);
        for (auto& [key, versions] : rows) {
            std::sort(versions.begin(), versions.end(), [](const auto& left, const auto& right) {
                return left.sequence < right.sequence;
            });
            const auto after_floor = std::upper_bound(versions.begin(), versions.end(), floor,
                [](Sequence seq, const Version& version) { return seq < version.sequence; });
            if (after_floor != versions.begin()) versions.erase(versions.begin(), std::prev(after_floor));
        }
        return rows;
    }

    Catalog read_catalog() const {
        Catalog readable;
        for (const auto& file : files) {
            if (!selected(writing, file)) readable.push_back(file);
        }
        return readable;
    }

    void compact() {
        std::unique_lock<std::mutex> lock(mutex);
        try {
            for (;;) {
                changed.wait(lock, [&] { return stopping || failure || has_l0(); });
                if (stopping || failure) break;
                const Catalog sources = inputs();
                // Compaction must retain every version still visible to an open
                // snapshot: use the oldest pinned snapshot sequence (clamped to
                // the current sequence), not the latest sequence.
                const Sequence floor = oldest();
                const auto id = next_id++;
                writing = sources;
                std::size_t bytes = 0;
                lock.unlock();
                auto output = write_table(id, merge(sources, floor), bytes);
                lock.lock();
                check();
                writing.clear();
                Catalog updated;
                for (const auto& file : files) {
                    if (!selected(sources, file)) updated.push_back(file);
                }
                updated.push_back({output, 1});
                publish_catalog(updated, checkpoint);
                files = std::move(updated);
                stats.table_bytes += bytes;
                ++stats.compactions;
                if (bytes) {
                    for (const auto& file : sources) std::filesystem::remove(table_path(file.table->id));
                }
                changed.notify_all();
            }
        } catch (...) {
            if (!lock.owns_lock()) lock.lock();
            failure = std::current_exception();
            changed.notify_all();
        }
    }
};

Store::Store(const std::filesystem::path& directory) : impl_(std::make_unique<Impl>(directory)) {}
Store::~Store() = default;

void Store::commit(const std::vector<Mutation>& batch) {
    impl_->write(batch);
}

Snapshot Store::snapshot() {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    impl_->check();
    Snapshot view;
    view.owner_ = impl_->owner;
    view.sequence_ = std::make_shared<const Sequence>(impl_->stats.sequence);
    impl_->pins.emplace_back(view.sequence_);
    return view;
}

std::optional<std::string> Store::get(const std::string& key, const Snapshot* view) const {
    Version best{0, std::nullopt};
    Sequence sequence;
    Catalog files;
    {
        std::lock_guard<std::mutex> lock(impl_->mutex);
        impl_->check();
        if (view && (view->owner_.lock() != impl_->owner || !view->sequence_)) {
            throw std::runtime_error("snapshot belongs to another store");
        }
        sequence = view ? *view->sequence_ : impl_->stats.sequence;
        files = impl_->read_catalog();
        const auto it = impl_->mem.find(key);
        if (it != impl_->mem.end()) {
            const auto& versions = it->second;
            const auto upper = std::upper_bound(versions.begin(), versions.end(), sequence,
                [](Sequence seq, const Version& version) { return seq < version.sequence; });
            if (upper != versions.begin()) best = *std::prev(upper);
        }
    }
    const Table* source = nullptr;
    const IndexEntry* match = nullptr;
    for (const auto& file : files) {
        const auto* entry = file.table->lookup(key, sequence);
        if (entry && entry->sequence > (match ? match->sequence : best.sequence)) {
            source = file.table.get();
            match = entry;
        }
    }
    return match ? source->load(*match) : std::move(best.value);
}

void Store::flush() {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    impl_->check();
    try {
        impl_->flush_locked();
    } catch (...) {
        impl_->failure = std::current_exception();
        impl_->changed.notify_all();
        throw;
    }
}

void Store::wait() {
    std::unique_lock<std::mutex> lock(impl_->mutex);
    impl_->changed.wait(lock, [&] { return impl_->failure || !impl_->has_l0(); });
    impl_->check();
}

Stats Store::stats() const {
    std::lock_guard<std::mutex> lock(impl_->mutex);
    auto result = impl_->stats;
    for (const auto& file : impl_->files) {
        if (file.level == 0) ++result.l0_files;
        else ++result.l1_files;
    }
    return result;
}

}  // namespace lsm
