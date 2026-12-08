#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <mutex>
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
    std::map<std::string, std::string> kv;
    bool dirty = false;
};

struct TxAction {
    bool is_del;
    std::string key;
    bool had_old;
    std::string old_val;
    std::string new_val;
};

class Engine {
public:
    std::string dir;
    std::string data_path;
    std::string wal_path;
    FILE *wal_fp = nullptr;
    uint64_t next_lsn = 1;
    uint64_t wal_bytes_written = 0;
    uint64_t logical_bytes = 0;
    std::vector<PageMem> pages;
    std::unordered_map<uint64_t, std::vector<TxAction>> active_tx;
    std::unordered_map<uint64_t, bool> snapshots;
    std::mutex mu;

    Engine(const std::string &d) : dir(d), pages(NUM_PAGES) {
        mkdir(d.c_str(), 0755);
        data_path = d + "/data.db";
        wal_path = d + "/wal.log";
    }

    ~Engine() {
        if (wal_fp) fclose(wal_fp);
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
            if (off + 4 + kl + vl > PAGE_SIZE) return false;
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

    void deserialize_page_unsafe(uint32_t pid, const uint8_t *buf) {
        pages[pid].kv.clear();
        uint32_t magic = 0, cnt = 0;
        memcpy(&magic, buf + 0, 4);
        if (magic != PAGE_MAGIC) return;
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
    }

    void init_data_file_if_missing() {
        struct stat st;
        if (stat(data_path.c_str(), &st) == 0 && st.st_size == (off_t)(NUM_PAGES * PAGE_SIZE)) {
            return;
        }
        FILE *fp = fopen(data_path.c_str(), "wb");
        uint8_t buf[PAGE_SIZE];
        for (uint32_t p = 0; p < NUM_PAGES; ++p) {
            serialize_page(p, buf);
            fwrite(buf, 1, PAGE_SIZE, fp);
        }
        fclose(fp);
    }

    bool open_and_recover() {
        init_data_file_if_missing();
        FILE *dfp = fopen(data_path.c_str(), "rb");
        if (!dfp) return false;
        uint8_t buf[PAGE_SIZE];
        for (uint32_t p = 0; p < NUM_PAGES; ++p) {
            if (fread(buf, 1, PAGE_SIZE, dfp) == PAGE_SIZE) {
                deserialize_page_unsafe(p, buf);
            }
        }
        fclose(dfp);

        /* Naive WAL scan: fails on any truncated/corrupted WAL, ignores pre-ckpt txs, no Undo */
        FILE *wfp = fopen(wal_path.c_str(), "rb");
        if (wfp) {
            struct WalRec {
                uint64_t lsn;
                uint64_t txid;
                uint8_t type;
                std::string k, v;
            };
            std::vector<WalRec> recs;
            size_t last_ckpt = 0;
            while (true) {
                uint32_t rlen = 0;
                size_t got = fread(&rlen, 1, 4, wfp);
                if (got == 0) break;
                if (got != 4 || rlen < 20) {
                    fclose(wfp);
                    return false;
                }
                std::vector<uint8_t> body(rlen);
                if (fread(body.data(), 1, rlen, wfp) != rlen) {
                    fclose(wfp);
                    return false;
                }
                uint32_t want_crc = 0;
                memcpy(&want_crc, body.data() + rlen - 4, 4);
                if (crc32_calc(body.data(), rlen - 4) != want_crc) {
                    fclose(wfp);
                    return false;
                }
                WalRec r;
                memcpy(&r.lsn, body.data() + 0, 8);
                memcpy(&r.txid, body.data() + 8, 8);
                r.type = body[16];
                if (r.lsn >= next_lsn) next_lsn = r.lsn + 1;
                if (r.type == WAL_PUT || r.type == WAL_DEL) {
                    uint16_t kl = 0, vl = 0;
                    memcpy(&kl, body.data() + 17, 2);
                    memcpy(&vl, body.data() + 19, 2);
                    r.k.assign((const char *)(body.data() + 21), kl);
                    r.v.assign((const char *)(body.data() + 21 + kl), vl);
                }
                if (r.type == WAL_CKPT) last_ckpt = recs.size();
                recs.push_back(std::move(r));
            }
            fclose(wfp);

            std::unordered_map<uint64_t, bool> committed;
            for (size_t i = last_ckpt; i < recs.size(); ++i) {
                if (recs[i].type == WAL_COMMIT) committed[recs[i].txid] = true;
            }
            for (size_t i = last_ckpt; i < recs.size(); ++i) {
                const auto &r = recs[i];
                if (!committed[r.txid]) continue;
                uint32_t pid = fnv32(r.k) % NUM_PAGES;
                if (r.lsn > pages[pid].page_lsn) {
                    if (r.type == WAL_PUT) pages[pid].kv[r.k] = r.v;
                    else if (r.type == WAL_DEL) pages[pid].kv.erase(r.k);
                    pages[pid].page_lsn = r.lsn;
                    pages[pid].dirty = true;
                }
            }
        }
        wal_fp = fopen(wal_path.c_str(), "ab");
        return wal_fp != nullptr;
    }

    uint64_t append_wal_full(uint64_t txid, uint8_t type, uint32_t pid,
                             const std::string &k, const std::string &v) {
        uint64_t lsn = next_lsn++;
        bool attach_page = (type == WAL_PUT || type == WAL_DEL);
        size_t payload = 17 + (attach_page ? (4 + k.size() + v.size() + PAGE_SIZE) : 0);
        uint32_t rlen = (uint32_t)(payload + 4);
        std::vector<uint8_t> body(rlen, 0);
        memcpy(body.data() + 0, &lsn, 8);
        memcpy(body.data() + 8, &txid, 8);
        body[16] = type;
        if (attach_page) {
            uint16_t kl = (uint16_t)k.size();
            uint16_t vl = (uint16_t)v.size();
            memcpy(body.data() + 17, &kl, 2);
            memcpy(body.data() + 19, &vl, 2);
            memcpy(body.data() + 21, k.data(), kl);
            memcpy(body.data() + 21 + kl, v.data(), vl);
            serialize_page(pid, body.data() + 21 + kl + vl);
        }
        uint32_t crc = crc32_calc(body.data(), rlen - 4);
        memcpy(body.data() + rlen - 4, &crc, 4);
        fwrite(&rlen, 1, 4, wal_fp);
        fwrite(body.data(), 1, rlen, wal_fp);
        fflush(wal_fp);
        wal_bytes_written += 4 + rlen;
        return lsn;
    }

    void begin_tx(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        active_tx[tx] = {};
        append_wal_full(tx, WAL_BEGIN, 0, "", "");
    }

    void put(uint64_t tx, const std::string &k, const std::string &v) {
        std::lock_guard<std::mutex> lk(mu);
        uint32_t pid = fnv32(k) % NUM_PAGES;
        TxAction act{false, k, false, "", v};
        auto it = pages[pid].kv.find(k);
        if (it != pages[pid].kv.end()) {
            act.had_old = true;
            act.old_val = it->second;
        }
        active_tx[tx].push_back(act);
        uint64_t lsn = append_wal_full(tx, WAL_PUT, pid, k, v);
        pages[pid].kv[k] = v;
        pages[pid].page_lsn = lsn;
        pages[pid].dirty = true;
        logical_bytes += k.size() + v.size();
    }

    void del(uint64_t tx, const std::string &k) {
        std::lock_guard<std::mutex> lk(mu);
        uint32_t pid = fnv32(k) % NUM_PAGES;
        TxAction act{true, k, false, "", ""};
        auto it = pages[pid].kv.find(k);
        if (it != pages[pid].kv.end()) {
            act.had_old = true;
            act.old_val = it->second;
        }
        active_tx[tx].push_back(act);
        uint64_t lsn = append_wal_full(tx, WAL_DEL, pid, k, "");
        pages[pid].kv.erase(k);
        pages[pid].page_lsn = lsn;
        pages[pid].dirty = true;
        logical_bytes += k.size();
    }

    void commit(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        append_wal_full(tx, WAL_COMMIT, 0, "", "");
        active_tx.erase(tx);
    }

    void abort_tx(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        auto it = active_tx.find(tx);
        if (it != active_tx.end()) {
            for (auto rit = it->second.rbegin(); rit != it->second.rend(); ++rit) {
                uint32_t pid = fnv32(rit->key) % NUM_PAGES;
                if (rit->had_old) pages[pid].kv[rit->key] = rit->old_val;
                else pages[pid].kv.erase(rit->key);
                pages[pid].dirty = true;
            }
            active_tx.erase(it);
        }
        append_wal_full(tx, WAL_ABORT, 0, "", "");
    }

    bool get_val(uint64_t /*tx*/, const std::string &k, std::string &out) {
        uint32_t pid = fnv32(k) % NUM_PAGES;
        auto it = pages[pid].kv.find(k);
        if (it == pages[pid].kv.end()) return false;
        out = it->second;
        return true;
    }

    void flush_dirty() {
        std::lock_guard<std::mutex> lk(mu);
        FILE *fp = fopen(data_path.c_str(), "r+b");
        if (!fp) return;
        uint8_t buf[PAGE_SIZE];
        for (uint32_t p = 0; p < NUM_PAGES; ++p) {
            if (!pages[p].dirty) continue;
            serialize_page(p, buf);
            fseek(fp, (long)(p * PAGE_SIZE), SEEK_SET);
            fwrite(buf, 1, PAGE_SIZE, fp);
            pages[p].dirty = false;
        }
        fflush(fp);
        fclose(fp);
    }

    void checkpoint() {
        flush_dirty();
        std::lock_guard<std::mutex> lk(mu);
        append_wal_full(0, WAL_CKPT, 0, "", "");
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
            eng->snapshots[sid] = true;
        } else if (cmd == "SNAP_GET") {
            uint64_t sid; std::string k, v; iss >> sid >> k;
            bool ok = eng->get_val(0, k, v);
            printf("{\"op\":\"snap_get\",\"sid\":%llu,\"key\":\"%s\",\"found\":%s,\"val\":\"%s\"}\n",
                   (unsigned long long)sid, json_escape(k).c_str(), ok ? "true" : "false", ok ? json_escape(v).c_str() : "");
        } else if (cmd == "SNAP_CLOSE") {
            uint64_t sid; iss >> sid;
            eng->snapshots.erase(sid);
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
