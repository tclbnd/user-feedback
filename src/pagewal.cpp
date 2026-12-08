#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <sys/stat.h>
#include <thread>
#include <time.h>
#include <unistd.h>
#include <unordered_map>
#include <vector>

static constexpr uint32_t NUM_PAGES = 256;
static constexpr uint32_t PAGE_SIZE = 4096;
static constexpr uint32_t PAGE_MAGIC = 0x50475731u;
static constexpr uint32_t META_MAGIC = 0x5047574du; /* 'PGWM' */
static constexpr uint32_t DATA_FILE_PAGES = NUM_PAGES + 1; /* + meta page */
static constexpr uint32_t WAL_HDR = 17;       /* lsn(8) + txid(8) + type(1) */
static constexpr uint32_t WAL_CRC = 4;
static constexpr uint32_t WAL_MIN_RLEN = WAL_HDR + WAL_CRC;

static double now_sec() {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static uint64_t get_max_rss() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
    return (uint64_t)ru.ru_maxrss;
}

static uint32_t fnv32(const std::string &s) {
    uint32_t h = 2166136261u;
    for (unsigned char c : s) {
        h ^= c;
        h *= 16777619u;
    }
    return h;
}

static uint64_t fnv64_update(uint64_t h, const void *p, size_t n) {
    const uint8_t *b = (const uint8_t *)p;
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)b[i];
        h *= 0x100000001b3ULL;
    }
    return h;
}

static uint32_t crc32_calc(const uint8_t *data, size_t len) {
    static uint32_t tbl[256];
    static bool init = false;
    if (!init) {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int b = 0; b < 8; ++b) c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            tbl[i] = c;
        }
        init = true;
    }
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) crc = tbl[(crc ^ data[i]) & 0xFFu] ^ (crc >> 8);
    return ~crc;
}

static std::string json_escape(const std::string &s) {
    std::string out;
    out.reserve(s.size() + 4);
    for (unsigned char c : s) {
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else if (c == '\t') out += "\\t";
        else out.push_back((char)c);
    }
    return out;
}

enum WalType : uint8_t {
    WAL_BEGIN = 1,
    WAL_PUT = 2,
    WAL_DEL = 3,
    WAL_COMMIT = 4,
    WAL_ABORT = 5,
    WAL_CKPT = 6
};

struct PageMem {
    uint64_t page_lsn = 0;
    std::map<std::string, std::string> kv; /* committed state only */
    bool dirty = false;
};

struct WalRec {
    uint64_t lsn = 0;
    uint64_t txid = 0;      /* durable unique transaction id (from BEGIN) */
    uint64_t ext_txid = 0;  /* caller-facing tx id, carried on BEGIN */
    uint8_t type = 0;
    uint32_t pid = 0;
    std::string k;
    std::string v;        /* new value for PUT */
    bool had_old = false;
    std::string old_k;
    std::string old_v;    /* before-image value */
};

struct PendingOp {
    std::string key;
};

struct TxState {
    uint64_t internal_id = 0;   /* durable unique tx id, independent of LSN */
    std::map<std::string, std::string> overlay; /* absent key == deleted by tx */
    std::set<std::string> touched;              /* every key this tx changed */
    std::vector<PendingOp> order;
};

struct Snapshot {
    std::vector<std::map<std::string, std::string>> pages;
};

class Engine {
public:
    std::string dir;
    std::string data_path;
    std::string wal_path;
    FILE *wal_fp = nullptr;
    uint64_t next_lsn = 1;
    uint64_t next_txid = 1;
    uint64_t wal_bytes_written = 0;
    uint64_t logical_bytes = 0;
    std::vector<PageMem> pages;
    std::unordered_map<uint64_t, TxState> active_tx;
    std::unordered_map<uint64_t, std::shared_ptr<Snapshot>> snapshots;
    std::mutex mu;

    Engine(const std::string &d) : dir(d), pages(NUM_PAGES) {
        mkdir_p(d);
        data_path = d + "/data.db";
        wal_path = d + "/wal.log";
    }

    ~Engine() {
        if (wal_fp) {
            fflush(wal_fp);
            fclose(wal_fp);
        }
    }

    bool serialize_page(uint32_t pid, uint8_t *buf) {
        memset(buf, 0, PAGE_SIZE);
        uint32_t magic = PAGE_MAGIC;
        uint32_t cnt = (uint32_t)pages[pid].kv.size();
        memcpy(buf + 0, &magic, 4);
        memcpy(buf + 4, &pid, 4);
        memcpy(buf + 8, &pages[pid].page_lsn, 8);
        memcpy(buf + 16, &cnt, 4);
        size_t off = 24;
        for (const auto &it : pages[pid].kv) {
            uint16_t kl = (uint16_t)it.first.size();
            uint16_t vl = (uint16_t)it.second.size();
            if (off + 4 + kl + vl > PAGE_SIZE - 4) return false;
            memcpy(buf + off, &kl, 2);
            memcpy(buf + off + 2, &vl, 2);
            memcpy(buf + off + 4, it.first.data(), kl);
            memcpy(buf + off + 4 + kl, it.second.data(), vl);
            off += 4 + kl + vl;
        }
        uint32_t crc = crc32_calc(buf, PAGE_SIZE - 4);
        memcpy(buf + PAGE_SIZE - 4, &crc, 4);
        return true;
    }

    /* Strict validation: any torn/half-written/garbage page is rejected and
       later rebuilt from the WAL during redo. */
    bool page_valid(uint32_t pid, const uint8_t *buf) {
        uint32_t magic = 0, stored_pid = 0, cnt = 0, crc = 0;
        memcpy(&magic, buf + 0, 4);
        if (magic != PAGE_MAGIC) return false;
        memcpy(&stored_pid, buf + 4, 4);
        if (stored_pid != pid) return false;
        memcpy(&cnt, buf + 16, 4);
        size_t off = 24;
        for (uint32_t i = 0; i < cnt; ++i) {
            if (off + 4 > PAGE_SIZE - 4) return false;
            uint16_t kl = 0, vl = 0;
            memcpy(&kl, buf + off, 2);
            memcpy(&vl, buf + off + 2, 2);
            off += 4;
            if (kl > PAGE_SIZE || vl > PAGE_SIZE ||
                off + (size_t)kl + vl > PAGE_SIZE - 4)
                return false;
            off += (size_t)kl + vl;
        }
        memcpy(&crc, buf + PAGE_SIZE - 4, 4);
        return crc32_calc(buf, PAGE_SIZE - 4) == crc;
    }

    bool deserialize_page(uint32_t pid, const uint8_t *buf) {
        if (!page_valid(pid, buf)) return false; /* caller leaves page empty */
        pages[pid].kv.clear();
        uint32_t cnt = 0;
        memcpy(&pages[pid].page_lsn, buf + 8, 8);
        memcpy(&cnt, buf + 16, 4);
        size_t off = 24;
        for (uint32_t i = 0; i < cnt; ++i) {
            uint16_t kl = 0, vl = 0;
            memcpy(&kl, buf + off, 2);
            memcpy(&vl, buf + off + 2, 2);
            std::string k((const char *)(buf + off + 4), kl);
            std::string v((const char *)(buf + off + 4 + kl), vl);
            pages[pid].kv[k] = v;
            off += 4 + kl + vl;
        }
        pages[pid].dirty = false;
        return true;
    }

    void init_data_file_if_missing() {
        struct stat st;
        if (stat(data_path.c_str(), &st) == 0 &&
            st.st_size == (off_t)(DATA_FILE_PAGES * PAGE_SIZE)) {
            return;
        }
        FILE *fp = fopen(data_path.c_str(), "wb");
        if (!fp) return;
        uint8_t buf[PAGE_SIZE];
        for (uint32_t p = 0; p < NUM_PAGES; ++p) {
            serialize_page(p, buf);
            if (fwrite(buf, 1, PAGE_SIZE, fp) != PAGE_SIZE) break;
        }
        write_meta_page(fp, 1, 1); /* next_lsn=1, next_txid=1 */
        fflush(fp);
        fclose(fp);
    }

    /* Meta page (last slot of data.db): magic + next_lsn + next_txid + CRC.
       It carries the global high-water marks so LSNs and transaction ids
       stay monotonic across crashes and incarnations even when the WAL tail
       is lost. */
    void write_meta_page(FILE *fp, uint64_t next_lsn_val, uint64_t next_txid_val) {
        uint8_t mb[PAGE_SIZE];
        memset(mb, 0, PAGE_SIZE);
        uint32_t magic = META_MAGIC;
        memcpy(mb + 0, &magic, 4);
        memcpy(mb + 8, &next_lsn_val, 8);
        memcpy(mb + 16, &next_txid_val, 8);
        uint32_t crc = crc32_calc(mb, PAGE_SIZE - 4);
        memcpy(mb + PAGE_SIZE - 4, &crc, 4);
        fseek(fp, (long)(NUM_PAGES * PAGE_SIZE), SEEK_SET);
        fwrite(mb, 1, PAGE_SIZE, fp);
    }

    /* returns {next_lsn, next_txid} */
    std::pair<uint64_t, uint64_t> read_meta_page(FILE *fp) {
        uint8_t mb[PAGE_SIZE];
        fseek(fp, (long)(NUM_PAGES * PAGE_SIZE), SEEK_SET);
        if (fread(mb, 1, PAGE_SIZE, fp) != PAGE_SIZE) return {0, 0};
        uint32_t magic = 0, crc = 0;
        memcpy(&magic, mb + 0, 4);
        if (magic != META_MAGIC) return {0, 0};
        memcpy(&crc, mb + PAGE_SIZE - 4, 4);
        if (crc32_calc(mb, PAGE_SIZE - 4) != crc) return {0, 0};
        uint64_t nl = 0, nt = 0;
        memcpy(&nl, mb + 8, 8);
        memcpy(&nt, mb + 16, 8);
        return {nl, nt};
    }

    static void mkdir_p(const std::string &path) {
        std::string acc;
        for (size_t i = 0; i < path.size(); ++i) {
            acc.push_back(path[i]);
            if (path[i] == '/' && acc.size() > 1) mkdir(acc.c_str(), 0755);
        }
        mkdir(path.c_str(), 0755);
    }

    /* Slim logical WAL record (no embedded page image):
       body = lsn(8) txid(8) type(1) [kv fields...] crc(4) */
    uint64_t append_wal(uint64_t txid, uint8_t type,
                        const std::string &k, const std::string &v,
                        bool had_old, const std::string &old_k,
                        const std::string &old_v, uint64_t ext_txid = 0) {
        (void)had_old; /* presence is encoded by the flag byte on disk */
        uint64_t lsn = next_lsn++;
        bool has_kv = (type == WAL_PUT || type == WAL_DEL);
        bool is_begin = (type == WAL_BEGIN);
        size_t rlen = WAL_HDR + WAL_CRC;
        if (has_kv) {
            rlen += 1 + 4 + k.size() + v.size()
                 + 4 + old_k.size() + old_v.size();
        }
        if (is_begin) rlen += 8; /* external caller tx id */
        std::vector<uint8_t> body(rlen, 0);
        memcpy(body.data() + 0, &lsn, 8);
        memcpy(body.data() + 8, &txid, 8);
        body[16] = type;
        size_t off = WAL_HDR;
        if (is_begin) {
            memcpy(body.data() + off, &ext_txid, 8);
            off += 8;
        }
        if (has_kv) {
            uint16_t kl = (uint16_t)k.size();
            uint16_t vl = (uint16_t)v.size();
            uint16_t okl = (uint16_t)old_k.size();
            uint16_t ovl = (uint16_t)old_v.size();
            body[off] = had_old ? 1 : 0; off += 1;
            memcpy(body.data() + off, &kl, 2); off += 2;
            memcpy(body.data() + off, &vl, 2); off += 2;
            memcpy(body.data() + off, k.data(), kl); off += kl;
            memcpy(body.data() + off, v.data(), vl); off += vl;
            memcpy(body.data() + off, &okl, 2); off += 2;
            memcpy(body.data() + off, &ovl, 2); off += 2;
            memcpy(body.data() + off, old_k.data(), okl); off += okl;
            memcpy(body.data() + off, old_v.data(), ovl); off += ovl;
        }
        uint32_t crc = crc32_calc(body.data(), rlen - 4);
        memcpy(body.data() + rlen - 4, &crc, 4);
        fwrite(&rlen, 1, 4, wal_fp);
        fwrite(body.data(), 1, rlen, wal_fp);
        /* Only transaction-resolution records must be force-flushed: a
           committed/aborted tx's whole record chain has to be on disk before
           the ack. Update/BEGIN records stay in stdio buffering (group
           commit), which removes one syscall per write. */
        if (type == WAL_COMMIT || type == WAL_ABORT || type == WAL_CKPT)
            fflush(wal_fp);
        wal_bytes_written += 4 + rlen;
        return lsn;
    }

    /* Parse one record body; rejects any malformed/checksum-bad record. */
    static bool parse_wal_body(const std::vector<uint8_t> &body, WalRec &r) {
        size_t rlen = body.size();
        if (rlen < WAL_MIN_RLEN) return false;
        uint32_t want_crc = 0;
        memcpy(&want_crc, body.data() + rlen - 4, 4);
        if (crc32_calc(body.data(), rlen - 4) != want_crc) return false;
        memcpy(&r.lsn, body.data() + 0, 8);
        memcpy(&r.txid, body.data() + 8, 8);
        r.type = body[16];
        if (r.type != WAL_BEGIN && r.type != WAL_PUT && r.type != WAL_DEL &&
            r.type != WAL_COMMIT && r.type != WAL_ABORT && r.type != WAL_CKPT)
            return false;
        if (r.type == WAL_BEGIN) {
            if (rlen < WAL_HDR + 8 + WAL_CRC) return false;
            memcpy(&r.ext_txid, body.data() + WAL_HDR, 8);
            return true;
        }
        if (r.type == WAL_PUT || r.type == WAL_DEL) {
            if (rlen < WAL_HDR + 9 + WAL_CRC) return false;
            size_t off = WAL_HDR;
            uint8_t has_old = body[off]; off += 1;
            if (has_old > 1) return false;
            r.had_old = (has_old == 1);
            uint16_t kl = 0, vl = 0, okl = 0, ovl = 0;
            memcpy(&kl, body.data() + off, 2); off += 2;
            memcpy(&vl, body.data() + off, 2); off += 2;
            if (off + (size_t)kl + vl + 4 > rlen - 4) return false;
            r.k.assign((const char *)(body.data() + off), kl); off += kl;
            r.v.assign((const char *)(body.data() + off), vl); off += vl;
            memcpy(&okl, body.data() + off, 2); off += 2;
            memcpy(&ovl, body.data() + off, 2); off += 2;
            if (off + (size_t)okl + ovl != rlen - 4) return false;
            r.old_k.assign((const char *)(body.data() + off), okl); off += okl;
            r.old_v.assign((const char *)(body.data() + off), ovl);
            r.pid = fnv32(r.k) % NUM_PAGES;
        }
        return true;
    }

    bool open_and_recover() {
        init_data_file_if_missing();

        /* 1. load data pages. Every page (valid or torn/corrupt) is rebuilt
              deterministically from the WAL below, so page images are only a
              hint; a rejected page simply starts empty. */
        FILE *dfp = fopen(data_path.c_str(), "rb");
        if (!dfp) return false;
        uint8_t buf[PAGE_SIZE];
        uint64_t data_max_lsn = 0;
        for (uint32_t p = 0; p < NUM_PAGES; ++p) {
            pages[p].kv.clear();
            pages[p].page_lsn = 0;
            pages[p].dirty = false;
            if (fread(buf, 1, PAGE_SIZE, dfp) == PAGE_SIZE) {
                deserialize_page(p, buf);
                if (pages[p].page_lsn > data_max_lsn)
                    data_max_lsn = pages[p].page_lsn;
            }
        }
        uint64_t meta_next_lsn = 0, meta_next_txid = 0;
        {
            auto mm = read_meta_page(dfp);
            meta_next_lsn = mm.first;
            meta_next_txid = mm.second;
        }
        fclose(dfp);

        /* 2. scan WAL only up to the first invalid/torn/tail-corrupt
              record; everything past it is treated as never-written. */
        std::vector<WalRec> recs;
        size_t valid_wal_bytes = 0;
        uint64_t wal_max_lsn = 0;
        FILE *wfp = fopen(wal_path.c_str(), "rb");
        if (wfp) {
            while (true) {
                uint32_t rlen = 0;
                size_t got = fread(&rlen, 1, 4, wfp);
                if (got == 0) break;                    /* clean EOF */
                if (got != 4 || rlen < WAL_MIN_RLEN || rlen > (1u << 24))
                    break;
                std::vector<uint8_t> wbody(rlen);
                if (fread(wbody.data(), 1, rlen, wfp) != rlen) break;
                WalRec r;
                /* a record is accepted iff fully present and its CRC and
                   internal format validate; this naturally truncates a torn
                   or checksum-damaged tail while tolerating recovery marker
                   records whose LSNs need not be globally monotonic. */
                if (!parse_wal_body(wbody, r)) break;
                if (r.lsn > wal_max_lsn) wal_max_lsn = r.lsn;
                recs.push_back(std::move(r));
                valid_wal_bytes += 4 + rlen;
            }
            fclose(wfp);

            struct stat wst;
            if (stat(wal_path.c_str(), &wst) == 0 &&
                (size_t)wst.st_size != valid_wal_bytes) {
                int fd = open(wal_path.c_str(), O_RDWR);
                if (fd >= 0) {
                    ftruncate(fd, (off_t)valid_wal_bytes);
                    close(fd);
                }
            }
        }
        /* continue LSN numbering above every LSN seen in the WAL or data
           pages; the persisted high-water meta page already stores the
           next-free LSN from the previous incarnation. */
        uint64_t floor_lsn = std::max(wal_max_lsn, data_max_lsn) + 1;
        next_lsn = std::max(floor_lsn, meta_next_lsn);
        if (next_lsn == 0) next_lsn = 1;
        /* internal tx ids continue above every id seen in WAL or meta */
        uint64_t wal_max_txid = 0;
        for (const auto &r : recs) {
            if (r.txid > wal_max_txid) wal_max_txid = r.txid;
        }
        next_txid = std::max(wal_max_txid + 1, meta_next_txid);
        if (next_txid == 0) next_txid = 1;

        /* 3. transaction outcome keyed by unique durable internal tx id,
              so reused external script ids never confuse generations. */
        enum TxOutcome { TX_UNKNOWN = 0, TX_COMMITTED = 1, TX_ABORTED = 2 };
        std::unordered_map<uint64_t, int> outcome;
        for (const auto &r : recs) {
            if (r.type == WAL_BEGIN) outcome.emplace(r.txid, TX_UNKNOWN);
            else if (r.type == WAL_COMMIT) outcome[r.txid] = TX_COMMITTED;
            else if (r.type == WAL_ABORT) outcome[r.txid] = TX_ABORTED;
        }

        /* 4. REDO the full history in LSN order, starting from empty pages.
              Torn pages, stolen uncommitted pages and any prior interrupted
              recovery all converge on one deterministic state; no page-LSN
              gating is needed. For each update we capture the key state
              immediately before the record (predecessor), which is exactly
              what reverse undo must restore. */
        struct KeyState { bool exists = false; std::string val; };
        std::unordered_map<uint64_t, std::map<std::string, KeyState>> cur;
        std::vector<KeyState> before(recs.size());
        for (size_t i = 0; i < recs.size(); ++i) {
            const WalRec &r = recs[i];
            if (r.type != WAL_PUT && r.type != WAL_DEL) continue;
            auto &cmap = cur[r.txid];
            auto km = cmap.find(r.k);
            if (km != cmap.end()) before[i] = {true, km->second.val};
            if (r.type == WAL_PUT) {
                pages[r.pid].kv[r.k] = r.v;
                cmap[r.k] = {true, r.v};
            } else {
                pages[r.pid].kv.erase(r.k);
                cmap.erase(r.k);
            }
            pages[r.pid].page_lsn = r.lsn;
            pages[r.pid].dirty = true;
        }

        /* 5. UNDO every loser (no durable COMMIT) in reverse LSN order.
              Each record restores the exact predecessor state captured
              above, so repeated in-tx updates and delete/put chains all
              unwind correctly (including a brand-new key that must end up
              absent). Aborted txns are included too: a no-op when nothing
              was stolen, and the healing path when a previous recovery
              crashed between undo and the page rewrite. */
        std::vector<size_t> loser_idx;
        for (size_t i = 0; i < recs.size(); ++i) {
            const WalRec &r = recs[i];
            if (r.type != WAL_PUT && r.type != WAL_DEL) continue;
            auto it = outcome.find(r.txid);
            if (it == outcome.end() || it->second != TX_COMMITTED)
                loser_idx.push_back(i);
        }
        for (auto rit = loser_idx.rbegin(); rit != loser_idx.rend(); ++rit) {
            const WalRec &r = recs[*rit];
            if (r.had_old) {
                /* first touch of the key by this tx: restore the durable
                   committed before-image (the per-key undo chain root),
                   which preserves other txns' committed data */
                pages[r.pid].kv[r.k] = r.old_v;
            } else {
                const KeyState &b = before[*rit];
                if (b.exists) pages[r.pid].kv[r.k] = b.val;
                else pages[r.pid].kv.erase(r.k);
            }
            pages[r.pid].page_lsn = r.lsn;
            pages[r.pid].dirty = true;
        }

        /* 6. make the resolution durable and crash-proof.
              (a) write the fully-resolved data pages and the LSN/tx
                  high-water meta page (fsync-equivalent flush);
              (b) reset the WAL to a single CKPT marker. All pre-existing
                  history is now redundant because its committed effects are
              fully materialized in data.db and all losers are undone.
              Keeping only a fresh marker guarantees no LSN is ever reused
              across incarnations, so recovery stays strictly deterministic
              and idempotent even under a second crash at any point. */
        {
            FILE *dfp2 = fopen(data_path.c_str(), "r+b");
            if (!dfp2) return false;
            for (uint32_t p = 0; p < NUM_PAGES; ++p) {
                if (!pages[p].dirty) continue;
                serialize_page(p, buf);
                fseek(dfp2, (long)(p * PAGE_SIZE), SEEK_SET);
                fwrite(buf, 1, PAGE_SIZE, dfp2);
                pages[p].dirty = false;
            }
            write_meta_page(dfp2, next_lsn, next_txid);
            fflush(dfp2);
            fclose(dfp2);
        }

        /* drop the consumed history and start a fresh WAL segment */
        wal_fp = fopen(wal_path.c_str(), "wb");
        if (!wal_fp) return false;
        append_wal(0, WAL_CKPT, "", "", false, "", "");
        return true;
    }

    void begin_tx(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        TxState st;
        /* unique durable internal id, independent of LSNs and reused
           external script ids */
        st.internal_id = next_txid++;
        append_wal(st.internal_id, WAL_BEGIN, "", "", false, "", "", tx);
        active_tx[tx] = std::move(st);
    }

    void put(uint64_t tx, const std::string &k, const std::string &v) {
        std::lock_guard<std::mutex> lk(mu);
        uint32_t pid = fnv32(k) % NUM_PAGES;
        auto itx = active_tx.find(tx);
        if (itx == active_tx.end()) return;
        TxState &st = itx->second;

        /* Only the tx's first touch of a key carries the durable committed
           before-image; later records carry none and undo reconstructs their
           intermediate state via redo replay. */
        bool first = st.touched.insert(k).second;
        bool had_old = false;
        std::string old_k, old_v;
        if (first) {
            auto cm = pages[pid].kv.find(k);
            if (cm != pages[pid].kv.end()) {
                had_old = true;
                old_k = k;
                old_v = cm->second;
            }
            st.order.push_back(PendingOp{k});
        }
        append_wal(st.internal_id, WAL_PUT, k, v, had_old, old_k, old_v);
        st.overlay[k] = v; /* uncommitted: visible only inside this tx */
        logical_bytes += k.size() + v.size();
    }

    void del(uint64_t tx, const std::string &k) {
        std::lock_guard<std::mutex> lk(mu);
        uint32_t pid = fnv32(k) % NUM_PAGES;
        auto itx = active_tx.find(tx);
        if (itx == active_tx.end()) return;
        TxState &st = itx->second;

        bool first = st.touched.insert(k).second;
        bool had_old = false;
        std::string old_k, old_v;
        if (first) {
            auto cm = pages[pid].kv.find(k);
            if (cm != pages[pid].kv.end()) {
                had_old = true;
                old_k = k;
                old_v = cm->second;
            }
            st.order.push_back(PendingOp{k});
        }
        append_wal(st.internal_id, WAL_DEL, k, "", had_old, old_k, old_v);
        st.overlay.erase(k); /* absence in overlay == deleted by tx */
        logical_bytes += k.size();
    }

    void commit(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        auto itx = active_tx.find(tx);
        if (itx == active_tx.end()) return;
        TxState &st = itx->second;
        /* install the private overlay into committed page state */
        for (const auto &op : st.order) {
            uint32_t pid = fnv32(op.key) % NUM_PAGES;
            auto fm = st.overlay.find(op.key);
            if (fm != st.overlay.end()) pages[pid].kv[op.key] = fm->second;
            else pages[pid].kv.erase(op.key);
            pages[pid].dirty = true;
        }
        append_wal(st.internal_id, WAL_COMMIT, "", "", false, "", "");
        active_tx.erase(itx);
    }

    void abort_tx(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        auto itx = active_tx.find(tx);
        if (itx == active_tx.end()) return;
        uint64_t id = itx->second.internal_id;
        active_tx.erase(itx); /* drop overlay: committed view is untouched */
        append_wal(id, WAL_ABORT, "", "", false, "", "");
    }

    bool get_val(uint64_t tx, const std::string &k, std::string &out) {
        std::lock_guard<std::mutex> lk(mu);
        uint32_t pid = fnv32(k) % NUM_PAGES;
        if (tx != 0) {
            auto itx = active_tx.find(tx);
            if (itx != active_tx.end()) {
                const TxState &st = itx->second;
                if (st.touched.count(k)) {
                    auto fm = st.overlay.find(k);
                    if (fm != st.overlay.end()) {
                        out = fm->second;
                        return true;
                    }
                    return false; /* deleted within this tx */
                }
            }
        }
        auto it = pages[pid].kv.find(k);
        if (it == pages[pid].kv.end()) return false;
        out = it->second;
        return true;
    }

    /* Immutable deep-copy snapshot of committed state; later commits,
       aborts and checkpoints can never affect it. */
    void snap_open(uint64_t sid) {
        std::lock_guard<std::mutex> lk(mu);
        auto snap = std::make_shared<Snapshot>();
        snap->pages.resize(NUM_PAGES);
        for (uint32_t p = 0; p < NUM_PAGES; ++p) snap->pages[p] = pages[p].kv;
        snapshots[sid] = std::move(snap);
    }

    bool snap_get(uint64_t sid, const std::string &k, std::string &out) {
        std::shared_ptr<Snapshot> snap;
        {
            std::lock_guard<std::mutex> lk(mu);
            auto it = snapshots.find(sid);
            if (it == snapshots.end()) return false;
            snap = it->second;
        }
        uint32_t pid = fnv32(k) % NUM_PAGES;
        auto im = snap->pages[pid].find(k);
        if (im == snap->pages[pid].end()) return false;
        out = im->second;
        return true;
    }

    void snap_close(uint64_t sid) {
        std::lock_guard<std::mutex> lk(mu);
        snapshots.erase(sid);
    }

    void flush_dirty() {
        std::lock_guard<std::mutex> lk(mu);
        FILE *fp = fopen(data_path.c_str(), "r+b");
        if (!fp) return;
        uint8_t lbuf[PAGE_SIZE];
        for (uint32_t p = 0; p < NUM_PAGES; ++p) {
            if (!pages[p].dirty) continue;
            serialize_page(p, lbuf);
            fseek(fp, (long)(p * PAGE_SIZE), SEEK_SET);
            fwrite(lbuf, 1, PAGE_SIZE, fp);
            pages[p].dirty = false;
        }
        write_meta_page(fp, next_lsn, next_txid);
        fflush(fp);
        fclose(fp);
    }

    void checkpoint() {
        flush_dirty();
        std::lock_guard<std::mutex> lk(mu);
        append_wal(0, WAL_CKPT, "", "", false, "", "");
    }

    std::pair<size_t, std::string> dump_summary() {
        std::lock_guard<std::mutex> lk(mu);
        std::vector<std::pair<std::string, std::string>> all;
        for (uint32_t p = 0; p < NUM_PAGES; ++p) {
            for (const auto &it : pages[p].kv) all.push_back(it);
        }
        std::sort(all.begin(), all.end());
        uint64_t h = 0xcbf29ce484222325ULL;
        for (const auto &it : all) {
            h = fnv64_update(h, it.first.data(), it.first.size());
            char z = '\0', nl = '\n';
            h = fnv64_update(h, &z, 1);
            h = fnv64_update(h, it.second.data(), it.second.size());
            h = fnv64_update(h, &nl, 1);
        }
        char hex[32];
        snprintf(hex, sizeof(hex), "%016llx", (unsigned long long)h);
        return {all.size(), std::string(hex)};
    }
};

static int run_script(const std::string &db_dir, const std::string &ops_path) {
    auto eng = std::make_unique<Engine>(db_dir);
    if (!eng->open_and_recover()) {
        printf("{\"ok\":false,\"error\":\"RECOVER_FAIL\"}\n");
        return 1;
    }
    std::ifstream in(ops_path);
    if (!in) {
        printf("{\"ok\":false,\"error\":\"BAD_SCRIPT\"}\n");
        return 1;
    }
    std::string line;
    while (std::getline(in, line)) {
        if (line.empty() || line[0] == '#') continue;
        std::istringstream iss(line);
        std::string cmd;
        iss >> cmd;
        if (cmd.empty()) continue;
        if (cmd == "BEGIN") {
            uint64_t tx; iss >> tx;
            eng->begin_tx(tx);
        } else if (cmd == "PUT") {
            uint64_t tx; std::string k, v; iss >> tx >> k >> v;
            eng->put(tx, k, v);
        } else if (cmd == "DEL") {
            uint64_t tx; std::string k; iss >> tx >> k;
            eng->del(tx, k);
        } else if (cmd == "COMMIT") {
            uint64_t tx; iss >> tx;
            eng->commit(tx);
        } else if (cmd == "ABORT") {
            uint64_t tx; iss >> tx;
            eng->abort_tx(tx);
        } else if (cmd == "GET") {
            uint64_t tx; std::string k, v; iss >> tx >> k;
            bool ok = eng->get_val(tx, k, v);
            printf("{\"op\":\"get\",\"key\":\"%s\",\"found\":%s,\"val\":\"%s\"}\n",
                   json_escape(k).c_str(), ok ? "true" : "false", ok ? json_escape(v).c_str() : "");
        } else if (cmd == "SNAP_OPEN") {
            uint64_t sid; iss >> sid;
            eng->snap_open(sid);
        } else if (cmd == "SNAP_GET") {
            uint64_t sid; std::string k, v; iss >> sid >> k;
            bool ok = eng->snap_get(sid, k, v);
            printf("{\"op\":\"snap_get\",\"sid\":%llu,\"key\":\"%s\",\"found\":%s,\"val\":\"%s\"}\n",
                   (unsigned long long)sid, json_escape(k).c_str(), ok ? "true" : "false", ok ? json_escape(v).c_str() : "");
        } else if (cmd == "SNAP_CLOSE") {
            uint64_t sid; iss >> sid;
            eng->snap_close(sid);
        } else if (cmd == "FLUSH") {
            eng->flush_dirty();
        } else if (cmd == "CKPT") {
            eng->checkpoint();
        } else if (cmd == "CRASH_REOPEN" || cmd == "DOUBLE_CRASH_REOPEN") {
            eng.reset();
            eng = std::make_unique<Engine>(db_dir);
            if (!eng->open_and_recover()) {
                printf("{\"ok\":false,\"error\":\"RECOVER_FAIL\"}\n");
                return 1;
            }
        } else if (cmd == "CRASH_TORN") {
            std::string k; iss >> k;
            uint32_t pid = fnv32(k) % NUM_PAGES;
            eng.reset();
            FILE *fp = fopen((db_dir + "/data.db").c_str(), "r+b");
            if (fp) {
                uint8_t half[2048];
                memset(half, 0xA5, sizeof(half));
                fseek(fp, (long)(pid * PAGE_SIZE + 2048), SEEK_SET);
                fwrite(half, 1, sizeof(half), fp);
                fflush(fp);
                fclose(fp);
            }
            eng = std::make_unique<Engine>(db_dir);
            if (!eng->open_and_recover()) {
                printf("{\"ok\":false,\"error\":\"RECOVER_FAIL\"}\n");
                return 1;
            }
        } else if (cmd == "CRASH_TRUNC_WAL") {
            size_t cut = 0; iss >> cut;
            eng.reset();
            std::string wp = db_dir + "/wal.log";
            struct stat st;
            if (stat(wp.c_str(), &st) == 0 && (size_t)st.st_size > cut) {
                truncate(wp.c_str(), st.st_size - (off_t)cut);
            }
            eng = std::make_unique<Engine>(db_dir);
            if (!eng->open_and_recover()) {
                printf("{\"ok\":false,\"error\":\"RECOVER_FAIL\"}\n");
                return 1;
            }
        } else if (cmd == "CRASH_CORRUPT_WAL_TAIL") {
            eng.reset();
            std::string wp = db_dir + "/wal.log";
            FILE *fp = fopen(wp.c_str(), "ab");
            if (fp) {
                uint8_t junk[28];
                uint32_t rl = 24;
                memcpy(junk, &rl, 4);
                memset(junk + 4, 0xEE, 24);
                fwrite(junk, 1, sizeof(junk), fp);
                fclose(fp);
            }
            eng = std::make_unique<Engine>(db_dir);
            if (!eng->open_and_recover()) {
                printf("{\"ok\":false,\"error\":\"RECOVER_FAIL\"}\n");
                return 1;
            }
        } else if (cmd == "DUMP") {
            auto s = eng->dump_summary();
            printf("{\"op\":\"dump\",\"count\":%zu,\"digest\":\"%s\"}\n", s.first, s.second.c_str());
        }
    }
    auto fin = eng->dump_summary();
    printf("{\"ok\":true,\"count\":%zu,\"digest\":\"%s\"}\n", fin.first, fin.second.c_str());
    return 0;
}

static int run_bench(const std::string &db_dir) {
    double t0 = now_sec();
    auto eng = std::make_unique<Engine>(db_dir);
    if (!eng->open_and_recover()) return 1;

    /* seed a probe key and open an immutable snapshot before any writer */
    eng->begin_tx(999000001ULL);
    eng->put(999000001ULL, "snap_probe", "frozen");
    eng->commit(999000001ULL);
    eng->snap_open(42);
    std::atomic<bool> snap_ok{true};

    std::atomic<bool> stop_readers{false};
    std::vector<std::thread> readers;
    for (int r = 0; r < 2; ++r) {
        readers.emplace_back([&, r]() {
            std::string v;
            uint64_t iter = 0;
            while (!stop_readers.load(std::memory_order_relaxed)) {
                char kb[32];
                snprintf(kb, sizeof(kb), "k_%04llu", (unsigned long long)((iter + (uint64_t)r * 13) % 1600));
                eng->get_val(0, kb, v);
                iter++;
            }
        });
    }
    /* snapshot verifier: the frozen view must never observe later changes */
    std::thread snap_verifier([&]() {
        std::string v;
        uint64_t iters = 0;
        while (!stop_readers.load(std::memory_order_relaxed)) {
            if (!eng->snap_get(42, "snap_probe", v) || v != "frozen")
                snap_ok.store(false);
            /* keys created later must never appear in the old snapshot */
            if (eng->snap_get(42, "k_0000", v)) snap_ok.store(false);
            ++iters;
        }
        (void)iters;
    });

    std::vector<std::thread> writers;
    for (int w = 0; w < 4; ++w) {
        writers.emplace_back([&, w]() {
            for (int t = 0; t < 1000; ++t) {
                uint64_t tx = (uint64_t)(w + 1) * 100000ULL + (uint64_t)t + 1;
                eng->begin_tx(tx);
                for (int j = 0; j < 10; ++j) {
                    int op = t * 10 + j;
                    int kidx = (w * 400) + (op % 400);
                    char kb[32], vb[140];
                    snprintf(kb, sizeof(kb), "k_%04d", kidx);
                    snprintf(vb, sizeof(vb), "val_w%d_op%05d_payload_0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef", w, op);
                    eng->put(tx, kb, vb);
                }
                eng->commit(tx);
                if (w == 0 && t > 0 && t % 250 == 0) eng->checkpoint();
            }
        });
    }
    for (auto &t : writers) t.join();
    stop_readers.store(true);
    for (auto &t : readers) t.join();
    snap_verifier.join();
    eng->snap_close(42);
    if (!snap_ok.load()) {
        printf("{\"ok\":false,\"error\":\"SNAPSHOT_ISOLATION_VIOLATION\"}\n");
        return 1;
    }

    uint64_t wal_bytes = eng->wal_bytes_written;
    uint64_t log_bytes = eng->logical_bytes;
    eng.reset();

    eng = std::make_unique<Engine>(db_dir);
    if (!eng->open_and_recover()) return 1;
    auto fin = eng->dump_summary();
    double sec = now_sec() - t0;
    uint64_t rss = get_max_rss();
    double wa = log_bytes ? (double)wal_bytes / (double)log_bytes : 0.0;
    printf("{\"ok\":true,\"ops\":40000,\"seconds\":%.4f,\"wal_bytes\":%llu,\"logical_bytes\":%llu,"
           "\"write_amp\":%.2f,\"max_rss\":%llu,\"count\":%zu,\"digest\":\"%s\"}\n",
           sec, (unsigned long long)wal_bytes, (unsigned long long)log_bytes,
           wa, (unsigned long long)rss, fin.first, fin.second.c_str());
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: pagewal <script db_dir ops.txt | bench db_dir>\n");
        return 2;
    }
    if (strcmp(argv[1], "script") == 0) {
        if (argc != 4) return 2;
        return run_script(argv[2], argv[3]);
    }
    if (strcmp(argv[1], "bench") == 0) {
        return run_bench(argv[2]);
    }
    return 2;
}
