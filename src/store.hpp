#ifndef BTREELOG_STORE_HPP
#define BTREELOG_STORE_HPP

#include "wal.hpp"

#include <algorithm>
#include <cstring>
#include <functional>
#include <iomanip>
#include <map>
#include <mutex>
#include <shared_mutex>
#include <sstream>
#include <string_view>

namespace ledger {

struct ByteCompare {
    using is_transparent = void;

    static int compare(std::string_view left, std::string_view right) noexcept {
        const size_t common = std::min(left.size(), right.size());
        if (common != 0) {
            const int rc = std::memcmp(left.data(), right.data(), common);
            if (rc != 0) return rc < 0 ? -1 : 1;
        }
        if (left.size() == right.size()) return 0;
        return left.size() < right.size() ? -1 : 1;
    }

    bool operator()(std::string_view left, std::string_view right) const noexcept {
        return compare(left, right) < 0;
    }
};

struct Version {
    uint64_t sequence;
    Value value;
};
using History = std::vector<Version>;
using Rows = std::vector<std::pair<std::string, std::string>>;

class Store {
    fs::path dir_;
    File directory_;
    File lock_;
    File active_;
    mutable std::shared_mutex state_;
    std::mutex maintenance_;
    std::map<std::string, History, ByteCompare> index_;
    std::map<uint64_t, uint64_t> snapshots_;
    std::vector<uint64_t> segments_;
    uint64_t next_snapshot_ = 1;
    uint64_t sequence_ = 0;
    bool unavailable_ = false;

    fs::path segment(uint64_t first) const {
        std::ostringstream name;
        name << "wal-" << std::setw(20) << std::setfill('0') << first << ".log";
        return dir_ / name.str();
    }

    void usable() const {
        if (unavailable_) throw std::runtime_error("database must be reopened after an I/O error");
    }

    void apply(uint64_t sequence, Batch batch) {
        for (auto &[key, value] : batch) {
            auto &history = index_[std::move(key)];
            if (!history.empty() && history.back().sequence == sequence)
                history.back().value = std::move(value);
            else
                history.push_back({sequence, std::move(value)});
        }
    }

    void rotate() {
        if (sequence_ == UINT64_MAX) throw std::overflow_error("commit sequence exhausted");
        const uint64_t first = sequence_ + 1;
        if (!segments_.empty() && segments_.back() == first) return;
        segments_.reserve(segments_.size() + 1);
        File next(segment(first), O_CREAT | O_EXCL | O_WRONLY | O_APPEND);
        next.sync();
        directory_.sync();
        active_ = std::move(next);
        segments_.push_back(first);
    }

    void load_base() {
        const auto path = dir_ / "base.chk";
        if (!fs::exists(path)) return;
        std::ifstream file(path, std::ios::binary);
        if (!file) throw std::runtime_error("open checkpoint");
        Frame frame;
        if (read_frame(file, frame) != Read::complete || !frame.changes.empty())
            throw std::runtime_error("invalid checkpoint header");
        sequence_ = frame.sequence;
        for (;;) {
            Read status = read_frame(file, frame);
            if (status == Read::end) break;
            if (status != Read::complete || frame.sequence != sequence_ || frame.changes.empty())
                throw std::runtime_error("invalid checkpoint data");
            apply(sequence_, std::move(frame.changes));
        }
    }

    void truncate_file(const fs::path &path, uint64_t size) {
        File tail(path, O_WRONLY);
        tail.truncate(size);
        tail.sync();
    }

    void recover() {
        load_base();
        fs::remove(dir_ / "base.stage");
        directory_.sync();

        for (const auto &entry : fs::directory_iterator(dir_)) {
            std::string name = entry.path().filename().string();
            if (name.size() != 28 || name.compare(0, 4, "wal-") || name.compare(24, 4, ".log"))
                continue;
            std::string digits = name.substr(4, 20);
            if (digits.find_first_not_of("0123456789") != std::string::npos) continue;
            uint64_t first = std::stoull(digits);
            if (!first || !entry.is_regular_file()) throw std::runtime_error("invalid log segment name");
            segments_.push_back(first);
        }
        std::sort(segments_.begin(), segments_.end());

        if (!segments_.empty()) {
            uint64_t expected = segments_.front();
            for (size_t i = 0; i < segments_.size(); ++i) {
                const uint64_t segment_first = segments_[i];
                const bool last_segment = i + 1 == segments_.size();
                if (segment_first != expected) throw std::runtime_error("log segment sequence gap");

                const fs::path path = segment(segment_first);
                std::ifstream input(path, std::ios::binary);
                if (!input) throw std::runtime_error("open log segment");

                for (;;) {
                    const std::streamoff position = input.tellg();
                    if (position < 0) throw std::runtime_error("log segment position");
                    const uint64_t record_start = static_cast<uint64_t>(position);

                    Frame frame;
                    const Read status = read_frame(input, frame);
                    if (status == Read::complete) {
                        if (frame.sequence != expected || frame.changes.empty())
                            throw std::runtime_error("invalid log record sequence");
                        if (frame.sequence > sequence_) {
                            if (frame.sequence != sequence_ + 1)
                                throw std::runtime_error("log sequence gap");
                            apply(frame.sequence, std::move(frame.changes));
                            sequence_ = frame.sequence;
                        }
                        if (expected == UINT64_MAX)
                            throw std::overflow_error("commit sequence exhausted");
                        ++expected;
                        continue;
                    }

                    if (status == Read::end) break;

                    // A torn or checksum-invalid final record is not a committed
                    // transaction. Discard only that unfinished tail and keep the
                    // complete prefix. Sealed segments must not contain corruption.
                    if (last_segment) {
                        input.close();
                        truncate_file(path, record_start);
                        break;
                    }
                    throw std::runtime_error("invalid sealed log segment");
                }
            }
        }

        prune();
        const uint64_t covered = sequence_;
        if (segments_.empty() || segments_.back() <= covered) rotate();
        else active_ = File(segment(segments_.back()), O_WRONLY | O_APPEND);
    }

    uint64_t view(uint64_t snapshot) const {
        if (!snapshot) return sequence_;
        auto found = snapshots_.find(snapshot);
        if (found == snapshots_.end()) throw std::invalid_argument("unknown snapshot");
        return found->second;
    }

    static History::const_iterator visible(const History &history, uint64_t seq) {
        return std::upper_bound(history.begin(), history.end(), seq,
                               [](uint64_t s, const Version &v) { return s < v.sequence; });
    }

    uint64_t snapshot_floor() const {
        uint64_t floor = sequence_;
        for (const auto &[token, seq] : snapshots_) floor = std::min(floor, seq);
        return floor;
    }

    void prune() {
        // A snapshot at sequence S must still resolve the newest version with
        // sequence <= S, including a tombstone. Keep that boundary version and
        // every later version; discard only older history. With no snapshot the
        // newest version (possibly a deletion marker) is the complete state.
        const uint64_t floor = snapshot_floor();
        for (auto it = index_.begin(); it != index_.end();) {
            History &history = it->second;
            if (history.empty()) {
                it = index_.erase(it);
                continue;
            }
            auto first_newer = std::upper_bound(
                history.begin(), history.end(), floor,
                [](uint64_t seq, const Version &version) { return seq < version.sequence; });
            if (first_newer != history.begin()) {
                auto boundary = std::prev(first_newer);
                history.erase(history.begin(), boundary);
            }
            ++it;
        }
    }

    Batch compacted_rows(uint64_t cut) const {
        Batch rows;
        rows.reserve(index_.size());
        for (const auto &[key, history] : index_) {
            auto pos = visible(history, cut);
            if (pos == history.begin()) continue;
            --pos;
            if (pos->value.has_value()) rows.emplace_back(key, *pos->value);
        }
        return rows;
    }

public:
    explicit Store(const fs::path &dir) : dir_(dir) {
        fs::create_directories(dir_);
        directory_ = File(dir_, O_RDONLY | O_DIRECTORY);
        lock_ = File(dir_ / "LOCK", O_CREAT | O_RDONLY);
        lock_.lock();
        recover();
    }

    uint64_t commit(Batch batch) {
        std::unique_lock guard(state_);
        usable();
        if (batch.empty()) return sequence_;
        if (sequence_ >= UINT64_MAX - 1) throw std::overflow_error("commit sequence exhausted");
        const uint64_t seq = sequence_ + 1;
        const std::string frame = encode(seq, batch);
        try {
            active_.write(frame);
            active_.sync();
            apply(seq, std::move(batch));
        } catch (...) {
            unavailable_ = true;
            throw;
        }
        sequence_ = seq;
        return seq;
    }

    uint64_t snapshot() {
        std::unique_lock guard(state_);
        usable();
        if (next_snapshot_ == UINT64_MAX) throw std::overflow_error("snapshot tokens exhausted");
        uint64_t token = next_snapshot_++;
        snapshots_.emplace(token, sequence_);
        return token;
    }

    void close(uint64_t snapshot) {
        std::unique_lock guard(state_);
        usable();
        if (snapshots_.erase(snapshot) == 0) throw std::invalid_argument("unknown snapshot");
        prune();
    }

    Value get(std::string_view key, uint64_t snapshot = 0) const {
        std::shared_lock guard(state_);
        usable();
        uint64_t seq = view(snapshot);
        auto found = index_.find(key);
        if (found == index_.end()) return {};
        const auto &history = found->second;
        auto pos = visible(history, seq);
        return pos == history.begin() ? Value{} : std::prev(pos)->value;
    }

    Rows scan(std::optional<std::string_view> lo = {}, std::optional<std::string_view> hi = {},
              uint64_t snapshot = 0, const std::function<void()> &selected = {}) const {
        Rows rows;
        ByteCompare compare;
        {
            std::shared_lock guard(state_);
            usable();
            const uint64_t seq = view(snapshot);

            // The lower bound is inclusive; the upper bound is exclusive.
            // Seeking directly keeps a page query independent of the whole index.
            auto it = lo ? index_.lower_bound(*lo) : index_.begin();
            for (; it != index_.end(); ++it) {
                const std::string &key = it->first;
                if (hi && !compare(key, *hi)) break;

                const History &history = it->second;
                auto pos = visible(history, seq);
                if (pos == history.begin()) continue;
                --pos;
                if (!pos->value) continue;
                rows.emplace_back(key, *pos->value);
            }
        }

        // The complete result is owned before this delivery callback runs. A
        // later commit or compaction can therefore never invalidate a page that
        // is being handed to the caller.
        if (selected) selected();
        return rows;
    }

    void checkpoint() {
        std::lock_guard serial(maintenance_);
        std::unique_lock guard(state_);
        usable();
        try {
            rotate();
        } catch (...) {
            unavailable_ = true;
            throw;
        }
    }

    void compact(const std::function<void(std::string_view)> &phase = {}) {
        std::lock_guard serial(maintenance_);
        uint64_t cut;
        Batch live;
        {
            std::unique_lock guard(state_);
            usable();
            cut = sequence_;
            live = compacted_rows(cut);
            try {
                rotate();
            } catch (...) {
                unavailable_ = true;
                throw;
            }
        }
        if (phase) phase("captured");
        const auto stage = dir_ / "base.stage";
        {
            File output(stage, O_WRONLY | O_CREAT | O_TRUNC);
            output.write(encode(cut, {}));
            Batch block;
            size_t bytes = 0;
            for (auto &entry : live) {
                size_t added = encoded_size(entry);
                if (bytes + added > 512 * 1024 && !block.empty()) {
                    output.write(encode(cut, block));
                    block.clear();
                    bytes = 0;
                }
                bytes += added;
                block.push_back(std::move(entry));
            }
            if (!block.empty()) output.write(encode(cut, block));
            output.sync();
        }
        if (phase) phase("staged");
        {
            std::unique_lock guard(state_);
            usable();
            fs::rename(stage, dir_ / "base.chk");
            directory_.sync();
            if (phase) phase("published");
            auto first_retained = std::lower_bound(segments_.begin(), segments_.end(), cut + 1);
            for (auto it = segments_.begin(); it != first_retained; ++it) fs::remove(segment(*it));
            segments_.erase(segments_.begin(), first_retained);
            directory_.sync();
            prune();
        }
    }

    size_t versions() const {
        std::shared_lock guard(state_);
        size_t result = 0;
        for (const auto &entry : index_) result += entry.second.size();
        return result;
    }
};

}  // namespace ledger
#endif
