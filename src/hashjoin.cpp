#include <algorithm>
#include <array>
#include <cctype>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <fstream>
#include <iostream>
#include <limits>
#include <memory>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

namespace {

constexpr uint8_t kMagic[8] = {'H', 'J', 'T', 'B', '0', '1', 0, 0};
constexpr uint64_t kHashConst1 = 0x9e3779b97f4a7c15ULL;
constexpr uint64_t kHashConst2 = 0xbf58476d1ce4e5b9ULL;
constexpr uint64_t kHashConst3 = 0x517cc1b727220a95ULL;

struct Record {
    int64_t id;
    int64_t k0;
    int64_t k1;
    uint32_t null_mask;
    int32_t payload;
};

static_assert(sizeof(Record) == 32, "HJTB record must be exactly 32 bytes");
static_assert(alignof(Record) == 8, "HJTB record must be naturally aligned");

struct Key {
    int64_t k0;
    int64_t k1;
};

enum class Mode { Inner, Left, Right, Full, Semi, Anti };

struct Options {
    std::string type_name;
    std::string left_path;
    std::string right_path;
    uint64_t budget_bytes = 0;
    bool bloom_enabled = false;
    bool force_external = false;
};

struct Result {
    bool ok = false;
    std::string mode_name;
    uint64_t total_rows = 0;
    uint64_t matched_rows = 0;
    uint64_t left_unmatched = 0;
    uint64_t right_unmatched = 0;
    uint64_t spilled_partitions = 0;
    uint64_t skew_fallbacks = 0;
    uint64_t sum_hash = 0;
    uint64_t xor_hash = 0;
    bool collect_rows = true;
    std::vector<std::array<int64_t, 4>> rows;
};

struct TempDir {
    std::string path;

    bool create() {
        const char* env_tmp = std::getenv("TMPDIR");
        std::string root = (env_tmp != nullptr && env_tmp[0] != '\0') ? env_tmp : "/tmp";
        if (root.back() != '/') root.push_back('/');
        std::string templ = root + "hjjoin-XXXXXX";
        std::vector<char> buffer(templ.begin(), templ.end());
        buffer.push_back('\0');
        char* created = ::mkdtemp(buffer.data());
        if (created == nullptr) return false;
        path = created;
        return true;
    }

    ~TempDir() {
        if (path.empty()) return;
        DIR* dir = ::opendir(path.c_str());
        if (dir != nullptr) {
            while (dirent* entry = ::readdir(dir)) {
                const std::string name = entry->d_name;
                if (name == "." || name == "..") continue;
                const std::string full = path + "/" + name;
                ::unlink(full.c_str());
            }
            ::closedir(dir);
        }
        ::rmdir(path.c_str());
    }
};

inline uint64_t mix64(uint64_t z) {
    z ^= z >> 30;
    z *= 0xbf58476d1ce4e5b9ULL;
    z ^= z >> 27;
    z *= 0x94d049bb133111ebULL;
    z ^= z >> 31;
    return z;
}

inline uint64_t row_out_hash(int64_t lid, int64_t rid, int32_t left_payload,
                             int32_t right_payload) {
    const uint64_t a = mix64(static_cast<uint64_t>(lid) ^ kHashConst1);
    const uint64_t b = mix64(static_cast<uint64_t>(rid) * kHashConst2 + kHashConst3);
    const uint64_t c = mix64(
        (static_cast<uint64_t>(static_cast<uint32_t>(left_payload)) << 32) |
        static_cast<uint64_t>(static_cast<uint32_t>(right_payload)));
    return a ^ b ^ c;
}

std::string hex64(uint64_t value) {
    static const char digits[] = "0123456789abcdef";
    std::string out(16, '0');
    for (int i = 15; i >= 0; --i) {
        out[static_cast<size_t>(i)] = digits[value & 0xFULL];
        value >>= 4;
    }
    return out;
}

bool parse_mode(const std::string& text, Mode& mode) {
    if (text == "INNER") mode = Mode::Inner;
    else if (text == "LEFT") mode = Mode::Left;
    else if (text == "RIGHT") mode = Mode::Right;
    else if (text == "FULL") mode = Mode::Full;
    else if (text == "SEMI") mode = Mode::Semi;
    else if (text == "ANTI") mode = Mode::Anti;
    else return false;
    return true;
}

bool parse_uint64(const std::string& text, uint64_t& value) {
    if (text.empty()) return false;
    uint64_t parsed = 0;
    for (char ch : text) {
        if (!std::isdigit(static_cast<unsigned char>(ch))) return false;
        const uint64_t digit = static_cast<uint64_t>(ch - '0');
        if (parsed > (std::numeric_limits<uint64_t>::max() - digit) / 10ULL) return false;
        parsed = parsed * 10ULL + digit;
    }
    value = parsed;
    return true;
}

Key key_of(const Record& row, uint32_t num_keys) {
    return Key{row.k0, num_keys == 2 ? row.k1 : 0};
}

bool key_is_null(const Record& row, uint32_t num_keys) {
    if ((row.null_mask & 1U) != 0) return true;
    return num_keys == 2 && (row.null_mask & 2U) != 0;
}

bool key_less(const Key& a, const Key& b) {
    if (a.k0 != b.k0) return a.k0 < b.k0;
    return a.k1 < b.k1;
}

bool key_equal(const Key& a, const Key& b) {
    return a.k0 == b.k0 && a.k1 == b.k1;
}

uint64_t key_hash(const Key& key) {
    uint64_t h = mix64(static_cast<uint64_t>(key.k0) ^ 0x243f6a8885a308d3ULL);
    h ^= mix64(static_cast<uint64_t>(key.k1) ^ 0x13198a2e03707344ULL + h);
    return h;
}

struct RecordKeyOrder {
    uint32_t num_keys = 1;

    bool operator()(const Record& a, const Record& b) const {
        const Key ka = key_of(a, num_keys);
        const Key kb = key_of(b, num_keys);
        if (key_less(ka, kb)) return true;
        if (key_less(kb, ka)) return false;
        if (a.id != b.id) return a.id < b.id;
        if (a.payload != b.payload) return a.payload < b.payload;
        return a.null_mask < b.null_mask;
    }
};

struct KeyLowerBound {
    uint32_t num_keys = 1;

    bool operator()(const Record& row, const Key& key) const {
        return key_less(key_of(row, num_keys), key);
    }
};

void emit_row(Result& result, int64_t left_id, int64_t right_id,
              int32_t left_payload, int32_t right_payload, unsigned kind) {
    ++result.total_rows;
    if (kind == 0) {
        ++result.matched_rows;
    } else if (kind == 1) {
        ++result.left_unmatched;
    } else {
        ++result.right_unmatched;
    }

    const uint64_t hash = row_out_hash(left_id, right_id, left_payload, right_payload);
    result.sum_hash += hash;
    result.xor_hash ^= hash;

    if (result.collect_rows) {
        if (result.rows.size() < 64) {
            result.rows.push_back({left_id, right_id,
                                   static_cast<int64_t>(left_payload),
                                   static_cast<int64_t>(right_payload)});
        } else {
            result.rows.clear();
            result.collect_rows = false;
        }
    }
}

void emit_null_left(const Record& row, Mode mode, Result& result) {
    if (mode == Mode::Left || mode == Mode::Full || mode == Mode::Anti) {
        emit_row(result, row.id, -1, row.payload, 0, 1);
    }
}

void emit_null_right(const Record& row, Mode mode, Result& result) {
    if (mode == Mode::Right || mode == Mode::Full) {
        emit_row(result, -1, row.id, 0, row.payload, 2);
    }
}

void finalize_small_rows(Result& result) {
    if (!result.collect_rows) return;
    std::sort(result.rows.begin(), result.rows.end(),
              [](const std::array<int64_t, 4>& a,
                 const std::array<int64_t, 4>& b) {
                  if (a[0] != b[0]) return a[0] < b[0];
                  if (a[1] != b[1]) return a[1] < b[1];
                  if (a[2] != b[2]) return a[2] < b[2];
                  return a[3] < b[3];
              });
}

bool read_header(const std::string& path, uint32_t& num_rows,
                 uint32_t& num_keys, uint64_t& file_bytes) {
    struct stat st {};
    if (::stat(path.c_str(), &st) != 0 || !S_ISREG(st.st_mode) || st.st_size < 16) {
        return false;
    }
    file_bytes = static_cast<uint64_t>(st.st_size);

    FILE* file = std::fopen(path.c_str(), "rb");
    if (file == nullptr) return false;

    uint8_t header[16] = {};
    const size_t got = std::fread(header, 1, sizeof(header), file);
    std::fclose(file);
    if (got != sizeof(header) || std::memcmp(header, kMagic, sizeof(kMagic)) != 0) {
        return false;
    }

    uint32_t rows = 0;
    uint32_t keys = 0;
    std::memcpy(&rows, header + 8, sizeof(rows));
    std::memcpy(&keys, header + 12, sizeof(keys));
    if (keys != 1 && keys != 2) return false;
    if (file_bytes != 16ULL + 32ULL * static_cast<uint64_t>(rows)) return false;

    num_rows = rows;
    num_keys = keys;
    return true;
}

bool load_records(const std::string& path, uint64_t count, std::vector<Record>& rows,
                  size_t start_offset = 0) {
    FILE* file = std::fopen(path.c_str(), "rb");
    if (file == nullptr) return false;
    std::vector<char> io_buffer(1U << 16);
    if (std::setvbuf(file, io_buffer.data(), _IOFBF, io_buffer.size()) != 0) {
        std::fclose(file);
        return false;
    }
    if (start_offset != 0 && std::fseek(file, static_cast<long>(start_offset), SEEK_SET) != 0) {
        std::fclose(file);
        return false;
    }

    rows.resize(static_cast<size_t>(count));
    if (count != 0) {
        const size_t read = std::fread(rows.data(), sizeof(Record),
                                       static_cast<size_t>(count), file);
        if (read != static_cast<size_t>(count)) {
            std::fclose(file);
            return false;
        }
    }
    return std::fclose(file) == 0;
}

class RecordReader {
public:
    bool open(const std::string& path, size_t start_offset = 0) {
        close();
        file_ = std::fopen(path.c_str(), "rb");
        if (file_ == nullptr) return false;
        buffer_.resize(1U << 16);
        if (std::setvbuf(file_, buffer_.data(), _IOFBF, buffer_.size()) != 0) return false;
        if (start_offset != 0 &&
            std::fseek(file_, static_cast<long>(start_offset), SEEK_SET) != 0) {
            close();
            return false;
        }
        return true;
    }

    bool read(Record& row) {
        return std::fread(&row, sizeof(Record), 1, file_) == 1;
    }

    void rewind() {
        if (file_ != nullptr) {
            ::clearerr(file_);
            (void)std::fseek(file_, 0, SEEK_SET);
        }
    }

    void close() {
        if (file_ != nullptr) {
            std::fclose(file_);
            file_ = nullptr;
        }
        buffer_.clear();
        buffer_.shrink_to_fit();
    }

    ~RecordReader() { close(); }

private:
    FILE* file_ = nullptr;
    std::vector<char> buffer_;
};

class RecordWriter {
public:
    bool open(const std::string& path) {
        close();
        file_ = std::fopen(path.c_str(), "wb");
        if (file_ == nullptr) return false;
        buffer_.resize(1U << 13);
        return std::setvbuf(file_, buffer_.data(), _IOFBF, buffer_.size()) == 0;
    }

    bool write(const Record& row) {
        return std::fwrite(&row, sizeof(Record), 1, file_) == 1;
    }

    bool close() {
        if (file_ == nullptr) return true;
        const int rc = std::fclose(file_);
        file_ = nullptr;
        buffer_.clear();
        buffer_.shrink_to_fit();
        return rc == 0;
    }

    ~RecordWriter() { close(); }

private:
    FILE* file_ = nullptr;
    std::vector<char> buffer_;
};

void process_sorted_groups(std::vector<Record>& left, std::vector<Record>& right,
                           uint32_t num_keys, Mode mode, Result& result) {
    std::sort(left.begin(), left.end(), RecordKeyOrder{num_keys});
    std::sort(right.begin(), right.end(), RecordKeyOrder{num_keys});

    size_t i = 0;
    size_t j = 0;
    while (i < left.size() || j < right.size()) {
        if (i == left.size()) {
            const Key rk = key_of(right[j], num_keys);
            size_t end = j + 1;
            while (end < right.size() && key_equal(key_of(right[end], num_keys), rk)) ++end;
            if (mode == Mode::Right || mode == Mode::Full) {
                for (size_t p = j; p < end; ++p) {
                    emit_row(result, -1, right[p].id, 0, right[p].payload, 2);
                }
            }
            j = end;
            continue;
        }
        if (j == right.size()) {
            const Key lk = key_of(left[i], num_keys);
            size_t end = i + 1;
            while (end < left.size() && key_equal(key_of(left[end], num_keys), lk)) ++end;
            if (mode == Mode::Left || mode == Mode::Full || mode == Mode::Anti) {
                for (size_t p = i; p < end; ++p) {
                    emit_row(result, left[p].id, -1, left[p].payload, 0, 1);
                }
            }
            i = end;
            continue;
        }

        const Key lk = key_of(left[i], num_keys);
        const Key rk = key_of(right[j], num_keys);
        const int compare = key_less(lk, rk) ? -1 : (key_less(rk, lk) ? 1 : 0);

        if (compare < 0) {
            size_t end = i + 1;
            while (end < left.size() && key_equal(key_of(left[end], num_keys), lk)) ++end;
            if (mode == Mode::Left || mode == Mode::Full || mode == Mode::Anti) {
                for (size_t p = i; p < end; ++p) {
                    emit_row(result, left[p].id, -1, left[p].payload, 0, 1);
                }
            }
            i = end;
        } else if (compare > 0) {
            size_t end = j + 1;
            while (end < right.size() && key_equal(key_of(right[end], num_keys), rk)) ++end;
            if (mode == Mode::Right || mode == Mode::Full) {
                for (size_t p = j; p < end; ++p) {
                    emit_row(result, -1, right[p].id, 0, right[p].payload, 2);
                }
            }
            j = end;
        } else {
            size_t left_end = i + 1;
            size_t right_end = j + 1;
            while (left_end < left.size() &&
                   key_equal(key_of(left[left_end], num_keys), lk)) {
                ++left_end;
            }
            while (right_end < right.size() &&
                   key_equal(key_of(right[right_end], num_keys), rk)) {
                ++right_end;
            }

            if (mode == Mode::Semi) {
                for (size_t p = i; p < left_end; ++p) {
                    emit_row(result, left[p].id, -1, left[p].payload, 0, 0);
                }
            } else if (mode != Mode::Anti) {
                for (size_t lp = i; lp < left_end; ++lp) {
                    for (size_t rp = j; rp < right_end; ++rp) {
                        emit_row(result, left[lp].id, right[rp].id,
                                 left[lp].payload, right[rp].payload, 0);
                    }
                }
            }

            i = left_end;
            j = right_end;
        }
    }
}

bool process_fast_partition(const std::string& left_path,
                            const std::string& right_path,
                            uint64_t left_count, uint64_t right_count,
                            uint32_t num_keys, Mode mode, Result& result) {
    std::vector<Record> left;
    std::vector<Record> right;
    if (!load_records(left_path, left_count, left) ||
        !load_records(right_path, right_count, right)) {
        return false;
    }
    process_sorted_groups(left, right, num_keys, mode, result);
    return true;
}

bool process_chunked_partition(const std::string& left_path,
                               const std::string& right_path,
                               uint64_t left_count, uint64_t right_count,
                               uint32_t num_keys, Mode mode,
                               uint64_t budget_bytes, Result& result) {
    (void)left_count;
    const size_t chunk_records = static_cast<size_t>(
        std::min<uint64_t>(8192ULL, std::max<uint64_t>(64ULL, budget_bytes / 256ULL)));

    RecordReader left_reader;
    RecordReader right_reader;
    if (!left_reader.open(left_path) || !right_reader.open(right_path)) return false;

    std::vector<unsigned char> right_matched;
    if (mode == Mode::Right || mode == Mode::Full) {
        right_matched.assign(static_cast<size_t>(right_count), 0);
    }

    std::vector<Record> block;
    block.reserve(chunk_records);

    while (true) {
        block.resize(chunk_records);
        size_t got = 0;
        while (got < chunk_records && left_reader.read(block[got])) ++got;
        block.resize(got);
        if (got == 0) break;

        std::sort(block.begin(), block.end(), RecordKeyOrder{num_keys});
        std::vector<unsigned char> left_matched(got, 0);

        right_reader.rewind();
        Record right{};
        uint64_t right_index = 0;

        while (right_reader.read(right)) {
            const Key right_key = key_of(right, num_keys);
            const KeyLowerBound comparator{num_keys};
            auto it = std::lower_bound(block.begin(), block.end(), right_key, comparator);

            if (it != block.end() && key_equal(key_of(*it, num_keys), right_key)) {
                const size_t begin = static_cast<size_t>(it - block.begin());
                size_t end = begin + 1;
                while (end < block.size() &&
                       key_equal(key_of(block[end], num_keys), right_key)) {
                    ++end;
                }

                if (mode == Mode::Semi) {
                    for (size_t p = begin; p < end; ++p) {
                        if (!left_matched[p]) {
                            emit_row(result, block[p].id, -1, block[p].payload, 0, 0);
                            left_matched[p] = 1;
                        }
                    }
                } else if (mode != Mode::Anti) {
                    for (size_t p = begin; p < end; ++p) {
                        emit_row(result, block[p].id, right.id,
                                 block[p].payload, right.payload, 0);
                        left_matched[p] = 1;
                    }
                    if (!right_matched.empty()) {
                        right_matched[static_cast<size_t>(right_index)] = 1;
                    }
                } else {
                    for (size_t p = begin; p < end; ++p) {
                        left_matched[p] = 1;
                    }
                }
            }
            ++right_index;
        }

        if (mode == Mode::Left || mode == Mode::Full || mode == Mode::Anti) {
            for (size_t p = 0; p < got; ++p) {
                if (!left_matched[p]) {
                    emit_row(result, block[p].id, -1, block[p].payload, 0, 1);
                }
            }
        }
    }

    if (!right_matched.empty()) {
        right_reader.rewind();
        Record right{};
        uint64_t index = 0;
        while (right_reader.read(right)) {
            if (!right_matched[static_cast<size_t>(index)]) {
                emit_row(result, -1, right.id, 0, right.payload, 2);
            }
            ++index;
        }
    }

    return true;
}

struct PartitionFiles {
    size_t partition_count = 0;
    std::string directory;
    std::vector<std::string> left_paths;
    std::vector<std::string> right_paths;
    std::vector<uint64_t> left_counts;
    std::vector<uint64_t> right_counts;
    std::vector<std::unique_ptr<RecordWriter>> left_writers;
    std::vector<std::unique_ptr<RecordWriter>> right_writers;
};

bool initialize_partition_files(size_t count, const std::string& directory,
                                PartitionFiles& files,
                                const std::string& file_prefix = "p") {
    files.partition_count = count;
    files.directory = directory;
    files.left_paths.resize(count);
    files.right_paths.resize(count);
    files.left_counts.assign(count, 0);
    files.right_counts.assign(count, 0);
    files.left_writers.resize(count);
    files.right_writers.resize(count);

    for (size_t p = 0; p < count; ++p) {
        files.left_paths[p] = directory + "/left." + file_prefix + "." +
                              std::to_string(p) + ".part";
        files.right_paths[p] = directory + "/right." + file_prefix + "." +
                               std::to_string(p) + ".part";
        files.left_writers[p] = std::make_unique<RecordWriter>();
        files.right_writers[p] = std::make_unique<RecordWriter>();
        if (!files.left_writers[p]->open(files.left_paths[p]) ||
            !files.right_writers[p]->open(files.right_paths[p])) {
            return false;
        }
    }
    return true;
}

bool close_partition_writers(PartitionFiles& files) {
    bool ok = true;
    for (auto& writer : files.left_writers) {
        if (writer && !writer->close()) ok = false;
        writer.reset();
    }
    for (auto& writer : files.right_writers) {
        if (writer && !writer->close()) ok = false;
        writer.reset();
    }
    return ok;
}

bool partition_side(const std::string& path, uint32_t num_keys, bool is_left,
                    PartitionFiles& files, Mode mode, Result& result) {
    RecordReader reader;
    if (!reader.open(path, 16)) return false;

    Record row{};
    while (reader.read(row)) {
        if (key_is_null(row, num_keys)) {
            if (is_left) emit_null_left(row, mode, result);
            else emit_null_right(row, mode, result);
            continue;
        }

        const Key key = key_of(row, num_keys);
        const size_t partition =
            static_cast<size_t>(key_hash(key) % files.partition_count);
        RecordWriter& writer = is_left ? *files.left_writers[partition]
                                      : *files.right_writers[partition];
        if (!writer.write(row)) return false;
        if (is_left) ++files.left_counts[partition];
        else ++files.right_counts[partition];
    }
    return true;
}

bool rehash_partition(const PartitionFiles& source, size_t source_partition,
                      size_t new_count, uint32_t num_keys,
                      PartitionFiles& target) {
    const std::string prefix = "r" + std::to_string(source_partition);
    if (!initialize_partition_files(new_count, source.directory, target, prefix)) {
        return false;
    }

    RecordReader left_reader;
    RecordReader right_reader;
    if (!left_reader.open(source.left_paths[source_partition]) ||
        !right_reader.open(source.right_paths[source_partition])) {
        return false;
    }

    Record row{};
    while (left_reader.read(row)) {
        const size_t q = static_cast<size_t>(
            key_hash(key_of(row, num_keys)) % new_count);
        if (!target.left_writers[q]->write(row)) return false;
        ++target.left_counts[q];
    }
    while (right_reader.read(row)) {
        const size_t q = static_cast<size_t>(
            key_hash(key_of(row, num_keys)) % new_count);
        if (!target.right_writers[q]->write(row)) return false;
        ++target.right_counts[q];
    }

    if (!close_partition_writers(target)) return false;
    (void)std::remove(source.left_paths[source_partition].c_str());
    (void)std::remove(source.right_paths[source_partition].c_str());
    return true;
}

bool process_initial_partition(const PartitionFiles& files, size_t partition,
                                uint32_t num_keys, const Options& options,
                                Result& result) {
    Mode mode;
    if (!parse_mode(options.type_name, mode)) return false;

    const uint64_t left_bytes = files.left_counts[partition] * sizeof(Record);
    const uint64_t right_bytes = files.right_counts[partition] * sizeof(Record);
    const uint64_t total_bytes = left_bytes + right_bytes;
    const uint64_t target_bytes = std::max<uint64_t>(4096, options.budget_bytes / 8);
    const uint64_t fast_limit = target_bytes * 2;

    if (total_bytes <= fast_limit) {
        return process_fast_partition(files.left_paths[partition],
                                      files.right_paths[partition],
                                      files.left_counts[partition],
                                      files.right_counts[partition],
                                      num_keys, mode, result);
    }

    size_t rehash_count = std::max<size_t>(
        files.partition_count * 2,
        static_cast<size_t>((total_bytes + fast_limit - 1) / fast_limit));
    rehash_count = std::min<size_t>(std::max<size_t>(rehash_count, 2), 128);

    PartitionFiles rehashed;
    if (!rehash_partition(files, partition, rehash_count, num_keys, rehashed)) {
        return false;
    }

    for (size_t q = 0; q < rehashed.partition_count; ++q) {
        const uint64_t sub_bytes =
            rehashed.left_counts[q] * sizeof(Record) +
            rehashed.right_counts[q] * sizeof(Record);

        if (sub_bytes <= fast_limit) {
            if (!process_fast_partition(rehashed.left_paths[q],
                                         rehashed.right_paths[q],
                                         rehashed.left_counts[q],
                                         rehashed.right_counts[q],
                                         num_keys, mode, result)) {
                return false;
            }
        } else {
            ++result.skew_fallbacks;
            if (!process_chunked_partition(rehashed.left_paths[q],
                                          rehashed.right_paths[q],
                                          rehashed.left_counts[q],
                                          rehashed.right_counts[q],
                                          num_keys, mode,
                                          options.budget_bytes, result)) {
                return false;
            }
        }
    }
    return true;
}

bool execute_join(const Options& options, Result& result) {
    result = Result{};
    result.mode_name = options.type_name;

    Mode mode;
    if (!parse_mode(options.type_name, mode)) return false;

    uint32_t left_rows = 0;
    uint32_t left_keys = 0;
    uint32_t right_rows = 0;
    uint32_t right_keys = 0;
    uint64_t left_file_bytes = 0;
    uint64_t right_file_bytes = 0;

    if (!read_header(options.left_path, left_rows, left_keys, left_file_bytes) ||
        !read_header(options.right_path, right_rows, right_keys, right_file_bytes)) {
        return false;
    }
    if (left_keys != right_keys) return false;

    const uint64_t left_data_bytes = static_cast<uint64_t>(left_rows) * sizeof(Record);
    const uint64_t right_data_bytes = static_cast<uint64_t>(right_rows) * sizeof(Record);
    const bool must_spill = options.force_external ||
                            left_data_bytes > options.budget_bytes ||
                            right_data_bytes > options.budget_bytes;

    if (!must_spill) {
        std::vector<Record> left;
        std::vector<Record> right;
        if (!load_records(options.left_path, left_rows, left, 16) ||
            !load_records(options.right_path, right_rows, right, 16)) {
            return false;
        }

        for (const Record& row : left) {
            if (key_is_null(row, left_keys)) emit_null_left(row, mode, result);
        }
        for (const Record& row : right) {
            if (key_is_null(row, right_keys)) emit_null_right(row, mode, result);
        }

        left.erase(std::remove_if(left.begin(), left.end(),
                                  [left_keys](const Record& row) {
                                      return key_is_null(row, left_keys);
                                  }),
                   left.end());
        right.erase(std::remove_if(right.begin(), right.end(),
                                   [right_keys](const Record& row) {
                                       return key_is_null(row, right_keys);
                                   }),
                    right.end());

        process_sorted_groups(left, right, left_keys, mode, result);
        finalize_small_rows(result);
        result.ok = true;
        return true;
    }

    TempDir temp_directory;
    if (!temp_directory.create()) return false;

    const uint64_t target_partition_bytes =
        std::max<uint64_t>(4096, options.budget_bytes / 8);
    const uint64_t largest_side_bytes =
        std::max(left_data_bytes, right_data_bytes);
    size_t partition_count = static_cast<size_t>(
        (largest_side_bytes + target_partition_bytes - 1) / target_partition_bytes);
    partition_count = std::min<size_t>(std::max<size_t>(partition_count, 1), 128);

    PartitionFiles files;
    files.directory = temp_directory.path;
    if (!initialize_partition_files(partition_count, temp_directory.path, files)) {
        return false;
    }

    if (!partition_side(options.left_path, left_keys, true, files, mode, result) ||
        !partition_side(options.right_path, right_keys, false, files, mode, result)) {
        return false;
    }
    if (!close_partition_writers(files)) return false;

    result.spilled_partitions = partition_count;
    for (size_t p = 0; p < partition_count; ++p) {
        if (!process_initial_partition(files, p, left_keys, options, result)) {
            return false;
        }
    }

    finalize_small_rows(result);
    result.ok = true;
    return true;
}

std::string join_result_json(const Result& result) {
    std::ostringstream out;
    out << "{\"ok\":true,\"join_type\":\"" << result.mode_name
        << "\",\"total_rows\":" << result.total_rows
        << ",\"matched_rows\":" << result.matched_rows
        << ",\"left_unmatched\":" << result.left_unmatched
        << ",\"right_unmatched\":" << result.right_unmatched
        << ",\"spilled_partitions\":" << result.spilled_partitions
        << ",\"skew_fallbacks\":" << result.skew_fallbacks
        << ",\"sum_hash\":\"" << hex64(result.sum_hash)
        << "\",\"xor_hash\":\"" << hex64(result.xor_hash) << '"';

    if (result.collect_rows) {
        out << ",\"rows\":[";
        for (size_t i = 0; i < result.rows.size(); ++i) {
            if (i != 0) out << ',';
            const auto& row = result.rows[i];
            out << '[' << row[0] << ',' << row[1] << ',' << row[2] << ',' << row[3] << ']';
        }
        out << ']';
    }
    out << "}\n";
    return out.str();
}

int print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

int run_script(const std::string& path) {
    std::ifstream input(path);
    if (!input) return print_invalid();

    std::string line;
    bool has_join = false;
    while (std::getline(input, line)) {
        const size_t comment = line.find('#');
        if (comment != std::string::npos) line.resize(comment);

        std::istringstream line_stream(line);
        std::string operation;
        if (!(line_stream >> operation)) continue;
        if (operation != "JOIN") return print_invalid();

        std::string type_name;
        std::string left_path;
        std::string right_path;
        std::string budget_text;
        std::string bloom_text;
        if (!(line_stream >> type_name >> left_path >> right_path >> budget_text)) {
            return print_invalid();
        }
        line_stream >> bloom_text;

        Mode mode;
        uint64_t budget = 0;
        if (!parse_mode(type_name, mode) || !parse_uint64(budget_text, budget) ||
            (!bloom_text.empty() && bloom_text != "0" && bloom_text != "1")) {
            return print_invalid();
        }

        Options options{type_name, left_path, right_path, budget,
                        bloom_text == "1", false};
        Result result;
        if (!execute_join(options, result)) return print_invalid();
        std::cout << join_result_json(result);
        has_join = true;
    }

    return has_join ? 0 : print_invalid();
}

uint64_t bench_next_random(uint64_t& state) {
    state += 0x9e3779b97f4a7c15ULL;
    uint64_t z = state;
    z ^= z >> 30;
    z *= 0xbf58476d1ce4e5b9ULL;
    z ^= z >> 27;
    z *= 0x94d049bb133111ebULL;
    z ^= z >> 31;
    return z;
}

bool write_bench_table(const std::string& path, bool is_left) {
    constexpr uint32_t kNumKeys = 2;
    const uint32_t row_count = is_left ? 250000U : 100000U;

    FILE* file = std::fopen(path.c_str(), "wb");
    if (file == nullptr) return false;

    uint8_t header[16] = {};
    std::memcpy(header, kMagic, sizeof(kMagic));
    std::memcpy(header + 8, &row_count, sizeof(row_count));
    std::memcpy(header + 12, &kNumKeys, sizeof(kNumKeys));
    if (std::fwrite(header, 1, sizeof(header), file) != sizeof(header)) {
        std::fclose(file);
        return false;
    }

    uint64_t random_state = is_left ? 0x123456789abcdef0ULL : 0x0fedcba987654321ULL;
    for (uint32_t i = 0; i < row_count; ++i) {
        Record row{};
        if (is_left) {
            row.id = static_cast<int64_t>(i) + 1;
            const uint64_t hotspot_roll = bench_next_random(random_state) % 100ULL;
            if (hotspot_roll < 90ULL) {
                row.k0 = 1;
                row.k1 = 7;
            } else {
                row.k0 = static_cast<int64_t>(2 + bench_next_random(random_state) % 1999ULL);
                row.k1 = static_cast<int64_t>(bench_next_random(random_state) % 10ULL);
            }
            if (i % 73U == 0) row.null_mask |= 1U;
            if (i % 131U == 0) row.null_mask |= 2U;
            row.payload = static_cast<int32_t>(
                (static_cast<uint64_t>(i) * 2654435761ULL + 12345ULL) % 100000ULL);
        } else {
            row.id = static_cast<int64_t>(i) + 1000001;
            if (i < 12U) {
                row.k0 = 1;
                row.k1 = 7;
            } else {
                row.k0 = static_cast<int64_t>(2 + bench_next_random(random_state) % 5000ULL);
                row.k1 = static_cast<int64_t>(bench_next_random(random_state) % 10ULL);
            }
            if (i % 97U == 0) row.null_mask |= 1U;
            if (i % 199U == 0) row.null_mask |= 2U;
            row.payload = static_cast<int32_t>(
                (static_cast<uint64_t>(i) * 2246822519ULL + 67890ULL) % 100000ULL);
        }

        if (std::fwrite(&row, sizeof(Record), 1, file) != 1) {
            std::fclose(file);
            return false;
        }
    }

    return std::fclose(file) == 0;
}

int run_bench() {
    const auto start_time = std::chrono::steady_clock::now();

    TempDir temp_directory;
    if (!temp_directory.create()) {
        std::cout << "{\"ok\":false,\"rows\":350000,\"seconds\":0.000000}\n";
        return 1;
    }

    const std::string left_path = temp_directory.path + "/bench-left.hjtb";
    const std::string right_path = temp_directory.path + "/bench-right.hjtb";
    if (!write_bench_table(left_path, true) || !write_bench_table(right_path, false)) {
        std::cout << "{\"ok\":false,\"rows\":350000,\"seconds\":0.000000}\n";
        return 1;
    }

    constexpr uint64_t kBenchBudget = 16ULL * 1024ULL * 1024ULL;
    Options options{"INNER", left_path, right_path, kBenchBudget, true, true};
    Result result;
    const bool ok = execute_join(options, result);

    const auto end_time = std::chrono::steady_clock::now();
    const double seconds =
        std::chrono::duration<double>(end_time - start_time).count();

    struct rusage usage {};
    uint64_t peak_rss_bytes = 0;
    if (::getrusage(RUSAGE_SELF, &usage) == 0) {
#if defined(__APPLE__)
        peak_rss_bytes = static_cast<uint64_t>(usage.ru_maxrss);
#else
        peak_rss_bytes = static_cast<uint64_t>(usage.ru_maxrss) * 1024ULL;
#endif
    }

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"rows\":350000"
              << ",\"seconds\":" << std::to_string(seconds)
              << ",\"peak_rss_bytes\":" << peak_rss_bytes
              << ",\"peak_rss_mib\":" << (static_cast<double>(peak_rss_bytes) /
                                          (1024.0 * 1024.0))
              << ",\"mem_budget_bytes\":" << kBenchBudget
              << ",\"join_type\":\"INNER\""
              << ",\"total_rows\":" << result.total_rows
              << ",\"matched_rows\":" << result.matched_rows
              << ",\"left_unmatched\":" << result.left_unmatched
              << ",\"right_unmatched\":" << result.right_unmatched
              << ",\"spilled_partitions\":" << result.spilled_partitions
              << ",\"skew_fallbacks\":" << result.skew_fallbacks
              << ",\"sum_hash\":\"" << hex64(result.sum_hash) << '"'
              << ",\"xor_hash\":\"" << hex64(result.xor_hash) << '"'
              << "}\n";

    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc == 3) return run_script(argv[2]);
    if (mode == "bench" && argc == 2) return run_bench();
    return 2;
}
