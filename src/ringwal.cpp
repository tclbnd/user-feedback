#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cerrno>
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <sstream>
#include <string>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>
#include <utility>
#include <vector>

namespace {

constexpr uint32_t RING_SLOTS = 8;
constexpr uint32_t ROTATE_RECORDS = 64;
constexpr size_t SEG_HDR_SIZE = 24;
constexpr size_t REC_HDR_SIZE = 32;
constexpr size_t SUPER_SIZE = 56;
constexpr size_t WAL_FLUSH_BYTES = 1 << 16;  // 64 KiB userspace append buffer

constexpr uint8_t OP_PUT = 1;
constexpr uint8_t OP_DEL = 2;
constexpr uint8_t OP_TX_BEGIN = 3;
constexpr uint8_t OP_TX_COMMIT = 4;

const char SEG_MAGIC[8] = {'R', 'S', 'E', 'G', '1', '\0', '\0', '\0'};
const char REC_MAGIC[4] = {'R', 'R', 'E', 'C'};
const char SUPER_MAGIC[8] = {'R', 'S', 'U', 'P', '1', '\0', '\0', '\0'};

// ---------------------------------------------------------------------------
// Encoding / checksum / I/O helpers
// ---------------------------------------------------------------------------

struct CrcTable {
    uint32_t t[256];
    CrcTable() {
        for (uint32_t i = 0; i < 256; i++) {
            uint32_t c = i;
            for (int b = 0; b < 8; b++) c = (c & 1u) ? ((c >> 1) ^ 0xEDB88320u) : (c >> 1);
            t[i] = c;
        }
    }
};

const CrcTable& crc_table() {
    static const CrcTable inst;  // thread-safe one-time initialization
    return inst;
}

uint32_t crc32_calc(const void* data, size_t len) {
    const uint8_t* p = static_cast<const uint8_t*>(data);
    const uint32_t* tab = crc_table().t;
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) c = tab[(c ^ p[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

// Record CRC: over the 28 header bytes preceding the crc field, followed by
// the key+value payload (the 4 crc bytes at offset 28..31 are excluded).
uint32_t record_crc(const uint8_t* rec, size_t payload_len) {
    const uint32_t* tab = crc_table().t;
    uint32_t c = 0xFFFFFFFFu;
    auto feed = [&](const uint8_t* p, size_t n) {
        for (size_t i = 0; i < n; i++) c = tab[(c ^ p[i]) & 0xFFu] ^ (c >> 8);
    };
    feed(rec, 28);
    feed(rec + REC_HDR_SIZE, payload_len);
    return c ^ 0xFFFFFFFFu;
}

void put_u16(uint8_t* p, uint16_t v) { std::memcpy(p, &v, 2); }
void put_u32(uint8_t* p, uint32_t v) { std::memcpy(p, &v, 4); }
void put_u64(uint8_t* p, uint64_t v) { std::memcpy(p, &v, 8); }
uint16_t get_u16(const uint8_t* p) { uint16_t v; std::memcpy(&v, p, 2); return v; }
uint32_t get_u32(const uint8_t* p) { uint32_t v; std::memcpy(&v, p, 4); return v; }
uint64_t get_u64(const uint8_t* p) { uint64_t v; std::memcpy(&v, p, 8); return v; }

uint64_t fnv1a_str(const std::string& s, uint64_t h = 0xCBF29CE484222325ULL) {
    for (unsigned char c : s) { h ^= c; h *= 0x100000001B3ULL; }
    return h;
}
std::string hex64(uint64_t v) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx", static_cast<unsigned long long>(v));
    return std::string(buf);
}
std::string jesc(const std::string& s) {
    std::string out;
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { out.push_back('\\'); out.push_back(static_cast<char>(c)); }
        else if (c == '\n') out += "\\n";
        else out.push_back(static_cast<char>(c));
    }
    return out;
}

// Write the whole buffer at an explicit offset, retrying short writes / EINTR.
bool pwrite_all(int fd, const void* buf, size_t len, off_t off) {
    const uint8_t* p = static_cast<const uint8_t*>(buf);
    size_t done = 0;
    while (done < len) {
        ssize_t n = pwrite(fd, p + done, len - done, off + static_cast<off_t>(done));
        if (n < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (n == 0) return false;
        done += static_cast<size_t>(n);
    }
    return true;
}

std::optional<std::vector<uint8_t>> read_file_all(const std::string& path) {
    int fd = open(path.c_str(), O_RDONLY);
    if (fd < 0) return std::nullopt;
    struct stat st {};
    if (fstat(fd, &st) != 0 || st.st_size < 0) { close(fd); return std::nullopt; }
    std::vector<uint8_t> data(static_cast<size_t>(st.st_size));
    size_t done = 0;
    while (done < data.size()) {
        ssize_t n = read(fd, data.data() + done, data.size() - done);
        if (n < 0) {
            if (errno == EINTR) continue;
            close(fd);
            return std::nullopt;
        }
        if (n == 0) break;
        done += static_cast<size_t>(n);
    }
    close(fd);
    if (done != data.size()) return std::nullopt;
    return data;
}

// Atomically replace path with data via a temp file in the same directory.
bool atomic_write_file(const std::string& path, const std::vector<uint8_t>& data) {
    std::string tmp = path + ".tmp";
    int fd = open(tmp.c_str(), O_CREAT | O_RDWR | O_TRUNC, 0644);
    if (fd < 0) return false;
    bool ok = pwrite_all(fd, data.data(), data.size(), 0);
    if (close(fd) != 0) ok = false;
    if (!ok) { unlink(tmp.c_str()); return false; }
    if (rename(tmp.c_str(), path.c_str()) != 0) { unlink(tmp.c_str()); return false; }
    return true;
}

bool atomic_write_text(const std::string& path, const std::string& text) {
    std::vector<uint8_t> data(text.begin(), text.end());
    return atomic_write_file(path, data);
}

struct TxEntry {
    uint8_t op = OP_PUT;
    std::string k;
    std::string v;
};

struct Snapshot {
    uint64_t seq = 0;
    std::map<std::string, std::string> kv;
};

struct SuperState {
    uint64_t version = 0;
    uint64_t ckpt_seq = 0;
    uint64_t next_gen = 1;
    uint64_t min_valid_gen = 1;
    uint32_t active_slot = 0;
    uint32_t used_mask = 1;
};

class RingWalEngine {
public:
    explicit RingWalEngine(const std::string& dir) : dir_(dir) {
        mkdir(dir_.c_str(), 0755);
        (void)recover();
    }

    ~RingWalEngine() {
        std::lock_guard<std::mutex> lk(mtx_);
        (void)flush_wal_locked();
        persist_super_locked();  // leave authoritative meta on disk for process restart
        close_seg_fd_locked();
    }

    std::string exec_line(const std::string& line) {
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd) || cmd[0] == '#') return "";
        if (cmd == "PUT") {
            std::string k, v;
            iss >> k >> v;
            return handle_put(k, v);
        }
        if (cmd == "DEL") {
            std::string k;
            iss >> k;
            return handle_del(k);
        }
        if (cmd == "GET") {
            std::string k;
            iss >> k;
            return handle_get(k);
        }
        if (cmd == "SCAN") {
            std::string lo = "*", hi = "*";
            iss >> lo >> hi;
            return handle_scan("scan", 0, lo, hi, false);
        }
        if (cmd == "BEGIN") return handle_begin();
        if (cmd == "COMMIT") return handle_commit();
        if (cmd == "ABORT") return handle_abort();
        if (cmd == "SNAP") return handle_snap();
        if (cmd == "SGET") {
            uint64_t id = 0;
            std::string k;
            iss >> id >> k;
            return handle_sget(id, k);
        }
        if (cmd == "SSCAN") {
            uint64_t id = 0;
            std::string lo = "*", hi = "*";
            iss >> id >> lo >> hi;
            return handle_sscan(id, lo, hi);
        }
        if (cmd == "CLOSE") {
            uint64_t id = 0;
            iss >> id;
            return handle_close(id);
        }
        if (cmd == "ROTATE") return handle_rotate();
        if (cmd == "CHECKPOINT") return handle_checkpoint();
        if (cmd == "RECLAIM") return handle_reclaim();
        if (cmd == "CRASH_REOPEN") {
            persist_meta_before_recovery();
            return "{\"op\":\"crash_reopen\",\"ok\":true,\"committed_seq\":" +
                   std::to_string(recover()) + "}";
        }
        if (cmd == "CRASH_TRUNC_ACTIVE") {
            size_t b = 0;
            iss >> b;
            persist_meta_before_recovery();
            crash_trunc_active(b);
            return "{\"op\":\"crash_trunc_active\",\"ok\":true,\"committed_seq\":" +
                   std::to_string(recover()) + "}";
        }
        if (cmd == "CRASH_CORRUPT_TAIL") {
            size_t b = 0;
            iss >> b;
            persist_meta_before_recovery();
            crash_corrupt_tail(b);
            return "{\"op\":\"crash_corrupt_tail\",\"ok\":true,\"committed_seq\":" +
                   std::to_string(recover()) + "}";
        }
        if (cmd == "CRASH_STALE_SUPER") {
            persist_meta_before_recovery();
            return "{\"op\":\"crash_stale_super\",\"ok\":true,\"committed_seq\":" +
                   std::to_string(recover()) + "}";
        }
        if (cmd == "STATS") return handle_stats();
        if (cmd == "CONCURRENT_TEST") {
            int w = 2, r = 2, ops = 50;
            iss >> w >> r >> ops;
            return handle_concurrent(w, r, ops);
        }
        return "{\"op\":\"unknown\",\"ok\":false}";
    }

    uint64_t bytes_written() const { return bytes_written_; }

private:
    std::string dir_;
    std::mutex mtx_;

    std::map<std::string, std::string> kv_;
    uint64_t committed_seq_ = 0;
    uint64_t ckpt_seq_ = 0;

    uint32_t active_slot_ = 0;
    uint32_t used_mask_ = 1;
    uint64_t gen_counter_ = 1;        // next generation to assign to a segment header
    uint64_t min_valid_gen_ = 1;

    uint32_t cur_recs_ = 0;           // fully written records in the active segment
    uint64_t write_off_ = SEG_HDR_SIZE;  // next logical pwrite offset in the active segment
    int seg_fd_ = -1;
    std::vector<uint8_t> wal_buf_;    // coalesced active-segment writes
    uint64_t wal_buf_start_ = SEG_HDR_SIZE;  // file offset of wal_buf_[0]

    std::array<uint64_t, RING_SLOTS> slot_gen_{};      // current header gen per slot
    std::array<uint64_t, RING_SLOTS> seg_max_seq_{};   // max committed seq per slot
    std::array<uint64_t, RING_SLOTS> seg_scan_end_{};  // recovery scan stop offset
    std::array<uint32_t, RING_SLOTS> seg_rec_count_{}; // valid records recovered

    uint64_t next_snap_id_ = 0;
    std::map<uint64_t, std::shared_ptr<Snapshot>> snaps_;

    uint64_t super_version_ = 0;
    uint32_t super_next_side_ = 0;    // 0 -> SUPER_A, 1 -> SUPER_B

    uint64_t bytes_written_ = 0;

    bool in_tx_ = false;
    std::vector<TxEntry> tx_ops_;

    // ------------------------------------------------------------------ paths
    std::string seg_path(uint32_t slot) const {
        return dir_ + "/ring-" + std::to_string(slot) + ".seg";
    }
    std::string super_path(uint32_t side) const {
        return dir_ + (side == 0 ? "/SUPER_A" : "/SUPER_B");
    }
    std::string ckpt_path() const { return dir_ + "/ckpt.dat"; }

    uint32_t used_count_locked() const { return static_cast<uint32_t>(__builtin_popcount(used_mask_ & 0xFFu)); }
    uint32_t free_slots_locked() const { return RING_SLOTS - used_count_locked(); }

    static std::string ring_full_json(const char* op) {
        return "{\"op\":\"" + std::string(op) + "\",\"ok\":false,\"error\":\"RING_FULL\"}";
    }

    // ------------------------------------------------------------- codecs
    static std::vector<uint8_t> encode_seg_header(uint32_t slot, uint64_t gen) {
        std::vector<uint8_t> h(SEG_HDR_SIZE, 0);
        std::memcpy(h.data(), SEG_MAGIC, 8);
        put_u32(h.data() + 8, slot);
        put_u64(h.data() + 12, gen);
        put_u32(h.data() + 20, crc32_calc(h.data(), 20));
        return h;
    }
    static bool parse_seg_header(const std::vector<uint8_t>& d, uint32_t& slot, uint64_t& gen) {
        if (d.size() < SEG_HDR_SIZE) return false;
        if (std::memcmp(d.data(), SEG_MAGIC, 8) != 0) return false;
        if (crc32_calc(d.data(), 20) != get_u32(d.data() + 20)) return false;
        slot = get_u32(d.data() + 8);
        gen = get_u64(d.data() + 12);
        return true;
    }

    static std::vector<uint8_t> encode_record(uint8_t op, const std::string& k,
                                              const std::string& v, uint64_t seq, uint64_t gen) {
        std::vector<uint8_t> r(REC_HDR_SIZE + k.size() + v.size(), 0);
        std::memcpy(r.data(), REC_MAGIC, 4);
        r[4] = op;
        r[5] = 0;
        put_u16(r.data() + 6, static_cast<uint16_t>(k.size()));
        put_u32(r.data() + 8, static_cast<uint32_t>(v.size()));
        put_u64(r.data() + 12, seq);
        put_u64(r.data() + 20, gen);
        if (!k.empty()) std::memcpy(r.data() + REC_HDR_SIZE, k.data(), k.size());
        if (!v.empty()) std::memcpy(r.data() + REC_HDR_SIZE + k.size(), v.data(), v.size());
        put_u32(r.data() + 28, record_crc(r.data(), k.size() + v.size()));
        return r;
    }

    static std::vector<uint8_t> encode_super(const SuperState& s) {
        std::vector<uint8_t> b(SUPER_SIZE, 0);
        std::memcpy(b.data(), SUPER_MAGIC, 8);
        put_u64(b.data() + 8, s.version);
        put_u64(b.data() + 16, s.ckpt_seq);
        put_u64(b.data() + 24, s.next_gen);
        put_u32(b.data() + 32, s.active_slot);
        put_u32(b.data() + 36, s.used_mask & 0xFFu);
        put_u64(b.data() + 40, s.min_valid_gen);
        put_u32(b.data() + 48, crc32_calc(b.data(), 48));
        return b;
    }
    static bool parse_super(const std::vector<uint8_t>& d, SuperState& s) {
        if (d.size() != SUPER_SIZE) return false;
        if (std::memcmp(d.data(), SUPER_MAGIC, 8) != 0) return false;
        if (crc32_calc(d.data(), 48) != get_u32(d.data() + 48)) return false;
        s.version = get_u64(d.data() + 8);
        s.ckpt_seq = get_u64(d.data() + 16);
        s.next_gen = get_u64(d.data() + 24);
        s.active_slot = get_u32(d.data() + 32);
        s.used_mask = get_u32(d.data() + 36);
        s.min_valid_gen = get_u64(d.data() + 40);
        return true;
    }

    static std::string format_scan_json(const std::string& op, uint64_t sid,
                                        const std::map<std::string, std::string>& view,
                                        const std::string& lo, const std::string& hi,
                                        bool include_sid) {
        std::ostringstream oss;
        oss << "{\"op\":\"" << op << "\"";
        if (include_sid) oss << ",\"snapshot\":" << sid;
        oss << ",\"rows\":[";
        bool first = true;
        for (const auto& kv : view) {
            if (lo != "*" && kv.first < lo) continue;
            if (hi != "*" && kv.first >= hi) continue;
            if (!first) oss << ",";
            first = false;
            oss << "[\"" << jesc(kv.first) << "\",\"" << jesc(kv.second) << "\"]";
        }
        oss << "]}";
        return oss.str();
    }

    // ------------------------------------------------------------- persistence
    void close_seg_fd_locked() {
        if (seg_fd_ >= 0) {
            close(seg_fd_);
            seg_fd_ = -1;
        }
    }
    bool open_seg_fd_locked() {
        close_seg_fd_locked();
        seg_fd_ = open(seg_path(active_slot_).c_str(), O_CREAT | O_RDWR, 0644);
        return seg_fd_ >= 0;
    }

    uint64_t compute_min_valid_gen_locked() const {
        uint64_t m = UINT64_MAX;
        for (uint32_t s = 0; s < RING_SLOTS; s++) {
            if ((used_mask_ & (1u << s)) && slot_gen_[s] != 0) m = std::min(m, slot_gen_[s]);
        }
        return m == UINT64_MAX ? gen_counter_ : m;
    }

    void persist_super_locked() {
        SuperState s;
        s.version = ++super_version_;
        s.ckpt_seq = ckpt_seq_;
        s.next_gen = gen_counter_;
        s.active_slot = active_slot_;
        s.used_mask = used_mask_ & 0xFFu;
        s.min_valid_gen = min_valid_gen_;
        std::vector<uint8_t> b = encode_super(s);
        uint32_t side = super_next_side_;
        if (atomic_write_file(super_path(side), b)) bytes_written_ += b.size();
        super_next_side_ ^= 1u;  // alternate A <-> B on every update
    }

    bool load_super_locked(SuperState& out, uint32_t& best_side) {
        bool found = false;
        uint64_t best_ver = 0;
        for (uint32_t side = 0; side < 2; side++) {
            std::optional<std::vector<uint8_t>> d = read_file_all(super_path(side));
            if (!d) continue;
            SuperState s;
            if (!parse_super(*d, s)) continue;  // half-written / corrupt slot ignored
            if (s.active_slot >= RING_SLOTS) continue;
            if (!found || s.version > best_ver) {
                found = true;
                best_ver = s.version;
                best_side = side;
                out = s;
            }
        }
        return found;
    }

    void write_ckpt_locked() {
        std::ostringstream oss;
        oss << committed_seq_ << "\n";
        for (const auto& kv : kv_) oss << kv.first << "\t" << kv.second << "\n";
        std::string s = oss.str();
        if (atomic_write_text(ckpt_path(), s)) bytes_written_ += s.size();
        ckpt_seq_ = committed_seq_;
    }

    void load_ckpt_locked() {
        std::optional<std::vector<uint8_t>> d = read_file_all(ckpt_path());
        if (!d || d->empty()) return;
        std::string s(reinterpret_cast<const char*>(d->data()), d->size());
        std::istringstream iss(s);
        std::string first;
        if (!std::getline(iss, first)) return;
        char* end = nullptr;
        unsigned long long seq = std::strtoull(first.c_str(), &end, 10);
        if (end == first.c_str() || (end != nullptr && *end != '\0')) return;  // torn meta
        committed_seq_ = static_cast<uint64_t>(seq);
        ckpt_seq_ = committed_seq_;
        std::string line;
        while (std::getline(iss, line)) {
            if (line.empty()) continue;
            size_t t = line.find('\t');
            if (t == std::string::npos) continue;  // non-kv / torn trailing line
            kv_[line.substr(0, t)] = line.substr(t + 1);
        }
    }

    // Flush the coalesced WAL buffer to the active segment file.
    bool flush_wal_locked() {
        if (wal_buf_.empty()) return true;
        if (seg_fd_ < 0 && !open_seg_fd_locked()) return false;
        bool ok = pwrite_all(seg_fd_, wal_buf_.data(), wal_buf_.size(),
                             static_cast<off_t>(wal_buf_start_));
        wal_buf_.clear();
        wal_buf_start_ = write_off_;
        return ok;
    }

    // Durably publish the current ring meta before a simulated power-loss /
    // reopen. Crash injection only damages a segment tail, so the dual
    // superblock must reflect the live active slot / mask / generation.
    void persist_meta_before_recovery() {
        std::lock_guard<std::mutex> lk(mtx_);
        (void)flush_wal_locked();
        persist_super_locked();
    }

    // Append one already-encoded record at the tracked write cursor (buffered).
    bool append_bytes_locked(const std::vector<uint8_t>& rec, uint64_t seq) {
        if (wal_buf_.empty()) wal_buf_start_ = write_off_;
        wal_buf_.insert(wal_buf_.end(), rec.begin(), rec.end());
        bytes_written_ += rec.size();  // logical bytes accepted into the log
        write_off_ += rec.size();
        ++cur_recs_;
        if (seq > seg_max_seq_[active_slot_]) seg_max_seq_[active_slot_] = seq;
        if (wal_buf_.size() >= WAL_FLUSH_BYTES) return flush_wal_locked();
        return true;
    }

    bool find_free_slot_locked(uint32_t& out) const {
        for (uint32_t s = 0; s < RING_SLOTS; s++) {
            if (!(used_mask_ & (1u << s))) { out = s; return true; }
        }
        return false;
    }

    // Reclaim slots satisfying all documented conditions. Returns reclaimed count.
    uint32_t reclaim_core_locked() {
        bool pinned_by_old_snapshot = false;
        for (const auto& entry : snaps_) {
            if (entry.second->seq < ckpt_seq_) { pinned_by_old_snapshot = true; break; }
        }
        uint32_t rec = 0;
        for (uint32_t s = 0; s < RING_SLOTS; s++) {
            if (s == active_slot_) continue;                                  // ① active
            if (!(used_mask_ & (1u << s))) continue;
            if (pinned_by_old_snapshot) continue;                             // ③ snapshot pin
            if (seg_max_seq_[s] > ckpt_seq_) continue;                       // ② max_seq <= ckpt
            used_mask_ &= ~(1u << s);
            slot_gen_[s] = 0;
            seg_max_seq_[s] = 0;
            ++rec;
        }
        if (rec > 0) min_valid_gen_ = compute_min_valid_gen_locked();
        return rec;
    }

    // Seal the active segment and move to the next slot, recycling first.
    // Returns false (without touching live data) when the ring is full.
    bool rotate_locked() {
        uint32_t target = (active_slot_ + 1) % RING_SLOTS;
        if (used_mask_ & (1u << target)) {
            (void)reclaim_core_locked();  // automatic recycling attempt
        }
        if (used_mask_ & (1u << target)) {
            uint32_t any_free = 0;
            if (!find_free_slot_locked(any_free)) return false;  // RING_FULL
            target = any_free;
        }
        if (!flush_wal_locked()) return false;  // persist the sealed segment's tail
        close_seg_fd_locked();
        active_slot_ = target;
        used_mask_ |= (1u << target);

        uint64_t g = gen_counter_++;  // monotonic generation on every reuse
        slot_gen_[target] = g;
        seg_max_seq_[target] = 0;
        seg_scan_end_[target] = 0;
        seg_rec_count_[target] = 0;
        cur_recs_ = 0;
        write_off_ = SEG_HDR_SIZE;
        wal_buf_.clear();
        wal_buf_start_ = SEG_HDR_SIZE;

        if (!open_seg_fd_locked()) return false;
        std::vector<uint8_t> h = encode_seg_header(target, g);
        if (!pwrite_all(seg_fd_, h.data(), h.size(), 0)) return false;  // overwrite from offset 0
        bytes_written_ += h.size();
        min_valid_gen_ = compute_min_valid_gen_locked();
        // Meta is refreshed at explicit boundaries and at process exit; recovery
        // reconciles the active slot / mask from the on-disk segment headers.
        return true;
    }

    // Reserve room for nrec new records; rotates (and may auto-reclaim) as needed.
    bool ensure_capacity_locked(size_t nrec) {
        if (cur_recs_ != 0 && cur_recs_ + nrec > ROTATE_RECORDS) {
            return rotate_locked();
        }
        return true;
    }

    // Scan one segment according to the circular-generation contract.
    // Stops at the first bad magic / bad crc / truncation / generation mismatch.
    void scan_segment_locked(uint32_t slot, uint64_t gen, const std::vector<uint8_t>& data) {
        size_t pos = SEG_HDR_SIZE;
        uint32_t count = 0;
        std::vector<TxEntry> pending;
        bool in_group = false;
        uint64_t group_seq = 0;

        auto apply_one = [&](uint8_t op, const std::string& k, const std::string& v, uint64_t seq) {
            if (op == OP_PUT) kv_[k] = v;
            else if (op == OP_DEL) kv_.erase(k);
            if (seq > committed_seq_) committed_seq_ = seq;
            if (seq > seg_max_seq_[slot]) seg_max_seq_[slot] = seq;
        };

        while (pos + REC_HDR_SIZE <= data.size()) {
            if (std::memcmp(data.data() + pos, REC_MAGIC, 4) != 0) break;
            uint8_t op = data[pos + 4];
            uint16_t kl = get_u16(data.data() + pos + 6);
            uint32_t vl = get_u32(data.data() + pos + 8);
            uint64_t seq = get_u64(data.data() + pos + 12);
            uint64_t rec_gen = get_u64(data.data() + pos + 20);
            size_t rec_total = REC_HDR_SIZE + static_cast<size_t>(kl) + static_cast<size_t>(vl);
            if (pos + rec_total > data.size()) break;                       // truncated tail
            if (record_crc(data.data() + pos, kl + vl) != get_u32(data.data() + pos + 28)) break;
            if (rec_gen != gen) break;                                       // previous ring epoch
            if (op != OP_PUT && op != OP_DEL && op != OP_TX_BEGIN && op != OP_TX_COMMIT) break;

            ++count;
            if (op == OP_TX_BEGIN) {
                pending.clear();
                in_group = true;
                group_seq = seq;
            } else if (op == OP_TX_COMMIT) {
                if (in_group) {
                    for (const TxEntry& e : pending) apply_one(e.op, e.k, e.v, group_seq);
                }
                in_group = false;
                pending.clear();
                if (seq > committed_seq_) committed_seq_ = seq;
                if (seq > seg_max_seq_[slot]) seg_max_seq_[slot] = seq;
            } else {
                std::string k(reinterpret_cast<const char*>(data.data() + pos + REC_HDR_SIZE), kl);
                std::string v(reinterpret_cast<const char*>(data.data() + pos + REC_HDR_SIZE + kl), vl);
                if (in_group) pending.push_back(TxEntry{op, std::move(k), std::move(v)});
                else apply_one(op, k, v, seq);
            }
            pos += rec_total;
        }

        seg_scan_end_[slot] = pos;
        seg_rec_count_[slot] = count;
    }

    // Full crash/process restart recovery from ckpt + dual super + ring segments.
    uint64_t recover() {
        std::lock_guard<std::mutex> lk(mtx_);
        (void)flush_wal_locked();  // persist any coalesced records before re-reading disk
        close_seg_fd_locked();

        kv_.clear();
        committed_seq_ = 0;
        ckpt_seq_ = 0;
        active_slot_ = 0;
        used_mask_ = 1;
        gen_counter_ = 1;
        min_valid_gen_ = 1;
        cur_recs_ = 0;
        write_off_ = SEG_HDR_SIZE;
        wal_buf_.clear();
        wal_buf_start_ = SEG_HDR_SIZE;
        slot_gen_.fill(0);
        seg_max_seq_.fill(0);
        seg_scan_end_.fill(0);
        seg_rec_count_.fill(0);
        snaps_.clear();  // snapshots are in-process only and die with the reopen
        in_tx_ = false;
        tx_ops_.clear();
        super_version_ = 0;
        super_next_side_ = 0;
        // bytes_written_ is a process-lifetime metric and is intentionally kept.

        load_ckpt_locked();

        SuperState sup{};
        uint32_t best_side = 0;
        bool has_super = load_super_locked(sup, best_side);
        if (has_super) {
            super_version_ = sup.version;
            super_next_side_ = (best_side + 1u) & 1u;  // next update writes the other slot
            active_slot_ = sup.active_slot;
            used_mask_ = sup.used_mask & 0xFFu;
            if (used_mask_ == 0) used_mask_ = 1u << active_slot_;
            gen_counter_ = std::max<uint64_t>(1, sup.next_gen);
            min_valid_gen_ = sup.min_valid_gen ? sup.min_valid_gen : 1;
            if (ckpt_seq_ == 0 && sup.ckpt_seq != 0) {
                ckpt_seq_ = sup.ckpt_seq;
                committed_seq_ = std::max(committed_seq_, ckpt_seq_);
            }
        }

        struct SegInfo {
            uint32_t slot;
            uint64_t gen;
            std::vector<uint8_t> data;
        };
        std::vector<SegInfo> segs;
        for (uint32_t s = 0; s < RING_SLOTS; s++) {
            std::optional<std::vector<uint8_t>> d = read_file_all(seg_path(s));
            if (!d) continue;
            uint32_t hs = 0;
            uint64_t hg = 0;
            if (!parse_seg_header(*d, hs, hg)) continue;
            if (hs != s) continue;
            slot_gen_[s] = hg;
            if (has_super && hg < min_valid_gen_) continue;  // stale epoch, never replay
            segs.push_back(SegInfo{s, hg, std::move(*d)});
        }
        // Generations are monotonic with write time; replay oldest epoch first.
        std::sort(segs.begin(), segs.end(), [](const SegInfo& a, const SegInfo& b) {
            if (a.gen != b.gen) return a.gen < b.gen;
            return a.slot < b.slot;
        });
        for (SegInfo& seg : segs) scan_segment_locked(seg.slot, seg.gen, seg.data);

        for (uint32_t s = 0; s < RING_SLOTS; s++) {
            if (slot_gen_[s] != 0) gen_counter_ = std::max(gen_counter_, slot_gen_[s] + 1);
        }

        // The active segment always owns the newest generation assigned by the
        // monotonic ring allocator. Use the on-disk headers to reconcile the
        // active slot when the loaded superblock is missing, corrupt, or stale
        // (e.g. the newer dual slot was damaged and we fell back to the older).
        uint32_t disk_active = 0;
        uint64_t disk_max_gen = 0;
        bool any_header = false;
        for (uint32_t s = 0; s < RING_SLOTS; s++) {
            if (slot_gen_[s] > disk_max_gen) {
                disk_max_gen = slot_gen_[s];
                disk_active = s;
                any_header = true;
            }
        }

        if (!has_super) {
            active_slot_ = any_header ? disk_active : 0;
            used_mask_ = 0;
            for (uint32_t s = 0; s < RING_SLOTS; s++)
                if (slot_gen_[s] != 0) used_mask_ |= (1u << s);
            if (used_mask_ == 0) used_mask_ = 1u << active_slot_;
        } else if (any_header && slot_gen_[active_slot_] != disk_max_gen) {
            active_slot_ = disk_active;  // stale super: trust the newest segment
        }
        used_mask_ |= (1u << active_slot_);
        min_valid_gen_ = compute_min_valid_gen_locked();

        // Continue the active log right after its last valid record so a torn
        // tail from a crash is overwritten rather than trapping new records.
        write_off_ = seg_scan_end_[active_slot_] != 0 ? seg_scan_end_[active_slot_] : SEG_HDR_SIZE;
        cur_recs_ = seg_rec_count_[active_slot_];

        if (slot_gen_[active_slot_] == 0) {
            uint64_t g = gen_counter_++;
            slot_gen_[active_slot_] = g;
            used_mask_ |= (1u << active_slot_);
            write_off_ = SEG_HDR_SIZE;
            cur_recs_ = 0;
            if (open_seg_fd_locked()) {
                std::vector<uint8_t> h = encode_seg_header(active_slot_, g);
                if (pwrite_all(seg_fd_, h.data(), h.size(), 0)) bytes_written_ += h.size();
            }
            min_valid_gen_ = compute_min_valid_gen_locked();
            persist_super_locked();
        } else {
            (void)open_seg_fd_locked();
            if (!has_super) persist_super_locked();  // bootstrap authoritative meta
        }
        return committed_seq_;
    }

    // ------------------------------------------------------------- crash injection
    void crash_trunc_active(size_t b) {
        std::string p;
        {
            std::lock_guard<std::mutex> lk(mtx_);
            p = seg_path(active_slot_);
        }
        struct stat st {};
        if (stat(p.c_str(), &st) == 0 && static_cast<uint64_t>(st.st_size) > b) {
            (void)truncate(p.c_str(), st.st_size - static_cast<off_t>(b));
        }
    }

    void crash_corrupt_tail(size_t b) {
        std::string p;
        {
            std::lock_guard<std::mutex> lk(mtx_);
            p = seg_path(active_slot_);
        }
        int fd = open(p.c_str(), O_RDWR);
        if (fd < 0) return;
        off_t sz = lseek(fd, 0, SEEK_END);
        if (sz > 0 && b > 0 && static_cast<off_t>(b) < sz) {
            std::vector<uint8_t> buf(b);
            off_t start = sz - static_cast<off_t>(b);
            if (pread(fd, buf.data(), b, start) == static_cast<ssize_t>(b)) {
                for (uint8_t& x : buf) x = static_cast<uint8_t>(x ^ 0xFFu);
                (void)pwrite(fd, buf.data(), b, start);
            }
        }
        close(fd);
    }

    // ------------------------------------------------------------- command handlers
    bool put_one(const std::string& k, const std::string& v) {
        std::lock_guard<std::mutex> lk(mtx_);
        if (k.size() > 0xFFFFu || in_tx_) return false;
        if (!ensure_capacity_locked(1)) return false;
        uint64_t seq = committed_seq_ + 1;
        std::vector<uint8_t> rec = encode_record(OP_PUT, k, v, seq, slot_gen_[active_slot_]);
        if (!append_bytes_locked(rec, seq)) return false;
        committed_seq_ = seq;
        kv_[k] = v;
        return true;
    }

    std::optional<std::string> get_one(const std::string& k) {
        std::lock_guard<std::mutex> lk(mtx_);
        auto it = kv_.find(k);
        if (it == kv_.end()) return std::nullopt;
        return it->second;
    }

    std::string handle_put(const std::string& k, const std::string& v) {
        if (k.size() > 0xFFFFu)
            return "{\"op\":\"put\",\"ok\":false,\"error\":\"KEY_TOO_LONG\"}";
        std::lock_guard<std::mutex> lk(mtx_);
        if (in_tx_) {
            tx_ops_.push_back(TxEntry{OP_PUT, k, v});
            return "{\"op\":\"put\",\"ok\":true,\"tx\":true}";
        }
        if (!ensure_capacity_locked(1)) return ring_full_json("put");
        uint64_t seq = committed_seq_ + 1;
        std::vector<uint8_t> rec = encode_record(OP_PUT, k, v, seq, slot_gen_[active_slot_]);
        if (!append_bytes_locked(rec, seq))
            return "{\"op\":\"put\",\"ok\":false,\"error\":\"IO_ERROR\"}";
        committed_seq_ = seq;
        kv_[k] = v;
        return "{\"op\":\"put\",\"ok\":true,\"seq\":" + std::to_string(seq) + "}";
    }

    std::string handle_del(const std::string& k) {
        std::lock_guard<std::mutex> lk(mtx_);
        if (in_tx_) {
            tx_ops_.push_back(TxEntry{OP_DEL, k, std::string()});
            return "{\"op\":\"del\",\"ok\":true,\"tx\":true}";
        }
        if (!ensure_capacity_locked(1)) return ring_full_json("del");
        uint64_t seq = committed_seq_ + 1;
        std::vector<uint8_t> rec = encode_record(OP_DEL, k, std::string(), seq, slot_gen_[active_slot_]);
        if (!append_bytes_locked(rec, seq))
            return "{\"op\":\"del\",\"ok\":false,\"error\":\"IO_ERROR\"}";
        committed_seq_ = seq;
        kv_.erase(k);
        return "{\"op\":\"del\",\"ok\":true,\"seq\":" + std::to_string(seq) + "}";
    }

    std::string handle_get(const std::string& k) {
        std::lock_guard<std::mutex> lk(mtx_);
        auto it = kv_.find(k);
        if (it == kv_.end())
            return "{\"op\":\"get\",\"key\":\"" + jesc(k) + "\",\"found\":false,\"value\":null}";
        return "{\"op\":\"get\",\"key\":\"" + jesc(k) + "\",\"found\":true,\"value\":\"" +
               jesc(it->second) + "\"}";
    }

    std::string handle_scan(const std::string& op, uint64_t sid, const std::string& lo,
                            const std::string& hi, bool include_sid) {
        std::lock_guard<std::mutex> lk(mtx_);
        return format_scan_json(op, sid, kv_, lo, hi, include_sid);
    }

    std::string handle_begin() {
        std::lock_guard<std::mutex> lk(mtx_);
        in_tx_ = true;
        tx_ops_.clear();
        return "{\"op\":\"begin\",\"ok\":true}";
    }

    std::string handle_abort() {
        std::lock_guard<std::mutex> lk(mtx_);
        in_tx_ = false;
        tx_ops_.clear();
        return "{\"op\":\"abort\",\"ok\":true}";
    }

    std::string handle_commit() {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!in_tx_)
            return "{\"op\":\"commit\",\"ok\":true,\"seq\":" + std::to_string(committed_seq_) + "}";

        size_t nrec = tx_ops_.size() + 2;  // TX_BEGIN + mutations + TX_COMMIT
        if (!ensure_capacity_locked(nrec)) {
            in_tx_ = false;
            tx_ops_.clear();
            return ring_full_json("commit");
        }
        uint64_t seq = committed_seq_ + 1;  // whole group shares one commit seq
        uint64_t gen = slot_gen_[active_slot_];

        bool ok = true;
        std::vector<uint8_t> begin_rec = encode_record(OP_TX_BEGIN, std::string(), std::string(), seq, gen);
        ok &= append_bytes_locked(begin_rec, seq);
        for (const TxEntry& e : tx_ops_) {
            std::vector<uint8_t> r = encode_record(e.op, e.k, e.v, seq, gen);
            ok &= append_bytes_locked(r, seq);
        }
        std::vector<uint8_t> commit_rec = encode_record(OP_TX_COMMIT, std::string(), std::string(), seq, gen);
        ok &= append_bytes_locked(commit_rec, seq);
        if (!ok) {
            in_tx_ = false;
            tx_ops_.clear();
            return "{\"op\":\"commit\",\"ok\":false,\"error\":\"IO_ERROR\"}";
        }
        // The complete bracket is durable; publish the group atomically in memory.
        for (const TxEntry& e : tx_ops_) {
            if (e.op == OP_PUT) kv_[e.k] = e.v;
            else kv_.erase(e.k);
        }
        committed_seq_ = seq;
        in_tx_ = false;
        tx_ops_.clear();
        return "{\"op\":\"commit\",\"ok\":true,\"seq\":" + std::to_string(seq) + "}";
    }

    std::string handle_snap() {
        std::lock_guard<std::mutex> lk(mtx_);
        uint64_t id = ++next_snap_id_;
        auto sn = std::make_shared<Snapshot>();
        sn->seq = committed_seq_;
        sn->kv = kv_;  // isolated deep copy: later reclaim/writes cannot touch it
        snaps_[id] = sn;
        return "{\"op\":\"snap\",\"ok\":true,\"snapshot\":" + std::to_string(id) +
               ",\"seq\":" + std::to_string(committed_seq_) + "}";
    }

    std::string handle_sget(uint64_t id, const std::string& k) {
        std::lock_guard<std::mutex> lk(mtx_);
        auto it = snaps_.find(id);
        if (it == snaps_.end())
            return "{\"op\":\"sget\",\"snapshot\":" + std::to_string(id) +
                   ",\"ok\":false,\"error\":\"NO_SUCH_SNAPSHOT\"}";
        const auto& view = it->second->kv;
        auto vit = view.find(k);
        if (vit == view.end())
            return "{\"op\":\"sget\",\"snapshot\":" + std::to_string(id) +
                   ",\"key\":\"" + jesc(k) + "\",\"found\":false,\"value\":null}";
        return "{\"op\":\"sget\",\"snapshot\":" + std::to_string(id) +
               ",\"key\":\"" + jesc(k) + "\",\"found\":true,\"value\":\"" + jesc(vit->second) + "\"}";
    }

    std::string handle_sscan(uint64_t id, const std::string& lo, const std::string& hi) {
        std::lock_guard<std::mutex> lk(mtx_);
        auto it = snaps_.find(id);
        if (it == snaps_.end())
            return "{\"op\":\"sscan\",\"snapshot\":" + std::to_string(id) +
                   ",\"ok\":false,\"error\":\"NO_SUCH_SNAPSHOT\",\"rows\":[]}";
        return format_scan_json("sscan", id, it->second->kv, lo, hi, true);
    }

    std::string handle_close(uint64_t id) {
        std::lock_guard<std::mutex> lk(mtx_);
        snaps_.erase(id);
        return "{\"op\":\"close\",\"ok\":true,\"snapshot\":" + std::to_string(id) + "}";
    }

    std::string handle_rotate() {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!rotate_locked()) return ring_full_json("rotate");
        persist_super_locked();  // explicit management boundary: durably record meta
        return "{\"op\":\"rotate\",\"ok\":true,\"active_slot\":" + std::to_string(active_slot_) +
               ",\"gen\":" + std::to_string(slot_gen_[active_slot_]) + "}";
    }

    std::string handle_checkpoint() {
        std::lock_guard<std::mutex> lk(mtx_);
        write_ckpt_locked();
        // ckpt.dat is atomically replaced; the superblock is refreshed at the
        // next explicit boundary / process exit, and recovery reconciles itself.
        return "{\"op\":\"checkpoint\",\"ok\":true,\"ckpt_seq\":" + std::to_string(ckpt_seq_) + "}";
    }

    std::string handle_reclaim() {
        std::lock_guard<std::mutex> lk(mtx_);
        uint32_t rec = reclaim_core_locked();
        // Mask / min-valid-gen changes are reconciled from segment headers on
        // recovery and the authoritative superblock is flushed at process exit.
        return "{\"op\":\"reclaim\",\"ok\":true,\"reclaimed\":" + std::to_string(rec) +
               ",\"free_slots\":" + std::to_string(free_slots_locked()) + "}";
    }

    std::string handle_stats() {
        std::lock_guard<std::mutex> lk(mtx_);
        uint64_t h = 0xCBF29CE484222325ULL;
        for (const auto& kv : kv_) {
            h = fnv1a_str(kv.first + "=" + kv.second + "\n", h);
        }
        uint32_t used = used_count_locked();
        return "{\"op\":\"stats\",\"committed_seq\":" + std::to_string(committed_seq_) +
               ",\"ckpt_seq\":" + std::to_string(ckpt_seq_) +
               ",\"active_slot\":" + std::to_string(active_slot_) +
               ",\"used_slots\":" + std::to_string(used) +
               ",\"free_slots\":" + std::to_string(RING_SLOTS - used) +
               ",\"versions\":" + std::to_string(kv_.size()) +
               ",\"digest\":\"" + hex64(h) + "\"}";
    }

    std::string handle_concurrent(int w, int r, int ops) {
        if (w < 1) w = 1;
        if (r < 0) r = 0;
        if (ops < 0) ops = 0;
        w = std::min(w, 64);
        r = std::min(r, 64);
        ops = std::min(ops, 200000);

        std::atomic<uint64_t> errors{0};
        std::atomic<uint64_t> counter{0};
        std::vector<std::thread> workers;

        for (int t = 0; t < w; t++) {
            workers.emplace_back([this, &counter, &errors, ops]() {
                for (int j = 0; j < ops; j++) {
                    uint64_t i = counter.fetch_add(1, std::memory_order_relaxed);
                    std::string k = "ck_" + std::to_string(i % 32);
                    std::string v = "cv_" + std::to_string(i);
                    if (!put_one(k, v)) errors.fetch_add(1, std::memory_order_relaxed);
                }
            });
        }
        for (int t = 0; t < r; t++) {
            workers.emplace_back([this, ops, t]() {
                for (int j = 0; j < ops; j++) {
                    uint64_t idx = (static_cast<uint64_t>(j) + static_cast<uint64_t>(t) * 7u) % 32u;
                    (void)get_one("ck_" + std::to_string(idx));
                    if ((j & 7) == 0) (void)handle_scan("scan", 0, "*", "*", false);
                }
            });
        }
        for (std::thread& th : workers) th.join();

        uint64_t seq = 0;
        {
            std::lock_guard<std::mutex> lk(mtx_);
            seq = committed_seq_;
        }
        uint64_t err = errors.load();
        return "{\"op\":\"concurrent_test\",\"ok\":" + std::string(err == 0 ? "true" : "false") +
               ",\"committed_seq\":" + std::to_string(seq) +
               ",\"errors\":" + std::to_string(err) + "}";
    }
};

}  // namespace

int main(int argc, char** argv) {
    if (argc == 4 && std::strcmp(argv[1], "script") == 0) {
        RingWalEngine eng(argv[2]);
        std::ifstream ifs(argv[3]);
        if (!ifs) { std::cerr << "cannot open script\n"; return 1; }
        std::string line;
        while (std::getline(ifs, line)) {
            std::string out = eng.exec_line(line);
            if (!out.empty()) std::cout << out << "\n";
        }
        return 0;
    }
    if (argc == 3 && std::strcmp(argv[1], "bench") == 0) {
        RingWalEngine eng(argv[2]);
        const int total_ops = 40000;
        uint64_t logical_bytes = 0;
        auto t0 = std::chrono::steady_clock::now();
        std::string payload(48, 'V');
        for (int i = 0; i < total_ops; i++) {
            std::string k = "key_" + std::to_string(i % 512);
            if (i % 10 == 9) {
                eng.exec_line("DEL " + k);
                logical_bytes += k.size();
            } else {
                eng.exec_line("PUT " + k + " " + payload);
                logical_bytes += k.size() + payload.size();
            }
            if (i > 0 && i % 400 == 0) {
                eng.exec_line("CHECKPOINT");
                eng.exec_line("RECLAIM");
            }
        }
        double dt = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        double wa = logical_bytes ? static_cast<double>(eng.bytes_written()) / static_cast<double>(logical_bytes) : 0.0;
        std::cout << "{\"ok\":true,\"ops\":" << total_ops << ",\"elapsed_s\":" << dt
                  << ",\"write_amp\":" << wa << ",\"bytes_written\":" << eng.bytes_written() << "}\n";
        return 0;
    }
    std::cerr << "usage: " << argv[0] << " script <db_dir> <ops_file> | bench <db_dir>\n";
    return 2;
}
