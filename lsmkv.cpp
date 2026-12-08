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
#include <memory>
#include <mutex>
#include <optional>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <thread>
#include <tuple>
#include <unordered_map>
#include <vector>

namespace fs = std::filesystem;

#ifdef LSM_TRACE
#include <cstdarg>
static std::mutex g_trace_mu;
static void tr(const char *fmt, ...) {
    char buf[2048];
    va_list ap;
    va_start(ap, fmt);
    std::vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    std::lock_guard<std::mutex> lk(g_trace_mu);
    std::fprintf(stderr, "[trace] %s\n", buf);
}
#else
#define tr(...) ((void)0)
#endif

// ---------------------------------------------------------------------------
// Small binary codec / CRC helpers (little-endian, bounds-checked readers)
// ---------------------------------------------------------------------------

static uint32_t crc32_ieee(const uint8_t *p, size_t n) {
    static uint32_t table[256];
    static bool table_ready = false;
    if (!table_ready) {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int j = 0; j < 8; ++j) c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            table[i] = c;
        }
        table_ready = true;
    }
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; ++i) c = table[(c ^ p[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

static void put_u32(std::string &o, uint32_t v) {
    o.push_back(char(v & 0xFF)); o.push_back(char((v >> 8) & 0xFF));
    o.push_back(char((v >> 16) & 0xFF)); o.push_back(char((v >> 24) & 0xFF));
}
static void put_u64(std::string &o, uint64_t v) {
    for (int i = 0; i < 8; ++i) o.push_back(char((v >> (i * 8)) & 0xFF));
}
static uint32_t get_u32(const uint8_t *p) {
    return uint32_t(p[0]) | (uint32_t(p[1]) << 8) | (uint32_t(p[2]) << 16) | (uint32_t(p[3]) << 24);
}
static uint64_t get_u64(const uint8_t *p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i) v |= uint64_t(p[i]) << (i * 8);
    return v;
}

// Bounds-checked cursor over a byte buffer.
struct Reader {
    const uint8_t *p;
    size_t n;
    size_t pos = 0;
    bool ok = true;
    Reader(const uint8_t *buf, size_t len) : p(buf), n(len) {}
    bool need(size_t k) { if (pos + k > n) { ok = false; return false; } return true; }
    uint32_t u32() { if (!need(4)) return 0; uint32_t v = get_u32(p + pos); pos += 4; return v; }
    uint64_t u64() { if (!need(8)) return 0; uint64_t v = get_u64(p + pos); pos += 8; return v; }
    uint8_t u8() { if (!need(1)) return 0; return p[pos++]; }
    const uint8_t *bytes(size_t k) { if (!need(k)) return nullptr; const uint8_t *r = p + pos; pos += k; return r; }
};

static std::string json_esc(const std::string &s) {
    std::string o;
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o.push_back('\\'); o.push_back(char(c)); }
        else if (c == '\n') { o.push_back('\\'); o.push_back('n'); }
        else if (c == '\r') { o.push_back('\\'); o.push_back('r'); }
        else if (c == '\t') { o.push_back('\\'); o.push_back('t'); }
        else o.push_back(char(c));
    }
    return o;
}

enum OpKind : uint8_t { OP_PUT = 1, OP_DEL = 2 };

static constexpr char WAL_MAGIC[4] = {'W', 'A', 'L', '2'};
static constexpr char SST_MAGIC[4] = {'S', 'S', 'T', '2'};
static constexpr uint32_t U32_MAX = 0xFFFFFFFFu;
static constexpr uint64_t MAX_FRAME_PAYLOAD = 64ull * 1024 * 1024;

struct Entry {
    std::string key;
    uint64_t seq = 0;
    uint8_t kind = OP_PUT;
    std::string val;
};

struct SstFile {
    uint64_t id = 0;
    int level = 0;
    std::string path;
    std::vector<Entry> rows;
};

struct Mutation {
    uint8_t kind = OP_PUT;
    std::string key;
    std::string val;
};

class KvEngine {
public:
    explicit KvEngine(std::string dir);
    ~KvEngine();

    uint64_t put(const std::string &k, const std::string &v);
    uint64_t del(const std::string &k);
    uint64_t write_batch(const std::vector<std::tuple<uint8_t, std::string, std::string>> &ops);
    void write_half_batch(const std::string &k1, const std::string &v1,
                          const std::string &k2, const std::string &v2);

    uint64_t snap_open(const std::string &name);
    void snap_close(const std::string &name);

    std::optional<std::string> get_at(const std::string &k, uint64_t snap) const;
    std::optional<std::string> get_latest(const std::string &k) const;

    void flush();
    void compact();

    bool crash_truncate(uint64_t drop_bytes);
    bool crash_corrupt_tail(uint64_t offset_from_end);
    bool reopen();

    std::string concurrent_test(int threads, int ops_per_thread);

    double write_amp() const;
    uint64_t max_seq() const;
    size_t live_keys() const;

private:
    struct Version {
        uint64_t seq;
        bool del;
        std::string val;
    };

    std::string dir_;
    mutable std::mutex mu_;
    std::ofstream wal_;
    std::map<std::string, std::vector<Version>> mem_;
    std::vector<SstFile> tables_;
    std::map<std::string, uint64_t> snaps_;
    uint64_t seq_ = 0;
    uint64_t file_id_ = 0;
    uint64_t manifest_seq_ = 0;
    uint64_t disk_bytes_ = 0;
    uint64_t logical_bytes_ = 0;

    std::string wal_path() const { return dir_ + "/wal.log"; }
    std::string manifest_path() const { return dir_ + "/MANIFEST"; }

    static std::string encode_frame(uint64_t first_seq, const std::vector<Mutation> &ops);
    void commit_mutations_locked(std::vector<Mutation> ops);
    void append_wal_bytes_locked(const char *data, size_t n);

    void load_from_disk_locked();
    bool reopen_locked();
    void load_manifest_locked();
    void load_sst_locked(const std::string &path, uint64_t id, int level);
    void replay_wal_locked();
    void truncate_wal_locked(uint64_t good_end);
    void remove_orphan_files_locked(const std::vector<std::string> &referenced);
    void save_manifest_locked();
    void write_sst_locked(int level, std::vector<Entry> rows);
    void flush_locked();
    void compact_locked();
    uint64_t snapshot_floor_locked() const;
    static const Entry *lookup_table(const SstFile &f, const std::string &k, uint64_t snap);
};

KvEngine::KvEngine(std::string dir) : dir_(std::move(dir)) {
    fs::create_directories(dir_);
    // No other threads exist yet; the mutex is not held during construction.
    load_from_disk_locked();
    wal_.open(wal_path(), std::ios::binary | std::ios::app);
}

KvEngine::~KvEngine() {
    std::lock_guard<std::mutex> lk(mu_);
    if (wal_.is_open()) {
        wal_.flush();
        wal_.close();
    }
}

std::string KvEngine::encode_frame(uint64_t first_seq, const std::vector<Mutation> &ops) {
    std::string payload;
    put_u64(payload, first_seq);
    put_u32(payload, uint32_t(ops.size()));
    for (const Mutation &op : ops) {
        put_u32(payload, uint32_t(op.key.size()));
        if (op.kind == OP_DEL) put_u32(payload, U32_MAX);
        else put_u32(payload, uint32_t(op.val.size()));
        payload += op.key;
        if (op.kind == OP_PUT) payload += op.val;
    }
    std::string frame;
    frame.append(WAL_MAGIC, 4);
    put_u32(frame, uint32_t(payload.size()));
    put_u32(frame, crc32_ieee(reinterpret_cast<const uint8_t *>(payload.data()), payload.size()));
    frame += payload;
    return frame;
}

void KvEngine::append_wal_bytes_locked(const char *data, size_t n) {
    if (n == 0) return;
    wal_.write(data, static_cast<std::streamsize>(n));
    wal_.flush();
    disk_bytes_ += n;
}

void KvEngine::commit_mutations_locked(std::vector<Mutation> ops) {
    if (ops.empty()) return;
    const uint64_t first = seq_ + 1;
    std::string frame = encode_frame(first, ops);
    append_wal_bytes_locked(frame.data(), frame.size());
    uint64_t s = first;
    for (Mutation &op : ops) {
        logical_bytes_ += op.key.size() + (op.kind == OP_PUT ? op.val.size() : size_t(1));
        Version v{s, op.kind == OP_DEL, op.kind == OP_PUT ? op.val : std::string()};
        mem_[op.key].push_back(std::move(v));
        ++s;
    }
    seq_ = first + uint64_t(ops.size()) - 1;
}

uint64_t KvEngine::put(const std::string &k, const std::string &v) {
    std::lock_guard<std::mutex> lk(mu_);
    commit_mutations_locked({Mutation{OP_PUT, k, v}});
    return seq_;
}

uint64_t KvEngine::del(const std::string &k) {
    std::lock_guard<std::mutex> lk(mu_);
    commit_mutations_locked({Mutation{OP_DEL, k, std::string()}});
    return seq_;
}

uint64_t KvEngine::write_batch(const std::vector<std::tuple<uint8_t, std::string, std::string>> &ops) {
    std::lock_guard<std::mutex> lk(mu_);
    std::vector<Mutation> ms;
    ms.reserve(ops.size());
    for (const auto &op : ops) ms.push_back(Mutation{std::get<0>(op), std::get<1>(op), std::get<2>(op)});
    commit_mutations_locked(std::move(ms));
    return seq_;
}

void KvEngine::write_half_batch(const std::string &k1, const std::string &v1,
                                const std::string &k2, const std::string &v2) {
    std::lock_guard<std::mutex> lk(mu_);
    std::vector<Mutation> ops = {Mutation{OP_PUT, k1, v1}, Mutation{OP_PUT, k2, v2}};
    const std::string frame = encode_frame(seq_ + 1, ops);
    // Simulate a torn / uncommitted batch: persist only a prefix of the frame so
    // the length/checksum can never validate. seq_ and mem_ are untouched.
    const size_t cut = frame.size() / 2;
    append_wal_bytes_locked(frame.data(), cut);
}

uint64_t KvEngine::snap_open(const std::string &name) {
    std::lock_guard<std::mutex> lk(mu_);
    snaps_[name] = seq_;
    return seq_;
}

void KvEngine::snap_close(const std::string &name) {
    std::lock_guard<std::mutex> lk(mu_);
    snaps_.erase(name);
}

uint64_t KvEngine::snapshot_floor_locked() const {
    uint64_t floor = seq_;
    for (const auto &kv : snaps_) floor = std::min(floor, kv.second);
    return floor;
}

const Entry *KvEngine::lookup_table(const SstFile &f, const std::string &k, uint64_t snap) {
    const std::vector<Entry> &r = f.rows;
    auto lo = std::lower_bound(r.begin(), r.end(), k,
        [](const Entry &e, const std::string &key) { return e.key < key; });
    auto hi = std::upper_bound(r.begin(), r.end(), k,
        [](const std::string &key, const Entry &e) { return key < e.key; });
    if (lo == hi) return nullptr;
    auto it = std::upper_bound(lo, hi, snap,
        [](uint64_t s, const Entry &e) { return s < e.seq; });
    if (it == lo) return nullptr;
    --it;
    return &*it;
}

std::optional<std::string> KvEngine::get_at(const std::string &k, uint64_t snap) const {
    std::lock_guard<std::mutex> lk(mu_);
    bool have = false, is_del = false;
    uint64_t best_seq = 0;
    std::string best_val;
    auto consider = [&](uint64_t seq, bool deleted, const std::string &val) {
        if (seq <= snap && (!have || seq > best_seq)) {
            have = true;
            best_seq = seq;
            is_del = deleted;
            best_val = val;
        }
    };

    auto mit = mem_.find(k);
    if (mit != mem_.end()) {
        const std::vector<Version> &vs = mit->second;
        auto it = std::upper_bound(vs.begin(), vs.end(), snap,
            [](uint64_t s, const Version &v) { return s < v.seq; });
        if (it != vs.begin()) {
            --it;
            consider(it->seq, it->del, it->val);
        }
    }
    for (const SstFile &f : tables_) {
        const Entry *e = lookup_table(f, k, snap);
        if (e) consider(e->seq, e->kind == OP_DEL, e->val);
    }
    if (!have || is_del) return std::nullopt;
    return best_val;
}

std::optional<std::string> KvEngine::get_latest(const std::string &k) const {
    return get_at(k, std::numeric_limits<uint64_t>::max());
}

double KvEngine::write_amp() const {
    std::lock_guard<std::mutex> lk(mu_);
    return logical_bytes_ ? double(disk_bytes_) / double(logical_bytes_) : 0.0;
}

uint64_t KvEngine::max_seq() const {
    std::lock_guard<std::mutex> lk(mu_);
    return seq_;
}

size_t KvEngine::live_keys() const {
    std::lock_guard<std::mutex> lk(mu_);
    std::map<std::string, std::pair<uint64_t, uint8_t>> state;
    auto upd = [&](const std::string &k, uint64_t s, uint8_t kind) {
        auto it = state.find(k);
        if (it == state.end() || s > it->second.first) state[k] = {s, kind};
    };
    for (const auto &kv : mem_)
        for (const Version &v : kv.second) upd(kv.first, v.seq, v.del ? OP_DEL : OP_PUT);
    for (const SstFile &f : tables_)
        for (const Entry &e : f.rows) upd(e.key, e.seq, e.kind);
    size_t n = 0;
    for (const auto &kv : state) if (kv.second.second == OP_PUT) ++n;
    return n;
}

void KvEngine::load_manifest_locked() {
    std::ifstream ifs(manifest_path());
    if (!ifs) return;
    std::string tag;
    if (!(ifs >> tag) || tag != "M2") return;
    ifs >> file_id_ >> manifest_seq_;
    while (ifs >> tag) {
        uint64_t fid = 0;
        int lvl = 0;
        if (tag == "F" && (ifs >> fid >> lvl)) {
            std::string p = dir_ + "/L" + std::to_string(lvl) + "_" + std::to_string(fid) + ".sst";
            load_sst_locked(p, fid, lvl);
        }
    }
}

void KvEngine::load_sst_locked(const std::string &path, uint64_t id, int level) {
    std::ifstream sf(path, std::ios::binary);
    if (!sf) return;
    std::vector<uint8_t> b((std::istreambuf_iterator<char>(sf)), std::istreambuf_iterator<char>());
    if (b.size() < 12) return;
    if (std::memcmp(b.data(), SST_MAGIC, 4) != 0) return;
    const uint32_t cnt = get_u32(b.data() + 4);
    if (crc32_ieee(b.data(), b.size() - 4) != get_u32(b.data() + b.size() - 4)) return;

    Reader r(b.data() + 8, b.size() - 8 - 4);
    std::vector<Entry> rows;
    rows.reserve(cnt > 1000000 ? 1000000u : cnt);
    for (uint32_t i = 0; i < cnt; ++i) {
        uint64_t s = r.u64();
        uint8_t kind = r.u8();
        uint32_t kl = r.u32();
        uint32_t vl = r.u32();
        const uint8_t *kp = r.bytes(kl);
        const uint8_t *vp = r.bytes(vl);
        if (!r.ok || kp == nullptr || vp == nullptr) return;
        Entry e;
        e.seq = s;
        e.kind = (kind == OP_DEL) ? OP_DEL : OP_PUT;
        e.key.assign(reinterpret_cast<const char *>(kp), kl);
        e.val.assign(reinterpret_cast<const char *>(vp), vl);
        rows.push_back(std::move(e));
    }
    if (!r.ok || r.pos != r.n) return;
    tables_.push_back(SstFile{id, level, path, std::move(rows)});
    file_id_ = std::max(file_id_, id);
}

void KvEngine::truncate_wal_locked(uint64_t good_end) {
    std::error_code ec;
    fs::resize_file(wal_path(), good_end, ec);
}

void KvEngine::remove_orphan_files_locked(const std::vector<std::string> &referenced_names) {
    std::error_code ec;
    for (fs::directory_iterator it(dir_, ec), end; it != end; it.increment(ec)) {
        if (ec) break;
        const fs::path &p = it->path();
        const std::string name = p.filename().string();
        if (name == "MANIFEST" || name == "wal.log" || name == "LOCK") continue;
        if (name.size() >= 4 && name.compare(name.size() - 4, 4, ".tmp") == 0) {
            fs::remove(p, ec);
            continue;
        }
        if (name.size() > 4 && name.rfind("L", 0) == 0 &&
            name.compare(name.size() - 4, 4, ".sst") == 0) {
            bool live = false;
            for (const std::string &n : referenced_names) if (n == name) { live = true; break; }
            if (!live) fs::remove(p, ec);
        }
    }
}

void KvEngine::replay_wal_locked() {
    const std::string wp = wal_path();
    std::ifstream ifs(wp, std::ios::binary);
    if (!ifs) return;
    std::string buf((std::istreambuf_iterator<char>(ifs)), std::istreambuf_iterator<char>());
    const uint8_t *base = reinterpret_cast<const uint8_t *>(buf.data());

    size_t pos = 0;
    size_t good_end = 0;
    while (pos < buf.size()) {
        if (buf.size() - pos < 12) break;                       // torn frame header
        if (std::memcmp(base + pos, WAL_MAGIC, 4) != 0) break;  // unknown/corrupt marker
        const uint32_t plen = get_u32(base + pos + 4);
        const uint32_t crc = get_u32(base + pos + 8);
        if (plen < 12 || plen > MAX_FRAME_PAYLOAD) break;
        const size_t frame_end = pos + 12 + plen;
        if (frame_end > buf.size()) break;                      // half-written frame
        if (crc32_ieee(base + pos + 12, plen) != crc) break;   // checksum damaged

        Reader r(base + pos + 12, plen);
        const uint64_t first = r.u64();
        const uint32_t cnt = r.u32();
        if (!r.ok || cnt == 0 || cnt > MAX_FRAME_PAYLOAD / 8 || first == 0) break;

        std::vector<Mutation> ops;
        ops.reserve(cnt);
        bool parse_ok = true;
        for (uint32_t i = 0; i < cnt; ++i) {
            const uint32_t kl = r.u32();
            const uint32_t vl = r.u32();
            const uint8_t *kp = r.bytes(kl);
            const bool deleted = (vl == U32_MAX);
            const uint8_t *vp = deleted ? nullptr : r.bytes(vl);
            if (!r.ok || kp == nullptr || (!deleted && vp == nullptr)) { parse_ok = false; break; }
            Mutation m;
            m.kind = deleted ? OP_DEL : OP_PUT;
            m.key.assign(reinterpret_cast<const char *>(kp), kl);
            if (!deleted) m.val.assign(reinterpret_cast<const char *>(vp), vl);
            ops.push_back(std::move(m));
        }
        if (!parse_ok || r.pos != r.n) break;

        const uint64_t last = first + uint64_t(cnt) - 1;
        // Frames at or below the manifest checkpoint are already in SST files
        // (flush publishes the table + manifest before truncating the WAL).
        if (last > manifest_seq_) {
            uint64_t s = first;
            for (Mutation &m : ops) {
                Version v{s, m.kind == OP_DEL, m.kind == OP_PUT ? m.val : std::string()};
                mem_[m.key].push_back(std::move(v));
                ++s;
            }
            seq_ = std::max(seq_, last);
        }
        pos = frame_end;
        good_end = pos;
    }

    // Drop any torn/corrupt tail so the instance always boots and new appends
    // start from a clean frame boundary.
    if (good_end < buf.size()) truncate_wal_locked(static_cast<uint64_t>(good_end));

    seq_ = std::max(seq_, manifest_seq_);
    // Preserve sequence space for snapshots that outlive a tail truncation.
    for (const auto &kv : snaps_) seq_ = std::max(seq_, kv.second);
}

void KvEngine::load_from_disk_locked() {
    load_manifest_locked();
    std::vector<std::string> names;
    names.reserve(tables_.size());
    for (const SstFile &f : tables_) names.push_back(f.path.substr(f.path.find_last_of('/') + 1));
    remove_orphan_files_locked(names);
    replay_wal_locked();
}

void KvEngine::save_manifest_locked() {
    std::string data = "M2 " + std::to_string(file_id_) + " " + std::to_string(seq_) + "\n";
    for (const SstFile &f : tables_)
        data += "F " + std::to_string(f.id) + " " + std::to_string(f.level) + "\n";
    const std::string tmp = manifest_path() + ".tmp";
    {
        std::ofstream ofs(tmp, std::ios::binary | std::ios::trunc);
        ofs.write(data.data(), static_cast<std::streamsize>(data.size()));
    }
    std::error_code ec;
    fs::rename(tmp, manifest_path(), ec);
    if (ec) {
        std::ofstream ofs(manifest_path(), std::ios::binary | std::ios::trunc);
        ofs << data;
    }
    manifest_seq_ = seq_;
}

bool KvEngine::reopen_locked() {
    if (wal_.is_open()) {
        wal_.flush();
        wal_.close();
    }
    mem_.clear();
    tables_.clear();
    seq_ = 0;
    file_id_ = 0;
    manifest_seq_ = 0;
    // Named snapshots are intentionally retained: workload scripts keep using
    // their sequence numbers across the simulated restart.
    load_from_disk_locked();
    wal_.open(wal_path(), std::ios::binary | std::ios::app);
    return true;
}

bool KvEngine::reopen() {
    std::lock_guard<std::mutex> lk(mu_);
    return reopen_locked();
}

bool KvEngine::crash_truncate(uint64_t drop_bytes) {
    std::lock_guard<std::mutex> lk(mu_);
    if (wal_.is_open()) {
        wal_.flush();
        wal_.close();
    }
    const std::string wp = wal_path();
    std::error_code ec;
    if (fs::exists(wp, ec)) {
        const uint64_t sz = fs::file_size(wp, ec);
        const uint64_t new_size = (drop_bytes >= sz) ? 0 : sz - drop_bytes;
        fs::resize_file(wp, new_size, ec);
    }
    return reopen_locked();
}

bool KvEngine::crash_corrupt_tail(uint64_t offset_from_end) {
    std::lock_guard<std::mutex> lk(mu_);
    if (wal_.is_open()) {
        wal_.flush();
        wal_.close();
    }
    const std::string wp = wal_path();
    std::error_code ec;
    if (fs::exists(wp, ec)) {
        const uint64_t sz = fs::file_size(wp, ec);
        if (sz > 0 && offset_from_end > 0 && offset_from_end <= sz) {
            std::fstream io(wp, std::ios::in | std::ios::out | std::ios::binary);
            const std::streamoff at = static_cast<std::streamoff>(sz - offset_from_end);
            char c = 0;
            io.seekg(at);
            io.read(&c, 1);
            c = static_cast<char>(c ^ char(0xFF));
            io.seekp(at);
            io.write(&c, 1);
            io.flush();
        }
    }
    return reopen_locked();
}

// Retain exactly the versions any open snapshot can still read: for each key
// keep the newest version with seq <= floor (the oldest snapshot's view) and
// every version newer than floor. Tombstones are retained like values.
static void merge_group_rows(const std::vector<const SstFile *> &srcs,
                            uint64_t floor, std::vector<Entry> &out) {
    std::map<std::string, std::vector<Entry>> by_key;
    for (const SstFile *f : srcs)
        for (const Entry &e : f->rows) by_key[e.key].push_back(e);
    for (auto &kv : by_key) {
        std::vector<Entry> &vers = kv.second;
        std::sort(vers.begin(), vers.end(), [](const Entry &a, const Entry &b) {
            return a.seq < b.seq;
        });
        size_t p = 0;
        while (p < vers.size() && vers[p].seq <= floor) ++p;
        if (p > 0) out.push_back(vers[p - 1]);
        for (size_t j = p; j < vers.size(); ++j) out.push_back(vers[j]);
    }
}

void KvEngine::write_sst_locked(int level, std::vector<Entry> rows) {
    std::sort(rows.begin(), rows.end(), [](const Entry &a, const Entry &b) {
        if (a.key != b.key) return a.key < b.key;
        return a.seq < b.seq;
    });
    std::string buf;
    buf.append(SST_MAGIC, 4);
    put_u32(buf, uint32_t(rows.size()));
    for (const Entry &e : rows) {
        put_u64(buf, e.seq);
        buf.push_back(static_cast<char>(e.kind));
        put_u32(buf, uint32_t(e.key.size()));
        put_u32(buf, uint32_t(e.val.size()));
        buf += e.key;
        buf += e.val;
    }
    put_u32(buf, crc32_ieee(reinterpret_cast<const uint8_t *>(buf.data()), buf.size()));

    const uint64_t fid = ++file_id_;
    const std::string path = dir_ + "/L" + std::to_string(level) + "_" + std::to_string(fid) + ".sst";
    const std::string tmp = path + ".tmp";
    {
        std::ofstream ofs(tmp, std::ios::binary | std::ios::trunc);
        ofs.write(buf.data(), static_cast<std::streamsize>(buf.size()));
    }
    std::error_code ec;
    fs::rename(tmp, path, ec);
    if (ec) {
        std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
        ofs.write(buf.data(), static_cast<std::streamsize>(buf.size()));
        std::error_code ec2;
        fs::remove(tmp, ec2);
    }
    disk_bytes_ += buf.size();
    tables_.push_back(SstFile{fid, level, path, std::move(rows)});
}

void KvEngine::flush_locked() {
    if (mem_.empty()) return;
    std::vector<Entry> all;
    size_t total = 0;
    for (const auto &kv : mem_) total += kv.second.size();
    all.reserve(total);
    for (auto &kv : mem_) {
        for (Version &v : kv.second)
            all.push_back(Entry{kv.first, v.seq, v.del ? OP_DEL : OP_PUT, v.val});
    }
    mem_.clear();
    write_sst_locked(0, std::move(all));
    save_manifest_locked();

    // The new table plus manifest are durable; the WAL is now redundant.
    if (wal_.is_open()) {
        wal_.flush();
        wal_.close();
    }
    std::error_code ec;
    fs::resize_file(wal_path(), 0, ec);
    wal_.open(wal_path(), std::ios::binary | std::ios::app);
}

void KvEngine::flush() {
    std::lock_guard<std::mutex> lk(mu_);
    flush_locked();
}

void KvEngine::compact_locked() {
    if (tables_.empty()) return;

    struct Interval {
        size_t idx;
        std::string lo;
        std::string hi;
    };
    std::vector<Interval> iv;
    std::vector<char> nonempty(tables_.size(), 0);
    for (size_t i = 0; i < tables_.size(); ++i) {
        const std::vector<Entry> &rows = tables_[i].rows;
        if (rows.empty()) continue;
        nonempty[i] = 1;
        iv.push_back({i, rows.front().key, rows.back().key});
    }
    if (iv.empty()) return;

    std::sort(iv.begin(), iv.end(), [](const Interval &a, const Interval &b) {
        if (a.lo != b.lo) return a.lo < b.lo;
        return a.hi < b.hi;
    });

    // Connected components of key-range overlap. Disjoint files are never
    // rewritten, which keeps compaction write amplification near one extra
    // copy of the logical data instead of rewriting the whole history.
    std::vector<std::vector<size_t>> groups;
    std::vector<size_t> cur;
    std::string cur_hi;
    bool have = false;
    for (const Interval &x : iv) {
        if (!have || x.lo > cur_hi) {
            if (!cur.empty()) groups.push_back(std::move(cur));
            cur.clear();
            cur.push_back(x.idx);
            cur_hi = x.hi;
            have = true;
        } else {
            cur.push_back(x.idx);
            if (x.hi > cur_hi) cur_hi = x.hi;
        }
    }
    if (!cur.empty()) groups.push_back(std::move(cur));

    // Decide whether anything actually has to happen BEFORE moving any table
    // out of tables_: a steady-state catalog of disjoint L1 files is a pure
    // no-op and must leave the catalog (and its row vectors) untouched.
    bool need_work = false;
    for (const std::vector<size_t> &g : groups) {
        if (g.size() >= 2 || tables_[g[0]].level == 0) { need_work = true; break; }
    }
    if (!need_work) return;

    const uint64_t floor = snapshot_floor_locked();
    tr("compact work n=%zu floor=%llu", tables_.size(), (unsigned long long)floor);
#ifdef LSM_TRACE
    for (const SstFile &f : tables_)
        tr("  in id=%llu lvl=%d rows=%zu", (unsigned long long)f.id, f.level, f.rows.size());
#endif

    std::vector<SstFile> next_catalog;
    next_catalog.reserve(tables_.size());
    std::vector<std::string> obsolete_paths;
    std::vector<char> consumed(tables_.size(), 0);
    std::error_code fs_ec;

    for (const std::vector<size_t> &g : groups) {
        if (g.size() == 1) {
            const size_t idx = g[0];
            consumed[idx] = 1;
            SstFile &f = tables_[idx];
            if (f.level == 0) {
                // L0 -> L1 promotion: rename the file so its on-disk name
                // matches the level recorded in the manifest, then relabel.
                const std::string new_path =
                    dir_ + "/L1_" + std::to_string(f.id) + ".sst";
                fs::rename(f.path, new_path, fs_ec);
                if (!fs_ec) f.path = new_path;
                f.level = 1;
                tr("  promote id=%llu -> %s", (unsigned long long)f.id, f.path.c_str());
            }
            next_catalog.push_back(std::move(f));
            continue;
        }

        std::vector<const SstFile *> srcs;
        srcs.reserve(g.size());
        for (size_t idx : g) {
            consumed[idx] = 1;
            srcs.push_back(&tables_[idx]);
            obsolete_paths.push_back(tables_[idx].path);
        }
        std::vector<Entry> merged;
        merge_group_rows(srcs, floor, merged);

        write_sst_locked(1, std::move(merged));
        // write_sst_locked appended the new file to tables_; move it into the
        // new catalog and remove the temporary slot from the old vector.
        SstFile output = std::move(tables_.back());
        tables_.pop_back();
        tr("  merge group -> id=%llu rows=%zu", (unsigned long long)output.id, output.rows.size());
        next_catalog.push_back(std::move(output));
    }

    // Defensive carry-over for any table excluded from interval grouping
    // (e.g. an empty-row file); never silently drop catalog entries.
    for (size_t i = 0; i < tables_.size(); ++i) {
        if (!consumed[i]) next_catalog.push_back(std::move(tables_[i]));
    }

    tables_ = std::move(next_catalog);
    save_manifest_locked();
    tr("compact commit n=%zu", tables_.size());
#ifdef LSM_TRACE
    for (const SstFile &f : tables_)
        tr("  out id=%llu lvl=%d rows=%zu", (unsigned long long)f.id, f.level, f.rows.size());
#endif

    // Publish the new catalog first, then reclaim the superseded files.
    for (const std::string &p : obsolete_paths) {
        tr("  remove %s", p.c_str());
        fs::remove(p, fs_ec);
    }
}

void KvEngine::compact() {
    std::lock_guard<std::mutex> lk(mu_);
    compact_locked();
}

std::string KvEngine::concurrent_test(int threads, int ops_per_thread) {
    if (threads < 1) threads = 1;
    if (ops_per_thread < 1) ops_per_thread = 1;

    // Stable baseline whose history the long snapshot must preserve.
    for (int i = 0; i < 64; ++i)
        put("base_" + std::to_string(i), "v0_" + std::to_string(i));
    flush();
    const std::string snap_name = "__concurrent_snapshot__";
    const uint64_t snap = snap_open(snap_name);

    std::atomic<bool> stop{false};
    std::atomic<int> failures{0};
    std::mutex err_mu;
    std::string first_error;
    auto record = [&](const std::string &why) {
        if (failures.fetch_add(1, std::memory_order_relaxed) == 0) {
            std::lock_guard<std::mutex> lk(err_mu);
            first_error = why;
        }
    };

    // Long-lived snapshot readers: every read must observe the immutable v0
    // baseline even while writers update/delete those keys and compaction runs.
    std::vector<std::thread> readers;
    for (int r = 0; r < 2; ++r) {
        readers.emplace_back([&, r]() {
            uint64_t checks = 0;
            while (!stop.load(std::memory_order_acquire)) {
                const int i = int((checks * 7u + uint64_t(r) * 13u) % 64u);
                const std::string key = "base_" + std::to_string(i);
                std::optional<std::string> v = get_at(key, snap);
                if (!v.has_value() || *v != "v0_" + std::to_string(i)) {
                    record("snapshot mismatch at " + key + " got=" + (v ? *v : std::string("<null>")));
                }
                ++checks;
                if ((checks & 31u) == 0) std::this_thread::sleep_for(std::chrono::microseconds(100));
                else std::this_thread::yield();
            }
        });
    }

    // Dedicated background layer-compaction thread interleaved with writes.
    std::thread compactor([&]() {
        while (!stop.load(std::memory_order_acquire)) {
            compact();
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    });

    // Concurrent writer threads.
    std::vector<std::thread> writers;
    for (int t = 0; t < threads; ++t) {
        writers.emplace_back([&, t]() {
            try {
                for (int i = 0; i < ops_per_thread; ++i) {
                    put("t" + std::to_string(t) + "_k" + std::to_string(i),
                        "val_" + std::to_string(t) + "_" + std::to_string(i));
                    if (i % 7 == 0)
                        put("base_" + std::to_string(i % 64), "mut_" + std::to_string(t));
                    if (i % 11 == 0)
                        del("base_" + std::to_string((i + 3) % 64));
                    if (i % 50 == 49) flush();
                }
            } catch (const std::exception &e) {
                record(std::string("writer exception: ") + e.what());
            }
        });
    }
    for (std::thread &w : writers) w.join();

    // Every committed per-writer key must be visible afterwards.
    for (int t = 0; t < threads; ++t) {
        for (int i = 0; i < ops_per_thread; ++i) {
            const std::string key = "t" + std::to_string(t) + "_k" + std::to_string(i);
            const std::string expected = "val_" + std::to_string(t) + "_" + std::to_string(i);
            std::optional<std::string> v = get_latest(key);
            if (!v.has_value() || *v != expected) record("lost committed key " + key);
        }
    }

    stop.store(true, std::memory_order_release);
    compactor.join();
    for (std::thread &r : readers) r.join();

    snap_close(snap_name);

    if (failures.load(std::memory_order_acquire) == 0) return "CONCURRENT_OK";
    std::lock_guard<std::mutex> lk(err_mu);
    std::string dump = "|CATALOG tables=" + std::to_string(tables_.size()) +
                       " mem=" + std::to_string(mem_.size()) + " seq=" + std::to_string(seq_);
    for (const SstFile &f : tables_)
        dump += " [id" + std::to_string(f.id) + "L" + std::to_string(f.level) +
                " rows=" + std::to_string(f.rows.size()) + "]";
    return "CONCURRENT_FAIL:" + first_error + dump;
}

static int run_workload(const std::string &wl, const std::string &dbdir) {
    std::ifstream ifs(wl);
    if (!ifs) {
        std::cout << "{\"error\":\"BAD_ARGS\"}\n";
        return 1;
    }
    KvEngine db(dbdir);
    std::unordered_map<std::string, uint64_t> snaps;
    std::vector<std::optional<std::string>> reads;
    bool in_b = false;
    std::vector<std::tuple<uint8_t, std::string, std::string>> bops;
    std::string line;
    while (std::getline(ifs, line)) {
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd) || cmd[0] == '#') continue;
        if (cmd == "PUT") {
            std::string k, v;
            iss >> k >> v;
            if (in_b) bops.emplace_back(OP_PUT, k, v);
            else db.put(k, v);
        } else if (cmd == "DEL") {
            std::string k;
            iss >> k;
            if (in_b) bops.emplace_back(OP_DEL, k, std::string());
            else db.del(k);
        } else if (cmd == "BATCH_BEGIN") {
            in_b = true;
            bops.clear();
        } else if (cmd == "BATCH_COMMIT") {
            db.write_batch(bops);
            bops.clear();
            in_b = false;
        } else if (cmd == "GET") {
            std::string k;
            iss >> k;
            reads.push_back(db.get_latest(k));
        } else if (cmd == "SNAP_OPEN") {
            std::string n;
            iss >> n;
            snaps[n] = db.snap_open(n);
        } else if (cmd == "SNAP_GET") {
            std::string n, k;
            iss >> n >> k;
            uint64_t s = 0;
            auto it = snaps.find(n);
            if (it != snaps.end()) s = it->second;
            reads.push_back(db.get_at(k, s));
        } else if (cmd == "SNAP_CLOSE") {
            std::string n;
            iss >> n;
            db.snap_close(n);
            snaps.erase(n);
        } else if (cmd == "FLUSH") {
            db.flush();
        } else if (cmd == "COMPACT") {
            db.compact();
        } else if (cmd == "CRASH_TRUNCATE") {
            uint64_t d = 0;
            iss >> d;
            if (!db.crash_truncate(d)) {
                std::cout << "{\"error\":\"WAL_CORRUPT\"}\n";
                return 1;
            }
        } else if (cmd == "CRASH_CORRUPT_TAIL") {
            uint64_t o = 0;
            iss >> o;
            if (!db.crash_corrupt_tail(o)) {
                std::cout << "{\"error\":\"WAL_CORRUPT\"}\n";
                return 1;
            }
        } else if (cmd == "CRASH_HALF_BATCH") {
            std::string k1, v1, k2, v2;
            iss >> k1 >> v1 >> k2 >> v2;
            db.write_half_batch(k1, v1, k2, v2);
            db.reopen();
        } else if (cmd == "CONCURRENT_TEST") {
            int th = 4, ops = 200;
            iss >> th >> ops;
            reads.push_back(std::optional<std::string>(db.concurrent_test(th, ops)));
        }
        // Unknown directives are ignored for forward compatibility.
    }
    std::cout << "{\"ok\":true,\"reads\":[";
    for (size_t i = 0; i < reads.size(); ++i) {
        if (i) std::cout << ",";
        if (!reads[i]) std::cout << "null";
        else std::cout << "\"" << json_esc(*reads[i]) << "\"";
    }
    std::cout << "],\"write_amp\":" << std::fixed << std::setprecision(4) << db.write_amp()
              << ",\"live_keys\":" << db.live_keys()
              << ",\"max_seq\":" << db.max_seq() << "}\n";
    return 0;
}

static int run_bench(const std::string &dbdir) {
    const auto t0 = std::chrono::steady_clock::now();
    KvEngine db(dbdir);
    const std::string payload(200, 'x');
    for (int seg = 0; seg < 24; ++seg) {
        char prefix[16];
        std::snprintf(prefix, sizeof(prefix), "seg%02d_", seg);
        for (int i = 0; i < 300; ++i) {
            char kbuf[32];
            std::snprintf(kbuf, sizeof(kbuf), "%s%04d", prefix, i);
            db.put(kbuf, payload + std::to_string(seg * 1000 + i));
        }
        db.flush();
        if (seg % 2 == 1) db.compact();
    }
    const auto t1 = std::chrono::steady_clock::now();
    const double sec = std::chrono::duration<double>(t1 - t0).count();

    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);

    uint64_t h = 14695981039346656037ULL;
    for (int seg = 0; seg < 24; ++seg) {
        char kbuf[32];
        std::snprintf(kbuf, sizeof(kbuf), "seg%02d_%04d", seg, 123);
        std::optional<std::string> v = db.get_latest(kbuf);
        if (v) for (unsigned char c : *v) { h ^= c; h *= 1099511628211ULL; }
    }
    std::cout << "{\"ok\":true,\"seconds\":" << std::fixed << std::setprecision(6) << sec
              << ",\"write_amp\":" << std::fixed << std::setprecision(4) << db.write_amp()
              << ",\"max_rss\":" << ru.ru_maxrss
              << ",\"checksum\":\"" << std::hex << std::setw(16) << std::setfill('0') << h
              << "\"}\n";
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 4 && std::string(argv[1]) == "run") return run_workload(argv[2], argv[3]);
    if (argc >= 3 && std::string(argv[1]) == "bench") return run_bench(argv[2]);
    std::cout << "{\"error\":\"BAD_ARGS\"}\n";
    return 1;
}






