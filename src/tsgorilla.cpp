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

void start_block(Bytes& bytes, const std::string& sid) {
    bytes.resize(bytes.size() + header_size);
    bytes.insert(bytes.end(), sid.begin(), sid.end());
}


void encode_point(Bytes& bytes, DiskState& disk, const std::string& sid, Point point) {
    std::size_t start = bytes.size();
    disk.last = disk.bytes + start;
    ++disk.blocks;
    start_block(bytes, sid);
    for (U64 word : {static_cast<U64>(point.time), point.bits}) {
        for (int shift = 56; shift >= 0; shift -= 8)
            bytes.push_back(static_cast<std::uint8_t>(word >> shift));
    }
    write_header(bytes, start, sid, &point, 1);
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
        auto& series = series_[sid];
        series.points->insert(series.points->end(), begin, end);
    }

    View view(const std::string& sid) {
        auto it = series_.find(sid);
        return it == series_.end() ? empty_view : it->second.points;
    }

    Snapshot snapshot() {
        Snapshot copy;
        for (auto& [sid, series] : series_)
            copy.emplace(sid, std::make_shared<Points>(*series.points));
        return copy;
    }

    void flush() {
        auto durable = disk_;
        Bytes bytes;
        for (auto& [sid, series] : series_) {
            for (std::size_t i = series.saved; i < series.points->size(); ++i)
                encode_point(bytes, durable, sid, (*series.points)[i]);
        }
        if (bytes.empty()) return;
        File file(path_, O_WRONLY | O_APPEND);
        file.write(bytes);
        file.sync();
        durable.bytes += bytes.size();
        disk_ = durable;
        for (auto& entry : series_) entry.second.saved = entry.second.points->size();
    }

    void compact() {
        const fs::path temporary = directory_ / "series.tsb.compact";
        File file(temporary, O_WRONLY | O_CREAT | O_TRUNC);
        DiskState durable;
        Bytes bytes;
        for (auto& [sid, series] : series_) {
            for (Point point : *series.points) encode_point(bytes, durable, sid, point);
            file.write(bytes);
            durable.bytes += bytes.size();
            bytes.clear();
        }
        file.sync();
        fs::rename(temporary, path_);
        disk_ = durable;
        for (auto& entry : series_) entry.second.saved = entry.second.points->size();
    }

    void crash_truncate(U64 bytes) {
        clip(path_, disk_.bytes - std::min(bytes, disk_.bytes));
        recover();
    }

    void crash_corrupt() {
        if (disk_.blocks) {
            File file(path_, O_RDWR);
            file.flip(disk_.last + 28);
            file.sync();
        }
        recover();
    }

    DiskState disk() const { return disk_; }

private:
    struct Series {
        std::shared_ptr<Points> points = std::make_shared<Points>();
        std::size_t saved = 0;
    };

    void recover() {
        series_.clear();
        disk_ = {};
        auto size = fs::file_size(path_);
        std::ifstream in(path_, std::ios::binary);
        if (!in) throw std::runtime_error("open series file for reading");
        Bytes block;
        while (size - disk_.bytes >= header_size) {
            block.resize(header_size);
            if (!in.read(reinterpret_cast<char*>(block.data()), header_size)) break;
            unsigned sid_size = static_cast<unsigned>(get_le(block.data() + 8, 2));
            auto length = get_le(block.data() + 4, 4);
            if (std::memcmp(block.data(), "TSG1", 4) != 0 || sid_size == 0 || sid_size > max_sid ||
                get_le(block.data() + 10, 2) != 1 || length != header_size + sid_size + 16 ||
                length > size - disk_.bytes) break;
            block.resize(length);
            if (!in.read(reinterpret_cast<char*>(block.data() + header_size), length - header_size)) break;
            if (crc(block.data(), block.size()) != get_le(block.data() + 28, 4)) break;
            std::string sid(block.begin() + header_size, block.begin() + header_size + sid_size);
            auto* payload = block.data() + header_size + sid_size;
            U64 time = 0, value = 0;
            for (unsigned i = 0; i < 8; ++i) {
                time = (time << 8) | payload[i];
                value = (value << 8) | payload[i + 8];
            }
            series_[sid].points->push_back({signed_bits(time), value});
            disk_.last = disk_.bytes;
            disk_.bytes += length;
            ++disk_.blocks;
        }
        if (disk_.bytes != size) {
            clip(path_, 0);
            disk_ = {};
            series_.clear();
        }
        for (auto& entry : series_) entry.second.saved = entry.second.points->size();
    }

    fs::path directory_;
    fs::path path_;
    std::map<std::string, Series> series_;
    DiskState disk_;
};

struct Window {
    I64 lo;
    std::optional<I64> hi;
};

Points select(const Points& points, const Window& window) {
    Points rows;
    for (Point point : points) {
        if (point.time >= window.lo && (!window.hi || point.time < *window.hi)) rows.push_back(point);
    }
    return rows;
}

struct Bucket {
    I64 start;
    U64 count;
    double min;
    double max;
    double sum;
    double avg;
};

std::vector<Bucket> downsample(const Points& points, const Window& window, U64 width) {
    std::map<I64, Bucket> by_start;
    for (Point point : select(points, window)) {
        U64 offset = ordered(point.time) - ordered(window.lo);
        I64 start = timestamp(ordered(window.lo) + (offset / width) * width);
        double value = value_of(point.bits);
        auto& bucket = by_start.try_emplace(start, Bucket{start, 0, value, value, 0, 0}).first->second;
        ++bucket.count;
        bucket.min = std::min(bucket.min, value);
        bucket.max = std::max(bucket.max, value);
        bucket.sum += value;
    }
    std::vector<Bucket> buckets;
    for (auto& entry : by_start) {
        entry.second.avg = entry.second.sum / static_cast<double>(entry.second.count);
        buckets.push_back(entry.second);
    }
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
    auto points_in_range = select(*points, window);
    std::cout << "{\"op\":\"query\",\"sid\":";
    json_string(sid);
    std::cout << ",\"count\":" << points_in_range.size() << ",\"points\":[";
    Digest digest;
    bool first = true;
    for (Point point : points_in_range) {
        if (!first) std::cout << ',';
        first = false;
        std::cout << '[' << point.time << ',';
        json_double(value_of(point.bits));
        std::cout << ']';
        digest.add(point);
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
    std::map<std::string, bool> snapshots;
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
                    if (!snapshots.count(snap)) throw std::runtime_error("unknown snapshot");
                    points = store.view(sid);
                }
                print_buckets(snap.empty() ? "downsample" : "snap_downsample", snap, sid, *points, window, width);
            } else if (command == "SNAP_OPEN" || command == "SNAP_CLOSE") {
                auto snap = name(args);
                end_args(args);
                if (command == "SNAP_OPEN") {
                    if (snapshots.count(snap)) throw std::runtime_error("snapshot already open");
                    snapshots.emplace(snap, true);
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
