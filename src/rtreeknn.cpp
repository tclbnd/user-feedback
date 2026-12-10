// rtreeknn: zero-dependency dynamic 2D spatial index with exact K-NN.
//
// Dynamic R-tree with fixed-capacity nodes (fanout MAXF), an overlap
// minimizing two-axis split, bottom-up MBR shrinkage on every mutation and
// underflow collapse + reinsertion (delete compression). RANGE uses
// MBR-pruned traversal; KNN uses best-first branch-and-bound over node MBR
// lower bounds with a bounded top-k ordered by (dist2 asc, id asc).
// Distance math uses 128-bit intermediates for full int64 coordinate ranges.

#if defined(__clang__)
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wgnu"
#elif defined(__GNUC__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wpedantic"
#endif
using i128 = __int128_t;
#if defined(__clang__)
#pragma clang diagnostic pop
#elif defined(__GNUC__)
#pragma GCC diagnostic pop
#endif

#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <cerrno>
#include <chrono>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <queue>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <unordered_map>
#include <vector>

namespace {

constexpr int MAXF = 16;                  // max entries per node
constexpr int MINFILL = (MAXF * 2 + 2) / 5; // 6: min entries per split group / node

struct BBox {
    int64_t x1 = 0, y1 = 0, x2 = 0, y2 = 0;
};

struct ObjRec {
    int64_t id = -1;
    BBox bb;
    int32_t leaf = -1; // current leaf node index, maintained by the tree
};

struct Entry {
    BBox bb;
    int64_t id = -1;     // leaf: object id; internal: unused (-1)
    int32_t child = -1;  // internal: child node index; leaf: -1
};

struct Node {
    BBox mbr;
    int64_t minId = 0; // minimum object id in this subtree (tie-aware KNN bound)
    int32_t parent = -1;
    uint16_t cnt = 0;
    bool leaf = true;
    Entry e[MAXF];
};

static inline bool boxValid(const BBox& b) {
    return b.x1 <= b.x2 && b.y1 <= b.y2;
}

static inline bool intersects(const BBox& a, const BBox& q) {
    return a.x1 <= q.x2 && a.x2 >= q.x1 && a.y1 <= q.y2 && a.y2 >= q.y1;
}

static inline void expandInto(BBox& a, const BBox& b) {
    if (b.x1 < a.x1) a.x1 = b.x1;
    if (b.y1 < a.y1) a.y1 = b.y1;
    if (b.x2 > a.x2) a.x2 = b.x2;
    if (b.y2 > a.y2) a.y2 = b.y2;
}

static inline i128 area2(const BBox& b) {
    // Unsigned wrap gives the exact width/height magnitude for valid boxes
    // (lo <= hi in signed order), avoiding signed overflow at int64 extremes.
    uint64_t wx = static_cast<uint64_t>(b.x2) - static_cast<uint64_t>(b.x1);
    uint64_t wy = static_cast<uint64_t>(b.y2) - static_cast<uint64_t>(b.y1);
    return static_cast<i128>(wx) * static_cast<i128>(wy);
}

// Exact squared Euclidean distance from point (qx,qy) to closed rectangle b.
// Unsigned subtraction gives the exact magnitude of an int64 difference.
static inline i128 rectDist2(const BBox& b, int64_t qx, int64_t qy) {
    uint64_t dx = 0, dy = 0;
    if (qx < b.x1) {
        dx = (uint64_t)b.x1 - (uint64_t)qx;
    } else if (qx > b.x2) {
        dx = (uint64_t)qx - (uint64_t)b.x2;
    }
    if (qy < b.y1) {
        dy = (uint64_t)b.y1 - (uint64_t)qy;
    } else if (qy > b.y2) {
        dy = (uint64_t)qy - (uint64_t)b.y2;
    }
    return (i128)dx * (i128)dx + (i128)dy * (i128)dy;
}

static void writeI128(std::ostream& os, i128 v) {
    if (v == 0) { os << '0'; return; }
    char buf[48];
    int n = 0;
    while (v > 0) {
        buf[n++] = char('0' + (int)(v % 10));
        v /= 10;
    }
    while (n > 0) os << buf[--n];
}

static bool parseI64(const std::string& s, int64_t& out) {
    if (s.empty()) return false;
    errno = 0;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (errno == ERANGE || end == s.c_str() || end == nullptr || *end != '\0') return false;
    out = (int64_t)v;
    return true;
}

static int failInvalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

struct KnnResult {
    i128 d;
    int64_t id;
};

// Min-heap frontier entry ordered by lower-bound distance, then node index.
struct KNode {
    i128 key;
    int node;
};
struct KNodeCmp {
    bool operator()(const KNode& a, const KNode& b) const {
        if (a.key != b.key) return a.key > b.key;
        return a.node > b.node;
    }
};

// Bounded top-k set: priority_queue top is the WORST tuple under
// (dist2 asc, id asc), i.e. the k-th best answer currently held.
struct BestRes {
    i128 d;
    int64_t id;
};
struct BestWorstCmp {
    bool operator()(const BestRes& a, const BestRes& b) const {
        if (a.d != b.d) return a.d < b.d;
        return a.id < b.id;
    }
};
static inline bool betterThan(const BestRes& r, const BestRes& w) {
    if (r.d != w.d) return r.d < w.d;
    return r.id < w.id;
}
static inline bool bestResLess(const BestRes& a, const BestRes& b) {
    if (a.d != b.d) return a.d < b.d;
    return a.id < b.id;
}

class RTree {
public:
    std::vector<Node> nodes;
    std::vector<int> freeNodes;
    int root = -1;
    int liveNodes = 0;
    std::unordered_map<int64_t, int32_t>* id2map = nullptr;
    std::vector<ObjRec>* store = nullptr;

    int height() const;
    void noteMoved(int64_t id, int32_t leaf);
    int allocNode(bool leaf);
    void releaseSubtree(int ni);
    void recompute(int ni);
    void propagateUp(int ni);
    int findEntryPos(const Node& n, int64_t id) const;
    int findLeafById(int ni, int64_t id) const;
    void removeChildEntry(int parent, int child);
    void collectObjects(int ni, std::vector<Entry>& out) const;
    int chooseLeaf(int ni, const BBox& bb) const;
    void putEntryCascade(int ni, Entry e);
    void splitNode(int ni, const Entry& extra);
    void insert(int64_t id, const BBox& bb);
    bool erase(int64_t id, int32_t hint);
    bool eraseAtLeaf(int leaf, int64_t id);
    void rangeSearch(const BBox& q, std::vector<int64_t>& out, uint64_t& visited) const;
    void knnSearch(int64_t qx, int64_t qy, size_t k,
                   std::vector<KnnResult>& out, uint64_t& visited) const;
};

int RTree::height() const {
    if (root < 0 || nodes.empty()) return 0;
    int h = 0;
    int c = root;
    while (true) {
        ++h;
        if (nodes[c].leaf || nodes[c].cnt == 0) break;
        c = nodes[c].e[0].child;
    }
    return h;
}

void RTree::noteMoved(int64_t id, int32_t leaf) {
    if (!id2map || !store) return;
    auto it = id2map->find(id);
    if (it != id2map->end()) (*store)[it->second].leaf = leaf;
}

int RTree::allocNode(bool leaf) {
    int ni;
    if (!freeNodes.empty()) {
        ni = freeNodes.back();
        freeNodes.pop_back();
        nodes[ni] = Node{};
    } else {
        ni = static_cast<int>(nodes.size());
        nodes.push_back(Node{});
    }
    nodes[ni].leaf = leaf;
    nodes[ni].parent = -1;
    nodes[ni].cnt = 0;
    ++liveNodes;
    return ni;
}

void RTree::releaseSubtree(int ni) {
    std::vector<int> st;
    st.push_back(ni);
    while (!st.empty()) {
        int c = st.back();
        st.pop_back();
        const Node& n = nodes[c];
        if (!n.leaf) {
            for (uint16_t j = 0; j < n.cnt; ++j) st.push_back(n.e[j].child);
        }
        freeNodes.push_back(c);
        --liveNodes;
    }
}

void RTree::recompute(int ni) {
    Node& n = nodes[ni];
    if (n.cnt == 0) {
        n.mbr = BBox{};
        n.minId = 0;
        return;
    }
    BBox m = n.e[0].bb;
    int64_t mnId = n.leaf ? n.e[0].id : nodes[n.e[0].child].minId;
    for (uint16_t j = 1; j < n.cnt; ++j) {
        expandInto(m, n.e[j].bb);
        if (n.leaf) {
            if (n.e[j].id < mnId) mnId = n.e[j].id;
        } else {
            int64_t cm = nodes[n.e[j].child].minId;
            if (cm < mnId) mnId = cm;
        }
    }
    n.mbr = m;
    n.minId = mnId;
}

// Recompute ni's MBR and refresh the stored MBR of every ancestor entry.
void RTree::propagateUp(int ni) {
    int c = ni;
    recompute(c);
    while (nodes[c].parent != -1) {
        int p = nodes[c].parent;
        Node& pn = nodes[p];
        for (uint16_t j = 0; j < pn.cnt; ++j) {
            if (pn.e[j].child == c) {
                pn.e[j].bb = nodes[c].mbr;
                break;
            }
        }
        recompute(p);
        c = p;
    }
}

int RTree::findEntryPos(const Node& n, int64_t id) const {
    for (uint16_t j = 0; j < n.cnt; ++j) {
        if (n.e[j].id == id) return static_cast<int>(j);
    }
    return -1;
}

int RTree::findLeafById(int ni, int64_t id) const {
    std::vector<int> st;
    st.push_back(ni);
    while (!st.empty()) {
        int c = st.back();
        st.pop_back();
        const Node& n = nodes[c];
        if (n.leaf) {
            if (findEntryPos(n, id) >= 0) return c;
        } else {
            for (uint16_t j = 0; j < n.cnt; ++j) st.push_back(n.e[j].child);
        }
    }
    return -1;
}

void RTree::removeChildEntry(int parent, int child) {
    Node& pn = nodes[parent];
    int pos = -1;
    for (uint16_t j = 0; j < pn.cnt; ++j) {
        if (pn.e[j].child == child) { pos = static_cast<int>(j); break; }
    }
    if (pos < 0) return;
    int last = static_cast<int>(pn.cnt) - 1;
    if (pos != last) pn.e[pos] = pn.e[last];
    --pn.cnt;
}

void RTree::collectObjects(int ni, std::vector<Entry>& out) const {
    std::vector<int> st;
    st.push_back(ni);
    while (!st.empty()) {
        int c = st.back();
        st.pop_back();
        const Node& n = nodes[c];
        if (n.leaf) {
            for (uint16_t j = 0; j < n.cnt; ++j) out.push_back(n.e[j]);
        } else {
            for (uint16_t j = 0; j < n.cnt; ++j) st.push_back(n.e[j].child);
        }
    }
}

int RTree::chooseLeaf(int ni, const BBox& bb) const {
    const Node& n = nodes[ni];
    if (n.leaf) return ni;
    int bestPos = 0;
    i128 bestEnl = 0;
    i128 bestArea = 0;
    bool have = false;
    for (uint16_t j = 0; j < n.cnt; ++j) {
        const BBox& cb = n.e[j].bb;
        i128 oldA = area2(cb);
        BBox u = cb;
        expandInto(u, bb);
        i128 enl = area2(u) - oldA;
        if (!have || enl < bestEnl || (enl == bestEnl && oldA < bestArea)) {
            have = true;
            bestEnl = enl;
            bestArea = oldA;
            bestPos = static_cast<int>(j);
        }
    }
    return chooseLeaf(n.e[bestPos].child, bb);
}

// Split an overflowing node (its MAXF entries plus `extra` = MAXF+1 items).
// Chooses axis and contiguous cut minimizing overlap then total area.
void RTree::splitNode(int ni, const Entry& extra) {
    Entry all[MAXF + 1];
    for (int j = 0; j < nodes[ni].cnt; ++j) all[j] = nodes[ni].e[j];
    const int total = static_cast<int>(nodes[ni].cnt) + 1;
    all[nodes[ni].cnt] = extra;

    int order[MAXF + 1];
    for (int i = 0; i < total; ++i) order[i] = i;

    int bestK = -1;
    int bestAxis = 0;
    i128 bestOverlap = 0;
    i128 bestAreaSum = 0;
    bool haveBest = false;

    for (int axis = 0; axis < 2; ++axis) {
        std::sort(order, order + total, [&](int a, int b) {
            const BBox& ba = all[a].bb;
            const BBox& bb = all[b].bb;
            int64_t la = (axis == 0) ? ba.x1 : ba.y1;
            int64_t lb = (axis == 0) ? bb.x1 : bb.y1;
            if (la != lb) return la < lb;
            int64_t ha = (axis == 0) ? ba.x2 : ba.y2;
            int64_t hb = (axis == 0) ? bb.x2 : bb.y2;
            if (ha != hb) return ha < hb;
            return a < b;
        });
        for (int k = MINFILL; k <= total - MINFILL; ++k) {
            BBox A = all[order[0]].bb;
            for (int i = 1; i < k; ++i) expandInto(A, all[order[i]].bb);
            BBox B = all[order[k]].bb;
            for (int i = k + 1; i < total; ++i) expandInto(B, all[order[i]].bb);

            i128 ov = 0;
            if (intersects(A, B)) {
                i128 ow = (i128)std::min(A.x2, B.x2) - (i128)std::max(A.x1, B.x1);
                i128 oh = (i128)std::min(A.y2, B.y2) - (i128)std::max(A.y1, B.y1);
                if (ow > 0 && oh > 0) ov = ow * oh;
            }
            i128 sumA = area2(A) + area2(B);
            if (!haveBest || ov < bestOverlap ||
                (ov == bestOverlap && sumA < bestAreaSum)) {
                haveBest = true;
                bestOverlap = ov;
                bestAreaSum = sumA;
                bestK = k;
                bestAxis = axis;
            }
        }
    }

    // Re-sort along the winning axis and materialize the two groups.
    std::sort(order, order + total, [&](int a, int b) {
        const BBox& ba = all[a].bb;
        const BBox& bb = all[b].bb;
        int64_t la = (bestAxis == 0) ? ba.x1 : ba.y1;
        int64_t lb = (bestAxis == 0) ? bb.x1 : bb.y1;
        if (la != lb) return la < lb;
        int64_t ha = (bestAxis == 0) ? ba.x2 : ba.y2;
        int64_t hb = (bestAxis == 0) ? bb.x2 : bb.y2;
        if (ha != hb) return ha < hb;
        return a < b;
    });

    const int ka = bestK;
    const int kb = total - bestK;
    const int p = nodes[ni].parent;
    const bool isLeaf = nodes[ni].leaf;

    // Access the pool only by index here: allocNode() below may reallocate
    // the nodes vector, so no Node& may be held across it.
    nodes[ni].cnt = static_cast<uint16_t>(ka);
    for (int i = 0; i < ka; ++i) nodes[ni].e[i] = all[order[i]];
    recompute(ni);

    const int sn = allocNode(isLeaf);
    nodes[sn].cnt = static_cast<uint16_t>(kb);
    for (int i = 0; i < kb; ++i) nodes[sn].e[i] = all[order[ka + i]];
    recompute(sn);

    if (isLeaf) {
        for (int i = 0; i < ka; ++i) noteMoved(nodes[ni].e[i].id, ni);
        for (int i = 0; i < kb; ++i) noteMoved(nodes[sn].e[i].id, sn);
    } else {
        // Children moved into the new right node must point back to it.
        for (int i = 0; i < kb; ++i) nodes[nodes[sn].e[i].child].parent = sn;
    }

    if (p == -1) {
        int nr = allocNode(false);
        nodes[nr].cnt = 2;
        nodes[nr].e[0].bb = nodes[ni].mbr;
        nodes[nr].e[0].id = -1;
        nodes[nr].e[0].child = ni;
        nodes[nr].e[1].bb = nodes[sn].mbr;
        nodes[nr].e[1].id = -1;
        nodes[nr].e[1].child = sn;
        recompute(nr);
        nodes[ni].parent = nr;
        nodes[sn].parent = nr;
        root = nr;
    } else {
        for (uint16_t j = 0; j < nodes[p].cnt; ++j) {
            if (nodes[p].e[j].child == ni) {
                nodes[p].e[j].bb = nodes[ni].mbr;
                break;
            }
        }
        nodes[sn].parent = p;
        Entry pe;
        pe.bb = nodes[sn].mbr;
        pe.id = -1;
        pe.child = sn;
        putEntryCascade(p, pe);
    }
}

void RTree::putEntryCascade(int ni, Entry e) {
    if (nodes[ni].cnt < MAXF) {
        int pos = static_cast<int>(nodes[ni].cnt);
        nodes[ni].e[pos] = e;
        ++nodes[ni].cnt;
        if (nodes[ni].leaf && e.id >= 0) noteMoved(e.id, ni);
        propagateUp(ni);
        return;
    }
    splitNode(ni, e);
}

void RTree::insert(int64_t id, const BBox& bb) {
    if (root < 0) root = allocNode(true);
    int leaf = chooseLeaf(root, bb);
    Entry e;
    e.bb = bb;
    e.id = id;
    e.child = -1;
    putEntryCascade(leaf, e);
}

bool RTree::erase(int64_t id, int32_t hint) {
    int leaf = -1;
    if (hint >= 0 && hint < static_cast<int>(nodes.size()) &&
        nodes[hint].leaf && findEntryPos(nodes[hint], id) >= 0) {
        leaf = hint;
    }
    if (leaf < 0) leaf = findLeafById(root, id);
    if (leaf < 0) return false;
    return eraseAtLeaf(leaf, id);
}

bool RTree::eraseAtLeaf(int leaf, int64_t id) {
    int pos = findEntryPos(nodes[leaf], id);
    if (pos < 0) return false;

    // Swap-remove the target entry.
    int last = static_cast<int>(nodes[leaf].cnt) - 1;
    if (pos != last) nodes[leaf].e[pos] = nodes[leaf].e[last];
    --nodes[leaf].cnt;

    std::vector<Entry> orphans;
    int cur = leaf;
    while (true) {
        recompute(cur);
        int p = nodes[cur].parent;
        if (p == -1) {
            // Root: collapse a lone internal child to keep the tree compact.
            // The old root itself is detached and recycled (its sole child
            // becomes the new root; the child subtree stays live).
            if (!nodes[cur].leaf && nodes[cur].cnt == 1) {
                int ch = nodes[cur].e[0].child;
                nodes[ch].parent = -1;
                root = ch;
                freeNodes.push_back(cur);
                --liveNodes;
            }
            break;
        }
        if (nodes[cur].cnt < MINFILL) {
            // Underflow: detach and collapse this node (and descendants),
            // then reinsert every surviving object through normal insert.
            collectObjects(cur, orphans);
            removeChildEntry(p, cur);
            releaseSubtree(cur);
            cur = p;
            continue;
        }
        propagateUp(cur);
        break;
    }

    for (const Entry& o : orphans) insert(o.id, o.bb);
    return true;
}

void RTree::rangeSearch(const BBox& q, std::vector<int64_t>& out, uint64_t& visited) const {
    visited = 0;
    if (root < 0) return;
    std::vector<int> st;
    st.push_back(root);
    while (!st.empty()) {
        int ni = st.back();
        st.pop_back();
        ++visited;
        const Node& n = nodes[ni];
        if (!intersects(n.mbr, q)) continue;
        if (n.leaf) {
            for (uint16_t j = 0; j < n.cnt; ++j) {
                if (intersects(n.e[j].bb, q)) out.push_back(n.e[j].id);
            }
        } else {
            for (uint16_t j = 0; j < n.cnt; ++j) st.push_back(n.e[j].child);
        }
    }
}

void RTree::knnSearch(int64_t qx, int64_t qy, size_t k,
                      std::vector<KnnResult>& out, uint64_t& visited) const {
    out.clear();
    visited = 0;
    if (k == 0 || root < 0 || nodes[root].cnt == 0) return;

    std::priority_queue<KNode, std::vector<KNode>, KNodeCmp> pq;
    pq.push(KNode{rectDist2(nodes[root].mbr, qx, qy), root});

    std::priority_queue<BestRes, std::vector<BestRes>, BestWorstCmp> best;

    while (!pq.empty()) {
        KNode cur = pq.top();
        pq.pop();
        ++visited; // every dequeued node is an index node actually inspected

        // Distance-only global stop: the min-heap orders by lower-bound key,
        // so once the popped key exceeds the current k-th distance every
        // remaining frontier is hopeless.
        if (best.size() == k && cur.key > best.top().d) break;

        // Tie-aware lexicographic bound (mbrDist2, subtreeMinId): at equal
        // distance, a subtree whose smallest id is already larger than the
        // current k-th id cannot improve the (dist2, id) ordered answer.
        if (best.size() == k && cur.key == best.top().d &&
            nodes[cur.node].minId > best.top().id) {
            continue;
        }

        const Node& n = nodes[cur.node];
        if (n.leaf) {
            for (uint16_t j = 0; j < n.cnt; ++j) {
                BestRes r{rectDist2(n.e[j].bb, qx, qy), n.e[j].id};
                if (best.size() < k) {
                    best.push(r);
                } else if (betterThan(r, best.top())) {
                    best.pop();
                    best.push(r);
                }
            }
        } else {
            for (uint16_t j = 0; j < n.cnt; ++j) {
                int ch = n.e[j].child;
                pq.push(KNode{rectDist2(nodes[ch].mbr, qx, qy), ch});
            }
        }
    }

    std::vector<BestRes> v;
    v.reserve(best.size());
    while (!best.empty()) {
        v.push_back(best.top());
        best.pop();
    }
    std::sort(v.begin(), v.end(), bestResLess);
    out.reserve(v.size());
    for (const BestRes& r : v) out.push_back(KnnResult{r.d, r.id});
}

class Engine {
public:
    RTree tree;
    std::vector<ObjRec> objs;
    std::unordered_map<int64_t, int32_t> id2idx;
    size_t live = 0;

    Engine() {
        id2idx.max_load_factor(0.7f);
        id2idx.reserve(200000);
        tree.id2map = &id2idx;
        tree.store = &objs;
    }

    bool insertObject(int64_t id, const BBox& b) {
        if (id2idx.find(id) != id2idx.end()) return false;
        int32_t idx = static_cast<int32_t>(objs.size());
        ObjRec rec;
        rec.id = id;
        rec.bb = b;
        rec.leaf = -1;
        objs.push_back(rec);
        id2idx.emplace(id, idx);
        tree.insert(id, b);
        ++live;
        return true;
    }

    bool deleteObject(int64_t id) {
        auto it = id2idx.find(id);
        if (it == id2idx.end()) return false;
        int32_t idx = it->second;
        int32_t hint = objs[idx].leaf;
        if (!tree.erase(id, hint)) return false;

        int32_t last = static_cast<int32_t>(objs.size()) - 1;
        if (idx != last) {
            objs[idx] = objs[last];
            id2idx[objs[idx].id] = idx;
        }
        objs.pop_back();
        id2idx.erase(it);
        --live;
        return true;
    }

    bool updateObject(int64_t id, const BBox& b) {
        auto it = id2idx.find(id);
        if (it == id2idx.end()) return false;
        int32_t idx = it->second;
        int32_t hint = objs[idx].leaf;
        tree.erase(id, hint); // remove old rectangle (compaction may reinsert others)
        objs[idx].bb = b;
        tree.insert(id, b);   // place new rectangle; refreshes leaf hint
        return true;
    }
};

// Returns false when the line is a protocol/parameter violation (caller emits
// {"error":"INVALID"} and exits 1). Unknown ids for DELETE/UPDATE are normal
// responses with found:false, not protocol errors.
static bool handleCommand(Engine& eng, const std::vector<std::string>& t) {
    if (t.empty()) return true;
    const std::string& op = t[0];

    if (op == "INSERT") {
        if (t.size() != 6) return false;
        int64_t id, x1, y1, x2, y2;
        if (!parseI64(t[1], id) || id < 0) return false;
        if (!parseI64(t[2], x1) || !parseI64(t[3], y1) ||
            !parseI64(t[4], x2) || !parseI64(t[5], y2)) return false;
        BBox b{x1, y1, x2, y2};
        if (!boxValid(b)) return false;
        if (!eng.insertObject(id, b)) return false; // duplicate id
        return true;
    }

    if (op == "DELETE") {
        if (t.size() != 2) return false;
        int64_t id;
        if (!parseI64(t[1], id) || id < 0) return false;
        bool found = eng.deleteObject(id);
        std::cout << "{\"op\":\"delete\",\"id\":" << id
                  << ",\"found\":" << (found ? "true" : "false") << "}\n";
        return true;
    }

    if (op == "UPDATE") {
        if (t.size() != 6) return false;
        int64_t id, x1, y1, x2, y2;
        if (!parseI64(t[1], id) || id < 0) return false;
        if (!parseI64(t[2], x1) || !parseI64(t[3], y1) ||
            !parseI64(t[4], x2) || !parseI64(t[5], y2)) return false;
        BBox b{x1, y1, x2, y2};
        if (!boxValid(b)) return false;
        bool found = eng.updateObject(id, b);
        std::cout << "{\"op\":\"update\",\"id\":" << id
                  << ",\"found\":" << (found ? "true" : "false") << "}\n";
        return true;
    }

    if (op == "RANGE") {
        if (t.size() != 5) return false;
        int64_t x1, y1, x2, y2;
        if (!parseI64(t[1], x1) || !parseI64(t[2], y1) ||
            !parseI64(t[3], x2) || !parseI64(t[4], y2)) return false;
        BBox q{x1, y1, x2, y2};
        std::vector<int64_t> ids;
        uint64_t visited = 0;
        eng.tree.rangeSearch(q, ids, visited);
        std::sort(ids.begin(), ids.end());
        ids.erase(std::unique(ids.begin(), ids.end()), ids.end());
        std::cout << "{\"op\":\"range\",\"count\":" << ids.size() << ",\"ids\":[";
        for (size_t i = 0; i < ids.size(); ++i) {
            if (i) std::cout << ',';
            std::cout << ids[i];
        }
        std::cout << "],\"nodes_visited\":" << visited << "}\n";
        return true;
    }

    if (op == "KNN") {
        if (t.size() != 4) return false;
        int64_t qx, qy, kraw;
        if (!parseI64(t[1], qx) || !parseI64(t[2], qy) ||
            !parseI64(t[3], kraw) || kraw < 1) return false;
        size_t k = static_cast<size_t>(kraw);
        std::vector<KnnResult> res;
        uint64_t visited = 0;
        eng.tree.knnSearch(qx, qy, k, res, visited);
        std::cout << "{\"op\":\"knn\",\"count\":" << res.size() << ",\"items\":[";
        for (size_t i = 0; i < res.size(); ++i) {
            if (i) std::cout << ',';
            std::cout << '[' << res[i].id << ',';
            writeI128(std::cout, res[i].d);
            std::cout << ']';
        }
        std::cout << "],\"nodes_visited\":" << visited << "}\n";
        return true;
    }

    if (op == "STATS") {
        if (t.size() != 1) return false;
        std::cout << "{\"op\":\"stats\",\"size\":" << eng.live
                  << ",\"height\":" << eng.tree.height()
                  << ",\"nodes\":" << eng.tree.liveNodes << "}\n";
        return true;
    }

    return false;
}

static int runScript(const std::string& path) {
    std::ifstream in(path);
    if (!in) return failInvalid();

    Engine eng;
    std::string raw;
    bool anyCommand = false;
    while (std::getline(in, raw)) {
        size_t hp = raw.find('#');
        if (hp != std::string::npos) raw.erase(hp);
        std::istringstream iss(raw);
        std::vector<std::string> tokens;
        std::string tok;
        while (iss >> tok) tokens.push_back(tok);
        if (tokens.empty()) continue;
        anyCommand = true;
        if (!handleCommand(eng, tokens)) return failInvalid();
    }
    if (!anyCommand) return failInvalid();
    return 0;
}

struct BenchRng {
    uint64_t s;
    explicit BenchRng(uint64_t seed) : s(seed != 0 ? seed : 0x9e3779b97f4a7c15ULL) {}
    uint64_t u64() {
        uint64_t x = s;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        s = x;
        return x;
    }
    int64_t between(int64_t lo, int64_t hi) {
        uint64_t span = static_cast<uint64_t>(hi - lo) + 1ULL;
        return lo + static_cast<int64_t>(u64() % span);
    }
};

static std::vector<BestRes> bruteKnn(const Engine& eng, int64_t qx, int64_t qy, size_t k) {
    std::priority_queue<BestRes, std::vector<BestRes>, BestWorstCmp> best;
    for (const ObjRec& o : eng.objs) {
        BestRes r{rectDist2(o.bb, qx, qy), o.id};
        if (best.size() < k) {
            best.push(r);
        } else if (betterThan(r, best.top())) {
            best.pop();
            best.push(r);
        }
    }
    std::vector<BestRes> v;
    v.reserve(best.size());
    while (!best.empty()) {
        v.push_back(best.top());
        best.pop();
    }
    std::sort(v.begin(), v.end(), bestResLess);
    return v;
}

static std::vector<int64_t> bruteRange(const Engine& eng, const BBox& q) {
    std::vector<int64_t> ids;
    for (const ObjRec& o : eng.objs) {
        if (intersects(o.bb, q)) ids.push_back(o.id);
    }
    std::sort(ids.begin(), ids.end());
    return ids;
}

static bool knnResultMatch(const std::vector<KnnResult>& got, const std::vector<BestRes>& want) {
    if (got.size() != want.size()) return false;
    for (size_t i = 0; i < got.size(); ++i) {
        if (got[i].id != want[i].id || got[i].d != want[i].d) return false;
    }
    return true;
}

static int runBench() {
    using clock = std::chrono::steady_clock;
    auto tStart = clock::now();

    constexpr int N = 100000;
    constexpr int DEL = 10000;
    constexpr int UPD = 10000;
    constexpr int KQ = 2000;
    constexpr int RQ = 500;
    constexpr size_t K = 16;
    constexpr int KNN_VERIFY_EVERY = 5;   // 400 full-set brute KNN checks (all query strata)
    constexpr int RANGE_VERIFY_EVERY = 4; // 125 full-set brute RANGE checks

    BenchRng rng(20261211ULL);
    std::vector<std::pair<int64_t, int64_t>> clusters;
    clusters.reserve(24);
    for (int c = 0; c < 24; ++c) {
        clusters.emplace_back(rng.between(-80000, 80000), rng.between(-80000, 80000));
    }
    std::vector<std::pair<int64_t, int64_t>> hotspots;
    hotspots.reserve(6);
    for (int h = 0; h < 6; ++h) {
        hotspots.emplace_back(rng.between(-40000, 40000), rng.between(-40000, 40000));
    }

    Engine eng;

    // 100k mixed writes: 40% clustered, 30% hot-spot overlay, 20% uniform
    // random, 10% axis-ordered batch (strictly increasing x).
    for (int i = 0; i < N; ++i) {
        BBox b;
        int kind = i % 10;
        if (kind <= 3) {
            const auto& c = clusters[i % static_cast<int>(clusters.size())];
            int64_t x1 = c.first + rng.between(-4000, 4000);
            int64_t y1 = c.second + rng.between(-4000, 4000);
            b.x1 = x1;
            b.y1 = y1;
            b.x2 = x1 + rng.between(0, 60);
            b.y2 = y1 + rng.between(0, 60);
        } else if (kind <= 6) {
            const auto& h = hotspots[i % static_cast<int>(hotspots.size())];
            int64_t x1 = h.first + rng.between(-120, 120);
            int64_t y1 = h.second + rng.between(-120, 120);
            b.x1 = x1;
            b.y1 = y1;
            b.x2 = x1 + rng.between(0, 40);
            b.y2 = y1 + rng.between(0, 40);
        } else if (kind <= 8) {
            b.x1 = rng.between(-100000, 100000);
            b.y1 = rng.between(-100000, 100000);
            b.x2 = b.x1 + rng.between(0, 300);
            b.y2 = b.y1 + rng.between(0, 300);
        } else {
            int seq = i / 10;
            b.x1 = -60000 + static_cast<int64_t>(seq) * 12;
            b.y1 = rng.between(-20000, 20000);
            b.x2 = b.x1 + rng.between(0, 8);
            b.y2 = b.y1 + rng.between(0, 8);
        }
        eng.insertObject(static_cast<int64_t>(i), b);
    }

    // Distinct random ids for the 10k deletes and 10k cross-region moves.
    std::vector<int64_t> perm(N);
    for (int i = 0; i < N; ++i) perm[i] = i;
    for (int i = N - 1; i > 0; --i) {
        int j = static_cast<int>(rng.u64() % static_cast<uint64_t>(i + 1));
        std::swap(perm[i], perm[j]);
    }
    for (int d = 0; d < DEL; ++d) eng.deleteObject(perm[d]);
    for (int u = 0; u < UPD; ++u) {
        int64_t id = perm[DEL + u];
        BBox b;
        b.x1 = rng.between(-200000, 200000);
        b.y1 = rng.between(-200000, 200000);
        b.x2 = b.x1 + rng.between(0, 500);
        b.y2 = b.y1 + rng.between(0, 500);
        eng.updateObject(id, b);
    }

    uint64_t knnNodesSum = 0;
    uint64_t rangeNodesSum = 0;
    int knnRan = 0;
    int rangeRan = 0;
    int knnVerified = 0;
    int rangeVerified = 0;
    int failures = 0;
    int64_t firstBadSample = -1;

    for (int q = 0; q < KQ; ++q) {
        int64_t qx, qy;
        int kind = q % 4;
        if (kind == 0) {
            const auto& h = hotspots[q % static_cast<int>(hotspots.size())];
            qx = h.first + rng.between(-60, 60);
            qy = h.second + rng.between(-60, 60);
        } else if (kind == 1) {
            const auto& c = clusters[q % static_cast<int>(clusters.size())];
            qx = c.first + rng.between(-3000, 3000);
            qy = c.second + rng.between(-3000, 3000);
        } else if (kind == 2) {
            qx = rng.between(-150000, 150000);
            qy = rng.between(-150000, 150000);
        } else {
            qx = rng.between(-60000, 60000);
            qy = rng.between(-20000, 20000);
        }

        std::vector<KnnResult> res;
        uint64_t nv = 0;
        eng.tree.knnSearch(qx, qy, K, res, nv);
        knnNodesSum += nv;
        ++knnRan;

        if ((q % KNN_VERIFY_EVERY) == 0) {
            std::vector<BestRes> want = bruteKnn(eng, qx, qy, K);
            ++knnVerified;
            if (!knnResultMatch(res, want)) {
                ++failures;
                if (firstBadSample < 0) firstBadSample = q;
            }
        }
    }

    for (int r = 0; r < RQ; ++r) {
        int64_t cx = rng.between(-120000, 120000);
        int64_t cy = rng.between(-120000, 120000);
        int64_t hw = (r % 3 == 0) ? rng.between(200, 2000) : rng.between(10, 300);
        BBox q{cx - hw, cy - hw, cx + hw, cy + hw};

        std::vector<int64_t> ids;
        uint64_t nv = 0;
        eng.tree.rangeSearch(q, ids, nv);
        std::sort(ids.begin(), ids.end());
        ++rangeRan;
        rangeNodesSum += nv;

        if ((r % RANGE_VERIFY_EVERY) == 0) {
            std::vector<int64_t> want = bruteRange(eng, q);
            ++rangeVerified;
            if (ids != want) {
                ++failures;
                if (firstBadSample < 0) firstBadSample = -r - 1;
            }
        }
    }

    auto tEnd = clock::now();
    double seconds = std::chrono::duration<double>(tEnd - tStart).count();

    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    double rssMiB = 0.0;
#if defined(__APPLE__)
    rssMiB = static_cast<double>(ru.ru_maxrss) / (1024.0 * 1024.0); // bytes
#else
    rssMiB = static_cast<double>(ru.ru_maxrss) / 1024.0;             // KiB
#endif

    double avgKnn = static_cast<double>(knnNodesSum) / static_cast<double>(knnRan);
    double avgRange = static_cast<double>(rangeNodesSum) / static_cast<double>(rangeRan);
    bool exact = (failures == 0);
    bool nodesOk = avgKnn <= 120.0;
    bool timeOk = seconds <= 0.50;
    bool memOk = rssMiB <= 48.0;
    bool ok = exact && nodesOk && timeOk && memOk;

    std::cout << std::fixed << std::setprecision(4)
              << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"exact_verified\":" << (exact ? "true" : "false")
              << ",\"seconds\":" << seconds
              << ",\"avg_knn_nodes\":" << std::setprecision(2) << avgKnn
              << ",\"avg_range_nodes\":" << avgRange
              << ",\"peak_rss_mib\":" << std::setprecision(2) << rssMiB
              << ",\"knn_queries\":" << knnRan
              << ",\"range_queries\":" << rangeRan
              << ",\"knn_verified\":" << knnVerified
              << ",\"range_verified\":" << rangeVerified
              << ",\"verify_failures\":" << failures
              << ",\"live_objects\":" << eng.live
              << ",\"tree_height\":" << eng.tree.height()
              << ",\"tree_nodes\":" << eng.tree.liveNodes
              << ",\"nodes_ok\":" << (nodesOk ? "true" : "false")
              << ",\"time_ok\":" << (timeOk ? "true" : "false")
              << ",\"mem_ok\":" << (memOk ? "true" : "false")
              << "}\n";
    if (!exact) std::cerr << "bench brute-force mismatch at sample " << firstBadSample << "\n";
    return ok ? 0 : 1;
}

} // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "run") {
        if (argc != 3) return 2;
        return runScript(argv[2]);
    }
    if (cmd == "bench") {
        if (argc != 2) return 2;
        return runBench();
    }
    return 2;
}
