// satcdcl.cpp — Zero-dependency industrial CDCL SAT solver + independent RUP
// proof generator/verifier and built-in 60-instance benchmark (C++17).
//
// Commands:
//   satcdcl solve   <in.cnf> [proof.rup]
//   satcdcl verify  <in.cnf> <proof.rup>
//   satcdcl bench
//
// Internal literal encoding: l = 2*var + sign, sign 0 = positive (x),
// sign 1 = negative (-x). Negation is l ^ 1; variable is l >> 1.

#include <algorithm>
#include <cassert>
#include <cctype>
#include <chrono>
#include <climits>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <utility>
#include <vector>

constexpr int MAX_VARS = 2'000'000;
constexpr long long MAX_CLAUSE_RECORDS = 2'000'000;
constexpr int MAX_CLAUSE_LEN = 1'000'000;

using Clock = std::chrono::steady_clock;

inline int dimacsToLit(int x) { return x > 0 ? (x - 1) * 2 : (-x - 1) * 2 + 1; }
inline int litToDimacs(int l) { return (l & 1) == 0 ? (l >> 1) + 1 : -((l >> 1) + 1); }
inline int litVar(int l) { return l >> 1; }
inline int litNeg(int l) { return l ^ 1; }

// Tri-state value of a literal. asg[v]: -1 unassigned, 0 false, 1 true.
inline int litValue(int l, const std::vector<signed char>& asg) {
    int a = asg[litVar(l)];
    if (a < 0) return -1;
    return (l & 1) == 0 ? a : (1 - a);
}

bool strictInt(const std::string& s, long long& out) {
    if (s.empty()) return false;
    size_t i = 0;
    bool neg = false;
    if (s[0] == '+' || s[0] == '-') {
        neg = s[0] == '-';
        i = 1;
        if (s.size() == 1) return false;
    }
    long long v = 0;
    for (; i < s.size(); ++i) {
        if (s[i] < '0' || s[i] > '9') return false;
        int d = s[i] - '0';
        if (v > (LLONG_MAX - d) / 10) return false;
        v = v * 10 + d;
    }
    out = neg ? -v : v;
    return true;
}

bool readFileText(const std::string& path, std::string& out) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    std::ostringstream ss;
    ss << f.rdbuf();
    out = ss.str();
    return static_cast<bool>(f);
}

void printInvalid() { std::cout << "{\"error\":\"INVALID\"}\n"; }

// ---------------------------------------------------------------------------
// CNF data + strict DIMACS parsing
// ---------------------------------------------------------------------------

struct Cnf {
    int nvars = 0;
    int nclausesHeader = 0;
    std::vector<std::vector<int>> orig;     // raw clause records (DIMACS)
    std::vector<std::vector<int>> clauses; // normalized encoded literals
};

enum NormKind { NORM_EMPTY, NORM_OK, NORM_TAUT };

NormKind normalizeEncoded(std::vector<int> lits, std::vector<int>& out) {
    std::sort(lits.begin(), lits.end());
    lits.erase(std::unique(lits.begin(), lits.end()), lits.end());
    for (size_t i = 0; i < lits.size(); ++i) {
        if (std::binary_search(lits.begin(), lits.end(), lits[i] ^ 1)) {
            out.clear();
            return NORM_TAUT;
        }
    }
    out = std::move(lits);
    return out.empty() ? NORM_EMPTY : NORM_OK;
}

NormKind normalizeDimacs(const std::vector<int>& dims, std::vector<int>& out) {
    std::vector<int> lits;
    lits.reserve(dims.size());
    for (int x : dims) lits.push_back(dimacsToLit(x));
    return normalizeEncoded(std::move(lits), out);
}

// Strict DIMACS CNF parser: comments/blank lines ignored; first valid header
// is "p cnf V C"; clauses are 0-terminated integer sequences (may span lines);
// duplicate literals are deduped and tautologies removed later by caller via
// normalization. Returns false on any protocol violation.
bool parseCnfFile(const std::string& path, Cnf& cnf) {
    std::string text;
    if (!readFileText(path, text)) return false;

    std::istringstream lines(text);
    std::string line;
    bool headerSeen = false;
    std::vector<int> cur;
    long long records = 0;

    while (std::getline(lines, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        size_t p = 0;
        while (p < line.size() && std::isspace(static_cast<unsigned char>(line[p]))) ++p;
        if (p == line.size()) continue;
        if (line[p] == 'c') continue;

        if (!headerSeen) {
            std::istringstream hb(line);
            std::string tokP, tokC, vs, cs, extra;
            long long V = -1, C = -1;
            if (!(hb >> tokP >> tokC >> vs >> cs)) return false;
            if (hb >> extra) return false;
            if (tokP != "p" || tokC != "cnf") return false;
            if (!strictInt(vs, V) || !strictInt(cs, C)) return false;
            if (V < 0 || C < 0 || V > MAX_VARS || C > MAX_CLAUSE_RECORDS) return false;
            cnf.nvars = static_cast<int>(V);
            cnf.nclausesHeader = static_cast<int>(C);
            headerSeen = true;
            continue;
        }

        std::istringstream tokStream(line);
        std::string tk;
        while (tokStream >> tk) {
            long long x = 0;
            if (!strictInt(tk, x)) return false;
            if (x == 0) {
                if (cur.size() > static_cast<size_t>(MAX_CLAUSE_LEN)) return false;
                cnf.orig.push_back(cur);
                std::vector<int> norm;
                NormKind k = normalizeDimacs(cur, norm);
                if (k == NORM_EMPTY) cnf.clauses.emplace_back();
                else if (k == NORM_OK) cnf.clauses.push_back(std::move(norm));
                // NORM_TAUT: always-satisfied clause is safely discarded.
                cur.clear();
                ++records;
                if (records > MAX_CLAUSE_RECORDS) return false;
            } else {
                if (x < -cnf.nvars || x > cnf.nvars) return false;
                cur.push_back(static_cast<int>(x));
                if (cur.size() > static_cast<size_t>(MAX_CLAUSE_LEN)) return false;
            }
        }
    }

    if (!headerSeen) return false;
    if (!cur.empty()) return false;
    if (records != cnf.nclausesHeader) return false;
    return true;
}

struct ProofParse {
    bool ioOk = true;
    bool syntaxOk = true;
    int failedStep = 1;
    std::vector<std::vector<int>> steps; // normalized encoded clauses
};

// Parse a RUP proof: 0-terminated integer clauses, optional 'c' comments.
ProofParse parseProofFile(const std::string& path, int nvars) {
    ProofParse pp;
    std::string text;
    if (!readFileText(path, text)) { pp.ioOk = false; pp.syntaxOk = false; return pp; }

    std::istringstream lines(text);
    std::string line;
    std::vector<int> cur;
    int stepIndex = 0;

    auto failAt = [&](int at) { pp.syntaxOk = false; pp.failedStep = at; };

    while (std::getline(lines, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        size_t p = 0;
        while (p < line.size() && std::isspace(static_cast<unsigned char>(line[p]))) ++p;
        if (p == line.size() || line[p] == 'c') continue;

        std::istringstream ts(line);
        std::string tk;
        while (ts >> tk) {
            long long x = 0;
            if (!strictInt(tk, x)) { failAt(stepIndex + 1); return pp; }
            if (x == 0) {
                std::vector<int> enc;
                NormKind k = normalizeDimacs(cur, enc);
                if (k == NORM_TAUT) {
                    enc.clear();
                    for (int d : cur) enc.push_back(dimacsToLit(d));
                    std::sort(enc.begin(), enc.end());
                    enc.erase(std::unique(enc.begin(), enc.end()), enc.end());
                }
                pp.steps.push_back(std::move(enc));
                ++stepIndex;
                cur.clear();
            } else {
                if (x < -nvars || x > nvars) { failAt(stepIndex + 1); return pp; }
                cur.push_back(static_cast<int>(x));
            }
        }
    }
    if (!cur.empty()) { failAt(stepIndex + 1); return pp; }
    if (pp.steps.empty()) failAt(1);
    return pp;
}

// Verify a SAT model against every raw original clause (all records, including
// duplicates/tautologies; an empty clause can never be satisfied).
bool modelSatisfiesOrig(const Cnf& cnf, const std::vector<int>& model) {
    if (static_cast<int>(model.size()) != cnf.nvars) return false;
    for (const auto& cl : cnf.orig) {
        bool sat = false;
        for (int x : cl) {
            int v = x > 0 ? x - 1 : -x - 1;
            if (v < 0 || v >= cnf.nvars) return false;
            int mv = model[v];
            if ((x > 0 && mv > 0) || (x < 0 && mv < 0)) { sat = true; break; }
        }
        if (!sat) return false;
    }
    return true;
}

// ---------------------------------------------------------------------------
// CDCL solver: two-watched-literal propagation, VSIDS heap, 1-UIP analysis,
// Luby restarts, clause activity / forgetting.
// ---------------------------------------------------------------------------

struct Clause {
    std::vector<int> l;
    bool learned = false;
    bool dead = false;
    int lbd = 0;
    double act = 0.0;
};

struct Watcher {
    int cref;
    int blocker; // other watched literal (fast satisfaction hint)
};

struct SolveOutcome {
    bool sat = false;
    std::vector<int> model;
    std::vector<std::vector<int>> proof; // encoded RUP clauses, last is empty
    long long conflicts = 0;
    long long decisions = 0;
    long long learnedClauses = 0;
};

class Solver {
public:
    explicit Solver(const Cnf& cnf) : n(cnf.nvars), wch(static_cast<size_t>(2) * n) {
        asg.assign(n, -1);
        level.assign(n, 0);
        reason.assign(n, -1);
        seen.assign(n, 0);
        phase.assign(n, 0);
        vac.assign(n, 0.0);
        hpos.assign(n, -1);
        for (int v = 0; v < n; ++v) heapPush(v);

        cs.reserve(cnf.clauses.size() + 64);
        for (const auto& cl : cnf.clauses) addClause(cl, false);

        // Seed all size-1 original clauses as root assignments.
        for (int id = 0; id < static_cast<int>(cs.size()); ++id) {
            const Clause& c = cs[id];
            if (c.l.size() == 1) {
                int l = c.l[0];
                int v = litVar(l);
                if (asg[v] == -1) {
                    asg[v] = (l & 1) == 0 ? 1 : 0;
                    level[v] = 0;
                    reason[v] = id;
                    trail.push_back(l);
                }
            }
        }
    }

    SolveOutcome solve() {
        SolveOutcome out;
        if (n == 0) {
            // No variables: formula is SAT iff it contains no empty clause.
            if (emptyCref >= 0) {
                out.sat = false;
                out.proof.emplace_back();
                return out;
            }
            out.sat = true;
            out.model.clear();
            return out;
        }

        // Canonical CDCL loop: propagation runs at the top of every iteration
        // so that a learned asserting literal is propagated at its correct
        // backtrack level BEFORE any new decision increments the level.
        while (true) {
            if (!propagate()) {
                ++conflicts;
                int confl = conflictCref;
                conflictCref = -1;

                if (dl == 0) {
                    out.sat = false;
                    proof.emplace_back(); // final empty clause line
                    break;
                }

                std::vector<int> learnt;
                int btlevel = 0;
                analyze(confl, learnt, btlevel);

                int id = addClause(learnt, true);
                cs[id].lbd = computeLbd(learnt);
                cs[id].act = 1.0;
                ++learnedCount;
                proof.push_back(learnt);

                backtrack(btlevel);
                reinsertRemoved();

                // The 1-UIP clause is asserting: force its UIP literal; the
                // next loop-top propagate processes it at level btlevel.
                enqueue(learnt[0], id);

                maybeReduce();
                continue;
            }

            // Propagation reached fixpoint: every assigned implication is done.
            if (trail.size() == static_cast<size_t>(n)) {
                out.sat = true;
                out.model.resize(n);
                for (int v = 0; v < n; ++v)
                    out.model[v] = asg[v] == 1 ? v + 1 : -(v + 1);
                break;
            }

            if (restartRequested()) {
                doRestart();
            }

            int v = pickDecisionVar();
            if (v < 0) {
                // Defensive fallback: propagation is at fixpoint; emit the
                // current assignment as a model (the caller re-verifies it).
                out.sat = true;
                out.model.resize(n);
                for (int x = 0; x < n; ++x)
                    out.model[x] = asg[x] == 1 ? x + 1 : -(x + 1);
                break;
            }
            ++decisions;
            ++dl;
            asg[v] = phase[v];
            level[v] = dl;
            reason[v] = -1; // decision
            trail.push_back((asg[v] == 1) ? (v * 2) : (v * 2 + 1));
            // The new decision is propagated at the top of the next iteration.
        }

        out.conflicts = conflicts;
        out.decisions = decisions;
        out.learnedClauses = learnedCount;
        out.proof = std::move(proof);
        return out;
    }

    const std::vector<std::vector<int>>& proofRef() const { return proof; }

private:
    int n;
    std::vector<Clause> cs;
    std::vector<std::vector<Watcher>> wch;
    std::vector<signed char> asg;
    std::vector<int> level;
    std::vector<int> reason;
    std::vector<unsigned char> phase;
    std::vector<int> trail;
    size_t qhead = 0;
    int dl = 0;
    int conflictCref = -1;
    int emptyCref = -1;

    // VSIDS max-heap over variables.
    std::vector<double> vac;
    double vinc = 1.0;
    std::vector<int> heap;
    std::vector<int> hpos;
    std::vector<int> removed;

    // Analysis stamps.
    int astamp = 0;
    std::vector<int> seen;

    long long conflicts = 0;
    long long decisions = 0;
    long long learnedCount = 0;

    // Luby restart state.
    int restartIdx = 0;
    long long conflictsAtRestart = 0;
    static constexpr long long RESTART_BASE = 64;

    // Clause reduction state.
    long long conflictsSinceReduce = 0;
    static constexpr long long REDUCE_EVERY = 512;

    std::vector<std::vector<int>> proof;

    // ------------------------------------------------------------------ heap
    bool heapBetter(int a, int b) const {
        if (vac[a] != vac[b]) return vac[a] > vac[b];
        return a < b;
    }

    void heapSiftUp(int i) {
        while (i > 0) {
            int p = (i - 1) / 2;
            if (!heapBetter(heap[i], heap[p])) break;
            std::swap(heap[i], heap[p]);
            hpos[heap[i]] = i;
            hpos[heap[p]] = p;
            i = p;
        }
    }

    void heapSiftDown(int i) {
        int sz = static_cast<int>(heap.size());
        while (true) {
            int l = 2 * i + 1, r = l + 1, b = i;
            if (l < sz && heapBetter(heap[l], heap[b])) b = l;
            if (r < sz && heapBetter(heap[r], heap[b])) b = r;
            if (b == i) break;
            std::swap(heap[i], heap[b]);
            hpos[heap[i]] = i;
            hpos[heap[b]] = b;
            i = b;
        }
    }

    void heapPush(int v) {
        hpos[v] = static_cast<int>(heap.size());
        heap.push_back(v);
        heapSiftUp(hpos[v]);
    }

    int heapPopTop() {
        int top = heap[0];
        int last = heap.back();
        heap.pop_back();
        if (!heap.empty()) {
            heap[0] = last;
            hpos[last] = 0;
            heapSiftDown(0);
        }
        hpos[top] = -1;
        return top;
    }

    void bumpVar(int v) {
        vac[v] += vinc;
        if (vac[v] > 1e100) {
            for (double& a : vac) a *= 1e-100;
            vinc *= 1e-100;
        }
        if (hpos[v] >= 0) heapSiftUp(hpos[v]);
    }

    int pickDecisionVar() {
        while (!heap.empty()) {
            int v = heap[0];
            if (asg[v] == -1) return v;
            heapPopTop();
            removed.push_back(v);
        }
        return -1;
    }

    void reinsertRemoved() {
        for (int v : removed)
            if (hpos[v] < 0) heapPush(v);
        removed.clear();
    }

    // ------------------------------------------------------------- clauses
    int addClause(const std::vector<int>& lits, bool learned) {
        Clause c;
        c.l = lits;
        c.learned = learned;
        int id = static_cast<int>(cs.size());
        cs.emplace_back(std::move(c));
        if (cs[id].l.empty()) {
            if (emptyCref < 0) emptyCref = id;
            return id;
        }
        // Watch the first two literals (one for unit clauses).
        int l0 = cs[id].l[0];
        wch[l0].push_back({id, cs[id].l.size() > 1 ? cs[id].l[1] : l0});
        if (cs[id].l.size() > 1) {
            int l1 = cs[id].l[1];
            wch[l1].push_back({id, l0});
        }
        return id;
    }

    bool enqueue(int lit, int cref) {
        int v = litVar(lit);
        if (asg[v] != -1) return litValue(lit, asg) == 1;
        asg[v] = (lit & 1) == 0 ? 1 : 0;
        level[v] = dl;
        reason[v] = cref;
        trail.push_back(lit);
        return true;
    }

    void backtrack(int to) {
        while (!trail.empty() && level[litVar(trail.back())] > to) {
            int lit = trail.back();
            trail.pop_back();
            int v = litVar(lit);
            phase[v] = static_cast<unsigned char>(asg[v] == 1 ? 1 : 0);
            asg[v] = -1;
        }
        dl = to;
        qhead = trail.size();
    }

    int computeLbd(const std::vector<int>& lits) const {
        std::vector<unsigned char> mark(static_cast<size_t>(n) + 1, 0);
        int cnt = 0;
        for (int l : lits) {
            int lv = level[litVar(l)];
            if (lv < 0) lv = 0;
            if (lv > n) lv = n;
            if (!mark[lv]) { mark[lv] = 1; ++cnt; }
        }
        return cnt;
    }

    // ---------------------------------------------------------- propagation
    // Returns true if no conflict; false with conflictCref set otherwise.
    bool propagate() {
        if (emptyCref >= 0) {
            conflictCref = emptyCref;
            return false;
        }

        while (qhead < trail.size()) {
            int p = trail[qhead++]; // p is a TRUE literal
            int falseLit = litNeg(p); // literal just falsified
            std::vector<Watcher>& ws = wch[falseLit];

            size_t i = 0, j = 0;
            while (i < ws.size()) {
                Watcher w = ws[i];
                Clause& c = cs[w.cref];

                if (c.dead) { ++i; continue; } // lazily forget clause

                // Blocker hint: if the other watched literal is true, done.
                if (litValue(w.blocker, asg) == 1) {
                    ws[j++] = w;
                    ++i;
                    continue;
                }

                if (c.l.size() == 1) {
                    // Sole watched literal is the falsified one -> conflict.
                    ws[j++] = w;
                    ++i;
                    while (i < ws.size()) ws[j++] = ws[i++];
                    ws.resize(j);
                    conflictCref = w.cref;
                    return false;
                }

                // Orient so the falsified watched literal sits at index 1.
                if (c.l[0] == falseLit) std::swap(c.l[0], c.l[1]);

                // Look for a replacement watch among unwatched literals.
                int found = -1;
                for (size_t k = 2; k < c.l.size(); ++k) {
                    if (litValue(c.l[k], asg) != 0) { found = static_cast<int>(k); break; }
                }

                if (found >= 0) {
                    std::swap(c.l[1], c.l[found]);
                    w.blocker = c.l[0];
                    wch[c.l[1]].push_back(w); // move watch to new literal
                    ++i;                        // drop old watcher
                    continue;
                }

                // No replacement: c.l[0] is the only remaining candidate.
                int v0 = litValue(c.l[0], asg);
                if (v0 == 0) {
                    ws[j++] = w;
                    ++i;
                    while (i < ws.size()) ws[j++] = ws[i++];
                    ws.resize(j);
                    conflictCref = w.cref;
                    return false;
                }
                ws[j++] = w;
                ++i;
                if (v0 == -1) enqueue(c.l[0], w.cref); // unit propagation
                // v0 == 1: clause already satisfied (stale blocker hint)
            }
            ws.resize(j);
        }
        return true;
    }

    // ------------------------------------------------------------- analysis
    // Canonical 1-UIP conflict analysis. Produces an asserting learned clause
    // whose first literal is the UIP negation and the backtrack level.
    void analyze(int confl, std::vector<int>& learnt, int& btlevel) {
        ++astamp;
        int stamp = astamp;
        learnt.clear();
        int pathC = 0;
        int pivot = -1;
        int index = static_cast<int>(trail.size()) - 1;
        int cref = confl;

        while (true) {
            Clause& c = cs[cref];
            if (c.learned) c.act += 1.0;

            size_t start = (pivot == -1) ? 0u : 1u;
            for (size_t k = start; k < c.l.size(); ++k) {
                int q = c.l[k];
                int x = litVar(q);
                if (seen[x] == stamp) continue;
                seen[x] = stamp;
                bumpVar(x);
                if (level[x] == dl) {
                    ++pathC;
                } else {
                    learnt.push_back(q); // lower-level (incl. root) literal
                }
            }

            // Walk the trail backwards to the next seen current-level literal.
            while (index >= 0 && seen[litVar(trail[index])] != stamp) --index;
            assert(index >= 0 && "analysis pivot must exist on trail");
            pivot = trail[index];
            --index;

            int r = reason[litVar(pivot)];
            if (r < 0) break; // pivot is a decision -> it is the 1-UIP
            cref = r;
            --pathC;
            if (pathC == 0) break; // pivot is the first UIP
        }

        learnt.insert(learnt.begin(), litNeg(pivot));

        btlevel = 0;
        for (size_t k = 1; k < learnt.size(); ++k)
            btlevel = std::max(btlevel, level[litVar(learnt[k])]);
        if (btlevel < 0) btlevel = 0;
    }

    // ------------------------------------------------------------- restarts
    static long long luby(int i) { // i is 1-based
        int K = 1;
        while ((1LL << K) - 1 < i) ++K;
        if (i == (1LL << K) - 1) return 1LL << (K - 1);
        return luby(i - (1 << (K - 1)) + 1);
    }

    bool restartRequested() const {
        long long limit = luby(restartIdx + 1) * RESTART_BASE;
        return conflicts - conflictsAtRestart >= limit;
    }

    void doRestart() {
        ++restartIdx;
        conflictsAtRestart = conflicts;
        backtrack(0);
        reinsertRemoved();
    }

    // -------------------------------------------------- clause forgetting
    void maybeReduce() {
        ++conflictsSinceReduce;
        if (conflictsSinceReduce < REDUCE_EVERY) return;
        conflictsSinceReduce = 0;

        // Protect clauses that currently reason an assigned variable.
        std::vector<unsigned char> locked(cs.size(), 0);
        for (int v = 0; v < n; ++v)
            if (asg[v] != -1 && reason[v] >= 0 && reason[v] < static_cast<int>(cs.size()))
                locked[reason[v]] = 1;

        std::vector<int> cand;
        for (int id = 0; id < static_cast<int>(cs.size()); ++id) {
            Clause& c = cs[id];
            if (c.learned && !c.dead && !locked[id] && c.lbd >= 3) cand.push_back(id);
        }
        // Forget the least-active half of eligible learned clauses.
        std::sort(cand.begin(), cand.end(), [&](int a, int b) {
            if (cs[a].act != cs[b].act) return cs[a].act < cs[b].act;
            return a < b;
        });
        size_t cut = cand.size() / 2;
        for (size_t i = 0; i < cut; ++i) cs[cand[i]].dead = true;
    }
};

// ---------------------------------------------------------------------------
// Independent RUP proof verifier.
//
// For every proof clause L (processed in order, against original clauses plus
// all previously accepted proof clauses), negate every literal of L and run
// unit propagation. A conflict must be derived. The sequence must end with
// the empty clause, whose check is plain propagation over the whole database.
// This engine is deliberately separate from the solving engine.
// ---------------------------------------------------------------------------

struct VClause {
    std::vector<int> l;
};

class RupVerifier {
public:
    struct Result {
        bool valid = false;
        int checked = 0;
        int failedStep = 0; // 1-based clause index
    };

    explicit RupVerifier(const Cnf& cnf) : n(cnf.nvars), wch(static_cast<size_t>(2) * n) {
        for (const auto& cl : cnf.clauses) addDbClause(cl);
    }

    Result verifySequence(const std::vector<std::vector<int>>& proof) {
        Result res;
        int total = static_cast<int>(proof.size());
        if (total == 0) { res.failedStep = 1; return res; }

        for (int i = 0; i < total; ++i) {
            if (!checkRupStep(proof[i])) {
                res.checked = i;
                res.failedStep = i + 1;
                return res;
            }
            addProofClause(proof[i]);
        }

        // A complete refutation proof must terminate with the empty clause.
        if (!proof.back().empty()) {
            res.checked = total;
            res.failedStep = total;
            return res;
        }
        res.valid = true;
        res.checked = total;
        res.failedStep = 0;
        return res;
    }

private:
    int n;
    std::vector<VClause> db;
    std::vector<std::vector<Watcher>> wch;
    std::vector<int> unitIds; // ids of size-1 clauses in the cumulative DB
    int emptyCref = -1;

    int addDbClause(const std::vector<int>& lits) {
        VClause c;
        c.l = lits;
        int id = static_cast<int>(db.size());
        db.push_back(std::move(c));
        if (db[id].l.empty()) {
            if (emptyCref < 0) emptyCref = id;
            return id;
        }
        if (db[id].l.size() == 1) unitIds.push_back(id);
        int l0 = db[id].l[0];
        wch[l0].push_back({id, db[id].l.size() > 1 ? db[id].l[1] : l0});
        if (db[id].l.size() > 1) {
            int l1 = db[id].l[1];
            wch[l1].push_back({id, l0});
        }
        return id;
    }

    void addProofClause(const std::vector<int>& lits) {
        addDbClause(lits);
    }

    // Watched-literal unit propagation over a caller-owned assignment/trail.
    // The watch database (db/wch) is shared across RUP checks, but each check
    // gets a FRESH assignment seeded with every DB unit clause plus the
    // candidate clause's assumptions, and processes its whole event trail from
    // index 0. Thus every falsified watched literal has its event handled and
    // no watcher can be stranded on an already-false literal from an older
    // check's assignment state.
    bool propagateFresh(std::vector<signed char>& asg,
                        std::vector<int>& trail, size_t& qh) {
        while (qh < trail.size()) {
            int p = trail[qh++]; // p is a TRUE literal
            int falseLit = litNeg(p);
            std::vector<Watcher>& ws = wch[falseLit];

            size_t i = 0, j = 0;
            while (i < ws.size()) {
                Watcher w = ws[i];
                VClause& c = db[w.cref];

                // Blocker hint: if the other watched literal is true, done.
                if (litValue(w.blocker, asg) == 1) {
                    ws[j++] = w;
                    ++i;
                    continue;
                }

                if (c.l.size() == 1) {
                    ws[j++] = w;
                    ++i;
                    while (i < ws.size()) ws[j++] = ws[i++];
                    ws.resize(j);
                    return false; // conflict
                }

                // Orient so the falsified watched literal sits at index 1.
                if (c.l[0] == falseLit) std::swap(c.l[0], c.l[1]);

                int found = -1;
                for (size_t k = 2; k < c.l.size(); ++k) {
                    if (litValue(c.l[k], asg) != 0) { found = static_cast<int>(k); break; }
                }

                if (found >= 0) {
                    std::swap(c.l[1], c.l[found]);
                    w.blocker = c.l[0];
                    wch[c.l[1]].push_back(w); // move watch to replacement
                    ++i;                        // drop old watcher
                    continue;
                }

                // No replacement: c.l[0] is the only remaining candidate.
                int v0 = litValue(c.l[0], asg);
                if (v0 == 0) {
                    ws[j++] = w;
                    ++i;
                    while (i < ws.size()) ws[j++] = ws[i++];
                    ws.resize(j);
                    return false; // all literals false -> conflict
                }
                ws[j++] = w;
                ++i;
                if (v0 == -1) {
                    int ul = c.l[0];
                    asg[litVar(ul)] = (ul & 1) == 0 ? 1 : 0;
                    trail.push_back(ul); // unit propagation
                }
            }
            ws.resize(j);
        }
        return true; // fixpoint without conflict
    }

    // RUP check for one proof clause L: assume every literal of L is false
    // (i.e. add the negations as units) and propagate over the current DB
    // (original CNF clauses + all previously accepted proof clauses). A conflict
    // must be derived. Returns true iff the step is a valid RUP clause.
    bool checkRupStep(const std::vector<int>& clause) {
        if (emptyCref >= 0) return true; // DB already contains an empty clause

        std::vector<signed char> asg(n, -1);
        std::vector<int> trail;
        trail.reserve(static_cast<size_t>(n) + clause.size() + 64);
        size_t qh = 0;

        auto setLit = [&](int l) -> bool {
            int v = litVar(l);
            int val = (l & 1) == 0 ? 1 : 0;
            if (asg[v] != -1) return asg[v] == val;
            asg[v] = static_cast<signed char>(val);
            trail.push_back(l);
            return true;
        };

        // Seed all unit clauses of the cumulative database as root units.
        for (int uid : unitIds) {
            if (!setLit(db[uid].l[0])) return true; // contradictory root units
        }

        // Assume the negation of every literal in the candidate clause.
        for (int l : clause) {
            if (!setLit(litNeg(l))) return true; // assumptions clash with units
        }

        return !propagateFresh(asg, trail, qh); // conflict => RUP accepted
    }
};

RupVerifier::Result verifyProofSequence(const Cnf& cnf,
                                        const std::vector<std::vector<int>>& proof) {
    RupVerifier ver(cnf);
    return ver.verifySequence(proof);
}

// ---------------------------------------------------------------------------
// Built-in benchmark suite: exactly 60 deterministic mixed instances.
// ---------------------------------------------------------------------------

struct Rng {
    uint64_t state;
    explicit Rng(uint64_t seed) : state(seed == 0 ? 0x9e3779b97f4a7c15ULL : seed) {}
    uint64_t next() {
        uint64_t z = (state += 0x9e3779b97f4a7c15ULL);
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return z ^ (z >> 31);
    }
    int range(int n) { return static_cast<int>(next() % static_cast<uint64_t>(n)); }
};

struct BenchCase {
    std::string name;
    Cnf cnf;
};

Cnf makeCnf(int nvars, std::vector<std::vector<int>> raw) {
    Cnf c;
    c.nvars = nvars;
    c.nclausesHeader = static_cast<int>(raw.size());
    c.orig = std::move(raw);
    for (const auto& cl : c.orig) {
        std::vector<int> norm;
        NormKind k = normalizeDimacs(cl, norm);
        if (k == NORM_EMPTY) c.clauses.emplace_back();
        else if (k == NORM_OK) c.clauses.push_back(std::move(norm));
    }
    return c;
}

// Critical-region random 3-SAT: exactly 3 distinct variables per clause.
BenchCase genRandom3(const std::string& name, uint64_t seed, int n, double ratio) {
    Rng rng(seed);
    int m = static_cast<int>(std::llround(ratio * static_cast<double>(n)));
    std::vector<std::vector<int>> raw;
    raw.reserve(m);
    for (int i = 0; i < m; ++i) {
        // Partial Fisher-Yates selection of 3 distinct variables.
        std::vector<int> pool;
        pool.reserve(n);
        for (int v = 0; v < n; ++v) pool.push_back(v);
        std::vector<int> chosen;
        chosen.reserve(3);
        for (int kk = 0; kk < 3; ++kk) {
            int idx = rng.range(static_cast<int>(pool.size()));
            chosen.push_back(pool[idx]);
            pool[idx] = pool.back();
            pool.pop_back();
        }
        std::vector<int> cl;
        cl.reserve(3);
        for (int v : chosen) cl.push_back(rng.next() & 1ULL ? -(v + 1) : (v + 1));
        raw.push_back(std::move(cl));
    }
    return {name, makeCnf(n, std::move(raw))};
}

// Graph coloring: one color variable per (vertex, color); at-least-one color
// per vertex and pairwise exclusion on every edge.
BenchCase genColoring(const std::string& name, int vertices, int colors,
                      const std::vector<std::pair<int, int>>& edges,
                      const std::vector<std::pair<int, int>>& forced = {}) {
    int nvars = vertices * colors;
    auto vid = [colors](int u, int c) { return u * colors + c + 1; };
    std::vector<std::vector<int>> raw;
    for (int u = 0; u < vertices; ++u) {
        std::vector<int> cl;
        for (int c = 0; c < colors; ++c) cl.push_back(vid(u, c));
        raw.push_back(std::move(cl));
    }
    for (auto [u, v] : edges) {
        for (int c = 0; c < colors; ++c)
            raw.push_back({-vid(u, c), -vid(v, c)});
    }
    for (auto [u, c] : forced) raw.push_back({vid(u, c)});
    return {name, makeCnf(nvars, std::move(raw))};
}

std::vector<std::pair<int, int>> cycleEdges(int len) {
    std::vector<std::pair<int, int>> e;
    for (int i = 0; i < len; ++i) e.push_back({i, (i + 1) % len});
    return e;
}

std::vector<std::pair<int, int>> gridEdges(int rows, int cols) {
    std::vector<std::pair<int, int>> e;
    for (int r = 0; r < rows; ++r)
        for (int c = 0; c < cols; ++c) {
            int u = r * cols + c;
            if (c + 1 < cols) e.push_back({u, u + 1});
            if (r + 1 < rows) e.push_back({u, u + cols});
        }
    return e;
}

// Random graph whose edges only join vertices assigned different colors, so
// the instance is guaranteed satisfiable by construction.
std::vector<std::pair<int, int>> coloredRandomEdges(int vertices, int colors,
                                                   double p, uint64_t seed,
                                                   std::vector<int>& coloring) {
    Rng rng(seed);
    coloring.resize(vertices);
    for (int u = 0; u < vertices; ++u) coloring[u] = rng.range(colors);
    std::vector<std::pair<int, int>> e;
    for (int u = 0; u < vertices; ++u)
        for (int v = u + 1; v < vertices; ++v) {
            if (coloring[u] != coloring[v] &&
                (static_cast<double>(rng.next() % 100000) / 100000.0) < p)
                e.push_back({u, v});
        }
    return e;
}

// Latin square construction: L[r][c][s], at-least-one symbol per cell plus
// pairwise at-most-one constraints per row/symbol and column/symbol.
BenchCase genLatin(const std::string& name, int n, bool givens) {
    int nvars = n * n * n;
    auto vid = [n](int r, int c, int s) { return ((r * n + c) * n + s) + 1; };
    std::vector<std::vector<int>> raw;
    for (int r = 0; r < n; ++r)
        for (int c = 0; c < n; ++c) {
            std::vector<int> cl;
            for (int s = 0; s < n; ++s) cl.push_back(vid(r, c, s));
            raw.push_back(std::move(cl));
        }
    for (int r = 0; r < n; ++r)
        for (int s = 0; s < n; ++s)
            for (int c1 = 0; c1 < n; ++c1)
                for (int c2 = c1 + 1; c2 < n; ++c2)
                    raw.push_back({-vid(r, c1, s), -vid(r, c2, s)});
    for (int c = 0; c < n; ++c)
        for (int s = 0; s < n; ++s)
            for (int r1 = 0; r1 < n; ++r1)
                for (int r2 = r1 + 1; r2 < n; ++r2)
                    raw.push_back({-vid(r1, c, s), -vid(r2, c, s)});
    if (givens) {
        // Givens taken from the canonical Latin square sym = (r+c) mod n.
        for (int c = 0; c < n; ++c) raw.push_back({vid(0, c, c % n)});
    }
    return {name, makeCnf(nvars, std::move(raw))};
}

// Pigeonhole principle PHP(p,h): p pigeons, h holes, p > h -> UNSAT.
BenchCase genPhp(const std::string& name, int p, int h) {
    int nvars = p * h;
    auto vid = [h](int i, int j) { return i * h + j + 1; };
    std::vector<std::vector<int>> raw;
    for (int i = 0; i < p; ++i) {
        std::vector<int> cl;
        for (int j = 0; j < h; ++j) cl.push_back(vid(i, j));
        raw.push_back(std::move(cl));
    }
    for (int j = 0; j < h; ++j)
        for (int i1 = 0; i1 < p; ++i1)
            for (int i2 = i1 + 1; i2 < p; ++i2)
                raw.push_back({-vid(i1, j), -vid(i2, j)});
    return {name, makeCnf(nvars, std::move(raw))};
}

// Odd parity ring: edge variables e_i; each vertex requires XOR of its two
// incident edges = 1 (encoded as (a∨b)(¬a∨¬b)). On an odd cycle XORing all
// vertex equations gives 0 = 1 -> UNSAT (Tseitin parity contradiction).
BenchCase genOddRing(const std::string& name, int len) {
    std::vector<std::vector<int>> raw;
    for (int i = 0; i < len; ++i) {
        int a = i + 1;             // edge i: vertex i -- i+1
        int b = ((i - 1 + len) % len) + 1; // edge i-1
        raw.push_back({a, b});
        raw.push_back({-a, -b});
    }
    return {name, makeCnf(len, std::move(raw))};
}

std::vector<BenchCase> buildBenchSuite() {
    std::vector<BenchCase> cases;
    cases.reserve(60);

    // 24 critical-region random 3-SAT instances.
    struct RSpec { uint64_t seed; int n; double ratio; const char* tag; };
    const RSpec randSpecs[24] = {
        {101, 40, 3.60, "r"}, {102, 40, 4.00, "r"}, {103, 40, 4.20, "r"},
        {104, 40, 4.26, "r"}, {105, 40, 4.30, "r"}, {106, 40, 4.50, "r"},
        {107, 40, 4.80, "r"}, {108, 40, 5.20, "r"},
        {201, 70, 4.00, "r"}, {202, 70, 4.20, "r"}, {203, 70, 4.26, "r"},
        {204, 70, 4.30, "r"}, {205, 70, 4.35, "r"}, {206, 70, 4.50, "r"},
        {207, 70, 4.80, "r"}, {208, 70, 5.00, "r"},
        {301, 100, 4.00, "r"}, {302, 100, 4.20, "r"}, {303, 100, 4.26, "r"},
        {304, 100, 4.30, "r"}, {305, 100, 4.35, "r"}, {306, 100, 4.40, "r"},
        {307, 100, 4.60, "r"}, {308, 100, 4.80, "r"},
    };
    for (int i = 0; i < 24; ++i) {
        std::string nm = std::string("rand3_") + std::to_string(i + 1) +
                         "_n" + std::to_string(randSpecs[i].n);
        cases.push_back(genRandom3(nm, randSpecs[i].seed, randSpecs[i].n,
                                   randSpecs[i].ratio));
    }

    // 12 graph-coloring instances (SAT cycles/grids/color-seeded graphs and
    // UNSAT odd-cycle / complete-graph over-coloring).
    cases.push_back(genColoring("color_c5_k3", 5, 3, cycleEdges(5)));
    cases.push_back(genColoring("color_c7_k3", 7, 3, cycleEdges(7)));
    cases.push_back(genColoring("color_c10_k3", 10, 3, cycleEdges(10)));
    cases.push_back(genColoring("color_c11_k3", 11, 3, cycleEdges(11)));
    cases.push_back(genColoring("color_grid5x5_k2", 25, 2, gridEdges(5, 5)));
    cases.push_back(genColoring("color_grid6x6_k3", 36, 3, gridEdges(6, 6)));
    {
        std::vector<int> col;
        auto e = coloredRandomEdges(20, 3, 0.35, 7001, col);
        cases.push_back(genColoring("color_rand20_k3", 20, 3, e));
    }
    {
        std::vector<int> col;
        auto e = coloredRandomEdges(30, 3, 0.28, 7002, col);
        cases.push_back(genColoring("color_rand30_k3", 30, 3, e));
    }
    cases.push_back(genColoring("color_oddcycle_c5_k2", 5, 2, cycleEdges(5)));
    cases.push_back(genColoring("color_oddcycle_c9_k2", 9, 2, cycleEdges(9)));
    {
        std::vector<std::pair<int, int>> e;
        for (int u = 0; u < 5; ++u)
            for (int v = u + 1; v < 5; ++v) e.push_back({u, v});
        cases.push_back(genColoring("color_K5_k3", 5, 3, e));
    }
    {
        std::vector<std::pair<int, int>> e;
        for (int u = 0; u < 6; ++u)
            for (int v = u + 1; v < 6; ++v) e.push_back({u, v});
        cases.push_back(genColoring("color_K6_k3", 6, 3, e));
    }

    // 10 Latin-square construction instances (all satisfiable).
    cases.push_back(genLatin("latin_n3", 3, false));
    cases.push_back(genLatin("latin_n4", 4, false));
    cases.push_back(genLatin("latin_n5", 5, false));
    cases.push_back(genLatin("latin_n6", 6, false));
    cases.push_back(genLatin("latin_n7", 7, false));
    cases.push_back(genLatin("latin_n8", 8, false));
    cases.push_back(genLatin("latin_n5_given", 5, true));
    cases.push_back(genLatin("latin_n6_given", 6, true));
    cases.push_back(genLatin("latin_n7_given", 7, true));
    cases.push_back(genLatin("latin_n8_given", 8, true));

    // 8 pigeonhole UNSAT instances.
    cases.push_back(genPhp("php_3_2", 3, 2));
    cases.push_back(genPhp("php_4_2", 4, 2));
    cases.push_back(genPhp("php_4_3", 4, 3));
    cases.push_back(genPhp("php_5_3", 5, 3));
    cases.push_back(genPhp("php_5_4", 5, 4));
    cases.push_back(genPhp("php_6_5", 6, 5));
    cases.push_back(genPhp("php_7_6", 7, 6));
    cases.push_back(genPhp("php_8_7", 8, 7));

    // 6 odd parity-ring (Tseitin) UNSAT instances.
    cases.push_back(genOddRing("parity_ring5", 5));
    cases.push_back(genOddRing("parity_ring7", 7));
    cases.push_back(genOddRing("parity_ring9", 9));
    cases.push_back(genOddRing("parity_ring13", 13));
    cases.push_back(genOddRing("parity_ring17", 17));
    cases.push_back(genOddRing("parity_ring25", 25));

    return cases;
}

int cmdBench() {
    std::vector<BenchCase> cases = buildBenchSuite();
    const bool debug = std::getenv("SATCDCL_BENCH_DEBUG") != nullptr;

    Clock::time_point t0 = Clock::now();
    int satCount = 0, unsatCount = 0, proofSteps = 0;
    bool allVerified = true;
    std::string failed;

    for (const BenchCase& bc : cases) {
        Clock::time_point ts = Clock::now();
        Solver solver(bc.cnf);
        SolveOutcome outcome = solver.solve();

        if (outcome.sat) {
            if (!modelSatisfiesOrig(bc.cnf, outcome.model)) {
                allVerified = false;
                failed = bc.name + ":model-check";
                break;
            }
            ++satCount;
        } else {
            RupVerifier::Result vr = verifyProofSequence(bc.cnf, outcome.proof);
            if (!vr.valid) {
                allVerified = false;
                failed = bc.name + ":rup-step-" + std::to_string(vr.failedStep);
                break;
            }
            if (outcome.proof.empty() || !outcome.proof.back().empty()) {
                allVerified = false;
                failed = bc.name + ":missing-empty";
                break;
            }
            proofSteps += vr.checked;
            ++unsatCount;
        }

        if (debug) {
            double ms = std::chrono::duration<double, std::milli>(Clock::now() - ts).count();
            std::cerr << "bench " << bc.name
                      << " vars=" << bc.cnf.nvars
                      << " clauses=" << bc.cnf.nclausesHeader
                      << " -> " << (outcome.sat ? "SAT" : "UNSAT")
                      << " conflicts=" << outcome.conflicts
                      << " proof=" << outcome.proof.size()
                      << " " << std::fixed << std::setprecision(2) << ms << "ms\n";
        }
    }

    double seconds = std::chrono::duration<double>(Clock::now() - t0).count();

    struct rusage ru;
    long long rssRaw = 0;
    if (getrusage(RUSAGE_SELF, &ru) == 0) rssRaw = ru.ru_maxrss;
#if defined(__APPLE__)
    long long rssMib = rssRaw / (1024LL * 1024LL); // macOS reports bytes
#else
    long long rssMib = rssRaw / 1024LL;            // Linux reports KiB
#endif

    bool ok = allVerified && static_cast<int>(cases.size()) == 60;
    std::cout << "{\"op\":\"bench\",\"ok\":" << (ok ? "true" : "false")
              << ",\"instances\":" << cases.size()
              << ",\"sat\":" << satCount
              << ",\"unsat\":" << unsatCount
              << ",\"all_verified\":" << (allVerified ? "true" : "false")
              << ",\"proof_steps_checked\":" << proofSteps
              << ",\"seconds\":" << std::fixed << std::setprecision(6) << seconds
              << ",\"peak_rss_mib\":" << rssMib
              << ",\"peak_rss_raw\":" << rssRaw;
    if (!failed.empty())
        std::cout << ",\"failed\":\"" << failed << "\"";
    std::cout << "}\n";
    return ok ? 0 : 1;
}

// ---------------------------------------------------------------------------
// Command line interface
// ---------------------------------------------------------------------------

int cmdSolve(int argc, char** argv) {
    if (argc != 3 && argc != 4) {
        std::cerr << "usage: satcdcl solve <in.cnf> [proof.rup]\n";
        return 2;
    }

    Cnf cnf;
    if (!parseCnfFile(argv[2], cnf)) {
        printInvalid();
        return 1;
    }

    Solver solver(cnf);
    SolveOutcome out = solver.solve();

    if (out.sat) {
        // Defense-in-depth: the emitted model must satisfy every raw clause.
        if (!modelSatisfiesOrig(cnf, out.model)) {
            printInvalid();
            return 1;
        }
        std::cout << "{\"op\":\"solve\",\"status\":\"SAT\",\"vars\":" << cnf.nvars
                  << ",\"clauses\":" << cnf.nclausesHeader
                  << ",\"conflicts\":" << out.conflicts
                  << ",\"decisions\":" << out.decisions
                  << ",\"model\":[";
        for (int i = 0; i < cnf.nvars; ++i) {
            if (i) std::cout << ',';
            std::cout << out.model[i];
        }
        std::cout << "]}\n";
        return 0;
    }

    if (argc == 4) {
        std::ofstream pf(argv[3], std::ios::out | std::ios::trunc);
        if (!pf) {
            printInvalid();
            return 1;
        }
        for (const auto& cl : out.proof) {
            for (int l : cl) pf << litToDimacs(l) << ' ';
            pf << "0\n";
        }
        if (!pf) {
            printInvalid();
            return 1;
        }
    }

    std::cout << "{\"op\":\"solve\",\"status\":\"UNSAT\",\"vars\":" << cnf.nvars
              << ",\"clauses\":" << cnf.nclausesHeader
              << ",\"conflicts\":" << out.conflicts
              << ",\"decisions\":" << out.decisions
              << ",\"proof_clauses\":" << out.proof.size() << "}\n";
    return 0;
}

int cmdVerify(int argc, char** argv) {
    if (argc != 4) {
        std::cerr << "usage: satcdcl verify <in.cnf> <proof.rup>\n";
        return 2;
    }

    Cnf cnf;
    if (!parseCnfFile(argv[2], cnf)) {
        printInvalid();
        return 1;
    }

    ProofParse pp = parseProofFile(argv[3], cnf.nvars);
    if (!pp.ioOk) {
        printInvalid();
        return 1;
    }
    if (!pp.syntaxOk) {
        std::cout << "{\"op\":\"verify\",\"valid\":false,\"failed_step\":"
                  << pp.failedStep << "}\n";
        return 0;
    }

    RupVerifier::Result r = verifyProofSequence(cnf, pp.steps);
    if (r.valid) {
        std::cout << "{\"op\":\"verify\",\"valid\":true,\"checked_clauses\":"
                  << r.checked << "}\n";
    } else {
        std::cout << "{\"op\":\"verify\",\"valid\":false,\"failed_step\":"
                  << r.failedStep << "}\n";
    }
    return 0;
}

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "solve") return cmdSolve(argc, argv);
    if (cmd == "verify") return cmdVerify(argc, argv);
    if (cmd == "bench") {
        if (argc != 2) return 2;
        return cmdBench();
    }
    return 2;
}
