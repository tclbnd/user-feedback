#include <algorithm>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <random>
#include <string>
#include <sys/resource.h>
#include <vector>

// RGA CRDT text engine.
//
// Document layout: pre-order of the insertion tree. A node's subtree is a
// contiguous in-order range of the implicit treap, which lets us place a new
// sibling with one rank query + split/merge. Siblings are ordered by strictly
// descending (ts, site) key, so every replica derives the same final text from
// the same operation set regardless of delivery order.
//
// Causal safety: inserts whose parent is missing are parked per parent and
// cascaded when it lands; deletes for unknown targets are parked per target and
// applied the instant that target is inserted. Every operation id is consumed
// at most once, making replays and duplicate retransmissions exact no-ops.

namespace {

using u8 = uint8_t;
using i32 = int32_t;
using u32 = uint32_t;
using u64 = uint64_t;

static constexpr u32 KID_NONE = 0xFFFFFFFFu;

static inline u64 mix64(u64 x) {
    x += 0x9e3779b97f4a7c15ULL;
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

// Character id: (lamport ts >= 1, site in [0,15]) packed into one u64.
static inline u64 makeKey(u32 ts, u32 site) {
    return (static_cast<u64>(ts) << 4) | static_cast<u64>(site & 15u);
}

static int fail_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    std::cout.flush();
    return 1;
}

enum : u8 { OP_INS = 0, OP_DEL = 1 };

struct Op {
    u64 key = 0;             // INS: new node key; DEL: target node key
    u32 ts = 0;
    u32 kid = KID_NONE;      // interned key id
    u32 parent = KID_NONE;   // INS: interned parent id (KID_NONE = root)
    u8 type = 0;
    u8 site = 0;
    u8 ch = 0;
};

// Open-addressing u64 -> i32 map. Key 0 means EMPTY, ~0 means DELETED.
struct KeyTable {
    static constexpr u64 EMPTY = 0;
    static constexpr u64 DELETED = ~static_cast<u64>(0);
    std::vector<u64> keys;
    std::vector<i32> vals;
    size_t mask = 0;
    size_t used = 0;
    size_t tombs = 0;

    void init(size_t want = 64) {
        size_t c = 16;
        while (c < want) c <<= 1;
        keys.assign(c, EMPTY);
        vals.assign(c, -1);
        mask = c - 1;
        used = 0;
        tombs = 0;
    }
    size_t slot(u64 k) const { return static_cast<size_t>(mix64(k)) & mask; }
    i32 find(u64 k) const {
        if (keys.empty()) return -1;
        size_t i = slot(k);
        for (;;) {
            u64 cur = keys[i];
            if (cur == k) return vals[i];
            if (cur == EMPTY) return -1;
            i = (i + 1) & mask;
        }
    }
    void rehash(size_t newCap) {
        std::vector<u64> ok(newCap, EMPTY);
        std::vector<i32> ov(newCap, -1);
        size_t nm = newCap - 1;
        for (size_t j = 0; j < keys.size(); ++j) {
            if (keys[j] == EMPTY || keys[j] == DELETED) continue;
            size_t i = static_cast<size_t>(mix64(keys[j])) & nm;
            while (ok[i] != EMPTY) i = (i + 1) & nm;
            ok[i] = keys[j];
            ov[i] = vals[j];
        }
        keys.swap(ok);
        vals.swap(ov);
        mask = nm;
        tombs = 0;
    }
    void insert(u64 k, i32 v) {
        if ((used + tombs + 1) * 10 >= (mask + 1) * 7) rehash((mask + 1) << 1);
        size_t i = slot(k);
        size_t firstDel = static_cast<size_t>(-1);
        for (;;) {
            u64 cur = keys[i];
            if (cur == k) {
                vals[i] = v;
                return;
            }
            if (cur == DELETED) {
                if (firstDel == static_cast<size_t>(-1)) firstDel = i;
            } else if (cur == EMPTY) {
                if (firstDel != static_cast<size_t>(-1)) i = firstDel;
                keys[i] = k;
                vals[i] = v;
                used++;
                if (firstDel != static_cast<size_t>(-1) && tombs) tombs--;
                return;
            }
            i = (i + 1) & mask;
        }
    }
};

static std::vector<Op> g_ops;
std::vector<u64> g_keyVals;   // kid -> character key
KeyTable g_keyIds;            // character key -> kid

static u32 internKey(u64 key) {
    i32 id = g_keyIds.find(key);
    if (id >= 0) return static_cast<u32>(id);
    u32 nid = static_cast<u32>(g_keyVals.size());
    g_keyVals.push_back(key);
    g_keyIds.insert(key, static_cast<i32>(nid));
    return nid;
}

// One character occupies two implicit-treap markers: an *open* marker holding
// the payload and a *close* marker ending its subtree. Because the document is
// the pre-order of the insertion tree, the character's subtree is exactly the
// contiguous in-order range [open, close], so both subtree size and "position
// right after this subtree" are plain rank computations.
struct Node {
    i32 l = -1;
    i32 r = -1;
    i32 p = -1;
    u32 prio = 0;
    u32 sz = 1;    // markers in subtree
    u32 vis = 0;   // visible characters in subtree
    u32 kid = KID_NONE;
    u8 ch = 0;
    u8 vs = 0;     // open marker of a non-deleted character
    u8 close = 0;  // close marker
};

struct Replica {
    std::vector<Node> nd;
    i32 root = -1;        // document treap
    i32 rsib = -1;        // sibling BST of the virtual root (kid ids)
    u32 clock = 0;
    u32 nchars = 0;
    u32 tomb = 0;

    std::vector<u8> present;    // kid -> inserted
    std::vector<i32> openIdx;   // kid -> open marker index
    std::vector<i32> closeIdx;  // kid -> close marker index
    std::vector<i32> sibL;      // kid -> sibling BST links
    std::vector<i32> sibR;
    std::vector<i32> croot;     // kid -> sibling BST root of its children
    std::vector<i32> pinHead;   // kid -> pending child-insert op list
    std::vector<i32> pdelHead;  // kid -> pending delete op list
    std::vector<i32> pinNext;   // op id -> next pending insert
    std::vector<i32> pdelNext;  // op id -> next pending delete
    std::vector<u8> applied;    // op id -> consumed
    size_t pending = 0;
    std::vector<i32> work;      // cascade stack
};

// Capacity is rounded to modest blocks rather than powers of two: eight
// replicas each keep a full per-key/per-op index, so overshoot is expensive.
static inline size_t roundCap(size_t n) {
    constexpr size_t BLOCK = 4096;
    return (n + BLOCK - 1) / BLOCK * BLOCK;
}

static void growArrays(Replica& R, size_t nk, size_t no) {
    if (R.present.size() < nk) {
        size_t cap = roundCap(nk);
        R.present.resize(cap, 0);
        R.openIdx.resize(cap, -1);
        R.closeIdx.resize(cap, -1);
        R.sibL.resize(cap, -1);
        R.sibR.resize(cap, -1);
        R.croot.resize(cap, -1);
        R.pinHead.resize(cap, -1);
        R.pdelHead.resize(cap, -1);
    }
    if (R.applied.size() < no) {
        size_t cap = roundCap(no);
        R.applied.resize(cap, 0);
        R.pinNext.resize(cap, -1);
        R.pdelNext.resize(cap, -1);
    }
}

static inline void pull(Replica& R, i32 t) {
    Node& n = R.nd[static_cast<size_t>(t)];
    u32 sz = 1, vis = n.vs;
    if (n.l >= 0) {
        const Node& L = R.nd[static_cast<size_t>(n.l)];
        sz += L.sz;
        vis += L.vis;
    }
    if (n.r >= 0) {
        const Node& Rt = R.nd[static_cast<size_t>(n.r)];
        sz += Rt.sz;
        vis += Rt.vis;
    }
    n.sz = sz;
    n.vis = vis;
}

static i32 mergeT(Replica& R, i32 a, i32 b) {
    if (a < 0) return b;
    if (b < 0) return a;
    if (R.nd[static_cast<size_t>(a)].prio > R.nd[static_cast<size_t>(b)].prio) {
        i32 m = mergeT(R, R.nd[static_cast<size_t>(a)].r, b);
        R.nd[static_cast<size_t>(a)].r = m;
        if (m >= 0) R.nd[static_cast<size_t>(m)].p = a;
        pull(R, a);
        return a;
    }
    i32 m = mergeT(R, a, R.nd[static_cast<size_t>(b)].l);
    R.nd[static_cast<size_t>(b)].l = m;
    if (m >= 0) R.nd[static_cast<size_t>(m)].p = b;
    pull(R, b);
    return b;
}

// Split into the first k nodes and the rest.
static void splitT(Replica& R, i32 t, u32 k, i32& a, i32& b) {
    if (t < 0) {
        a = -1;
        b = -1;
        return;
    }
    const Node& n = R.nd[static_cast<size_t>(t)];
    u32 lsz = n.l >= 0 ? R.nd[static_cast<size_t>(n.l)].sz : 0;
    if (k <= lsz) {
        i32 x = -1, y = -1;
        splitT(R, n.l, k, x, y);
        R.nd[static_cast<size_t>(t)].l = y;
        if (y >= 0) R.nd[static_cast<size_t>(y)].p = t;
        pull(R, t);
        a = x;
        b = t;
    } else {
        i32 x = -1, y = -1;
        splitT(R, n.r, k - lsz - 1, x, y);
        R.nd[static_cast<size_t>(t)].r = x;
        if (x >= 0) R.nd[static_cast<size_t>(x)].p = t;
        pull(R, t);
        a = t;
        b = y;
    }
    if (a >= 0) R.nd[static_cast<size_t>(a)].p = -1;
    if (b >= 0) R.nd[static_cast<size_t>(b)].p = -1;
}

// Number of nodes before t (tombstones included).
static u32 rankOf(Replica& R, i32 t) {
    u32 r = R.nd[static_cast<size_t>(t)].l >= 0
                ? R.nd[static_cast<size_t>(R.nd[static_cast<size_t>(t)].l)].sz
                : 0;
    while (R.nd[static_cast<size_t>(t)].p >= 0) {
        i32 p = R.nd[static_cast<size_t>(t)].p;
        if (R.nd[static_cast<size_t>(p)].r == t) {
            u32 lsz = R.nd[static_cast<size_t>(p)].l >= 0
                          ? R.nd[static_cast<size_t>(R.nd[static_cast<size_t>(p)].l)].sz
                          : 0;
            r += lsz + 1;
        }
        t = p;
    }
    return r;
}

// Debug helper: verify treap/rank invariants (built with -DCRDT_SELFCHECK).
#ifdef CRDT_SELFCHECK
static bool checkAggregates(Replica& R);  // fwd
static bool checkLinks(Replica& R);
static bool verifyInvariants(Replica& R) { return checkAggregates(R) && checkLinks(R); }
#endif

static i32 kthVisible(Replica& R, u32 k) {
    i32 t = R.root;
    while (t >= 0) {
        const Node& n = R.nd[static_cast<size_t>(t)];
        u32 lv = n.l >= 0 ? R.nd[static_cast<size_t>(n.l)].vis : 0;
        if (k < lv) {
            t = n.l;
            continue;
        }
        k -= lv;
        if (n.vs) {
            if (k == 0) return t;
            --k;
        }
        t = n.r;
    }
    return -1;
}

#ifdef CRDT_SELFCHECK
static bool checkAggregates(Replica& R) {
    if (R.root < 0) return true;
    // Recompute sz/vis bottom-up over a post-order walk.
    std::vector<i32> order;
    std::vector<i32> st{R.root};
    while (!st.empty()) {
        i32 t = st.back();
        st.pop_back();
        order.push_back(t);
        if (R.nd[static_cast<size_t>(t)].l >= 0) st.push_back(R.nd[static_cast<size_t>(t)].l);
        if (R.nd[static_cast<size_t>(t)].r >= 0) st.push_back(R.nd[static_cast<size_t>(t)].r);
    }
    for (auto it = order.rbegin(); it != order.rend(); ++it) {
        i32 t = *it;
        const Node& n = R.nd[static_cast<size_t>(t)];
        u32 sz = 1 + (n.l >= 0 ? R.nd[static_cast<size_t>(n.l)].sz : 0) +
                 (n.r >= 0 ? R.nd[static_cast<size_t>(n.r)].sz : 0);
        u32 vis = n.vs + (n.l >= 0 ? R.nd[static_cast<size_t>(n.l)].vis : 0) +
                  (n.r >= 0 ? R.nd[static_cast<size_t>(n.r)].vis : 0);
        if (n.sz != sz || n.vis != vis) return false;
    }
    return true;
}

static bool checkLinks(Replica& R) {
    for (size_t i = 0; i < R.nd.size(); ++i) {
        const Node& n = R.nd[i];
        if (n.l >= 0 && R.nd[static_cast<size_t>(n.l)].p != static_cast<i32>(i)) return false;
        if (n.r >= 0 && R.nd[static_cast<size_t>(n.r)].p != static_cast<i32>(i)) return false;
        if (n.p >= 0) {
            const Node& p = R.nd[static_cast<size_t>(n.p)];
            if (p.l != static_cast<i32>(i) && p.r != static_cast<i32>(i)) return false;
        }
    }
    return true;
}
#endif

// ---- Sibling BST (one per parent, ordered by ascending character key) ------

static void splitSib(Replica& R, i32 t, u64 kx, i32& a, i32& b) {
    if (t < 0) {
        a = -1;
        b = -1;
        return;
    }
    if (g_keyVals[static_cast<size_t>(t)] < kx) {
        i32 na = -1, nb = -1;
        splitSib(R, R.sibR[static_cast<size_t>(t)], kx, na, nb);
        R.sibR[static_cast<size_t>(t)] = na;
        a = t;
        b = nb;
    } else {
        i32 na = -1, nb = -1;
        splitSib(R, R.sibL[static_cast<size_t>(t)], kx, na, nb);
        R.sibL[static_cast<size_t>(t)] = nb;
        a = na;
        b = t;
    }
}

static i32 sibInsert(Replica& R, i32 t, i32 x) {
    if (t < 0) return x;
    u64 kx = g_keyVals[static_cast<size_t>(x)];
    u64 kt = g_keyVals[static_cast<size_t>(t)];
    if (mix64(kx) > mix64(kt)) {
        i32 a = -1, b = -1;
        splitSib(R, t, kx, a, b);
        R.sibL[static_cast<size_t>(x)] = a;
        R.sibR[static_cast<size_t>(x)] = b;
        return x;
    }
    if (kx < kt) {
        R.sibL[static_cast<size_t>(t)] = sibInsert(R, R.sibL[static_cast<size_t>(t)], x);
    } else {
        R.sibR[static_cast<size_t>(t)] = sibInsert(R, R.sibR[static_cast<size_t>(t)], x);
    }
    return t;
}

// Smallest sibling key greater than kx (i.e. the next one in the layout).
static i32 succSib(Replica& R, i32 t, u64 kx) {
    i32 best = -1;
    while (t >= 0) {
        if (g_keyVals[static_cast<size_t>(t)] > kx) {
            best = t;
            t = R.sibL[static_cast<size_t>(t)];
        } else {
            t = R.sibR[static_cast<size_t>(t)];
        }
    }
    return best;
}

// Insert one character directly under `parentKid` (KID_NONE = virtual root).
// Pre-order layout: a node is followed by its children in descending key order,
// each child followed by its own subtree. The new node therefore goes after
// the subtree of the smallest sibling with a larger key; when it is the largest
// child of all it goes directly after its parent's open marker (document head
// for the root).
static void insertOne(Replica& R, u32 kid, u32 parentKid, u8 ch) {
    u64 key = g_keyVals[static_cast<size_t>(kid)];
    i32 pnode = parentKid == KID_NONE ? -1 : R.openIdx[static_cast<size_t>(parentKid)];
    i32 sibRootKid = pnode >= 0 ? R.croot[static_cast<size_t>(parentKid)] : R.rsib;

    i32 gt = sibRootKid >= 0 ? succSib(R, sibRootKid, key) : -1;
    u32 pos;
    if (gt >= 0) {
        // After the whole subtree (open..close) of the smallest larger sibling.
        pos = rankOf(R, R.closeIdx[static_cast<size_t>(gt)]) + 1;
    } else if (pnode >= 0) {
        // Largest child: directly after the parent's open marker.
        pos = rankOf(R, pnode) + 1;
    } else {
        pos = 0;  // largest root child: document head
    }

    u32 prio = static_cast<u32>(mix64(key ^ 0x5bf03635ULL) >> 16);
    i32 open = static_cast<i32>(R.nd.size());
    {
        Node n;
        n.prio = prio;
        n.kid = kid;
        n.ch = ch;
        n.vs = 1;
        n.vis = 1;
        R.nd.push_back(n);
    }
    {
        Node n;
        n.prio = static_cast<u32>(mix64(key ^ 0x9d2c5680ULL) >> 16);
        n.kid = kid;
        n.close = 1;
        R.nd.push_back(n);
    }
    i32 close = open + 1;

    i32 a = -1, b = -1;
    splitT(R, R.root, pos, a, b);
    R.root = mergeT(R, mergeT(R, mergeT(R, a, open), close), b);
    if (R.root >= 0) R.nd[static_cast<size_t>(R.root)].p = -1;

    i32 ns = sibInsert(R, sibRootKid, static_cast<i32>(kid));
    if (pnode >= 0) {
        R.croot[static_cast<size_t>(parentKid)] = ns;
    } else {
        R.rsib = ns;
    }
    R.present[static_cast<size_t>(kid)] = 1;
    R.openIdx[static_cast<size_t>(kid)] = open;
    R.closeIdx[static_cast<size_t>(kid)] = close;
    ++R.nchars;
}

static void markDeleted(Replica& R, u32 kid) {
    i32 node = R.openIdx[static_cast<size_t>(kid)];
    Node& n = R.nd[static_cast<size_t>(node)];
    if (!n.vs) return;
    n.vs = 0;
    ++R.tomb;
    for (i32 t = node; t >= 0; t = R.nd[static_cast<size_t>(t)].p) pull(R, t);
}

// Apply parked child inserts and parked deletes for `kid`, cascading into
// freshly inserted descendants until the queue drains.
static void resolveKid(Replica& R, u32 kid) {
    R.work.clear();
    R.work.push_back(static_cast<i32>(kid));
    while (!R.work.empty()) {
        u32 k = static_cast<u32>(R.work.back());
        R.work.pop_back();
        i32 d = R.pdelHead[static_cast<size_t>(k)];
        if (d >= 0) {
            R.pdelHead[static_cast<size_t>(k)] = -1;
            while (d >= 0) {
                i32 nx = R.pdelNext[static_cast<size_t>(d)];
                markDeleted(R, k);
                --R.pending;
                d = nx;
            }
        }
        i32 c = R.pinHead[static_cast<size_t>(k)];
        if (c >= 0) {
            R.pinHead[static_cast<size_t>(k)] = -1;
            while (c >= 0) {
                i32 nx = R.pinNext[static_cast<size_t>(c)];
                const Op& op = g_ops[static_cast<size_t>(c)];
                insertOne(R, op.kid, k, op.ch);
                R.work.push_back(static_cast<i32>(op.kid));
                --R.pending;
                c = nx;
            }
        }
    }
}

static void applyOp(Replica& R, u32 oid) {
    growArrays(R, g_keyVals.size(), g_ops.size());
    if (R.applied[oid]) return;  // duplicate retransmission: exact no-op
    R.applied[oid] = 1;
    const Op& op = g_ops[oid];
    if (op.ts > R.clock) R.clock = op.ts;
    if (op.type == OP_INS) {
        u32 kid = op.kid;
        if (R.present[kid]) return;
        if (op.parent != KID_NONE && !R.present[op.parent]) {
            R.pinNext[oid] = R.pinHead[op.parent];
            R.pinHead[op.parent] = static_cast<i32>(oid);
            ++R.pending;
            return;
        }
        insertOne(R, kid, op.parent, op.ch);
        resolveKid(R, kid);
    } else {
        u32 kid = op.kid;
        if (!R.present[kid]) {
            R.pdelNext[oid] = R.pdelHead[kid];
            R.pdelHead[kid] = static_cast<i32>(oid);
            ++R.pending;
            return;
        }
        markDeleted(R, kid);
    }
}

static u32 pushOp(u8 type, u32 site, u32 ts, u64 key, u32 kid, u32 parent, u8 ch) {
    Op op;
    op.key = key;
    op.ts = ts;
    op.kid = kid;
    op.parent = parent;
    op.type = type;
    op.site = static_cast<u8>(site);
    op.ch = ch;
    g_ops.push_back(op);
    return static_cast<u32>(g_ops.size() - 1);
}

static u64 fnv1a(const std::string& s) {
    u64 h = 1469598103934665603ULL;
    for (unsigned char c : s) {
        h ^= c;
        h *= 1099511628211ULL;
    }
    return h;
}

static std::string snapshot(Replica& R) {
    std::string out;
    out.reserve(R.nchars >= R.tomb ? R.nchars - R.tomb : 0);
    std::vector<i32> st;
    st.reserve(64);
    i32 t = R.root;
    while (t >= 0 || !st.empty()) {
        while (t >= 0 && R.nd[static_cast<size_t>(t)].vis) {
            st.push_back(t);
            t = R.nd[static_cast<size_t>(t)].l;
        }
        if (t >= 0) {
            t = -1;  // fully invisible subtree: skip it
            continue;
        }
        t = st.back();
        st.pop_back();
        const Node& n = R.nd[static_cast<size_t>(t)];
        if (n.vs) out.push_back(static_cast<char>(n.ch));
        t = n.r;
    }
    return out;
}

static bool parseI64(const std::string& s, long long& v) {
    if (s.empty()) return false;
    const char* b = s.data();
    const char* e = b + s.size();
    long long x = 0;
    auto res = std::from_chars(b, e, x);
    if (res.ec != std::errc() || res.ptr != e) return false;
    v = x;
    return true;
}

static bool parseU32(const std::string& s, u32& v) {
    if (s.empty() || s[0] == '-') return false;
    const char* b = s.data();
    const char* e = b + s.size();
    unsigned long long x = 0;
    auto res = std::from_chars(b, e, x);
    if (res.ec != std::errc() || res.ptr != e) return false;
    if (x > 0xFFFFFFFFULL) return false;
    v = static_cast<u32>(x);
    return true;
}

static void jsonEscape(const std::string& s, std::string& out) {
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') {
            out.push_back('\\');
            out.push_back(static_cast<char>(c));
        } else if (c < 0x20 || c > 0x7E) {
            char buf[8];
            std::snprintf(buf, sizeof(buf), "\\u%04x", c);
            out += buf;
        } else {
            out.push_back(static_cast<char>(c));
        }
    }
}

static void emitText(Replica& R, u32 r) {
    std::string text = snapshot(R);
    std::string esc;
    esc.reserve(text.size() + 8);
    jsonEscape(text, esc);
    char hx[32];
    std::snprintf(hx, sizeof(hx), "%016llx",
                  static_cast<unsigned long long>(fnv1a(text)));
    std::cout << "{\"op\":\"text\",\"replica\":" << r << ",\"text\":\"" << esc
              << "\",\"len\":" << text.size() << ",\"nodes\":" << R.nchars
              << ",\"tombstones\":" << R.tomb << ",\"pending\":" << R.pending
              << ",\"hash\":\"" << hx << "\"}\n";
}

static void tokenize(const std::string& raw, std::vector<std::string>& t) {
    t.clear();
    size_t i = 0, n = raw.size();
    while (i < n) {
        while (i < n && static_cast<unsigned char>(raw[i]) <= ' ') ++i;
        if (i >= n) break;
        size_t b = i;
        while (i < n && static_cast<unsigned char>(raw[i]) > ' ') ++i;
        t.emplace_back(raw.substr(b, i - b));
    }
}

static int run_script(const std::string& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) return fail_invalid();

    std::ios::sync_with_stdio(false);
    std::cout.setstate(std::ios::goodbit);

    std::vector<Replica> reps;
    bool inited = false;
    std::string raw;
    std::vector<std::string> t;
    std::vector<u32> order;
    std::mt19937_64 rng;

    while (std::getline(in, raw)) {
        size_t hp = raw.find('#');
        if (hp != std::string::npos) raw.resize(hp);
        tokenize(raw, t);
        if (t.empty()) continue;

        if (!inited) {
            if (t[0] != "INIT" || t.size() != 2) return fail_invalid();
            u32 r = 0;
            if (!parseU32(t[1], r) || r < 1 || r > 16) return fail_invalid();
            reps.clear();
            reps.resize(r);
            inited = true;
            continue;
        }

        const std::string& cmd = t[0];

        if (cmd == "LOCAL_INS") {
            if (t.size() != 4) return fail_invalid();
            u32 r = 0, pos = 0;
            if (!parseU32(t[1], r) || r >= reps.size()) return fail_invalid();
            if (!parseU32(t[2], pos)) return fail_invalid();
            const std::string& word = t[3];
            if (word.empty()) return fail_invalid();
            for (unsigned char c : word)
                if (c < 0x21 || c > 0x7E) return fail_invalid();
            Replica& R = reps[r];
            u32 vis = R.root >= 0 ? R.nd[static_cast<size_t>(R.root)].vis : 0;
            if (pos > vis) return fail_invalid();
            u32 parent = KID_NONE;
            if (pos > 0) parent = R.nd[static_cast<size_t>(kthVisible(R, pos - 1))].kid;
            u32 first = static_cast<u32>(g_ops.size()) + 1;
            for (unsigned char c : word) {
                u32 ts = ++R.clock;
                u64 key = makeKey(ts, r);
                u32 kid = internKey(key);
                u32 oid = pushOp(OP_INS, r, ts, key, kid, parent, c);
                applyOp(R, oid);
                parent = kid;
            }
            std::cout << "{\"op\":\"local_ins\",\"replica\":" << r
                      << ",\"first_seq\":" << first
                      << ",\"last_seq\":" << g_ops.size()
                      << ",\"count\":" << word.size() << "}\n";
        } else if (cmd == "LOCAL_DEL") {
            if (t.size() != 4) return fail_invalid();
            u32 r = 0, pos = 0, cnt = 0;
            if (!parseU32(t[1], r) || r >= reps.size()) return fail_invalid();
            if (!parseU32(t[2], pos) || !parseU32(t[3], cnt)) return fail_invalid();
            if (cnt < 1) return fail_invalid();
            Replica& R = reps[r];
            u32 vis = R.root >= 0 ? R.nd[static_cast<size_t>(R.root)].vis : 0;
            if (pos > vis || cnt > vis - pos) return fail_invalid();
            std::vector<u32> kids;
            kids.reserve(cnt);
            for (u32 i = 0; i < cnt; ++i)
                kids.push_back(R.nd[static_cast<size_t>(kthVisible(R, pos + i))].kid);
            u32 first = static_cast<u32>(g_ops.size()) + 1;
            for (u32 kid : kids) {
                u32 ts = ++R.clock;
                u64 key = makeKey(ts, r);
                u32 oid = pushOp(OP_DEL, r, ts, key, kid, KID_NONE, 0);
                applyOp(R, oid);
            }
            std::cout << "{\"op\":\"local_del\",\"replica\":" << r
                      << ",\"first_seq\":" << first
                      << ",\"last_seq\":" << g_ops.size() << ",\"count\":" << cnt
                      << "}\n";
        } else if (cmd == "DELIVER") {
            if (t.size() != 3) return fail_invalid();
            u32 seq = 0, r = 0;
            if (!parseU32(t[1], seq) || !parseU32(t[2], r)) return fail_invalid();
            if (r >= reps.size() || seq < 1 || seq > g_ops.size())
                return fail_invalid();
            applyOp(reps[r], seq - 1);
        } else if (cmd == "DELIVER_RANGE") {
            if (t.size() != 5) return fail_invalid();
            u32 s0 = 0, s1 = 0, r = 0;
            if (!parseU32(t[1], s0) || !parseU32(t[2], s1) || !parseU32(t[3], r))
                return fail_invalid();
            if (r >= reps.size() || s0 < 1 || s1 > g_ops.size() || s0 > s1)
                return fail_invalid();
            bool fwd;
            if (t[4] == "FWD") {
                fwd = true;
            } else if (t[4] == "REV") {
                fwd = false;
            } else {
                return fail_invalid();
            }
            Replica& R = reps[r];
            if (fwd) {
                for (u32 s = s0; s <= s1; ++s) applyOp(R, s - 1);
            } else {
                for (u32 s = s1;; --s) {
                    applyOp(R, s - 1);
                    if (s == s0) break;
                }
            }
        } else if (cmd == "SYNC_ALL") {
            if (t.size() != 2 && t.size() != 3) return fail_invalid();
            bool rev = false;
            if (t[1] == "SHUFFLE") {
                if (t.size() != 3) return fail_invalid();
                long long seed = 0;
                if (!parseI64(t[2], seed)) return fail_invalid();
                rng.seed(static_cast<u64>(seed));
                u32 n = static_cast<u32>(g_ops.size());
                order.resize(n);
                for (u32 i = 0; i < n; ++i) order[i] = i;
                std::shuffle(order.begin(), order.end(), rng);
                std::vector<u32> dup;
                dup.reserve(n / 10 + 1);
                for (u32 i = 0; i < n; ++i)
                    if (rng() % 10 == 0) dup.push_back(order[i]);
                order.insert(order.end(), dup.begin(), dup.end());
            } else {
                if (t[1] != "FWD" && t[1] != "REV") return fail_invalid();
                rev = t[1] == "REV";
                u32 n = static_cast<u32>(g_ops.size());
                order.resize(n);
                for (u32 i = 0; i < n; ++i) order[i] = i;
                if (rev) std::reverse(order.begin(), order.end());
            }
            for (Replica& R : reps) {
                for (u32 id : order) applyOp(R, id);
            }
        } else if (cmd == "TEXT") {
            if (t.size() != 2) return fail_invalid();
            u32 r = 0;
            if (!parseU32(t[1], r) || r >= reps.size()) return fail_invalid();
            emitText(reps[r], r);
        } else if (cmd == "CONVERGED") {
            if (t.size() != 1) return fail_invalid();
            std::string first = reps.empty() ? std::string() : snapshot(reps[0]);
            bool equal = true;
            size_t pend = 0;
            for (size_t i = 0; i < reps.size(); ++i) {
                pend += reps[i].pending;
                if (reps[i].pending) equal = false;  // unresolved causal deps
                if (i && snapshot(reps[i]) != first) equal = false;
            }
            char hx[32];
            std::snprintf(hx, sizeof(hx), "%016llx",
                          static_cast<unsigned long long>(fnv1a(first)));
            std::cout << "{\"op\":\"converged\",\"all_equal\":"
                      << (equal ? "true" : "false")
                      << ",\"pending_total\":" << pend
                      << ",\"len\":" << first.size() << ",\"hash\":\"" << hx
                      << "\"}\n";
        } else {
            return fail_invalid();
        }
    }
    if (!inited) return fail_invalid();
    std::cout.flush();
    return 0;
}

// ---- Built-in stress benchmark -------------------------------------------

static void setupReplica(Replica& R, size_t ops, size_t keys) {
    R.nd.reserve(ops * 2 + 16);
    growArrays(R, keys ? keys : 1, ops ? ops : 1);
}

static int run_bench() {
    using clock = std::chrono::steady_clock;
    constexpr u32 NR = 8;
    constexpr u32 TOTAL = 40000;
    constexpr u32 DELIVERY_PAD = 10;  // 10% duplicate retransmissions

    g_ops.reserve(TOTAL + 8);
    g_keyVals.reserve(TOTAL + 8);
    g_keyIds.init(TOTAL * 2);

    std::vector<Replica> reps(NR);
    std::mt19937_64 rng(0x2024C0FFEEULL);
    const clock::time_point t0 = clock::now();

    for (Replica& R : reps) setupReplica(R, TOTAL + 8, TOTAL + 8);

    while (g_ops.size() < TOTAL) {
        u32 r = static_cast<u32>(rng() % NR);
        Replica& R = reps[r];
        u32 vis = R.root >= 0 ? R.nd[static_cast<size_t>(R.root)].vis : 0;
        bool doInsert = vis == 0 || (rng() % 100) < 55;
        size_t room = TOTAL - g_ops.size();

        if (doInsert) {
            u32 want = 1 + static_cast<u32>(rng() % 4);
            if (want > room) want = static_cast<u32>(room);
            u32 pos = vis ? static_cast<u32>(rng() % (vis + 1)) : 0;
            u32 parent = KID_NONE;
            if (pos > 0) parent = R.nd[static_cast<size_t>(kthVisible(R, pos - 1))].kid;
            for (u32 i = 0; i < want; ++i) {
                u32 ts = ++R.clock;
                u64 key = makeKey(ts, r);
                u32 kid = internKey(key);
                char c = static_cast<char>('a' + (rng() % 26));
                u32 oid = pushOp(OP_INS, r, ts, key, kid, parent, static_cast<u8>(c));
                applyOp(R, oid);
#ifdef CRDT_SELFCHECK
                if (!verifyInvariants(R)) {
                    std::cout << "{\"op\":\"selfcheck\",\"where\":\"bench_ins\",\"oid\":"
                              << oid << "}\n";
                    return 1;
                }
#endif
                parent = kid;
            }
        } else {
            u32 cnt = 1 + static_cast<u32>(rng() % 3);
            if (cnt > vis) cnt = vis;
            u32 pos = vis ? static_cast<u32>(rng() % (vis - cnt + 1)) : 0;
            // Snapshot the targets before deleting: positions shift as the
            // document shrinks.
            std::vector<u32> targets;
            targets.reserve(cnt);
            for (u32 i = 0; i < cnt; ++i)
                targets.push_back(R.nd[static_cast<size_t>(kthVisible(R, pos + i))].kid);
            for (u32 target : targets) {
                u32 ts = ++R.clock;
                u64 key = makeKey(ts, r);
                u32 oid = pushOp(OP_DEL, r, ts, key, target, KID_NONE, 0);
                applyOp(R, oid);
#ifdef CRDT_SELFCHECK
                if (!verifyInvariants(R)) {
                    std::cout << "{\"op\":\"selfcheck\",\"where\":\"bench_del\",\"oid\":"
                              << oid << "}\n";
                    return 1;
                }
#endif
            }
        }

        // Cross-replica drips create genuinely concurrent, out-of-order edits.
        if ((rng() % 3) == 0 && !g_ops.empty()) {
            u32 other = static_cast<u32>(rng() % NR);
            if (other != r) {
                u32 from = static_cast<u32>(rng() % g_ops.size());
                u32 cnt = 1 + static_cast<u32>(rng() % 3);
                for (u32 i = 0; i < cnt && from + i < g_ops.size(); ++i)
                    applyOp(reps[other], from + i);
            }
        }
    }

    // Full mesh sync: every replica consumes every op in its own random order
    // with 10% duplicate retransmissions.
    size_t deliveries = 0;
    std::vector<u32> order(g_ops.size());
    std::vector<u32> dup;
    for (u32 r = 0; r < NR; ++r) {
        for (u32 i = 0; i < g_ops.size(); ++i) order[i] = i;
        std::shuffle(order.begin(), order.end(), rng);
        dup.clear();
        for (u32 id : order)
            if (rng() % 100 < DELIVERY_PAD) dup.push_back(id);
        Replica& R = reps[r];
        for (u32 id : order) {
            applyOp(R, id);
            ++deliveries;
        }
        for (u32 id : dup) {
            applyOp(R, id);
            ++deliveries;
        }
    }

    size_t pending = 0;
    for (Replica& R : reps) pending += R.pending;
    std::string text = snapshot(reps[0]);
    bool allEqual = true;
    for (u32 r = 1; r < NR; ++r) {
        if (snapshot(reps[r]) != text) allEqual = false;
    }

    const double seconds =
        std::chrono::duration<double>(clock::now() - t0).count();
    struct rusage ru {};
    getrusage(RUSAGE_SELF, &ru);
#ifdef __APPLE__
    const double rssMiB = static_cast<double>(ru.ru_maxrss) / (1024.0 * 1024.0);
#else
    const double rssMiB = static_cast<double>(ru.ru_maxrss) / 1024.0;
#endif

    char hx[32];
    std::snprintf(hx, sizeof(hx), "%016llx",
                  static_cast<unsigned long long>(fnv1a(text)));
    bool ok = allEqual && pending == 0 && g_ops.size() == TOTAL;
    std::cout << "{\"op\":\"bench\",\"ok\":" << (ok ? "true" : "false")
              << ",\"ops\":" << g_ops.size() << ",\"deliveries\":" << deliveries
              << ",\"seconds\":" << seconds << ",\"rss_mib\":" << rssMiB
              << ",\"all_equal\":" << (allEqual ? "true" : "false")
              << ",\"pending_total\":" << pending << ",\"len\":" << text.size()
              << ",\"hash\":\"" << hx << "\"}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "run" && argc == 3) return run_script(argv[2]);
    if (cmd == "bench" && argc == 2) return run_bench();
    return 2;
}
