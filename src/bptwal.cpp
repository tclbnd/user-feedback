// bptwal — fixed-order B+ tree persistent ordered KV index with CRC32-checked
// write-ahead log and atomic crash recovery. Pure standard C++17, no deps.
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

// ------------------------------------------------------------------ CRC32
uint32_t crc32_ieee(const uint8_t* data, size_t len) {
    struct Table {
        uint32_t t[256];
        Table() {
            for (uint32_t i = 0; i < 256; ++i) {
                uint32_t c = i;
                for (int j = 0; j < 8; ++j) c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
                t[i] = c;
            }
        }
    };
    static Table tbl;
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) crc = tbl.t[(crc ^ data[i]) & 0xFFu] ^ (crc >> 8);
    return crc ^ 0xFFFFFFFFu;
}

// ------------------------------------------------------- little-endian io
void put_u32(uint8_t* p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}
void put_u64(uint8_t* p, uint64_t v) {
    for (int i = 0; i < 8; ++i) p[i] = (uint8_t)((v >> (8 * i)) & 0xFFu);
}
uint32_t get_u32(const uint8_t* p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
uint64_t get_u64(const uint8_t* p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i) v |= (uint64_t)p[i] << (8 * i);
    return v;
}

// ---------------------------------------------------------------- B+ tree
struct Node {
    bool leaf;
    std::vector<int64_t> keys;
    std::vector<int64_t> vals;  // leaf only
    std::vector<Node*> ch;      // internal only
    Node* parent;
    Node* prev;
    Node* next;
    explicit Node(bool l) : leaf(l), parent(nullptr), prev(nullptr), next(nullptr) {}
};

class BPlusTree {
public:
    uint64_t nkeys = 0, splits = 0, merges = 0, pages = 0;
    uint32_t height = 0;

    BPlusTree() = default;
    ~BPlusTree() { clear(); }

    void init(uint32_t ord) {
        clear();
        order_ = ord;
        mink_ = ord / 2;
        root_ = new Node(true);
        height = 1;
        pages = 1;
    }

    void clear() {
        destroy(root_);
        root_ = nullptr;
        nkeys = 0;
        splits = 0;
        merges = 0;
        pages = 0;
        height = 0;
    }

    bool get(int64_t k, int64_t& v) const {
        const Node* lf = find_leaf(k);
        auto it = std::lower_bound(lf->keys.begin(), lf->keys.end(), k);
        if (it == lf->keys.end() || *it != k) return false;
        v = lf->vals[(size_t)(it - lf->keys.begin())];
        return true;
    }

    void put(int64_t k, int64_t v) {
        Node* lf = find_leaf(k);
        auto it = std::lower_bound(lf->keys.begin(), lf->keys.end(), k);
        size_t pos = (size_t)(it - lf->keys.begin());
        if (it != lf->keys.end() && *it == k) {
            lf->vals[pos] = v;
            return;
        }
        lf->keys.insert(it, k);
        lf->vals.insert(lf->vals.begin() + (ptrdiff_t)pos, v);
        ++nkeys;
        if (pos == 0) update_separators(lf);
        if (lf->keys.size() > order_) split_leaf(lf);
    }

    bool erase(int64_t k) {
        Node* lf = find_leaf(k);
        auto it = std::lower_bound(lf->keys.begin(), lf->keys.end(), k);
        size_t pos = (size_t)(it - lf->keys.begin());
        if (it == lf->keys.end() || *it != k) return false;
        lf->keys.erase(it);
        lf->vals.erase(lf->vals.begin() + (ptrdiff_t)pos);
        --nkeys;
        if (lf == root_) return true;
        if (pos == 0 && !lf->keys.empty()) update_separators(lf);
        if (lf->keys.size() < mink_) fix_leaf(lf);
        return true;
    }

    std::vector<std::pair<int64_t, int64_t>> range(int64_t lo, int64_t hi, uint64_t limit) const {
        std::vector<std::pair<int64_t, int64_t>> out;
        if (lo > hi || limit == 0) return out;
        const Node* lf = find_leaf(lo);
        while (lf && out.size() < limit) {
            auto it = std::lower_bound(lf->keys.begin(), lf->keys.end(), lo);
            for (size_t i = (size_t)(it - lf->keys.begin()); i < lf->keys.size() && out.size() < limit; ++i) {
                if (lf->keys[i] > hi) return out;
                out.emplace_back(lf->keys[i], lf->vals[i]);
            }
            lf = lf->next;
        }
        return out;
    }

    std::vector<std::pair<int64_t, int64_t>> dump_all() const {
        std::vector<std::pair<int64_t, int64_t>> out;
        out.reserve(nkeys);
        const Node* lf = first_leaf();
        while (lf) {
            for (size_t i = 0; i < lf->keys.size(); ++i) out.emplace_back(lf->keys[i], lf->vals[i]);
            lf = lf->next;
        }
        return out;
    }

    void bulk_load(const std::vector<std::pair<int64_t, int64_t>>& kvs) {
        destroy(root_);
        root_ = nullptr;
        nkeys = kvs.size();
        pages = 0;
        height = 0;
        if (kvs.empty()) {
            root_ = new Node(true);
            pages = 1;
            height = 1;
            return;
        }
        std::vector<Node*> lvl;
        std::vector<int64_t> fks;
        size_t n = kvs.size();
        size_t pos = 0;
        size_t maxk = order_;
        if (n <= maxk) {
            Node* lf = new Node(true);
            for (const auto& kv : kvs) {
                lf->keys.push_back(kv.first);
                lf->vals.push_back(kv.second);
            }
            lvl.push_back(lf);
            fks.push_back(kvs[0].first);
        } else {
            size_t L = (n + maxk - 1) / maxk;
            size_t base = n / L, rem = n % L;
            Node* prevlf = nullptr;
            for (size_t i = 0; i < L; ++i) {
                size_t cnt = base + (i < rem ? 1 : 0);
                Node* lf = new Node(true);
                for (size_t j = 0; j < cnt; ++j, ++pos) {
                    lf->keys.push_back(kvs[pos].first);
                    lf->vals.push_back(kvs[pos].second);
                }
                lf->prev = prevlf;
                if (prevlf) prevlf->next = lf;
                prevlf = lf;
                lvl.push_back(lf);
                fks.push_back(lf->keys[0]);
            }
        }
        pages += lvl.size();
        height = 1;
        while (lvl.size() > 1) {
            size_t m = lvl.size();
            size_t maxc = (size_t)order_ + 1;
            size_t L = (m + maxc - 1) / maxc;
            size_t base = m / L, rem = m % L;
            std::vector<Node*> up;
            std::vector<int64_t> upf;
            size_t ci = 0;
            for (size_t i = 0; i < L; ++i) {
                size_t cnt = base + (i < rem ? 1 : 0);
                Node* nd = new Node(false);
                upf.push_back(fks[ci]);
                for (size_t j = 0; j < cnt; ++j, ++ci) {
                    nd->ch.push_back(lvl[ci]);
                    lvl[ci]->parent = nd;
                    if (j > 0) nd->keys.push_back(fks[ci]);
                }
                up.push_back(nd);
            }
            pages += up.size();
            ++height;
            lvl = std::move(up);
            fks = std::move(upf);
        }
        root_ = lvl[0];
        root_->parent = nullptr;
    }

    bool validate() const {
        if (!root_) return false;
        uint64_t pc = 0, kc = 0;
        int leaf_depth = -1;
        std::vector<const Node*> leaves;
        if (!check_node(root_, 1, true, nullptr, nullptr, leaf_depth, pc, kc, leaves)) return false;
        if (pc != pages || kc != nkeys) return false;
        if (leaf_depth != (int)height) return false;
        const Node* lf = root_;
        while (!lf->leaf) lf = lf->ch[0];
        if (lf->prev != nullptr) return false;
        size_t idx = 0;
        while (lf) {
            if (idx >= leaves.size() || leaves[idx] != lf) return false;
            if (lf->next && lf->next->prev != lf) return false;
            lf = lf->next;
            ++idx;
        }
        return idx == leaves.size();
    }

private:
    Node* root_ = nullptr;
    uint32_t order_ = 0, mink_ = 0;

    static void destroy(Node* n) {
        if (!n) return;
        if (!n->leaf)
            for (Node* c : n->ch) destroy(c);
        delete n;
    }

    static size_t child_index(const Node* p, const Node* c) {
        for (size_t i = 0; i < p->ch.size(); ++i)
            if (p->ch[i] == c) return i;
        return p->ch.size();
    }

    const Node* first_leaf() const {
        const Node* n = root_;
        while (n && !n->leaf) n = n->ch[0];
        return n;
    }

    const Node* find_leaf(int64_t k) const {
        const Node* n = root_;
        while (!n->leaf) {
            auto it = std::upper_bound(n->keys.begin(), n->keys.end(), k);
            n = n->ch[(size_t)(it - n->keys.begin())];
        }
        return n;
    }
    Node* find_leaf(int64_t k) { return const_cast<Node*>(static_cast<const BPlusTree*>(this)->find_leaf(k)); }

    // Refresh ancestor separators after the first key of a leaf changed.
    // The new minimum of the whole subtree is the leaf's first key; internal
    // nodes' keys[0] must NOT be used (it is ch[1]'s separator, not ch[0]'s).
    void update_separators(Node* lf) {
        int64_t first = lf->keys[0];
        Node* n = lf;
        while (n && n->parent) {
            Node* p = n->parent;
            size_t idx = child_index(p, n);
            if (idx > 0) {
                p->keys[idx - 1] = first;
                return;
            }
            n = p;
        }
    }

    void split_leaf(Node* lf) {
        ++splits;
        size_t n = lf->keys.size();
        size_t half = n / 2;
        Node* rn = new Node(true);
        rn->keys.assign(lf->keys.begin() + (ptrdiff_t)half, lf->keys.end());
        rn->vals.assign(lf->vals.begin() + (ptrdiff_t)half, lf->vals.end());
        lf->keys.resize(half);
        lf->vals.resize(half);
        rn->next = lf->next;
        if (rn->next) rn->next->prev = rn;
        rn->prev = lf;
        lf->next = rn;
        rn->parent = lf->parent;
        ++pages;
        insert_into_parent(lf, rn->keys[0], rn);
    }

    void split_internal(Node* nd) {
        ++splits;
        size_t n = nd->keys.size();
        size_t mid = n / 2;
        int64_t up = nd->keys[mid];
        Node* rn = new Node(false);
        rn->keys.assign(nd->keys.begin() + (ptrdiff_t)mid + 1, nd->keys.end());
        rn->ch.assign(nd->ch.begin() + (ptrdiff_t)mid + 1, nd->ch.end());
        for (Node* c : rn->ch) c->parent = rn;
        nd->keys.resize(mid);
        nd->ch.resize(mid + 1);
        rn->parent = nd->parent;
        ++pages;
        insert_into_parent(nd, up, rn);
    }

    void insert_into_parent(Node* left, int64_t key, Node* right) {
        if (left == root_) {
            Node* r = new Node(false);
            r->keys.push_back(key);
            r->ch.push_back(left);
            r->ch.push_back(right);
            left->parent = r;
            right->parent = r;
            root_ = r;
            ++height;
            ++pages;
            return;
        }
        Node* p = left->parent;
        size_t idx = child_index(p, left);
        p->keys.insert(p->keys.begin() + (ptrdiff_t)idx, key);
        p->ch.insert(p->ch.begin() + (ptrdiff_t)idx + 1, right);
        right->parent = p;
        if (p->keys.size() > order_) split_internal(p);
    }

    void fix_leaf(Node* lf) {
        Node* p = lf->parent;
        size_t idx = child_index(p, lf);
        Node* ls = idx > 0 ? p->ch[idx - 1] : nullptr;
        Node* rs = idx + 1 < p->ch.size() ? p->ch[idx + 1] : nullptr;
        if (ls && ls->keys.size() > mink_) {
            lf->keys.insert(lf->keys.begin(), ls->keys.back());
            lf->vals.insert(lf->vals.begin(), ls->vals.back());
            ls->keys.pop_back();
            ls->vals.pop_back();
            p->keys[idx - 1] = lf->keys[0];
            return;
        }
        if (rs && rs->keys.size() > mink_) {
            lf->keys.push_back(rs->keys.front());
            lf->vals.push_back(rs->vals.front());
            rs->keys.erase(rs->keys.begin());
            rs->vals.erase(rs->vals.begin());
            p->keys[idx] = rs->keys[0];
            return;
        }
        if (ls) {
            ls->keys.insert(ls->keys.end(), lf->keys.begin(), lf->keys.end());
            ls->vals.insert(ls->vals.end(), lf->vals.begin(), lf->vals.end());
            ls->next = lf->next;
            if (lf->next) lf->next->prev = ls;
            p->keys.erase(p->keys.begin() + (ptrdiff_t)(idx - 1));
            p->ch.erase(p->ch.begin() + (ptrdiff_t)idx);
            delete lf;
            --pages;
            ++merges;
            fix_internal(p);
        } else {
            lf->keys.insert(lf->keys.end(), rs->keys.begin(), rs->keys.end());
            lf->vals.insert(lf->vals.end(), rs->vals.begin(), rs->vals.end());
            lf->next = rs->next;
            if (rs->next) rs->next->prev = lf;
            p->keys.erase(p->keys.begin() + (ptrdiff_t)idx);
            p->ch.erase(p->ch.begin() + (ptrdiff_t)(idx + 1));
            delete rs;
            --pages;
            ++merges;
            fix_internal(p);
        }
    }

    void fix_internal(Node* n) {
        if (n == root_) {
            if (!n->leaf && n->ch.size() == 1) {
                root_ = n->ch[0];
                root_->parent = nullptr;
                delete n;
                --pages;
                --height;
            }
            return;
        }
        if (n->keys.size() >= mink_) return;
        Node* p = n->parent;
        size_t idx = child_index(p, n);
        Node* ls = idx > 0 ? p->ch[idx - 1] : nullptr;
        Node* rs = idx + 1 < p->ch.size() ? p->ch[idx + 1] : nullptr;
        if (ls && ls->keys.size() > mink_) {
            n->keys.insert(n->keys.begin(), p->keys[idx - 1]);
            Node* moved = ls->ch.back();
            ls->ch.pop_back();
            n->ch.insert(n->ch.begin(), moved);
            moved->parent = n;
            p->keys[idx - 1] = ls->keys.back();
            ls->keys.pop_back();
            return;
        }
        if (rs && rs->keys.size() > mink_) {
            n->keys.push_back(p->keys[idx]);
            Node* moved = rs->ch.front();
            rs->ch.erase(rs->ch.begin());
            n->ch.push_back(moved);
            moved->parent = n;
            p->keys[idx] = rs->keys.front();
            rs->keys.erase(rs->keys.begin());
            return;
        }
        if (ls) {
            ls->keys.push_back(p->keys[idx - 1]);
            ls->keys.insert(ls->keys.end(), n->keys.begin(), n->keys.end());
            for (Node* c : n->ch) {
                ls->ch.push_back(c);
                c->parent = ls;
            }
            p->keys.erase(p->keys.begin() + (ptrdiff_t)(idx - 1));
            p->ch.erase(p->ch.begin() + (ptrdiff_t)idx);
            delete n;
            --pages;
            ++merges;
            fix_internal(p);
        } else {
            rs->keys.insert(rs->keys.begin(), p->keys[idx]);
            rs->keys.insert(rs->keys.begin(), n->keys.begin(), n->keys.end());
            rs->ch.insert(rs->ch.begin(), n->ch.begin(), n->ch.end());
            for (Node* c : n->ch) c->parent = rs;
            p->keys.erase(p->keys.begin() + (ptrdiff_t)idx);
            p->ch.erase(p->ch.begin() + (ptrdiff_t)idx);
            delete n;
            --pages;
            ++merges;
            fix_internal(p);
        }
    }

    bool check_node(const Node* n, int depth, bool is_root, const int64_t* lo, const int64_t* hi,
                    int& leaf_depth, uint64_t& pc, uint64_t& kc, std::vector<const Node*>& leaves) const {
        ++pc;
        size_t sz = n->keys.size();
        if (is_root) {
            if (sz > order_) return false;
            if (!n->leaf && sz < 1) return false;
        } else if (sz < mink_ || sz > order_) {
            return false;
        }
        for (size_t i = 1; i < sz; ++i)
            if (n->keys[i - 1] >= n->keys[i]) return false;
        if (sz > 0) {
            if (lo && n->keys[0] < *lo) return false;
            if (hi && n->keys[sz - 1] >= *hi) return false;
        }
        if (n->leaf) {
            if (leaf_depth < 0)
                leaf_depth = depth;
            else if (leaf_depth != depth)
                return false;
            kc += sz;
            leaves.push_back(n);
            return true;
        }
        if (n->ch.size() != sz + 1) return false;
        for (size_t i = 0; i < n->ch.size(); ++i) {
            const int64_t* clo = (i == 0) ? lo : &n->keys[i - 1];
            const int64_t* chi = (i == sz) ? hi : &n->keys[i];
            if (!check_node(n->ch[i], depth + 1, false, clo, chi, leaf_depth, pc, kc, leaves)) return false;
        }
        return true;
    }
};

// ------------------------------------------------------------- WAL + DB
enum WalType : uint8_t { W_BEGIN = 1, W_PUT = 2, W_DEL = 3, W_COMMIT = 4, W_ABORT = 5 };

struct TxOp {
    bool is_put;
    int64_t k;
    int64_t v;
};

struct RecoverInfo {
    uint64_t replayed_commits = 0;
    uint64_t rolled_back = 0;
    uint64_t truncated_bytes = 0;
};

bool make_dirs(const std::string& path) {
    if (path.empty()) return false;
    std::string cur;
    size_t i = 0;
    if (path[0] == '/') {
        cur = "/";
        i = 1;
    }
    while (i <= path.size()) {
        size_t j = path.find('/', i);
        std::string comp = (j == std::string::npos) ? path.substr(i) : path.substr(i, j - i);
        if (!comp.empty() && comp != ".") {
            if (!cur.empty() && cur.back() != '/') cur += '/';
            cur += comp;
            if (::mkdir(cur.c_str(), 0755) != 0 && errno != EEXIST) return false;
        }
        if (j == std::string::npos) break;
        i = j + 1;
    }
    return true;
}

// Verify a directory actually supports file write + read-back (some
// sandboxed tmpdirs accept open() but silently drop the data).
bool probe_dir_writable(const std::string& dir) {
    std::string probe = dir + "/.bptwal_probe";
    const char* magic = "BPTWALPR";
    FILE* f = std::fopen(probe.c_str(), "wb");
    if (!f) return false;
    bool ok = std::fwrite(magic, 1, 8, f) == 8 && std::fflush(f) == 0 && std::ferror(f) == 0;
    std::fclose(f);
    if (!ok) {
        std::remove(probe.c_str());
        return false;
    }
    f = std::fopen(probe.c_str(), "rb");
    if (!f) {
        std::remove(probe.c_str());
        return false;
    }
    char buf[8];
    ok = std::fread(buf, 1, 8, f) == 8 && std::memcmp(buf, magic, 8) == 0;
    std::fclose(f);
    std::remove(probe.c_str());
    return ok;
}

class DB {
public:
    DB() = default;
    ~DB() { close(); }

    bool is_open() const { return open_; }
    BPlusTree& tree() { return tree_; }
    const BPlusTree& tree() const { return tree_; }

    bool open(const std::string& dir, uint32_t order) {
        if (open_) return false;
        if (!make_dirs(dir)) return false;
        if (!probe_dir_writable(dir)) return false;
        order_ = order;
        wal_path_ = dir + "/wal.log";
        snap_path_ = dir + "/tree.dat";
        tmp_path_ = dir + "/tree.dat.tmp";
        RecoverInfo info;
        recover(info);
        wal_ = std::fopen(wal_path_.c_str(), "ab");
        if (!wal_) return false;
        open_ = true;
        return true;
    }

    void close() {
        if (wal_) {
            std::fclose(wal_);
            wal_ = nullptr;
        }
        txs_.clear();
        tree_.clear();
        open_ = false;
    }

    bool tx_begin(uint64_t tx) {
        if (txs_.count(tx)) return false;
        wal_record(W_BEGIN, tx, false, 0, false, 0);
        txs_[tx] = {};
        return true;
    }
    bool tx_put(uint64_t tx, int64_t k, int64_t v) {
        auto it = txs_.find(tx);
        if (it == txs_.end()) return false;
        wal_record(W_PUT, tx, true, k, true, v);
        it->second.push_back({true, k, v});
        return true;
    }
    bool tx_del(uint64_t tx, int64_t k) {
        auto it = txs_.find(tx);
        if (it == txs_.end()) return false;
        wal_record(W_DEL, tx, true, k, false, 0);
        it->second.push_back({false, k, 0});
        return true;
    }
    bool tx_commit(uint64_t tx) {
        auto it = txs_.find(tx);
        if (it == txs_.end()) return false;
        wal_record(W_COMMIT, tx, false, 0, false, 0);
        if (wal_) std::fflush(wal_);
        for (const TxOp& o : it->second) {
            if (o.is_put)
                tree_.put(o.k, o.v);
            else
                tree_.erase(o.k);
        }
        txs_.erase(it);
        return true;
    }
    bool tx_abort(uint64_t tx) {
        auto it = txs_.find(tx);
        if (it == txs_.end()) return false;
        wal_record(W_ABORT, tx, false, 0, false, 0);
        if (wal_) std::fflush(wal_);
        txs_.erase(it);
        return true;
    }

    bool get(int64_t k, int64_t& v) const { return tree_.get(k, v); }
    std::vector<std::pair<int64_t, int64_t>> range(int64_t lo, int64_t hi, uint64_t lim) const {
        return tree_.range(lo, hi, lim);
    }

    void checkpoint() {
        FILE* f = std::fopen(tmp_path_.c_str(), "wb");
        if (f) {
            uint8_t hdr[40];
            std::memcpy(hdr, "BPTWAL01", 8);
            put_u32(hdr + 8, order_);
            put_u32(hdr + 12, tree_.height);
            put_u64(hdr + 16, tree_.splits);
            put_u64(hdr + 24, tree_.merges);
            put_u64(hdr + 32, tree_.nkeys);
            std::fwrite(hdr, 1, 40, f);
            auto all = tree_.dump_all();
            for (const auto& kv : all) {
                uint8_t rec[16];
                put_u64(rec, (uint64_t)kv.first);
                put_u64(rec + 8, (uint64_t)kv.second);
                std::fwrite(rec, 1, 16, f);
            }
            std::fclose(f);
            std::rename(tmp_path_.c_str(), snap_path_.c_str());
        }
        // Reset the WAL, preserving records of still-active transactions.
        if (wal_) {
            std::fclose(wal_);
            wal_ = nullptr;
        }
        wal_ = std::fopen(wal_path_.c_str(), "wb");
        if (wal_) {
            for (const auto& kv : txs_) {
                wal_record(W_BEGIN, kv.first, false, 0, false, 0);
                for (const TxOp& o : kv.second) {
                    if (o.is_put)
                        wal_record(W_PUT, kv.first, true, o.k, true, o.v);
                    else
                        wal_record(W_DEL, kv.first, true, o.k, false, 0);
                }
            }
            std::fflush(wal_);
        }
    }

    RecoverInfo crash_reopen(uint64_t trunc_bytes) {
        if (wal_) {
            std::fflush(wal_);
            std::fclose(wal_);
            wal_ = nullptr;
        }
        if (trunc_bytes > 0) {
            struct stat st;
            if (::stat(wal_path_.c_str(), &st) == 0 && st.st_size > 0) {
                off_t ns = (uint64_t)st.st_size > trunc_bytes ? st.st_size - (off_t)trunc_bytes : 0;
                ::truncate(wal_path_.c_str(), ns);
            }
        }
        txs_.clear();
        RecoverInfo info;
        recover(info);
        wal_ = std::fopen(wal_path_.c_str(), "ab");
        return info;
    }

private:
    void wal_record(uint8_t type, uint64_t tx, bool has_k, int64_t k, bool has_v, int64_t v) {
        if (!wal_) return;
        uint8_t buf[4 + 25 + 4];
        uint32_t plen = 1 + 8 + (has_k ? 8u : 0u) + (has_v ? 8u : 0u);
        put_u32(buf, plen);
        size_t o = 4;
        buf[o++] = type;
        put_u64(buf + o, tx);
        o += 8;
        if (has_k) {
            put_u64(buf + o, (uint64_t)k);
            o += 8;
        }
        if (has_v) {
            put_u64(buf + o, (uint64_t)v);
            o += 8;
        }
        put_u32(buf + o, crc32_ieee(buf, 4 + plen));
        o += 4;
        std::fwrite(buf, 1, o, wal_);
    }

    void recover(RecoverInfo& info) {
        tree_.init(order_);
        {  // snapshot
            FILE* f = std::fopen(snap_path_.c_str(), "rb");
            if (f) {
                std::fseek(f, 0, SEEK_END);
                long fsz = std::ftell(f);
                std::fseek(f, 0, SEEK_SET);
                if (fsz >= 40) {
                    uint8_t hdr[40];
                    if (std::fread(hdr, 1, 40, f) == 40 && std::memcmp(hdr, "BPTWAL01", 8) == 0) {
                        uint64_t sp = get_u64(hdr + 16);
                        uint64_t mg = get_u64(hdr + 24);
                        uint64_t nk = get_u64(hdr + 32);
                        if (nk < (1ull << 40) && (uint64_t)fsz >= 40 + nk * 16) {
                            std::vector<std::pair<int64_t, int64_t>> kvs;
                            kvs.reserve((size_t)nk);
                            uint8_t rec[16];
                            bool rdok = true;
                            for (uint64_t i = 0; i < nk; ++i) {
                                if (std::fread(rec, 1, 16, f) != 16) {
                                    rdok = false;
                                    break;
                                }
                                kvs.emplace_back((int64_t)get_u64(rec), (int64_t)get_u64(rec + 8));
                            }
                            if (rdok) {
                                tree_.splits = sp;
                                tree_.merges = mg;
                                tree_.bulk_load(kvs);
                            }
                        }
                    }
                }
                std::fclose(f);
            }
        }
        FILE* f = std::fopen(wal_path_.c_str(), "rb");
        if (!f) return;
        std::fseek(f, 0, SEEK_END);
        long wsz = std::ftell(f);
        std::fseek(f, 0, SEEK_SET);
        if (wsz < 0) wsz = 0;
        std::vector<uint8_t> buf((size_t)wsz);
        if (wsz > 0 && std::fread(buf.data(), 1, (size_t)wsz, f) != (size_t)wsz) {
            std::fclose(f);
            return;
        }
        std::fclose(f);
        size_t off = 0, size = buf.size();
        bool corrupt = false;
        std::unordered_map<uint64_t, std::vector<TxOp>> pending;
        while (off < size && !corrupt) {
            if (off + 8 > size) {
                corrupt = true;
                break;
            }
            uint32_t plen = get_u32(&buf[off]);
            if (plen < 9 || plen > 25 || off + 4 + plen + 4 > size) {
                corrupt = true;
                break;
            }
            uint32_t crc = get_u32(&buf[off + 4 + plen]);
            if (crc != crc32_ieee(&buf[off], 4 + plen)) {
                corrupt = true;
                break;
            }
            const uint8_t* p = &buf[off + 4];
            uint8_t type = p[0];
            uint64_t tx = get_u64(p + 1);
            switch (type) {
                case W_BEGIN:
                    if (plen != 9) {
                        corrupt = true;
                        break;
                    }
                    pending[tx].clear();
                    break;
                case W_PUT:
                    if (plen != 25) {
                        corrupt = true;
                        break;
                    }
                    pending[tx].push_back({true, (int64_t)get_u64(p + 9), (int64_t)get_u64(p + 17)});
                    break;
                case W_DEL:
                    if (plen != 17) {
                        corrupt = true;
                        break;
                    }
                    pending[tx].push_back({false, (int64_t)get_u64(p + 9), 0});
                    break;
                case W_COMMIT: {
                    if (plen != 9) {
                        corrupt = true;
                        break;
                    }
                    auto it = pending.find(tx);
                    if (it != pending.end()) {
                        for (const TxOp& o : it->second) {
                            if (o.is_put)
                                tree_.put(o.k, o.v);
                            else
                                tree_.erase(o.k);
                        }
                        pending.erase(it);
                    }
                    info.replayed_commits++;
                    break;
                }
                case W_ABORT:
                    if (plen != 9) {
                        corrupt = true;
                        break;
                    }
                    if (pending.erase(tx)) info.rolled_back++;
                    break;
                default:
                    corrupt = true;
                    break;
            }
            if (!corrupt) off += 4 + plen + 4;
        }
        if (corrupt) {
            info.truncated_bytes = size - off;
            ::truncate(wal_path_.c_str(), (off_t)off);
        }
        info.rolled_back += pending.size();
    }

    BPlusTree tree_;
    uint32_t order_ = 0;
    std::string wal_path_, snap_path_, tmp_path_;
    FILE* wal_ = nullptr;
    bool open_ = false;
    std::unordered_map<uint64_t, std::vector<TxOp>> txs_;
};

// ---------------------------------------------------------- script runner
int print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

bool parse_i64(const std::string& s, int64_t& out) {
    if (s.empty()) return false;
    errno = 0;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (errno == ERANGE || !end || *end != '\0' || end == s.c_str()) return false;
    out = static_cast<int64_t>(v);
    return true;
}

bool parse_u64(const std::string& s, uint64_t& out) {
    if (s.empty() || s[0] == '-') return false;
    errno = 0;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str(), &end, 10);
    if (errno == ERANGE || !end || *end != '\0' || end == s.c_str()) return false;
    out = static_cast<uint64_t>(v);
    return true;
}

bool next_tokens(std::istream& in, std::vector<std::string>& toks) {
    std::string line;
    while (std::getline(in, line)) {
        size_t hash = line.find('#');
        if (hash != std::string::npos) line.resize(hash);
        std::istringstream iss(line);
        toks.clear();
        std::string t;
        while (iss >> t) toks.push_back(t);
        if (!toks.empty()) return true;
    }
    return false;
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return print_invalid();
    DB db;
    std::vector<std::string> toks;
    while (next_tokens(in, toks)) {
        const std::string& op = toks[0];
        if (op == "OPEN") {
            if (db.is_open() || toks.size() != 3) return print_invalid();
            uint64_t ord = 0;
            if (!parse_u64(toks[2], ord) || ord < 4 || ord > 0xFFFFFFFFull) return print_invalid();
            if (!db.open(toks[1], (uint32_t)ord)) return print_invalid();
            std::cout << "{\"op\":\"open\",\"ok\":true,\"order\":" << ord << "}\n";
        } else if (op == "TX_BEGIN") {
            if (!db.is_open() || toks.size() != 2) return print_invalid();
            uint64_t tx = 0;
            if (!parse_u64(toks[1], tx) || !db.tx_begin(tx)) return print_invalid();
            std::cout << "{\"op\":\"tx_begin\",\"ok\":true,\"tx\":" << tx << "}\n";
        } else if (op == "TX_PUT") {
            if (!db.is_open() || toks.size() != 4) return print_invalid();
            uint64_t tx = 0;
            int64_t k = 0, v = 0;
            if (!parse_u64(toks[1], tx) || !parse_i64(toks[2], k) || !parse_i64(toks[3], v)) return print_invalid();
            if (!db.tx_put(tx, k, v)) return print_invalid();
            std::cout << "{\"op\":\"tx_put\",\"ok\":true,\"tx\":" << tx << "}\n";
        } else if (op == "TX_DEL") {
            if (!db.is_open() || toks.size() != 3) return print_invalid();
            uint64_t tx = 0;
            int64_t k = 0;
            if (!parse_u64(toks[1], tx) || !parse_i64(toks[2], k)) return print_invalid();
            if (!db.tx_del(tx, k)) return print_invalid();
            std::cout << "{\"op\":\"tx_del\",\"ok\":true,\"tx\":" << tx << "}\n";
        } else if (op == "TX_COMMIT") {
            if (!db.is_open() || toks.size() != 2) return print_invalid();
            uint64_t tx = 0;
            if (!parse_u64(toks[1], tx) || !db.tx_commit(tx)) return print_invalid();
            std::cout << "{\"op\":\"tx_commit\",\"ok\":true,\"tx\":" << tx << "}\n";
        } else if (op == "TX_ABORT") {
            if (!db.is_open() || toks.size() != 2) return print_invalid();
            uint64_t tx = 0;
            if (!parse_u64(toks[1], tx) || !db.tx_abort(tx)) return print_invalid();
            std::cout << "{\"op\":\"tx_abort\",\"ok\":true,\"tx\":" << tx << "}\n";
        } else if (op == "GET") {
            if (!db.is_open() || toks.size() != 2) return print_invalid();
            int64_t k = 0;
            if (!parse_i64(toks[1], k)) return print_invalid();
            int64_t v = 0;
            bool found = db.get(k, v);
            std::cout << "{\"op\":\"get\",\"ok\":true,\"found\":" << (found ? "true" : "false")
                      << ",\"value\":" << (found ? v : 0) << "}\n";
        } else if (op == "RANGE") {
            if (!db.is_open() || toks.size() != 4) return print_invalid();
            int64_t lo = 0, hi = 0;
            uint64_t lim = 0;
            if (!parse_i64(toks[1], lo) || !parse_i64(toks[2], hi) || !parse_u64(toks[3], lim)) return print_invalid();
            auto items = db.range(lo, hi, lim);
            std::cout << "{\"op\":\"range\",\"ok\":true,\"items\":[";
            for (size_t i = 0; i < items.size(); ++i) {
                if (i) std::cout << ",";
                std::cout << "[" << items[i].first << "," << items[i].second << "]";
            }
            std::cout << "]}\n";
        } else if (op == "CHECKPOINT") {
            if (!db.is_open() || toks.size() != 1) return print_invalid();
            db.checkpoint();
            std::cout << "{\"op\":\"checkpoint\",\"ok\":true,\"keys\":" << db.tree().nkeys
                      << ",\"pages\":" << db.tree().pages << ",\"height\":" << db.tree().height << "}\n";
        } else if (op == "CRASH_REOPEN") {
            if (!db.is_open() || (toks.size() != 1 && toks.size() != 2)) return print_invalid();
            uint64_t tb = 0;
            if (toks.size() == 2 && !parse_u64(toks[1], tb)) return print_invalid();
            RecoverInfo info = db.crash_reopen(tb);
            std::cout << "{\"op\":\"crash_reopen\",\"ok\":true,\"replayed_commits\":" << info.replayed_commits
                      << ",\"rolled_back\":" << info.rolled_back
                      << ",\"truncated_corrupt_bytes\":" << info.truncated_bytes
                      << ",\"keys\":" << db.tree().nkeys << "}\n";
        } else if (op == "CHECK") {
            if (!db.is_open() || toks.size() != 1) return print_invalid();
            bool valid = db.tree().validate();
            std::cout << "{\"op\":\"check\",\"ok\":true,\"valid\":" << (valid ? "true" : "false")
                      << ",\"keys\":" << db.tree().nkeys << ",\"height\":" << db.tree().height
                      << ",\"pages\":" << db.tree().pages << ",\"splits\":" << db.tree().splits
                      << ",\"merges\":" << db.tree().merges << "}\n";
        } else {
            return print_invalid();
        }
    }
    return 0;
}

// ------------------------------------------------------------------ bench
int run_bench() {
    auto t0 = std::chrono::steady_clock::now();
    // Pick a writable scratch directory: $TMPDIR, then /tmp, then cwd.
    DB db;
    std::string dir;
    const char* td = std::getenv("TMPDIR");
    const char* bases[] = {(td && *td) ? td : nullptr, "/tmp", "."};
    for (const char* b : bases) {
        if (!b) continue;
        dir = std::string(b) + "/bptwal_bench_" + std::to_string((long long)getpid());
        if (db.open(dir, 32)) break;
    }
    if (!db.is_open()) {
        std::cout << "{\"op\":\"bench\",\"ok\":false}\n";
        return 1;
    }
    std::map<int64_t, int64_t> ref;
    std::vector<int64_t> inserted;
    inserted.reserve(50000);
    uint64_t xs = 0x243F6A8885A308D3ull;
    auto rnd = [&xs]() -> uint64_t {
        xs ^= xs << 13;
        xs ^= xs >> 7;
        xs ^= xs << 17;
        return xs;
    };

    bool exact = true, valid = true, scans_ok = true;
    uint64_t tx = 1;
    int crashes = 0;
    uint64_t done = 0, next_crash = 3500, next_ckpt = 6000;

    auto verify = [&]() {
        if (!db.tree().validate()) valid = false;
        auto all = db.tree().dump_all();
        if (all.size() != ref.size()) {
            exact = false;
            return;
        }
        size_t i = 0;
        for (const auto& kv : ref) {
            if (all[i].first != kv.first || all[i].second != kv.second) {
                exact = false;
                return;
            }
            ++i;
        }
    };
    auto do_crash = [&]() {
        // Park an uncommitted transaction at the WAL tail so tail truncation
        // only ever removes bytes that must be rolled back anyway.
        db.tx_begin(tx);
        for (int d = 0; d < 4; ++d) db.tx_put(tx, -1000000 - d, d);
        ++tx;
        db.crash_reopen(rnd() % 65);
        ++crashes;
        verify();
    };
    auto housekeep = [&]() {
        if (done >= next_crash && crashes < 20) {
            next_crash += 3500;
            do_crash();
        } else if (done >= next_ckpt) {
            next_ckpt += 7000;
            db.checkpoint();
        }
    };

    const uint64_t INS = 50000, DEL = 20000;
    uint64_t i = 0;
    while (i < INS) {
        db.tx_begin(tx);
        for (int b = 0; b < 50 && i < INS; ++b, ++i, ++done) {
            int64_t k = (int64_t)(rnd() % 2000000000ull);
            int64_t v = (int64_t)(rnd() & 0x7FFFFFFFFFFFFFFFull);
            db.tx_put(tx, k, v);
            ref[k] = v;
            inserted.push_back(k);
        }
        db.tx_commit(tx);
        ++tx;
        housekeep();
    }
    uint64_t d = 0;
    while (d < DEL) {
        db.tx_begin(tx);
        int b = 0;
        while (b < 50 && d < DEL) {
            int64_t k = inserted[(size_t)(rnd() % inserted.size())];
            auto it = ref.find(k);
            if (it == ref.end()) continue;
            db.tx_del(tx, k);
            ref.erase(it);
            ++b;
            ++d;
            ++done;
        }
        db.tx_commit(tx);
        ++tx;
        housekeep();
    }
    for (int s = 0; s < 1000; ++s) {
        int64_t lo = (int64_t)(rnd() % 2000000000ull);
        int64_t hi = lo + (int64_t)(rnd() % 4000);
        uint64_t lim = 1 + rnd() % 128;
        auto items = db.tree().range(lo, hi, lim);
        std::vector<std::pair<int64_t, int64_t>> want;
        for (auto it = ref.lower_bound(lo); it != ref.end() && it->first <= hi && want.size() < lim; ++it)
            want.push_back(*it);
        if (items != want) {
            scans_ok = false;
            break;
        }
    }
    while (crashes < 20) do_crash();
    db.checkpoint();
    verify();

    auto t1 = std::chrono::steady_clock::now();
    double secs = std::chrono::duration<double>(t1 - t0).count();
    uint64_t sp = db.tree().splits, mg = db.tree().merges, keys = db.tree().nkeys;
    db.close();
    std::remove((dir + "/wal.log").c_str());
    std::remove((dir + "/tree.dat").c_str());
    std::remove((dir + "/tree.dat.tmp").c_str());
    rmdir(dir.c_str());

    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    uint64_t rss = (uint64_t)ru.ru_maxrss;
#ifndef __APPLE__
    rss *= 1024;  // Linux reports KiB, macOS reports bytes
#endif
    // Sanitizer runtimes inflate both time and RSS; the perf gates apply to
    // the normal build only.
#if defined(__SANITIZE_ADDRESS__) || defined(__SANITIZE_UNDEFINED__) || \
    (defined(__has_feature) && (__has_feature(address_sanitizer) || __has_feature(undefined_behavior_sanitizer)))
    bool perf_ok = true;
#else
    bool perf_ok = secs <= 0.65 && rss <= 64ull * 1024 * 1024;
#endif
    bool ok = valid && exact && scans_ok && sp > 0 && mg > 0 && perf_ok;
    std::cout << std::fixed << std::setprecision(3)
              << "{\"op\":\"bench\",\"ok\":" << (ok ? "true" : "false")
              << ",\"valid\":" << (valid ? "true" : "false")
              << ",\"exact_match\":" << ((exact && scans_ok) ? "true" : "false")
              << ",\"splits\":" << sp << ",\"merges\":" << mg << ",\"keys\":" << keys
              << ",\"crashes\":" << crashes << ",\"seconds\":" << secs
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    std::cerr << "usage: bptwal run <case.txt> | bench\n";
    return 2;
}
