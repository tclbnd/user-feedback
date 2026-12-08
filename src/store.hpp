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
        u64 bytes, first = std::numeric_limits<u64>::max();
        Segment(const fs::path& p, int flags) : file(p, flags), bytes(file.size()) {}
    };
    struct Snapshot { u64 seq, generation; };
    using Chain = std::vector<Version>;
    using Entry = std::pair<std::string, Version>;

    fs::path root_;
    File directory_;
    std::mutex mutex_, compact_mutex_;
    std::map<u64, Segment> segments_;
    std::unordered_map<std::string, Chain> index_;
    std::unordered_map<u64, Snapshot> snapshots_;
    std::vector<std::shared_ptr<const std::string>> resident_;
    u64 active_ = 0, next_ = 1, last_ = 0, sid_ = 0, logical_ = 0, written_ = 0, generation_ = 0;

    auto cache(std::string value) {
        resident_.push_back(std::make_shared<const std::string>(std::move(value)));
        return resident_.back();
    }

    static void remember(Segment& segment, Version v) { segment.first = std::min(segment.first, v.seq); }
    Segment& create(u64 id) {
        return segments_.try_emplace(id, root_ / segment_name(id), O_RDWR | O_APPEND | O_CREAT | O_EXCL).first->second;
    }

    void manifest(const std::set<u64>& remove = {}, bool interrupted = false) {
        std::string text = "SEGLOG1 " + std::to_string(active_) + " " + std::to_string(next_) +
                           " " + std::to_string(last_) + "\n";
        for (const auto& [id, segment] : segments_)
            if (!remove.count(id)) text += std::to_string(id) + "\n";
        text += "END\n";
        File out(root_ / "MANIFEST", O_WRONLY | O_CREAT | O_TRUNC);
        if (interrupted) {
            out.write(std::string_view(text).substr(0, 5));
            out.sync();
            ::_exit(86);
        }
        out.write(text);
        written_ += text.size();
        out.sync();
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

    void replay(u64 id, Segment& segment) {
        for (u64 pos = 0; pos < segment.bytes;) {
            Frame f{};
            if (!decode(segment.file, pos, segment.bytes, f)) throw std::runtime_error("ERR_SEGMENT");
            if (f.kind == Put || f.kind == Del) {
                auto key = f.body.substr(0, f.key);
                Version v{f.seq, id, pos + Header + f.key, f.value, f.kind == Del, cache(f.body.substr(f.key))};
                last_ = std::max(last_, v.seq);
                remember(segment, v);
                index_[std::move(key)].push_back(std::move(v));
            }
            pos += f.size();
        }
    }

public:
    explicit Store(fs::path root)
        : root_(std::move(root)), directory_((fs::create_directories(root_), root_), O_RDONLY | O_DIRECTORY) {
        if (!fs::exists(root_ / "MANIFEST")) {
            for (const auto& entry : fs::directory_iterator(root_)) {
                const auto name = entry.path().filename().string();
                if (name.compare(0, 4, "seg-") == 0 && name.size() >= 14 &&
                    name.compare(name.size() - 4, 4, ".log") == 0) throw std::runtime_error("ERR_MANIFEST");
            }
            active_ = next_++;
            create(active_).file.sync();
            directory_.sync();
            manifest();
            return;
        }
        std::ifstream in(root_ / "MANIFEST");
        std::string tag, trailing;
        if (!(in >> tag >> active_ >> next_ >> last_) || tag != "SEGLOG1" || !active_)
            throw std::runtime_error("ERR_MANIFEST");
        while (in >> tag && tag != "END") {
            if (tag.find_first_not_of("0123456789") != std::string::npos) throw std::runtime_error("ERR_MANIFEST");
            u64 id = std::stoull(tag);
            if (!id || id >= next_ || segments_.count(id)) throw std::runtime_error("ERR_MANIFEST");
            segments_.try_emplace(id, root_ / segment_name(id), O_RDWR | O_APPEND);
        }
        if (tag != "END" || (in >> trailing) || !segments_.count(active_)) throw std::runtime_error("ERR_MANIFEST");
        for (auto& [id, segment] : segments_) if (id != active_) replay(id, segment);
        replay(active_, segments_.at(active_));
        for (auto& item : index_)
            std::sort(item.second.begin(), item.second.end(), [](Version a, Version b) { return a.seq < b.seq; });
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
            if (op.value.size() > 1024) return "ERR_VAL_LIMIT";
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
                                static_cast<uint32_t>(op.value.size()), op.del, cache(op.value)});
            encode(data, op.del ? Del : Put, seq, tx, op.key, op.value);
        }
        if (batch) encode(data, Commit, seq, tx);
        segment.file.write(data);
        for (size_t i = 0; i < entries.size(); ++i) {
            index_[entries[i].key].push_back(versions[i]);
            remember(segment, versions[i]);
        }
        last_ = seq;
        segment.bytes += data.size();
        written_ += data.size();
        logical_ += logical;
        return "OK";
    }

    u64 snap_open() {
        std::lock_guard<std::mutex> lock(mutex_);
        if (snapshots_.size() >= 4) return 0;
        snapshots_.emplace(++sid_, Snapshot{last_, generation_});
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
        auto snap = snapshots_.find(id);
        if (id && snap == snapshots_.end()) return {false, {}};
        auto it = index_.find(key);
        if (it == index_.end()) return {true, {}};
        const auto& chain = it->second;
        auto at = chain.rbegin();
        if (id && snap->second.generation == generation_)
            at = std::find_if(at, chain.rend(), [&](const Version& v) { return v.seq <= snap->second.seq; });
        if (at == chain.rend() || at->del) return {true, {}};
        return {true, *at->payload};
    }

    bool compact(bool = false, const std::function<void()>& scanned = {}, Cut cut = Cut::None) {
        std::lock_guard<std::mutex> one_job(compact_mutex_);
        std::unique_lock<std::mutex> lock(mutex_);
        rotate_locked();
        if (segments_.size() == 1) return false;
        std::set<u64> remove;
        for (const auto& [id, part] : segments_) {
            if (id != active_ && (segments_.size() == 2 || id != segments_.begin()->first)) remove.insert(id);
        }
        u64 target = next_++;
        std::vector<Entry> plan;
        for (const auto& [key, chain] : index_) if (!chain.back().del) plan.emplace_back(key, chain.back());
        lock.unlock();
        if (scanned) scanned();

        auto stage = root_ / (segment_name(target) + ".tmp");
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
            encode(buffer, Put, v.seq, 0, key, *v.payload);
            output.file.write(buffer);
            output.bytes += buffer.size();
            buffer.clear();
            remember(output, v);
        }
        output.file.sync();
        auto final = root_ / segment_name(target);
        fs::rename(stage, final);
        directory_.sync();

        lock.lock();
        written_ += output.bytes;
        if (output.bytes) {
            auto& retained = segments_.try_emplace(target, final, O_RDWR | O_APPEND).first->second;
            retained.first = output.first;
        }
        segments_.at(active_).file.sync();
        manifest(remove, cut == Cut::Staged);
        if (cut == Cut::Published) ::_exit(86);
        for (auto it = index_.begin(); it != index_.end();) {
            auto& chain = it->second;
            if (chain.back().del && remove.count(chain.back().seg)) chain.clear();
            else chain.erase(std::remove_if(chain.begin(), chain.end(), [&](const Version& v) {
                return remove.count(v.seg);
            }), chain.end());
            if (chain.empty()) it = index_.erase(it);
            else ++it;
        }
        for (auto& [key, v] : plan) {
            v.payload = cache(*v.payload);
            index_[key].push_back(std::move(v));
        }
        for (auto id : remove) {
            segments_.erase(id);
            fs::remove(root_ / segment_name(id));
        }
        if (!output.bytes) fs::remove(final);
        ++generation_;
        return true;
    }

    Stats stats() {
        std::lock_guard<std::mutex> lock(mutex_);
        Stats stats{logical_, written_, 0, 0, segments_.size()};
        for (const auto& part : segments_) stats.disk += part.second.bytes;
        for (const auto& [key, chain] : index_) if (!chain.back().del)
            stats.live += key.size() + chain.back().len;
        return stats;
    }
};
