// rangedel — multi-version ordered segment with fragmented range tombstones,
// MVCC snapshot isolation, forward/reverse scanning, and snapshot-safe compaction.

#include <algorithm>
#include <chrono>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <unordered_map>
#include <vector>

namespace {

constexpr uint8_t OP_PUT = 1;
constexpr uint8_t OP_DEL = 2;

struct PointVer {
    uint64_t seq = 0;
    uint8_t op = OP_PUT;
    std::string val;
};

struct RangeTomb {
    std::string start;
    std::string end; // half-open [start, end)
    uint64_t seq = 0;
};

struct FragRange {
    std::string start;
    std::string end;
    std::vector<uint64_t> seqs; // descending order of covering tombstone seqs
};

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
            default:
                if (ch < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(ch));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(ch));
                }
        }
    }
    return out;
}

uint64_t fnv1a64(const std::string& s) {
    uint64_t h = 14695981039346656037ULL;
    for (unsigned char c : s) {
        h ^= static_cast<uint64_t>(c);
        h *= 1099511628211ULL;
    }
    return h;
}

std::string hex64(uint64_t v) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx", static_cast<unsigned long long>(v));
    return std::string(buf);
}

class RangeDelEngine {
public:
    uint64_t seq = 0;
    std::map<std::string, std::vector<PointVer>> points; // per key: seq ascending
    std::vector<RangeTomb> raw_tombs;
    std::vector<FragRange> frags;
    bool frags_dirty = false;
    std::map<int, uint64_t> snaps;

    uint64_t put(const std::string& k, const std::string& v) {
        ++seq;
        points[k].push_back(PointVer{seq, OP_PUT, v});
        return seq;
    }

    uint64_t del(const std::string& k) {
        ++seq;
        points[k].push_back(PointVer{seq, OP_DEL, ""});
        return seq;
    }

    bool rangeDel(const std::string& start, const std::string& end) {
        if (start >= end) return false;
        ++seq;
        raw_tombs.push_back(RangeTomb{start, end, seq});
        frags_dirty = true;
        return true;
    }

    bool createSnapshot(int id, uint64_t& out_seq) {
        if (id < 1 || snaps.count(id)) return false;
        snaps[id] = seq;
        out_seq = seq;
        return true;
    }

    bool releaseSnapshot(int id) {
        return snaps.erase(id) > 0;
    }

    bool getSnapSeq(int id, uint64_t& out_seq) const {
        auto it = snaps.find(id);
        if (it == snaps.end()) return false;
        out_seq = it->second;
        return true;
    }

    void ensureFragments() const {
        if (!frags_dirty) return;
        const_cast<RangeDelEngine*>(this)->rebuildFragments();
    }

    void rebuildFragments() {
        frags.clear();
        frags_dirty = false;
        if (raw_tombs.empty()) return;

        // Collect all unique boundary points and split into disjoint atomic intervals.
        std::vector<std::string> bounds;
        bounds.reserve(raw_tombs.size() * 2);
        for (const auto& t : raw_tombs) {
            bounds.push_back(t.start);
            bounds.push_back(t.end);
        }
        std::sort(bounds.begin(), bounds.end());
        bounds.erase(std::unique(bounds.begin(), bounds.end()), bounds.end());
        if (bounds.size() < 2) return;

        // Sweep line events: +seq at start, -seq at end
        struct Ev {
            size_t bidx;
            uint64_t seq;
            bool add;
        };
        std::vector<Ev> evs;
        evs.reserve(raw_tombs.size() * 2);
        for (const auto& t : raw_tombs) {
            size_t si = static_cast<size_t>(std::lower_bound(bounds.begin(), bounds.end(), t.start) - bounds.begin());
            size_t ei = static_cast<size_t>(std::lower_bound(bounds.begin(), bounds.end(), t.end) - bounds.begin());
            evs.push_back(Ev{si, t.seq, true});
            evs.push_back(Ev{ei, t.seq, false});
        }
        std::sort(evs.begin(), evs.end(), [](const Ev& a, const Ev& b) {
            return a.bidx < b.bidx;
        });

        std::set<uint64_t> active;
        size_t epos = 0;
        for (size_t i = 0; i + 1 < bounds.size(); ++i) {
            while (epos < evs.size() && evs[epos].bidx == i) {
                if (evs[epos].add) active.insert(evs[epos].seq);
                else active.erase(evs[epos].seq);
                ++epos;
            }
            if (!active.empty()) {
                FragRange fr;
                fr.start = bounds[i];
                fr.end = bounds[i + 1];
                fr.seqs.reserve(active.size());
                // Keep ALL covering tombstone seqs in strictly descending order so that
                // historical snapshot reads can find the max tomb seq <= read_seq.
                fr.seqs.assign(active.rbegin(), active.rend());
                // Coalesce adjacent fragments with identical seq sets
                if (!frags.empty() && frags.back().end == fr.start && frags.back().seqs == fr.seqs) {
                    frags.back().end = fr.end;
                } else {
                    frags.push_back(std::move(fr));
                }
            }
        }
    }

    uint64_t maxTombSeqAt(const std::string& key, uint64_t read_seq) const {
        ensureFragments();
        if (frags.empty()) return 0;
        // Find rightmost fragment with fr.start <= key
        auto it = std::upper_bound(frags.begin(), frags.end(), key,
            [](const std::string& k, const FragRange& f) { return k < f.start; });
        if (it == frags.begin()) return 0;
        --it;
        // Half-open interval [start, end): a key exactly at `end` is NOT covered.
        if (!(it->start <= key && key < it->end)) return 0;
        for (uint64_t ts : it->seqs) {
            if (ts <= read_seq) return ts;
        }
        return 0;
    }

    bool getAt(const std::string& key, uint64_t read_seq, std::string& out_val) const {
        auto it = points.find(key);
        if (it == points.end()) return false;
        const auto& vs = it->second;
        const PointVer* latest = nullptr;
        for (auto rit = vs.rbegin(); rit != vs.rend(); ++rit) {
            if (rit->seq <= read_seq) {
                latest = &*rit;
                break;
            }
        }
        if (latest == nullptr || latest->op == OP_DEL) return false;
        uint64_t tomb_seq = maxTombSeqAt(key, read_seq);
        // A tombstone only shadows point versions with a strictly smaller seq;
        // writes newer than the tombstone must remain visible.
        if (latest->seq < tomb_seq) return false;
        out_val = latest->val;
        return true;
    }

    std::vector<std::pair<std::string, std::string>> scanAt(
        const std::string& start, const std::string& end, uint64_t read_seq, bool reverse) const {
        ensureFragments();
        std::vector<std::pair<std::string, std::string>> out;
        if (start > end) return out;
        auto lo = points.lower_bound(start);
        auto hi = points.upper_bound(end);
        for (auto it = lo; it != hi; ++it) {
            const auto& vs = it->second;
            const PointVer* latest = nullptr;
            for (auto rit = vs.rbegin(); rit != vs.rend(); ++rit) {
                if (rit->seq <= read_seq) {
                    latest = &*rit;
                    break;
                }
            }
            if (latest == nullptr || latest->op == OP_DEL) continue;
            uint64_t tomb_seq = maxTombSeqAt(it->first, read_seq);
            if (latest->seq < tomb_seq) continue;
            out.emplace_back(it->first, latest->val);
        }
        if (reverse) {
            std::reverse(out.begin(), out.end());
        }
        return out;
    }

    void compact() {
        rebuildFragments();
        // Barriers: the current seq PLUS every active snapshot seq, so that
        // compaction preserves the view of every live snapshot exactly.
        std::vector<uint64_t> barriers;
        barriers.push_back(seq);
        for (const auto& kv : snaps) barriers.push_back(kv.second);
        std::sort(barriers.begin(), barriers.end());
        barriers.erase(std::unique(barriers.begin(), barriers.end()), barriers.end());

        // Retain only point versions that are visible (live PUT) at >= 1 barrier.
        // Because all non-live versions (covered by newer point or range tombstone at all barriers)
        // are removed, any range tombstone covering a retained older version for a newer barrier
        // MUST be kept if that retained version would otherwise resurrect at a newer barrier!
        std::map<std::string, std::vector<PointVer>> next_points;
        std::set<uint64_t> needed_tomb_seqs;

        for (auto& kv : points) {
            const std::string& key = kv.first;
            const auto& vs = kv.second;
            std::set<uint64_t> keep_seqs;

            for (uint64_t b : barriers) {
                const PointVer* latest = nullptr;
                for (auto rit = vs.rbegin(); rit != vs.rend(); ++rit) {
                    if (rit->seq <= b) { latest = &*rit; break; }
                }
                if (!latest) continue;
                uint64_t ts = maxTombSeqAt(key, b);
                if (latest->op == OP_PUT && latest->seq > ts) {
                    keep_seqs.insert(latest->seq);
                }
            }

            if (!keep_seqs.empty()) {
                // Now verify for every barrier: if a kept version <= b exists, and the true state at b
                // is NOT that kept version (it was deleted by DEL or range tombstone), keep the shadowing
                // point DEL or range tombstone!
                for (uint64_t b : barriers) {
                    uint64_t max_kept = 0;
                    for (uint64_t ks : keep_seqs) {
                        if (ks <= b && ks > max_kept) max_kept = ks;
                    }
                    if (max_kept == 0) continue;
                    const PointVer* latest = nullptr;
                    for (auto rit = vs.rbegin(); rit != vs.rend(); ++rit) {
                        if (rit->seq <= b) { latest = &*rit; break; }
                    }
                    uint64_t ts = maxTombSeqAt(key, b);
                    if (latest && latest->op == OP_DEL && latest->seq > max_kept && latest->seq > ts) {
                        keep_seqs.insert(latest->seq);
                    } else if (ts > max_kept) {
                        needed_tomb_seqs.insert(ts);
                    }
                }
                std::vector<PointVer> kept;
                for (const auto& v : vs) {
                    if (keep_seqs.count(v.seq)) kept.push_back(v);
                }
                if (!kept.empty()) next_points[key] = std::move(kept);
            }
        }

        points = std::move(next_points);

        // Retain only the tombstones that still shadow a retained version at some
        // barrier (current view or an active snapshot); drop all the dead ones.
        std::vector<RangeTomb> kept_tombs;
        kept_tombs.reserve(raw_tombs.size());
        for (const auto& t : raw_tombs) {
            if (needed_tomb_seqs.count(t.seq)) kept_tombs.push_back(t);
        }
        raw_tombs = std::move(kept_tombs);
        rebuildFragments();
    }

    size_t countPointVersions() const {
        size_t total = 0;
        for (const auto& kv : points) total += kv.second.size();
        return total;
    }

    size_t countLiveKeys() const {
        ensureFragments();
        size_t cnt = 0;
        for (const auto& kv : points) {
            const auto& vs = kv.second;
            if (vs.empty()) continue;
            const PointVer& latest = vs.back();
            if (latest.op != OP_PUT) continue;
            if (maxTombSeqAt(kv.first, seq) > latest.seq) continue;
            ++cnt;
        }
        return cnt;
    }
};

int printInvalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
}

std::vector<std::string> tokenize(const std::string& line) {
    std::vector<std::string> toks;
    std::istringstream iss(line);
    std::string w;
    while (iss >> w) toks.push_back(w);
    return toks;
}

bool parseSnapId(const std::string& s, int& out) {
    if (s.empty()) return false;
    for (char c : s) if (c < '0' || c > '9') return false;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str(), &end, 10);
    if (end != s.c_str() + s.size() || v < 1 || v > static_cast<unsigned long long>(INT_MAX)) return false;
    out = static_cast<int>(v);
    return true;
}

void printGet(const std::string& op, int snap_id, const std::string& key, bool found, const std::string& val) {
    std::cout << "{\"op\":\"" << op << "\"";
    if (snap_id > 0) std::cout << ",\"id\":" << snap_id;
    std::cout << ",\"key\":\"" << jsonEscape(key) << "\",\"found\":" << (found ? "true" : "false")
              << ",\"value\":\"" << jsonEscape(found ? val : "") << "\"}\n";
}

void printScan(const std::string& op, int snap_id, const std::vector<std::pair<std::string, std::string>>& items) {
    std::cout << "{\"op\":\"" << op << "\"";
    if (snap_id > 0) std::cout << ",\"id\":" << snap_id;
    std::cout << ",\"count\":" << items.size() << ",\"items\":[";
    for (size_t i = 0; i < items.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << "[\"" << jsonEscape(items[i].first) << "\",\"" << jsonEscape(items[i].second) << "\"]";
    }
    std::cout << "]}\n";
}

int runScript(const std::string& path) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) return printInvalid();

    std::vector<std::vector<std::string>> cmds;
    std::string line;
    while (std::getline(ifs, line)) {
        auto toks = tokenize(line);
        if (toks.empty() || toks[0][0] == '#') continue;
        cmds.push_back(std::move(toks));
    }
    if (cmds.empty()) return printInvalid();

    RangeDelEngine eng;
    for (const auto& t : cmds) {
        const std::string& op = t[0];
        if (op == "PUT") {
            if (t.size() != 3) return printInvalid();
            eng.put(t[1], t[2]);
        } else if (op == "DEL") {
            if (t.size() != 2) return printInvalid();
            eng.del(t[1]);
        } else if (op == "RANGE_DEL") {
            if (t.size() != 3 || !eng.rangeDel(t[1], t[2])) return printInvalid();
        } else if (op == "SNAPSHOT") {
            int id = 0;
            uint64_t s = 0;
            if (t.size() != 2 || !parseSnapId(t[1], id) || !eng.createSnapshot(id, s)) return printInvalid();
            std::cout << "{\"op\":\"snapshot\",\"id\":" << id << ",\"seq\":" << s << "}\n";
        } else if (op == "RELEASE_SNAP") {
            int id = 0;
            if (t.size() != 2 || !parseSnapId(t[1], id) || !eng.releaseSnapshot(id)) return printInvalid();
        } else if (op == "GET") {
            if (t.size() != 2) return printInvalid();
            std::string val;
            bool f = eng.getAt(t[1], eng.seq, val);
            printGet("get", 0, t[1], f, val);
        } else if (op == "GET_AT") {
            int id = 0;
            uint64_t rs = 0;
            if (t.size() != 3 || !parseSnapId(t[1], id) || !eng.getSnapSeq(id, rs)) return printInvalid();
            std::string val;
            bool f = eng.getAt(t[2], rs, val);
            printGet("get_at", id, t[2], f, val);
        } else if (op == "SCAN" || op == "REV_SCAN") {
            if (t.size() != 3 || t[1] > t[2]) return printInvalid();
            bool rev = (op == "REV_SCAN");
            auto items = eng.scanAt(t[1], t[2], eng.seq, rev);
            printScan(rev ? "rev_scan" : "scan", 0, items);
        } else if (op == "SCAN_AT" || op == "REV_SCAN_AT") {
            int id = 0;
            uint64_t rs = 0;
            if (t.size() != 4 || !parseSnapId(t[1], id) || !eng.getSnapSeq(id, rs) || t[2] > t[3]) return printInvalid();
            bool rev = (op == "REV_SCAN_AT");
            auto items = eng.scanAt(t[2], t[3], rs, rev);
            printScan(rev ? "rev_scan_at" : "scan_at", id, items);
        } else if (op == "COMPACT") {
            if (t.size() != 1) return printInvalid();
            eng.compact();
        } else if (op == "STATS") {
            if (t.size() != 1) return printInvalid();
            eng.ensureFragments();
            std::cout << "{\"op\":\"stats\",\"seq\":" << eng.seq
                      << ",\"live_keys\":" << eng.countLiveKeys()
                      << ",\"point_versions\":" << eng.countPointVersions()
                      << ",\"range_tombstones\":" << eng.raw_tombs.size()
                      << ",\"fragments\":" << eng.frags.size() << "}\n";
        } else {
            return printInvalid();
        }
    }
    return 0;
}

int runBench() {
    auto t0 = std::chrono::steady_clock::now();
    constexpr int OPS = 100000;
    constexpr int KEYS = 512;

    RangeDelEngine eng;
    std::map<std::string, std::string> oracle;
    std::map<int, std::map<std::string, std::string>> snap_oracles;
    int next_snap = 1;

    uint64_t rng = 0x9e3779b97f4a7c15ULL;
    auto rnd = [&rng]() -> uint64_t {
        uint64_t z = (rng += 0x9e3779b97f4a7c15ULL);
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return z ^ (z >> 31);
    };

    auto fmtKey = [](int idx) -> std::string {
        char b[16];
        std::snprintf(b, sizeof(b), "k%04d", idx);
        return std::string(b);
    };

    bool inv_ok = true;
    for (int i = 0; i < OPS; ++i) {
        uint64_t r = rnd();
        int op_sel = static_cast<int>(r % 100);
        if (op_sel < 78) {
            std::string k = fmtKey(static_cast<int>((r >> 8) % KEYS));
            std::string v = "v" + std::to_string((r >> 20) % 1000000ULL);
            eng.put(k, v);
            oracle[k] = v;
        } else if (op_sel < 92) {
            std::string k = fmtKey(static_cast<int>((r >> 8) % KEYS));
            eng.del(k);
            oracle.erase(k);
        } else {
            int a = static_cast<int>((r >> 8) % (KEYS - 1));
            int span = 1 + static_cast<int>((r >> 20) % 32);
            int b = std::min(KEYS, a + span);
            std::string sk = fmtKey(a);
            std::string ek = fmtKey(b);
            eng.rangeDel(sk, ek);
            auto it = oracle.lower_bound(sk);
            while (it != oracle.end() && it->first < ek) {
                it = oracle.erase(it);
            }
        }

        if (i == 25000 || i == 60000) {
            uint64_t ss = 0;
            eng.createSnapshot(next_snap, ss);
            snap_oracles[next_snap] = oracle;
            ++next_snap;
        }
        if (i == 40000 || i == 80000) {
            eng.compact();
            for (const auto& sp : snap_oracles) {
                uint64_t rs = 0;
                if (!eng.getSnapSeq(sp.first, rs)) { inv_ok = false; break; }
                auto got = eng.scanAt("k0000", "k9999", rs, false);
                std::vector<std::pair<std::string, std::string>> want(sp.second.begin(), sp.second.end());
                if (got != want) inv_ok = false;
            }
        }
    }

    // Verify all snapshots, release them, final compact & verify forward + reverse scan
    for (const auto& sp : snap_oracles) {
        uint64_t rs = 0;
        if (!eng.getSnapSeq(sp.first, rs)) inv_ok = false;
        auto got_rev = eng.scanAt("k0000", "k9999", rs, true);
        std::vector<std::pair<std::string, std::string>> want_rev(sp.second.rbegin(), sp.second.rend());
        if (got_rev != want_rev) inv_ok = false;
        eng.releaseSnapshot(sp.first);
    }
    eng.compact();
    // After releasing all snapshots and compacting, range tombstones must be fully reclaimed!
    if (!eng.raw_tombs.empty()) inv_ok = false;

    auto final_fwd = eng.scanAt("k0000", "k9999", eng.seq, false);
    auto final_rev = eng.scanAt("k0000", "k9999", eng.seq, true);
    std::vector<std::pair<std::string, std::string>> want_fwd(oracle.begin(), oracle.end());
    std::vector<std::pair<std::string, std::string>> want_rev(oracle.rbegin(), oracle.rend());
    if (final_fwd != want_fwd || final_rev != want_rev) inv_ok = false;

    std::ostringstream oss;
    for (const auto& kv : final_fwd) oss << kv.first << "=" << kv.second << "\n";
    std::string chk = hex64(fnv1a64(oss.str()));

    auto t1 = std::chrono::steady_clock::now();
    double sec = std::chrono::duration<double>(t1 - t0).count();
    struct rusage ru {};
    long rss = 0;
    if (::getrusage(RUSAGE_SELF, &ru) == 0) {
#if defined(__APPLE__)
        rss = ru.ru_maxrss;
#else
        rss = ru.ru_maxrss * 1024L;
#endif
    }
    bool ok = inv_ok && sec <= 0.45;
    std::cout << "{\"op\":\"bench\",\"ok\":" << (ok ? "true" : "false")
              << ",\"ops\":" << OPS
              << ",\"live_keys\":" << final_fwd.size()
              << ",\"invariants_ok\":" << (inv_ok ? "true" : "false")
              << ",\"checksum\":\"" << chk << "\""
              << ",\"seconds\":" << std::fixed << std::setprecision(6) << sec
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return ok ? 0 : 1;
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return runBench();
    if (argc == 3 && std::string(argv[1]) == "run") return runScript(argv[2]);
    return printInvalid();
}
