// Four-level (database/table/page/row) multi-granularity intention lock
// manager. Five modes IS/IX/S/SIX/X, lattice-join upgrades, strict parent
// prerequisite validation, fair anti-starvation FIFO queues, upgrade
// arbitration and real-time wait-for-graph deadlock detection with full
// multi-level lock cleanup. C++17, no third-party dependencies.

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <mutex>
#include <random>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include <sys/resource.h>

namespace lockmgr {

// ---------------------------------------------------------------------------
// Lock modes, compatibility matrix and lattice join (least upper bound).
// ---------------------------------------------------------------------------

enum Mode : int {
    M_IS = 0,
    M_IX = 1,
    M_S = 2,
    M_SIX = 3,
    M_X = 4,
    M_BAD = -1
};

const char* modeName(Mode m) {
    static const char* const kNames[5] = {"IS", "IX", "S", "SIX", "X"};
    return kNames[static_cast<int>(m)];
}

Mode parseMode(const std::string& s) {
    if (s == "IS") return M_IS;
    if (s == "IX") return M_IX;
    if (s == "S") return M_S;
    if (s == "SIX") return M_SIX;
    if (s == "X") return M_X;
    return M_BAD;
}

// Compatibility matrix (symmetric). Rows/columns: IS, IX, S, SIX, X.
bool modesCompatible(Mode a, Mode b) {
    static const bool kCompat[5][5] = {
        // IS    IX     S      SIX    X
        {true, true, true, true, false},    // IS
        {true, true, false, false, false},  // IX
        {true, false, true, false, false},  // S
        {true, false, false, false, false}, // SIX
        {false, false, false, false, false} // X
    };
    return kCompat[static_cast<int>(a)][static_cast<int>(b)];
}

// Least upper bound of the mode lattice (same-transaction merge/upgrade).
Mode joinModes(Mode a, Mode b) {
    static const Mode kJoin[5][5] = {
        // IS    IX     S     SIX   X
        {M_IS, M_IX, M_S, M_SIX, M_X},     // IS
        {M_IX, M_IX, M_SIX, M_SIX, M_X},   // IX
        {M_S, M_SIX, M_S, M_SIX, M_X},     // S
        {M_SIX, M_SIX, M_SIX, M_SIX, M_X}, // SIX
        {M_X, M_X, M_X, M_X, M_X}          // X
    };
    return kJoin[static_cast<int>(a)][static_cast<int>(b)];
}

// Strict parsing of db:<d>[/tbl:<t>[/pg:<p>[/row:<r>]]]. Returns depth 1..4
// and the direct parent path (empty for depth 1).
bool parseResource(const std::string& s, int& depth, std::string& parent) {
    static const std::string kPrefix[4] = {"db:", "/tbl:", "/pg:", "/row:"};
    size_t pos = 0;
    int d = 0;
    while (d < 4) {
        const std::string& pre = kPrefix[d];
        if (s.size() < pos + pre.size() ||
            s.compare(pos, pre.size(), pre) != 0) {
            return false;
        }
        pos += pre.size();
        size_t slash = s.find('/', pos);
        std::string id = (slash == std::string::npos)
                             ? s.substr(pos)
                             : s.substr(pos, slash - pos);
        if (id.empty()) return false;
        for (char c : id) {
            if (c < '0' || c > '9') return false;
        }
        ++d;
        if (slash == std::string::npos) {
            if (pos + id.size() != s.size()) return false;
            depth = d;
            if (depth >= 2) {
                parent = s.substr(0, s.rfind('/'));
            } else {
                parent.clear();
            }
            return true;
        }
        pos = slash;
    }
    return false;
}

bool parsePositiveInt64(const std::string& s, int64_t& out) {
    if (s.empty()) return false;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
    }
    int64_t v = 0;
    for (char c : s) {
        int digit = c - '0';
        if (v > (INT64_MAX - digit) / 10) return false;
        v = v * 10 + digit;
    }
    if (v <= 0) return false;
    out = v;
    return true;
}

enum Status : int {
    ST_GRANTED = 0,
    ST_WAITING,
    ST_INVALID_HIERARCHY,
    ST_DEADLOCK_ABORT,
    ST_TXN_ABORTED
};

const char* statusName(Status st) {
    switch (st) {
        case ST_GRANTED: return "GRANTED";
        case ST_WAITING: return "WAITING";
        case ST_INVALID_HIERARCHY: return "INVALID_HIERARCHY";
        case ST_DEADLOCK_ABORT: return "DEADLOCK_ABORT";
        case ST_TXN_ABORTED: return "TXN_ABORTED";
    }
    return "UNKNOWN";
}

struct WokenEntry {
    int64_t txn;
    std::string res;
    Mode mode;
};

struct LockOutcome {
    Status status = ST_TXN_ABORTED;
    std::vector<int64_t> aborted;
    std::vector<WokenEntry> woken;
};

struct EndResult {
    bool known = false;
    size_t released = 0;
    std::vector<WokenEntry> woken;
};

struct Holder {
    int64_t txn;
    Mode mode;
};

struct Waiter {
    int64_t txn;
    Mode mode;
    bool upgrade;
};

struct ResState {
    std::vector<Holder> holders;
    std::vector<Waiter> waiters;
};

struct TxnState {
    bool active = true;
    bool waiting = false;
    std::string wait_res;
    Mode wait_mode = M_BAD;
    bool wait_upgrade = false;
    std::set<std::string> held;
};

// ---------------------------------------------------------------------------
// Core lock manager. All internal state is guarded by one mutex; a condition
// variable wakes threads blocked on the blocking lock API.
// ---------------------------------------------------------------------------

class LockMgr {
public:
    LockMgr() = default;

    // False when the transaction already exists and is still active.
    bool begin(int64_t txn) {
        std::lock_guard<std::mutex> lk(mu_);
        auto it = txns_.find(txn);
        if (it != txns_.end() && it->second.active) return false;
        TxnState ts;
        ts.active = true;
        txns_[txn] = std::move(ts);
        return true;
    }

    // Non-blocking lock request used by the script protocol.
    LockOutcome lock(int64_t txn, const std::string& res, int depth,
                     const std::string& parent, Mode mode) {
        std::lock_guard<std::mutex> lk(mu_);
        return lockImpl(txn, res, depth, parent, mode);
    }

    // Blocking lock request used by the benchmark; returns the terminal
    // status (GRANTED or DEADLOCK_ABORT).
    Status lockBlocking(int64_t txn, const std::string& res, int depth,
                        const std::string& parent, Mode mode) {
        std::unique_lock<std::mutex> lk(mu_);
        LockOutcome out = lockImpl(txn, res, depth, parent, mode);
        if (out.status != ST_WAITING) return out.status;
        cv_.wait(lk, [&] {
            auto it = txns_.find(txn);
            return it == txns_.end() || !it->second.waiting;
        });
        auto it = txns_.find(txn);
        if (it == txns_.end() || !it->second.active) {
            return ST_DEADLOCK_ABORT;
        }
        return ST_GRANTED;
    }

    EndResult end(int64_t txn) {
        std::lock_guard<std::mutex> lk(mu_);
        EndResult res = endImpl(txn);
        cv_.notify_all();
        return res;
    }

    struct Snapshot {
        std::vector<Holder> holders;
        std::vector<Waiter> waiters;
    };

    Snapshot snapshot(const std::string& res) {
        std::lock_guard<std::mutex> lk(mu_);
        Snapshot snap;
        auto it = resources_.find(res);
        if (it != resources_.end()) {
            snap.holders = it->second.holders;
            snap.waiters = it->second.waiters;
            std::sort(snap.holders.begin(), snap.holders.end(),
                      [](const Holder& a, const Holder& b) {
                          return a.txn < b.txn;
                      });
        }
        return snap;
    }

    // Compatibility check of all holders of one resource.
    int verifyResource(const std::string& res) {
        std::lock_guard<std::mutex> lk(mu_);
        auto it = resources_.find(res);
        if (it == resources_.end()) return 0;
        return countViolations(it->second);
    }

    struct GlobalStats {
        size_t held_locks = 0;
        size_t waiting = 0;
        size_t active_txns = 0;
        int violations = 0;
    };

    GlobalStats verifyAll() {
        std::lock_guard<std::mutex> lk(mu_);
        GlobalStats st;
        for (const auto& kv : resources_) {
            st.held_locks += kv.second.holders.size();
            st.waiting += kv.second.waiters.size();
            st.violations += countViolations(kv.second);
        }
        for (const auto& kv : txns_) {
            if (kv.second.active) ++st.active_txns;
        }
        return st;
    }

    uint64_t writeGrants() const { return x_grants_.load(); }

private:
    std::mutex mu_;
    std::condition_variable cv_;
    std::map<std::string, ResState> resources_;
    std::unordered_map<int64_t, TxnState> txns_;
    std::atomic<uint64_t> x_grants_{0};

    static int findHolderIdx(const ResState& rs, int64_t txn) {
        for (size_t i = 0; i < rs.holders.size(); ++i) {
            if (rs.holders[i].txn == txn)
                return static_cast<int>(i);
        }
        return -1;
    }

    static bool compatibleWithAll(const ResState& rs, Mode mode,
                                  int64_t self) {
        for (const Holder& h : rs.holders) {
            if (h.txn == self) continue;
            if (!modesCompatible(mode, h.mode)) return false;
        }
        return true;
    }

    static bool hasUpgradeWaiter(const ResState& rs) {
        for (const Waiter& w : rs.waiters) {
            if (w.upgrade) return true;
        }
        return false;
    }

    static int countViolations(const ResState& rs) {
        int bad = 0;
        for (size_t i = 0; i < rs.holders.size(); ++i) {
            for (size_t j = i + 1; j < rs.holders.size(); ++j) {
                if (!modesCompatible(rs.holders[i].mode,
                                     rs.holders[j].mode)) {
                    ++bad;
                }
            }
        }
        return bad;
    }

    // Parent prerequisite:
    //   IS/S on a child requires IS, IX or SIX on the direct parent;
    //   IX/SIX/X on a child requires IX or SIX on the direct parent.
    bool hierarchyOkLocked(int64_t txn, int depth, const std::string& parent,
                           Mode mode) {
        if (depth == 1) return true;
        auto it = resources_.find(parent);
        if (it == resources_.end()) return false;
        int idx = findHolderIdx(it->second, txn);
        if (idx < 0) return false;
        Mode pm = it->second.holders[idx].mode;
        if (mode == M_IS || mode == M_S) {
            return pm == M_IS || pm == M_IX || pm == M_SIX;
        }
        return pm == M_IX || pm == M_SIX;
    }

    void eraseResIfEmptyLocked(const std::string& res) {
        auto it = resources_.find(res);
        if (it != resources_.end() && it->second.holders.empty() &&
            it->second.waiters.empty()) {
            resources_.erase(it);
        }
    }

    // Grant everything grantable from the head of the fair queue.
    std::vector<WokenEntry> pumpLocked(const std::string& res) {
        std::vector<WokenEntry> woken;
        auto rit = resources_.find(res);
        if (rit == resources_.end()) return woken;
        ResState& rs = rit->second;
        while (!rs.waiters.empty()) {
            Waiter head = rs.waiters.front();
            auto tit = txns_.find(head.txn);
            if (tit == txns_.end() || !tit->second.active) {
                rs.waiters.erase(rs.waiters.begin());
                continue;
            }
            if (head.upgrade) {
                int hi = findHolderIdx(rs, head.txn);
                if (hi < 0) {
                    rs.waiters.erase(rs.waiters.begin());
                    continue;
                }
                Mode merged = joinModes(rs.holders[hi].mode, head.mode);
                if (!compatibleWithAll(rs, merged, head.txn)) break;
                rs.waiters.erase(rs.waiters.begin());
                rs.holders[hi].mode = merged;
                tit->second.waiting = false;
                tit->second.wait_res.clear();
                if (merged == M_X) x_grants_.fetch_add(1);
                woken.push_back({head.txn, res, head.mode});
            } else {
                if (!compatibleWithAll(rs, head.mode, head.txn)) break;
                rs.waiters.erase(rs.waiters.begin());
                rs.holders.push_back({head.txn, head.mode});
                tit->second.held.insert(res);
                tit->second.waiting = false;
                tit->second.wait_res.clear();
                if (head.mode == M_X) x_grants_.fetch_add(1);
                woken.push_back({head.txn, res, head.mode});
            }
        }
        eraseResIfEmptyLocked(res);
        return woken;
    }

    // Abort a deadlock victim: remove its pending waiter, release every lock
    // it holds on every level, fairly wake every request that becomes
    // grantable, and erase the transaction completely (no ghost residue).
    std::vector<WokenEntry> abortLocked(int64_t victim) {
        std::vector<WokenEntry> woken;
        auto it = txns_.find(victim);
        if (it == txns_.end()) return woken;
        TxnState& ts = it->second;
        ts.active = false;
        if (ts.waiting) {
            auto rit = resources_.find(ts.wait_res);
            if (rit != resources_.end()) {
                auto& q = rit->second.waiters;
                q.erase(std::remove_if(q.begin(), q.end(),
                                       [&](const Waiter& w) {
                                           return w.txn == victim;
                                       }),
                        q.end());
            }
            ts.waiting = false;
            ts.wait_res.clear();
        }
        std::set<std::string> held = ts.held;
        for (const std::string& r : held) {
            auto rit = resources_.find(r);
            if (rit == resources_.end()) continue;
            auto& hs = rit->second.holders;
            hs.erase(std::remove_if(hs.begin(), hs.end(),
                                    [&](const Holder& h) {
                                        return h.txn == victim;
                                    }),
                     hs.end());
            auto w = pumpLocked(r);
            woken.insert(woken.end(), w.begin(), w.end());
        }
        ts.held.clear();
        txns_.erase(it);
        return woken;
    }

    // Build the wait-for graph:
    //   waiter -> every incompatible holder of the same resource;
    //   waiter -> every earlier waiter (fair FIFO ordering);
    //   upgrader -> every competing upgrader of the same resource.
    std::unordered_map<int64_t, std::vector<int64_t>>
    buildWaitGraphLocked() const {
        std::unordered_map<int64_t, std::vector<int64_t>> adj;
        for (const auto& kv : resources_) {
            const ResState& rs = kv.second;
            for (size_t i = 0; i < rs.waiters.size(); ++i) {
                const Waiter& wt = rs.waiters[i];
                Mode wanted = wt.mode;
                if (wt.upgrade) {
                    int hi = findHolderIdx(rs, wt.txn);
                    Mode cur = (hi >= 0) ? rs.holders[hi].mode : wt.mode;
                    wanted = joinModes(cur, wt.mode);
                }
                std::set<int64_t> edges;
                for (const Holder& h : rs.holders) {
                    if (h.txn == wt.txn) continue;
                    if (!modesCompatible(wanted, h.mode)) {
                        edges.insert(h.txn);
                    }
                }
                for (size_t j = 0; j < i; ++j) {
                    edges.insert(rs.waiters[j].txn);
                }
                if (wt.upgrade) {
                    for (size_t j = 0; j < rs.waiters.size(); ++j) {
                        if (j != i && rs.waiters[j].upgrade) {
                            edges.insert(rs.waiters[j].txn);
                        }
                    }
                }
                auto& list = adj[wt.txn];
                for (int64_t t : edges) {
                    if (std::find(list.begin(), list.end(), t) ==
                        list.end()) {
                        list.push_back(t);
                    }
                }
            }
        }
        return adj;
    }

    // DFS cycle search; returns one cycle as the ordered stack of txn ids.
    std::vector<int64_t> findCycleLocked() const {
        std::unordered_map<int64_t, std::vector<int64_t>> adj =
            buildWaitGraphLocked();
        std::unordered_map<int64_t, int> color;  // 0 white,1 gray,2 black
        std::vector<int64_t> stack;
        std::vector<int64_t> cycle;
        std::function<bool(int64_t)> dfs = [&](int64_t node) -> bool {
            color[node] = 1;
            stack.push_back(node);
            auto it = adj.find(node);
            if (it != adj.end()) {
                for (int64_t nb : it->second) {
                    int c = color.count(nb) ? color[nb] : 0;
                    if (c == 0) {
                        if (dfs(nb)) return true;
                    } else if (c == 1) {
                        auto pos =
                            std::find(stack.begin(), stack.end(), nb);
                        cycle.assign(pos, stack.end());
                        return true;
                    }
                }
            }
            stack.pop_back();
            color[node] = 2;
            return false;
        };
        for (const auto& kv : adj) {
            if ((color.count(kv.first) ? color[kv.first] : 0) == 0) {
                if (dfs(kv.first)) break;
            }
        }
        return cycle;
    }

    LockOutcome lockImpl(int64_t txn, const std::string& res, int depth,
                         const std::string& parent, Mode mode) {
        LockOutcome out;
        auto tit = txns_.find(txn);
        if (tit == txns_.end() || !tit->second.active) {
            out.status = ST_TXN_ABORTED;
            return out;
        }
        TxnState& ts = tit->second;
        if (ts.waiting) {
            // One outstanding request per transaction is the protocol
            // invariant; a second request cannot be serviced.
            out.status = ST_TXN_ABORTED;
            return out;
        }
        auto rit = resources_.find(res);
        if (rit == resources_.end()) {
            rit = resources_.emplace(res, ResState()).first;
        }
        ResState& rs = rit->second;
        int hi = findHolderIdx(rs, txn);
        if (hi >= 0) {
            // Same-transaction re-request: lattice join upgrade.
            Mode current = rs.holders[hi].mode;
            Mode merged = joinModes(current, mode);
            if (merged == current) {
                out.status = ST_GRANTED;
                return out;
            }
            if (!hierarchyOkLocked(txn, depth, parent, mode)) {
                eraseResIfEmptyLocked(res);
                out.status = ST_INVALID_HIERARCHY;
                return out;
            }
            if (compatibleWithAll(rs, merged, txn) &&
                !hasUpgradeWaiter(rs)) {
                rs.holders[hi].mode = merged;
                if (merged == M_X) x_grants_.fetch_add(1);
                out.status = ST_GRANTED;
                return out;
            }
            // Upgrade waiters jump ahead of ordinary waiters but stay
            // behind previously queued upgraders.
            size_t pos = 0;
            while (pos < rs.waiters.size() && rs.waiters[pos].upgrade) {
                ++pos;
            }
            rs.waiters.insert(
                rs.waiters.begin() + static_cast<ptrdiff_t>(pos),
                Waiter{txn, mode, true});
            ts.waiting = true;
            ts.wait_res = res;
            ts.wait_mode = mode;
            ts.wait_upgrade = true;
        } else {
            if (!hierarchyOkLocked(txn, depth, parent, mode)) {
                eraseResIfEmptyLocked(res);
                out.status = ST_INVALID_HIERARCHY;
                return out;
            }
            // Fair queue: never overtake an existing waiter, even when the
            // new request is compatible with every current holder.
            if (rs.waiters.empty() && compatibleWithAll(rs, mode, txn)) {
                rs.holders.push_back({txn, mode});
                ts.held.insert(res);
                if (mode == M_X) x_grants_.fetch_add(1);
                out.status = ST_GRANTED;
                return out;
            }
            rs.waiters.push_back(Waiter{txn, mode, false});
            ts.waiting = true;
            ts.wait_res = res;
            ts.wait_mode = mode;
            ts.wait_upgrade = false;
        }

        // Deadlock resolution: repeatedly break cycles by aborting the
        // youngest transaction (largest txn_id) in a detected cycle.
        while (true) {
            std::vector<int64_t> cycle = findCycleLocked();
            if (cycle.empty()) break;
            int64_t victim = *std::max_element(cycle.begin(), cycle.end());
            out.aborted.push_back(victim);
            auto w = abortLocked(victim);
            out.woken.insert(out.woken.end(), w.begin(), w.end());
        }

        auto after = txns_.find(txn);
        if (after == txns_.end() || !after->second.active) {
            out.status = ST_DEADLOCK_ABORT;
        } else if (!after->second.waiting) {
            out.status = ST_GRANTED;
        } else {
            out.status = ST_WAITING;
        }
        cv_.notify_all();
        return out;
    }

    EndResult endImpl(int64_t txn) {
        EndResult res;
        auto it = txns_.find(txn);
        if (it == txns_.end() || !it->second.active) {
            return res;
        }
        TxnState& ts = it->second;
        res.known = true;
        if (ts.waiting) {
            auto rit = resources_.find(ts.wait_res);
            if (rit != resources_.end()) {
                auto& q = rit->second.waiters;
                q.erase(std::remove_if(q.begin(), q.end(),
                                       [&](const Waiter& w) {
                                           return w.txn == txn;
                                       }),
                        q.end());
            }
            ts.waiting = false;
            ts.wait_res.clear();
        }
        std::set<std::string> held = ts.held;
        res.released = held.size();
        for (const std::string& r : held) {
            auto rit = resources_.find(r);
            if (rit == resources_.end()) continue;
            auto& hs = rit->second.holders;
            hs.erase(std::remove_if(hs.begin(), hs.end(),
                                    [&](const Holder& h) {
                                        return h.txn == txn;
                                    }),
                     hs.end());
            auto w = pumpLocked(r);
            res.woken.insert(res.woken.end(), w.begin(), w.end());
        }
        ts.held.clear();
        txns_.erase(it);
        return res;
    }
};

// ---------------------------------------------------------------------------
// Reusable generation barrier (C++17 has no std::barrier).
// ---------------------------------------------------------------------------

class Barrier {
public:
    explicit Barrier(size_t n) : n_(n) {}
    void wait() {
        std::unique_lock<std::mutex> lk(mu_);
        size_t generation = generation_;
        if (++arrived_ == n_) {
            ++generation_;
            arrived_ = 0;
            cv_.notify_all();
        } else {
            cv_.wait(lk, [&] { return generation_ != generation; });
        }
    }

private:
    std::mutex mu_;
    std::condition_variable cv_;
    size_t n_;
    size_t arrived_ = 0;
    size_t generation_ = 0;
};

// ---------------------------------------------------------------------------
// Concurrency benchmark: 8 threads, 50,000 lock operations, including
// deliberately constructed 3/4-node wait-for cycles and hot-row contention.
// ---------------------------------------------------------------------------

struct ThreadStat {
    uint64_t lock_ops = 0;
    uint64_t deadlocks = 0;
    uint64_t invalid = 0;
    uint64_t compat_bad = 0;
};

long peakRssBytes() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
    long v = ru.ru_maxrss;
#if defined(__linux__)
    return v * 1024L;  // Linux reports kilobytes.
#else
    return v;         // macOS reports bytes.
#endif
}

int runBench() {
    constexpr int kThreads = 8;
    constexpr uint64_t kTotalOps = 50000;
    constexpr uint64_t kPerThread = kTotalOps / kThreads;  // 6250
    constexpr int kRounds = 8;

    LockMgr mgr;
    std::atomic<int64_t> next_id{100000};
    std::vector<ThreadStat> stats(kThreads);
    Barrier bar3(3);
    Barrier bar4(4);

    auto check = [&](ThreadStat& st, const std::string& res, Status s) {
        if (s == ST_INVALID_HIERARCHY || s == ST_TXN_ABORTED) {
            ++st.invalid;
        }
        st.compat_bad += static_cast<uint64_t>(mgr.verifyResource(res));
    };

    // One deliberately constructed deadlock ring of `size` participants.
    auto ring_round = [&](int /*tid*/, int k, int size, int round,
                          Barrier& bar, ThreadStat& st) {
        const int64_t id = next_id.fetch_add(1);
        mgr.begin(id);
        const long base = (size == 3 ? 10000L : 20000L) + round * 100L;
        const std::string db = "db:7";
        const std::string tbl = "db:7/tbl:7";
        const std::string pg = "db:7/tbl:7/pg:7";
        const std::string row_a =
            pg + "/row:" + std::to_string(base + k);
        const std::string row_b =
            pg + "/row:" + std::to_string(base + (k + 1) % size);

        Status s;
        s = mgr.lockBlocking(id, db, 1, "", M_IX);
        check(st, db, s);
        s = mgr.lockBlocking(id, tbl, 2, db, M_IX);
        check(st, tbl, s);
        s = mgr.lockBlocking(id, pg, 3, tbl, M_IX);
        check(st, pg, s);
        st.lock_ops += 3;

        bar.wait();
        s = mgr.lockBlocking(id, row_a, 4, pg, M_X);
        check(st, row_a, s);
        st.lock_ops += 1;

        bar.wait();
        s = mgr.lockBlocking(id, row_b, 4, pg, M_X);
        check(st, row_b, s);
        st.lock_ops += 1;
        if (s == ST_DEADLOCK_ABORT) {
            ++st.deadlocks;
        } else if (s != ST_GRANTED) {
            ++st.invalid;
        }
        mgr.end(id);
    };

    auto worker = [&](int tid) {
        ThreadStat& st = stats[tid];
        std::mt19937_64 rng(static_cast<uint64_t>(tid) *
                                0x9e3779b97f4a7c15ULL ^
                            0xd1b54a32d192ed03ULL);

        // Phase 1: engineered 3-node (threads 0..2) and 4-node (0..3)
        // wait-for rings.
        for (int round = 0; round < kRounds; ++round) {
            if (tid < 3) ring_round(tid, tid, 3, round, bar3, st);
            if (tid < 4) ring_round(tid, tid, 4, round, bar4, st);
        }

        uint64_t ring_ops = 0;
        if (tid < 3) ring_ops += static_cast<uint64_t>(kRounds) * 5;
        if (tid < 4) ring_ops += static_cast<uint64_t>(kRounds) * 5;
        uint64_t budget = kPerThread - ring_ops;

        const std::string db = "db:3";
        const std::string tbl = "db:3/tbl:9";
        const std::string pg = "db:3/tbl:9/pg:5";

        // Phase 2: mixed read/write hot-contention mini transactions.
        while (budget > 0) {
            const int64_t id = next_id.fetch_add(1);
            mgr.begin(id);
            bool write_tx = (rng() & 1U) == 0;
            bool page_only = (rng() % 8U) == 0U;
            Mode hm = write_tx ? M_IX : M_IS;
            bool aborted = false;

            auto take = [&](const std::string& res, int depth,
                            const std::string& par, Mode m) -> bool {
                if (budget == 0) return false;
                Status s = mgr.lockBlocking(id, res, depth, par, m);
                --budget;
                ++st.lock_ops;
                check(st, res, s);
                if (s == ST_DEADLOCK_ABORT) {
                    aborted = true;
                    return false;
                }
                return s == ST_GRANTED;
            };

            if (!take(db, 1, "", hm)) goto done;
            if (!take(tbl, 2, db, hm)) goto done;
            if (!take(pg, 3, tbl, hm)) goto done;

            if (!page_only) {
                long row = (rng() % 5U == 0U)
                               ? 0L
                               : static_cast<long>(rng() % 64U);
                std::string rr = pg + "/row:" + std::to_string(row);
                if (write_tx && (rng() % 3U == 0U)) {
                    // Read-then-upgrade S -> X on the hot row; concurrent
                    // upgraders can themselves form upgrade deadlocks.
                    if (!take(rr, 4, pg, M_S)) goto done;
                    if (!take(rr, 4, pg, M_X)) goto done;
                } else {
                    if (!take(rr, 4, pg, write_tx ? M_X : M_S)) goto done;
                }
            }
        done:
            mgr.end(id);
            if (aborted) ++st.deadlocks;
        }
    };

    auto t0 = std::chrono::steady_clock::now();
    std::vector<std::thread> pool;
    for (int i = 0; i < kThreads; ++i) {
        pool.emplace_back(worker, i);
    }
    for (auto& t : pool) t.join();
    auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();

    ThreadStat total;
    for (const ThreadStat& s : stats) {
        total.lock_ops += s.lock_ops;
        total.deadlocks += s.deadlocks;
        total.invalid += s.invalid;
        total.compat_bad += s.compat_bad;
    }
    LockMgr::GlobalStats gs = mgr.verifyAll();
    size_t leaked = gs.held_locks + gs.waiting + gs.active_txns;
    uint64_t write_grants = mgr.writeGrants();
    long rss = peakRssBytes();

    bool ok = (total.lock_ops == kTotalOps) && (total.invalid == 0) &&
              (total.compat_bad == 0) && (gs.violations == 0) &&
              (leaked == 0) && (total.deadlocks > 0) &&
              (write_grants > 0) && (seconds <= 0.65) &&
              (rss <= 48L * 1024L * 1024L);

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"threads\":" << kThreads
              << ",\"lock_ops\":" << total.lock_ops
              << ",\"compat_violations\":"
              << (total.compat_bad + static_cast<uint64_t>(gs.violations))
              << ",\"leaked_locks\":" << leaked
              << ",\"deadlocks_resolved\":" << total.deadlocks
              << ",\"write_grants\":" << write_grants
              << ",\"seconds\":" << seconds
              << ",\"peak_rss_bytes\":" << rss
              << ",\"peak_rss_mib\":" << (static_cast<double>(rss) /
                                           (1024.0 * 1024.0))
              << "}\n";
    return ok ? 0 : 1;
}

// ---------------------------------------------------------------------------
// Script protocol.
// ---------------------------------------------------------------------------

void printWoken(const std::vector<WokenEntry>& woken) {
    std::cout << ",\"woken\":[";
    for (size_t i = 0; i < woken.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << '[' << woken[i].txn << ",\"" << woken[i].res
                  << "\",\"" << modeName(woken[i].mode) << "\"]";
    }
    std::cout << ']';
}

int runScript(const std::string& path) {
    std::ifstream in(path);
    if (!in) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    LockMgr mgr;
    std::string line;
    bool any = false;
    while (std::getline(in, line)) {
        size_t hash = line.find('#');
        if (hash != std::string::npos) line.resize(hash);
        std::istringstream iss(line);
        std::string op;
        if (!(iss >> op)) continue;
        any = true;
        if (op == "BEGIN") {
            std::string tok;
            std::string extra;
            if (!(iss >> tok) || (iss >> extra)) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            int64_t txn = 0;
            if (!parsePositiveInt64(tok, txn) || !mgr.begin(txn)) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
        } else if (op == "LOCK") {
            std::string ttok, res, mtok, extra;
            if (!(iss >> ttok >> res >> mtok) || (iss >> extra)) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            int64_t txn = 0;
            Mode mode = parseMode(mtok);
            int depth = 0;
            std::string parent;
            if (!parsePositiveInt64(ttok, txn) || mode == M_BAD ||
                !parseResource(res, depth, parent)) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            LockOutcome out = mgr.lock(txn, res, depth, parent, mode);
            std::cout << "{\"op\":\"lock\",\"txn\":" << txn
                      << ",\"res\":\"" << res << "\",\"mode\":\""
                      << modeName(mode) << "\",\"status\":\""
                      << statusName(out.status) << "\",\"aborted\":[";
            for (size_t i = 0; i < out.aborted.size(); ++i) {
                if (i) std::cout << ',';
                std::cout << out.aborted[i];
            }
            std::cout << ']';
            printWoken(out.woken);
            std::cout << "}\n";
        } else if (op == "COMMIT" || op == "ABORT") {
            std::string ttok, extra;
            if (!(iss >> ttok) || (iss >> extra)) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            int64_t txn = 0;
            if (!parsePositiveInt64(ttok, txn)) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            EndResult er = mgr.end(txn);
            std::cout << "{\"op\":\""
                      << (op == "COMMIT" ? "commit" : "abort")
                      << "\",\"txn\":" << txn
                      << ",\"released\":" << er.released;
            printWoken(er.woken);
            std::cout << "}\n";
        } else if (op == "STATE") {
            std::string res, extra;
            if (!(iss >> res) || (iss >> extra)) {
                std::cout << "{\"error\":\"INVALID\"}\n";
                return 1;
            }
            LockMgr::Snapshot snap = mgr.snapshot(res);
            std::cout << "{\"op\":\"state\",\"res\":\"" << res
                      << "\",\"holders\":[";
            for (size_t i = 0; i < snap.holders.size(); ++i) {
                if (i) std::cout << ',';
                std::cout << '[' << snap.holders[i].txn << ",\""
                          << modeName(snap.holders[i].mode) << "\"]";
            }
            std::cout << "],\"waiters\":[";
            for (size_t i = 0; i < snap.waiters.size(); ++i) {
                if (i) std::cout << ',';
                const Waiter& w = snap.waiters[i];
                std::cout << '[' << w.txn << ",\"" << modeName(w.mode)
                          << "\"," << (w.upgrade ? "true" : "false")
                          << ']';
            }
            std::cout << "]}\n";
        } else {
            std::cout << "{\"error\":\"INVALID\"}\n";
            return 1;
        }
    }
    if (!any) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    return 0;
}

}  // namespace lockmgr

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc == 3) {
        return lockmgr::runScript(argv[2]);
    }
    if (mode == "bench" && argc == 2) {
        return lockmgr::runBench();
    }
    return 2;
}
