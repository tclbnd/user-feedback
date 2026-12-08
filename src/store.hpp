#ifndef BTREELOG_STORE_HPP
#define BTREELOG_STORE_HPP

#include "wal.hpp"

#include <algorithm>
#include <functional>
#include <iomanip>
#include <map>
#include <mutex>
#include <shared_mutex>
#include <sstream>

namespace ledger {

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
    std::map<std::string, History, std::less<>> index_;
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

    void replay(uint64_t first, bool active) {
        const auto path = segment(first);
        std::ifstream input(path, std::ios::binary);
        if (!input) throw std::runtime_error("open log segment");
        uint64_t expected = first;
        for (;;) {
            Frame f;
            Read status = read_frame(input, f);
            if (status == Read::end) {
                if (!active && expected == first) throw std::runtime_error("empty sealed segment");
                break;
            }
            if (status == Read::incomplete && active) {
                if (f.sequence == expected && !f.changes.empty()) {
                    apply(f.sequence, std::move(f.changes));
                    sequence_ = f.sequence;
                }
                break;
            }
            if (status != Read::complete || f.sequence != expected || f.changes.empty())
                throw std::runtime_error("invalid log segment");
            if (f.sequence > sequence_) {
                if (f.sequence - sequence_ != 1) throw std::runtime_error("log sequence gap");
                apply(f.sequence, std::move(f.changes));
                sequence_ = f.sequence;
            }
            if (expected == UINT64_MAX) throw std::overflow_error("commit sequence exhausted");
            expected++;
        }
    }

    void recover() {
        load_base();
        const uint64_t covered = sequence_;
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
        for (size_t i = 0; i < segments_.size(); i++) {
            bool last = i + 1 == segments_.size();
            if (!last && segments_[i + 1] - 1 <= covered) continue;
            if (segments_[i] - 1 > sequence_) throw std::runtime_error("missing log segment");
            replay(segments_[i], last);
        }
        fs::remove(dir_ / "base.stage");
        if (segments_.empty() || segments_.back() <= covered) rotate();
        else active_ = File(segment(segments_.back()), O_WRONLY | O_APPEND);
        prune();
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

    void prune() {
        for (auto it = index_.begin(); it != index_.end();) {
            auto &history = it->second;
            auto retained = std::find_if(history.rbegin(), history.rend(),
                                         [](const Version &v) { return v.value.has_value(); });
            if (retained == history.rend()) {
                it = index_.erase(it);
            } else {
                history.erase(retained.base(), history.end());
                history.erase(history.begin(), std::prev(history.end()));
                ++it;
            }
        }
    }

    Batch compacted_rows() const {
        Batch rows;
        rows.reserve(index_.size());
        for (const auto &[key, history] : index_) {
            auto value = std::find_if(history.rbegin(), history.rend(),
                                      [](const Version &v) { return v.value.has_value(); });
            if (value != history.rend()) rows.emplace_back(key, value->value);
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
        if (snapshots_.erase(snapshot) == 0) throw std::invalid_argument("unknown snapshot");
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
        using Selection = std::pair<const std::string *, const std::string *>;
        std::vector<Selection> selected_rows;
        {
            std::shared_lock guard(state_);
            usable();
            const uint64_t seq = view(snapshot);
            selected_rows.reserve(index_.size());
            for (const auto &[key, history] : index_) {
                auto pos = visible(history, seq);
                while (pos != history.begin()) {
                    --pos;
                    if (!pos->value) continue;
                    selected_rows.emplace_back(&key, &*pos->value);
                    break;
                }
            }
        }
        if (selected) selected();
        Rows materialized;
        materialized.reserve(selected_rows.size());
        for (const auto &[key, value] : selected_rows) materialized.emplace_back(*key, *value);
        materialized.erase(std::remove_if(materialized.begin(), materialized.end(),
                                          [&](const auto &row) {
                                              return (lo && row.first < *lo) || (hi && row.first > *hi);
                                          }), materialized.end());
        return materialized;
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
            live = compacted_rows();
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
