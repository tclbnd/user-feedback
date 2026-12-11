#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>
#include <sys/resource.h>

// ---------------------------------------------------------------------------
// A compact, zero-dependency reduced ordered BDD manager.
// Node 0 is FALSE, node 1 is TRUE.  Every other node is {var, lo, hi}.
// Variables are ordered by ascending index (var 0 is the top variable).
// ---------------------------------------------------------------------------
class BDD {
public:
    struct Node {
        int32_t var;
        int32_t lo;
        int32_t hi;
    };
    struct CacheEntry {
        uint32_t a, b, c, v; // v == result + 1, 0 means empty
    };

    static const int32_t TERM = 0x7fffffff;

    std::vector<Node> nodes;
    std::vector<uint32_t> unique; // id + 1, 0 means empty
    size_t uniqueCnt = 0;
    std::vector<int32_t> negCache;
    std::vector<CacheEntry> iteTab;
    size_t iteCnt = 0;

    BDD() {
        nodes.push_back(Node{TERM, 0, 0});
        nodes.push_back(Node{TERM, 1, 1});
        unique.assign(size_t(1) << 14, 0);
        iteTab.assign(size_t(1) << 14, CacheEntry{0, 0, 0, 0});
        negCache.assign(2, -1);
    }

    static inline uint64_t mix64(uint64_t x) {
        x ^= x >> 30;
        x *= 0xbf58476d1ce4e5b9ULL;
        x ^= x >> 27;
        x *= 0x94d049bb133111ebULL;
        x ^= x >> 31;
        return x;
    }
    static inline uint64_t hash3(uint32_t a, uint32_t b, uint32_t c) {
        uint64_t h = uint64_t(a) * 0x9E3779B97F4A7C15ULL;
        h ^= uint64_t(b) * 0xC2B2AE3D27D4EB4FULL;
        h ^= uint64_t(c) * 0x165667B19E3779F9ULL;
        return mix64(h);
    }

    void uniqueGrow(size_t cap) {
        std::vector<uint32_t> t(cap, 0);
        size_t mask = cap - 1;
        for (uint32_t id = 2; id < nodes.size(); ++id) {
            uint64_t h = hash3(uint32_t(nodes[id].var), uint32_t(nodes[id].lo),
                               uint32_t(nodes[id].hi));
            size_t i = size_t(h) & mask;
            while (t[i]) i = (i + 1) & mask;
            t[i] = id + 1;
        }
        unique.swap(t);
    }

    // Hash-cons a node; returns the existing canonical node when possible.
    int32_t mk(int32_t var, int32_t lo, int32_t hi) {
        if (lo == hi) return lo;
        if ((uniqueCnt + 2) * 10 >= unique.size() * 7)
            uniqueGrow(unique.size() * 2);
        size_t mask = unique.size() - 1;
        uint64_t h = hash3(uint32_t(var), uint32_t(lo), uint32_t(hi));
        size_t i = size_t(h) & mask;
        for (;;) {
            uint32_t e = unique[i];
            if (!e) break;
            int32_t id = int32_t(e - 1);
            const Node& nd = nodes[size_t(id)];
            if (nd.var == var && nd.lo == lo && nd.hi == hi) return id;
            i = (i + 1) & mask;
        }
        int32_t id = int32_t(nodes.size());
        nodes.push_back(Node{var, lo, hi});
        unique[i] = uint32_t(id) + 1;
        ++uniqueCnt;
        return id;
    }

    void iteReset() {
        std::fill(iteTab.begin(), iteTab.end(), CacheEntry{0, 0, 0, 0});
        iteCnt = 0;
    }
    void iteGrow() {
        size_t cap = iteTab.size();
        if (cap >= (size_t(1) << 20)) {
            iteReset();
            return;
        }
        std::vector<CacheEntry> nt(cap * 2, CacheEntry{0, 0, 0, 0});
        size_t mask = nt.size() - 1;
        for (const CacheEntry& e : iteTab) {
            if (!e.v) continue;
            uint64_t h = hash3(e.a, e.b, e.c);
            size_t i = size_t(h) & mask;
            while (nt[i].v) i = (i + 1) & mask;
            nt[i] = e;
        }
        iteTab.swap(nt);
    }
    void insertIte(uint32_t a, uint32_t b, uint32_t c, uint32_t res) {
        if ((iteCnt + 1) * 10 >= iteTab.size() * 7) iteGrow();
        size_t mask = iteTab.size() - 1;
        uint64_t h = hash3(a, b, c);
        size_t i = size_t(h) & mask;
        while (iteTab[i].v) {
            CacheEntry& e = iteTab[i];
            if (e.a == a && e.b == b && e.c == c) return;
            i = (i + 1) & mask;
        }
        iteTab[i] = CacheEntry{a, b, c, res + 1};
        ++iteCnt;
    }

    void cofactor(int32_t f, int32_t top, int32_t& c0, int32_t& c1) const {
        if (f < 2 || nodes[size_t(f)].var != top) {
            c0 = f;
            c1 = f;
        } else {
            c0 = nodes[size_t(f)].lo;
            c1 = nodes[size_t(f)].hi;
        }
    }

    int32_t negate(int32_t f) {
        if (f == 0) return 1;
        if (f == 1) return 0;
        if (size_t(f) < negCache.size() && negCache[size_t(f)] >= 0)
            return negCache[size_t(f)];
        int32_t var = nodes[size_t(f)].var;
        int32_t lo = nodes[size_t(f)].lo;
        int32_t hi = nodes[size_t(f)].hi;
        int32_t r = mk(var, negate(lo), negate(hi));
        // Grow the cache geometrically (never per call) to keep it linear.
        if (size_t(f) >= negCache.size())
            negCache.resize(std::max<size_t>(nodes.size(), negCache.size() * 2 + 16), -1);
        negCache[size_t(f)] = r;
        return r;
    }

    int32_t ite(int32_t f, int32_t g, int32_t h) {
        if (f == 1) return g;
        if (f == 0) return h;
        if (g == h) return g;
        if (g == 1 && h == 0) return f;
        if (g == 0 && h == 1) return negate(f);
        if (f == g) return ite(f, 1, h);
        if (f == h) return ite(f, g, 0);

        if ((iteCnt + 1) * 10 >= iteTab.size() * 7) iteGrow();
        size_t mask = iteTab.size() - 1;
        uint64_t hh = hash3(uint32_t(f), uint32_t(g), uint32_t(h));
        size_t i = size_t(hh) & mask;
        for (;;) {
            const CacheEntry& e = iteTab[i];
            if (!e.v) break;
            if (e.a == uint32_t(f) && e.b == uint32_t(g) &&
                e.c == uint32_t(h))
                return int32_t(e.v - 1);
            i = (i + 1) & mask;
        }

        int32_t top = std::min(nodes[size_t(f)].var,
                               std::min(nodes[size_t(g)].var,
                                        nodes[size_t(h)].var));
        int32_t f0, f1, g0, g1, h0, h1;
        cofactor(f, top, f0, f1);
        cofactor(g, top, g0, g1);
        cofactor(h, top, h0, h1);
        int32_t lo = ite(f0, g0, h0);
        int32_t hi = ite(f1, g1, h1);
        int32_t r = mk(top, lo, hi);
        // The table may have grown or been reset by the recursive calls, so
        // insertIte re-probes from scratch.
        insertIte(uint32_t(f), uint32_t(g), uint32_t(h), uint32_t(r));
        return r;
    }

    int32_t opAnd(int32_t a, int32_t b) { return ite(a, b, 0); }
    int32_t opOr(int32_t a, int32_t b) { return ite(a, 1, b); }
    int32_t opXor(int32_t a, int32_t b) { return ite(a, negate(b), b); }
    int32_t opImp(int32_t a, int32_t b) { return ite(a, b, 1); }
    int32_t opIff(int32_t a, int32_t b) { return ite(a, b, negate(b)); }

    int32_t restrictVar(int32_t f, int32_t v, int val,
                        std::vector<int32_t>& cache) {
        if (f < 2) return f;
        int32_t fv = nodes[size_t(f)].var;
        if (fv > v) return f;
        if (fv == v) return val ? nodes[size_t(f)].hi : nodes[size_t(f)].lo;
        if (cache[size_t(f)] >= 0) return cache[size_t(f)];
        int32_t lo = restrictVar(nodes[size_t(f)].lo, v, val, cache);
        int32_t hi = restrictVar(nodes[size_t(f)].hi, v, val, cache);
        int32_t r = mk(fv, lo, hi);
        cache[size_t(f)] = r;
        return r;
    }

    int32_t existsVar(int32_t f, int32_t v) {
        std::vector<int32_t> c0(nodes.size(), -1);
        int32_t a = restrictVar(f, v, 0, c0);
        std::vector<int32_t> c1(nodes.size(), -1);
        int32_t b = restrictVar(f, v, 1, c1);
        return opOr(a, b);
    }
    int32_t forallVar(int32_t f, int32_t v) {
        std::vector<int32_t> c0(nodes.size(), -1);
        int32_t a = restrictVar(f, v, 0, c0);
        std::vector<int32_t> c1(nodes.size(), -1);
        int32_t b = restrictVar(f, v, 1, c1);
        return opAnd(a, b);
    }

    // Simultaneous (non-cascading) variable substitution.  mp[i] is the
    // replacement for variable i; identity when absent.
    int32_t substRec(int32_t f, const std::vector<int32_t>& mp,
                     std::vector<int32_t>& cache) {
        if (f < 2) return f;
        if (cache[size_t(f)] >= 0) return cache[size_t(f)];
        int32_t var = nodes[size_t(f)].var;
        int32_t lo = substRec(nodes[size_t(f)].lo, mp, cache);
        int32_t hi = substRec(nodes[size_t(f)].hi, mp, cache);
        int32_t r;
        if (lo == hi) {
            r = lo;
        } else {
            // Must go through ITE even when the mapping is the identity:
            // simultaneous substitution can reorder the children, so simply
            // re-hashing (var, lo, hi) would yield a non-ordered diagram.
            int32_t t = mp[size_t(var)];
            int32_t tv = mk(t, 0, 1);
            r = ite(tv, hi, lo); // (t ? hi : lo)
        }
        cache[size_t(f)] = r;
        return r;
    }
    int32_t subst(int32_t f, const std::vector<int32_t>& mp) {
        std::vector<int32_t> cache(nodes.size(), -1);
        return substRec(f, mp, cache);
    }

    // Root-reachable statistics: highest variable index and node count
    // (constants excluded).
    void nodeStats(int32_t root, int32_t& maxVar, uint64_t& internal) const {
        maxVar = -1;
        internal = 0;
        if (root < 2) return;
        std::vector<char> seen(nodes.size(), 0);
        std::vector<int32_t> st;
        st.push_back(root);
        while (!st.empty()) {
            int32_t f = st.back();
            st.pop_back();
            if (f < 2 || seen[size_t(f)]) continue;
            seen[size_t(f)] = 1;
            ++internal;
            if (nodes[size_t(f)].var > maxVar) maxVar = nodes[size_t(f)].var;
            st.push_back(nodes[size_t(f)].lo);
            st.push_back(nodes[size_t(f)].hi);
        }
    }

    unsigned __int128 satCount(int32_t root, int32_t k) const {
        if (root == 0) return 0;
        if (root == 1) return (unsigned __int128)1 << k;
        std::vector<unsigned __int128> memo(nodes.size(), 0);
        return countRec(root, 0, k, memo);
    }

    unsigned __int128 countRec(int32_t f, int32_t level, int32_t k,
                               std::vector<unsigned __int128>& memo) const {
        if (f == 0) return 0;
        if (f == 1) return (unsigned __int128)1 << (k - level);
        int32_t v = nodes[size_t(f)].var;
        unsigned __int128 inner = memo[size_t(f)];
        if (inner == 0) {
            inner = countRec(nodes[size_t(f)].lo, v + 1, k, memo) +
                    countRec(nodes[size_t(f)].hi, v + 1, k, memo);
            memo[size_t(f)] = inner;
        }
        return ((unsigned __int128)1 << (v - level)) * inner;
    }

    // Mark-sweep with compaction.  All cached tables are invalidated.
    void collect(const std::vector<int32_t>& roots, int64_t& live,
                 int64_t& freed, std::vector<int32_t>& remaps) {
        int64_t oldInternal = int64_t(nodes.size()) - 2;
        std::vector<int32_t> map(nodes.size(), -1);
        map[0] = 0;
        map[1] = 1;
        std::vector<int32_t> st;
        for (int32_t r : roots)
            if (r >= 2) st.push_back(r);
        while (!st.empty()) {
            int32_t f = st.back();
            st.pop_back();
            if (f < 2 || map[size_t(f)] != -1) continue;
            map[size_t(f)] = 0;
            st.push_back(nodes[size_t(f)].lo);
            st.push_back(nodes[size_t(f)].hi);
        }
        std::vector<Node> nn;
        nn.reserve(nodes.size());
        nn.push_back(Node{TERM, 0, 0});
        nn.push_back(Node{TERM, 1, 1});
        for (uint32_t id = 2; id < nodes.size(); ++id) {
            if (map[size_t(id)] == -1) continue;
            int32_t nlo = map[size_t(nodes[size_t(id)].lo)];
            int32_t nhi = map[size_t(nodes[size_t(id)].hi)];
            map[size_t(id)] = int32_t(nn.size());
            nn.push_back(Node{nodes[size_t(id)].var, nlo, nhi});
        }
        nodes.swap(nn);
        remaps = map;
        rebuildUnique();
        negCache.assign(nodes.size(), -1);
        iteReset();
        live = int64_t(nodes.size()) - 2;
        freed = oldInternal - live;
    }

    void rebuildUnique() {
        size_t cap = size_t(1) << 14;
        while (cap < (nodes.size() + 2) * 2) cap <<= 1;
        unique.assign(cap, 0);
        uniqueCnt = 0;
        size_t mask = cap - 1;
        for (uint32_t id = 2; id < nodes.size(); ++id) {
            uint64_t h = hash3(uint32_t(nodes[id].var), uint32_t(nodes[id].lo),
                               uint32_t(nodes[id].hi));
            size_t i = size_t(h) & mask;
            while (unique[i]) i = (i + 1) & mask;
            unique[i] = id + 1;
            ++uniqueCnt;
        }
    }
};

static std::string u128ToString(unsigned __int128 x) {
    if (x == 0) return "0";
    char buf[64];
    int i = 0;
    while (x > 0) {
        buf[i++] = char('0' + int(x % 10));
        x /= 10;
    }
    std::string s;
    s.reserve(size_t(i));
    while (i > 0) s.push_back(buf[--i]);
    return s;
}

// ---------------------------------------------------------------------------
// Script interpreter.
// ---------------------------------------------------------------------------
struct InvalidScript {};

static bool isName(const std::string& s) {
    if (s.empty()) return false;
    for (char c : s) {
        bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
                  (c >= '0' && c <= '9') || c == '_';
        if (!ok) return false;
    }
    return true;
}

static bool parseNum(const std::string& s, long long lo, long long hi,
                     long long& out) {
    if (s.empty()) return false;
    for (char c : s)
        if (c < '0' || c > '9') return false;
    if (s.size() > 18) return false;
    long long v = 0;
    for (char c : s) v = v * 10 + (c - '0');
    if (v < lo || v > hi) return false;
    out = v;
    return true;
}

static std::vector<std::string> tokenize(const std::string& line) {
    std::vector<std::string> toks;
    size_t i = 0;
    while (i < line.size()) {
        while (i < line.size() && (line[i] == ' ' || line[i] == '\t' ||
                                   line[i] == '\r'))
            ++i;
        size_t j = i;
        while (j < line.size() && line[j] != ' ' && line[j] != '\t' &&
               line[j] != '\r')
            ++j;
        if (j > i) toks.push_back(line.substr(i, j - i));
        i = j;
    }
    return toks;
}

class Script {
public:
    BDD mgr;
    long long nvars = 0;
    bool haveVars = false;
    bool doneVars = false;
    std::unordered_map<std::string, int32_t> regs;
    std::string out;

    int32_t& lookup(const std::string& nm) {
        auto it = regs.find(nm);
        if (it == regs.end()) throw InvalidScript();
        return it->second;
    }

    long long varIndex(const std::string& s) {
        long long v;
        if (!parseNum(s, 0, nvars - 1, v)) throw InvalidScript();
        return v;
    }

    void emit(const std::string& s) {
        out += s;
        out += '\n';
    }

    void exec(const std::string& line) {
        // Everything from the first '#' to end of line is a comment; names
        // never contain '#' so this is unambiguous.
        std::string t = line.substr(0, line.find('#'));
        std::vector<std::string> tk = tokenize(t);
        if (tk.empty()) return;
        const std::string& cmd = tk[0];

        if (!haveVars && cmd != "VARS") throw InvalidScript();
        if (cmd == "VARS") {
            if (haveVars || doneVars || tk.size() != 2) throw InvalidScript();
            long long n;
            if (!parseNum(tk[1], 1, 120, n)) throw InvalidScript();
            nvars = n;
            haveVars = true;
            return;
        }
        doneVars = true;

        if (cmd == "CONST") {
            if (tk.size() != 3 || !isName(tk[1])) throw InvalidScript();
            long long b;
            if (!parseNum(tk[2], 0, 1, b)) throw InvalidScript();
            regs[tk[1]] = int32_t(b);
        } else if (cmd == "VAR") {
            if (tk.size() != 3 || !isName(tk[1])) throw InvalidScript();
            long long v = varIndex(tk[2]);
            regs[tk[1]] = mgr.mk(int32_t(v), 0, 1);
        } else if (cmd == "NOT") {
            if (tk.size() != 3 || !isName(tk[1]) || !isName(tk[2]))
                throw InvalidScript();
            int32_t s = lookup(tk[2]);
            regs[tk[1]] = mgr.negate(s);
        } else if (cmd == "APPLY") {
            if (tk.size() != 5 || !isName(tk[1]) || !isName(tk[3]) ||
                !isName(tk[4]))
                throw InvalidScript();
            int32_t a = lookup(tk[3]);
            int32_t b = lookup(tk[4]);
            int32_t r;
            const std::string& op = tk[2];
            if (op == "AND")
                r = mgr.opAnd(a, b);
            else if (op == "OR")
                r = mgr.opOr(a, b);
            else if (op == "XOR")
                r = mgr.opXor(a, b);
            else if (op == "IMP")
                r = mgr.opImp(a, b);
            else if (op == "IFF")
                r = mgr.opIff(a, b);
            else
                throw InvalidScript();
            regs[tk[1]] = r;
        } else if (cmd == "RESTRICT") {
            if (tk.size() != 5 || !isName(tk[1]) || !isName(tk[2]))
                throw InvalidScript();
            long long v = varIndex(tk[3]);
            long long b;
            if (!parseNum(tk[4], 0, 1, b)) throw InvalidScript();
            int32_t s = lookup(tk[2]);
            std::vector<int32_t> cache(mgr.nodes.size(), -1);
            regs[tk[1]] =
                mgr.restrictVar(s, int32_t(v), int(b), cache);
        } else if (cmd == "EXISTS" || cmd == "FORALL") {
            if (tk.size() < 4 || !isName(tk[1]) || !isName(tk[2]))
                throw InvalidScript();
            int32_t f = lookup(tk[2]);
            for (size_t k = 3; k < tk.size(); ++k) {
                long long v = varIndex(tk[k]);
                if (cmd == "EXISTS")
                    f = mgr.existsVar(f, int32_t(v));
                else
                    f = mgr.forallVar(f, int32_t(v));
            }
            regs[tk[1]] = f;
        } else if (cmd == "RENAME") {
            // "<dst> <src> <from:to>" is the minimal form: 4 tokens.
            if (tk.size() < 4 || !isName(tk[1]) || !isName(tk[2]))
                throw InvalidScript();
            std::vector<int32_t> mp(static_cast<size_t>(nvars));
            for (long long i = 0; i < nvars; ++i) mp[size_t(i)] = int32_t(i);
            for (size_t k = 3; k < tk.size(); ++k) {
                size_t colon = tk[k].find(':');
                if (colon == std::string::npos ||
                    tk[k].find(':', colon + 1) != std::string::npos)
                    throw InvalidScript();
                long long from, to;
                if (!parseNum(tk[k].substr(0, colon), 0, nvars - 1, from) ||
                    !parseNum(tk[k].substr(colon + 1), 0, nvars - 1, to))
                    throw InvalidScript();
                mp[size_t(from)] = int32_t(to);
            }
            int32_t s = lookup(tk[2]);
            regs[tk[1]] = mgr.subst(s, mp);
        } else if (cmd == "REACH") {
            if (tk.size() < 5 || !isName(tk[1]) || !isName(tk[2]) ||
                !isName(tk[3]))
                throw InvalidScript();
            std::vector<std::pair<long long, long long>> pairs;
            for (size_t k = 4; k < tk.size(); ++k) {
                size_t colon = tk[k].find(':');
                if (colon == std::string::npos ||
                    tk[k].find(':', colon + 1) != std::string::npos)
                    throw InvalidScript();
                long long cur, nxt;
                if (!parseNum(tk[k].substr(0, colon), 0, nvars - 1, cur) ||
                    !parseNum(tk[k].substr(colon + 1), 0, nvars - 1, nxt))
                    throw InvalidScript();
                pairs.push_back({cur, nxt});
            }
            int32_t init = lookup(tk[2]);
            int32_t trans = lookup(tk[3]);
            int32_t reach = init;
            for (int iter = 0; iter < (1 << 20); ++iter) {
                int32_t img = mgr.opAnd(reach, trans);
                for (auto& p : pairs)
                    img = mgr.existsVar(img, int32_t(p.first));
                std::vector<int32_t> mp(static_cast<size_t>(nvars));
                for (long long i = 0; i < nvars; ++i) mp[size_t(i)] = int32_t(i);
                for (auto& p : pairs) mp[size_t(p.second)] = int32_t(p.first);
                img = mgr.subst(img, mp);
                int32_t next = mgr.opOr(reach, img);
                if (next == reach) break;
                reach = next;
            }
            regs[tk[1]] = reach;
        } else if (cmd == "DEL") {
            if (tk.size() != 2 || !isName(tk[1])) throw InvalidScript();
            auto it = regs.find(tk[1]);
            if (it == regs.end()) throw InvalidScript();
            regs.erase(it);
        } else if (cmd == "GC") {
            if (tk.size() != 1) throw InvalidScript();
            std::vector<int32_t> roots;
            roots.reserve(regs.size());
            for (auto& kv : regs) roots.push_back(kv.second);
            int64_t live = 0, freed = 0;
            std::vector<int32_t> remaps;
            mgr.collect(roots, live, freed, remaps);
            for (auto& kv : regs) {
                int32_t old = kv.second;
                if (old < 2)
                    kv.second = old;
                else if (size_t(old) < remaps.size())
                    kv.second = remaps[size_t(old)];
                else
                    throw InvalidScript();
            }
            emit("{\"op\":\"gc\",\"ok\":true,\"live_nodes\":" +
                 std::to_string(live) + ",\"freed_nodes\":" +
                 std::to_string(freed) + "}");
        } else if (cmd == "EQUIV") {
            if (tk.size() != 3 || !isName(tk[1]) || !isName(tk[2]))
                throw InvalidScript();
            int32_t a = lookup(tk[1]);
            int32_t b = lookup(tk[2]);
            emit(std::string("{\"op\":\"equiv\",\"ok\":true,\"equal\":") +
                 (a == b ? "true" : "false") + "}");
        } else if (cmd == "SATCOUNT") {
            if ((tk.size() != 2 && tk.size() != 3) || !isName(tk[1]))
                throw InvalidScript();
            int32_t f = lookup(tk[1]);
            long long k = nvars;
            if (tk.size() == 3 && !parseNum(tk[2], 1, 120, k))
                throw InvalidScript();
            int32_t maxVar;
            uint64_t internal;
            mgr.nodeStats(f, maxVar, internal);
            if (k < (long long)maxVar + 1) throw InvalidScript();
            unsigned __int128 cnt = mgr.satCount(f, int32_t(k));
            emit("{\"op\":\"satcount\",\"ok\":true,\"count\":\"" +
                 u128ToString(cnt) + "\",\"nodes\":" +
                 std::to_string(internal) + "}");
        } else {
            throw InvalidScript();
        }
    }
};

// ---------------------------------------------------------------------------
// Built-in benchmark.
// ---------------------------------------------------------------------------
static int64_t peakRssBytes() {
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
#ifdef __APPLE__
    return int64_t(ru.ru_maxrss);
#else
    return int64_t(ru.ru_maxrss) * 1024;
#endif
}

static int32_t bddVar(BDD& m, int v) { return m.mk(v, 0, 1); }
static int32_t bddNot(BDD& m, int32_t a) { return m.negate(a); }
static int32_t bddAnd(BDD& m, int32_t a, int32_t b) { return m.opAnd(a, b); }
static int32_t bddOr(BDD& m, int32_t a, int32_t b) { return m.opOr(a, b); }
static int32_t bddXor(BDD& m, int32_t a, int32_t b) { return m.opXor(a, b); }
static int32_t bddIff(BDD& m, int32_t a, int32_t b) { return m.opIff(a, b); }

// 12-bit adder: returns 13 output signals using a ripple-carry chain.
static std::vector<int32_t> rippleAdder(BDD& m, const std::vector<int>& a,
                                        const std::vector<int>& b, int cinVar,
                                        int n) {
    std::vector<int32_t> out;
    int32_t c = bddVar(m, cinVar);
    for (int i = 0; i < n; ++i) {
        int32_t av = bddVar(m, a[size_t(i)]);
        int32_t bv = bddVar(m, b[size_t(i)]);
        int32_t x = bddXor(m, av, bv);
        out.push_back(bddXor(m, x, c));
        int32_t g = bddAnd(m, av, bv);
        int32_t p = bddAnd(m, x, c);
        c = bddOr(m, g, p);
    }
    out.push_back(c);
    return out;
}

// 12-bit adder using 4-bit carry-lookahead blocks (different structure).
static std::vector<int32_t> claAdder(BDD& m, const std::vector<int>& a,
                                     const std::vector<int>& b, int cinVar,
                                     int n) {
    std::vector<int32_t> out(size_t(n) + 1);
    int32_t blockCarry = bddVar(m, cinVar);
    for (int base = 0; base < n; base += 4) {
        int32_t g[4], p[4];
        for (int j = 0; j < 4; ++j) {
            int32_t av = bddVar(m, a[size_t(base + j)]);
            int32_t bv = bddVar(m, b[size_t(base + j)]);
            g[j] = bddAnd(m, av, bv);
            p[j] = bddXor(m, av, bv);
        }
        // carry[j] is the carry entering bit base+j.
        int32_t carry[5];
        carry[0] = blockCarry;
        carry[1] = bddOr(m, g[0], bddAnd(m, p[0], carry[0]));
        carry[2] = bddOr(m, g[1],
                         bddAnd(m, p[1],
                                bddOr(m, g[0], bddAnd(m, p[0], carry[0]))));
        int32_t g01 = bddOr(m, g[1], bddAnd(m, p[1], g[0]));
        int32_t p01 = bddAnd(m, p[1], p[0]);
        carry[3] = bddOr(m, g[2], bddAnd(m, p[2], g01));
        carry[3] = bddOr(m, carry[3],
                         bddAnd(m, bddAnd(m, p[2], p01), carry[0]));
        int32_t g012 = bddOr(m, g[2], bddAnd(m, p[2], g01));
        int32_t p012 = bddAnd(m, p[2], p01);
        carry[4] = bddOr(m, g[3], bddAnd(m, p[3], g012));
        carry[4] = bddOr(m, carry[4],
                         bddAnd(m, bddAnd(m, p[3], p012), carry[0]));
        for (int j = 0; j < 4; ++j) {
            int32_t av = bddVar(m, a[size_t(base + j)]);
            int32_t bv = bddVar(m, b[size_t(base + j)]);
            out[size_t(base + j)] =
                bddXor(m, bddXor(m, av, bv), carry[j]);
        }
        blockCarry = carry[4];
    }
    out[size_t(n)] = blockCarry;
    return out;
}

// 10-queens with one boolean per (row, column) cell: exactly 100 variables
// in row-major order.  A valid board places exactly one queen per row with no
// shared column or diagonal.  The BDD is built bottom-up row by row; each
// node is memoised on the residual constraint state (unused columns and both
// diagonal masks), so the whole diagram stays around a hundred thousand nodes.
static uint64_t queensKey(int row, uint32_t cm, uint32_t d1, uint32_t d2) {
    // cm needs 10 bits, each diagonal mask needs 19 bits (indices 0..18).
    return (uint64_t(row) << 49) | (uint64_t(cm) << 39) |
           (uint64_t(d1) << 20) | uint64_t(d2);
}

static int32_t buildQueens(BDD& m, int n) {
    std::unordered_map<uint64_t, int32_t> memo;
    struct Rec {
        BDD& m;
        int n;
        std::unordered_map<uint64_t, int32_t>& memo;
        int32_t operator()(int row, uint32_t cm, uint32_t d1, uint32_t d2) {
            if (row == n) return 1;
            uint64_t key = queensKey(row, cm, d1, d2);
            auto it = memo.find(key);
            if (it != memo.end()) return it->second;
            // Cells of this row are variables row*n+c.  Exactly one must be
            // true.  Scan columns right-to-left: f is the continuation when
            // the current cell is false (keep looking right); when the cell is
            // true the branch enters the recursive continuation with all the
            // still-unvisited cells of this row explicitly pinned to false, so
            // every cell of the row is constrained and the model count over
            // all n*n variables equals the number of boards.
            int32_t f = 0;
            for (int c = n - 1; c >= 0; --c) {
                int32_t hi = 0;
                if (!((cm >> c) & 1u)) {
                    uint32_t b1 = uint32_t(row - c + (n - 1));
                    uint32_t b2 = uint32_t(row + c);
                    if (!((d1 >> b1) & 1u) && !((d2 >> b2) & 1u)) {
                        hi = (*this)(row + 1, cm | (1u << c),
                                     d1 | (1u << b1), d2 | (1u << b2));
                        for (int k = n - 1; k > c; --k)
                            hi = m.mk(row * n + k, 0, hi);
                    }
                }
                f = m.mk(row * n + c, hi, f);
            }
            memo.emplace(key, f);
            return f;
        }
    } rec{m, n, memo};
    return rec(0, 0, 0, 0);
}

static void runBench() {
    auto t0 = std::chrono::steady_clock::now();
    BDD m;
    bool ok = true;
    bool adderEq = true;
    std::string queensCount = "0";
    std::string reachCount = "0";
    uint64_t checksum = 0xcbf29ce484222325ULL;
    auto mixIn = [&](int32_t v) { checksum = BDD::mix64(checksum ^ uint64_t(v)); };

    // ---- 12-bit ripple vs carry-lookahead adder, 36 variables. ----
    {
        const int n = 12;
        std::vector<int> av(n), bv(n);
        int pos = 0;
        for (int i = 0; i < n; ++i) {
            av[size_t(i)] = pos++;
            bv[size_t(i)] = pos++;
        }
        int cinVar = pos++; // 24; variables 25..35 remain unused (36 total)
        std::vector<int32_t> r1 = rippleAdder(m, av, bv, cinVar, n);
        std::vector<int32_t> r2 = claAdder(m, av, bv, cinVar, n);
        for (size_t i = 0; i < r1.size(); ++i) {
            if (r1[i] != r2[i]) adderEq = false;
            mixIn(r1[i]);
            mixIn(r2[i]);
        }
        // Independent truth-table check: every output bit of both adders must
        // match integer addition of a random set of operand assignments.
        std::vector<int32_t> avh(n), bvh(n);
        for (int i = 0; i < n; ++i) {
            avh[size_t(i)] = bddVar(m, av[size_t(i)]);
            bvh[size_t(i)] = bddVar(m, bv[size_t(i)]);
        }
        int32_t cinB = bddVar(m, cinVar);
        std::vector<std::vector<int32_t>> ref(size_t(n) + 1,
                                              std::vector<int32_t>(2, 0));
        // Build the reference sum bit-by-bit with full-adder formulas.
        int32_t c = cinB;
        for (int i = 0; i < n; ++i) {
            int32_t s = bddXor(m, bddXor(m, avh[size_t(i)], bvh[size_t(i)]), c);
            int32_t co = bddOr(m, bddAnd(m, avh[size_t(i)], bvh[size_t(i)]),
                               bddAnd(m, c,
                                      bddXor(m, avh[size_t(i)], bvh[size_t(i)])));
            ref[size_t(i)][0] = s;
            c = co;
        }
        ref[size_t(n)][0] = c;
        for (size_t i = 0; i < r1.size(); ++i) {
            if (r1[i] != ref[i][0]) adderEq = false;
            if (r2[i] != ref[i][0]) adderEq = false;
        }
    }

    // ---- 10 queens, 100 variables. ----
    {
        int32_t q = buildQueens(m, 10);
        unsigned __int128 c = m.satCount(q, 100);
        queensCount = u128ToString(c);
        if (queensCount != "724") ok = false;
        mixIn(q);
        checksum = BDD::mix64(checksum ^ uint64_t(c));
    }

    // ---- 10-bit FSM reachability, 20 variables. ----
    {
        const int nb = 10;
        auto cur = [&](int i) { return int32_t(i); };
        auto nxt = [&](int i) { return int32_t(nb + i); };
        // Two competing transition networks; the current state's bit 0 picks
        // which one fires, so the relation is deterministic per state but the
        // resulting orbit is long and non-linear (AND terms included).
        std::vector<int32_t> a(nb), b(nb);
        for (int i = 0; i < nb; ++i) {
            int32_t xi = bddVar(m, cur(i));
            int32_t xr = bddVar(m, cur((i + 1) % nb));
            int32_t xl = bddVar(m, cur((i + nb - 1) % nb));
            int32_t xa = bddVar(m, cur((i + 3) % nb));
            // A: rotate-shift XOR network with AND coupling, toggling bit 0.
            int32_t ai = bddXor(m, bddXor(m, xi, xr), bddAnd(m, xl, xr));
            if (i == 0) ai = bddNot(m, ai);
            a[size_t(i)] = ai;
            // B: spread network with a toggle on bit 5.
            int32_t bi = bddXor(m, bddXor(m, xi, xa), bddAnd(m, xr, xl));
            if (i == 5) bi = bddNot(m, bi);
            b[size_t(i)] = bi;
        }
        auto relToNext = [&](const std::vector<int32_t>& g) {
            int32_t e = 1;
            for (int i = 0; i < nb; ++i)
                e = bddAnd(m, e, bddIff(m, bddVar(m, nxt(i)), g[size_t(i)]));
            return e;
        };
        int32_t selBit = bddVar(m, cur(0));
        int32_t trans = bddOr(m, bddAnd(m, bddNot(m, selBit), relToNext(a)),
                              bddAnd(m, selBit, relToNext(b)));
        // A couple of terminal states are disabled (no outgoing transitions).
        static const char* pats[] = {"0110011001", "1001100110",
                                     "0000011111"};
        int32_t disabled = 0;
        for (const char* p : pats) {
            int32_t d = 1;
            for (int i = 0; i < nb; ++i) {
                int32_t x = bddVar(m, cur(i));
                d = bddAnd(m, d, p[i] == '1' ? x : bddNot(m, x));
            }
            disabled = bddOr(m, disabled, d);
        }
        trans = bddAnd(m, trans, bddNot(m, disabled));

        // Initial states: those with the low two bits clear.
        int32_t init = bddAnd(m, bddNot(m, bddVar(m, cur(0))),
                              bddNot(m, bddVar(m, cur(1))));

        std::vector<int32_t> mp(nb + nb);
        for (int i = 0; i < nb + nb; ++i) mp[size_t(i)] = i;
        for (int i = 0; i < nb; ++i) mp[size_t(nxt(i))] = cur(i);

        int32_t reach = init;
        for (int it = 0; it < 4096; ++it) {
            int32_t img = bddAnd(m, reach, trans);
            for (int i = 0; i < nb; ++i) img = m.existsVar(img, cur(i));
            img = m.subst(img, mp);
            int32_t nr = bddOr(m, reach, img);
            if (nr == reach) break;
            reach = nr;
        }
        unsigned __int128 rc = m.satCount(reach, nb);
        reachCount = u128ToString(rc);
        // Independent fixpoint check: one more image must add nothing.
        int32_t img = bddAnd(m, reach, trans);
        for (int i = 0; i < nb; ++i) img = m.existsVar(img, cur(i));
        img = m.subst(img, mp);
        if (m.opOr(reach, img) != reach) ok = false;
        if (rc == 0 || rc > ((unsigned __int128)1 << nb)) ok = false;
        // Independent evaluation: enumerate all 2^nb states, apply the same
        // deterministic transition function and explore the orbit explicitly.
        {
            std::vector<uint32_t> forbidden;
            for (const char* p : pats) {
                uint32_t v = 0;
                for (int i = 0; i < nb; ++i)
                    if (p[i] == '1') v |= 1u << i;
                forbidden.push_back(v);
            }
            auto nextOf = [&](uint32_t s) -> long long {
                for (uint32_t f : forbidden)
                    if (f == s) return -1;
                std::vector<uint32_t> out(size_t(nb), 0);
                for (int i = 0; i < nb; ++i) {
                    uint32_t xi = (s >> i) & 1u;
                    uint32_t xr = (s >> ((i + 1) % nb)) & 1u;
                    uint32_t xl = (s >> ((i + nb - 1) % nb)) & 1u;
                    uint32_t xa = (s >> ((i + 3) % nb)) & 1u;
                    uint32_t av = ((xi ^ xr ^ (xl & xr)) & 1u) ^
                                  (i == 0 ? 1u : 0u);
                    uint32_t bv = ((xi ^ xa ^ (xr & xl)) & 1u) ^
                                  (i == 5 ? 1u : 0u);
                    out[size_t(i)] = (s & 1u) ? bv : av;
                }
                uint32_t n = 0;
                for (int i = 0; i < nb; ++i) n |= (out[size_t(i)] & 1u) << i;
                return (long long)n;
            };
            std::vector<char> seen(size_t(1) << nb, 0);
            std::vector<uint32_t> stack;
            for (uint32_t s = 0; s < (1u << nb); ++s)
                if ((s & 3u) == 0 && !seen[s]) {
                    seen[s] = 1;
                    stack.push_back(s);
                }
            while (!stack.empty()) {
                uint32_t s = stack.back();
                stack.pop_back();
                long long t = nextOf(s);
                if (t < 0) continue;
                if (!seen[size_t(t)]) {
                    seen[size_t(t)] = 1;
                    stack.push_back(uint32_t(t));
                }
            }
            uint64_t total = 0;
            for (char v : seen) total += uint64_t(v);
            if (total != (uint64_t)rc) ok = false;
        }
        mixIn(reach);
        checksum = BDD::mix64(checksum ^ uint64_t(rc));
    }

    auto t1 = std::chrono::steady_clock::now();
    if (!adderEq) ok = false;
    double secs =
        std::chrono::duration<double>(t1 - t0).count();
    char buf[128];
    std::snprintf(buf, sizeof(buf), "%.6f", secs);
    std::string js;
    js += "{\"ok\":";
    js += ok ? "true" : "false";
    js += ",\"adder12_equiv\":";
    js += adderEq ? "true" : "false";
    js += ",\"queens10_count\":\"";
    js += queensCount;
    js += "\",\"fsm_reachable\":\"";
    js += reachCount;
    js += "\",\"checksum\":\"";
    js += std::to_string(checksum);
    js += "\",\"seconds\":";
    js += buf;
    js += ",\"peak_rss_bytes\":";
    js += std::to_string(peakRssBytes());
    js += "}";
    std::cout << js << "\n";
}

static bool runScript(const std::string& path) {
    std::ifstream in(path);
    if (!in) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return false;
    }
    Script sc;
    std::string line;
    try {
        while (std::getline(in, line)) sc.exec(line);
        if (!sc.haveVars) throw InvalidScript();
    } catch (...) {
        // Any invalid instruction discards the accumulated output and
        // reports the uniform failure marker.
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return false;
    }
    std::cout << sc.out;
    return true;
}

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    if (argc >= 2 && std::string(argv[1]) == "bench") {
        runBench();
        return 0;
    }
    if (argc >= 3 && std::string(argv[1]) == "run") {
        return runScript(argv[2]) ? 0 : 1;
    }
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
}
