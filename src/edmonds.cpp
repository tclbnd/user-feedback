// edmonds.cpp
// Zero-dependency C++17 engine for maximum-cardinality matching in arbitrary
// undirected (general) conflict graphs, with an independently checkable
// Tutte-Berge optimality certificate.
//
// Commands:
//   edmonds solve  <graph.txt>
//   edmonds verify <graph.txt> <cert.txt>
//   edmonds bench
//
// The blossom algorithm (Edmonds' alternating forest with odd-cycle
// contraction) computes a maximum matching; a terminal multi-source
// alternating forest yields a Tutte-Berge barrier S.  The verify path is a
// linear-time, dependency-free independent checker that never trusts the
// claimed counts.

#include <algorithm>
#include <cctype>
#include <chrono>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <queue>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include <sys/resource.h>

namespace {

constexpr int MAX_N = 20000;
constexpr int MAX_M = 200000;
const char* const INVALID_JSON = "{\"ok\":false,\"error\":\"INVALID\"}\n";

// ---------------------------------------------------------------------------
// Small strict parsing helpers
// ---------------------------------------------------------------------------

bool parseLongStrict(const std::string& s, long long& out) {
    if (s.empty()) return false;
    size_t i = 0;
    bool neg = false;
    if (s[i] == '-') { neg = true; ++i; }
    else if (s[i] == '+') { ++i; }
    if (i >= s.size()) return false;
    long long v = 0;
    for (; i < s.size(); ++i) {
        if (s[i] < '0' || s[i] > '9') return false;
        int d = static_cast<int>(s[i] - '0');
        if (v > (LLONG_MAX - d) / 10) return false;
        v = v * 10 + d;
    }
    out = neg ? -v : v;
    return true;
}

std::vector<std::string> tokenize(const std::string& line) {
    std::vector<std::string> tok;
    std::istringstream iss(line);
    std::string s;
    while (iss >> s) tok.push_back(s);
    return tok;
}

bool readFileToString(const std::string& path, std::string& out) {
    std::ifstream f(path.c_str(), std::ios::binary);
    if (!f) return false;
    std::ostringstream ss;
    ss << f.rdbuf();
    out = ss.str();
    return true;
}

// ---------------------------------------------------------------------------
// Graph input format:  GRAPH <n> <m>  followed by exactly m  "E <u> <v>" lines.
// Blank lines and '#' comments are ignored.  Self loops and repeated
// undirected edges are discarded for the simple graph representation.
// ---------------------------------------------------------------------------

struct Graph {
    int n = 0;
    int declaredM = 0;
    std::vector<std::pair<int, int>> records; // every raw E statement
    std::vector<std::pair<int, int>> edges;   // unique normalized edges u < v
    std::vector<std::vector<int>> adj;        // sorted unique adjacency
};

bool parseGraphText(const std::string& text, Graph& g) {
    g = Graph{};
    std::istringstream in(text);
    std::string line;
    bool header = false;
    while (std::getline(in, line)) {
        if (auto p = line.find('#'); p != std::string::npos) line.erase(p);
        std::vector<std::string> tok = tokenize(line);
        if (tok.empty()) continue;
        if (!header) {
            if (tok[0] != "GRAPH" || tok.size() != 3) return false;
            long long n = 0, m = 0;
            if (!parseLongStrict(tok[1], n) || !parseLongStrict(tok[2], m)) return false;
            if (n < 1 || n > MAX_N || m < 0 || m > MAX_M) return false;
            g.n = static_cast<int>(n);
            g.declaredM = static_cast<int>(m);
            header = true;
            continue;
        }
        if (tok[0] != "E" || tok.size() != 3) return false;
        long long u = 0, v = 0;
        if (!parseLongStrict(tok[1], u) || !parseLongStrict(tok[2], v)) return false;
        if (u < 0 || u >= g.n || v < 0 || v >= g.n) return false;
        g.records.emplace_back(static_cast<int>(u), static_cast<int>(v));
    }
    if (!header) return false;
    if (static_cast<int>(g.records.size()) != g.declaredM) return false;

    g.edges.reserve(g.records.size());
    for (auto [u, v] : g.records) {
        if (u == v) continue; // self loops carry no pairing edge
        if (u > v) std::swap(u, v);
        g.edges.emplace_back(u, v);
    }
    std::sort(g.edges.begin(), g.edges.end());
    g.edges.erase(std::unique(g.edges.begin(), g.edges.end()), g.edges.end());

    g.adj.assign(g.n, {});
    for (auto [u, v] : g.edges) {
        g.adj[u].push_back(v);
        g.adj[v].push_back(u);
    }
    for (auto& a : g.adj) {
        std::sort(a.begin(), a.end());
        a.erase(std::unique(a.begin(), a.end()), a.end());
    }
    return true;
}

bool parseGraphFile(const std::string& path, Graph& g) {
    std::string text;
    if (!readFileToString(path, text)) return false;
    return parseGraphText(text, g);
}

// ---------------------------------------------------------------------------
// Minimal strict JSON parser (only the certificate schema is needed, but the
// parser is general enough for third-party audit output).
// ---------------------------------------------------------------------------

constexpr int JV_NULL = 0, JV_BOOL = 1, JV_INT = 2, JV_DOUBLE = 3,
              JV_STR = 4, JV_ARR = 5, JV_OBJ = 6;

struct JVal {
    int type = JV_NULL;
    bool b = false;
    long long i = 0;
    double d = 0.0;
    std::string s;
    std::vector<JVal> a;
    std::vector<std::pair<std::string, JVal>> o;

    const JVal* get(const std::string& key) const {
        for (const auto& kv : o)
            if (kv.first == key) return &kv.second;
        return nullptr;
    }
};

struct JParser {
    const std::string& s;
    size_t p = 0;
    explicit JParser(const std::string& src) : s(src) {}

    void ws() {
        while (p < s.size() && (s[p] == ' ' || s[p] == '\t' ||
                               s[p] == '\n' || s[p] == '\r'))
            ++p;
    }

    bool parseRoot(JVal& v) {
        ws();
        if (!parseValue(v)) return false;
        ws();
        return p == s.size();
    }

    bool parseValue(JVal& v) {
        ws();
        if (p >= s.size()) return false;
        char c = s[p];
        if (c == '{') return parseObj(v);
        if (c == '[') return parseArr(v);
        if (c == '"') { v.type = JV_STR; return parseString(v.s); }
        if (c == 't' || c == 'f') return parseBool(v);
        if (c == 'n') return parseNull(v);
        if (c == '-' || (c >= '0' && c <= '9')) return parseNumber(v);
        return false;
    }

    bool parseLiteral(const char* lit) {
        size_t len = std::strlen(lit);
        if (s.compare(p, len, lit) != 0) return false;
        p += len;
        return true;
    }

    bool parseBool(JVal& v) {
        if (parseLiteral("true")) { v.type = JV_BOOL; v.b = true; return true; }
        if (parseLiteral("false")) { v.type = JV_BOOL; v.b = false; return true; }
        return false;
    }

    bool parseNull(JVal&) { return parseLiteral("null"); }

    bool parseNumber(JVal& v) {
        size_t start = p;
        if (s[p] == '-') ++p;
        while (p < s.size()) {
            char c = s[p];
            if ((c >= '0' && c <= '9') || c == '.' || c == 'e' || c == 'E' ||
                c == '+' || c == '-')
                ++p;
            else
                break;
        }
        std::string tok = s.substr(start, p - start);
        bool fractional = tok.find('.') != std::string::npos ||
                          tok.find('e') != std::string::npos ||
                          tok.find('E') != std::string::npos;
        if (fractional) {
            try {
                size_t used = 0;
                double x = std::stod(tok, &used);
                if (used != tok.size()) return false;
                v.type = JV_DOUBLE;
                v.d = x;
            } catch (...) {
                return false;
            }
            return true;
        }
        long long val = 0;
        size_t i = (tok[0] == '-') ? 1 : 0;
        for (; i < tok.size(); ++i) {
            if (tok[i] < '0' || tok[i] > '9') return false;
            int d = tok[i] - '0';
            if (val > (LLONG_MAX - d) / 10) return false;
            val = val * 10 + d;
        }
        v.type = JV_INT;
        v.i = (tok[0] == '-') ? -val : val;
        return true;
    }

    static void appendUtf8(std::string& out, unsigned cp) {
        if (cp < 0x80) out.push_back(static_cast<char>(cp));
        else if (cp < 0x800) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp < 0x10000) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        }
    }

    bool parseHex4(unsigned& cp) {
        cp = 0;
        for (int k = 0; k < 4; ++k) {
            if (p >= s.size()) return false;
            char c = s[p++];
            cp <<= 4;
            if (c >= '0' && c <= '9') cp += static_cast<unsigned>(c - '0');
            else if (c >= 'a' && c <= 'f') cp += static_cast<unsigned>(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') cp += static_cast<unsigned>(c - 'A' + 10);
            else return false;
        }
        return true;
    }

    bool parseString(std::string& out) {
        if (p >= s.size() || s[p] != '"') return false;
        ++p;
        while (p < s.size()) {
            char c = s[p++];
            if (c == '"') return true;
            if (c == '\\') {
                if (p >= s.size()) return false;
                char e = s[p++];
                switch (e) {
                    case '"': out.push_back('"'); break;
                    case '\\': out.push_back('\\'); break;
                    case '/': out.push_back('/'); break;
                    case 'b': out.push_back('\b'); break;
                    case 'f': out.push_back('\f'); break;
                    case 'n': out.push_back('\n'); break;
                    case 'r': out.push_back('\r'); break;
                    case 't': out.push_back('\t'); break;
                    case 'u': {
                        unsigned cp = 0;
                        if (!parseHex4(cp)) return false;
                        if (cp >= 0xD800 && cp <= 0xDBFF) {
                            if (p + 2 <= s.size() && s[p] == '\\' && s[p + 1] == 'u') {
                                p += 2;
                                unsigned lo = 0;
                                if (!parseHex4(lo) || lo < 0xDC00 || lo > 0xDFFF) return false;
                                cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                            } else return false;
                        }
                        appendUtf8(out, cp);
                        break;
                    }
                    default: return false;
                }
            } else {
                out.push_back(c);
            }
        }
        return false;
    }

    bool parseArr(JVal& v) {
        v.type = JV_ARR;
        ++p; // '['
        ws();
        if (p < s.size() && s[p] == ']') { ++p; return true; }
        while (true) {
            JVal item;
            if (!parseValue(item)) return false;
            v.a.push_back(std::move(item));
            ws();
            if (p >= s.size()) return false;
            if (s[p] == ',') { ++p; continue; }
            if (s[p] == ']') { ++p; return true; }
            return false;
        }
    }

    bool parseObj(JVal& v) {
        v.type = JV_OBJ;
        ++p; // '{'
        ws();
        if (p < s.size() && s[p] == '}') { ++p; return true; }
        while (true) {
            ws();
            if (p >= s.size() || s[p] != '"') return false;
            std::string key;
            if (!parseString(key)) return false;
            ws();
            if (p >= s.size() || s[p] != ':') return false;
            ++p;
            JVal val;
            if (!parseValue(val)) return false;
            v.o.emplace_back(std::move(key), std::move(val));
            ws();
            if (p >= s.size()) return false;
            if (s[p] == ',') { ++p; continue; }
            if (s[p] == '}') { ++p; return true; }
            return false;
        }
    }
};

// ---------------------------------------------------------------------------
// Certificate: either a solve()-style JSON object or the MATCH/BARRIER text
// protocol.  Numbers are kept as long long so range checks happen against n.
// ---------------------------------------------------------------------------

struct Cert {
    std::vector<std::pair<long long, long long>> edges;
    std::vector<long long> barrier;
};

bool parseCertContent(const std::string& content, Cert& cert, std::string& reason) {
    size_t k = 0;
    while (k < content.size() && std::isspace(static_cast<unsigned char>(content[k]))) ++k;
    if (k < content.size() && content[k] == '{') {
        JVal root;
        JParser jp(content);
        if (!jp.parseRoot(root) || root.type != JV_OBJ) {
            reason = "CERT_JSON";
            return false;
        }
        const JVal* je = root.get("edges");
        if (je == nullptr) je = root.get("matching");
        if (je == nullptr || je->type != JV_ARR) { reason = "CERT_EDGES_SCHEMA"; return false; }
        for (const JVal& pair : je->a) {
            if (pair.type != JV_ARR || pair.a.size() != 2 ||
                pair.a[0].type != JV_INT || pair.a[1].type != JV_INT) {
                reason = "CERT_EDGE_SCHEMA";
                return false;
            }
            cert.edges.emplace_back(pair.a[0].i, pair.a[1].i);
        }
        const JVal* jb = root.get("barrier");
        if (jb == nullptr) jb = root.get("S");
        if (jb == nullptr || jb->type != JV_ARR) { reason = "CERT_BARRIER_SCHEMA"; return false; }
        for (const JVal& x : jb->a) {
            if (x.type != JV_INT) { reason = "CERT_BARRIER_SCHEMA"; return false; }
            cert.barrier.push_back(x.i);
        }
        return true;
    }

    std::istringstream in(content);
    std::string line;
    while (std::getline(in, line)) {
        if (auto p = line.find('#'); p != std::string::npos) line.erase(p);
        std::vector<std::string> t = tokenize(line);
        if (t.empty()) continue;
        if (t[0] == "MATCH") {
            if (t.size() != 3) { reason = "CERT_LINE_ARITY"; return false; }
            long long u = 0, v = 0;
            if (!parseLongStrict(t[1], u) || !parseLongStrict(t[2], v)) {
                reason = "CERT_NUMBER"; return false;
            }
            cert.edges.emplace_back(u, v);
        } else if (t[0] == "BARRIER") {
            if (t.size() != 2) { reason = "CERT_LINE_ARITY"; return false; }
            long long v = 0;
            if (!parseLongStrict(t[1], v)) { reason = "CERT_NUMBER"; return false; }
            cert.barrier.push_back(v);
        } else {
            reason = "CERT_KEYWORD";
            return false;
        }
    }
    return true;
}

// ---------------------------------------------------------------------------
// Independent O(n + m) checker: legality of the pairing plus the Tutte-Berge
// tight equality.  Odd components of G - S are recomputed from scratch.
// ---------------------------------------------------------------------------

int countOddComponents(int n, const std::vector<std::vector<int>>& adj,
                       const std::vector<unsigned char>& removed) {
    std::vector<unsigned char> seen(static_cast<size_t>(n), 0);
    std::vector<int> stack;
    int odd = 0;
    for (int s = 0; s < n; ++s) {
        if (removed[s] || seen[s]) continue;
        int size = 0;
        stack.clear();
        stack.push_back(s);
        seen[s] = 1;
        while (!stack.empty()) {
            int v = stack.back();
            stack.pop_back();
            ++size;
            for (int to : adj[v]) {
                if (removed[to] || seen[to]) continue;
                seen[to] = 1;
                stack.push_back(to);
            }
        }
        if (size & 1) ++odd;
    }
    return odd;
}

struct VResult {
    bool valid = false;
    std::string reason;
    long long matchingSize = 0;
    long long barrierSize = 0;
    long long oddComponents = 0;
};

VResult verifyCertificate(const Graph& g, const Cert& cert) {
    VResult r;
    const int n = g.n;
    std::vector<unsigned char> usedVertex(static_cast<size_t>(n), 0);
    std::vector<unsigned char> removed(static_cast<size_t>(n), 0);

    for (auto [u64, v64] : cert.edges) {
        if (u64 < 0 || u64 >= n || v64 < 0 || v64 >= n) {
            r.reason = "VERTEX_OUT_OF_RANGE";
            return r;
        }
        int u = static_cast<int>(u64);
        int v = static_cast<int>(v64);
        if (u == v) { r.reason = "SELF_LOOP"; return r; }
        int a = std::min(u, v), b = std::max(u, v);
        if (!std::binary_search(g.edges.begin(), g.edges.end(),
                                std::make_pair(a, b))) {
            r.reason = "NO_SUCH_EDGE";
            return r;
        }
        if (usedVertex[u] || usedVertex[v]) {
            r.reason = "DUPLICATE_VERTEX";
            return r;
        }
        usedVertex[u] = usedVertex[v] = 1;
    }

    std::vector<unsigned char> barrierSeen(static_cast<size_t>(n), 0);
    for (long long s64 : cert.barrier) {
        if (s64 < 0 || s64 >= n) { r.reason = "BARRIER_OUT_OF_RANGE"; return r; }
        int s = static_cast<int>(s64);
        if (barrierSeen[s]) { r.reason = "DUPLICATE_BARRIER"; return r; }
        barrierSeen[s] = 1;
        removed[s] = 1;
    }

    r.matchingSize = static_cast<long long>(cert.edges.size());
    r.barrierSize = static_cast<long long>(cert.barrier.size());
    r.oddComponents = countOddComponents(n, g.adj, removed);

    // Tutte-Berge tight equality: 2|M| = n + |S| - odd(G - S).
    if (2 * r.matchingSize != static_cast<long long>(n) + r.barrierSize - r.oddComponents) {
        r.reason = "TUTTE_BERGE_MISMATCH";
        return r;
    }
    r.valid = true;
    return r;
}

long long peakRssBytes() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#if defined(__APPLE__)
    return static_cast<long long>(ru.ru_maxrss); // Darwin reports bytes
#else
    return static_cast<long long>(ru.ru_maxrss) * 1024LL; // Linux reports KiB
#endif
}

// ---------------------------------------------------------------------------
// Edmonds' blossom algorithm on adjacency lists.
//
// The driver repeatedly searches an alternating forest from every exposed
// vertex and augments along the found path.  Odd cycles are contracted with
// a base DSU-style representative; LCA walks locate the blossom tip.  The
// implementation is the classical O(V^3)-worst-case / near-linear-on-sparse
// formulation with timestamp arrays (no per-event heap allocations).
// ---------------------------------------------------------------------------

class Edmonds {
public:
    int n;
    const std::vector<std::vector<int>>* gref;
    std::vector<std::vector<int>> revStore;
    std::vector<int> match;
    std::vector<int> p;
    std::vector<int> base;
    std::vector<int> lcaMark;
    std::vector<int> blosMark;
    std::vector<unsigned char> used;
    int lcaStamp = 0;
    int blosStamp = 0;

    Edmonds(const Graph& g, int variant) : n(g.n), gref(&g.adj) {
        if (variant == 1) { // alternate traversal order for the safety retry
            revStore = g.adj;
            for (auto& a : revStore) std::reverse(a.begin(), a.end());
            gref = &revStore;
        }
        match.assign(n, -1);
        p.resize(n);
        base.resize(n);
        lcaMark.assign(n, 0);
        blosMark.assign(n, 0);
        used.assign(n, 0);
    }

    const std::vector<std::vector<int>>& G() const { return *gref; }

    int lca(int a, int b) {
        ++lcaStamp;
        while (true) {
            a = base[a];
            lcaMark[a] = lcaStamp;
            if (match[a] == -1) break;
            a = p[match[a]];
        }
        while (true) {
            b = base[b];
            if (lcaMark[b] == lcaStamp) return b;
            b = p[match[b]];
        }
    }

    void markPath(int v, int b, int children) {
        while (base[v] != b) {
            blosMark[base[v]] = blosStamp;
            blosMark[base[match[v]]] = blosStamp;
            p[v] = children;
            children = match[v];
            v = p[match[v]];
        }
    }

    // One augmenting search rooted at `root`.  Returns the exposed endpoint of
    // an augmenting path (p[] describes the path) or -1 when none exists.
    int augmentSearch(int root) {
        const auto& g = G();
        std::fill(p.begin(), p.end(), -1);
        std::iota(base.begin(), base.end(), 0);
        std::fill(used.begin(), used.end(), 0);
        ++blosStamp;

        std::queue<int> q;
        used[root] = 1;
        q.push(root);

        while (!q.empty()) {
            int v = q.front();
            q.pop();
            for (int to : g[v]) {
                if (base[v] == base[to] || match[v] == to) continue;
                if (to == root || (match[to] != -1 && p[match[to]] != -1)) {
                    int cur = lca(v, to);
                    markPath(v, cur, to);
                    markPath(to, cur, v);
                    for (int i = 0; i < n; ++i) {
                        if (blosMark[base[i]] == blosStamp) {
                            base[i] = cur;
                            if (!used[i]) {
                                used[i] = 1;
                                q.push(i);
                            }
                        }
                    }
                } else if (p[to] == -1) {
                    p[to] = v;
                    if (match[to] == -1) return to;
                    int w = match[to];
                    used[w] = 1;
                    q.push(w);
                }
            }
        }
        return -1;
    }

    int run() {
        for (int r = 0; r < n; ++r) {
            if (match[r] != -1) continue;
            int end = augmentSearch(r);
            if (end == -1) continue;
            int v = end;
            while (v != -1) {
                int pv = p[v];
                if (pv < 0) break; // invariant: forest parent always exists
                int nxt = match[pv];
                match[v] = pv;
                match[pv] = v;
                v = nxt;
            }
        }
        int m = 0;
        for (int i = 0; i < n; ++i)
            if (match[i] > i) ++m;
        return m;
    }

    // Terminal multi-source alternating forest seeded from every exposed
    // vertex.  After all odd-cycle contractions, vertices with a forest
    // parent but never marked used are the top-level INNER vertices; this set
    // is a Gallai-Edmonds / Tutte-Berge barrier S.  The caller proves the
    // tight equality independently, so any labeling discrepancy is caught.
    std::vector<int> barrierSet() {
        const auto& g = G();
        std::vector<int> lp(n, -1), lb(n);
        std::iota(lb.begin(), lb.end(), 0);
        std::vector<unsigned char> lu(static_cast<size_t>(n), 0);
        std::vector<int> lblo(n, 0), llca(n, 0);
        const int btag = 1;
        int ctag = 0;

        std::queue<int> q;
        for (int i = 0; i < n; ++i) {
            if (match[i] == -1) {
                lu[i] = 1;
                q.push(i);
            }
        }

        auto lca = [&](int a, int b) -> int {
            ++ctag;
            while (true) {
                a = lb[a];
                llca[a] = ctag;
                if (match[a] == -1) break;
                a = lp[match[a]];
            }
            while (true) {
                b = lb[b];
                if (llca[b] == ctag) return b;
                b = lp[match[b]];
            }
        };
        auto markPath = [&](int v, int b, int children) {
            while (lb[v] != b) {
                lblo[lb[v]] = btag;
                lblo[lb[match[v]]] = btag;
                lp[v] = children;
                children = match[v];
                v = lp[match[v]];
            }
        };

        while (!q.empty()) {
            int v = q.front();
            q.pop();
            for (int to : g[v]) {
                if (lb[v] == lb[to] || match[v] == to) continue;
                bool toRoot = (match[to] == -1); // every exposed vertex is a seed
                if (toRoot || (match[to] != -1 && lp[match[to]] != -1)) {
                    int cur = lca(v, to);
                    markPath(v, cur, to);
                    markPath(to, cur, v);
                    for (int i = 0; i < n; ++i) {
                        if (lblo[lb[i]] == btag) {
                            lb[i] = cur;
                            if (!lu[i]) {
                                lu[i] = 1;
                                q.push(i);
                            }
                        }
                    }
                } else if (lp[to] == -1) {
                    lp[to] = v;
                    if (match[to] == -1) {
                        // An augmenting path would imply a non-maximum match;
                        // the certificate self-check rejects this variant.
                    } else {
                        int w = match[to];
                        lu[w] = 1;
                        q.push(w);
                    }
                }
            }
        }

        std::vector<int> s;
        for (int i = 0; i < n; ++i)
            if (!lu[i] && lp[i] != -1) s.push_back(i);
        return s;
    }
};

struct Solution {
    std::vector<std::pair<int, int>> edges;
    std::vector<int> barrier;
    int matchingSize = 0;
    int oddComponents = 0;
    bool certified = false;
};

Solution solveGraphVariant(const Graph& g, int variant) {
    Edmonds ed(g, variant);
    int m = ed.run();
    std::vector<int> s = ed.barrierSet();

    std::vector<unsigned char> removed(static_cast<size_t>(g.n), 0);
    for (int x : s) removed[x] = 1;
    int odd = countOddComponents(g.n, g.adj, removed);

    Solution sol;
    sol.matchingSize = m;
    sol.barrier = std::move(s);
    sol.oddComponents = odd;
    for (int i = 0; i < g.n; ++i) {
        if (ed.match[i] >= 0 && i < ed.match[i])
            sol.edges.emplace_back(i, ed.match[i]);
    }
    std::sort(sol.edges.begin(), sol.edges.end());
    std::sort(sol.barrier.begin(), sol.barrier.end());

    Cert cert;
    cert.edges.reserve(sol.edges.size());
    for (auto [u, v] : sol.edges) cert.edges.emplace_back(static_cast<long long>(u),
                                                           static_cast<long long>(v));
    cert.barrier.reserve(sol.barrier.size());
    for (int x : sol.barrier) cert.barrier.push_back(static_cast<long long>(x));
    VResult vr = verifyCertificate(g, cert);
    sol.certified = vr.valid && vr.matchingSize == static_cast<long long>(m) &&
                    vr.oddComponents == static_cast<long long>(odd);
    return sol;
}

// Try the canonical traversal first; a reversed adjacency order is a
// deterministic second opinion that must yield the same tight certificate.
Solution solveRobust(const Graph& g) {
    Solution a = solveGraphVariant(g, 0);
    if (a.certified) return a;
    Solution b = solveGraphVariant(g, 1);
    if (b.certified) return b;
    return a;
}

// ---------------------------------------------------------------------------
// Built-in benchmark: 40 deterministic networks across the required families.
// ---------------------------------------------------------------------------

struct Rng {
    uint64_t st;
    explicit Rng(uint64_t seed) : st(seed != 0 ? seed : 0x9e3779b97f4a7c15ULL) {}
    uint64_t next() {
        uint64_t x = st;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        st = x;
        return x;
    }
    int between(int lo, int hi) {
        if (hi <= lo) return lo;
        return lo + static_cast<int>(next() % static_cast<uint64_t>(hi - lo + 1));
    }
    double unit() { return static_cast<double>(next() >> 11) * (1.0 / 9007199254740992.0); }
};

struct BGraph {
    int n = 0;
    std::vector<std::pair<int, int>> e;
};

// Sprinkle self loops and duplicated / reversed records so the strict input
// normalization path is exercised inside the benchmark too.
void addNoise(BGraph& b, Rng& r) {
    int loops = r.between(1, 4);
    for (int i = 0; i < loops; ++i) {
        int v = r.between(0, b.n - 1);
        b.e.emplace_back(v, v);
    }
    int dups = r.between(1, 6);
    for (int i = 0; i < dups && !b.e.empty(); ++i) {
        auto ed = b.e[r.next() % b.e.size()];
        if (r.next() & 1ULL) std::swap(ed.first, ed.second);
        b.e.push_back(ed);
    }
}

// Family 1 (graphs 0..9): chains of odd rings joined by bridges, with extra
// cross bridges every few rings.
BGraph benchOddRingChain(int idx) {
    Rng r(0x1000ULL + static_cast<uint64_t>(idx) * 7919ULL);
    static const int lens[10] = {3, 5, 3, 7, 5, 3, 9, 5, 7, 3};
    int rings = 50 + 7 * idx;
    int L = lens[idx];
    int iso = r.between(0, 5);
    BGraph b;
    b.n = rings * L + iso;
    for (int j = 0; j < rings; ++j) {
        int off = j * L;
        for (int k = 0; k < L; ++k)
            b.e.emplace_back(off + k, off + (k + 1) % L);
        if (j > 0) {
            int prev = (j - 1) * L;
            b.e.emplace_back(prev + r.between(0, L - 1), off + r.between(0, L - 1));
            if ((j & 3) == 0)
                b.e.emplace_back(prev + r.between(0, L - 1), off + r.between(0, L - 1));
        }
    }
    addNoise(b, r);
    return b;
}

// Family 2 (graphs 10..19): multiple nested odd rings with radial spokes and
// random chords that embed further odd cycles.
BGraph benchNestedOddRings(int idx) {
    Rng r(0x2000ULL + static_cast<uint64_t>(idx) * 104729ULL);
    int layers = r.between(4, 7);
    std::vector<int> c(layers), off(layers);
    int total = 0;
    for (int j = 0; j < layers; ++j) {
        c[j] = 2 * r.between(20, 120) + 1; // odd cycle length 41..241
        off[j] = total;
        total += c[j];
    }
    int iso = r.between(4, 14);
    BGraph b;
    b.n = total + iso;
    for (int j = 0; j < layers; ++j) {
        for (int k = 0; k < c[j]; ++k)
            b.e.emplace_back(off[j] + k, off[j] + (k + 1) % c[j]);
        int chords = r.between(1, 3);
        for (int q = 0; q < chords; ++q) {
            int a = r.between(0, c[j] - 1);
            int jump = r.between(2, c[j] - 2);
            int d = (a + jump) % c[j];
            b.e.emplace_back(off[j] + a, off[j] + d);
        }
    }
    for (int j = 1; j < layers; ++j) {
        int links = std::min(c[j - 1], c[j]);
        for (int k = 0; k < links; ++k)
            b.e.emplace_back(off[j - 1] + (k % c[j - 1]),
                             off[j] + (k % c[j]));
        for (int q = 0; q < 3; ++q)
            b.e.emplace_back(off[j - 1] + r.between(0, c[j - 1] - 1),
                             off[j] + r.between(0, c[j] - 1));
    }
    addNoise(b, r);
    return b;
}

// Family 3 (graphs 20..29): generalized Petersen / Petersen-variant cubic
// graphs, including odd outer rings and varied inner star steps.
BGraph benchPetersenVariant(int idx) {
    Rng r(0x3000ULL + static_cast<uint64_t>(idx) * 15485863ULL);
    int k = 61 + 16 * idx; // odd sizes 61..205
    int s = r.between(2, k / 3);
    int iso = r.between(2, 10);
    BGraph b;
    b.n = 2 * k + iso;
    for (int i = 0; i < k; ++i) {
        b.e.emplace_back(i, (i + 1) % k);          // outer ring
        b.e.emplace_back(i, k + i);                 // spoke
        b.e.emplace_back(k + i, k + (i + s) % k);   // inner star
    }
    addNoise(b, r);
    return b;
}

// Family 4 (graphs 30..39): dense-ish deterministic random general graphs.
BGraph benchDenseRandom(int idx) {
    Rng r(0x4000ULL + static_cast<uint64_t>(idx) * 32452843ULL);
    static const int ns[10] = {420, 510, 600, 690, 780, 870, 960, 1050, 1140, 1230};
    static const int targets[10] = {2200, 2700, 3200, 3700, 4200,
                                   4700, 5300, 5900, 6600, 7300};
    int n = ns[idx];
    int target = targets[idx];
    int iso = r.between(0, 20);
    BGraph b;
    b.n = n + iso;
    long long pairs = 1LL * n * (n - 1) / 2;
    double p = static_cast<double>(target) / static_cast<double>(pairs);
    if (p > 0.5) p = 0.5;
    for (int u = 0; u < n; ++u)
        for (int v = u + 1; v < n; ++v)
            if (r.unit() < p) b.e.emplace_back(u, v);
    addNoise(b, r);
    return b;
}

BGraph makeBenchGraph(int idx) {
    if (idx < 10) return benchOddRingChain(idx);
    if (idx < 20) return benchNestedOddRings(idx - 10);
    if (idx < 30) return benchPetersenVariant(idx - 20);
    return benchDenseRandom(idx - 30);
}

int runBench() {
    using clock = std::chrono::steady_clock;
    clock::time_point t0 = clock::now();

    long long totalV = 0, totalE = 0, totalM = 0;
    int done = 0;
    bool allCertified = true;

    for (int i = 0; i < 40; ++i) {
        BGraph bg = makeBenchGraph(i);
        std::ostringstream os;
        os << "GRAPH " << bg.n << ' ' << bg.e.size() << '\n';
        for (auto [u, v] : bg.e) os << "E " << u << ' ' << v << '\n';

        Graph g;
        if (!parseGraphText(os.str(), g)) {
            allCertified = false;
            break;
        }
        Solution sol = solveRobust(g);
        Cert cert;
        cert.edges.reserve(sol.edges.size());
        for (auto [u, v] : sol.edges)
            cert.edges.emplace_back(static_cast<long long>(u), static_cast<long long>(v));
        cert.barrier.reserve(sol.barrier.size());
        for (int x : sol.barrier) cert.barrier.push_back(static_cast<long long>(x));
        VResult vr = verifyCertificate(g, cert);
        if (!sol.certified || !vr.valid) allCertified = false;

        totalV += g.n;
        totalE += static_cast<long long>(g.edges.size());
        totalM += sol.matchingSize;
        ++done;
    }

    double seconds = std::chrono::duration<double>(clock::now() - t0).count();
    long long rss = peakRssBytes();
    bool ok = allCertified && done == 40;

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"graphs\":" << done
              << ",\"total_vertices\":" << totalV
              << ",\"total_edges\":" << totalE
              << ",\"total_matching\":" << totalM
              << ",\"all_certified\":" << (allCertified ? "true" : "false")
              << ",\"seconds\":" << std::fixed << std::setprecision(6) << seconds
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return ok ? 0 : 1;
}

// ---------------------------------------------------------------------------
// CLI commands
// ---------------------------------------------------------------------------

int cmdSolve(const std::string& path) {
    Graph g;
    if (!parseGraphFile(path, g)) {
        std::cout << INVALID_JSON;
        return 1;
    }
    Solution sol = solveRobust(g);

    std::cout << "{\"ok\":true,\"n\":" << g.n
              << ",\"matching_size\":" << sol.matchingSize
              << ",\"edges\":[";
    for (size_t k = 0; k < sol.edges.size(); ++k) {
        if (k) std::cout << ',';
        std::cout << '[' << sol.edges[k].first << ',' << sol.edges[k].second << ']';
    }
    std::cout << "],\"barrier\":[";
    for (size_t k = 0; k < sol.barrier.size(); ++k) {
        if (k) std::cout << ',';
        std::cout << sol.barrier[k];
    }
    std::cout << "],\"odd_components\":" << sol.oddComponents
              << ",\"certified\":" << (sol.certified ? "true" : "false") << "}\n";
    return 0;
}

int cmdVerify(const std::string& graphPath, const std::string& certPath) {
    Graph g;
    if (!parseGraphFile(graphPath, g)) {
        std::cout << INVALID_JSON;
        return 1;
    }
    std::string content;
    if (!readFileToString(certPath, content)) {
        std::cout << INVALID_JSON;
        return 1;
    }
    Cert cert;
    std::string reason;
    if (!parseCertContent(content, cert, reason)) {
        std::cout << "{\"ok\":true,\"valid\":false,\"reason\":\"" << reason << "\"}\n";
        return 1;
    }
    VResult vr = verifyCertificate(g, cert);
    if (!vr.valid) {
        std::cout << "{\"ok\":true,\"valid\":false,\"reason\":\"" << vr.reason << "\"}\n";
        return 1;
    }
    std::cout << "{\"ok\":true,\"valid\":true,\"matching_size\":" << vr.matchingSize
              << ",\"barrier_size\":" << vr.barrierSize
              << ",\"odd_components\":" << vr.oddComponents << "}\n";
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "bench") == 0) return runBench();
    if (argc == 3 && std::strcmp(argv[1], "solve") == 0) return cmdSolve(argv[2]);
    if (argc == 4 && std::strcmp(argv[1], "verify") == 0)
        return cmdVerify(argv[2], argv[3]);
    std::cout << INVALID_JSON;
    return 1;
}

