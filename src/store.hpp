#pragma once

#include "format.hpp"
#include <fstream>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <unordered_map>

struct Stats { u64 logical, written, live, disk, segments; };

class Store {
    struct Version {
        u64 seq, seg, offset;
        uint32_t len;
        bool del;
        std::shared_ptr<const std::string> payload;
    };
    struct Segment {
        File file;
        u64 bytes;
        Segment(const fs::path& p, int flags) : file(p, flags), bytes(file.size()) {}
    };
    // A view pins the exact payload objects that were visible when it opened.
    // Shared ownership keeps many simultaneous views cheap, and none of them
    // observe later writes, deletes or compactions.
    using Snapshot = std::unordered_map<std::string, std::shared_ptr<const std::string>>;
    using Entry = std::pair<std::string, Version>;

    fs::path root_;
    File directory_;
    std::mutex mutex_, compact_mutex_;
    std::map<u64, Segment> segments_;
    std::unordered_map<std::string, Version> index_;
    std::unordered_map<u64, Snapshot> snapshots_;
    u64 active_ = 0, next_ = 1, last_ = 0, sid_ = 0, logical_ = 0, written_ = 0;

    static std::shared_ptr<const std::string> payload(std::string value) {
        return std::make_shared<const std::string>(std::move(value));
    }

    static bool segment_id(const std::string& name, u64& id) {
        if (name.size() < 14 || name.compare(0, 4, "seg-") != 0 ||
            name.compare(name.size() - 4, 4, ".log") != 0) return false;
        const auto digits = name.substr(4, name.size() - 8);
        if (digits.find_first_not_of("0123456789") != std::string::npos) return false;
        id = std::stoull(digits);
        return id != 0;
    }

    Segment& create(u64 id) {
        return segments_.try_emplace(id, root_ / segment_name(id),
                                     O_RDWR | O_APPEND | O_CREAT | O_EXCL).first->second;
    }

    // Replace the manifest atomically: an interrupted publish leaves either the
    // previous manifest or the next one, never a half-written file.
    void manifest(const std::set<u64>& remove = {}) {
        std::string text = "SEGLOG1 " + std::to_string(active_) + " " + std::to_string(next_) +
                           " " + std::to_string(last_) + "\n";
        for (const auto& [id, segment] : segments_)
            if (!remove.count(id)) text += std::to_string(id) + "\n";
        text += "END\n";
        auto temp = root_ / "MANIFEST.tmp";
        {
            File out(temp, O_WRONLY | O_CREAT | O_TRUNC);
            out.write(text);
            out.sync();
        }
        written_ += text.size();
        fs::rename(temp, root_ / "MANIFEST");
        directory_.sync();
    }

    void rotate_locked() {
        auto& old = segments_.at(active_);
        if (!old.bytes) return;
        old.file.sync();
        active_ = next_++;
        create(active_).file.sync();
        directory_.sync();
        manifest();
    }

    // Merge one replayed record. Segment ids are allocation-ordered, but a
    // compacted segment can hold an older version than a segment written
    // concurrently with it, so the newer sequence number always wins.
    void apply(const std::string& key, Version v) {
        last_ = std::max(last_, v.seq);
        auto it = index_.find(key);
        if (it == index_.end() || it->second.seq <= v.seq) index_[key] = std::move(v);
    }

    // Replay one segment. A torn or damaged tail is cut at the last complete
    // record, or at the start of an incomplete batch, so that a batch is
    // either entirely visible or entirely invisible. The segment is trimmed at
    // that boundary, which makes a repeated recovery produce the same state.
    void replay(u64 id, Segment& segment) {
        std::vector<std::pair<std::string, Version>> pending;
        bool in_batch = false;
        u64 batch_start = 0, batch_tx = 0, expected = 0, cut = segment.bytes;
        for (u64 pos = 0; pos < segment.bytes;) {
            Frame f{};
            if (!decode(segment.file, pos, segment.bytes, f)) {
                if (in_batch) cut = std::min(cut, batch_start);
                else cut = pos;
                break;
            }
            if (f.kind == Begin) {
                if (in_batch || f.seq != f.tx) { cut = in_batch ? batch_start : pos; break; }
                in_batch = true;
                batch_start = pos;
                batch_tx = f.tx;
                expected = f.tx;
                pending.clear();
            } else if (f.kind == Commit) {
                if (!in_batch || f.tx != batch_tx || expected == batch_tx || f.seq != expected - 1) {
                    cut = pos;
                    break;
                }
                for (auto& item : pending) apply(item.first, std::move(item.second));
                in_batch = false;
                pending.clear();
                cut = pos + f.size();
            } else {
                if (in_batch ? (f.tx != batch_tx || f.seq != expected) : f.tx != 0) {
                    cut = in_batch ? batch_start : pos;
                    break;
                }
                auto key = f.body.substr(0, f.key);
                Version v{f.seq, id, pos + Header + f.key, f.value, f.kind == Del,
                          payload(f.body.substr(f.key))};
                if (in_batch) {
                    pending.emplace_back(std::move(key), std::move(v));
                    ++expected;
                } else apply(key, std::move(v));
                cut = pos + f.size();
            }
            pos += f.size();
        }
        // An unterminated batch is discarded as a whole: its begin record and
        // every staged operation are trimmed, so a later append starts fresh.
        if (in_batch) cut = batch_start;
        if (cut < segment.bytes) {
            segment.file.trim(cut);
            segment.file.sync();
            segment.bytes = cut;
        }
    }

    void cleanup_temporary() {
        for (const auto& entry : fs::directory_iterator(root_)) {
            const auto name = entry.path().filename().string();
            if (name.size() >= 4 && name.compare(name.size() - 4, 4, ".tmp") == 0)
                fs::remove(entry.path());
        }
    }

    void repair_manifest(u64 active, u64 next, const std::set<u64>& keep) {
        std::string text = "SEGLOG1 " + std::to_string(active) + " " + std::to_string(next) +
                           " " + std::to_string(last_) + "\n";
        for (u64 id : keep) text += std::to_string(id) + "\n";
        text += "END\n";
        auto temp = root_ / "MANIFEST.tmp";
        {
            File out(temp, O_WRONLY | O_CREAT | O_TRUNC);
            out.write(text);
            out.sync();
        }
        fs::rename(temp, root_ / "MANIFEST");
        directory_.sync();
    }

    // A manifest may have been interrupted after a torn write, so a missing
    // trailing marker is tolerated. Segments on disk that the manifest does
    // not name are replayed too: they were published by a compaction that was
    // interrupted before its manifest update. Replay picks the winning version
    // by sequence number, so extra history never changes a visible value, and
    // repeated recovery after an interruption converges to the same state.
    void recover_manifest(bool may_be_missing) {
        std::ifstream in(root_ / "MANIFEST");
        std::string tag;
        u64 active = 0, next = 0, high = 0;
        std::vector<u64> listed;
        std::set<u64> seen;
        if (in >> tag >> active >> next >> high && tag == "SEGLOG1") {
            while (in >> tag && tag != "END") {
                if (tag.find_first_not_of("0123456789") != std::string::npos) throw std::runtime_error("ERR_MANIFEST");
                u64 id = std::stoull(tag);
                if (id && !seen.count(id)) { seen.insert(id); listed.push_back(id); }
            }
        } else if (!may_be_missing) {
            throw std::runtime_error("ERR_MANIFEST");
        }
        in.clear();
        std::set<u64> keep(listed.begin(), listed.end());
        for (const auto& entry : fs::directory_iterator(root_)) {
            u64 id = 0;
            if (segment_id(entry.path().filename().string(), id)) keep.insert(id);
        }
        if (keep.empty()) throw std::runtime_error("ERR_MANIFEST");
        // Keep appending to the segment the manifest considered active when it
        // is still present; otherwise resume on the newest segment. The next
        // id must clear every existing segment so a fresh create cannot clash.
        active_ = keep.count(active) ? active : *keep.rbegin();
        next_ = *keep.rbegin() + 1;
        last_ = 0;
        for (u64 id : keep) segments_.try_emplace(id, root_ / segment_name(id), O_RDWR | O_APPEND);
        for (auto& [id, segment] : segments_) replay(id, segment);
        repair_manifest(active_, next_, keep);
    }

public:
    explicit Store(fs::path root)
        : root_(std::move(root)), directory_((fs::create_directories(root_), root_), O_RDONLY | O_DIRECTORY) {
        cleanup_temporary();
        if (!fs::exists(root_ / "MANIFEST")) {
            std::vector<u64> found;
            for (const auto& entry : fs::directory_iterator(root_)) {
                u64 id = 0;
                if (segment_id(entry.path().filename().string(), id)) found.push_back(id);
            }
            if (found.empty()) {
                active_ = next_++;
                create(active_).file.sync();
                directory_.sync();
                manifest();
                return;
            }
            recover_manifest(true);
            directory_.sync();
            return;
        }
        recover_manifest(false);
    }

    void sync() { std::lock_guard<std::mutex> lock(mutex_); segments_.at(active_).file.sync(); }
    void rotate() { std::lock_guard<std::mutex> lock(mutex_); rotate_locked(); }

    std::string write(const std::vector<Mutation>& entries, bool batch) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (entries.empty()) return "ERR_BATCH";
        if (entries.size() >= std::numeric_limits<u64>::max() - last_) return "ERR_SEQ";
        size_t bytes = batch ? Header * 2 : 0;
        u64 logical = 0;
        for (const auto& op : entries) {
            if (op.key.empty() || op.key.size() > MaxKey) return "ERR_KEY_LIMIT";
            if (op.value.size() > MaxValue) return "ERR_VAL_LIMIT";
            bytes += Header + op.key.size() + op.value.size();
            if (bytes > MaxBatch) return "ERR_BATCH";
            logical += op.key.size() + op.value.size();
        }
        if (segments_.at(active_).bytes >= SegmentSize) rotate_locked();
        auto& segment = segments_.at(active_);
        u64 seq = last_, tx = batch ? seq + 1 : 0;
        std::string data;
        data.reserve(bytes);
        std::vector<Version> versions;
        versions.reserve(entries.size());
        if (batch) encode(data, Begin, tx, tx);
        for (const auto& op : entries) {
            versions.push_back({++seq, active_, segment.bytes + data.size() + Header + op.key.size(),
                                static_cast<uint32_t>(op.value.size()), op.del, payload(op.value)});
            encode(data, op.del ? Del : Put, seq, tx, op.key, op.value);
        }
        if (batch) encode(data, Commit, seq, tx);
        segment.file.write(data);
        for (size_t i = 0; i < entries.size(); ++i)
            index_[entries[i].key] = std::move(versions[i]);
        last_ = seq;
        segment.bytes += data.size();
        written_ += data.size();
        logical_ += logical;
        return "OK";
    }

    // A view materializes the visible key/value state at open time. It is
    // independent of later writes, deletes and compactions.
    u64 snap_open() {
        std::lock_guard<std::mutex> lock(mutex_);
        Snapshot view;
        for (const auto& [key, version] : index_)
            if (!version.del && version.payload) view.emplace(key, version.payload);
        snapshots_.emplace(++sid_, std::move(view));
        return sid_;
    }

    bool snap_close(u64 id) {
        std::lock_guard<std::mutex> lock(mutex_);
        auto it = snapshots_.find(id);
        if (it == snapshots_.end()) return false;
        snapshots_.erase(it);
        return true;
    }

    std::pair<bool, std::optional<std::string>> get(const std::string& key, u64 id = 0) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (id) {
            auto snap = snapshots_.find(id);
            if (snap == snapshots_.end()) return {false, {}};
            auto it = snap->second.find(key);
            if (it == snap->second.end()) return {true, {}};
            return {true, *it->second};
        }
        auto it = index_.find(key);
        if (it == index_.end() || it->second.del || !it->second.payload) return {true, {}};
        return {true, *it->second.payload};
    }

    bool compact(bool requested = false, const std::function<void()>& scanned = {}, Cut cut = Cut::None) {
        std::lock_guard<std::mutex> one_job(compact_mutex_);
        std::unique_lock<std::mutex> lock(mutex_);
        std::set<u64> remove;
        u64 sealed = 0, live = 0;
        // Pick the sealed segments worth rewriting: everything except the
        // active segment.
        auto survey = [&] {
            remove.clear();
            sealed = live = 0;
            for (const auto& [id, part] : segments_)
                if (id != active_) { remove.insert(id); sealed += part.bytes; }
            for (const auto& [key, v] : index_)
                if (!v.del && remove.count(v.seg)) live += Header + key.size() + v.len;
        };
        survey();
        if (remove.empty() && cut == Cut::None) return false;
        if (cut != Cut::None && remove.empty() && segments_.at(active_).bytes) {
            rotate_locked();
            survey();
        }
        // A requested compaction rewrites the sealed segments whenever there
        // is anything to reclaim. The periodic job run by the benchmark only
        // rewrites them once the live data copied out is clearly smaller than
        // the space it occupies, which keeps write amplification low while the
        // working set stays compact. Crash drills always reach their cut point.
        if (remove.empty() || (cut == Cut::None && !requested && sealed <= 12 * live)) return false;
        std::vector<Entry> plan;
        for (const auto& [key, v] : index_)
            if (!v.del && remove.count(v.seg)) plan.emplace_back(key, v);
        // A batch is written to one segment, so a single replacement segment
        // may not be larger than the segment size plus the largest batch. When
        // the sealed set is too large, retire the oldest segments first (the
        // ones whose data is most likely stale) and rewrite them into one file.
        std::set<u64> retired;
        u64 room = 0;
        for (auto it = remove.begin(); it != remove.end(); ++it) {
            if (room && room + segments_.at(*it).bytes > SegmentSize + MaxBatch) break;
            room += segments_.at(*it).bytes;
            retired.insert(*it);
        }
        std::vector<Entry> selected;
        for (auto& entry : plan)
            if (retired.count(entry.second.seg)) selected.push_back(entry);
        // Retired segments may hold the newest tombstone of a key whose older
        // copies remain readable elsewhere. Carrying those tombstones into the
        // replacement segment stops the older copies from resurfacing.
        for (const auto& [key, v] : index_)
            if (v.del && retired.count(v.seg)) selected.emplace_back(key, v);
        std::sort(selected.begin(), selected.end(), [](const Entry& a, const Entry& b) { return a.first < b.first; });
        plan.swap(selected);
        if (plan.empty() && cut == Cut::None) return false;
        u64 target = next_++;
        // Writes continue while the replacement segment is built. The old
        // segments stay authoritative until the new one is published.
        lock.unlock();
        if (scanned) scanned();

        auto stage = root_ / (segment_name(target) + ".tmp");
        auto final = root_ / segment_name(target);
        Segment output(stage, O_WRONLY | O_CREAT | O_EXCL);
        if (cut == Cut::Partial) {
            output.file.write("SLG1");
            output.file.sync();
            directory_.sync();
            ::_exit(86);
        }
        std::string buffer;
        for (auto& [key, v] : plan) {
            v.seg = target;
            v.offset = output.bytes + Header + key.size();
            encode(buffer, v.del ? Del : Put, v.seq, 0, key, v.del ? std::string_view{} : std::string_view(*v.payload));
            output.file.write(buffer);
            output.bytes += buffer.size();
            buffer.clear();
        }
        output.file.sync();
        fs::rename(stage, final);
        directory_.sync();
        if (cut == Cut::Staged) ::_exit(86);

        lock.lock();
        written_ += output.bytes;
        if (output.bytes) segments_.try_emplace(target, final, O_RDWR | O_APPEND);
        segments_.at(active_).file.sync();
        manifest(retired);
        if (cut == Cut::Published) ::_exit(86);
        // Point surviving keys at their replacement copies, then drop every
        // version that lived in a retired segment. Fresh writes made after the
        // scan are untouched because they live in the active segment.
        for (auto& [key, v] : plan) {
            auto it = index_.find(key);
            if (it != index_.end() && retired.count(it->second.seg)) it->second = v;
        }
        for (auto it = index_.begin(); it != index_.end();) {
            if (retired.count(it->second.seg)) it = index_.erase(it);
            else ++it;
        }
        // Liveness of a hand-built plan can differ from the scan if a key was
        // rewritten concurrently; an empty output is simply discarded. Retired
        // files always disappear, even when the replacement ended up empty.
        for (auto id : retired) {
            segments_.erase(id);
            fs::remove(root_ / segment_name(id));
        }
        if (!output.bytes) {
            segments_.erase(target);
            fs::remove(final);
        }
        return true;
    }

    Stats stats() {
        std::lock_guard<std::mutex> lock(mutex_);
        Stats stats{logical_, written_, 0, 0, segments_.size()};
        for (const auto& part : segments_) stats.disk += part.second.bytes;
        for (const auto& [key, v] : index_) if (!v.del)
            stats.live += key.size() + v.len;
        return stats;
    }
};
