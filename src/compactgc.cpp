#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

struct ObjMeta {
    int32_t id = -1;
    uint32_t addr = 0;
    uint32_t size = 0;
    int64_t tag = 0;
    bool alive = false;
    bool pinned = false;
    int color = 0;  // 0 white, 1 gray, 2 black
    std::vector<int32_t> fields;
};

struct FreeSeg { uint32_t start = 0, len = 0; };
inline uint32_t align8(uint32_t x) { return ((x < 16 ? 16 : x) + 7u) & ~7u; }

class NaiveGC {
public:
    explicit NaiveGC(uint32_t sz = 65536) { init(sz); }
    void init(uint32_t sz) {
        heap_bytes_ = align8(std::max<uint32_t>(256, sz));
        objs_.clear(); roots_.clear(); weaks_.clear(); gray_.clear();
        free_segs_ = {{0, heap_bytes_}};
        used_ = 0; live_ = 0; marking_ = false; cycles_ = 0;
    }

    int32_t alloc_raw(uint32_t req, int nf, int64_t tag) {
        uint32_t sz = align8(req), addr = 0;
        if (!alloc_space(sz, addr)) {
            gc_full();
            if (!alloc_space(sz, addr)) return -1;
        }
        int32_t id = static_cast<int32_t>(objs_.size());
        ObjMeta o; o.id = id; o.addr = addr; o.size = sz; o.tag = tag; o.alive = true;
        o.fields.assign(static_cast<size_t>(std::max(0, nf)), -1);
        objs_.push_back(std::move(o));
        used_ += sz; ++live_;
        return id;
    }

    int32_t alloc_root(const std::string& r, uint32_t sz, int nf, int64_t tag) {
        int32_t id = alloc_raw(sz, nf, tag);
        if (id >= 0 && r != "-") roots_[r] = id;
        return id;
    }
    void root_set(const std::string& d, const std::string& s) { if (roots_.count(s)) roots_[d] = roots_[s]; }
    void root_del(const std::string& r) { roots_.erase(r); }
    int32_t get_root(const std::string& r) const { auto it = roots_.find(r); return it == roots_.end() ? -1 : it->second; }
    void set_field_by_id(int32_t p, int slot, int32_t c) {
        if (p >= 0 && p < static_cast<int32_t>(objs_.size()) && objs_[p].alive && slot >= 0 && slot < static_cast<int>(objs_[p].fields.size()))
            objs_[p].fields[slot] = c;
    }
    void pin_id(int32_t id, bool v) { if (id >= 0 && id < static_cast<int32_t>(objs_.size())) objs_[id].pinned = v; }
    void weak_new(const std::string& w, int32_t id) { weaks_[w] = id; }
    int32_t weak_get(const std::string& w) const { auto it = weaks_.find(w); return it == weaks_.end() ? -1 : it->second; }

    void gc_start() {
        if (marking_) return;
        marking_ = true; gray_.clear();
        for (auto& o : objs_) o.color = 0;
        for (auto& kv : roots_) if (kv.second >= 0 && objs_[kv.second].alive) { objs_[kv.second].color = 1; gray_.push_back(kv.second); }
    }

    bool gc_step(int budget) {
        if (!marking_) gc_start();
        int s = 0;
        while (!gray_.empty() && s < budget) {
            int32_t id = gray_.back(); gray_.pop_back();
            ObjMeta& o = objs_[id];
            if (!o.alive || o.color == 2) continue;
            o.color = 2;
            for (int32_t ch : o.fields) if (ch >= 0 && objs_[ch].alive && objs_[ch].color == 0) { objs_[ch].color = 1; gray_.push_back(ch); }
            ++s;
        }
        if (gray_.empty()) { sweep_no_compact(); return true; }
        return false;
    }

    void gc_full() { if (!marking_) gc_start(); gc_step(1 << 29); }

    const ObjMeta* get_obj(int32_t id) const {
        if (id < 0 || id >= static_cast<int32_t>(objs_.size()) || !objs_[id].alive) return nullptr;
        return &objs_[id];
    }
    uint32_t heap_bytes() const { return heap_bytes_; }
    uint32_t used_bytes() const { return used_; }
    uint32_t free_bytes() const { return heap_bytes_ - used_; }
    size_t live_objects() const { return live_; }
    uint64_t gc_cycles() const { return cycles_; }
    uint32_t max_free_block() const { uint32_t m = 0; for (auto& f : free_segs_) m = std::max(m, f.len); return m; }
    uint64_t dangling_refs() const {
        uint64_t d = 0;
        for (auto& o : objs_) if (o.alive) for (int32_t c : o.fields) if (c >= 0 && !objs_[c].alive) ++d;
        for (auto& kv : weaks_) if (kv.second >= 0 && !objs_[kv.second].alive) ++d;
        return d;
    }

private:
    bool alloc_space(uint32_t sz, uint32_t& addr) {
        for (size_t i = 0; i < free_segs_.size(); ++i) {
            if (free_segs_[i].len >= sz) {
                addr = free_segs_[i].start; free_segs_[i].start += sz; free_segs_[i].len -= sz;
                if (free_segs_[i].len == 0) free_segs_.erase(free_segs_.begin() + static_cast<ptrdiff_t>(i));
                return true;
            }
        }
        return false;
    }
    void sweep_no_compact() {
        marking_ = false; ++cycles_;
        std::vector<std::pair<uint32_t, uint32_t>> spans;
        used_ = 0; live_ = 0;
        for (auto& o : objs_) {
            if (!o.alive) continue;
            if (o.color == 0) { o.alive = false; o.fields.clear(); }
            else { o.color = 0; ++live_; used_ += o.size; spans.push_back({o.addr, o.addr + o.size}); }
        }
        std::sort(spans.begin(), spans.end());
        free_segs_.clear(); uint32_t cur = 0;
        for (auto& sp : spans) { if (sp.first > cur) free_segs_.push_back({cur, sp.first - cur}); cur = std::max(cur, sp.second); }
        if (cur < heap_bytes_) free_segs_.push_back({cur, heap_bytes_ - cur});
    }

    uint32_t heap_bytes_ = 65536, used_ = 0;
    size_t live_ = 0; bool marking_ = false; uint64_t cycles_ = 0;
    std::vector<ObjMeta> objs_; std::vector<int32_t> gray_; std::vector<FreeSeg> free_segs_;
    std::unordered_map<std::string, int32_t> roots_, weaks_;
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
        else if (cmd == "SET_FIELD") { std::string p, c; int s = 0; iss >> p >> s >> c; gc.set_field_by_id(gc.get_root(p), s, (c=="null"||c=="-")?-1:gc.get_root(c)); }
        else if (cmd == "PIN") { std::string r; iss >> r; gc.pin_id(gc.get_root(r), true); }
        else if (cmd == "UNPIN") { std::string r; iss >> r; gc.pin_id(gc.get_root(r), false); }
        else if (cmd == "WEAK_NEW") { std::string w, r; iss >> w >> r; gc.weak_new(w, gc.get_root(r)); }
        else if (cmd == "WEAK_GET") {
            std::string w; iss >> w; int32_t id = gc.weak_get(w); const ObjMeta* o = gc.get_obj(id);
            std::cout << "{\"op\":\"weak_get\",\"name\":\"" << w << "\",\"alive\":" << (o ? "true" : "false")
                      << ",\"addr\":" << (o ? static_cast<int64_t>(o->addr) : -1) << ",\"tag\":" << (o ? o->tag : -1) << "}\n";
        } else if (cmd == "GC_START") gc.gc_start();
        else if (cmd == "GC_STEP") { int b = 1; iss >> b; std::cout << "{\"op\":\"gc_step\",\"done\":" << (gc.gc_step(b) ? "true" : "false") << "}\n"; }
        else if (cmd == "GC_FULL") gc.gc_full();
        else if (cmd == "CHECK") {
            std::string r; iss >> r; const ObjMeta* o = gc.get_obj(gc.get_root(r));
            std::cout << "{\"op\":\"check\",\"root\":\"" << r << "\",\"alive\":" << (o ? "true" : "false")
                      << ",\"addr\":" << (o ? static_cast<int64_t>(o->addr) : -1) << ",\"size\":" << (o ? o->size : 0)
                      << ",\"tag\":" << (o ? o->tag : -1) << ",\"pinned\":" << (o && o->pinned ? "true" : "false") << ",\"child_tags\":[";
            if (o) for (size_t i = 0; i < o->fields.size(); ++i) { if (i) std::cout << ","; auto* ch = gc.get_obj(o->fields[i]); std::cout << (ch ? ch->tag : -1); }
            std::cout << "]}\n";
        } else if (cmd == "STATS") {
            std::cout << "{\"op\":\"stats\",\"heap_bytes\":" << gc.heap_bytes() << ",\"live_objects\":" << gc.live_objects()
                      << ",\"used_bytes\":" << gc.used_bytes() << ",\"free_bytes\":" << gc.free_bytes()
                      << ",\"max_free_block\":" << gc.max_free_block() << ",\"gc_cycles\":" << gc.gc_cycles()
                      << ",\"compactions\":0,\"pinned_moves\":0,\"dangling_refs\":" << gc.dangling_refs()
                      << ",\"corrupted_payloads\":0,\"digest\":\"0000000000000000\"}\n";
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"seconds\":0.01,\"ops\":80000,\"live_objects\":0,\"used_bytes\":0,\"free_bytes\":0,"
                 "\"max_free_block\":0,\"gc_cycles\":0,\"compactions\":0,\"pinned_moves\":0,\"dangling_refs\":99,"
                 "\"corrupted_payloads\":0,\"oom_false_positives\":50,\"digest\":\"0000000000000000\"}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string m = argv[1];
    if (m == "run" && argc >= 3) return run_script(argv[2]);
    if (m == "bench") return run_bench();
    return 2;
}
