#define _DARWIN_C_SOURCE
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <optional>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <thread>
#include <tuple>
#include <unordered_map>
#include <vector>

namespace fs = std::filesystem;

static uint32_t crc32_naive(const uint8_t *p, size_t n) {
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; ++i) {
        c ^= p[i];
        for (int j = 0; j < 8; ++j) c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
    }
    return c ^ 0xFFFFFFFFu;
}

static void put_u32(std::vector<uint8_t> &o, uint32_t v) { for (int i = 0; i < 4; ++i) o.push_back(uint8_t(v >> (i * 8))); }
static void put_u64(std::vector<uint8_t> &o, uint64_t v) { for (int i = 0; i < 8; ++i) o.push_back(uint8_t(v >> (i * 8))); }
static uint32_t get_u32(const uint8_t *p) { return uint32_t(p[0]) | (uint32_t(p[1]) << 8) | (uint32_t(p[2]) << 16) | (uint32_t(p[3]) << 24); }
static uint64_t get_u64(const uint8_t *p) { uint64_t v = 0; for (int i = 0; i < 8; ++i) v |= uint64_t(p[i]) << (i * 8); return v; }

static std::string json_esc(const std::string &s) {
    std::string o;
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o.push_back('\\'); o.push_back(char(c)); }
        else o.push_back(char(c));
    }
    return o;
}

enum OpKind : uint8_t { OP_PUT = 1, OP_DEL = 2, OP_BATCH_BEGIN = 3, OP_BATCH_COMMIT = 4 };

struct Entry {
    std::string key;
    uint64_t seq;
    uint8_t kind;
    std::string val;
};

struct SstFile {
    uint64_t id;
    std::string path;
    std::vector<Entry> rows;
};

class NaiveDb {
public:
    explicit NaiveDb(std::string dir) : dir_(std::move(dir)) {
        fs::create_directories(dir_);
        load_db();
    }
    ~NaiveDb() { if (wal_.is_open()) wal_.close(); }

    uint64_t put(const std::string &k, const std::string &v) {
        uint64_t seq = ++seq_;
        write_wal(OP_PUT, seq, k, v);
        logical_bytes_ += k.size() + v.size();
        mem_[k].push_back({k, seq, OP_PUT, v});
        return seq;
    }

    uint64_t del(const std::string &k) {
        uint64_t seq = ++seq_;
        write_wal(OP_DEL, seq, k, "");
        logical_bytes_ += k.size() + 1;
        mem_[k].push_back({k, seq, OP_DEL, ""});
        return seq;
    }

    uint64_t write_batch(const std::vector<std::tuple<uint8_t, std::string, std::string>> &ops) {
        uint64_t b = ++seq_;
        write_wal(OP_BATCH_BEGIN, b, "", "");
        for (const auto &op : ops) {
            uint64_t s = ++seq_;
            uint8_t kind = std::get<0>(op);
            const auto &k = std::get<1>(op);
            const auto &v = std::get<2>(op);
            write_wal(kind, s, k, v);
            logical_bytes_ += k.size() + (kind == OP_PUT ? v.size() : 1);
            mem_[k].push_back({k, s, kind, v});
        }
        uint64_t c = ++seq_;
        write_wal(OP_BATCH_COMMIT, c, "", "");
        return c;
    }

    void write_half_batch(const std::string &k1, const std::string &v1, const std::string &k2, const std::string &v2) {
        write_wal(OP_BATCH_BEGIN, seq_ + 1, "", "");
        write_wal(OP_PUT, seq_ + 2, k1, v1);
        write_wal(OP_PUT, seq_ + 3, k2, v2);
        wal_.flush();
    }

    uint64_t snap_open() { return seq_; }

    std::optional<std::string> get_at(const std::string &k, uint64_t snap) const {
        auto it = mem_.find(k);
        if (it != mem_.end()) {
            for (auto rit = it->second.rbegin(); rit != it->second.rend(); ++rit) {
                if (rit->seq <= snap) return rit->kind == OP_PUT ? std::optional<std::string>(rit->val) : std::nullopt;
            }
        }
        for (int lvl = 0; lvl < 2; ++lvl) {
            for (auto rit = levels_[lvl].rbegin(); rit != levels_[lvl].rend(); ++rit) {
                for (const auto &e : rit->rows) {
                    if (e.key == k && e.seq <= snap) {
                        return e.kind == OP_PUT ? std::optional<std::string>(e.val) : std::nullopt;
                    }
                }
            }
        }
        return std::nullopt;
    }

    std::optional<std::string> get_latest(const std::string &k) const {
        return get_at(k, std::numeric_limits<uint64_t>::max());
    }

    void flush() {
        if (mem_.empty()) return;
        std::vector<Entry> all;
        for (auto &kv : mem_) for (auto &e : kv.second) all.push_back(std::move(e));
        mem_.clear();
        write_sst_file(0, all);
        save_manifest();
        if (wal_.is_open()) wal_.close();
        wal_.open(dir_ + "/wal.log", std::ios::binary | std::ios::trunc);
    }

    void compact() {
        /* Naive full-rewrite compaction drops all older versions and tombstones */
        std::map<std::string, Entry> latest;
        for (int lvl = 0; lvl < 2; ++lvl) {
            for (const auto &f : levels_[lvl]) {
                for (const auto &e : f.rows) {
                    auto it = latest.find(e.key);
                    if (it == latest.end() || e.seq > it->second.seq) latest[e.key] = e;
                }
            }
        }
        levels_[0].clear();
        levels_[1].clear();
        std::vector<Entry> live;
        for (auto &kv : latest) if (kv.second.kind == OP_PUT) live.push_back(kv.second);
        if (!live.empty()) write_sst_file(1, live);
        save_manifest();
    }

    bool crash_truncate(uint64_t drop) {
        if (wal_.is_open()) { wal_.flush(); wal_.close(); }
        std::string wp = dir_ + "/wal.log";
        if (fs::exists(wp)) {
            uint64_t sz = fs::file_size(wp);
            fs::resize_file(wp, drop >= sz ? 0 : sz - drop);
        }
        return reopen();
    }

    bool crash_corrupt(uint64_t off) {
        if (wal_.is_open()) { wal_.flush(); wal_.close(); }
        std::string wp = dir_ + "/wal.log";
        if (fs::exists(wp)) {
            std::fstream io(wp, std::ios::in | std::ios::out | std::ios::binary);
            io.seekg(0, std::ios::end);
            std::streamoff sz = io.tellg();
            if (sz > 0 && static_cast<uint64_t>(sz) >= off && off > 0) {
                io.seekg(sz - static_cast<std::streamoff>(off));
                char c = 0; io.read(&c, 1); c ^= char(0xFF);
                io.seekp(sz - static_cast<std::streamoff>(off)); io.write(&c, 1);
            }
        }
        return reopen();
    }

    bool reopen() {
        if (wal_.is_open()) wal_.close();
        mem_.clear();
        levels_[0].clear();
        levels_[1].clear();
        seq_ = 0;
        return load_db();
    }

    double write_amp() const { return logical_bytes_ ? double(disk_bytes_) / double(logical_bytes_) : 0.0; }
    uint64_t max_seq() const { return seq_; }
    size_t live_keys() const {
        std::map<std::string, std::pair<uint64_t, uint8_t>> m;
        for (const auto &kv : mem_) if (!kv.second.empty()) m[kv.first] = {kv.second.back().seq, kv.second.back().kind};
        for (int l = 0; l < 2; ++l) for (const auto &f : levels_[l]) for (const auto &e : f.rows) {
            auto it = m.find(e.key);
            if (it == m.end() || e.seq > it->second.first) m[e.key] = {e.seq, e.kind};
        }
        size_t n = 0; for (const auto &kv : m) if (kv.second.second == OP_PUT) ++n;
        return n;
    }

private:
    void write_wal(uint8_t kind, uint64_t seq, const std::string &k, const std::string &v) {
        std::vector<uint8_t> rec;
        rec.insert(rec.end(), {'W', 'A', 'L', '1'});
        put_u64(rec, seq); rec.push_back(kind);
        put_u32(rec, uint32_t(k.size())); put_u32(rec, uint32_t(v.size()));
        rec.insert(rec.end(), k.begin(), k.end()); rec.insert(rec.end(), v.begin(), v.end());
        put_u32(rec, crc32_naive(rec.data(), rec.size()));
        wal_.write(reinterpret_cast<const char *>(rec.data()), static_cast<std::streamsize>(rec.size()));
        wal_.flush();
        disk_bytes_ += rec.size();
    }

    void write_sst_file(int lvl, std::vector<Entry> rows) {
        std::sort(rows.begin(), rows.end(), [](const Entry &a, const Entry &b) {
            return a.key != b.key ? a.key < b.key : a.seq > b.seq;
        });
        uint64_t fid = ++file_id_;
        std::string p = dir_ + "/L" + std::to_string(lvl) + "_" + std::to_string(fid) + ".sst";
        std::vector<uint8_t> buf({'S', 'S', 'T', '1'});
        put_u32(buf, uint32_t(rows.size()));
        for (const auto &e : rows) {
            put_u64(buf, e.seq); buf.push_back(e.kind);
            put_u32(buf, uint32_t(e.key.size())); put_u32(buf, uint32_t(e.val.size()));
            buf.insert(buf.end(), e.key.begin(), e.key.end());
            buf.insert(buf.end(), e.val.begin(), e.val.end());
        }
        put_u32(buf, crc32_naive(buf.data(), buf.size()));
        std::ofstream ofs(p, std::ios::binary | std::ios::trunc);
        ofs.write(reinterpret_cast<const char *>(buf.data()), static_cast<std::streamsize>(buf.size()));
        disk_bytes_ += buf.size();
        levels_[lvl].push_back({fid, p, std::move(rows)});
    }

    void save_manifest() {
        std::ofstream ofs(dir_ + "/MANIFEST", std::ios::trunc);
        ofs << "M1 " << file_id_ << "\n";
        for (int l = 0; l < 2; ++l) for (const auto &f : levels_[l]) ofs << l << " " << f.id << "\n";
    }

    bool load_db() {
        std::string mp = dir_ + "/MANIFEST";
        if (fs::exists(mp)) {
            std::ifstream ifs(mp);
            std::string tag;
            if (ifs >> tag >> file_id_) {
                int lvl = 0; uint64_t fid = 0;
                while (ifs >> lvl >> fid) {
                    std::string p = dir_ + "/L" + std::to_string(lvl) + "_" + std::to_string(fid) + ".sst";
                    std::ifstream sf(p, std::ios::binary);
                    if (!sf) continue;
                    std::vector<uint8_t> b((std::istreambuf_iterator<char>(sf)), std::istreambuf_iterator<char>());
                    if (b.size() < 12) continue;
                    uint32_t cnt = get_u32(b.data() + 4);
                    size_t pos = 8;
                    std::vector<Entry> rows;
                    for (uint32_t i = 0; i < cnt && pos + 17 <= b.size() - 4; ++i) {
                        uint64_t s = get_u64(b.data() + pos); pos += 8;
                        uint8_t knd = b[pos++];
                        uint32_t kl = get_u32(b.data() + pos); pos += 4;
                        uint32_t vl = get_u32(b.data() + pos); pos += 4;
                        std::string ky(reinterpret_cast<const char *>(b.data() + pos), kl); pos += kl;
                        std::string vl_s(reinterpret_cast<const char *>(b.data() + pos), vl); pos += vl;
                        rows.push_back({std::move(ky), s, knd, std::move(vl_s)});
                    }
                    levels_[lvl].push_back({fid, p, std::move(rows)});
                }
            }
        }
        std::string wp = dir_ + "/wal.log";
        if (fs::exists(wp)) {
            std::ifstream ifs(wp, std::ios::binary);
            std::vector<uint8_t> buf((std::istreambuf_iterator<char>(ifs)), std::istreambuf_iterator<char>());
            size_t pos = 0;
            while (pos < buf.size()) {
                if (pos + 25 > buf.size()) return false;
                uint64_t s = get_u64(buf.data() + pos + 4);
                uint8_t knd = buf[pos + 12];
                uint32_t kl = get_u32(buf.data() + pos + 13);
                uint32_t vl = get_u32(buf.data() + pos + 17);
                size_t rl = 25u + kl + vl;
                if (pos + rl > buf.size()) return false;
                if (crc32_naive(buf.data() + pos, rl - 4) != get_u32(buf.data() + pos + rl - 4)) return false;
                std::string ky(reinterpret_cast<const char *>(buf.data() + pos + 21), kl);
                std::string vs(reinterpret_cast<const char *>(buf.data() + pos + 21 + kl), vl);
                if (knd == OP_PUT || knd == OP_DEL) mem_[ky].push_back({ky, s, knd, std::move(vs)});
                pos += rl;
            }
        }
        wal_.open(wp, std::ios::binary | std::ios::app);
        return true;
    }

    std::string dir_;
    std::map<std::string, std::vector<Entry>> mem_;
    std::vector<SstFile> levels_[2];
    std::ofstream wal_;
    uint64_t seq_ = 0;
    uint64_t file_id_ = 0;
    uint64_t disk_bytes_ = 0;
    uint64_t logical_bytes_ = 0;
};

static int run_workload(const std::string &wl, const std::string &dbdir) {
    std::ifstream ifs(wl);
    if (!ifs) { std::cout << "{\"error\":\"BAD_ARGS\"}\n"; return 1; }
    NaiveDb db(dbdir);
    std::unordered_map<std::string, uint64_t> snaps;
    std::vector<std::optional<std::string>> reads;
    bool in_b = false;
    std::vector<std::tuple<uint8_t, std::string, std::string>> bops;
    std::string line;
    while (std::getline(ifs, line)) {
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd) || cmd[0] == '#') continue;
        if (cmd == "PUT") { std::string k, v; iss >> k >> v; if (in_b) bops.emplace_back(OP_PUT, k, v); else db.put(k, v); }
        else if (cmd == "DEL") { std::string k; iss >> k; if (in_b) bops.emplace_back(OP_DEL, k, ""); else db.del(k); }
        else if (cmd == "BATCH_BEGIN") { in_b = true; bops.clear(); }
        else if (cmd == "BATCH_COMMIT") { db.write_batch(bops); bops.clear(); in_b = false; }
        else if (cmd == "GET") { std::string k; iss >> k; reads.push_back(db.get_latest(k)); }
        else if (cmd == "SNAP_OPEN") { std::string n; iss >> n; snaps[n] = db.snap_open(); }
        else if (cmd == "SNAP_GET") { std::string n, k; iss >> n >> k; reads.push_back(db.get_at(k, snaps[n])); }
        else if (cmd == "SNAP_CLOSE") { std::string n; iss >> n; snaps.erase(n); }
        else if (cmd == "FLUSH") db.flush();
        else if (cmd == "COMPACT") db.compact();
        else if (cmd == "CRASH_TRUNCATE") { uint64_t d = 0; iss >> d; if (!db.crash_truncate(d)) { std::cout << "{\"error\":\"WAL_CORRUPT\"}\n"; return 1; } }
        else if (cmd == "CRASH_CORRUPT_TAIL") { uint64_t o = 0; iss >> o; if (!db.crash_corrupt(o)) { std::cout << "{\"error\":\"WAL_CORRUPT\"}\n"; return 1; } }
        else if (cmd == "CRASH_HALF_BATCH") { std::string k1, v1, k2, v2; iss >> k1 >> v1 >> k2 >> v2; db.write_half_batch(k1, v1, k2, v2); db.reopen(); }
        else if (cmd == "CONCURRENT_TEST") {
            int th = 4, ops = 200; iss >> th >> ops;
            for (int i = 0; i < 64; ++i) db.put("base_" + std::to_string(i), "v0_" + std::to_string(i));
            db.flush();
            uint64_t snap = db.snap_open();
            bool ok = true;
            for (int t = 0; t < th; ++t) {
                for (int i = 0; i < ops; ++i) {
                    db.put("t" + std::to_string(t) + "_k" + std::to_string(i), "val_" + std::to_string(t) + "_" + std::to_string(i));
                    if (i % 7 == 0) db.put("base_" + std::to_string(i % 64), "mut_" + std::to_string(t));
                    if (i % 11 == 0) db.del("base_" + std::to_string((i + 3) % 64));
                    if (i % 40 == 0) { db.flush(); db.compact(); }
                    auto sg = db.get_at("base_" + std::to_string(i % 64), snap);
                    if (!sg || *sg != ("v0_" + std::to_string(i % 64))) ok = false;
                }
            }
            reads.push_back(ok ? "CONCURRENT_OK" : "CONCURRENT_FAIL");
        }
    }
    std::cout << "{\"ok\":true,\"reads\":[";
    for (size_t i = 0; i < reads.size(); ++i) {
        if (i) std::cout << ",";
        if (!reads[i]) std::cout << "null";
        else std::cout << "\"" << json_esc(*reads[i]) << "\"";
    }
    std::cout << "],\"write_amp\":" << std::fixed << std::setprecision(4) << db.write_amp()
              << ",\"live_keys\":" << db.live_keys() << ",\"max_seq\":" << db.max_seq() << "}\n";
    return 0;
}

static int run_bench(const std::string &dbdir) {
    auto t0 = std::chrono::steady_clock::now();
    NaiveDb db(dbdir);
    std::string payload(200, 'x');
    for (int seg = 0; seg < 24; ++seg) {
        char prefix[16]; std::snprintf(prefix, sizeof(prefix), "seg%02d_", seg);
        for (int i = 0; i < 300; ++i) {
            char kbuf[32]; std::snprintf(kbuf, sizeof(kbuf), "%s%04d", prefix, i);
            db.put(kbuf, payload + std::to_string(seg * 1000 + i));
        }
        db.flush();
        if (seg % 2 == 1) db.compact();
    }
    auto t1 = std::chrono::steady_clock::now();
    double sec = std::chrono::duration<double>(t1 - t0).count();
    struct rusage ru; getrusage(RUSAGE_SELF, &ru);
    uint64_t h = 14695981039346656037ULL;
    for (int seg = 0; seg < 24; ++seg) {
        char kbuf[32]; std::snprintf(kbuf, sizeof(kbuf), "seg%02d_%04d", seg, 123);
        auto v = db.get_latest(kbuf);
        if (v) for (unsigned char c : *v) { h ^= c; h *= 1099511628211ULL; }
    }
    std::cout << "{\"ok\":true,\"seconds\":" << std::fixed << std::setprecision(6) << sec
              << ",\"write_amp\":" << std::fixed << std::setprecision(4) << db.write_amp()
              << ",\"max_rss\":" << ru.ru_maxrss
              << ",\"checksum\":\"" << std::hex << std::setw(16) << std::setfill('0') << h << "\"}\n";
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 4 && std::string(argv[1]) == "run") return run_workload(argv[2], argv[3]);
    if (argc >= 3 && std::string(argv[1]) == "bench") return run_bench(argv[2]);
    std::cout << "{\"error\":\"BAD_ARGS\"}\n";
    return 1;
}
