#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <list>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>
#include <sys/resource.h>

namespace {

constexpr int kFreqMax = 3;

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

uint64_t peak_rss_bytes() {
#if defined(__APPLE__)
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0) return static_cast<uint64_t>(ru.ru_maxrss);
#else
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0) return static_cast<uint64_t>(ru.ru_maxrss) * 1024ULL;
#endif
    return 0;
}

struct Entry {
    std::string key;
    std::string val;
    uint64_t size = 0;
    int pin_count = 0;
    int freq = 0;  // 0..3 saturated 2-bit clock counter
    int queue = 0; // 0 = Small FIFO, 1 = Main clock queue
};

using EntryList = std::list<Entry>;
using EntryIt = EntryList::iterator;

struct Pos {
    int queue = 0;
    EntryIt it;
};

using IdxMap = std::unordered_map<std::string, Pos>;
using IdxIt = IdxMap::iterator;

// Byte-bounded S3-FIFO: Small admission FIFO, Main 2-bit clock, Ghost keys.
// Every eviction path skips pin_count > 0 entries; capacity enforcement is
// byte exact and admission is atomic with respect to oversized updates.
class S3FifoCache {
public:
    explicit S3FifoCache(uint64_t cap = 1024) : cap_bytes_(std::max<uint64_t>(1, cap)) {
        small_cap_ = std::max<uint64_t>(1, cap_bytes_ / 10);
        ghost_cap_ = default_ghost_cap(cap_bytes_);
    }

    void init(uint64_t cap, size_t ghost_cap = 0) {
        cap_bytes_ = std::max<uint64_t>(1, cap);
        small_cap_ = std::max<uint64_t>(1, cap_bytes_ / 10);
        ghost_cap_ = (ghost_cap > 0) ? ghost_cap : default_ghost_cap(cap_bytes_);
        small_.clear();
        main_.clear();
        ghost_.clear();
        ghost_idx_.clear();
        idx_.clear();
        used_bytes_ = small_bytes_ = main_bytes_ = pinned_bytes_ = 0;
        gets_ = hits_ = evictions_ = rejected_ = promotions_ = ghost_hits_ = 0;
        pin_violations_ = cap_violations_ = 0;
    }

    uint64_t cap_bytes() const { return cap_bytes_; }
    uint64_t used_bytes() const { return used_bytes_; }
    uint64_t small_bytes() const { return small_bytes_; }
    uint64_t main_bytes() const { return main_bytes_; }
    uint64_t pinned_bytes() const { return pinned_bytes_; }
    uint64_t small_cap() const { return small_cap_; }
    size_t ghost_entries() const { return ghost_.size(); }
    size_t ghost_cap() const { return ghost_cap_; }
    size_t size() const { return idx_.size(); }
    uint64_t gets() const { return gets_; }
    uint64_t hits() const { return hits_; }
    uint64_t evictions() const { return evictions_; }
    uint64_t rejected() const { return rejected_; }
    uint64_t promotions() const { return promotions_; }
    uint64_t ghost_hits() const { return ghost_hits_; }
    uint64_t pin_violations() const { return pin_violations_; }
    uint64_t cap_violations() const { return cap_violations_; }

    bool get(const std::string& key, std::string& val_out) {
        ++gets_;
        auto it = idx_.find(key);
        if (it == idx_.end()) return false;
        Entry& e = *it->second.it;
        ++hits_;
        e.freq = std::min(kFreqMax, e.freq + 1);  // no queue position move
        val_out = e.val;
        return true;
    }

    bool put(const std::string& key, uint64_t sz, const std::string& val) {
        if (sz == 0) sz = 1;
        auto found = idx_.find(key);
        if (found != idx_.end()) {
            Entry& e = *found->second.it;
            const uint64_t old_size = e.size;
            // Atomic feasibility check: the bytes that must remain after
            // evicting every other non-pinned page. Nothing is mutated until
            // this passes, so an oversized overwrite leaves the old state intact.
            const uint64_t fixed_bytes = (e.pin_count > 0) ? pinned_bytes_ - old_size
                                                           : pinned_bytes_;
            if (!bytes_fit(fixed_bytes, sz, cap_bytes_)) {
                ++rejected_;
                return false;
            }
            used_bytes_ = used_bytes_ - old_size + sz;
            if (e.pin_count > 0) pinned_bytes_ = pinned_bytes_ - old_size + sz;
            if (e.queue == 1) main_bytes_ = main_bytes_ - old_size + sz;
            else small_bytes_ = small_bytes_ - old_size + sz;
            e.size = sz;
            e.val = val;
            e.freq = std::min(kFreqMax, e.freq + 1);
            if (!reclaim(cap_bytes_)) ++cap_violations_;
            return true;
        }

        // New key: all currently pinned bytes are irreclaimable.
        if (!bytes_fit(pinned_bytes_, sz, cap_bytes_)) {
            ++rejected_;
            return false;
        }

        const bool from_ghost = ghost_idx_.find(key) != ghost_idx_.end();
        if (from_ghost) {
            erase_ghost(key);
            ++ghost_hits_;
        }

        Entry e;
        e.key = key;
        e.val = val;
        e.size = sz;
        e.pin_count = 0;
        e.freq = 0;
        e.queue = from_ghost ? 1 : 0;
        EntryList& q = from_ghost ? main_ : small_;
        q.push_front(std::move(e));
        EntryIt ei = q.begin();
        idx_.emplace(key, Pos{from_ghost ? 1 : 0, ei});
        used_bytes_ += sz;
        if (from_ghost) main_bytes_ += sz;
        else small_bytes_ += sz;

        if (!reclaim(cap_bytes_)) ++cap_violations_;
        return true;
    }

    bool del(const std::string& key) {
        auto it = idx_.find(key);
        if (it == idx_.end()) return false;
        if (it->second.it->pin_count > 0) return false;  // pinned pages cannot be deleted
        remove_resident(it, false);
        // Release may clear leftover over-capacity from a previous shrink.
        if (used_bytes_ > cap_bytes_ && !reclaim(cap_bytes_)) ++cap_violations_;
        return true;
    }

    bool pin(const std::string& key) {
        auto it = idx_.find(key);
        if (it == idx_.end()) return false;
        Entry& e = *it->second.it;
        if (e.pin_count == 0) pinned_bytes_ += e.size;
        ++e.pin_count;  // nested reference count
        return true;
    }

    bool unpin(const std::string& key) {
        auto it = idx_.find(key);
        if (it == idx_.end()) return false;
        Entry& e = *it->second.it;
        if (e.pin_count > 0) {
            --e.pin_count;
            if (e.pin_count == 0) {
                pinned_bytes_ -= e.size;
                // Last nested release: immediately make up shrink-delayed reclaim.
                if (used_bytes_ > cap_bytes_ && !reclaim(cap_bytes_)) {
                    ++cap_violations_;
                }
            }
        }
        return true;
    }

    void resize(uint64_t new_cap) {
        cap_bytes_ = std::max<uint64_t>(1, new_cap);
        small_cap_ = std::max<uint64_t>(1, cap_bytes_ / 10);
        // Reclaim against the *current* effective limit. Terminates as soon as
        // only pinned pages remain; pinned entries are never evicted.
        if (used_bytes_ > cap_bytes_ && !reclaim(cap_bytes_)) ++cap_violations_;
    }

    std::string digest() const {
        std::vector<const Entry*> all;
        all.reserve(idx_.size());
        for (const auto& kv : idx_) all.push_back(&(*kv.second.it));
        std::sort(all.begin(), all.end(), [](const Entry* a, const Entry* b) { return a->key < b->key; });
        uint64_t h = 14695981039346656037ULL;
        for (const Entry* e : all) {
            for (unsigned char c : e->key) { h ^= c; h *= 1099511628211ULL; }
            for (unsigned char c : e->val) { h ^= c; h *= 1099511628211ULL; }
        }
        std::ostringstream oss;
        oss << std::hex << std::setfill('0') << std::setw(16) << h;
        return oss.str();
    }

private:
    static size_t default_ghost_cap(uint64_t cap) {
        return std::max<size_t>(64, static_cast<size_t>(cap / 512));
    }

    // Overflow-safe check: fixed_bytes (pinned bytes that must remain) plus
    // add_bytes (the new/updated page size) must fit within cap.
    static bool bytes_fit(uint64_t fixed_bytes, uint64_t add_bytes, uint64_t cap) {
        if (add_bytes > cap) return false;
        return fixed_bytes <= cap - add_bytes;
    }

    void erase_ghost(const std::string& key) {
        auto g = ghost_idx_.find(key);
        if (g == ghost_idx_.end()) return;
        ghost_.erase(g->second);
        ghost_idx_.erase(g);
    }

    void add_ghost(const std::string& key) {
        ghost_.push_back(key);
        auto it = std::prev(ghost_.end());
        ghost_idx_.emplace(key, it);
        if (ghost_.size() > ghost_cap_) {
            std::string oldest = ghost_.front();
            ghost_.pop_front();
            ghost_idx_.erase(oldest);
        }
    }

    void remove_resident(IdxIt mi, bool count_eviction) {
        Entry& e = *mi->second.it;
        const uint64_t sz = e.size;
        const int q = e.queue;
        used_bytes_ -= sz;
        if (e.pin_count > 0) pinned_bytes_ -= sz;
        if (q == 1) main_bytes_ -= sz;
        else small_bytes_ -= sz;
        if (q == 1) main_.erase(mi->second.it);
        else small_.erase(mi->second.it);
        idx_.erase(mi);
        if (count_eviction) ++evictions_;
    }

    // Oldest (victim-end) unpinned entry of a FIFO queue. Insertion is at the
    // front, so the oldest element is the back.
    EntryIt oldest_unpinned(EntryList& q) {
        EntryIt it = q.end();
        while (it != q.begin()) {
            --it;
            if (it->pin_count == 0) return it;
        }
        return q.end();
    }

    void promote_to_main(EntryIt it) {
        const uint64_t sz = it->size;
        small_bytes_ -= sz;
        it->queue = 1;
        main_.splice(main_.begin(), small_, it);  // node/iterator stay valid
        main_bytes_ += sz;
        auto mi = idx_.find(it->key);
        if (mi != idx_.end()) mi->second.queue = 1;
        ++promotions_;
    }

    void evict_small_to_ghost(EntryIt it) {
        std::string key = it->key;
        IdxIt mi = idx_.find(key);
        remove_resident(mi, true);
        add_ghost(key);  // only Small pages evicted with freq == 0 enter Ghost
    }

    void evict_main(EntryIt it) {
        std::string key = it->key;
        IdxIt mi = idx_.find(key);
        remove_resident(mi, true);
    }

    // One clock sweep over Main, oldest to newest. Entries with freq > 0 take
    // a second chance: decrement the saturated counter and rotate to the
    // newest end. Pinned entries are rotated past. Evicts the first unpinned
    // entry with freq == 0. Returns true when one entry was evicted.
    bool clock_evict_main() {
        const size_t n = main_.size();
        for (size_t i = 0; i < n; ++i) {
            EntryIt it = std::prev(main_.end());
            Entry& e = *it;
            if (e.pin_count > 0) {
                main_.splice(main_.begin(), main_, it);
                continue;
            }
            if (e.freq > 0) {
                e.freq = std::max(0, e.freq - 1);
                main_.splice(main_.begin(), main_, it);
                continue;
            }
            evict_main(it);
            return true;
        }
        return false;
    }

    bool has_unpinned(const EntryList& q) const {
        for (const Entry& e : q) {
            if (e.pin_count == 0) return true;
        }
        return false;
    }

    // Run the S3 victim state machine until exactly one unpinned resident page
    // is evicted (bytes freed) or no unpinned page remains. Promotions and
    // clock second-chance rotations are finite one-way state transitions; a
    // clock pass that only decremented counters is followed by another pass so
    // counter-zero victims are collected within the same reclaim.
    bool evict_one() {
        for (int spins = 0;; ++spins) {
            if (spins > 1000000) {
                // Deterministic last-resort victim selection; never pinned.
                if (EntryIt it = oldest_unpinned(small_); it != small_.end()) {
                    evict_small_to_ghost(it);
                    return true;
                }
                if (EntryIt it = oldest_unpinned(main_); it != main_.end()) {
                    evict_main(it);
                    return true;
                }
                return false;
            }

            // Small carries the admission stream and its byte target.
            if (small_bytes_ > small_cap_) {
                EntryIt it = oldest_unpinned(small_);
                if (it != small_.end()) {
                    if (it->freq == 0) {
                        evict_small_to_ghost(it);
                        return true;
                    }
                    promote_to_main(it);  // freq > 0: earned promotion
                    continue;
                }
                // Small contains only pinned pages; fall through to Main.
            }

            if (clock_evict_main()) return true;

            // Full Main clock pass gave second chances without an eviction
            // (or Main is empty / fully pinned). Give Small a direct turn.
            EntryIt it = oldest_unpinned(small_);
            if (it != small_.end()) {
                if (it->freq == 0) {
                    evict_small_to_ghost(it);
                    return true;
                }
                promote_to_main(it);
                continue;
            }

            // No unpinned Small page. If Main still has an unpinned page, the
            // clock counters were just decremented and the next pass collects
            // the freq == 0 victims. Otherwise every resident is pinned.
            if (has_unpinned(main_)) continue;
            return false;
        }
    }

    // Evict non-pinned pages until used <= limit. Returns false only when the
    // cache still exceeds limit but every remaining page is pinned.
    bool reclaim(uint64_t limit) {
        while (used_bytes_ > limit) {
            if (!evict_one()) return false;
        }
        return true;
    }

    uint64_t cap_bytes_ = 1024;
    uint64_t small_cap_ = 102;
    size_t ghost_cap_ = 64;
    EntryList small_;
    EntryList main_;
    std::list<std::string> ghost_;
    IdxMap idx_;
    std::unordered_map<std::string, std::list<std::string>::iterator> ghost_idx_;
    uint64_t used_bytes_ = 0;
    uint64_t small_bytes_ = 0;
    uint64_t main_bytes_ = 0;
    uint64_t pinned_bytes_ = 0;
    uint64_t gets_ = 0, hits_ = 0, evictions_ = 0, rejected_ = 0;
    uint64_t promotions_ = 0, ghost_hits_ = 0;
    uint64_t pin_violations_ = 0, cap_violations_ = 0;
};

void emit_stats_json(const S3FifoCache& cache, const std::string& op) {
    std::cout << "{\"op\":\"" << op << "\",\"entries\":" << cache.size()
              << ",\"used_bytes\":" << cache.used_bytes()
              << ",\"small_bytes\":" << cache.small_bytes()
              << ",\"main_bytes\":" << cache.main_bytes()
              << ",\"pinned_bytes\":" << cache.pinned_bytes()
              << ",\"cap_bytes\":" << cache.cap_bytes()
              << ",\"ghost_entries\":" << cache.ghost_entries()
              << ",\"gets\":" << cache.gets()
              << ",\"hits\":" << cache.hits()
              << ",\"evictions\":" << cache.evictions()
              << ",\"promotions\":" << cache.promotions()
              << ",\"ghost_hits\":" << cache.ghost_hits()
              << ",\"rejected\":" << cache.rejected()
              << ",\"pin_violations\":" << cache.pin_violations()
              << ",\"cap_violations\":" << cache.cap_violations()
              << ",\"digest\":\"" << cache.digest() << "\"}\n";
}

uint64_t splitmix(uint64_t& s) {
    uint64_t z = (s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return 1;
    S3FifoCache cache(4096);
    std::string line;
    while (std::getline(in, line)) {
        auto pos = line.find('#');
        if (pos != std::string::npos) line.resize(pos);
        std::istringstream iss(line);
        std::string op;
        if (!(iss >> op)) continue;
        if (op == "INIT") {
            uint64_t cap = 4096; size_t gcap = 0;
            iss >> cap; iss >> gcap;
            cache.init(cap, gcap);
        } else if (op == "GET") {
            std::string k, v; iss >> k;
            bool hit = cache.get(k, v);
            std::cout << "{\"op\":\"get\",\"key\":\"" << json_escape(k) << "\",\"hit\":" << (hit ? "true" : "false")
                      << ",\"val\":\"" << json_escape(v) << "\"}\n";
        } else if (op == "PUT") {
            std::string k, v; uint64_t sz = 0; iss >> k >> sz >> v;
            bool ok = cache.put(k, sz, v);
            std::cout << "{\"op\":\"put\",\"key\":\"" << json_escape(k) << "\",\"admitted\":" << (ok ? "true" : "false")
                      << ",\"used_bytes\":" << cache.used_bytes() << ",\"cap_bytes\":" << cache.cap_bytes()
                      << ",\"pin_violations\":" << cache.pin_violations()
                      << ",\"cap_violations\":" << cache.cap_violations() << "}\n";
        } else if (op == "DEL") {
            std::string k; iss >> k;
            bool ok = cache.del(k);
            std::cout << "{\"op\":\"del\",\"key\":\"" << json_escape(k) << "\",\"ok\":" << (ok ? "true" : "false")
                      << ",\"used_bytes\":" << cache.used_bytes()
                      << ",\"pinned_bytes\":" << cache.pinned_bytes() << "}\n";
        } else if (op == "PIN") {
            std::string k; iss >> k;
            bool ok = cache.pin(k);
            std::cout << "{\"op\":\"pin\",\"key\":\"" << json_escape(k) << "\",\"ok\":" << (ok ? "true" : "false")
                      << ",\"pinned_bytes\":" << cache.pinned_bytes()
                      << ",\"pin_violations\":" << cache.pin_violations() << "}\n";
        } else if (op == "UNPIN") {
            std::string k; iss >> k;
            bool ok = cache.unpin(k);
            std::cout << "{\"op\":\"unpin\",\"key\":\"" << json_escape(k) << "\",\"ok\":" << (ok ? "true" : "false")
                      << ",\"used_bytes\":" << cache.used_bytes() << ",\"pinned_bytes\":" << cache.pinned_bytes()
                      << ",\"cap_violations\":" << cache.cap_violations() << "}\n";
        } else if (op == "RESIZE") {
            uint64_t ncap = 1; iss >> ncap;
            cache.resize(ncap);
            std::cout << "{\"op\":\"resize\",\"cap_bytes\":" << cache.cap_bytes()
                      << ",\"used_bytes\":" << cache.used_bytes() << ",\"pinned_bytes\":" << cache.pinned_bytes()
                      << ",\"pin_violations\":" << cache.pin_violations()
                      << ",\"cap_violations\":" << cache.cap_violations() << "}\n";
        } else if (op == "STATS" || op == "DUMP") {
            emit_stats_json(cache, op == "STATS" ? "stats" : "dump");
        }
    }
    return 0;
}

int run_bench() {
    auto t0 = std::chrono::steady_clock::now();
    constexpr uint64_t CAP_INIT = 4ULL * 1024 * 1024;
    S3FifoCache cache(CAP_INIT);
    constexpr int N_HOT = 600;
    std::vector<std::string> hot_keys(N_HOT);
    std::vector<uint64_t> hot_sizes(N_HOT);
    for (int i = 0; i < N_HOT; ++i) {
        hot_keys[i] = "hot_" + std::to_string(i);
        hot_sizes[i] = 2048 + static_cast<uint64_t>(i % 5) * 1024;
    }
    std::vector<std::string> idx_keys(16);
    for (int i = 0; i < 16; ++i) {
        idx_keys[i] = "idx_" + std::to_string(i);
        cache.put(idx_keys[i], 4096, "index_root");
        cache.pin(idx_keys[i]);
        cache.pin(idx_keys[i]);
    }
    uint64_t rng = 0x20261210ULL;
    std::string val_out;
    for (int i = 0; i < N_HOT * 3; ++i) {
        int id = i % N_HOT;
        if (!cache.get(hot_keys[id], val_out)) cache.put(hot_keys[id], hot_sizes[id], "v");
    }
    uint64_t hot_reqs = 0, hot_hits = 0, pin_miss = 0, cold_seq = 0;
    constexpr int TOTAL_OPS = 400000;
    for (int step = 0; step < TOTAL_OPS; ++step) {
        if (step == 120000) cache.resize(3ULL * 1024 * 1024 + 512 * 1024);
        else if (step == 260000) cache.resize(CAP_INIT);
        bool in_scan_burst = (step >= 40000 && step < 80000) ||
                             (step >= 160000 && step < 200000) ||
                             (step >= 280000 && step < 320000);
        if (in_scan_burst && (step % 2 == 0)) {
            std::string ck = "cold_" + std::to_string(cold_seq++);
            uint64_t csz = 3072 + (cold_seq % 4) * 1024;
            if (!cache.get(ck, val_out)) cache.put(ck, csz, "c");
        } else {
            double u = (splitmix(rng) >> 11) * (1.0 / 9007199254740992.0);
            int id = static_cast<int>(u * u * N_HOT);
            if (id >= N_HOT) id = N_HOT - 1;
            ++hot_reqs;
            if (cache.get(hot_keys[id], val_out)) ++hot_hits;
            else cache.put(hot_keys[id], hot_sizes[id], "v");
        }
        if ((step & 4095) == 0) {
            int k = static_cast<int>((step >> 12) & 15);
            cache.unpin(idx_keys[k]);
            if (!cache.get(idx_keys[k], val_out)) ++pin_miss;
            cache.pin(idx_keys[k]);
        }
    }
    double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    double hot_hr = hot_reqs ? static_cast<double>(hot_hits) / static_cast<double>(hot_reqs) : 0.0;
    bool ok = (hot_hr >= 0.78 && pin_miss == 0 && cache.used_bytes() <= cache.cap_bytes()
               && cache.pin_violations() == 0 && cache.cap_violations() == 0);
    std::cout << std::setprecision(12)
              << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"seconds\":" << sec
              << ",\"ops\":" << TOTAL_OPS
              << ",\"hot_reqs\":" << hot_reqs
              << ",\"hot_hits\":" << hot_hits
              << ",\"hot_hit_rate\":" << hot_hr
              << ",\"used_bytes\":" << cache.used_bytes()
              << ",\"cap_bytes\":" << cache.cap_bytes()
              << ",\"small_bytes\":" << cache.small_bytes()
              << ",\"main_bytes\":" << cache.main_bytes()
              << ",\"pinned_bytes\":" << cache.pinned_bytes()
              << ",\"ghost_entries\":" << cache.ghost_entries()
              << ",\"evictions\":" << cache.evictions()
              << ",\"promotions\":" << cache.promotions()
              << ",\"ghost_hits\":" << cache.ghost_hits()
              << ",\"rejected\":" << cache.rejected()
              << ",\"pin_violations\":" << pin_miss
              << ",\"pin_protection_violations\":" << cache.pin_violations()
              << ",\"cap_violations\":" << (cache.used_bytes() > cache.cap_bytes() ? 1 : 0)
              << ",\"unresolved_cap_violations\":" << cache.cap_violations()
              << ",\"peak_rss_bytes\":" << peak_rss_bytes()
              << ",\"digest\":\"" << cache.digest() << "\"}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc >= 3) return run_script(argv[2]);
    if (mode == "bench") return run_bench();
    return 2;
}
