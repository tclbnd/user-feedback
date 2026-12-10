#include <algorithm>
#include <chrono>
#include <climits>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>
#include <sys/resource.h>

namespace {

inline uint32_t align8(uint32_t x) { return (x + 7u) & ~7u; }
inline uint64_t mix64(uint64_t x) {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

struct ObjMeta {
    int32_t id = -1;
    uint32_t addr = 0;
    uint32_t size = 0;
    int64_t tag = 0;
    bool alive = false;
    bool pinned = false;
    uint8_t color = 0;  // 0 white, 1 gray, 2 black
    std::vector<int32_t> fields;
};

struct WeakRef {
    int32_t target = -1;
    uint32_t addr = 0;
    int64_t tag = -1;
};

struct FreeSeg { uint32_t start = 0, len = 0; };

struct PlanItem {
    int32_t id;
    uint32_t old_addr;
    uint32_t new_addr;
    uint32_t size;
    bool pinned;
};

class NaiveGC {
public:
    explicit NaiveGC(uint32_t sz = 65536) { init(sz); }

    void init(uint32_t sz) {
        heap_bytes_ = align8(std::max<uint32_t>(256u, sz));
        heap_.assign(heap_bytes_, 0);
        objs_.clear();
        roots_.clear();
        weaks_.clear();
        gray_.clear();
        free_segs_.clear();
        free_segs_.push_back({0, heap_bytes_});
        used_ = 0;
        live_ = 0;
        cycles_ = compactions_ = pinned_moves_ = oom_rejections_ = 0;
        marking_ = false;
    }

    static uint32_t object_size(uint32_t req) {
        return align8(std::max<uint32_t>(16u, req));
    }

    int32_t alloc_raw(uint32_t req, int nf, int64_t tag) {
        uint32_t sz = object_size(req);
        uint32_t addr = 0;
        if (!alloc_space(sz, addr)) {
            gc_full();  // Finish an incremental cycle and run mark-compact retry.
            if (!alloc_space(sz, addr)) {
                ++oom_rejections_;
                return -1;
            }
        }

        int32_t id = static_cast<int32_t>(objs_.size());
        ObjMeta o;
        o.id = id;
        o.addr = addr;
        o.size = sz;
        o.tag = tag;
        o.alive = true;
        o.fields.assign(static_cast<size_t>(std::max(0, nf)), -1);
        objs_.push_back(std::move(o));
        fill_payload(objs_[id]);

        used_ += sz;
        ++live_;
        barrier(id);  // Allocation during marking is immediately gray.
        return id;
    }

    int32_t alloc_root(const std::string& r, uint32_t sz, int nf, int64_t tag) {
        int32_t id = alloc_raw(sz, nf, tag);
        if (id < 0) return -1;
        if (r == "-") roots_["last"] = id;
        else roots_[r] = id;
        barrier(id);
        return id;
    }

    void root_set(const std::string& dst, const std::string& src) {
        auto it = roots_.find(src);
        if (it == roots_.end()) return;
        roots_[dst] = it->second;
        barrier(it->second);
    }

    void root_del(const std::string& r) { roots_.erase(r); }

    int32_t get_root(const std::string& r) const {
        auto it = roots_.find(r);
        return it == roots_.end() ? -1 : it->second;
    }

    // Accepts ordinary root names and the documented parent.slot path form.
    int32_t resolve_token(const std::string& token) const {
        if (token.empty() || token == "null" || token == "-") return -1;
        size_t dot = token.find('.');
        if (dot == std::string::npos) return get_root(token);
        int32_t slot = 0;
        for (size_t i = dot + 1; i < token.size(); ++i) {
            if (token[i] < '0' || token[i] > '9') return -1;
            slot = slot * 10 + (token[i] - '0');
        }
        const ObjMeta* parent = get_obj(get_root(token.substr(0, dot)));
        if (!parent || slot < 0 || slot >= static_cast<int32_t>(parent->fields.size()))
            return -1;
        return parent->fields[static_cast<size_t>(slot)];
    }

    void set_field_by_id(int32_t p, int slot, int32_t c) {
        if (p < 0 || p >= static_cast<int32_t>(objs_.size())) return;
        ObjMeta& parent = objs_[p];
        if (!parent.alive || slot < 0 || slot >= static_cast<int>(parent.fields.size())) return;
        parent.fields[static_cast<size_t>(slot)] = c;
        barrier(c);  // Dijkstra barrier: a black/gray parent cannot expose a white child.
    }

    void pin_id(int32_t id, bool v) {
        if (id >= 0 && id < static_cast<int32_t>(objs_.size())) objs_[id].pinned = v;
    }

    void weak_new(const std::string& w, int32_t id) {
        if (id >= 0 && id < static_cast<int32_t>(objs_.size()) && objs_[id].alive) {
            weaks_[w] = WeakRef{id, objs_[id].addr, objs_[id].tag};
        } else {
            weaks_[w] = WeakRef{};
        }
    }

    int32_t weak_get(const std::string& w) const {
        const WeakRef* wr = weak_lookup(w);
        return wr && wr->target >= 0 ? wr->target : -1;
    }

    const WeakRef* weak_lookup(const std::string& w) const {
        auto it = weaks_.find(w);
        if (it == weaks_.end()) return nullptr;
        const WeakRef& wr = it->second;
        if (wr.target < 0 || wr.target >= static_cast<int32_t>(objs_.size()) ||
            !objs_[wr.target].alive) {
            return nullptr;
        }
        return &wr;
    }

    void gc_start() {
        if (marking_) return;
        marking_ = true;
        gray_.clear();
        for (ObjMeta& o : objs_) o.color = 0;
        for (const auto& kv : roots_) {
            int32_t id = kv.second;
            if (id >= 0 && id < static_cast<int32_t>(objs_.size()) && objs_[id].alive) {
                objs_[id].color = 1;
                gray_.push_back(id);
            }
        }
    }

    bool gc_step(int budget) {
        if (!marking_) gc_start();
        int limit = budget < 0 ? INT_MAX : budget;
        int scanned = 0;
        while (!gray_.empty() && scanned < limit) {
            int32_t id = gray_.back();
            gray_.pop_back();
            ObjMeta& o = objs_[id];
            if (!o.alive || o.color == 2) continue;
            scan_object(id);
            ++scanned;
        }
        if (gray_.empty()) {
            finish_cycle();
            return true;
        }
        return false;
    }

    void gc_full() {
        // A full collection is a synchronous mark-compact over the graph as it exists
        // now. Restarting the mark also makes root deletions/aliases changed during a
        // partial incremental window visible to this complete collection.
        marking_ = false;
        gray_.clear();
        gc_start();
        gc_step(INT_MAX);
    }

    const ObjMeta* get_obj(int32_t id) const {
        if (id < 0 || id >= static_cast<int32_t>(objs_.size()) || !objs_[id].alive)
            return nullptr;
        return &objs_[id];
    }

    int run_bench();

    uint32_t heap_bytes() const { return heap_bytes_; }
    uint32_t used_bytes() const { return used_; }
    uint32_t free_bytes() const { return heap_bytes_ - used_; }
    size_t live_objects() const { return live_; }
    uint64_t gc_cycles() const { return cycles_; }
    uint64_t compactions() const { return compactions_; }
    uint64_t pinned_moves() const { return pinned_moves_; }
    uint64_t oom_rejections() const { return oom_rejections_; }

    uint32_t max_free_block() const {
        uint32_t m = 0;
        for (const FreeSeg& f : free_segs_) m = std::max(m, f.len);
        return m;
    }

    uint64_t dangling_refs() const {
        uint64_t d = 0;
        for (const ObjMeta& o : objs_) {
            if (!o.alive) continue;
            for (int32_t c : o.fields) {
                if (c >= 0 && (c >= static_cast<int32_t>(objs_.size()) || !objs_[c].alive))
                    ++d;
            }
        }
        for (const auto& kv : weaks_) {
            const WeakRef& w = kv.second;
            if (w.target >= 0 &&
                (w.target >= static_cast<int32_t>(objs_.size()) || !objs_[w.target].alive))
                ++d;
        }
        return d;
    }

    uint64_t corrupted_payloads() const {
        uint64_t n = 0;
        for (const ObjMeta& o : objs_)
            if (o.alive && !payload_ok(o)) ++n;
        return n;
    }

    std::string digest_hex() const {
        uint64_t h = 1469598103934665603ULL;
        hash_bytes(h, "compactgc-digest-v1", 19);
        for (const ObjMeta& o : objs_) {
            if (!o.alive) continue;
            hash_bytes(h, &o.id, sizeof(o.id));
            hash_bytes(h, &o.tag, sizeof(o.tag));
            hash_bytes(h, &o.size, sizeof(o.size));
            if (!o.fields.empty())
                hash_bytes(h, o.fields.data(), o.fields.size() * sizeof(int32_t));
            if (o.addr + o.size <= heap_bytes_)
                hash_bytes(h, heap_.data() + o.addr, o.size);
        }
        std::ostringstream os;
        os << std::hex << std::setw(16) << std::setfill('0') << h;
        return os.str();
    }

    static uint64_t peak_rss_bytes() {
        struct rusage ru;
        std::memset(&ru, 0, sizeof(ru));
        if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#if defined(__APPLE__)
        return static_cast<uint64_t>(ru.ru_maxrss);
#else
        return static_cast<uint64_t>(ru.ru_maxrss) * 1024ULL;
#endif
    }

private:
    bool alloc_space(uint32_t sz, uint32_t& addr) {
        for (size_t i = 0; i < free_segs_.size(); ++i) {
            if (free_segs_[i].len >= sz) {
                addr = free_segs_[i].start;
                free_segs_[i].start += sz;
                free_segs_[i].len -= sz;
                if (free_segs_[i].len == 0)
                    free_segs_.erase(free_segs_.begin() + static_cast<ptrdiff_t>(i));
                return true;
            }
        }
        return false;
    }

    void barrier(int32_t id) {
        if (!marking_ || id < 0 || id >= static_cast<int32_t>(objs_.size())) return;
        ObjMeta& o = objs_[id];
        if (o.alive && o.color == 0) {
            o.color = 1;
            gray_.push_back(id);
        }
    }

    void scan_object(int32_t id) {
        if (id < 0 || id >= static_cast<int32_t>(objs_.size())) return;
        ObjMeta& o = objs_[id];
        if (!o.alive || o.color == 2) return;
        o.color = 2;
        for (int32_t child : o.fields) barrier(child);
    }

    void finish_cycle() {
        if (!marking_) return;
        compact_and_sweep();
        marking_ = false;
        gray_.clear();
        ++cycles_;
        ++compactions_;
    }

    uint64_t payload_word(const ObjMeta& o, uint32_t word_index) const {
        uint64_t seed = mix64(static_cast<uint64_t>(static_cast<uint32_t>(o.id)) ^
                              static_cast<uint64_t>(o.tag) ^ 0x517cc1b727220a95ULL);
        return mix64(seed + static_cast<uint64_t>(word_index) * 0x9e3779b97f4a7c15ULL);
    }

    void fill_payload(const ObjMeta& o) {
        uint8_t* base = heap_.data() + o.addr;
        for (uint32_t off = 0, wi = 0; off + 8 <= o.size; off += 8, ++wi) {
            uint64_t w = payload_word(o, wi);
            std::memcpy(base + off, &w, sizeof(w));
        }
    }

    bool payload_ok(const ObjMeta& o) const {
        if (o.addr + o.size > heap_bytes_) return false;
        const uint8_t* base = heap_.data() + o.addr;
        for (uint32_t off = 0, wi = 0; off + 8 <= o.size; off += 8, ++wi) {
            uint64_t got = 0;
            std::memcpy(&got, base + off, sizeof(got));
            if (got != payload_word(o, wi)) return false;
        }
        return true;
    }

    static void hash_bytes(uint64_t& h, const void* data, size_t n) {
        const unsigned char* p = static_cast<const unsigned char*>(data);
        for (size_t i = 0; i < n; ++i) {
            h ^= static_cast<uint64_t>(p[i]);
            h *= 1099511628211ULL;
        }
    }

    void compact_and_sweep() {
        std::vector<PlanItem> plan;
        plan.reserve(live_);
        uint32_t new_used = 0;
        size_t new_live = 0;

        for (ObjMeta& o : objs_) {
            if (!o.alive) continue;
            if (o.color == 0) {
                // Unreachable in this completed tri-color cycle: collect cycles too.
                o.alive = false;
                o.fields.clear();
                continue;
            }
            plan.push_back(PlanItem{o.id, o.addr, o.addr, o.size, o.pinned});
            ++new_live;
            new_used += o.size;
        }

        std::sort(plan.begin(), plan.end(),
                  [](const PlanItem& a, const PlanItem& b) { return a.old_addr < b.old_addr; });

        // Order-preserving slide around fixed intervals. Pinned addresses are anchors;
        // movable objects are packed in each gap between consecutive pinned ranges.
        uint32_t cursor = 0;
        for (PlanItem& p : plan) {
            uint32_t pinned_end = p.old_addr + p.size;
            if (p.pinned) {
                p.new_addr = p.old_addr;
                cursor = std::max(cursor, pinned_end);
                if (p.new_addr != p.old_addr) ++pinned_moves_;
            } else {
                p.new_addr = cursor;
                cursor += p.size;
            }
        }

        bool layout_ok = cursor <= heap_bytes_;
        std::vector<std::pair<uint32_t, uint32_t>> check_spans;
        check_spans.reserve(plan.size());
        for (const PlanItem& p : plan) {
            if (static_cast<uint64_t>(p.new_addr) + p.size > heap_bytes_) layout_ok = false;
            check_spans.push_back({p.new_addr, p.new_addr + p.size});
        }
        std::sort(check_spans.begin(), check_spans.end());
        for (size_t i = 1; i < check_spans.size(); ++i) {
            if (check_spans[i].first < check_spans[i - 1].second) layout_ok = false;
        }
        if (!layout_ok) {
            // Defensive fallback: preserve the valid old layout rather than overlap memory.
            for (PlanItem& p : plan) p.new_addr = p.old_addr;
        }

        // Every planned move is downward in address order; ascending memmove preserves
        // unread source ranges and memmove handles any intra-object overlap.
        for (const PlanItem& p : plan) {
            if (!p.pinned && p.new_addr != p.old_addr) {
                std::memmove(heap_.data() + p.new_addr, heap_.data() + p.old_addr, p.size);
            }
        }

        for (PlanItem& p : plan) {
            ObjMeta& o = objs_[p.id];
            o.addr = p.new_addr;
            o.color = 0;
        }

        // Weak table entries are handled atomically with relocation/sweep. Live targets
        // get their new address; collected targets are immediately reset to empty.
        for (auto& kv : weaks_) {
            WeakRef& w = kv.second;
            if (w.target >= 0 && w.target < static_cast<int32_t>(objs_.size()) &&
                objs_[w.target].alive) {
                w.addr = objs_[w.target].addr;
                w.tag = objs_[w.target].tag;
            } else {
                w.target = -1;
                w.addr = 0;
                w.tag = -1;
            }
        }

        std::vector<std::pair<uint32_t, uint32_t>> spans;
        spans.reserve(objs_.size());
        for (const ObjMeta& o : objs_) {
            if (o.alive) spans.push_back({o.addr, o.addr + o.size});
        }
        std::sort(spans.begin(), spans.end());

        free_segs_.clear();
        uint32_t cur = 0;
        for (const auto& sp : spans) {
            if (sp.first > cur) free_segs_.push_back({cur, sp.first - cur});
            cur = std::max(cur, sp.second);
        }
        if (cur < heap_bytes_) free_segs_.push_back({cur, heap_bytes_ - cur});

        used_ = new_used;
        live_ = new_live;
    }

    uint32_t heap_bytes_ = 65536;
    std::vector<uint8_t> heap_;
    std::vector<ObjMeta> objs_;
    std::vector<int32_t> gray_;
    std::vector<FreeSeg> free_segs_;
    std::unordered_map<std::string, int32_t> roots_;
    std::unordered_map<std::string, WeakRef> weaks_;
    uint32_t used_ = 0;
    size_t live_ = 0;
    uint64_t cycles_ = 0;
    uint64_t compactions_ = 0;
    uint64_t pinned_moves_ = 0;
    uint64_t oom_rejections_ = 0;
    bool marking_ = false;
};

int run_script(const std::string& path) {
    std::ifstream in(path); if (!in) return 1;
    NaiveGC gc(65536); std::string line;
    while (std::getline(in, line)) {
        auto h = line.find('#'); if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line); std::string cmd; if (!(iss >> cmd)) continue;
        if (cmd == "INIT") { uint32_t s = 65536; iss >> s; gc.init(s); }
        else if (cmd == "ALLOC") {
            std::string r; uint32_t sz = 32; int nf = 0; int64_t tag = 0; iss >> r >> sz >> nf >> tag;
            int32_t id = gc.alloc_root(r, sz, nf, tag); const ObjMeta* o = gc.get_obj(id);
            std::cout << "{\"op\":\"alloc\",\"root\":\"" << r << "\",\"ok\":" << (o ? "true" : "false")
                      << ",\"addr\":" << (o ? static_cast<int64_t>(o->addr) : -1) << ",\"size\":" << (o ? o->size : 0) << "}\n";
        } else if (cmd == "ROOT_SET") { std::string d, s; iss >> d >> s; gc.root_set(d, s); }
        else if (cmd == "ROOT_DEL") { std::string r; iss >> r; gc.root_del(r); }
        else if (cmd == "SET_FIELD") {
            std::string first, second, third;
            iss >> first >> second;
            iss >> third;
            std::string parent_token = first;
            int slot = 0;
            std::string child_token = third;
            size_t dot = first.find('.');
            bool second_is_number = !second.empty() &&
                std::all_of(second.begin(), second.end(), [](unsigned char ch) { return ch >= '0' && ch <= '9'; });
            if (dot != std::string::npos && !second_is_number) {
                parent_token = first.substr(0, dot);
                for (size_t i = dot + 1; i < first.size(); ++i)
                    slot = slot * 10 + (first[i] - '0');
                child_token = second;  // SET_FIELD parent.slot child
            } else {
                slot = second.empty() ? 0 : std::stoi(second);
                if (dot != std::string::npos) parent_token = first.substr(0, dot);
            }
            int32_t parent = gc.get_root(parent_token);
            int32_t child = (child_token.empty() || child_token == "null" || child_token == "-")
                                ? -1 : gc.resolve_token(child_token);
            gc.set_field_by_id(parent, slot, child);
        }
        else if (cmd == "PIN") { std::string r; iss >> r; gc.pin_id(gc.resolve_token(r), true); }
        else if (cmd == "UNPIN") { std::string r; iss >> r; gc.pin_id(gc.resolve_token(r), false); }
        else if (cmd == "WEAK_NEW") { std::string w, r; iss >> w >> r; gc.weak_new(w, gc.resolve_token(r)); }
        else if (cmd == "WEAK_GET") {
            std::string w; iss >> w; int32_t id = gc.weak_get(w); const ObjMeta* o = gc.get_obj(id);
            std::cout << "{\"op\":\"weak_get\",\"name\":\"" << w << "\",\"alive\":" << (o ? "true" : "false")
                      << ",\"addr\":" << (o ? static_cast<int64_t>(o->addr) : -1) << ",\"tag\":" << (o ? o->tag : -1) << "}\n";
        } else if (cmd == "GC_START") gc.gc_start();
        else if (cmd == "GC_STEP") { int b = 1; iss >> b; std::cout << "{\"op\":\"gc_step\",\"done\":" << (gc.gc_step(b) ? "true" : "false") << "}\n"; }
        else if (cmd == "GC_FULL") gc.gc_full();
        else if (cmd == "CHECK") {
            std::string r; iss >> r; const ObjMeta* o = gc.get_obj(gc.resolve_token(r));
            std::cout << "{\"op\":\"check\",\"root\":\"" << r << "\",\"alive\":" << (o ? "true" : "false")
                      << ",\"addr\":" << (o ? static_cast<int64_t>(o->addr) : -1) << ",\"size\":" << (o ? o->size : 0)
                      << ",\"tag\":" << (o ? o->tag : -1) << ",\"pinned\":" << (o && o->pinned ? "true" : "false") << ",\"child_tags\":[";
            if (o) for (size_t i = 0; i < o->fields.size(); ++i) { if (i) std::cout << ","; auto* ch = gc.get_obj(o->fields[i]); std::cout << (ch ? ch->tag : -1); }
            std::cout << "]}\n";
        } else if (cmd == "STATS") {
            std::cout << "{\"op\":\"stats\",\"heap_bytes\":" << gc.heap_bytes() << ",\"live_objects\":" << gc.live_objects()
                      << ",\"used_bytes\":" << gc.used_bytes() << ",\"free_bytes\":" << gc.free_bytes()
                      << ",\"max_free_block\":" << gc.max_free_block() << ",\"gc_cycles\":" << gc.gc_cycles()
                      << ",\"compactions\":" << gc.compactions() << ",\"pinned_moves\":" << gc.pinned_moves()
                      << ",\"dangling_refs\":" << gc.dangling_refs()
                      << ",\"corrupted_payloads\":" << gc.corrupted_payloads()
                      << ",\"oom_rejections\":" << gc.oom_rejections()
                      << ",\"peak_rss_bytes\":" << NaiveGC::peak_rss_bytes()
                      << ",\"digest\":\"" << gc.digest_hex() << "\"}\n";
        }
    }
    return 0;
}

int NaiveGC::run_bench() {
    constexpr uint64_t TARGET_OPS = 80000;
    constexpr uint64_t MIX_PER_CHUNK = 128;
    constexpr uint32_t PIN_COUNT = 128;
    constexpr uint32_t WEAK_COUNT = 4000;
    constexpr uint32_t LIVE_WEAK = 2000;

    using clock = std::chrono::steady_clock;
    const auto t0 = clock::now();

    bool ok = true;
    std::string failure;
    auto fail = [&](const std::string& why) {
        if (ok) {
            ok = false;
            failure = why;
            std::cerr << "benchmark invariant failure: " << why << '\n';
        }
    };

    uint64_t rng_state = 0x243f6a8885a308d3ULL;
    auto rnd = [&]() -> uint64_t {
        rng_state = mix64(rng_state + 0x9e3779b97f4a7c15ULL);
        return rng_state;
    };

    uint64_t ops = 0;
    uint64_t patterns = 0;
    uint64_t large_allocs = 0;
    uint64_t chunks = 0;
    std::vector<int32_t> pin_ids;
    std::vector<uint32_t> pin_addrs;
    std::vector<int32_t> anchor_ids;
    std::vector<int32_t> weak_targets;
    std::vector<std::string> weak_names;
    pin_ids.reserve(PIN_COUNT);
    pin_addrs.reserve(PIN_COUNT);
    anchor_ids.reserve(16);
    weak_targets.reserve(WEAK_COUNT);
    weak_names.reserve(WEAK_COUNT);

    // 128 externally constrained buffers, allocated consecutively and pinned before churn.
    for (uint32_t i = 0; i < PIN_COUNT && ok; ++i) {
        uint32_t req = 64u + static_cast<uint32_t>(rnd() % 4u) * 16u;
        int32_t id = alloc_root("pin_" + std::to_string(i), req, 2,
                               static_cast<int64_t>(0x10000u + i));
        if (id < 0) { fail("failed to allocate pinned object"); break; }
        pin_id(id, true);
        pin_ids.push_back(id);
        pin_addrs.push_back(get_obj(id)->addr);
        ++ops;
    }

    // Long-lived containers with sixteen reference slots each.
    for (uint32_t i = 0; i < 16 && ok; ++i) {
        int32_t id = alloc_root("anchor_" + std::to_string(i), 128, 16,
                                static_cast<int64_t>(0xa000u + i));
        if (id < 0) { fail("failed to allocate anchor"); break; }
        anchor_ids.push_back(id);
        ++ops;
    }

    // One 4000-slot container plus 4000 weak references. The first 2000 stay live;
    // the other 2000 are disconnected and must have their weak slots cleared.
    int32_t weak_holder = -1;
    if (ok) {
        weak_holder = alloc_root("weak_holder", 256, static_cast<int>(WEAK_COUNT),
                                 static_cast<int64_t>(0x57484c44LL));
        if (weak_holder < 0) fail("failed to allocate weak holder");
        else ++ops;
    }

    for (uint32_t i = 0; i < WEAK_COUNT && ok; ++i) {
        uint32_t req = 32u + static_cast<uint32_t>(rnd() % 3u) * 16u;
        int32_t id = alloc_raw(req, 0, static_cast<int64_t>(0x57000000ULL + i));
        if (id < 0) { fail("failed to allocate weak target"); break; }
        set_field_by_id(weak_holder, static_cast<int>(i), id);
        std::string name = "w" + std::to_string(i);
        weak_new(name, id);
        weak_targets.push_back(id);
        weak_names.push_back(std::move(name));
        ++ops;
    }

    for (uint32_t i = LIVE_WEAK; i < WEAK_COUNT; ++i)
        set_field_by_id(weak_holder, static_cast<int>(i), -1);
    gc_full();

    if (ok) {
        for (size_t i = 0; i < pin_ids.size(); ++i) {
            const ObjMeta* o = get_obj(pin_ids[i]);
            if (!o || o->addr != pin_addrs[i] || !o->pinned)
                fail("pinned object moved or lost");
        }
        for (uint32_t i = 0; i < LIVE_WEAK; ++i) {
            const WeakRef* w = weak_lookup(weak_names[i]);
            const ObjMeta* t = get_obj(weak_targets[i]);
            if (!w || !t || w->target != weak_targets[i] || w->addr != t->addr)
                fail("live weak reference was not relocated");
        }
        for (uint32_t i = LIVE_WEAK; i < WEAK_COUNT; ++i) {
            if (weak_get(weak_names[i]) != -1) fail("dead weak reference was not cleared");
        }
        if (dangling_refs() != 0) fail("setup found dangling references");
        if (corrupted_payloads() != 0) fail("setup found corrupted payloads");
    }

    struct BugCheck {
        int32_t parent = -1;
        int slot = -1;
        int32_t child = -1;
        int64_t tag = 0;
    } pending_bug;

    auto mixed_alloc = [&]() {
        uint32_t bucket = static_cast<uint32_t>(rnd() % 1000u);
        uint32_t req;
        if (bucket < 500) req = 16u + static_cast<uint32_t>(rnd() % 240u);
        else if (bucket < 800) req = 256u + static_cast<uint32_t>(rnd() % 768u);
        else if (bucket < 940) req = 1024u + static_cast<uint32_t>(rnd() % 4096u);
        else if (bucket < 990) req = 8192u + static_cast<uint32_t>(rnd() % 57344u);
        else req = 65536u + static_cast<uint32_t>(rnd() % 196608u);

        int nf = static_cast<int>(rnd() % 9u);
        int64_t tag = static_cast<int64_t>(0x80000000ULL + ops);
        int32_t id;

        if (req >= 65536u) {
            id = alloc_root("large", req, nf, tag);
            ++large_allocs;
        } else {
            uint32_t mode = static_cast<uint32_t>(rnd() % 10u);
            if (mode < 4) id = alloc_root("tmp", req, nf, tag);
            else if (mode < 6) id = alloc_root("work", req, nf, tag);
            else id = alloc_raw(req, nf, tag);

            if (req <= 1024u && (rnd() & 1u)) {
                int32_t parent = anchor_ids[static_cast<size_t>(rnd() % anchor_ids.size())];
                int slot = static_cast<int>(rnd() % 16u);
                set_field_by_id(parent, slot, id);
            }
            if (rnd() % 32u == 0) root_set("copy", "tmp");
        }

        ++ops;
        if (id < 0) fail("mixed allocation was rejected after automatic compaction");
    };

    // Exact incremental barrier race: attach a fresh child to a container that has
    // already been scanned black, then remove the child's original root path.
    auto barrier_pattern = [&]() {
        int32_t parent = anchor_ids[static_cast<size_t>(patterns % anchor_ids.size())];
        uint32_t slot = static_cast<uint32_t>(patterns % 16u);
        if (objs_[parent].color != 2) scan_object(parent);

        int64_t tag = static_cast<int64_t>(0xb1000000ULL + patterns);
        int32_t child = alloc_root("bug_child", 32, 0, tag);
        ++ops;
        if (child < 0) { fail("barrier-pattern allocation failed"); return; }

        set_field_by_id(parent, static_cast<int>(slot), child);
        root_del("bug_child");
        pending_bug = {parent, static_cast<int>(slot), child, tag};
        ++patterns;
    };

    while (ops < TARGET_OPS && ok) {
        gc_start();
        uint64_t remaining = TARGET_OPS - ops;
        uint64_t ordinary = std::min<uint64_t>(MIX_PER_CHUNK, remaining);

        for (uint64_t i = 0; i < ordinary && ops < TARGET_OPS && ok; ++i) {
            mixed_alloc();
            if ((i & 3u) == 3u) gc_step(4);
        }

        if (ok && ops < TARGET_OPS) barrier_pattern();
        // Drain the incremental cycle (rather than restarting a separate full mark),
        // so the barrier race above is resolved by the incremental marker itself.
        gc_step(INT_MAX);
        ++chunks;

        if (pending_bug.child >= 0) {
            const ObjMeta* parent = get_obj(pending_bug.parent);
            const ObjMeta* child = get_obj(pending_bug.child);
            if (!parent || !child || pending_bug.slot < 0 ||
                pending_bug.slot >= static_cast<int>(parent->fields.size()) ||
                parent->fields[pending_bug.slot] != pending_bug.child ||
                child->tag != pending_bug.tag || !payload_ok(*child)) {
                fail("incremental barrier lost or corrupted a uniquely reachable object");
            }
            pending_bug = BugCheck{};
        }

        for (size_t i = 0; i < pin_ids.size(); ++i) {
            const ObjMeta* o = get_obj(pin_ids[i]);
            if (!o || o->addr != pin_addrs[i]) {
                fail("pinned object address changed during stress");
                break;
            }
        }

        if ((chunks & 31u) == 0u) {
            if (dangling_refs() != 0) fail("dangling reference appeared during stress");
            if (corrupted_payloads() != 0) fail("payload corruption appeared during stress");
        }
    }

    // Final full diagnostic pass over every strong slot, weak table and payload.
    if (ok) {
        if (ops != TARGET_OPS) fail("allocation count mismatch");
        if (dangling_refs() != 0) fail("final dangling reference count is nonzero");
        if (corrupted_payloads() != 0) fail("final corrupted payload count is nonzero");
        if (pinned_moves() != 0) fail("runtime reports pinned moves");

        for (size_t i = 0; i < pin_ids.size(); ++i) {
            const ObjMeta* o = get_obj(pin_ids[i]);
            if (!o || o->addr != pin_addrs[i] || !o->pinned) fail("final pin verification failed");
        }

        for (int32_t anchor : anchor_ids) {
            const ObjMeta* a = get_obj(anchor);
            if (!a) { fail("anchor missing"); break; }
            for (int32_t child : a->fields) {
                if (child < 0) continue;
                const ObjMeta* c = get_obj(child);
                if (!c || !payload_ok(*c)) { fail("anchor reference/payload verification failed"); break; }
            }
        }

        for (uint32_t i = 0; i < LIVE_WEAK; ++i) {
            const WeakRef* w = weak_lookup(weak_names[i]);
            const ObjMeta* t = get_obj(weak_targets[i]);
            if (!w || !t || w->target != weak_targets[i] || w->addr != t->addr)
                fail("final live weak verification failed");
        }
        for (uint32_t i = LIVE_WEAK; i < WEAK_COUNT; ++i) {
            if (weak_get(weak_names[i]) != -1) fail("final dead weak was not cleared");
        }

        if (max_free_block() < 131072u) fail("compaction did not restore a large contiguous block");
    }

    const auto t1 = clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    uint64_t dangling = dangling_refs();
    uint64_t corrupted = corrupted_payloads();
    uint64_t rss = peak_rss_bytes();
    std::string digest = digest_hex();

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"seconds\":" << std::fixed << std::setprecision(6) << seconds
              << ",\"ops\":" << ops
              << ",\"live_objects\":" << live_objects()
              << ",\"used_bytes\":" << used_bytes()
              << ",\"free_bytes\":" << free_bytes()
              << ",\"max_free_block\":" << max_free_block()
              << ",\"gc_cycles\":" << gc_cycles()
              << ",\"compactions\":" << compactions()
              << ",\"pinned_moves\":" << pinned_moves()
              << ",\"dangling_refs\":" << dangling
              << ",\"corrupted_payloads\":" << corrupted
              << ",\"oom_false_positives\":" << oom_rejections()
              << ",\"pinned_objects\":" << pin_ids.size()
              << ",\"weak_refs\":" << WEAK_COUNT
              << ",\"barrier_patterns\":" << patterns
              << ",\"large_allocations\":" << large_allocs
              << ",\"chunks\":" << chunks
              << ",\"peak_rss_bytes\":" << rss
              << ",\"digest\":\"" << digest << "\"}\n";
    return ok ? 0 : 1;
}

int run_bench() {
    NaiveGC gc(2u * 1024u * 1024u);
    return gc.run_bench();
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string m = argv[1];
    if (m == "run" && argc >= 3) return run_script(argv[2]);
    if (m == "bench") return run_bench();
    return 2;
}
