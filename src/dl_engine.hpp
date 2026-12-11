#pragma once

#include "dl_parse.hpp"

#include <climits>
#include <functional>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace dl {

struct RuleError {
    std::string code;
    explicit RuleError(std::string c) : code(std::move(c)) {}
};

struct Schema {
    std::unordered_map<std::string, int> pidOf;
    std::vector<std::string> name;
    std::vector<int> arity;
    int pid(const std::string& n) const {
        auto it = pidOf.find(n);
        return it == pidOf.end() ? -1 : it->second;
    }
};

struct TermRef {
    bool isVar = false;
    bool anon = false;
    int varId = -1;
    RVal cv;
};

struct AtomPlan {
    int kind = 0; // 0 positive relation, 1 negative relation, 2 comparison
    int pid = -1;
    std::vector<TermRef> args;
    std::string op;
    TermRef l, r;
};

struct RulePlan {
    const Rule* src = nullptr;
    int headPid = -1;
    std::vector<TermRef> head;
    std::vector<AtomPlan> atoms;
    std::vector<int> joinOrder; // indices into atoms[] (positive atoms only)
    int varCount = 0;
};

struct Plan {
    Schema schema;
    std::vector<int> strat;
    int strataCount = 1;
    int compCount = 0;
    std::vector<int> compOf;
    std::vector<std::vector<int>> compMembers;
    std::vector<std::vector<int>> compRules;
    std::vector<int> compOrder;
    std::vector<RulePlan> rules;
};

struct GraphEdge {
    int to;
    bool neg;
};

inline void checkRuleSafety(const Rule& r) {
    std::unordered_set<std::string> bound;
    for (const Lit& L : r.body) {
        if (!L.neg && !L.cmp) {
            for (const Term& t : L.args) {
                if (t.kind == 0 && t.name != "_") bound.insert(t.name);
            }
        }
    }
    for (const Term& t : r.hargs) {
        if (t.kind == 0) {
            if (t.name == "_") throw RuleError("UNSAFE_RULE");
            if (!bound.count(t.name)) throw RuleError("UNSAFE_RULE");
        }
    }
    for (const Lit& L : r.body) {
        if (L.cmp) {
            const Term* ts[2] = {&L.l, &L.r};
            for (const Term* t : ts) {
                if (t->kind == 0) {
                    if (t->name == "_") throw RuleError("UNSAFE_RULE");
                    if (!bound.count(t->name)) throw RuleError("UNSAFE_RULE");
                }
            }
        } else if (L.neg) {
            for (const Term& t : L.args) {
                if (t.kind == 0 && t.name != "_" && !bound.count(t.name)) {
                    throw RuleError("UNSAFE_RULE");
                }
            }
        }
    }
}

inline std::vector<int> tarjanSCC(const std::vector<std::vector<GraphEdge>>& adj,
                                  int n, int& compCountOut) {
    std::vector<int> index(n, -1), low(n, 0), comp(n, -1), stack;
    std::vector<unsigned char> onStack(n, 0);
    int timer = 0, cc = 0;
    std::function<void(int)> dfs = [&](int v) {
        index[v] = low[v] = timer++;
        stack.push_back(v);
        onStack[v] = 1;
        for (const GraphEdge& e : adj[v]) {
            int w = e.to;
            if (index[w] == -1) {
                dfs(w);
                low[v] = std::min(low[v], low[w]);
            } else if (onStack[w]) {
                low[v] = std::min(low[v], index[w]);
            }
        }
        if (low[v] == index[v]) {
            while (true) {
                int x = stack.back();
                stack.pop_back();
                onStack[x] = 0;
                comp[x] = cc;
                if (x == v) break;
            }
            ++cc;
        }
    };
    for (int i = 0; i < n; ++i)
        if (index[i] == -1) dfs(i);
    compCountOut = cc;
    return comp;
}

inline Plan buildPlan(const Program& prog, StringPool& pool) {
    Plan plan;
    Schema& sc = plan.schema;

    auto reg = [&](const std::string& name, int arity) {
        auto it = sc.pidOf.find(name);
        if (it == sc.pidOf.end()) {
            int id = static_cast<int>(sc.name.size());
            sc.pidOf.emplace(name, id);
            sc.name.push_back(name);
            sc.arity.push_back(arity);
        } else if (sc.arity[it->second] != arity) {
            throw RuleError("INVALID");
        }
    };

    for (const Fact& f : prog.facts) reg(f.pred, static_cast<int>(f.args.size()));
    for (const Rule& r : prog.rules) {
        reg(r.head, static_cast<int>(r.hargs.size()));
        for (const Lit& L : r.body) {
            if (!L.cmp) reg(L.pred, static_cast<int>(L.args.size()));
        }
    }

    for (const Rule& r : prog.rules) checkRuleSafety(r);

    int n = static_cast<int>(sc.name.size());
    std::vector<std::vector<GraphEdge>> adj(n);
    for (const Rule& r : prog.rules) {
        int h = sc.pid(r.head);
        for (const Lit& L : r.body) {
            if (L.cmp) continue;
            int q = sc.pid(L.pred);
            adj[h].push_back({q, L.neg});
        }
    }

    int cc = 0;
    plan.compOf = tarjanSCC(adj, n, cc);
    plan.compCount = cc;

    // A negative dependency edge inside an SCC is an unstratifiable loop.
    for (int v = 0; v < n; ++v) {
        for (const GraphEdge& e : adj[v]) {
            if (e.neg && plan.compOf[v] == plan.compOf[e.to]) {
                throw RuleError("UNSTRATIFIABLE");
            }
        }
    }

    std::vector<std::vector<std::pair<int, bool>>> ced(cc);
    for (int v = 0; v < n; ++v) {
        for (const GraphEdge& e : adj[v]) {
            int cv = plan.compOf[v];
            int cw = plan.compOf[e.to];
            if (cv == cw) continue; // intra-SCC edges are handled inside it
            ced[cv].push_back({cw, e.neg});
        }
    }

    // Numeric stratification levels (negative edges raise the level).
    std::vector<int> level(cc, -1);
    std::function<int(int)> levelDfs = [&](int c) -> int {
        if (level[c] != -1) return level[c];
        int m = 0;
        for (const auto& e : ced[c]) {
            m = std::max(m, levelDfs(e.first) + (e.second ? 1 : 0));
        }
        return level[c] = m;
    };
    for (int c = 0; c < cc; ++c) levelDfs(c);

    plan.strat.resize(n);
    int maxLevel = 0;
    for (int p = 0; p < n; ++p) {
        plan.strat[p] = level[plan.compOf[p]];
        maxLevel = std::max(maxLevel, plan.strat[p]);
    }
    plan.strataCount = maxLevel + 1;

    // Dependency-first SCC order (body SCCs before head SCCs).
    std::vector<unsigned char> seen(cc, 0);
    std::function<void(int)> orderDfs = [&](int c) {
        seen[c] = 1;
        for (const auto& e : ced[c])
            if (!seen[e.first]) orderDfs(e.first);
        plan.compOrder.push_back(c);
    };
    for (int c = 0; c < cc; ++c)
        if (!seen[c]) orderDfs(c);

    plan.compMembers.assign(cc, {});
    for (int p = 0; p < n; ++p)
        plan.compMembers[plan.compOf[p]].push_back(p);

    // Compile every rule into resolved plans.
    plan.rules.reserve(prog.rules.size());
    for (const Rule& r : prog.rules) {
        RulePlan rp;
        rp.src = &r;
        rp.headPid = sc.pid(r.head);

        std::unordered_map<std::string, int> varId;
        auto resolveVar = [&](const std::string& name) -> int {
            auto it = varId.find(name);
            if (it != varId.end()) return it->second;
            int id = rp.varCount++;
            varId.emplace(name, id);
            return id;
        };
        auto resolveTerm = [&](const Term& t) -> TermRef {
            TermRef tr;
            if (t.kind == 0) {
                if (t.name == "_") {
                    tr.isVar = true;
                    tr.anon = true;
                    tr.varId = -1;
                } else {
                    tr.isVar = true;
                    tr.anon = false;
                    tr.varId = resolveVar(t.name);
                }
            } else if (t.kind == 1) {
                tr.isVar = false;
                tr.cv = {t.iv, 0};
            } else {
                tr.isVar = false;
                tr.cv = {static_cast<int64_t>(pool.intern(t.sv)), 1};
            }
            return tr;
        };

        rp.head.reserve(r.hargs.size());
        for (const Term& t : r.hargs) rp.head.push_back(resolveTerm(t));

        rp.atoms.reserve(r.body.size());
        for (const Lit& L : r.body) {
            AtomPlan ap;
            if (L.cmp) {
                ap.kind = 2;
                ap.op = L.op;
                ap.l = resolveTerm(L.l);
                ap.r = resolveTerm(L.r);
            } else {
                ap.kind = L.neg ? 1 : 0;
                ap.pid = sc.pid(L.pred);
                ap.args.reserve(L.args.size());
                for (const Term& t : L.args) ap.args.push_back(resolveTerm(t));
            }
            rp.atoms.push_back(std::move(ap));
        }

        // Greedy deterministic join order: maximize variables already bound
        // by earlier positive atoms; tie break by fewer new variables and
        // finally body position.
        std::vector<int> pos;
        for (int i = 0; i < static_cast<int>(rp.atoms.size()); ++i)
            if (rp.atoms[i].kind == 0) pos.push_back(i);
        std::vector<unsigned char> known(rp.varCount, 0);
        std::vector<unsigned char> placed(rp.atoms.size(), 0);
        for (int step = 0; step < static_cast<int>(pos.size()); ++step) {
            int best = -1;
            int bestBound = -1, bestNew = INT_MAX;
            for (int ai : pos) {
                if (placed[ai]) continue;
                int bound = 0, fresh = 0;
                for (const TermRef& t : rp.atoms[ai].args) {
                    if (t.isVar && !t.anon) {
                        if (known[t.varId]) ++bound;
                        else ++fresh;
                    }
                }
                if (bound > bestBound ||
                    (bound == bestBound && fresh < bestNew) ||
                    (bound == bestBound && fresh == bestNew &&
                     (best == -1 || ai < best))) {
                    best = ai;
                    bestBound = bound;
                    bestNew = fresh;
                }
            }
            placed[best] = 1;
            rp.joinOrder.push_back(best);
            for (const TermRef& t : rp.atoms[best].args)
                if (t.isVar && !t.anon) known[t.varId] = 1;
        }

        plan.rules.push_back(std::move(rp));
    }

    plan.compRules.assign(cc, {});
    for (int ri = 0; ri < static_cast<int>(plan.rules.size()); ++ri) {
        int c = plan.compOf[plan.rules[ri].headPid];
        plan.compRules[c].push_back(ri);
    }
    return plan;
}

class Relation {
public:
    int arity = 1;
    std::vector<RVal> cells;
    std::vector<int32_t> table; // open-addressing dedup table: row index or -1
    bool immutable = false;    // frozen after its SCC / EDB-only

    explicit Relation(int a = 1) : arity(a), table(16, -1) {}

    size_t rows() const { return cells.size() / static_cast<size_t>(arity); }
    const RVal* row(size_t r) const { return cells.data() + r * arity; }

    uint64_t hashRow(const RVal* p) const {
        uint64_t h = 0xcbf29ce484222325ULL;
        for (int c = 0; c < arity; ++c) {
            h ^= hashRVal(p[c]);
            h *= 0x100000001b3ULL;
        }
        return h;
    }

    bool sameRow(const RVal* a, const RVal* b) const {
        for (int c = 0; c < arity; ++c)
            if (!rvalEq(a[c], b[c])) return false;
        return true;
    }

    void rehash(size_t cap) {
        std::vector<int32_t> nt(cap, -1);
        size_t mask = cap - 1;
        for (size_t r = 0; r < rows(); ++r) {
            size_t pos = hashRow(row(r)) & mask;
            while (nt[pos] != -1) pos = (pos + 1) & mask;
            nt[pos] = static_cast<int32_t>(r);
        }
        table.swap(nt);
    }

    // Inserts a tuple if not already present. When out is non-null and the
    // tuple is new, appends its row index (used for semi-naive deltas).
    bool insert(const RVal* vals, std::vector<uint32_t>* out) {
        size_t n = rows();
        if ((n + 1) * 10 >= table.size() * 7) rehash(table.size() * 2);
        uint64_t h = hashRow(vals);
        size_t mask = table.size() - 1;
        size_t pos = h & mask;
        while (table[pos] != -1) {
            uint32_t r = static_cast<uint32_t>(table[pos]);
            if (sameRow(row(r), vals)) return false;
            pos = (pos + 1) & mask;
        }
        uint32_t nr = static_cast<uint32_t>(rows());
        for (int c = 0; c < arity; ++c) cells.push_back(vals[c]);
        table[pos] = static_cast<int32_t>(nr);
        if (out != nullptr) out->push_back(nr);
        return true;
    }
};

// Compact chained hash index over a subset of columns. Hash collisions are
// resolved by full key verification in probe().
class HashIndex {
public:
    const Relation* rel;
    std::vector<int> cols;
    std::vector<uint32_t> head;
    std::vector<uint32_t> entRow;
    std::vector<uint32_t> entNext;

    HashIndex(const Relation& r, const std::vector<int>& keyCols,
              const std::vector<uint32_t>* rowList = nullptr)
        : rel(&r), cols(keyCols) {
        size_t n = rowList != nullptr ? rowList->size() : r.rows();
        size_t cap = 16;
        while (cap < n * 2 + 8) cap <<= 1;
        head.assign(cap, 0xFFFFFFFFu);
        entRow.reserve(n);
        entNext.reserve(n);
        for (size_t i = 0; i < n; ++i) {
            uint32_t rr = rowList != nullptr ? (*rowList)[i]
                                             : static_cast<uint32_t>(i);
            uint64_t h = hashCols(r.row(rr), cols);
            size_t b = h & (cap - 1);
            uint32_t e = static_cast<uint32_t>(entRow.size());
            entRow.push_back(rr);
            entNext.push_back(head[b]);
            head[b] = e;
        }
    }

    static uint64_t hashCols(const RVal* p, const std::vector<int>& cs) {
        uint64_t h = 0xcbf29ce484222325ULL;
        for (int c : cs) {
            h ^= hashRVal(p[c]);
            h *= 0x100000001b3ULL;
        }
        return h;
    }

    template <class F>
    void probe(const RVal* keys, F&& yield) const {
        uint64_t h = 0xcbf29ce484222325ULL;
        for (size_t i = 0; i < cols.size(); ++i) {
            h ^= hashRVal(keys[i]);
            h *= 0x100000001b3ULL;
        }
        size_t b = h & (head.size() - 1);
        for (uint32_t e = head[b]; e != 0xFFFFFFFFu; e = entNext[e]) {
            uint32_t rr = entRow[e];
            const RVal* p = rel->row(rr);
            bool ok = true;
            for (size_t i = 0; i < cols.size(); ++i) {
                if (!rvalEq(p[cols[i]], keys[i])) { ok = false; break; }
            }
            if (ok) yield(rr);
        }
    }
};

inline std::vector<uint32_t> sortRows(const Relation& r,
                                      const StringPool& pool) {
    std::vector<uint32_t> order(r.rows());
    for (uint32_t i = 0; i < order.size(); ++i) order[i] = i;
    std::sort(order.begin(), order.end(), [&](uint32_t a, uint32_t b) {
        for (int c = 0; c < r.arity; ++c) {
            int cmp = compareRVal(r.row(a)[c], r.row(b)[c], pool);
            if (cmp != 0) return cmp < 0;
        }
        return false;
    });
    return order;
}

template <class Sink>
inline void writeTuples(Sink& out, const Relation& r,
                        const std::vector<uint32_t>& order,
                        const StringPool& pool) {
    out.ch('[');
    for (size_t i = 0; i < order.size(); ++i) {
        if (i != 0) out.ch(',');
        out.ch('[');
        const RVal* p = r.row(order[i]);
        for (int c = 0; c < r.arity; ++c) {
            if (c != 0) out.ch(',');
            writeRVal(out, p[c], pool);
        }
        out.ch(']');
    }
    out.ch(']');
}

class Engine {
public:
    const Program& prog;
    const Plan& plan;
    StringPool& pool;
    std::vector<Relation> rels;
    long long derivedCount = 0;
    std::map<std::pair<int, std::vector<int>>, std::unique_ptr<HashIndex>> cache;

    Engine(const Program& p, const Plan& pl, StringPool& po)
        : prog(p), plan(pl), pool(po) {
        rels.reserve(plan.schema.name.size());
        for (int a : plan.schema.arity) rels.emplace_back(a);
    }

    void loadFacts() {
        for (const Fact& f : prog.facts) {
            int pid = plan.schema.pid(f.pred);
            Relation& r = rels[pid];
            std::vector<RVal> vals;
            vals.reserve(f.args.size());
            for (const Term& t : f.args) {
                if (t.kind == 1) vals.push_back({t.iv, 0});
                else vals.push_back({static_cast<int64_t>(pool.intern(t.sv)), 1});
            }
            r.insert(vals.data(), nullptr);
        }
    }

    const HashIndex* getIndex(int pid, const std::vector<int>& cols) {
        auto key = std::make_pair(pid, cols);
        auto it = cache.find(key);
        if (it != cache.end()) return it->second.get();
        auto up = std::make_unique<HashIndex>(rels[pid], cols, nullptr);
        const HashIndex* ptr = up.get();
        cache.emplace(std::move(key), std::move(up));
        return ptr;
    }

    void evaluate() {
        delta_.assign(rels.size(), {});
        nextDelta_.assign(rels.size(), {});
        nonRecDone_.assign(plan.rules.size(), 0);
        for (int c : plan.compOrder) evaluateSCC(c);
    }

    void evaluateSCC(int c);

private:
    std::vector<std::vector<uint32_t>> delta_;
    std::vector<std::vector<uint32_t>> nextDelta_;
    std::vector<unsigned char> nonRecDone_;
};

class RuleRunner {
public:
    RuleRunner(Engine& eng, const RulePlan& rp, Relation& head,
               std::vector<uint32_t>* out,
               const std::vector<uint32_t>* deltaRows, int deltaAtom)
        : eng_(eng), rp_(rp), head_(head), out_(out),
          deltaRows_(deltaRows), deltaAtom_(deltaAtom),
          bv_(rp.varCount), bb_(rp.varCount, 0), headBuf_(rp.head.size()) {
        buildSteps();
    }

    void run() { rec(0); }

private:
    struct Step {
        int atomIdx = -1;
        const Relation* rel = nullptr;
        const std::vector<uint32_t>* rows = nullptr; // null => all rows
        std::vector<int> keyCols;
        const HashIndex* cidx = nullptr;
        std::unique_ptr<HashIndex> eidx;
    };

    Engine& eng_;
    const RulePlan& rp_;
    Relation& head_;
    std::vector<uint32_t>* out_;
    const std::vector<uint32_t>* deltaRows_;
    int deltaAtom_;
    std::vector<RVal> bv_;
    std::vector<unsigned char> bb_;
    std::vector<int> undo_;
    std::vector<RVal> headBuf_;
    std::vector<Step> steps_;

    void buildSteps() {
        std::vector<unsigned char> known(rp_.varCount, 0);
        for (int d = 0; d < static_cast<int>(rp_.joinOrder.size()); ++d) {
            int ai = rp_.joinOrder[d];
            const AtomPlan& ap = rp_.atoms[ai];
            Step st;
            st.atomIdx = ai;
            st.rel = &eng_.rels[ap.pid];
            bool isDelta = (ai == deltaAtom_);
            st.rows = isDelta ? deltaRows_ : nullptr;
            for (int c = 0; c < static_cast<int>(ap.args.size()); ++c) {
                const TermRef& t = ap.args[c];
                if (!t.isVar) {
                    st.keyCols.push_back(c); // constant key
                } else if (!t.anon && known[t.varId]) {
                    st.keyCols.push_back(c); // bound join key
                }
            }
            if (!st.keyCols.empty()) {
                if (isDelta) {
                    st.eidx.reset(new HashIndex(*st.rel, st.keyCols, deltaRows_));
                } else if (st.rel->immutable) {
                    st.cidx = eng_.getIndex(ap.pid, st.keyCols);
                } else {
                    st.eidx.reset(new HashIndex(*st.rel, st.keyCols, nullptr));
                }
            }
            steps_.push_back(std::move(st));
            for (const TermRef& t : ap.args)
                if (t.isVar && !t.anon) known[t.varId] = 1;
        }
    }

    RVal termValue(const TermRef& t) const {
        return t.isVar ? bv_[t.varId] : t.cv;
    }

    bool compareConstraint(const std::string& op, const RVal& a,
                           const RVal& b) const {
        // Per protocol, cross-type comparisons are always false.
        if (a.kind != b.kind) return false;
        int c = compareRVal(a, b, eng_.pool);
        if (op == "==") return c == 0;
        if (op == "!=") return c != 0;
        if (op == "<") return c < 0;
        if (op == "<=") return c <= 0;
        if (op == ">") return c > 0;
        if (op == ">=") return c >= 0;
        return false;
    }

    void leaf() {
        for (const AtomPlan& ap : rp_.atoms) {
            if (ap.kind == 2) {
                RVal a = termValue(ap.l);
                RVal b = termValue(ap.r);
                if (!compareConstraint(ap.op, a, b)) return;
            } else if (ap.kind == 1) {
                const Relation& nr = eng_.rels[ap.pid];
                std::vector<int> kc;
                std::vector<RVal> kv;
                for (int c = 0; c < static_cast<int>(ap.args.size()); ++c) {
                    const TermRef& t = ap.args[c];
                    if (!t.isVar) {
                        kc.push_back(c);
                        kv.push_back(t.cv);
                    } else if (!t.anon && bb_[t.varId]) {
                        kc.push_back(c);
                        kv.push_back(bv_[t.varId]);
                    }
                }
                bool found = false;
                if (kc.empty()) {
                    found = (nr.rows() > 0);
                } else if (nr.immutable) {
                    const HashIndex* ix = eng_.getIndex(ap.pid, kc);
                    ix->probe(kv.data(), [&](uint32_t) { found = true; });
                } else {
                    HashIndex ix(nr, kc, nullptr);
                    ix.probe(kv.data(), [&](uint32_t) { found = true; });
                }
                if (found) return; // negation fails: tuple exists
            }
        }
        for (int i = 0; i < static_cast<int>(rp_.head.size()); ++i)
            headBuf_[i] = termValue(rp_.head[i]);
        if (head_.insert(headBuf_.data(), out_)) ++eng_.derivedCount;
    }

    void bindAndRec(const Step& st, const AtomPlan& ap, uint32_t rr,
                    int depth) {
        const RVal* p = st.rel->row(rr);
        size_t mark = undo_.size();
        bool ok = true;
        for (int c = 0; c < static_cast<int>(ap.args.size()); ++c) {
            const TermRef& t = ap.args[c];
            const RVal& cell = p[c];
            if (!t.isVar) {
                if (!rvalEq(t.cv, cell)) { ok = false; break; }
            } else if (t.anon) {
                // anonymous wildcard matches anything
            } else {
                int id = t.varId;
                if (bb_[id]) {
                    if (!rvalEq(bv_[id], cell)) { ok = false; break; }
                } else {
                    bv_[id] = cell;
                    bb_[id] = 1;
                    undo_.push_back(id);
                }
            }
        }
        if (ok) rec(depth + 1);
        while (undo_.size() > mark) {
            int id = undo_.back();
            undo_.pop_back();
            bb_[id] = 0;
        }
    }

    void rec(int depth) {
        if (depth == static_cast<int>(steps_.size())) {
            leaf();
            return;
        }
        const Step& st = steps_[depth];
        const AtomPlan& ap = rp_.atoms[st.atomIdx];
        if (st.keyCols.empty()) {
            if (st.rows != nullptr) {
                for (uint32_t rr : *st.rows) bindAndRec(st, ap, rr, depth);
            } else {
                for (uint32_t rr = 0; rr < st.rel->rows(); ++rr)
                    bindAndRec(st, ap, rr, depth);
            }
            return;
        }
        std::vector<RVal> keys;
        keys.reserve(st.keyCols.size());
        for (int c : st.keyCols) {
            const TermRef& t = ap.args[c];
            keys.push_back(t.isVar ? bv_[t.varId] : t.cv);
        }
        auto onMatch = [&](uint32_t rr) { bindAndRec(st, ap, rr, depth); };
        if (st.cidx != nullptr) st.cidx->probe(keys.data(), onMatch);
        else st.eidx->probe(keys.data(), onMatch);
    }
};

inline void Engine::evaluateSCC(int c) {
    const std::vector<int>& members = plan.compMembers[c];
    for (int p : members) {
        delta_[p].clear();
        for (uint32_t r = 0; r < rels[p].rows(); ++r) delta_[p].push_back(r);
    }
    const std::vector<int>& ruleIds = plan.compRules[c];
    while (true) {
        for (int p : members) nextDelta_[p].clear();
        bool anyNew = false;
        for (int ri : ruleIds) {
            const RulePlan& rp = plan.rules[ri];
            std::vector<int> recursivePos;
            for (int ai = 0; ai < static_cast<int>(rp.atoms.size()); ++ai) {
                const AtomPlan& ap = rp.atoms[ai];
                if (ap.kind == 0 && plan.compOf[ap.pid] == c)
                    recursivePos.push_back(ai);
            }
            Relation& headRel = rels[rp.headPid];
            if (recursivePos.empty()) {
                if (!nonRecDone_[ri]) {
                    RuleRunner runner(*this, rp, headRel, &nextDelta_[rp.headPid],
                                      nullptr, -1);
                    runner.run();
                    nonRecDone_[ri] = 1;
                }
            } else {
                for (int ai : recursivePos) {
                    int qpid = rp.atoms[ai].pid;
                    if (delta_[qpid].empty()) continue;
                    RuleRunner runner(*this, rp, headRel,
                                      &nextDelta_[rp.headPid],
                                      &delta_[qpid], ai);
                    runner.run();
                }
            }
        }
        for (int p : members) {
            if (!nextDelta_[p].empty()) { anyNew = true; break; }
        }
        if (!anyNew) break;
        for (int p : members) delta_[p].swap(nextDelta_[p]);
    }
    for (int p : members) rels[p].immutable = true;
}

inline int runEval(const std::string& path) {
    std::string text;
    if (!readFileText(path, text)) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }
    Program prog;
    try {
        prog = parseProgramText(text);
    } catch (const std::exception&) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }
    if (prog.statementCount == 0) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }
    StringPool pool;
    Plan plan;
    try {
        plan = buildPlan(prog, pool);
    } catch (const RuleError& e) {
        std::cout << "{\"ok\":false,\"error\":\"" << e.code << "\"}\n";
        return 1;
    } catch (const std::exception&) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }
    try {
        Engine eng(prog, plan, pool);
        eng.loadFacts();
        eng.evaluate();
        for (const Query& q : prog.queries) {
            int pid = plan.schema.pid(q.pred);
            std::vector<uint32_t> order;
            StrSink sink;
            if (pid >= 0) {
                order = sortRows(eng.rels[pid], pool);
                writeTuples(sink, eng.rels[pid], order, pool);
            } else {
                sink.s = "[]";
            }
            uint64_t h = fnv1a64(sink.s.data(), sink.s.size());
            std::cout << "{\"ok\":true,\"predicate\":\"" << q.pred
                      << "\",\"count\":" << order.size()
                      << ",\"hash\":\"" << fnvHex(h)
                      << "\",\"tuples\":" << sink.s << "}\n";
        }
    } catch (const std::exception&) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }
    return 0;
}

} // namespace dl
