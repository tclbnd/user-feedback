// walengine — zero-dependency CRC32 WAL + layered SSTable + MVCC snapshot KV engine.
//
// Single translation unit, C++17, POSIX file I/O only (no external deps).
//
// Persistence layout under <db_dir>:
//   wal.log        : append-only records: seq(u64LE) op(u8) key_len(u32LE)
//                    val_len(u32LE) key val crc32(u32LE over the preceding bytes)
//   manifest.txt   : text manifest: "max_seq <n>" and "sst <id> level <0|1|2>"
//   sst_<id>.bin   : magic "WES1" + records [klen(u32LE) seq(u64LE) op(u8)
//                    vlen(u32LE) key val] sorted by (key asc, seq desc),
//                    terminated by crc32(u32LE) over all preceding bytes.

#include <algorithm>
#include <cctype>
#include <chrono>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <fcntl.h>
#include <iomanip>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {

constexpr uint8_t OP_PUT = 1;
constexpr uint8_t OP_DEL = 2;
constexpr size_t WAL_HDR = 17; // seq(8) + op(1) + key_len(4) + val_len(4)
constexpr size_t MAX_KV_LEN = (1u << 28);

// ---------------------------------------------------------------- CRC32 (IEEE)

uint32_t g_crcTab[256];
bool g_crcReady = false;

void crcInit() {
    for (uint32_t i = 0; i < 256; ++i) {
        uint32_t c = i;
        for (int k = 0; k < 8; ++k)
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        g_crcTab[i] = c;
    }
    g_crcReady = true;
}

inline uint32_t crcUpdate(uint32_t c, const uint8_t* p, size_t n) {
    if (!g_crcReady) crcInit();
    for (size_t i = 0; i < n; ++i)
        c = g_crcTab[(c ^ p[i]) & 0xFFu] ^ (c >> 8);
    return c;
}

inline uint32_t crcFinish(uint32_t c) { return c ^ 0xFFFFFFFFu; }

uint32_t crc32Buf(const void* p, size_t n) {
    return crcFinish(crcUpdate(0xFFFFFFFFu, static_cast<const uint8_t*>(p), n));
}

// ------------------------------------------------------- little-endian helpers

void wr32(uint8_t* p, uint32_t v) {
    p[0] = static_cast<uint8_t>(v);
    p[1] = static_cast<uint8_t>(v >> 8);
    p[2] = static_cast<uint8_t>(v >> 16);
    p[3] = static_cast<uint8_t>(v >> 24);
}
void wr64(uint8_t* p, uint64_t v) {
    for (int i = 0; i < 8; ++i) p[i] = static_cast<uint8_t>(v >> (8 * i));
}
uint32_t rd32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}
uint64_t rd64(const uint8_t* p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i) v |= static_cast<uint64_t>(p[i]) << (8 * i);
    return v;
}

// ------------------------------------------------------------- file utilities

bool fileExists(const std::string& path) {
    struct stat st;
    return ::stat(path.c_str(), &st) == 0;
}

bool ensureDir(const std::string& path) {
    if (path.empty()) return false;
    struct stat st;
    if (::stat(path.c_str(), &st) == 0) return S_ISDIR(st.st_mode);
    size_t slash = path.find_last_of('/');
    if (slash != std::string::npos && slash > 0) {
        if (!ensureDir(path.substr(0, slash))) return false;
    }
    if (::mkdir(path.c_str(), 0755) != 0 && errno != EEXIST) return false;
    return true;
}

bool readFileAll(const std::string& path, std::vector<uint8_t>& out) {
    int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) return false;
    struct stat st;
    if (::fstat(fd, &st) != 0) { ::close(fd); return false; }
    out.resize(static_cast<size_t>(st.st_size));
    size_t off = 0;
    while (off < out.size()) {
        ssize_t r = ::read(fd, out.data() + off, out.size() - off);
        if (r < 0) {
            if (errno == EINTR) continue;
            ::close(fd);
            return false;
        }
        if (r == 0) break;
        off += static_cast<size_t>(r);
    }
    ::close(fd);
    out.resize(off);
    return true;
}

bool writeFileAtomic(const std::string& path, const std::string& data) {
    std::string tmp = path + ".tmp";
    int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return false;
    size_t off = 0;
    while (off < data.size()) {
        ssize_t w = ::write(fd, data.data() + off, data.size() - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            ::close(fd);
            ::unlink(tmp.c_str());
            return false;
        }
        off += static_cast<size_t>(w);
    }
    (void)::fsync(fd);
    if (::close(fd) != 0) { ::unlink(tmp.c_str()); return false; }
    if (::rename(tmp.c_str(), path.c_str()) != 0) {
        ::unlink(tmp.c_str());
        return false;
    }
    return true;
}

bool removeDirRecursive(const std::string& path) {
    DIR* d = ::opendir(path.c_str());
    if (!d) return false;
    struct dirent* de;
    while ((de = ::readdir(d)) != nullptr) {
        std::string name = de->d_name;
        if (name == "." || name == "..") continue;
        std::string p = path + "/" + name;
        struct stat st;
        if (::lstat(p.c_str(), &st) != 0) continue;
        if (S_ISDIR(st.st_mode)) {
            removeDirRecursive(p);
        } else {
            ::unlink(p.c_str());
        }
    }
    ::closedir(d);
    return ::rmdir(path.c_str()) == 0;
}

// ------------------------------------------------------------------- JSON IO

std::string jsonEscape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 2);
    for (unsigned char ch : s) {
        switch (ch) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            default:
                if (ch < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(ch));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(ch));
                }
                break;
        }
    }
    return out;
}

int printInvalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    std::cout.flush();
    return 1;
}

// ------------------------------------------------------------------- engine

struct Entry {
    std::string key;
    uint64_t seq = 0;
    uint8_t op = OP_PUT;
    std::string val;
};

struct Version {
    uint64_t seq;
    uint8_t op;
    std::string val;
};

struct SSTable {
    uint64_t id = 0;
    int level = 0;
    std::vector<Entry> entries; // sorted by (key asc, seq desc)
};

struct GetResult {
    bool found = false;
    std::string value;
};

struct Stats {
    uint64_t seq = 0;
    size_t l0 = 0, l1 = 0, l2 = 0;
    size_t memEntries = 0;
    size_t liveKeys = 0;
};

struct Row {
    uint64_t seq = 0;
    uint8_t op = OP_PUT;
    std::string val;
};

void sortEntries(std::vector<Entry>& e) {
    std::sort(e.begin(), e.end(), [](const Entry& a, const Entry& b) {
        if (a.key != b.key) return a.key < b.key;
        return a.seq > b.seq;
    });
}

bool writeSSTFile(const std::string& path, const std::vector<Entry>& es) {
    std::string buf;
    buf.reserve(8 + es.size() * 48);
    buf.append("WES1", 4);
    for (const Entry& e : es) {
        uint8_t h[WAL_HDR]; // same size: klen(4) seq(8) op(1) vlen(4)
        wr32(h + 0, static_cast<uint32_t>(e.key.size()));
        wr64(h + 4, e.seq);
        h[12] = e.op;
        wr32(h + 13, static_cast<uint32_t>(e.val.size()));
        buf.append(reinterpret_cast<const char*>(h), sizeof(h));
        buf.append(e.key);
        buf.append(e.val);
    }
    uint32_t crc = crc32Buf(buf.data(), buf.size());
    uint8_t cb[4];
    wr32(cb, crc);
    buf.append(reinterpret_cast<const char*>(cb), sizeof(cb));
    return writeFileAtomic(path, buf);
}

std::unique_ptr<SSTable> loadSSTFile(const std::string& path, bool& ok) {
    ok = false;
    std::vector<uint8_t> d;
    if (!readFileAll(path, d)) return nullptr;
    if (d.size() < 8) return nullptr;
    if (std::memcmp(d.data(), "WES1", 4) != 0) return nullptr;
    size_t payloadEnd = d.size() - 4;
    uint32_t storedCrc = rd32(d.data() + payloadEnd);
    if (crc32Buf(d.data(), payloadEnd) != storedCrc) return nullptr;

    auto t = std::unique_ptr<SSTable>(new SSTable());
    size_t p = 4;
    while (p < payloadEnd) {
        if (payloadEnd - p < WAL_HDR) return nullptr;
        uint32_t kl = rd32(d.data() + p);
        uint64_t sq = rd64(d.data() + p + 4);
        uint8_t op = d[p + 12];
        uint32_t vl = rd32(d.data() + p + 13);
        p += WAL_HDR;
        if (op != OP_PUT && op != OP_DEL) return nullptr;
        if (kl > MAX_KV_LEN || vl > MAX_KV_LEN) return nullptr;
        if (payloadEnd - p < static_cast<size_t>(kl) + vl) return nullptr;
        Entry e;
        e.key.assign(reinterpret_cast<const char*>(d.data() + p), kl);
        p += kl;
        e.val.assign(reinterpret_cast<const char*>(d.data() + p), vl);
        p += vl;
        e.seq = sq;
        e.op = op;
        t->entries.push_back(std::move(e));
    }
    if (p != payloadEnd) return nullptr;
    sortEntries(t->entries);
    ok = true;
    return t;
}

class Engine {
public:
    std::string dir;
    uint64_t nextId = 1;
    uint64_t seq = 0;
    std::map<std::string, std::vector<Version>> mem; // per key, seq ascending
    std::vector<std::unique_ptr<SSTable>> ssts;
    std::map<int, uint64_t> snaps;
    FILE* wal = nullptr;

    ~Engine() { close(); }

    void close() {
        if (wal != nullptr) {
            std::fflush(wal);
            std::fclose(wal);
            wal = nullptr;
        }
        ssts.clear();
        mem.clear();
        snaps.clear();
        seq = 0;
        nextId = 1;
    }

    bool open(const std::string& d) {
        close();
        dir = d;
        if (!ensureDir(dir)) return false;

        // Load manifest.
        std::vector<std::pair<uint64_t, int>> listed;
        std::string mp = dir + "/manifest.txt";
        if (fileExists(mp)) {
            std::vector<uint8_t> mf;
            if (!readFileAll(mp, mf)) return false;
            parseManifest(std::string(reinterpret_cast<const char*>(mf.data()), mf.size()), listed);
        }

        // Load every listed SSTable.
        for (const auto& item : listed) {
            uint64_t id = item.first;
            int lvl = item.second;
            std::string sp = dir + "/sst_" + std::to_string(id) + ".bin";
            bool ok = false;
            std::unique_ptr<SSTable> t = loadSSTFile(sp, ok);
            if (!ok || !t) return false;
            t->id = id;
            t->level = lvl;
            nextId = std::max(nextId, id + 1);
            for (const Entry& e : t->entries) seq = std::max(seq, e.seq);
            ssts.push_back(std::move(t));
        }

        // Replay WAL with torn-tail truncation.
        std::string wp = dir + "/wal.log";
        if (!recoverWal(wp)) return false;

        wal = std::fopen(wp.c_str(), "ab");
        if (wal == nullptr) return false;
        return true;
    }

    uint64_t currentSeq() const { return seq; }

    uint64_t put(const std::string& key, const std::string& val) {
        ++seq;
        mem[key].push_back(Version{seq, OP_PUT, val});
        appendWal(seq, OP_PUT, key, val);
        return seq;
    }

    uint64_t del(const std::string& key) {
        ++seq;
        mem[key].push_back(Version{seq, OP_DEL, std::string()});
        appendWal(seq, OP_DEL, key, std::string());
        return seq;
    }

    bool createSnapshot(int id, uint64_t& snapSeq) {
        if (snaps.find(id) != snaps.end()) return false;
        snaps[id] = seq;
        snapSeq = seq;
        return true;
    }

    bool releaseSnapshot(int id) { return snaps.erase(id) > 0; }

    bool snapshotSeq(int id, uint64_t& s) const {
        auto it = snaps.find(id);
        if (it == snaps.end()) return false;
        s = it->second;
        return true;
    }

    GetResult getAtSeq(const std::string& key, uint64_t readSeq) const {
        bool have = false;
        uint64_t bestSeq = 0;
        uint8_t bestOp = OP_PUT;
        std::string bestVal;

        auto mit = mem.find(key);
        if (mit != mem.end()) {
            const auto& vs = mit->second;
            for (auto rit = vs.rbegin(); rit != vs.rend(); ++rit) {
                if (rit->seq <= readSeq) {
                    have = true;
                    bestSeq = rit->seq;
                    bestOp = rit->op;
                    bestVal = rit->val;
                    break;
                }
            }
        }

        for (const auto& t : ssts) {
            const Entry* e = findSSTWinner(*t, key, readSeq);
            if (e != nullptr && (!have || e->seq > bestSeq)) {
                have = true;
                bestSeq = e->seq;
                bestOp = e->op;
                bestVal = e->val;
            }
        }

        GetResult r;
        if (!have || bestOp == OP_DEL) return r; // found == false, value == ""
        r.found = true;
        r.value = std::move(bestVal);
        return r;
    }

    std::vector<std::pair<std::string, std::string>> scanAtSeq(
        const std::string& start, const std::string& end, uint64_t readSeq) const {
        std::map<std::string, Row> winners;

        auto mergeRow = [&](const std::string& k, uint64_t s, uint8_t op, const std::string& val) {
            auto it = winners.find(k);
            if (it == winners.end() || s > it->second.seq)
                winners[k] = Row{s, op, val};
        };

        // MemTable: ordered map, per-key versions ascending by seq.
        auto lo = mem.lower_bound(start);
        auto hi = mem.upper_bound(end);
        for (auto it = lo; it != hi; ++it) {
            const Version* w = nullptr;
            for (auto rit = it->second.rbegin(); rit != it->second.rend(); ++rit) {
                if (rit->seq <= readSeq) { w = &*rit; break; }
            }
            if (w != nullptr) mergeRow(it->first, w->seq, w->op, w->val);
        }

        // SSTables: entries sorted (key asc, seq desc).
        for (const auto& t : ssts) {
            const auto& e = t->entries;
            auto it = std::lower_bound(e.begin(), e.end(), start,
                [](const Entry& x, const std::string& k) { return x.key < k; });
            while (it != e.end() && it->key <= end) {
                std::string k = it->key;
                const Entry* w = nullptr;
                while (it != e.end() && it->key == k) {
                    if (w == nullptr && it->seq <= readSeq) w = &*it;
                    ++it;
                }
                if (w != nullptr) mergeRow(k, w->seq, w->op, w->val);
            }
        }

        std::vector<std::pair<std::string, std::string>> out;
        out.reserve(winners.size());
        for (const auto& kv : winners) {
            if (kv.second.op == OP_PUT) out.emplace_back(kv.first, kv.second.val);
        }
        return out;
    }

    Stats stats() const {
        Stats st;
        st.seq = seq;
        for (const auto& t : ssts) {
            if (t->level == 0) ++st.l0;
            else if (t->level == 1) ++st.l1;
            else if (t->level == 2) ++st.l2;
        }
        for (const auto& kv : mem) st.memEntries += kv.second.size();
        std::string fullEnd(1, static_cast<char>(0xFF));
        st.liveKeys = scanAtSeq(std::string(), fullEnd, seq).size();
        return st;
    }

    bool flush() {
        if (mem.empty()) return true;

        uint64_t id = nextId++;
        std::string finalPath = dir + "/sst_" + std::to_string(id) + ".bin";
        std::vector<Entry> all;
        size_t count = 0;
        for (const auto& kv : mem) count += kv.second.size();
        all.reserve(count);
        for (const auto& kv : mem)
            for (const Version& v : kv.second)
                all.push_back(Entry{kv.first, v.seq, v.op, v.val});
        sortEntries(all);

        if (!writeSSTFile(finalPath + ".tmp", all)) return false;
        if (::rename((finalPath + ".tmp").c_str(), finalPath.c_str()) != 0) return false;

        auto t = std::unique_ptr<SSTable>(new SSTable());
        t->id = id;
        t->level = 0;
        t->entries = std::move(all);
        ssts.push_back(std::move(t));

        if (!writeManifest()) return false;

        mem.clear();

        // Clear the flushed WAL: close and recreate truncated.
        if (wal != nullptr) { std::fclose(wal); wal = nullptr; }
        wal = std::fopen((dir + "/wal.log").c_str(), "wb");
        if (wal == nullptr) return false;
        return true;
    }

    bool compact(int level) {
        if (level != 0 && level != 1) return false;

        std::vector<SSTable*> inputs;
        for (const auto& t : ssts)
            if (t->level == level || t->level == level + 1) inputs.push_back(t.get());
        if (inputs.empty()) return true;

        size_t total = 0;
        for (SSTable* t : inputs) total += t->entries.size();
        std::vector<Entry> merged;
        merged.reserve(total);
        for (SSTable* t : inputs)
            merged.insert(merged.end(), t->entries.begin(), t->entries.end());
        sortEntries(merged);

        // Snapshot-aware retention / tombstone-preserving GC.
        // merged is sorted (key asc, seq desc), so each key group is
        // ordered newest-first. We keep:
        //   (a) the newest merged version of every key (current state);
        //   (b) the newest version <= every active snapshot seq (MVCC pin);
        //   (c) every DEL tombstone when compacting L0->L1 while L2 holds
        //       SSTables (otherwise L2 old values could resurrect).
        bool l2Present = false;
        if (level == 0) {
            for (const auto& t : ssts)
                if (t->level == 2) { l2Present = true; break; }
        }
        std::vector<char> keep(merged.size(), 0);
        for (size_t i = 0; i < merged.size();) {
            size_t j = i + 1;
            while (j < merged.size() && merged[j].key == merged[i].key) ++j;
            keep[i] = 1; // (a) newest of group
            if (l2Present) {
                for (size_t k = i; k < j; ++k)
                    if (merged[k].op == OP_DEL) keep[k] = 1; // (c)
            }
            for (const auto& snap : snaps) { // (b) snap.second == snap_seq
                for (size_t k = i; k < j; ++k) {
                    if (merged[k].seq <= snap.second) { keep[k] = 1; break; }
                }
            }
            i = j;
        }
        std::vector<Entry> kept;
        kept.reserve(merged.size());
        for (size_t k = 0; k < merged.size(); ++k)
            if (keep[k]) kept.push_back(std::move(merged[k]));
        sortEntries(kept);

        uint64_t id = nextId++;
        std::string finalPath = dir + "/sst_" + std::to_string(id) + ".bin";
        if (!writeSSTFile(finalPath + ".tmp", kept)) return false;
        if (::rename((finalPath + ".tmp").c_str(), finalPath.c_str()) != 0) return false;

        std::unordered_set<uint64_t> inputIds;
        inputIds.reserve(inputs.size() * 2 + 1);
        for (SSTable* t : inputs) {
            inputIds.insert(t->id);
            std::string p = dir + "/sst_" + std::to_string(t->id) + ".bin";
            ::unlink(p.c_str());
        }

        ssts.erase(std::remove_if(ssts.begin(), ssts.end(),
            [&](const std::unique_ptr<SSTable>& t) { return inputIds.count(t->id) > 0; }),
            ssts.end());

        auto out = std::unique_ptr<SSTable>(new SSTable());
        out->id = id;
        out->level = level + 1;
        out->entries = std::move(kept);
        ssts.push_back(std::move(out));

        return writeManifest();
    }

    bool corruptWalTail(uint64_t bytes) {
        // Make sure any buffered WAL records are ordered before the garbage.
        if (wal != nullptr) std::fflush(wal);
        std::string wp = dir + "/wal.log";
        FILE* f = std::fopen(wp.c_str(), "ab");
        if (f == nullptr) return false;
        std::vector<uint8_t> junk(4096);
        for (size_t i = 0; i < junk.size(); ++i)
            junk[i] = static_cast<uint8_t>((i * 37u + 11u) & 0xFFu);
        uint64_t left = bytes;
        while (left > 0) {
            size_t chunk = left < junk.size() ? static_cast<size_t>(left) : junk.size();
            size_t w = std::fwrite(junk.data(), 1, chunk, f);
            if (w != chunk) { std::fclose(f); return false; }
            left -= static_cast<uint64_t>(chunk);
        }
        if (std::fflush(f) != 0) { std::fclose(f); return false; }
        if (std::fclose(f) != 0) return false;
        return true;
    }

    bool reopen() { return open(dir); }

private:
    static const Entry* findSSTWinner(const SSTable& t, const std::string& key, uint64_t readSeq) {
        const auto& e = t.entries;
        auto it = std::lower_bound(e.begin(), e.end(), key,
            [](const Entry& x, const std::string& k) { return x.key < k; });
        if (it == e.end() || it->key != key) return nullptr;
        // Within a key group seq is descending: first version <= readSeq wins.
        for (; it != e.end() && it->key == key; ++it) {
            if (it->seq <= readSeq) return &*it;
        }
        return nullptr;
    }

    void appendWal(uint64_t s, uint8_t op, const std::string& key, const std::string& val) {
        uint8_t hdr[WAL_HDR];
        wr64(hdr, s);
        hdr[8] = op;
        wr32(hdr + 9, static_cast<uint32_t>(key.size()));
        wr32(hdr + 13, static_cast<uint32_t>(val.size()));

        uint32_t c = 0xFFFFFFFFu;
        c = crcUpdate(c, hdr, sizeof(hdr));
        if (!key.empty()) c = crcUpdate(c, reinterpret_cast<const uint8_t*>(key.data()), key.size());
        if (!val.empty()) c = crcUpdate(c, reinterpret_cast<const uint8_t*>(val.data()), val.size());
        uint32_t crc = crcFinish(c);
        uint8_t cb[4];
        wr32(cb, crc);

        std::fwrite(hdr, 1, sizeof(hdr), wal);
        if (!key.empty()) std::fwrite(key.data(), 1, key.size(), wal);
        if (!val.empty()) std::fwrite(val.data(), 1, val.size(), wal);
        std::fwrite(cb, 1, sizeof(cb), wal);
        // Records sit in the stdio buffer; ordering before an external tail
        // append is guaranteed by corruptWalTail()/flush()/close() flushing.
    }

    void applyVersion(const std::string& key, uint64_t s, uint8_t op, std::string val) {
        auto& vs = mem[key];
        for (const Version& v : vs)
            if (v.seq == s) return; // idempotent replay
        vs.push_back(Version{s, op, std::move(val)});
    }

    bool recoverWal(const std::string& path) {
        FILE* f = std::fopen(path.c_str(), "rb");
        if (f == nullptr) {
            if (errno == ENOENT) return true; // no WAL yet
            return false;
        }
        struct stat st;
        if (::fstat(fileno(f), &st) != 0) { std::fclose(f); return false; }
        size_t sz = static_cast<size_t>(st.st_size);
        std::vector<uint8_t> buf(sz);
        size_t off = 0;
        while (off < sz) {
            size_t r = std::fread(buf.data() + off, 1, sz - off, f);
            if (r == 0) break;
            off += r;
        }
        std::fclose(f);

        size_t pos = 0;
        bool torn = false;
        while (pos < off) {
            if (off - pos < WAL_HDR) { torn = true; break; }
            const uint8_t* h = buf.data() + pos;
            uint64_t rs = rd64(h);
            uint8_t op = h[8];
            uint32_t kl = rd32(h + 9);
            uint32_t vl = rd32(h + 13);
            if (op != OP_PUT && op != OP_DEL) { torn = true; break; }
            if (kl > MAX_KV_LEN || vl > MAX_KV_LEN) { torn = true; break; }
            size_t body = WAL_HDR + static_cast<size_t>(kl) + vl;
            if (off - pos < body + 4) { torn = true; break; }
            uint32_t storedCrc = rd32(buf.data() + pos + body);
            uint32_t calcCrc = crc32Buf(buf.data() + pos, body);
            if (storedCrc != calcCrc) { torn = true; break; }

            std::string key(reinterpret_cast<const char*>(buf.data() + pos + WAL_HDR), kl);
            std::string val;
            if (vl > 0)
                val.assign(reinterpret_cast<const char*>(buf.data() + pos + WAL_HDR + kl), vl);
            applyVersion(key, rs, op, std::move(val));
            seq = std::max(seq, rs);
            pos += body + 4;
        }

        if (torn) {
            // Drop the torn tail (and everything after the first bad record).
            if (::truncate(path.c_str(), static_cast<off_t>(pos)) != 0) return false;
        }
        return true;
    }

    std::string manifestText() const {
        std::vector<const SSTable*> ordered;
        ordered.reserve(ssts.size());
        for (const auto& t : ssts) ordered.push_back(t.get());
        std::sort(ordered.begin(), ordered.end(),
            [](const SSTable* a, const SSTable* b) { return a->id < b->id; });
        std::string m;
        m += "walengine-manifest-v1\n";
        m += "max_seq " + std::to_string(seq) + "\n";
        for (const SSTable* t : ordered) {
            m += "sst " + std::to_string(t->id) + " level " + std::to_string(t->level) + "\n";
        }
        return m;
    }

    bool writeManifest() {
        return writeFileAtomic(dir + "/manifest.txt", manifestText());
    }

    static void parseManifest(const std::string& text, std::vector<std::pair<uint64_t, int>>& listed) {
        std::istringstream ss(text);
        std::string line;
        while (std::getline(ss, line)) {
            std::istringstream ls(line);
            std::string tag;
            ls >> tag;
            if (tag == "sst") {
                uint64_t id = 0;
                std::string levelTag;
                int lvl = -1;
                ls >> id >> levelTag >> lvl;
                if (levelTag == "level" && (lvl == 0 || lvl == 1 || lvl == 2))
                    listed.emplace_back(id, lvl);
            }
            // "max_seq" is informational; sequence is recomputed from data.
        }
    }
};

// ---------------------------------------------------------------- script CLI

struct Command {
    std::string op;
    std::vector<std::string> args;
};

std::vector<std::string> tokenize(const std::string& line) {
    std::vector<std::string> toks;
    size_t i = 0;
    while (i < line.size()) {
        while (i < line.size() && std::isspace(static_cast<unsigned char>(line[i]))) ++i;
        if (i >= line.size()) break;
        size_t j = i;
        while (j < line.size() && !std::isspace(static_cast<unsigned char>(line[j]))) ++j;
        toks.push_back(line.substr(i, j - i));
        i = j;
    }
    return toks;
}

bool parseUInt64(const std::string& s, uint64_t& out) {
    if (s.empty()) return false;
    for (char ch : s)
        if (ch < '0' || ch > '9') return false;
    errno = 0;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str(), &end, 10);
    if (errno == ERANGE || end != s.c_str() + s.size()) return false;
    out = static_cast<uint64_t>(v);
    return true;
}

bool parseSnapId(const std::string& s, int& out) {
    uint64_t v = 0;
    if (!parseUInt64(s, v) || v < 1 || v > static_cast<uint64_t>(INT_MAX)) return false;
    out = static_cast<int>(v);
    return true;
}

bool readScriptLines(const std::string& path, std::vector<std::string>& lines) {
    FILE* f = std::fopen(path.c_str(), "rb");
    if (f == nullptr) return false;
    std::string content;
    char buf[4096];
    size_t r;
    while ((r = std::fread(buf, 1, sizeof(buf), f)) > 0) content.append(buf, r);
    std::fclose(f);

    size_t i = 0;
    while (i < content.size()) {
        size_t j = content.find('\n', i);
        std::string line;
        if (j == std::string::npos) {
            line = content.substr(i);
            i = content.size();
        } else {
            line = content.substr(i, j - i);
            i = j + 1;
        }
        if (!line.empty() && line.back() == '\r') line.pop_back();
        lines.push_back(line);
    }
    return true;
}

void printGetJson(const std::string& opName, const std::string& idField, int id,
                  const std::string& key, const GetResult& r) {
    std::cout << "{\"op\":\"" << opName << "\"";
    if (!idField.empty())
        std::cout << ",\"" << idField << "\":" << id;
    std::cout << ",\"key\":\"" << jsonEscape(key) << "\""
              << ",\"found\":" << (r.found ? "true" : "false")
              << ",\"value\":\"" << jsonEscape(r.value) << "\"}\n";
}

void printScanJson(const std::string& opName, const std::string& idField, int id,
                   const std::vector<std::pair<std::string, std::string>>& rows) {
    std::cout << "{\"op\":\"" << opName << "\"";
    if (!idField.empty())
        std::cout << ",\"" << idField << "\":" << id;
    std::cout << ",\"count\":" << rows.size() << ",\"items\":[";
    for (size_t i = 0; i < rows.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << "[\"" << jsonEscape(rows[i].first) << "\",\""
                  << jsonEscape(rows[i].second) << "\"]";
    }
    std::cout << "]}\n";
}

bool executeCommand(Engine& e, const Command& c) {
    const std::string& op = c.op;
    const std::vector<std::string>& a = c.args;

    if (op == "PUT") {
        if (a.size() != 2) return false;
        e.put(a[0], a[1]);
        return true;
    }
    if (op == "DEL") {
        if (a.size() != 1) return false;
        e.del(a[0]);
        return true;
    }
    if (op == "GET") {
        if (a.size() != 1) return false;
        GetResult r = e.getAtSeq(a[0], e.currentSeq());
        printGetJson("get", "", 0, a[0], r);
        return true;
    }
    if (op == "SCAN") {
        if (a.size() != 2) return false;
        auto rows = e.scanAtSeq(a[0], a[1], e.currentSeq());
        printScanJson("scan", "", 0, rows);
        return true;
    }
    if (op == "SNAPSHOT") {
        if (a.size() != 1) return false;
        int id = 0;
        if (!parseSnapId(a[0], id)) return false;
        uint64_t s = 0;
        if (!e.createSnapshot(id, s)) return false; // duplicate active id
        std::cout << "{\"op\":\"snapshot\",\"id\":" << id << ",\"seq\":" << s << "}\n";
        return true;
    }
    if (op == "RELEASE_SNAP") {
        if (a.size() != 1) return false;
        int id = 0;
        if (!parseSnapId(a[0], id)) return false;
        if (!e.releaseSnapshot(id)) return false; // unknown snapshot
        return true;
    }
    if (op == "GET_AT") {
        if (a.size() != 2) return false;
        int id = 0;
        if (!parseSnapId(a[0], id)) return false;
        uint64_t rs = 0;
        if (!e.snapshotSeq(id, rs)) return false;
        GetResult r = e.getAtSeq(a[1], rs);
        printGetJson("get_at", "id", id, a[1], r);
        return true;
    }
    if (op == "SCAN_AT") {
        if (a.size() != 3) return false;
        int id = 0;
        if (!parseSnapId(a[0], id)) return false;
        uint64_t rs = 0;
        if (!e.snapshotSeq(id, rs)) return false;
        auto rows = e.scanAtSeq(a[1], a[2], rs);
        printScanJson("scan_at", "id", id, rows);
        return true;
    }
    if (op == "FLUSH") {
        if (!a.empty()) return false;
        return e.flush();
    }
    if (op == "COMPACT") {
        if (a.size() != 1) return false;
        uint64_t lvl = 0;
        if (!parseUInt64(a[0], lvl) || (lvl != 0 && lvl != 1)) return false;
        return e.compact(static_cast<int>(lvl));
    }
    if (op == "CORRUPT_WAL_TAIL") {
        if (a.size() != 1) return false;
        uint64_t n = 0;
        if (!parseUInt64(a[0], n)) return false;
        return e.corruptWalTail(n);
    }
    if (op == "REOPEN") {
        if (!a.empty()) return false;
        return e.reopen();
    }
    if (op == "STATS") {
        if (!a.empty()) return false;
        Stats st = e.stats();
        std::cout << "{\"op\":\"stats\",\"seq\":" << st.seq
                  << ",\"l0\":" << st.l0 << ",\"l1\":" << st.l1
                  << ",\"l2\":" << st.l2 << ",\"mem_entries\":" << st.memEntries
                  << ",\"live_keys\":" << st.liveKeys << "}\n";
        return true;
    }
    return false; // unknown instruction
}

int runScript(const std::string& dbDir, const std::string& scriptPath) {
    std::vector<std::string> lines;
    if (!readScriptLines(scriptPath, lines)) return printInvalid();

    std::vector<Command> cmds;
    bool hasCommand = false;
    for (const std::string& line : lines) {
        std::vector<std::string> toks = tokenize(line);
        if (toks.empty()) continue;
        if (!toks[0].empty() && toks[0][0] == '#') continue; // comment line
        hasCommand = true;
        Command c;
        c.op = toks[0];
        c.args.assign(toks.begin() + 1, toks.end());
        cmds.push_back(std::move(c));
    }
    if (!hasCommand) return printInvalid(); // empty / comments-only script

    Engine eng;
    if (!eng.open(dbDir)) return printInvalid();

    for (const Command& c : cmds) {
        if (!executeCommand(eng, c)) return printInvalid();
    }
    std::cout.flush();
    return 0;
}

// -------------------------------------------------------------------- bench

uint64_t steadyNowNs() {
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count());
}

int runBench() {
    const uint64_t t0 = steadyNowNs();

    const char* tmpEnv = std::getenv("TMPDIR");
    std::vector<std::string> bases;
    if (tmpEnv != nullptr && *tmpEnv != '\0') bases.emplace_back(tmpEnv);
    bases.emplace_back("/tmp");
    bases.emplace_back(".");
    std::string root;
    for (const std::string& base : bases) {
        std::string tmpl = base + (base.empty() || base.back() == '/' ? "" : "/") +
                           "walengine-bench-XXXXXX";
        std::vector<char> tbuf(tmpl.begin(), tmpl.end());
        tbuf.push_back('\0');
        if (::mkdtemp(tbuf.data()) != nullptr) {
            root.assign(tbuf.data()); // mkdtemp filled the template in place
            break;
        }
    }
    if (root.empty()) {
        std::cout << "{\"ok\":false,\"ops\":0,\"recovery_ok\":false,\"no_resurrection\":false,\"seconds\":0.0}\n";
        return 1;
    }
    std::string dbDir = root + "/db";

    Engine eng;
    if (!eng.open(dbDir)) {
        removeDirRecursive(root);
        std::cout << "{\"ok\":false,\"ops\":0,\"recovery_ok\":false,\"no_resurrection\":false,\"seconds\":0.0}\n";
        return 1;
    }

    constexpr int OPS = 100000;
    constexpr int ROUNDS = 10;
    constexpr int PHASE_A = 9900; // flushed + compacted per round
    constexpr int PHASE_B = 100; // left unflushed to exercise WAL replay + torn tail
    constexpr int KEY_SPACE = 128;

    std::unordered_map<std::string, std::string> model;
    model.reserve(KEY_SPACE * 2 + 16);
    std::unordered_set<std::string> ever;
    ever.reserve(KEY_SPACE * 2 + 16);

    // Deterministic splitmix64 PRNG -> reproducible workload and checksum.
    uint64_t rng = 0x123456789abcdef0ULL;
    auto nextRnd = [&rng]() -> uint64_t {
        uint64_t z = (rng += 0x9e3779b97f4a7c15ULL);
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return z ^ (z >> 31);
    };

    auto crossCheck = [&](bool& ok) {
        for (const std::string& k : ever) {
            GetResult g = eng.getAtSeq(k, eng.currentSeq());
            auto it = model.find(k);
            if (it == model.end()) {
                if (g.found) ok = false; // deleted key resurrected
            } else {
                if (!g.found || g.value != it->second) ok = false;
            }
        }
        std::string fullEnd(1, static_cast<char>(0xFF));
        auto rows = eng.scanAtSeq(std::string(), fullEnd, eng.currentSeq());
        std::vector<std::pair<std::string, std::string>> expected(model.begin(), model.end());
        std::sort(expected.begin(), expected.end());
        if (rows.size() != expected.size() || rows != expected) ok = false;
    };

    bool recoveryOk = true;
    bool consistencyOk = true;

    for (int round = 0; round < ROUNDS; ++round) {
        for (int phase = 0; phase < 2; ++phase) {
            int n = (phase == 0) ? PHASE_A : PHASE_B;
            for (int i = 0; i < n; ++i) {
                bool isPut = (nextRnd() % 100) < 58;
                int ki = static_cast<int>(nextRnd() % KEY_SPACE);
                std::string k = "k" + std::to_string(ki);
                ever.insert(k);
                if (isPut) {
                    std::string v = "v" + std::to_string(nextRnd() % 1000000000ULL);
                    eng.put(k, v);
                    model[k] = v;
                } else {
                    eng.del(k);
                    model.erase(k);
                }
            }
            if (phase == 0) {
                if (!eng.flush() || !eng.compact(0) || !eng.compact(1)) {
                    recoveryOk = false;
                    consistencyOk = false;
                }
            }
        }

        // Two simulated power-loss torn-tail events with crash recovery.
        if (round == 3 || round == 8) {
            uint64_t junkBytes = (round == 3) ? 13ULL : 29ULL;
            if (!eng.corruptWalTail(junkBytes) || !eng.reopen()) {
                recoveryOk = false;
                consistencyOk = false;
            } else {
                bool ok = true;
                crossCheck(ok);
                if (!ok) { recoveryOk = false; consistencyOk = false; }
            }
        }
    }

    // Final consolidation of the last unflushed phase.
    if (!eng.flush() || !eng.compact(0) || !eng.compact(1))
        consistencyOk = false;

    bool finalOk = true;
    crossCheck(finalOk);
    if (!finalOk) consistencyOk = false;

    // Deterministic checksum of the final independently-modeled state.
    std::vector<std::pair<std::string, std::string>> finalModel(model.begin(), model.end());
    std::sort(finalModel.begin(), finalModel.end());
    uint64_t hash = 1469598103934665603ULL; // FNV-1a 64
    auto feed = [&hash](const char* p, size_t n) {
        for (size_t i = 0; i < n; ++i) {
            hash ^= static_cast<uint8_t>(p[i]);
            hash *= 1099511628211ULL;
        }
    };
    for (const auto& kv : finalModel) {
        feed(kv.first.data(), kv.first.size());
        feed("=", 1);
        feed(kv.second.data(), kv.second.size());
        feed("\n", 1);
    }
    char checksum[32];
    std::snprintf(checksum, sizeof(checksum), "%016llx", static_cast<unsigned long long>(hash));

    const uint64_t t1 = steadyNowNs();
    double seconds = static_cast<double>(t1 - t0) / 1e9;

    struct rusage ru;
    std::memset(&ru, 0, sizeof(ru));
    long peakRss = 0;
    if (::getrusage(RUSAGE_SELF, &ru) == 0) {
#if defined(__APPLE__)
        peakRss = ru.ru_maxrss; // macOS reports bytes
#else
        peakRss = ru.ru_maxrss * 1024L; // Linux reports KiB
#endif
    }

    long liveKeys = static_cast<long>(model.size());
    bool allOk = recoveryOk && consistencyOk;

    eng.close();
    removeDirRecursive(root);

    std::cout << "{\"ok\":" << (allOk ? "true" : "false")
              << ",\"ops\":" << OPS
              << ",\"live_keys\":" << liveKeys
              << ",\"recovery_ok\":" << (recoveryOk ? "true" : "false")
              << ",\"no_resurrection\":" << (consistencyOk ? "true" : "false")
              << ",\"checksum\":\"" << checksum << "\""
              << ",\"seconds\":" << std::fixed << std::setprecision(6) << seconds
              << ",\"peak_rss_bytes\":" << peakRss << "}\n";
    std::cout.flush();
    return allOk ? 0 : 1;
}

} // namespace

int main(int argc, char** argv) {
    if (argc >= 2 && std::string(argv[1]) == "bench") return runBench();
    if (argc == 4 && std::string(argv[1]) == "run")
        return runScript(argv[2], argv[3]);
    return printInvalid();
}
