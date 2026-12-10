#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <errno.h>
#include <fcntl.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <mutex>
#include <set>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <thread>
#include <unistd.h>
#include <unordered_map>
#include <vector>

namespace fs = std::filesystem;

// ---------------------------------------------------------------------------
// Small utilities
// ---------------------------------------------------------------------------

// Canonical 64-bit FNV-1a over key NUL val NUL sequences in key order.
template <class Map>
static uint64_t fnv1a_dump(const Map &kv) {
    uint64_t h = 0xcbf29ce484222325ULL;
    auto upd = [&](const std::string &s) {
        for (unsigned char c : s) { h ^= c; h *= 0x100000001b3ULL; }
        h ^= 0; h *= 0x100000001b3ULL;
    };
    for (const auto &p : kv) {
        upd(p.first);
        upd(p.second);
    }
    return h;
}

// IEEE CRC32 (reflected poly 0xEDB88320), table driven.
static uint32_t crc32_ieee(const void *data, size_t len, uint32_t crc = 0) {
    static uint32_t table[256];
    static bool init = []() {
        for (uint32_t i = 0; i < 256; i++) {
            uint32_t c = i;
            for (int j = 0; j < 8; j++)
                c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            table[i] = c;
        }
        return true;
    }();
    (void)init;
    const auto *p = static_cast<const unsigned char *>(data);
    crc = ~crc;
    for (size_t i = 0; i < len; i++) crc = table[(crc ^ p[i]) & 0xffu] ^ (crc >> 8);
    return ~crc;
}

static void put_le64(std::string &b, uint64_t v) {
    char t[8];
    for (int i = 0; i < 8; i++) t[i] = (char)((v >> (8 * i)) & 0xff);
    b.append(t, 8);
}
static void put_le32(std::string &b, uint32_t v) {
    char t[4];
    for (int i = 0; i < 4; i++) t[i] = (char)((v >> (8 * i)) & 0xff);
    b.append(t, 4);
}
static uint64_t get_le64(const unsigned char *p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; i++) v |= (uint64_t)p[i] << (8 * i);
    return v;
}
static uint32_t get_le32(const unsigned char *p) {
    uint32_t v = 0;
    for (int i = 0; i < 4; i++) v |= (uint32_t)p[i] << (8 * i);
    return v;
}

static bool fsync_dir(const std::string &path) {
    int fd = ::open(path.c_str(), O_RDONLY);
    if (fd < 0) return false;
    int rc = ::fsync(fd);
    ::close(fd);
    return rc == 0;
}
static bool fsync_fd(int fd) {
    int rc = ::fsync(fd);
#ifdef MVCC_USE_FULLFSYNC
    if (rc == 0) rc = ::fcntl(fd, F_FULLFSYNC, 0);
#endif
    return rc == 0;
}
static void write_all(int fd, const void *buf, size_t len, uint64_t *written) {
    const auto *p = static_cast<const unsigned char *>(buf);
    size_t off = 0;
    while (off < len) {
        ssize_t n = ::write(fd, p + off, len - off);
        if (n < 0) { if (errno == EINTR) continue; return; }
        if (n == 0) return;
        off += (size_t)n;
    }
    if (written) *written += len;
}

// Explicit unsigned-byte lexicographic ordering.
struct ByteLess {
    bool operator()(const std::string &a, const std::string &b) const {
        return std::lexicographical_compare(
            reinterpret_cast<const unsigned char *>(a.data()),
            reinterpret_cast<const unsigned char *>(a.data()) + a.size(),
            reinterpret_cast<const unsigned char *>(b.data()),
            reinterpret_cast<const unsigned char *>(b.data()) + b.size());
    }
};

static std::string json_escape(const std::string &s) {
    std::string out;
    out.reserve(s.size() + 4);
    for (unsigned char c : s) {
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else out.push_back((char)c);
    }
    return out;
}

// On-disk format constants.
static const uint32_t META_MAGIC = 0x424d564d; // "MVMB"
static const uint32_t WAL_MAGIC  = 0x4c415757; // "WWAL"
static const uint8_t  OP_PUT = 1, OP_DEL = 2;
static const uint8_t  FLAG_COMMIT = 0x80;
static const size_t   WAL_HDR = 4 + 8 + 8 + 1 + 4 + 4; // 29 bytes

class MvccDb {
public:
    struct Version {
        uint64_t ver;      // commit version that created this record
        bool is_del;
        std::string val;   // empty when is_del
    };
    struct Tx {
        uint64_t snapshot_ver;
        // key -> (is_del, val)
        std::map<std::string, std::pair<bool, std::string>, ByteLess> writes;
    };
    struct MetaRec {
        uint64_t gen = 0, lsn = 0, ver = 0;
        std::string snap;
        bool valid = false;
    };
    struct WalFrame {
        uint64_t lsn = 0, txid = 0;
        uint8_t op = 0, flags = 0;
        std::string k, v;
    };

    std::string dir;
    std::mutex mu;

    // key -> version chain, newest first
    std::map<std::string, std::vector<Version>, ByteLess> chains;
    std::unordered_map<uint64_t, Tx> active_tx;
    std::unordered_map<uint64_t, uint64_t> snaps; // sid -> pinned commit version

    uint64_t commit_ver = 0;    // latest committed version
    uint64_t wal_lsn = 0;      // latest WAL lsn
    uint64_t ckpt_gen = 0;     // latest checkpoint generation
    uint64_t ckpt_lsn = 0;     // lsn covered by latest checkpoint
    int      last_meta_slot = 0; // newest superblock slot; next CKPT flips it
    uint64_t snap_id_seq = 0;

    int wal_fd = -1;
    uint64_t bytes_written = 0;    // total durable bytes (write-amp numerator)

    explicit MvccDb(const std::string &d) : dir(d) {
        fs::create_directories(dir);
        recover();
    }
    ~MvccDb() {
        std::lock_guard<std::mutex> lk(mu);
        close_wal_locked();
    }

    // ----- WAL plumbing ----------------------------------------------------

    void close_wal_locked() {
        if (wal_fd >= 0) { ::close(wal_fd); wal_fd = -1; }
    }
    void open_active_wal_locked() {
        close_wal_locked();
        int fd = ::open((dir + "/wal.log").c_str(),
                        O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (fd < 0) { perror("open wal"); std::abort(); }
        wal_fd = fd;
    }

    // Roll wal.log into wal-seq-<endlsn>.log when it has grown large enough.
    // The suffix is the lsn of the last frame in the segment: unique, monotonic,
    // and directly comparable against any checkpoint horizon.
    void maybe_rotate_wal_locked(size_t pending_bytes) {
        std::error_code ec;
        uintmax_t cur = fs::exists(dir + "/wal.log", ec)
                            ? fs::file_size(dir + "/wal.log", ec) : 0;
        if (cur == 0 || cur + (uintmax_t)pending_bytes < 512ull * 1024ull) return;
        std::string name = "wal-seq-" + std::to_string(wal_lsn) + ".log";
        ::close(wal_fd); wal_fd = -1;
        fs::rename(dir + "/wal.log", dir + "/" + name, ec);
        open_active_wal_locked();
    }

    void build_frame_locked(std::string &frame, uint8_t op, uint64_t txid,
                            const std::string &k, const std::string &v, bool commit) {
        frame.clear();
        frame.reserve(WAL_HDR + k.size() + v.size() + 4);
        put_le32(frame, WAL_MAGIC);
        put_le64(frame, wal_lsn + 1);
        put_le64(frame, txid);
        frame.push_back((char)(op | (commit ? FLAG_COMMIT : 0)));
        put_le32(frame, (uint32_t)k.size());
        put_le32(frame, (uint32_t)v.size());
        frame.append(k);
        frame.append(v);
        put_le32(frame, crc32_ieee(frame.data(), frame.size()));
        wal_lsn++;
    }

    // ----- recovery --------------------------------------------------------

    MetaRec read_meta_locked(const std::string &path) {
        MetaRec m;
        std::ifstream f(path, std::ios::binary);
        if (!f.is_open()) return m;
        std::string buf((std::istreambuf_iterator<char>(f)),
                        std::istreambuf_iterator<char>());
        if (buf.size() < 44) return m;
        const auto *p = reinterpret_cast<const unsigned char *>(buf.data());
        if (get_le32(p) != META_MAGIC) return m;
        m.gen = get_le64(p + 4);
        m.lsn = get_le64(p + 12);
        m.ver = get_le64(p + 20);
        uint32_t name_len = get_le32(p + 36);
        if (buf.size() != 40 + name_len + 4) return m;
        uint32_t stored_crc = get_le32(
            reinterpret_cast<const unsigned char *>(buf.data() + 40 + name_len));
        if (crc32_ieee(buf.data(), 40 + name_len) != stored_crc) return m;
        m.snap.assign(buf.data() + 40, name_len);
        m.valid = true;
        return m;
    }

    // Parse one WAL file. Frames with lsn > min_lsn are emitted; committed tx
    // ids are collected; end_off receives the valid-prefix length.
    static void parse_wal_file(const std::string &path, uint64_t min_lsn,
                               std::vector<WalFrame> &out,
                               std::set<uint64_t> &committed, uint64_t &end_off) {
        std::ifstream f(path, std::ios::binary);
        if (!f.is_open()) { end_off = 0; return; }
        std::string buf((std::istreambuf_iterator<char>(f)),
                        std::istreambuf_iterator<char>());
        size_t off = 0;
        while (off + WAL_HDR + 4 <= buf.size()) {
            const auto *p = reinterpret_cast<const unsigned char *>(buf.data() + off);
            if (get_le32(p) != WAL_MAGIC) break; // torn/garbage head
            uint64_t lsn = get_le64(p + 4);
            uint64_t txid = get_le64(p + 12);
            uint8_t flags = p[20];
            uint32_t klen = get_le32(p + 21);
            uint32_t vlen = get_le32(p + 25);
            size_t total = WAL_HDR + klen + vlen + 4;
            if (off + total > buf.size()) break; // partial trailing frame
            uint32_t stored = get_le32(reinterpret_cast<const unsigned char *>(
                buf.data() + off + total - 4));
            if (crc32_ieee(buf.data() + off, total - 4) != stored) break;
            WalFrame fr;
            fr.lsn = lsn; fr.txid = txid;
            fr.op = flags & 0x7fu; fr.flags = flags;
            fr.k.assign(buf.data() + off + WAL_HDR, klen);
            fr.v.assign(buf.data() + off + WAL_HDR + klen, vlen);
            if (fr.lsn > min_lsn) {
                out.push_back(std::move(fr));
                if (flags & FLAG_COMMIT) committed.insert(txid);
            }
            off += total;
        }
        end_off = off;
    }

    void load_snapshot_locked(const std::string &snap_name) {
        std::ifstream f(dir + "/" + snap_name, std::ios::binary);
        if (!f.is_open()) return;
        std::string buf((std::istreambuf_iterator<char>(f)),
                        std::istreambuf_iterator<char>());
        size_t off = 0;
        while (off + 20 <= buf.size()) {
            const auto *p = reinterpret_cast<const unsigned char *>(buf.data() + off);
            uint64_t ver = get_le64(p);
            uint32_t klen = get_le32(p + 8);
            uint32_t vlen = get_le32(p + 12);
            uint32_t crc = get_le32(p + 16);
            size_t total = 20 + klen + vlen + 4;
            if (off + total > buf.size()) break;
            if (crc32_ieee(buf.data() + off, total - 4) != crc) break;
            Version v;
            v.ver = ver;
            v.is_del = (vlen == 0);
            if (!v.is_del) v.val.assign(buf.data() + off + 20 + klen, vlen);
            std::string k(buf.data() + off + 20, klen);
            chains[k].push_back(std::move(v));
            off += total;
        }
    }

    void recover() {
        std::lock_guard<std::mutex> lk(mu);
        recover_locked();
    }
    void recover_locked() {
        chains.clear();
        active_tx.clear();
        snaps.clear();
        close_wal_locked();
        commit_ver = 0;
        wal_lsn = 0;
        ckpt_gen = 0;
        ckpt_lsn = 0;
        last_meta_slot = 0;

        // 1. Newest valid ping-pong superblock wins; a torn slot is ignored.
        MetaRec ma = read_meta_locked(dir + "/meta.a");
        MetaRec mb = read_meta_locked(dir + "/meta.b");
        MetaRec chosen;
        if (ma.valid && (!mb.valid || ma.gen >= mb.gen)) chosen = ma;
        else if (mb.valid) chosen = mb;

        if (chosen.valid) {
            ckpt_gen = chosen.gen;
            ckpt_lsn = chosen.lsn;
            commit_ver = chosen.ver;
            last_meta_slot = (ma.valid && ma.gen == chosen.gen) ? 0 : 1;
            load_snapshot_locked(chosen.snap);
        }

        // 2. Closed segments wal-seq-<endlsn>.log plus the active wal.log.
        //    Frames are globally ordered by their monotonic lsn, so on-disk
        //    file order is irrelevant.
        std::vector<std::string> seg_paths;
        std::error_code ec;
        for (auto &e : fs::directory_iterator(dir, ec)) {
            std::string n = e.path().filename().string();
            if (n.rfind("wal-seq-", 0) == 0 &&
                n.compare(n.size() - 4, 4, ".log") == 0)
                seg_paths.push_back(dir + "/" + n);
        }
        seg_paths.push_back(dir + "/wal.log");

        std::vector<WalFrame> frames;
        std::set<uint64_t> committed;
        uint64_t max_lsn = ckpt_lsn;
        uint64_t active_valid_end = 0;
        for (size_t i = 0; i < seg_paths.size(); i++) {
            uint64_t end_off = 0;
            parse_wal_file(seg_paths[i], ckpt_lsn, frames, committed, end_off);
            if (seg_paths[i] == dir + "/wal.log") active_valid_end = end_off;
        }
        std::sort(frames.begin(), frames.end(),
                  [](const WalFrame &a, const WalFrame &b) { return a.lsn < b.lsn; });

        // 3. Only fully committed transactions after the checkpoint horizon are
        //    applied; aborted or half-written txns never touch the store.
        //    Frames of different txns interleave under concurrency, so each
        //    frame keeps its own lsn as its version; the global commit order is
        //    exactly the per-key lsn order. A tx's commit version (stored in the
        //    superblock baseline) is the lsn of its final, commit-flagged frame.
        std::unordered_map<uint64_t, uint64_t> tx_commit_ver;
        for (const auto &fr : frames) {
            max_lsn = std::max(max_lsn, fr.lsn);
            if (!committed.count(fr.txid) || fr.lsn <= ckpt_lsn) continue;
            tx_commit_ver[fr.txid] = std::max(tx_commit_ver[fr.txid], fr.lsn);
        }
        for (const auto &fr : frames) {
            if (!committed.count(fr.txid) || fr.lsn <= ckpt_lsn) continue;
            Version v;
            v.ver = fr.lsn; // preserve interleaved per-frame ordering
            v.is_del = (fr.op == OP_DEL);
            v.val = fr.v;
            auto &chain = chains[fr.k];
            bool dup = false;
            for (auto &existing : chain) {
                if (existing.ver == v.ver) { existing = v; dup = true; break; }
            }
            if (!dup) chain.push_back(std::move(v));
        }
        for (auto &kv : chains)
            std::sort(kv.second.begin(), kv.second.end(),
                      [](const Version &a, const Version &b) { return a.ver > b.ver; });
        uint64_t mv = 0;
        for (auto &p : tx_commit_ver) mv = std::max(mv, p.second);
        commit_ver = std::max(commit_ver, mv);
        wal_lsn = max_lsn;

        // 4. Trim torn tail of the active WAL, then reopen for append.
        int tfd = ::open((dir + "/wal.log").c_str(), O_WRONLY | O_CREAT, 0644);
        if (tfd >= 0) {
            if (::ftruncate(tfd, (off_t)active_valid_end) == 0) fsync_fd(tfd);
            ::close(tfd);
        }
        open_active_wal_locked();
    }

    // Drop all in-memory state and rebuild from disk (simulated power loss).
    void reopen() {
        std::lock_guard<std::mutex> lk(mu);
        close_wal_locked();
        recover_locked();
    }

    // ----- transactions ----------------------------------------------------

    void begin(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        Tx t;
        t.snapshot_ver = commit_ver;
        active_tx[tx] = std::move(t);
    }
    void put(uint64_t tx, const std::string &k, const std::string &v) {
        std::lock_guard<std::mutex> lk(mu);
        auto it = active_tx.find(tx);
        if (it == active_tx.end()) return;
        it->second.writes[k] = {true, v};
    }
    void del(uint64_t tx, const std::string &k) {
        std::lock_guard<std::mutex> lk(mu);
        auto it = active_tx.find(tx);
        if (it == active_tx.end()) return;
        it->second.writes[k] = {false, ""};
    }

    bool commit(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        auto it = active_tx.find(tx);
        if (it == active_tx.end()) return false;
        Tx &t = it->second;

        // First-Committer-Wins: any key whose newest committed version postdates
        // this tx's snapshot means another transaction committed first.
        for (const auto &w : t.writes) {
            auto cit = chains.find(w.first);
            if (cit != chains.end() && !cit->second.empty() &&
                cit->second.front().ver > t.snapshot_ver) {
                active_tx.erase(it);
                return false;
            }
        }

        if (!t.writes.empty()) {
            size_t pending = 0;
            for (const auto &w : t.writes)
                pending += WAL_HDR + 4 + w.first.size() + w.second.second.size();
            maybe_rotate_wal_locked(pending);

            // Build every frame into one buffer and persist with a single write
            // (reserving contiguous lsn values), then install matching in-memory
            // versions keyed by those lsn, so replay and live state agree exactly.
            std::string batch;
            batch.reserve(pending);
            struct Pending { const std::string *key; bool is_del; const std::string *val; uint64_t lsn; };
            std::vector<Pending> installed;
            installed.reserve(t.writes.size());
            size_t n = t.writes.size(), idx = 0;
            for (const auto &w : t.writes) {
                bool last = (++idx == n); // commit marker on the final frame
                std::string frame;
                build_frame_locked(frame, w.second.first ? OP_PUT : OP_DEL, tx,
                                   w.first,
                                   w.second.first ? w.second.second : std::string(),
                                   last);
                batch.append(frame);
                installed.push_back({&w.first, !w.second.first,
                                     &w.second.second, wal_lsn});
            }
            write_all(wal_fd, batch.data(), batch.size(), &bytes_written);
            commit_ver = wal_lsn; // commit order == lsn order
            for (const auto &pe : installed) {
                Version v;
                v.ver = pe.lsn;
                v.is_del = pe.is_del;
                v.val = *pe.val;
                auto &chain = chains[*pe.key];
                // Newest lsn is always the largest: insert at front, no re-sort.
                chain.insert(chain.begin(), std::move(v));
            }
        }
        active_tx.erase(it);
        return true;
    }

    void abort(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        active_tx.erase(tx); // private writes never reached WAL
    }

    bool get(uint64_t tx, const std::string &k, std::string &out) {
        std::lock_guard<std::mutex> lk(mu);
        uint64_t vis = commit_ver;
        if (tx > 0) {
            auto it = active_tx.find(tx);
            if (it != active_tx.end()) {
                vis = it->second.snapshot_ver;
                auto wit = it->second.writes.find(k);
                if (wit != it->second.writes.end()) {
                    if (!wit->second.first) return false;
                    out = wit->second.second;
                    return true;
                }
            }
        }
        auto cit = chains.find(k);
        if (cit == chains.end()) return false;
        for (const auto &v : cit->second) {
            if (v.ver <= vis) {
                if (v.is_del) return false;
                out = v.val;
                return true;
            }
        }
        return false;
    }

    std::vector<std::pair<std::string, std::string>>
    scan(uint64_t tx, const std::string &lo, const std::string &hi) {
        std::lock_guard<std::mutex> lk(mu);
        uint64_t vis = commit_ver;
        const Tx *t = nullptr;
        if (tx > 0) {
            auto it = active_tx.find(tx);
            if (it != active_tx.end()) { vis = it->second.snapshot_ver; t = &it->second; }
        }
        std::vector<std::pair<std::string, std::string>> rows;
        ByteLess cmp;
        for (const auto &kv : chains) {
            const std::string &k = kv.first;
            if (lo != "*" && cmp(k, lo)) continue;
            if (hi != "*" && !cmp(k, hi)) continue;
            if (t) {
                auto wit = t->writes.find(k);
                if (wit != t->writes.end()) {
                    if (wit->second.first) rows.emplace_back(k, wit->second.second);
                    continue;
                }
            }
            for (const auto &v : kv.second) {
                if (v.ver <= vis) {
                    if (!v.is_del) rows.emplace_back(k, v.val);
                    break;
                }
            }
        }
        return rows;
    }

    // ----- read-only snapshots --------------------------------------------

    uint64_t snap_open() {
        std::lock_guard<std::mutex> lk(mu);
        uint64_t sid = ++snap_id_seq;
        snaps[sid] = commit_ver;
        return sid;
    }
    void snap_close(uint64_t sid) {
        std::lock_guard<std::mutex> lk(mu);
        snaps.erase(sid);
    }
    bool snap_get(uint64_t sid, const std::string &k, std::string &out) {
        std::lock_guard<std::mutex> lk(mu);
        auto sit = snaps.find(sid);
        if (sit == snaps.end()) return false;
        uint64_t vis = sit->second;
        auto cit = chains.find(k);
        if (cit == chains.end()) return false;
        for (const auto &v : cit->second) {
            if (v.ver <= vis) {
                if (v.is_del) return false;
                out = v.val;
                return true;
            }
        }
        return false;
    }
    std::vector<std::pair<std::string, std::string>>
    snap_scan(uint64_t sid, const std::string &lo, const std::string &hi) {
        std::lock_guard<std::mutex> lk(mu);
        std::vector<std::pair<std::string, std::string>> rows;
        auto sit = snaps.find(sid);
        if (sit == snaps.end()) return rows;
        uint64_t vis = sit->second;
        ByteLess cmp;
        for (const auto &kv : chains) {
            const std::string &k = kv.first;
            if (lo != "*" && cmp(k, lo)) continue;
            if (hi != "*" && !cmp(k, hi)) continue;
            for (const auto &v : kv.second) {
                if (v.ver <= vis) {
                    if (!v.is_del) rows.emplace_back(k, v.val);
                    break;
                }
            }
        }
        return rows;
    }

    // ----- ping-pong checkpoints ------------------------------------------

    void ckpt() {
        std::lock_guard<std::mutex> lk(mu);
        uint64_t gen = ckpt_gen + 1;
        std::string snap_name = "snap-" + std::to_string(gen) + ".dat";

        // 1. Fresh snapshot file holding the newest committed state only.
        std::string body;
        for (const auto &kv : chains) {
            if (kv.second.empty()) continue;
            const Version &v = kv.second.front();
            if (v.is_del) continue;
            std::string rec;
            put_le64(rec, v.ver);
            put_le32(rec, (uint32_t)kv.first.size());
            put_le32(rec, (uint32_t)v.val.size());
            rec.append(kv.first);
            rec.append(v.val);
            put_le32(rec, crc32_ieee(rec.data(), rec.size()));
            body += rec;
        }
        int sfd = ::open((dir + "/" + snap_name).c_str(),
                         O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (sfd < 0) return;
        write_all(sfd, body.data(), body.size(), &bytes_written);
        fsync_fd(sfd);
        ::close(sfd);
        fsync_dir(dir);

        // 2. Alternate superblock slot; the untouched slot stays the fallback.
        int slot = last_meta_slot ^ 1;
        std::string mp = dir + (slot == 0 ? "/meta.a" : "/meta.b");
        std::string meta;
        put_le32(meta, META_MAGIC);
        put_le64(meta, gen);
        put_le64(meta, wal_lsn);
        put_le64(meta, commit_ver);
        put_le32(meta, 0); // reserved
        put_le32(meta, (uint32_t)snap_name.size());
        meta.append(snap_name);
        put_le32(meta, crc32_ieee(meta.data(), meta.size()));
        int mfd = ::open(mp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (mfd < 0) return;
        write_all(mfd, meta.data(), meta.size(), &bytes_written);
        fsync_fd(mfd);
        ::close(mfd);
        fsync_dir(dir);

        ckpt_gen = gen;
        ckpt_lsn = wal_lsn;
        last_meta_slot = slot;

        // 3. Keep at least the two newest snapshot generations.
        std::vector<uint64_t> snap_gens;
        std::error_code ec;
        for (auto &e : fs::directory_iterator(dir, ec)) {
            std::string n = e.path().filename().string();
            if (n.rfind("snap-", 0) == 0 && n.size() > 8 &&
                n.compare(n.size() - 4, 4, ".dat") == 0)
                snap_gens.push_back(std::stoull(n.substr(5, n.size() - 9)));
        }
        std::sort(snap_gens.rbegin(), snap_gens.rend());
        for (size_t i = 2; i < snap_gens.size(); i++)
            fs::remove(dir + "/snap-" + std::to_string(snap_gens[i]) + ".dat", ec);

        // 4. WAL retention. Recovery replays every frame with lsn strictly
        //    greater than the chosen superblock's ckpt_lsn. For BOTH surviving
        //    superblocks to remain recoverable, a closed segment may be removed
        //    only when its highest frame lsn is below the *smallest* surviving
        //    checkpoint horizon (an absent older slot means nothing is safe to
        //    drop yet). The active wal.log is never removed here.
        uint64_t min_horizon = ckpt_lsn;
        bool have_two = false;
        for (const char *mpath : {"/meta.a", "/meta.b"}) {
            MetaRec mm = read_meta_locked(dir + mpath);
            if (!mm.valid) continue;
            if (!have_two) { have_two = true; min_horizon = mm.lsn; }
            else min_horizon = std::min(min_horizon, mm.lsn);
        }
        if (have_two) {
            for (auto &e : fs::directory_iterator(dir, ec)) {
                std::string n = e.path().filename().string();
                const char pref[] = "wal-seq-";
                size_t plen = sizeof(pref) - 1;
                if (n.rfind(pref, 0) == 0 &&
                    n.compare(n.size() - 4, 4, ".log") == 0) {
                    uint64_t end_lsn = std::stoull(n.substr(plen, n.size() - plen - 4));
                    if (end_lsn < min_horizon) fs::remove(e.path(), ec);
                }
            }
        }
    }

    // ----- safe garbage collection ----------------------------------------

    std::pair<uint64_t, uint64_t> gc() {
        std::lock_guard<std::mutex> lk(mu);
        uint64_t horizon = commit_ver;
        for (const auto &s : snaps) horizon = std::min(horizon, s.second);
        for (const auto &t : active_tx)
            horizon = std::min(horizon, t.second.snapshot_ver);

        uint64_t reclaimed = 0, remaining = 0;
        for (auto &kv : chains) {
            auto &chain = kv.second; // newest first
            if (chain.empty()) continue;
            // The newest record is the current committed state and is always
            // retained. Every older record whose version is still above the
            // horizon cannot be reached by any active reader (all readers see
            // at most `horizon`), so reclaim those; versions <= horizon stay.
            size_t cut = 1;
            while (cut < chain.size() && chain[cut].ver > horizon) cut++;
            if (cut > 1) {
                reclaimed += cut - 1;
                chain.erase(chain.begin() + 1, chain.begin() + cut);
            }
            remaining += chain.size();
        }
        return {reclaimed, remaining};
    }

    // ----- introspection ---------------------------------------------------

    std::map<std::string, std::string, ByteLess> live_snapshot() {
        std::lock_guard<std::mutex> lk(mu);
        std::map<std::string, std::string, ByteLess> out;
        for (const auto &kv : chains) {
            if (kv.second.empty() || kv.second.front().is_del) continue;
            out.emplace(kv.first, kv.second.front().val);
        }
        return out;
    }
    uint64_t version_count() {
        std::lock_guard<std::mutex> lk(mu);
        uint64_t n = 0;
        for (const auto &kv : chains) n += kv.second.size();
        return n;
    }
    uint64_t total_bytes_written() {
        std::lock_guard<std::mutex> lk(mu);
        return bytes_written;
    }
};

static void print_rows(const char *op, const char *id_name, uint64_t id,
                       const std::vector<std::pair<std::string, std::string>> &rows) {
    printf("{\"op\":\"%s\",\"%s\":%llu,\"rows\":[", op, id_name, (unsigned long long)id);
    for (size_t i = 0; i < rows.size(); i++) {
        if (i) printf(",");
        printf("[\"%s\",\"%s\"]", json_escape(rows[i].first).c_str(), json_escape(rows[i].second).c_str());
    }
    printf("]}\n");
}

static int run_script(const std::string &db_dir, const std::string &ops_file) {
    MvccDb db(db_dir);
    std::ifstream in(ops_file);
    if (!in.is_open()) return 1;
    std::string line;
    bool last_was_dump = false;
    while (std::getline(in, line)) {
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd) || cmd[0] == '#') continue;
        last_was_dump = false;
        if (cmd == "BEGIN") {
            uint64_t tx; iss >> tx; db.begin(tx);
        } else if (cmd == "PUT") {
            uint64_t tx; std::string k, v; iss >> tx >> k >> v; db.put(tx, k, v);
        } else if (cmd == "DEL") {
            uint64_t tx; std::string k; iss >> tx >> k; db.del(tx, k);
        } else if (cmd == "COMMIT") {
            uint64_t tx; iss >> tx;
            bool ok = db.commit(tx);
            printf("{\"op\":\"commit\",\"tx\":%llu,\"ok\":%s,\"conflict\":%s}\n",
                   (unsigned long long)tx, ok ? "true" : "false",
                   ok ? "false" : "true");
        } else if (cmd == "ABORT") {
            uint64_t tx; iss >> tx; db.abort(tx);
        } else if (cmd == "GET") {
            uint64_t tx; std::string k, v; iss >> tx >> k;
            bool f = db.get(tx, k, v);
            printf("{\"op\":\"get\",\"tx\":%llu,\"key\":\"%s\",\"found\":%s,\"val\":\"%s\"}\n",
                   (unsigned long long)tx, json_escape(k).c_str(), f ? "true" : "false",
                   f ? json_escape(v).c_str() : "");
        } else if (cmd == "SCAN") {
            uint64_t tx; std::string lo, hi; iss >> tx >> lo >> hi;
            print_rows("scan", "tx", tx, db.scan(tx, lo, hi));
        } else if (cmd == "SNAP_OPEN") {
            uint64_t sid; iss >> sid;
            std::lock_guard<std::mutex> lk(db.mu);
            db.snap_id_seq = std::max(db.snap_id_seq, sid);
            db.snaps[sid] = db.commit_ver;
        } else if (cmd == "SNAP_CLOSE") {
            uint64_t sid; iss >> sid; db.snap_close(sid);
        } else if (cmd == "SNAP_GET") {
            uint64_t sid; std::string k, v; iss >> sid >> k;
            bool f = db.snap_get(sid, k, v);
            printf("{\"op\":\"snap_get\",\"sid\":%llu,\"key\":\"%s\",\"found\":%s,\"val\":\"%s\"}\n",
                   (unsigned long long)sid, json_escape(k).c_str(), f ? "true" : "false",
                   f ? json_escape(v).c_str() : "");
        } else if (cmd == "SNAP_SCAN") {
            uint64_t sid; std::string lo, hi; iss >> sid >> lo >> hi;
            print_rows("snap_scan", "sid", sid, db.snap_scan(sid, lo, hi));
        } else if (cmd == "CKPT") {
            db.ckpt();
        } else if (cmd == "GC") {
            auto r = db.gc();
            printf("{\"op\":\"gc\",\"reclaimed\":%llu,\"versions\":%llu}\n",
                   (unsigned long long)r.first, (unsigned long long)r.second);
        } else if (cmd == "CRASH_REOPEN" || cmd == "DOUBLE_CRASH_REOPEN") {
            db.reopen();
            if (cmd == "DOUBLE_CRASH_REOPEN") db.reopen();
        } else if (cmd == "CRASH_TRUNC_WAL") {
            uint64_t nb = 0; iss >> nb;
            std::string wp = db_dir + "/wal.log";
            std::error_code ec;
            if (fs::exists(wp, ec)) {
                auto sz = fs::file_size(wp, ec);
                fs::resize_file(wp, sz > nb ? sz - nb : 0, ec);
            }
            db.reopen();
        } else if (cmd == "CRASH_CORRUPT_WAL_TAIL") {
            std::string wp = db_dir + "/wal.log";
            std::fstream wf(wp, std::ios::in | std::ios::out | std::ios::binary);
            if (wf.is_open()) {
                wf.seekp(0, std::ios::end);
                auto sz = wf.tellp();
                if (sz > 4) { wf.seekp(sz - (std::streamoff)4); wf.write("\xff\xff\xff\xff", 4); }
            }
            db.reopen();
        } else if (cmd == "CRASH_TORN_META") {
            int slot;
            {
                std::lock_guard<std::mutex> lk(db.mu);
                slot = db.last_meta_slot;
            }
            std::string mp = db_dir + (slot == 0 ? "/meta.a" : "/meta.b");
            std::ofstream mf(mp, std::ios::trunc);
            mf << "CORRUPT_HALF_WRITE_TORN";
            mf.flush();
            db.reopen();
        } else if (cmd == "DUMP") {
            auto live = db.live_snapshot();
            uint64_t dig = fnv1a_dump(live);
            printf("{\"op\":\"dump\",\"ok\":true,\"count\":%zu,\"versions\":%llu,\"digest\":\"%016llx\"}\n",
                   live.size(), (unsigned long long)db.version_count(),
                   (unsigned long long)dig);
            last_was_dump = true;
        }
    }
    if (!last_was_dump) {
        auto live = db.live_snapshot();
        uint64_t dig = fnv1a_dump(live);
        printf("{\"op\":\"dump\",\"ok\":true,\"count\":%zu,\"versions\":%llu,\"digest\":\"%016llx\"}\n",
               live.size(), (unsigned long long)db.version_count(),
               (unsigned long long)dig);
    }
    return 0;
}

// 4 writer threads + 2 concurrent snapshot scanner threads, 40k commits.
static int run_bench(const std::string &db_dir) {
    fs::remove_all(db_dir);
    auto t0 = std::chrono::steady_clock::now();
    MvccDb db(db_dir);
    const int total_ops = 40000;
    const int nwriters = 4;
    std::atomic<int> done{0};
    std::atomic<bool> stop_scanners{false};

    auto writer = [&](int tid) {
        uint64_t txseq = (uint64_t)tid * 100000000ull;
        for (int i = tid; i < total_ops; i += nwriters) {
            std::string k = "k_" + std::to_string(i % 2000);
            std::string v = "val_" + std::to_string(i) + "_payload_data";
            uint64_t tx = ++txseq;
            db.begin(tx);
            db.put(tx, k, v);
            if (!db.commit(tx)) { // FCW rejection must not happen in this layout
                printf("{\"ok\":false,\"reason\":\"unexpected write conflict\"}\n");
                std::abort();
            }
            int d = ++done;
            if (d % 10000 == 0) db.ckpt();
            if (d > 4000 && d % 4000 == 0) db.gc();
        }
    };

    // Scanners exercise concurrent snapshot point/range reads against ongoing
    // writes, checkpoints and GC. Their iteration count is bounded so they keep
    // producing real concurrent traffic without monopolizing the engine lock.
    auto scanner = [&]() {
        for (int it = 0; it < 12 && !stop_scanners.load(); it++) {
            uint64_t sid = db.snap_open();
            auto rows = db.snap_scan(sid, "*", "*");
            if (!rows.empty()) {
                std::string out;
                bool f = db.snap_get(sid, rows.front().first, out);
                (void)f; (void)out;
            }
            db.snap_close(sid);
            std::this_thread::sleep_for(std::chrono::microseconds(500));
        }
    };

    std::vector<std::thread> pool;
    for (int t = 0; t < nwriters; t++) pool.emplace_back(writer, t);
    std::thread s1(scanner), s2(scanner);
    for (auto &th : pool) th.join();
    stop_scanners = true;
    s1.join(); s2.join();

    // Crash-restart consistency: the rebuilt state must match the in-memory one.
    auto live_before = db.live_snapshot();
    uint64_t dig_before = fnv1a_dump(live_before);
    db.reopen();
    auto live_after = db.live_snapshot();
    uint64_t dig_after = fnv1a_dump(live_after);
    if (dig_before != dig_after || live_before.size() != live_after.size()) {
        fprintf(stderr,
                "recovery mismatch: before count=%zu digest=%016llx after count=%zu digest=%016llx\n",
                live_before.size(), (unsigned long long)dig_before,
                live_after.size(), (unsigned long long)dig_after);
        printf("{\"ok\":false,\"reason\":\"recovery digest mismatch\"}\n");
        return 1;
    }

    auto t1 = std::chrono::steady_clock::now();
    double sec = std::chrono::duration<double>(t1 - t0).count();
    uint64_t wal_bytes = db.total_bytes_written();
    uint64_t logical = 0;
    for (int i = 0; i < total_ops; i++) {
        std::string k = "k_" + std::to_string(i % 2000);
        std::string v = "val_" + std::to_string(i) + "_payload_data";
        logical += k.size() + v.size();
    }
    double wamp = logical ? (double)wal_bytes / (double)logical : 0.0;
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
#ifdef __APPLE__
    uint64_t peak_bytes = (uint64_t)ru.ru_maxrss; // bytes on macOS
#else
    uint64_t peak_bytes = (uint64_t)ru.ru_maxrss * 1024ull; // KiB on Linux
#endif
    printf("{\"ok\":true,\"ops\":%d,\"seconds\":%.6f,\"wal_bytes\":%llu,"
           "\"logical_bytes\":%llu,\"write_amp\":%.3f,\"peak_rss_bytes\":%llu,"
           "\"count\":%zu,\"digest\":\"%016llx\"}\n",
           total_ops, sec, (unsigned long long)wal_bytes, (unsigned long long)logical,
           wamp, (unsigned long long)peak_bytes,
           live_after.size(), (unsigned long long)dig_after);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 4 && strcmp(argv[1], "script") == 0) {
        return run_script(argv[2], argv[3]);
    }
    if (argc == 3 && strcmp(argv[1], "bench") == 0) {
        return run_bench(argv[2]);
    }
    fprintf(stderr, "usage: mvccwal <script db ops | bench db>\n");
    return 2;
}
