#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <locale>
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
#include <unistd.h>

namespace {
namespace fs = std::filesystem;
using I64 = std::int64_t;
using U64 = std::uint64_t;
using U32 = std::uint32_t;
using Bytes = std::vector<std::uint8_t>;
constexpr U64 sign_bit = U64{1} << 63;
constexpr I64 min_time = std::numeric_limits<I64>::min();
constexpr unsigned header_size = 32;
constexpr unsigned max_sid = 1024;
constexpr unsigned max_block_points = 4096;
constexpr U64 max_block_gap = (U64{1} << 31) - 1;  // 过大时间差在新块重新起始

static_assert(sizeof(double) == sizeof(U64) && std::numeric_limits<double>::is_iec559);

struct Point {
    I64 time;
    U64 bits;
};
using Points = std::vector<Point>;
using View = std::shared_ptr<const Points>;
using Snapshot = std::map<std::string, View>;
const View empty_view = std::make_shared<const Points>();

U64 bits_of(double value) {
    U64 bits;
    std::memcpy(&bits, &value, sizeof bits);
    return bits;
}

double value_of(U64 bits) {
    double value;
    std::memcpy(&value, &bits, sizeof value);
    return value;
}

I64 as_signed(U64 bits) {
    I64 value;
    std::memcpy(&value, &bits, sizeof value);
    return value;
}

I64 signed_bits(U64 bits) {
    if (bits < sign_bit) return static_cast<I64>(bits);
    return min_time + static_cast<I64>(bits - sign_bit);
}

U64 ordered(I64 time) { return static_cast<U64>(time) ^ sign_bit; }
I64 timestamp(U64 order) { return signed_bits(order ^ sign_bit); }

bool valid_sid(const std::string& sid) {
    if (sid.empty() || sid.size() > max_sid) return false;
    for (std::size_t i = 0; i < sid.size();) {
        unsigned c = static_cast<unsigned char>(sid[i++]);
        if (c < 0x80) {
            if (c <= 0x20 || c == 0x7f) return false;
            continue;
        }
        if (c < 0xc2 || c > 0xf4) return false;
        unsigned more = c < 0xe0 ? 1 : c < 0xf0 ? 2 : 3;
        if (i + more > sid.size()) return false;
        unsigned first = static_cast<unsigned char>(sid[i]);
        if ((c == 0xe0 && first < 0xa0) || (c == 0xed && first > 0x9f) ||
            (c == 0xf0 && first < 0x90) || (c == 0xf4 && first > 0x8f)) return false;
        while (more--) {
            if ((static_cast<unsigned char>(sid[i++]) & 0xc0) != 0x80) return false;
        }
    }
    return true;
}

void put_le(std::uint8_t* dst, U64 value, unsigned size) {
    for (unsigned i = 0; i < size; ++i) {
        dst[i] = static_cast<std::uint8_t>(value);
        value >>= 8;
    }
}

U64 get_le(const std::uint8_t* src, unsigned size) {
    U64 value = 0;
    while (size) value = (value << 8) | src[--size];
    return value;
}

U32 crc(const std::uint8_t* block, std::size_t size) {
    static const auto table = [] {
        std::array<U32, 256> entries{};
        for (unsigned i = 0; i < entries.size(); ++i) {
            U32 rest = i;
            for (unsigned bit = 0; bit < 8; ++bit)
                rest = (rest >> 1) ^ (rest & 1 ? 0xedb88320u : 0);
            entries[i] = rest;
        }
        return entries;
    }();
    U32 state = 0xffffffffu;
    for (unsigned i = 0; i < 28; ++i) state = (state >> 8) ^ table[(state ^ block[i]) & 255];
    for (std::size_t i = header_size; i < size; ++i)
        state = (state >> 8) ^ table[(state ^ block[i]) & 255];
    return ~state;
}

[[noreturn]] void io_error(const char* action) {
    throw std::system_error(errno, std::generic_category(), action);
}

class File {
public:
    explicit File(const fs::path& path, int flags) : fd_(::open(path.c_str(), flags, 0666)) {
        if (fd_ < 0) io_error("open");
    }
    ~File() { ::close(fd_); }
    File(const File&) = delete;
    File& operator=(const File&) = delete;

    void write(const Bytes& bytes) const {
        std::size_t pos = 0;
        while (pos < bytes.size()) {
            auto n = ::write(fd_, bytes.data() + pos, bytes.size() - pos);
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) io_error("write");
            pos += static_cast<std::size_t>(n);
        }
    }

    void sync() const {
        while (::fsync(fd_) != 0) {
            if (errno != EINTR) io_error("fsync");
        }
    }

    void truncate(U64 length) const {
        if (::ftruncate(fd_, static_cast<off_t>(length)) != 0) io_error("ftruncate");
    }

    void flip(U64 offset) const {
        std::uint8_t byte;
        if (::pread(fd_, &byte, 1, static_cast<off_t>(offset)) != 1) io_error("pread");
        byte ^= 1;
        if (::pwrite(fd_, &byte, 1, static_cast<off_t>(offset)) != 1) io_error("pwrite");
    }

private:
    int fd_;
};

void clip(const fs::path& path, U64 size) {
    File file(path, O_WRONLY);
    file.truncate(size);
    file.sync();
}

struct DiskState {
    U64 bytes = 0;
    U64 blocks = 0;
    U64 last = 0;
};

void write_header(Bytes& bytes, std::size_t start, const std::string& sid,
                  const Point* points, std::size_t count) {
    auto* header = bytes.data() + start;
    U64 size = bytes.size() - start;
    std::memcpy(header, "TSG1", 4);
    put_le(header + 4, size, 4);
    put_le(header + 8, sid.size(), 2);
    put_le(header + 10, count, 2);
    put_le(header + 12, static_cast<U64>(points[0].time), 8);
    put_le(header + 20, static_cast<U64>(points[count - 1].time), 8);
    put_le(header + 28, crc(header, size), 4);
}

// MSB-first bitstream writer; finish() pads with zero bits to the byte boundary.
class BitWriter {
public:
    explicit BitWriter(Bytes& out) : out_(out) {}

    void write(U64 value, unsigned count) {
        if (!count) return;
        if (count < 64) value &= (U64{1} << count) - 1;
        while (count) {
            unsigned space = 64 - used_;
            unsigned take = count < space ? count : space;
            acc_ |= (value >> (count - take)) << (space - take);
            used_ += take;
            count -= take;
            if (count) value &= (U64{1} << count) - 1;
            while (used_ >= 8) {
                out_.push_back(static_cast<std::uint8_t>(acc_ >> 56));
                acc_ <<= 8;
                used_ -= 8;
            }
        }
    }

    void finish() {
        if (used_) {
            out_.push_back(static_cast<std::uint8_t>(acc_ >> 56));
            acc_ = 0;
            used_ = 0;
        }
    }

private:
    Bytes& out_;
    U64 acc_ = 0;
    unsigned used_ = 0;
};

struct DecodeError : std::exception {};

class BitReader {
public:
    BitReader(const std::uint8_t* data, std::size_t size) : data_(data), bits_(size * 8) {}

    U64 read(unsigned count) {
        if (count > bits_) throw DecodeError{};
        bits_ -= count;
        U64 result = 0;
        while (count) {
            unsigned take = std::min(count, 8 - off_);
            result = (result << take) |
                     ((data_[pos_] >> (8 - off_ - take)) & ((1u << take) - 1));
            off_ += take;
            if (off_ == 8) {
                off_ = 0;
                ++pos_;
            }
            count -= take;
        }
        return result;
    }

private:
    const std::uint8_t* data_;
    std::size_t bits_;
    std::size_t pos_ = 0;
    unsigned off_ = 0;
};

U64 zigzag(U64 delta) { return (delta << 1) ^ (U64{0} - (delta >> 63)); }
U64 unzigzag(U64 coded) { return (coded >> 1) ^ (U64{0} - (coded & 1)); }

void write_varint(BitWriter& writer, U64 value) {
    while (true) {
        U64 byte = value & 0x7f;
        value >>= 7;
        writer.write(byte | (value ? 0x80 : 0), 8);
        if (!value) return;
    }
}

U64 read_varint(BitReader& reader) {
    U64 result = 0;
    unsigned shift = 0;
    while (true) {
        U64 byte = reader.read(8);
        U64 payload = byte & 0x7f;
        if (shift == 63 && payload > 1) throw DecodeError{};
        result |= payload << shift;
        if (!(byte & 0x80)) return result;
        shift += 7;
        if (shift > 63) throw DecodeError{};
    }
}

// Gorilla value-XOR window, restarted per block.
struct ValueWindow {
    unsigned leading = 0;
    unsigned significant = 0;
};

void write_value(BitWriter& writer, U64 previous, U64 current, ValueWindow& window) {
    U64 xored = current ^ previous;
    if (!xored) {
        writer.write(0, 1);
        return;
    }
    unsigned leading = static_cast<unsigned>(__builtin_clzll(xored));
    unsigned trailing = static_cast<unsigned>(__builtin_ctzll(xored));
    unsigned window_trailing = 64 - window.leading - window.significant;
    if (window.significant && leading >= window.leading && trailing >= window_trailing) {
        writer.write(2, 2);  // 10: reuse previous window
        writer.write(xored >> window_trailing, window.significant);
        return;
    }
    unsigned capped = leading > 31 ? 31 : leading;
    unsigned length = 64 - capped - trailing;
    writer.write(3, 2);  // 11: new window
    writer.write(capped, 5);
    writer.write(length - 1, 6);
    writer.write(xored >> trailing, length);
    window.leading = capped;
    window.significant = length;
}

U64 read_value(BitReader& reader, U64 previous, ValueWindow& window) {
    if (!reader.read(1)) return previous;
    U64 xored;
    if (!reader.read(1)) {
        if (!window.significant || window.leading + window.significant > 64)
            throw DecodeError{};
        xored = reader.read(window.significant) << (64 - window.leading - window.significant);
    } else {
        unsigned leading = static_cast<unsigned>(reader.read(5));
        unsigned length = static_cast<unsigned>(reader.read(6)) + 1;
        if (leading + length > 64) throw DecodeError{};
        xored = reader.read(length) << (64 - leading - length);
        window.leading = leading;
        window.significant = length;
    }
    return previous ^ xored;
}

// Delta-of-delta buckets; the positive half boundary is included, payloads wrap by width.
void write_dod(BitWriter& writer, U64 dod) {
    I64 value = as_signed(dod);
    if (value == 0) {
        writer.write(0, 1);
    } else if (value >= -63 && value <= 64) {
        writer.write(2, 2);
        writer.write(dod & 0x7f, 7);
    } else if (value >= -255 && value <= 256) {
        writer.write(6, 3);
        writer.write(dod & 0x1ff, 9);
    } else if (value >= -2047 && value <= 2048) {
        writer.write(14, 4);
        writer.write(dod & 0xfff, 12);
    } else {
        writer.write(15, 4);
        writer.write(dod, 64);
    }
}

U64 unwrap(U64 payload, U64 half, U64 width) {
    return payload <= half ? payload : payload - width;
}

void encode_block(Bytes& bytes, DiskState& disk, const std::string& sid,
                  const Point* points, std::size_t count) {
    std::size_t start = bytes.size();
    disk.last = disk.bytes + start;
    ++disk.blocks;
    bytes.resize(bytes.size() + header_size);
    bytes.insert(bytes.end(), sid.begin(), sid.end());
    BitWriter writer(bytes);
    writer.write(static_cast<U64>(points[0].time), 64);
    writer.write(points[0].bits, 64);
    ValueWindow window;
    if (count > 1) {
        U64 previous_time = static_cast<U64>(points[0].time);
        U64 previous_delta = static_cast<U64>(points[1].time) - previous_time;
        write_varint(writer, zigzag(previous_delta));
        write_value(writer, points[0].bits, points[1].bits, window);
        previous_time = static_cast<U64>(points[1].time);
        U64 previous_value = points[1].bits;
        for (std::size_t k = 2; k < count; ++k) {
            U64 time = static_cast<U64>(points[k].time);
            U64 delta = time - previous_time;
            write_dod(writer, delta - previous_delta);
            write_value(writer, previous_value, points[k].bits, window);
            previous_time = time;
            previous_delta = delta;
            previous_value = points[k].bits;
        }
    }
    writer.finish();
    write_header(bytes, start, sid, points, count);
}

// Split strictly increasing points into blocks of at most 4096 points; a gap
// beyond max_block_gap restarts at a fresh block.
void encode_points(Bytes& bytes, DiskState& disk, const std::string& sid,
                   const Point* points, std::size_t count) {
    std::size_t i = 0;
    while (i < count) {
        std::size_t j = i + 1;
        while (j < count && j - i < max_block_points &&
               static_cast<U64>(points[j].time) - static_cast<U64>(points[j - 1].time) <=
                   max_block_gap)
            ++j;
        encode_block(bytes, disk, sid, points + i, j - i);
        i = j;
    }
}

bool decode_block(const Bytes& block, std::string& sid, Points& out) {
    try {
        unsigned sid_size = static_cast<unsigned>(get_le(block.data() + 8, 2));
        unsigned count = static_cast<unsigned>(get_le(block.data() + 10, 2));
        if (!count) return false;
        sid.assign(reinterpret_cast<const char*>(block.data() + header_size), sid_size);
        BitReader reader(block.data() + header_size + sid_size,
                         block.size() - header_size - sid_size);
        out.clear();
        out.reserve(count);
        U64 time = reader.read(64);
        U64 value = reader.read(64);
        out.push_back({as_signed(time), value});
        ValueWindow window;
        U64 previous_time = time, previous_value = value, previous_delta = 0;
        for (unsigned k = 1; k < count; ++k) {
            U64 delta;
            if (k == 1) {
                delta = unzigzag(read_varint(reader));
            } else {
                U64 dod;
                if (!reader.read(1)) dod = 0;
                else if (!reader.read(1)) dod = unwrap(reader.read(7), 64, 128);
                else if (!reader.read(1)) dod = unwrap(reader.read(9), 256, 512);
                else if (!reader.read(1)) dod = unwrap(reader.read(12), 2048, 4096);
                else dod = reader.read(64);
                delta = previous_delta + dod;
            }
            time = previous_time + delta;
            value = read_value(reader, previous_value, window);
            if (as_signed(time) <= as_signed(previous_time)) return false;
            out.push_back({as_signed(time), value});
            previous_time = time;
            previous_value = value;
            previous_delta = delta;
        }
        if (get_le(block.data() + 12, 8) != static_cast<U64>(out.front().time)) return false;
        if (get_le(block.data() + 20, 8) != static_cast<U64>(out.back().time)) return false;
        return true;
    } catch (const DecodeError&) {
        return false;
    }
}

void dedup_last(Points& points) {
    auto out = points.begin();
    for (auto it = points.begin(); it != points.end();) {
        auto next = it + 1;
        while (next != points.end() && next->time == it->time) ++next;
        *out++ = *(next - 1);  // 同一时戳以最后一次写入为准
        it = next;
    }
    points.erase(out, points.end());
}

void merge_into(Points& base, const Point* begin, const Point* end) {
    Points add(begin, end);
    std::stable_sort(add.begin(), add.end(),
                     [](const Point& a, const Point& b) { return a.time < b.time; });
    dedup_last(add);
    base.insert(base.end(), add.begin(), add.end());
    std::inplace_merge(base.begin(), base.end() - add.size(), base.end(),
                       [](const Point& a, const Point& b) { return a.time < b.time; });
    dedup_last(base);
}

class Store {
public:
    explicit Store(fs::path directory)
        : directory_(std::move(directory)), path_(directory_ / "series.tsb") {
        fs::create_directories(directory_);
        File(path_, O_WRONLY | O_CREAT);
        recover();
    }

    void append(const std::string& sid, Point point) { append(sid, &point, &point + 1); }

    void append(const std::string& sid, const Point* begin, const Point* end) {
        if (begin == end) return;
        std::lock_guard<std::mutex> lock(mutex_);
        auto& series = series_[sid];
        if (series.all.use_count() != 1) series.all = std::make_shared<Points>(*series.all);
        merge_into(*series.all, begin, end);
        merge_into(series.dirty, begin, end);
    }

    View view(const std::string& sid) const {
        std::lock_guard<std::mutex> lock(mutex_);
        auto it = series_.find(sid);
        return it == series_.end() ? empty_view : it->second.all;
    }

    Snapshot snapshot() const {
        std::lock_guard<std::mutex> lock(mutex_);
        Snapshot copy;
        for (auto& [sid, series] : series_) copy.emplace(sid, series.all);
        return copy;
    }

    void flush() {
        std::lock_guard<std::mutex> lock(mutex_);
        auto durable = disk_;
        Bytes bytes;
        std::vector<Points*> pending;
        for (auto& [sid, series] : series_) {
            if (series.dirty.empty()) continue;
            encode_points(bytes, durable, sid, series.dirty.data(), series.dirty.size());
            pending.push_back(&series.dirty);
        }
        if (bytes.empty()) return;
        File file(path_, O_WRONLY | O_APPEND);
        file.write(bytes);
        file.sync();
        durable.bytes += bytes.size();
        disk_ = durable;
        for (auto* dirty : pending) dirty->clear();
    }

    void compact() {
        std::lock_guard<std::mutex> lock(mutex_);
        const fs::path temporary = directory_ / "series.tsb.compact";
        DiskState durable;
        {
            File file(temporary, O_WRONLY | O_CREAT | O_TRUNC);
            Bytes bytes;
            for (auto& [sid, series] : series_) {
                encode_points(bytes, durable, sid, series.all->data(), series.all->size());
                if (bytes.size() >= (std::size_t{1} << 20)) {
                    file.write(bytes);
                    durable.bytes += bytes.size();
                    bytes.clear();
                }
            }
            if (!bytes.empty()) {
                file.write(bytes);
                durable.bytes += bytes.size();
            }
            file.sync();
        }
        fs::rename(temporary, path_);
        disk_ = durable;
        for (auto& entry : series_) entry.second.dirty.clear();
    }

    void crash_truncate(U64 bytes) {
        std::lock_guard<std::mutex> lock(mutex_);
        clip(path_, disk_.bytes - std::min(bytes, disk_.bytes));
        recover();
    }

    void crash_corrupt() {
        std::lock_guard<std::mutex> lock(mutex_);
        if (disk_.blocks) {
            File file(path_, O_RDWR);
            file.flip(disk_.last + 28);
            file.sync();
        }
        recover();
    }

    DiskState disk() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return disk_;
    }

private:
    struct Series {
        std::shared_ptr<Points> all = std::make_shared<Points>();
        Points dirty;
    };

    void recover() {
        series_.clear();
        disk_ = {};
        auto size = fs::file_size(path_);
        std::ifstream in(path_, std::ios::binary);
        if (!in) throw std::runtime_error("open series file for reading");
        std::map<std::string, Points> loaded;
        Bytes block;
        while (size - disk_.bytes >= header_size) {
            block.resize(header_size);
            if (!in.read(reinterpret_cast<char*>(block.data()), header_size)) break;
            unsigned sid_size = static_cast<unsigned>(get_le(block.data() + 8, 2));
            unsigned count = static_cast<unsigned>(get_le(block.data() + 10, 2));
            auto length = get_le(block.data() + 4, 4);
            if (std::memcmp(block.data(), "TSG1", 4) != 0 || sid_size == 0 ||
                sid_size > max_sid || count == 0 || count > max_block_points ||
                length < header_size + sid_size + 16 || length > size - disk_.bytes)
                break;
            block.resize(length);
            if (!in.read(reinterpret_cast<char*>(block.data() + header_size),
                         length - header_size))
                break;
            if (crc(block.data(), block.size()) != get_le(block.data() + 28, 4)) break;
            std::string sid;
            Points points;
            if (!decode_block(block, sid, points)) break;
            auto& dst = loaded[sid];
            dst.insert(dst.end(), points.begin(), points.end());
            disk_.last = disk_.bytes;
            disk_.bytes += length;
            ++disk_.blocks;
        }
        if (disk_.bytes != size) clip(path_, disk_.bytes);  // 截净从第一个坏块开始的尾部
        for (auto& [sid, points] : loaded) {
            std::stable_sort(points.begin(), points.end(),
                             [](const Point& a, const Point& b) { return a.time < b.time; });
            dedup_last(points);
            series_[sid].all = std::make_shared<Points>(std::move(points));
        }
    }

    fs::path directory_;
    fs::path path_;
    std::map<std::string, Series> series_;
    DiskState disk_;
    mutable std::mutex mutex_;
};

struct Window {
    I64 lo;
    std::optional<I64> hi;
};

struct Bucket {
    I64 start;
    U64 count;
    double min;
    double max;
    double sum;
    double avg;
};

struct Accumulator {
    U64 count = 0;
    double low = 0;
    double high = 0;
    double sum = 0;
    double correction = 0;
};

void accumulate(Accumulator& acc, double value) {
    if (!acc.count) {
        acc.low = acc.high = value;
    } else {
        // 零的最小值优先为负零，最大值优先为正零
        if (value < acc.low || (value == 0 && acc.low == 0 && std::signbit(value)))
            acc.low = value;
        if (value > acc.high || (value == 0 && acc.high == 0 && !std::signbit(value)))
            acc.high = value;
    }
    ++acc.count;
    // Neumaier 补偿累加
    double total = acc.sum + value;
    if (std::fabs(acc.sum) >= std::fabs(value))
        acc.correction += (acc.sum - total) + value;
    else
        acc.correction += (value - total) + acc.sum;
    acc.sum = total;
}

std::vector<Bucket> downsample(const Points& points, const Window& window, U64 width) {
    std::vector<Bucket> buckets;
    U64 base = ordered(window.lo);
    auto it = std::lower_bound(points.begin(), points.end(), window.lo,
                               [](const Point& point, I64 time) { return point.time < time; });
    Accumulator acc;
    I64 start = 0;
    bool open = false;
    auto seal = [&] {
        if (!open) return;
        double total = acc.sum + acc.correction;
        buckets.push_back(Bucket{start, acc.count, acc.low, acc.high, total,
                                 total / static_cast<double>(acc.count)});
    };
    for (; it != points.end(); ++it) {
        if (window.hi && it->time >= *window.hi) break;
        I64 bucket_start = timestamp(base + ((ordered(it->time) - base) / width) * width);
        if (!open || bucket_start != start) {
            seal();
            open = true;
            start = bucket_start;
            acc = Accumulator{};
        }
        accumulate(acc, value_of(it->bits));
    }
    seal();
    return buckets;
}

class Digest {
public:
    void add(Point point) {
        word(static_cast<U64>(point.time));
        word(point.bits);
    }

    std::string hex() const {
        std::ostringstream out;
        out << std::hex << std::setw(16) << std::setfill('0') << hash_;
        return out.str();
    }

private:
    void word(U64 value) {
        for (unsigned i = 0; i < 8; ++i) {
            hash_ = (hash_ ^ (value & 255)) * 1099511628211ULL;
            value >>= 8;
        }
    }

    U64 hash_ = 14695981039346656037ULL;
};

void json_string(const std::string& text) {
    std::cout << '"';
    for (char c : text) {
        if (c == '"' || c == '\\') std::cout << '\\';
        std::cout << c;
    }
    std::cout << '"';
}

void json_double(double value) {
    if (!std::isfinite(value)) std::cout << "null";
    else if (value == 0 && std::signbit(value)) std::cout << "-0.0";
    else std::cout << value;
}

void query(Store& store, const std::string& sid, const Window& window) {
    auto points = store.view(sid);
    auto begin = std::lower_bound(points->begin(), points->end(), window.lo,
                                  [](const Point& point, I64 time) { return point.time < time; });
    auto end = begin;
    while (end != points->end() && (!window.hi || end->time < *window.hi)) ++end;
    std::cout << "{\"op\":\"query\",\"sid\":";
    json_string(sid);
    std::cout << ",\"count\":" << (end - begin) << ",\"points\":[";
    Digest digest;
    bool first = true;
    for (auto it = begin; it != end; ++it) {
        if (!first) std::cout << ',';
        first = false;
        std::cout << '[' << it->time << ',';
        json_double(value_of(it->bits));
        std::cout << ']';
        digest.add(*it);
    }
    std::cout << "],\"digest\":\"" << digest.hex() << "\"}\n";
}

void print_buckets(const char* op, const std::string& snap, const std::string& sid,
                   const Points& points, const Window& window, U64 width) {
    std::cout << "{\"op\":\"" << op << "\",\"sid\":";
    json_string(sid);
    if (!snap.empty()) {
        std::cout << ",\"snap\":";
        json_string(snap);
    }
    std::cout << ",\"buckets\":[";
    bool first = true;
    for (auto bucket : downsample(points, window, width)) {
        if (!first) std::cout << ',';
        first = false;
        std::cout << "{\"bucket_start\":" << bucket.start << ",\"count\":" << bucket.count << ",\"min\":";
        json_double(bucket.min);
        std::cout << ",\"max\":";
        json_double(bucket.max);
        std::cout << ",\"sum\":";
        json_double(bucket.sum);
        std::cout << ",\"avg\":";
        json_double(bucket.avg);
        std::cout << '}';
    }
    std::cout << "]}\n";
}

double bits_per_sample(U64 bytes, U64 count) {
    return count ? 8.0 * static_cast<double>(bytes) / static_cast<double>(count) : 0.0;
}

void stats(Store& store) {
    auto snapshot = store.snapshot();
    auto disk = store.disk();
    U64 count = 0;
    for (auto& entry : snapshot) count += entry.second->size();
    std::cout << "{\"op\":\"stats\",\"total_points\":" << count << ",\"blocks\":" << disk.blocks
              << ",\"raw_bytes\":" << count * 16 << ",\"disk_bytes\":" << disk.bytes
              << ",\"bits_per_sample\":" << bits_per_sample(disk.bytes, count)
              << ",\"series_count\":" << snapshot.size() << "}\n";
}

std::string token(std::istringstream& args) {
    std::string value;
    if (!(args >> value)) throw std::runtime_error("missing argument");
    return value;
}

void end_args(std::istringstream& args) {
    std::string extra;
    if (args >> extra) throw std::runtime_error("unexpected argument");
}

std::string name(std::istringstream& args) {
    auto value = token(args);
    if (!valid_sid(value)) throw std::runtime_error("invalid name");
    return value;
}

I64 parse_time(const std::string& value) {
    std::size_t used = 0;
    I64 result = std::stoll(value, &used, 10);
    if (used != value.size()) throw std::runtime_error("invalid timestamp");
    return result;
}

U64 parse_size(std::istringstream& args) {
    auto value = token(args);
    if (value[0] == '-') throw std::runtime_error("negative size");
    std::size_t used = 0;
    U64 result = std::stoull(value, &used, 10);
    if (used != value.size()) throw std::runtime_error("invalid size");
    return result;
}

U64 parse_value(std::istringstream& args) {
    auto value = token(args);
    char* end = nullptr;
    double result = std::strtod(value.c_str(), &end);
    if (end != value.data() + value.size() || !std::isfinite(result))
        throw std::runtime_error("value must be finite binary64");
    return bits_of(result);
}

Window parse_window(std::istringstream& args) {
    I64 low = parse_time(token(args));
    auto high = token(args);
    return {low, high == "*" ? std::nullopt : std::optional<I64>(parse_time(high))};
}

void script(const fs::path& db, const fs::path& operations) {
    std::ifstream script_input(operations);
    if (!script_input) throw std::runtime_error("cannot open script");
    Store store(db);
    std::map<std::string, Snapshot> snapshots;
    std::string line;
    unsigned number = 0;
    while (std::getline(script_input, line)) {
        ++number;
        std::istringstream args(line);
        std::string command;
        if (!(args >> command) || command[0] == '#') continue;
        try {
            if (command == "APPEND") {
                auto sid = name(args);
                I64 time = parse_time(token(args));
                U64 bits = parse_value(args);
                end_args(args);
                store.append(sid, {time, bits});
            } else if (command == "FLUSH" || command == "COMPACT" || command == "STATS") {
                end_args(args);
                if (command == "FLUSH") store.flush();
                if (command == "COMPACT") store.compact();
                if (command == "STATS") stats(store);
            } else if (command == "QUERY") {
                auto sid = name(args);
                auto window = parse_window(args);
                end_args(args);
                query(store, sid, window);
            } else if (command == "DOWNSAMPLE" || command == "SNAP_DOWNSAMPLE") {
                std::string snap = command == "SNAP_DOWNSAMPLE" ? name(args) : "";
                auto sid = name(args);
                auto window = parse_window(args);
                auto width = parse_size(args);
                end_args(args);
                if (!width) throw std::runtime_error("bucket width must be positive");
                View points;
                if (snap.empty()) {
                    points = store.view(sid);
                } else {
                    auto it = snapshots.find(snap);
                    if (it == snapshots.end()) throw std::runtime_error("unknown snapshot");
                    auto found = it->second.find(sid);
                    points = found == it->second.end() ? empty_view : found->second;
                }
                print_buckets(snap.empty() ? "downsample" : "snap_downsample", snap, sid, *points, window, width);
            } else if (command == "SNAP_OPEN" || command == "SNAP_CLOSE") {
                auto snap = name(args);
                end_args(args);
                if (command == "SNAP_OPEN") {
                    if (snapshots.count(snap)) throw std::runtime_error("snapshot already open");
                    snapshots.emplace(snap, store.snapshot());
                } else if (!snapshots.erase(snap)) {
                    throw std::runtime_error("unknown snapshot");
                }
            } else if (command == "CRASH_TRUNC_TAIL" || command == "CRASH_CORRUPT_LAST_CHUNK") {
                U64 bytes = command == "CRASH_TRUNC_TAIL" ? parse_size(args) : 0;
                end_args(args);
                if (command == "CRASH_TRUNC_TAIL") store.crash_truncate(bytes);
                else store.crash_corrupt();
                snapshots.clear();
            } else {
                throw std::runtime_error("unknown operation");
            }
        } catch (const std::exception& error) {
            throw std::runtime_error("line " + std::to_string(number) + ": " + error.what());
        }
    }
    if (!script_input.eof()) throw std::runtime_error("cannot read script");
}

constexpr unsigned writer_count = 4;
constexpr unsigned reader_count = 2;
constexpr unsigned points_per_writer = 100000;
constexpr unsigned batch_size = 2000;

I64 sensor_time(unsigned i) {
    auto phase = i % 256;
    auto jitter = std::min(phase, 256 - phase) + (i % 173 == 0 ? 2 : 0);
    return 1700000000000LL + static_cast<I64>(i) * 1000 + jitter;
}

int sensor_units(unsigned sensor, unsigned i) {
    auto phase = (i / 4 + sensor * 71) % 512;
    return static_cast<int>((18 + sensor * 4) * 256 + std::min(phase, 512 - phase) +
                            (i % 127 == 0 ? 1 : 0));
}

Point sensor_point(unsigned sensor, unsigned i) {
    return {sensor_time(i), bits_of(sensor_units(sensor, i) / 256.0)};
}

std::string sensor_name(unsigned sensor) { return "sensor-" + std::to_string(sensor); }

bool verify_window(const Points& points, unsigned sensor, unsigned published) {
    unsigned first = published - std::min(published, 397u);
    I64 low = sensor_time(first) - 3;
    constexpr U64 width = 9733;
    auto buckets = downsample(points, {low, sensor_time(published - 1) + 1}, width);
    for (auto bucket : buckets) {
        if (first == published) return false;
        I64 start = low + static_cast<I64>((sensor_time(first) - low) / width * width);
        int minimum = sensor_units(sensor, first);
        int maximum = minimum;
        U64 count = 0;
        int units = 0;
        do {
            int value = sensor_units(sensor, first++);
            minimum = std::min(minimum, value);
            maximum = std::max(maximum, value);
            ++count;
            units += value;
        } while (first < published && sensor_time(first) - start < static_cast<I64>(width));
        double sum = units / 256.0;
        if (bucket.start != start || bucket.count != count || bucket.min != minimum / 256.0 ||
            bucket.max != maximum / 256.0 || bucket.sum != sum || bucket.avg != sum / count)
            return false;
    }
    return first == published;
}

struct BenchProgress {
    std::mutex mutex;
    std::condition_variable changed;
    std::array<unsigned, writer_count> published{};
    std::array<unsigned, reader_count> reads{};
    bool finished = false;
    bool windows_ok = true;
    std::exception_ptr error;
};

U64 concurrent_work(Store& store, bool& valid) {
    BenchProgress state;
    std::vector<std::thread> threads;
    threads.reserve(writer_count + reader_count);
    auto report_error = [&] {
        std::lock_guard<std::mutex> lock(state.mutex);
        if (!state.error) state.error = std::current_exception();
        state.changed.notify_all();
    };
    try {
        for (unsigned reader = 0; reader < reader_count; ++reader) {
            threads.emplace_back([&, reader] {
                try {
                    unsigned previously_read = 0;
                    auto sid = sensor_name(reader);
                    while (true) {
                        std::unique_lock<std::mutex> lock(state.mutex);
                        state.changed.wait(lock, [&] {
                            return state.finished || state.error || state.published[reader] > previously_read;
                        });
                        unsigned published = state.published[reader];
                        if (state.error || published == previously_read) break;
                        View view = store.snapshot().at(sid);
                        lock.unlock();
                        bool matches = verify_window(*view, reader, published);
                        lock.lock();
                        state.windows_ok &= matches;
                        ++state.reads[reader];
                        previously_read = published;
                        state.changed.notify_all();
                    }
                } catch (...) {
                    report_error();
                }
            });
        }
        for (unsigned sensor = 0; sensor < writer_count; ++sensor) {
            threads.emplace_back([&, sensor] {
                try {
                    auto sid = sensor_name(sensor);
                    Points batch;
                    batch.reserve(batch_size);
                    for (unsigned base = 0; base < points_per_writer; base += batch_size) {
                        batch.clear();
                        for (unsigned i = base; i < base + batch_size; ++i)
                            if (i % 20 >= 3) batch.push_back(sensor_point(sensor, i));
                        for (unsigned i = base; i < base + batch_size; ++i)
                            if (i % 20 < 3) batch.push_back(sensor_point(sensor, i));
                        std::unique_lock<std::mutex> lock(state.mutex);
                        if (state.error) return;
                        store.append(sid, batch.data(), batch.data() + batch.size());
                        unsigned done = base + batch_size;
                        state.published[sensor] = done;
                        if (done % 10000 == 0) store.flush();
                        if (sensor == 0 && (done == 32000 || done == 72000)) store.compact();
                        state.changed.notify_all();
                        if (done == 32000) {
                            state.changed.wait(lock, [&] {
                                return state.error || (state.reads[0] && state.reads[1]);
                            });
                        }
                    }
                } catch (...) {
                    report_error();
                }
            });
        }
    } catch (...) {
        report_error();
    }
    for (std::size_t i = reader_count; i < threads.size(); ++i) threads[i].join();
    {
        std::lock_guard<std::mutex> lock(state.mutex);
        state.finished = true;
        state.changed.notify_all();
    }
    for (std::size_t i = 0; i < std::min<std::size_t>(reader_count, threads.size()); ++i) threads[i].join();
    if (state.error) std::rethrow_exception(state.error);
    valid &= state.windows_ok && state.reads[0] && state.reads[1];
    return state.reads[0] + state.reads[1];
}

bool bench(const fs::path& db) {
    using Clock = std::chrono::steady_clock;
    auto start = Clock::now();
    bool ok = true;
    U64 snapshot_reads;
    {
        Store store(db);
        if (!store.snapshot().empty()) throw std::runtime_error("bench requires an empty database");
        snapshot_reads = concurrent_work(store, ok);
        store.flush();
        store.compact();
    }
    Store reopened(db);
    auto snapshot = reopened.snapshot();
    ok &= snapshot.size() == writer_count;
    U64 samples = 0;
    Digest digest;
    for (const auto& [sid, points] : snapshot) {
        for (unsigned i = 0; i < points->size(); ++i) {
            digest.add((*points)[i]);
            if (sid.size() != 8 || sid.back() < '0' || sid.back() > '3') {
                ok = false;
                continue;
            }
            auto expected = sensor_point(static_cast<unsigned>(sid.back() - '0'), i);
            ok &= (*points)[i].time == expected.time && (*points)[i].bits == expected.bits;
        }
        ok &= points->size() == points_per_writer;
        samples += points->size();
    }
    double seconds = std::chrono::duration<double>(Clock::now() - start).count();
    auto bytes = reopened.disk().bytes;
    std::cout << "{\"ok\":" << (ok ? "true" : "false") << ",\"samples\":" << samples
              << ",\"seconds\":" << seconds << ",\"throughput_sps\":" << samples / seconds
              << ",\"bits_per_sample\":" << bits_per_sample(bytes, samples)
              << ",\"raw_bytes\":" << samples * 16 << ",\"disk_bytes\":" << bytes
              << ",\"digest\":\"" << digest.hex() << "\",\"snapshot_reads\":" << snapshot_reads << "}\n";
    return ok;
}

}  // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cout.imbue(std::locale::classic());
    std::cout << std::setprecision(std::numeric_limits<double>::max_digits10);
    try {
        if (argc == 4 && std::string(argv[1]) == "script") {
            script(argv[2], argv[3]);
            return 0;
        }
        if (argc == 3 && std::string(argv[1]) == "bench") return bench(argv[2]) ? 0 : 1;
        std::cerr << "usage: tsgorilla script DB OPS | tsgorilla bench DB\n";
        return 2;
    } catch (const std::exception& error) {
        std::cerr << "tsgorilla: " << error.what() << '\n';
        return 1;
    }
}
