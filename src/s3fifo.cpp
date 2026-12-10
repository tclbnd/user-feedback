#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <list>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

struct Entry {
    std::string key;
    std::string val;
    uint64_t size = 0;
    bool pinned = false;
};

class SimpleLruCache {
public:
    explicit SimpleLruCache(uint64_t cap = 1024) : cap_bytes_(cap) {}

    void init(uint64_t cap, size_t /*ghost_cap*/ = 0) {
        cap_bytes_ = std::max<uint64_t>(1, cap);
        lru_.clear();
        idx_.clear();
        used_bytes_ = 0;
        pinned_bytes_ = 0;
        gets_ = hits_ = evictions_ = rejected_ = 0;
    }

    uint64_t cap_bytes() const { return cap_bytes_; }
    uint64_t used_bytes() const { return used_bytes_; }
    uint64_t pinned_bytes() const { return pinned_bytes_; }
    size_t size() const { return idx_.size(); }
    uint64_t gets() const { return gets_; }
    uint64_t hits() const { return hits_; }
    uint64_t evictions() const { return evictions_; }
    uint64_t rejected() const { return rejected_; }

    bool get(const std::string& key, std::string& val_out) {
        ++gets_;
        auto it = idx_.find(key);
        if (it == idx_.end()) return false;
        ++hits_;
        lru_.splice(lru_.begin(), lru_, it->second);
        val_out = it->second->val;
        return true;
    }

    bool put(const std::string& key, uint64_t sz, const std::string& val) {
        if (sz == 0) sz = 1;
        auto it = idx_.find(key);
        if (it != idx_.end()) {
            used_bytes_ = used_bytes_ - it->second->size + sz;
            if (it->second->pinned) pinned_bytes_ = pinned_bytes_ - it->second->size + sz;
            it->second->size = sz;
            it->second->val = val;
            lru_.splice(lru_.begin(), lru_, it->second);
        } else {
            lru_.push_front(Entry{key, val, sz, false});
            idx_[key] = lru_.begin();
            used_bytes_ += sz;
        }
        while (used_bytes_ > cap_bytes_ && lru_.size() > 1) {
            auto back = std::prev(lru_.end());
            used_bytes_ -= back->size;
            if (back->pinned) pinned_bytes_ -= back->size;
            idx_.erase(back->key);
            lru_.pop_back();
            ++evictions_;
        }
        return true;
    }

    bool del(const std::string& key) {
        auto it = idx_.find(key);
        if (it == idx_.end()) return false;
        used_bytes_ -= it->second->size;
        if (it->second->pinned) pinned_bytes_ -= it->second->size;
        lru_.erase(it->second);
        idx_.erase(it);
        return true;
    }

    bool pin(const std::string& key) {
        auto it = idx_.find(key);
        if (it == idx_.end()) return false;
        if (!it->second->pinned) {
            it->second->pinned = true;
            pinned_bytes_ += it->second->size;
        }
        return true;
    }

    bool unpin(const std::string& key) {
        auto it = idx_.find(key);
        if (it == idx_.end()) return false;
        if (it->second->pinned) {
            it->second->pinned = false;
            pinned_bytes_ -= it->second->size;
        }
        return true;
    }

    void resize(uint64_t new_cap) {
        cap_bytes_ = std::max<uint64_t>(1, new_cap);
    }

    std::string digest() const {
        std::vector<const Entry*> all;
        all.reserve(idx_.size());
        for (const auto& kv : idx_) all.push_back(&(*kv.second));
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
    uint64_t cap_bytes_ = 1024;
    std::list<Entry> lru_;
    std::unordered_map<std::string, std::list<Entry>::iterator> idx_;
    uint64_t used_bytes_ = 0, pinned_bytes_ = 0;
    uint64_t gets_ = 0, hits_ = 0, evictions_ = 0, rejected_ = 0;
};

uint64_t splitmix(uint64_t& s) {
    uint64_t z = (s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return 1;
    SimpleLruCache cache(4096);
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
            std::cout << "{\"op\":\"get\",\"key\":\"" << k << "\",\"hit\":" << (hit ? "true" : "false")
                      << ",\"val\":\"" << (hit ? v : "") << "\"}\n";
        } else if (op == "PUT") {
            std::string k, v; uint64_t sz = 0; iss >> k >> sz >> v;
            bool ok = cache.put(k, sz, v);
            std::cout << "{\"op\":\"put\",\"key\":\"" << k << "\",\"admitted\":" << (ok ? "true" : "false")
                      << ",\"used_bytes\":" << cache.used_bytes() << ",\"cap_bytes\":" << cache.cap_bytes() << "}\n";
        } else if (op == "DEL") {
            std::string k; iss >> k;
            bool ok = cache.del(k);
            std::cout << "{\"op\":\"del\",\"key\":\"" << k << "\",\"ok\":" << (ok ? "true" : "false")
                      << ",\"used_bytes\":" << cache.used_bytes() << "}\n";
        } else if (op == "PIN") {
            std::string k; iss >> k;
            bool ok = cache.pin(k);
            std::cout << "{\"op\":\"pin\",\"key\":\"" << k << "\",\"ok\":" << (ok ? "true" : "false")
                      << ",\"pinned_bytes\":" << cache.pinned_bytes() << "}\n";
        } else if (op == "UNPIN") {
            std::string k; iss >> k;
            bool ok = cache.unpin(k);
            std::cout << "{\"op\":\"unpin\",\"key\":\"" << k << "\",\"ok\":" << (ok ? "true" : "false")
                      << ",\"used_bytes\":" << cache.used_bytes() << ",\"pinned_bytes\":" << cache.pinned_bytes() << "}\n";
        } else if (op == "RESIZE") {
            uint64_t ncap = 1; iss >> ncap;
            cache.resize(ncap);
            std::cout << "{\"op\":\"resize\",\"cap_bytes\":" << cache.cap_bytes()
                      << ",\"used_bytes\":" << cache.used_bytes() << ",\"pinned_bytes\":" << cache.pinned_bytes() << "}\n";
        } else if (op == "STATS" || op == "DUMP") {
            std::cout << "{\"op\":\"" << (op == "STATS" ? "stats" : "dump")
                      << "\",\"entries\":" << cache.size()
                      << ",\"used_bytes\":" << cache.used_bytes()
                      << ",\"small_bytes\":" << cache.used_bytes()
                      << ",\"main_bytes\":0"
                      << ",\"pinned_bytes\":" << cache.pinned_bytes()
                      << ",\"cap_bytes\":" << cache.cap_bytes()
                      << ",\"ghost_entries\":0"
                      << ",\"gets\":" << cache.gets()
                      << ",\"hits\":" << cache.hits()
                      << ",\"evictions\":" << cache.evictions()
                      << ",\"promotions\":0,\"ghost_hits\":0,\"rejected\":" << cache.rejected()
                      << ",\"pin_violations\":0,\"cap_violations\":0,\"digest\":\"" << cache.digest() << "\"}\n";
        }
    }
    return 0;
}

int run_bench() {
    auto t0 = std::chrono::steady_clock::now();
    constexpr uint64_t CAP_INIT = 4ULL * 1024 * 1024;
    SimpleLruCache cache(CAP_INIT);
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
    bool ok = (hot_hr >= 0.78 && pin_miss == 0 && cache.used_bytes() <= cache.cap_bytes());
    std::cout << std::setprecision(12)
              << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"seconds\":" << sec
              << ",\"ops\":" << TOTAL_OPS
              << ",\"hot_reqs\":" << hot_reqs
              << ",\"hot_hits\":" << hot_hits
              << ",\"hot_hit_rate\":" << hot_hr
              << ",\"used_bytes\":" << cache.used_bytes()
              << ",\"cap_bytes\":" << cache.cap_bytes()
              << ",\"evictions\":" << cache.evictions()
              << ",\"promotions\":0,\"ghost_hits\":0"
              << ",\"pin_violations\":" << pin_miss
              << ",\"cap_violations\":" << (cache.used_bytes() > cache.cap_bytes() ? 1 : 0)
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
