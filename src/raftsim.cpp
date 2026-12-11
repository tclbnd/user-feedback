// raftsim: deterministic multi-node Raft replication + log compaction
// simulation engine. Zero external dependencies (C++17).
//
// Implements:
//   * term monotonicity + durable at-most-one vote per term
//   * RequestVote log-up-to-date election safety (one leader per term)
//   * Figure-8 commit rule (only current-term entries advance commit)
//   * conflict-term fast rollback on AppendEntries rejection
//   * snapshot truncation + atomic InstallSnapshot catch-up
//   * deterministic network: partitions, FIFO hold/release, crash/recover

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <deque>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

namespace {

using i64 = long long;
using u64 = unsigned long long;

// ---------------------------------------------------------------------------
// Data model
// ---------------------------------------------------------------------------

struct Entry {
    i64 term;
    std::string key;
    int op;  // 0 = SET, 1 = ADD
    i64 val;
};

struct Snapshot {
    i64 index = 0;
    i64 term = 0;
    std::map<std::string, i64> kv;  // state machine contents at `index`
};

struct Node {
    // --- durable state (survives crash) ---
    i64 current_term = 0;
    int voted_for = -1;
    std::deque<Entry> log;  // front index == snap.index + 1
    Snapshot snap;
    i64 durable_commit = 0;  // high-water mark ever known committed

    // --- volatile state (cleared on crash) ---
    bool alive = true;
    int role = 0;  // 0 follower, 1 candidate, 2 leader
    i64 commit_index = 0;
    i64 last_applied = 0;
    std::vector<i64> next_index;
    std::vector<i64> match_index;
    std::vector<int> votes;  // candidate: per-node grant (-1 pending)
    std::map<std::string, i64> live_kv;  // state machine at last_applied
};

struct Msg {
    int from;
    int to;
    int type;  // 0 RV, 1 RVReply, 2 AE, 3 AEReply, 4 Snap, 5 SnapReply
    i64 term = 0;

    // RequestVote
    i64 last_log_index = 0;
    i64 last_log_term = 0;

    // AppendEntries
    i64 prev_log_index = 0;
    i64 prev_log_term = 0;
    i64 leader_commit = 0;
    std::vector<Entry> entries;

    // replies
    bool success = false;
    i64 conflict_term = 0;
    i64 conflict_index = 0;

    // InstallSnapshot
    i64 snap_index = 0;
    i64 snap_term = 0;
    std::map<std::string, i64> snap_kv;
};

class Engine {
public:
    int n_ = 0;
    std::vector<Node> nodes_;
    u64 rpc_count_ = 0;

    std::vector<std::vector<bool>> partition_;  // true = reachable
    std::vector<std::vector<bool>> hold_;       // true = hold from->to
    std::deque<Msg> pending_;
    std::deque<Msg> held_;

    bool initialized() const { return n_ > 0; }

    // --- log helpers -------------------------------------------------------
    static i64 firstLogIndex(const Node& nd) { return nd.snap.index + 1; }

    static i64 lastLogIndex(const Node& nd) {
        return nd.snap.index + static_cast<i64>(nd.log.size());
    }

    i64 termAt(const Node& nd, i64 index) const {
        if (index <= 0) return 0;
        if (index == nd.snap.index) return nd.snap.term;
        if (index < nd.snap.index) return -1;  // compacted away, unknown
        i64 p = index - (nd.snap.index + 1);
        return nd.log[static_cast<size_t>(p)].term;
    }

    i64 lastLogTerm(const Node& nd) const {
        return nd.log.empty() ? nd.snap.term : nd.log.back().term;
    }

    // First retained index whose entry has the given term.
    i64 firstIndexOfTerm(const Node& nd, i64 term) const {
        i64 base = nd.snap.index + 1;
        for (size_t i = 0; i < nd.log.size(); ++i) {
            if (nd.log[i].term == term)
                return base + static_cast<i64>(i);
            if (nd.log[i].term > term) break;
        }
        return base;
    }

    static void applyEntry(Node& nd, const Entry& e) {
        if (e.op == 0)
            nd.live_kv[e.key] = e.val;
        else
            nd.live_kv[e.key] += e.val;
    }

    void advanceApplied(Node& nd) {
        while (nd.last_applied < nd.commit_index) {
            i64 idx = nd.last_applied + 1;
            i64 p = idx - (nd.snap.index + 1);
            applyEntry(nd, nd.log[static_cast<size_t>(p)]);
            ++nd.last_applied;
        }
    }

    // --- network ------------------------------------------------------------
    bool canDeliver(const Msg& m) const {
        if (!nodes_[m.from].alive || !nodes_[m.to].alive) return false;
        if (!partition_[m.from][m.to]) return false;
        if (hold_[m.from][m.to]) return false;
        return true;
    }

    void send(Msg m) {
        if (!nodes_[m.from].alive || !nodes_[m.to].alive) return;
        if (!partition_[m.from][m.to]) return;  // dropped at send time
        pending_.push_back(std::move(m));
    }

    // --- term discipline ----------------------------------------------------
    void stepDownHigherTerm(Node& nd, i64 term) {
        if (term > nd.current_term) {
            nd.current_term = term;
            nd.voted_for = -1;
            nd.role = 0;
        }
    }

    // --- election -----------------------------------------------------------
    void startElection(int id) {
        Node& nd = nodes_[id];
        if (!nd.alive) return;
        ++nd.current_term;
        nd.role = 1;
        nd.voted_for = id;
        nd.votes.assign(static_cast<size_t>(n_), -1);
        nd.votes[static_cast<size_t>(id)] = 1;
        for (int j = 0; j < n_; ++j) {
            if (j == id) continue;
            Msg m;
            m.from = id;
            m.to = j;
            m.type = 0;
            m.term = nd.current_term;
            m.last_log_index = lastLogIndex(nd);
            m.last_log_term = lastLogTerm(nd);
            send(m);
        }
        if (n_ == 1) becomeLeader(id);
    }

    void becomeLeader(int id) {
        Node& nd = nodes_[id];
        nd.role = 2;
        i64 li = lastLogIndex(nd);
        nd.next_index.assign(static_cast<size_t>(n_), li + 1);
        nd.match_index.assign(static_cast<size_t>(n_), 0);
        nd.match_index[static_cast<size_t>(id)] = li;
        nd.votes.clear();
    }

    bool logUpToDate(const Node& voter, i64 cLastTerm,
                     i64 cLastIndex) const {
        i64 myTerm = lastLogTerm(voter);
        i64 myIndex = lastLogIndex(voter);
        if (cLastTerm != myTerm) return cLastTerm > myTerm;
        return cLastIndex >= myIndex;
    }

    void handleRequestVote(const Msg& m) {
        Node& nd = nodes_[m.to];
        bool grant = false;
        if (m.term >= nd.current_term) {
            stepDownHigherTerm(nd, m.term);
            bool voteOk = (nd.voted_for == -1 || nd.voted_for == m.from);
            if (voteOk &&
                logUpToDate(nd, m.last_log_term, m.last_log_index)) {
                grant = true;
                nd.voted_for = m.from;
                nd.role = 0;
            }
        }
        Msg r;
        r.from = m.to;
        r.to = m.from;
        r.type = 1;
        r.term = nd.current_term;
        r.success = grant;
        send(r);
    }

    void handleRequestVoteReply(const Msg& m) {
        // The candidate is the receiver of this reply.
        Node& nd = nodes_[m.to];
        if (!nd.alive || nd.role != 1 || m.term != nd.current_term) return;
        if (static_cast<int>(nd.votes.size()) != n_) return;
        nd.votes[static_cast<size_t>(m.from)] = m.success ? 1 : 0;
        int grants = 0;
        for (int v : nd.votes)
            if (v == 1) ++grants;
        if (grants > n_ / 2) becomeLeader(m.to);
    }

    // --- leader-side replication --------------------------------------------
    void leaderSendRound(int id) {
        Node& ld = nodes_[id];
        for (int j = 0; j < n_; ++j) {
            if (j == id || !nodes_[j].alive) continue;
            i64 ni = ld.next_index[static_cast<size_t>(j)];
            i64 li = lastLogIndex(ld);
            if (ni <= ld.snap.index) {
                Msg m;
                m.from = id;
                m.to = j;
                m.type = 4;
                m.term = ld.current_term;
                m.snap_index = ld.snap.index;
                m.snap_term = ld.snap.term;
                m.snap_kv = ld.snap.kv;
                send(m);
                continue;
            }
            Msg m;
            m.from = id;
            m.to = j;
            m.type = 2;
            m.term = ld.current_term;
            m.prev_log_index = ni - 1;
            m.prev_log_term = termAt(ld, ni - 1);
            m.leader_commit = ld.commit_index;
            const i64 kMaxBatch = 256;
            i64 take = std::min(kMaxBatch, li - ni + 1);
            if (take > 0) {
                i64 base = ld.snap.index + 1;
                size_t p = static_cast<size_t>(ni - base);
                m.entries.assign(
                    ld.log.begin() + static_cast<long>(p),
                    ld.log.begin() + static_cast<long>(p + take));
            }
            send(m);
        }
    }

    void advanceLeaderCommit(Node& ld, int id) {
        i64 li = lastLogIndex(ld);
        for (i64 cand = li; cand > ld.commit_index; --cand) {
            if (termAt(ld, cand) != ld.current_term) continue;  // Figure-8
            int cnt = 1;
            for (int j = 0; j < n_; ++j)
                if (j != id &&
                    ld.match_index[static_cast<size_t>(j)] >= cand)
                    ++cnt;
            if (cnt > n_ / 2) {
                ld.commit_index = cand;
                ld.durable_commit = std::max(ld.durable_commit, cand);
                advanceApplied(ld);
                break;
            }
        }
    }

    void handleAppendEntriesReply(const Msg& m) {
        // The leader is the receiver of this reply; m.from is the follower.
        Node& ld = nodes_[m.to];
        if (!ld.alive || ld.role != 2) return;
        if (m.term > ld.current_term) {
            stepDownHigherTerm(ld, m.term);
            return;
        }
        if (m.term != ld.current_term) return;
        size_t j = static_cast<size_t>(m.from);
        if (m.success) {
            i64 matched = m.conflict_index;  // carries new match index
            if (matched > ld.match_index[j]) {
                ld.match_index[j] = matched;
                ld.next_index[j] = matched + 1;
            }
            advanceLeaderCommit(ld, m.to);
        } else {
            i64 cur = ld.next_index[j];
            if (m.conflict_term > 0) {
                i64 probe = (m.conflict_term == ld.snap.term)
                                ? ld.snap.index + 1
                                : firstIndexOfTerm(ld, m.conflict_term);
                cur = std::min(cur, probe);
            } else {
                cur = std::min(cur, m.conflict_index + 1);
            }
            if (cur < 1) cur = 1;
            ld.next_index[j] = cur;
        }
    }

    // --- follower-side replication ------------------------------------------
    void handleAppendEntries(const Msg& m) {
        Node& nd = nodes_[m.to];
        if (m.term < nd.current_term) {
            replyAE(m, false, 0, 0);
            return;
        }
        stepDownHigherTerm(nd, m.term);
        nd.role = 0;  // recognize leader
        if (m.prev_log_index <= nd.snap.index) {
            if (m.prev_log_index == nd.snap.index &&
                m.prev_log_term == nd.snap.term) {
                // Prefix already compacted into our snapshot.
                std::vector<Entry> tail;
                i64 base = m.prev_log_index + 1;
                for (size_t k = 0; k < m.entries.size(); ++k) {
                    i64 idx = base + static_cast<i64>(k);
                    if (idx > nd.snap.index) tail.push_back(m.entries[k]);
                }
                if (!appendTail(nd, nd.snap.index + 1, tail)) {
                    replyAE(m, false, 0, lastLogIndex(nd));
                    return;
                }
                finishAE(nd, m);
                return;
            }
            replyAE(m, false, nd.snap.term, nd.snap.index);
            return;
        }
        i64 pli = m.prev_log_index;
        i64 li = lastLogIndex(nd);
        if (pli > li) {
            replyAE(m, false, 0, li);
            return;
        }
        if (termAt(nd, pli) != m.prev_log_term) {
            i64 ct = termAt(nd, pli);
            replyAE(m, false, ct, firstIndexOfTerm(nd, ct));
            return;
        }
        if (!appendTail(nd, pli + 1, m.entries)) {
            replyAE(m, false, 0, lastLogIndex(nd));
            return;
        }
        finishAE(nd, m);
    }

    // Append entries starting at absolute index `start` (> snap.index),
    // truncating any conflicting suffix first.
    bool appendTail(Node& nd, i64 start, const std::vector<Entry>& tail) {
        i64 base = nd.snap.index + 1;
        size_t pos = static_cast<size_t>(start - base);
        if (pos > nd.log.size()) return false;
        for (size_t k = 0; k < tail.size(); ++k) {
            size_t lp = pos + k;
            if (lp < nd.log.size() && nd.log[lp].term != tail[k].term) {
                nd.log.erase(nd.log.begin() + static_cast<long>(lp),
                             nd.log.end());
                break;
            }
        }
        for (size_t k = 0; k < tail.size(); ++k) {
            size_t lp = pos + k;
            if (lp < nd.log.size()) continue;  // identical suffix retained
            nd.log.push_back(tail[k]);
        }
        return true;
    }

    void finishAE(Node& nd, const Msg& m) {
        i64 newLast =
            m.prev_log_index + static_cast<i64>(m.entries.size());
        if (m.leader_commit > nd.commit_index) {
            nd.commit_index = std::min(m.leader_commit, newLast);
            nd.durable_commit =
                std::max(nd.durable_commit, nd.commit_index);
            advanceApplied(nd);
        }
        replyAE(m, true, 0, newLast);
    }

    void replyAE(const Msg& m, bool ok, i64 conflictTerm,
                 i64 conflictIndex) {
        Msg r;
        r.from = m.to;
        r.to = m.from;
        r.type = 3;
        r.term = nodes_[m.to].current_term;
        r.success = ok;
        r.conflict_term = conflictTerm;
        r.conflict_index = conflictIndex;
        send(r);
    }

    // --- snapshots -----------------------------------------------------------
    void handleInstallSnapshot(const Msg& m) {
        Node& nd = nodes_[m.to];
        if (m.term < nd.current_term) {
            replySnap(m, false);
            return;
        }
        stepDownHigherTerm(nd, m.term);
        nd.role = 0;
        if (m.snap_index <= nd.snap.index) {
            replySnap(m, false);  // stale snapshot, reject
            return;
        }
        // Atomic install: replace snapshot, state machine and retained log.
        nd.snap.index = m.snap_index;
        nd.snap.term = m.snap_term;
        nd.snap.kv = m.snap_kv;
        nd.live_kv = m.snap_kv;
        nd.log.clear();  // suffix re-replicated via AppendEntries probes
        if (nd.commit_index < m.snap_index) nd.commit_index = m.snap_index;
        if (nd.last_applied < m.snap_index) nd.last_applied = m.snap_index;
        nd.durable_commit = std::max(nd.durable_commit, m.snap_index);
        replySnap(m, true);
    }

    void replySnap(const Msg& m, bool ok) {
        Msg r;
        r.from = m.to;
        r.to = m.from;
        r.type = 5;
        r.term = nodes_[m.to].current_term;
        r.success = ok;
        r.snap_index = m.snap_index;
        send(r);
    }

    void handleInstallSnapshotReply(const Msg& m) {
        // The leader is the receiver of this reply; m.from is the follower.
        Node& ld = nodes_[m.to];
        if (!ld.alive || ld.role != 2) return;
        if (m.term > ld.current_term) {
            stepDownHigherTerm(ld, m.term);
            return;
        }
        if (m.term != ld.current_term) return;
        size_t j = static_cast<size_t>(m.from);
        if (m.success) {
            if (m.snap_index > ld.match_index[j]) {
                ld.match_index[j] = m.snap_index;
                ld.next_index[j] = m.snap_index + 1;
            }
            advanceLeaderCommit(ld, m.to);
        }
        // On rejection the next AppendEntries probe locates the right index.
    }

    bool doInit(int n) {
        if (n < 3 || n > 9 || initialized()) return false;
        n_ = n;
        nodes_.resize(static_cast<size_t>(n));
        partition_.assign(
            static_cast<size_t>(n),
            std::vector<bool>(static_cast<size_t>(n), true));
        hold_.assign(
            static_cast<size_t>(n),
            std::vector<bool>(static_cast<size_t>(n), false));
        for (int i = 0; i < n; ++i) {
            nodes_[i].next_index.assign(static_cast<size_t>(n), 1);
            nodes_[i].match_index.assign(static_cast<size_t>(n), 0);
        }
        return true;
    }

    void doCrash(int id) {
        Node& nd = nodes_[id];
        if (!nd.alive) return;
        // Durable state (term, vote, log, snapshot, durable_commit) survives.
        nd.alive = false;
        nd.role = 0;
        nd.commit_index = 0;
        nd.last_applied = 0;
        nd.next_index.clear();
        nd.match_index.clear();
        nd.votes.clear();
        nd.live_kv.clear();
    }

    void doRecover(int id) {
        Node& nd = nodes_[id];
        if (nd.alive) return;
        nd.alive = true;
        nd.role = 0;
        nd.next_index.assign(static_cast<size_t>(n_), 1);
        nd.match_index.assign(static_cast<size_t>(n_), 0);
        // Durable state resumes at the snapshot, then every durable log entry
        // that was already known committed is re-applied so the in-memory
        // state machine is rebuilt exactly (committed data never disappears).
        nd.commit_index = std::max(nd.snap.index, nd.durable_commit);
        if (nd.commit_index > lastLogIndex(nd))
            nd.commit_index = lastLogIndex(nd);
        nd.last_applied = nd.snap.index;
        nd.live_kv = nd.snap.kv;
        advanceApplied(nd);
    }

    // Build a snapshot at applied position `index`; truncate log 1..index.
    bool doSnapshot(int id, i64 index) {
        Node& nd = nodes_[id];
        if (!nd.alive) return false;
        if (!(index > nd.snap.index && index <= nd.last_applied)) return false;
        std::map<std::string, i64> state = nd.snap.kv;
        i64 base = nd.snap.index + 1;
        for (i64 i = base; i <= index; ++i) {
            const Entry& e = nd.log[static_cast<size_t>(i - base)];
            if (e.op == 0)
                state[e.key] = e.val;
            else
                state[e.key] += e.val;
        }
        i64 term = termAt(nd, index);
        nd.snap.kv = std::move(state);
        nd.snap.index = index;
        nd.snap.term = term;
        size_t cut = static_cast<size_t>(index - base + 1);
        nd.log.erase(nd.log.begin(),
                     nd.log.begin() + static_cast<long>(cut));
        return true;
    }

    // --- deterministic per-tick processing ----------------------------------
    void step() {
        // 1. Deliver every queued message in FIFO order (one hop).
        std::deque<Msg> q;
        q.swap(pending_);
        while (!q.empty()) {
            Msg m = q.front();
            q.pop_front();
            if (!canDeliver(m)) {
                if (hold_[m.from][m.to]) held_.push_back(m);
                continue;  // partition drop or held
            }
            ++rpc_count_;
            switch (m.type) {
                case 0: handleRequestVote(m); break;
                case 1: handleRequestVoteReply(m); break;
                case 2: handleAppendEntries(m); break;
                case 3: handleAppendEntriesReply(m); break;
                case 4: handleInstallSnapshot(m); break;
                case 5: handleInstallSnapshotReply(m); break;
            }
        }
        // 2. Every alive leader broadcasts one AE / InstallSnapshot round.
        for (int i = 0; i < n_; ++i)
            if (nodes_[i].alive && nodes_[i].role == 2) leaderSendRound(i);
    }

    void releaseHold(int from, int to) {
        std::deque<Msg> rest;
        while (!held_.empty()) {
            Msg m = held_.front();
            held_.pop_front();
            if (m.from == from && m.to == to) {
                if (partition_[from][to] && nodes_[from].alive &&
                    nodes_[to].alive)
                    pending_.push_back(m);
            } else {
                rest.push_back(m);
            }
        }
        held_.swap(rest);
    }

    // --- safety invariants ---------------------------------------------------
    bool checkElectionSafety() const {
        std::map<i64, int> leaderForTerm;
        for (const Node& nd : nodes_) {
            if (nd.alive && nd.role == 2) {
                if (leaderForTerm.count(nd.current_term)) return false;
                leaderForTerm[nd.current_term] = 1;
            }
        }
        return true;
    }

    bool checkLogMatching() const {
        for (int a = 0; a < n_; ++a) {
            for (int b = a + 1; b < n_; ++b) {
                const Node& x = nodes_[a];
                const Node& y = nodes_[b];
                i64 lo = std::max(firstLogIndex(x), firstLogIndex(y));
                i64 hi = std::min(lastLogIndex(x), lastLogIndex(y));
                for (i64 i = lo; i <= hi; ++i)
                    if (termAt(x, i) != termAt(y, i)) return false;
                if (x.snap.index >= firstLogIndex(y) &&
                    x.snap.index <= lastLogIndex(y) &&
                    termAt(y, x.snap.index) != x.snap.term)
                    return false;
                if (y.snap.index >= firstLogIndex(x) &&
                    y.snap.index <= lastLogIndex(x) &&
                    termAt(x, y.snap.index) != y.snap.term)
                    return false;
            }
        }
        return true;
    }

    bool checkStateMachineSafety() const {
        for (int a = 0; a < n_; ++a) {
            for (int b = a + 1; b < n_; ++b) {
                const Node& x = nodes_[a];
                const Node& y = nodes_[b];
                i64 lo = std::max(firstLogIndex(x), firstLogIndex(y));
                i64 hi = std::min(x.last_applied, y.last_applied);
                for (i64 i = std::max<i64>(1, lo); i <= hi; ++i)
                    if (termAt(x, i) != termAt(y, i)) return false;
                if (x.last_applied > 0 && y.last_applied > 0 &&
                    x.last_applied == y.last_applied &&
                    kvHash(x.live_kv) != kvHash(y.live_kv))
                    return false;
            }
        }
        return true;
    }

    bool checkCommittedMonotonic() const {
        // Everything once known committed must remain in log or snapshot.
        for (const Node& nd : nodes_) {
            i64 hwm = std::max(nd.durable_commit, nd.commit_index);
            if (hwm > nd.snap.index && hwm > lastLogIndex(nd)) return false;
        }
        return true;
    }

    static u64 kvHash(const std::map<std::string, i64>& kv) {
        u64 h = 1469598103934665603ULL;  // FNV-1a 64
        for (const auto& kvp : kv) {
            for (unsigned char c : kvp.first) {
                h ^= c;
                h *= 1099511628211ULL;
            }
            h ^= 0x1f;
            h *= 1099511628211ULL;
            i64 v = kvp.second;
            for (int k = 0; k < 8; ++k) {
                h ^= static_cast<unsigned char>((v >> (8 * k)) & 0xff);
                h *= 1099511628211ULL;
            }
            h ^= 0x7e;
            h *= 1099511628211ULL;
        }
        return h;
    }
};

// ---------------------------------------------------------------------------
// Script front-end
// ---------------------------------------------------------------------------

static int failInvalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

static bool parseInt(const std::string& s, i64& out) {
    if (s.empty()) return false;
    size_t i = 0;
    bool neg = false;
    if (s[0] == '-' || s[0] == '+') {
        neg = (s[0] == '-');
        i = 1;
        if (s.size() == 1) return false;
    }
    i64 v = 0;
    for (; i < s.size(); ++i) {
        if (s[i] < '0' || s[i] > '9') return false;
        v = v * 10 + (s[i] - '0');
    }
    out = neg ? -v : v;
    return true;
}

static std::string jsonEscape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 2);
    for (char c : s) {
        if (c == '"' || c == '\\') {
            out.push_back('\\');
            out.push_back(c);
        } else if (c == '\n') {
            out += "\\n";
        } else {
            out.push_back(c);
        }
    }
    return out;
}

// PARTITION g1 | g2 ... : groups cover every node exactly once, >=2 groups.
static bool parsePartition(const std::vector<std::string>& toks, int n,
                           std::vector<std::vector<bool>>& reach) {
    std::vector<int> seen(static_cast<size_t>(n), 0);
    std::vector<std::vector<int>> groups;
    std::vector<int> cur;
    size_t p = 1;
    while (p < toks.size()) {
        if (toks[p] == "|") {
            if (cur.empty()) return false;
            groups.push_back(cur);
            cur.clear();
            ++p;
            continue;
        }
        std::stringstream cs(toks[p]);
        std::string idtok;
        bool any = false;
        while (std::getline(cs, idtok, ',')) {
            if (idtok.empty()) return false;
            i64 v;
            if (!parseInt(idtok, v) || v < 0 || v >= n) return false;
            if (seen[static_cast<size_t>(v)]++) return false;
            cur.push_back(static_cast<int>(v));
            any = true;
        }
        if (!any) return false;
        ++p;
    }
    if (cur.empty()) return false;
    groups.push_back(cur);
    if (groups.size() < 2) return false;
    for (int i = 0; i < n; ++i)
        if (!seen[static_cast<size_t>(i)]) return false;
    reach.assign(
        static_cast<size_t>(n),
        std::vector<bool>(static_cast<size_t>(n), false));
    for (const auto& g : groups)
        for (int a : g)
            for (int b : g)
                reach[static_cast<size_t>(a)][static_cast<size_t>(b)] = true;
    return true;
}

static void printState(Engine& e) {
    std::ostringstream os;
    os << "{\"op\":\"state\",\"rpc_count\":" << e.rpc_count_
       << ",\"nodes\":[";
    for (int i = 0; i < e.n_; ++i) {
        const Node& nd = e.nodes_[static_cast<size_t>(i)];
        const char* role = nd.role == 2 ? "LEADER"
                                        : nd.role == 1 ? "CANDIDATE"
                                                       : "FOLLOWER";
        if (i) os << ',';
        os << "{\"id\":" << i
           << ",\"alive\":" << (nd.alive ? "true" : "false")
           << ",\"role\":\"" << role << "\""
           << ",\"term\":" << nd.current_term
           << ",\"voted_for\":" << nd.voted_for
           << ",\"commit_index\":" << nd.commit_index
           << ",\"last_applied\":" << nd.last_applied
           << ",\"snap_index\":" << nd.snap.index
           << ",\"snap_term\":" << nd.snap.term
           << ",\"last_log_index\":" << Engine::lastLogIndex(nd)
           << ",\"last_log_term\":" << e.lastLogTerm(nd)
           << ",\"kv_hash\":" << Engine::kvHash(nd.live_kv) << "}";
    }
    os << "],\"invariants\":{\"election_safety\":"
       << (e.checkElectionSafety() ? "true" : "false")
       << ",\"log_matching\":" << (e.checkLogMatching() ? "true" : "false")
       << ",\"state_machine_safety\":"
       << (e.checkStateMachineSafety() ? "true" : "false")
       << ",\"committed_monotonic\":"
       << (e.checkCommittedMonotonic() ? "true" : "false") << "}}";
    std::cout << os.str() << '\n';
}

static int runScript(const std::string& path) {
    std::ifstream in(path);
    if (!in) return failInvalid();
    Engine e;
    std::string line;
    bool any = false;
    while (std::getline(in, line)) {
        size_t hp = line.find('#');
        if (hp != std::string::npos) line.resize(hp);
        std::istringstream iss(line);
        std::vector<std::string> t;
        std::string tok;
        while (iss >> tok) t.push_back(tok);
        if (t.empty()) continue;
        any = true;
        const std::string& c = t[0];

        if (c == "INIT") {
            if (t.size() != 2) return failInvalid();
            i64 n;
            if (!parseInt(t[1], n) || !e.doInit(static_cast<int>(n)))
                return failInvalid();
        } else if (!e.initialized()) {
            return failInvalid();
        } else if (c == "START_ELECTION") {
            if (t.size() != 2) return failInvalid();
            i64 id;
            if (!parseInt(t[1], id) || id < 0 || id >= e.n_)
                return failInvalid();
            e.startElection(static_cast<int>(id));
        } else if (c == "PROPOSE") {
            if (t.size() != 5) return failInvalid();
            i64 id, val;
            if (!parseInt(t[1], id) || id < 0 || id >= e.n_)
                return failInvalid();
            if (t[3] != "SET" && t[3] != "ADD") return failInvalid();
            if (!parseInt(t[4], val)) return failInvalid();
            Node& nd = e.nodes_[static_cast<size_t>(id)];
            bool ok = nd.alive && nd.role == 2;
            i64 outIdx = 0;
            if (ok) {
                Entry en;
                en.term = nd.current_term;
                en.key = t[2];
                en.op = (t[3] == "SET") ? 0 : 1;
                en.val = val;
                nd.log.push_back(en);
                i64 li = Engine::lastLogIndex(nd);
                nd.match_index[static_cast<size_t>(id)] = li;
                nd.next_index[static_cast<size_t>(id)] = li + 1;
                outIdx = li;
                e.leaderSendRound(id);
            }
            std::cout << "{\"op\":\"propose\",\"accepted\":"
                      << (ok ? "true" : "false") << ",\"node\":" << id
                      << ",\"term\":" << nd.current_term
                      << ",\"index\":" << outIdx << "}\n";
        } else if (c == "STEP") {
            if (t.size() != 2) return failInvalid();
            i64 ticks;
            if (!parseInt(t[1], ticks) || ticks < 1 || ticks > 10000)
                return failInvalid();
            for (i64 k = 0; k < ticks; ++k) e.step();
        } else if (c == "PARTITION") {
            if (!parsePartition(t, e.n_, e.partition_)) return failInvalid();
        } else if (c == "HEAL") {
            if (t.size() != 1) return failInvalid();
            for (auto& row : e.partition_)
                std::fill(row.begin(), row.end(), true);
        } else if (c == "HOLD" || c == "RELEASE") {
            if (t.size() != 3) return failInvalid();
            i64 a, b;
            if (!parseInt(t[1], a) || !parseInt(t[2], b) || a < 0 ||
                a >= e.n_ || b < 0 || b >= e.n_)
                return failInvalid();
            if (c == "HOLD") {
                e.hold_[static_cast<size_t>(a)][static_cast<size_t>(b)] =
                    true;
            } else {
                e.hold_[static_cast<size_t>(a)][static_cast<size_t>(b)] =
                    false;
                e.releaseHold(static_cast<int>(a), static_cast<int>(b));
            }
        } else if (c == "CRASH") {
            if (t.size() != 2) return failInvalid();
            i64 id;
            if (!parseInt(t[1], id) || id < 0 || id >= e.n_)
                return failInvalid();
            e.doCrash(static_cast<int>(id));
        } else if (c == "RECOVER") {
            if (t.size() != 2) return failInvalid();
            i64 id;
            if (!parseInt(t[1], id) || id < 0 || id >= e.n_)
                return failInvalid();
            e.doRecover(static_cast<int>(id));
        } else if (c == "SNAPSHOT") {
            if (t.size() != 3) return failInvalid();
            i64 id, idx;
            if (!parseInt(t[1], id) || !parseInt(t[2], idx) || id < 0 ||
                id >= e.n_)
                return failInvalid();
            Node& nd = e.nodes_[static_cast<size_t>(id)];
            bool ok = e.doSnapshot(static_cast<int>(id), idx);
            std::cout << "{\"op\":\"snapshot\",\"ok\":"
                      << (ok ? "true" : "false") << ",\"node\":" << id
                      << ",\"last_index\":" << (ok ? nd.snap.index : 0)
                      << ",\"last_term\":" << (ok ? nd.snap.term : 0)
                      << ",\"log_len\":" << (ok ? nd.log.size() : 0)
                      << "}\n";
        } else if (c == "GET") {
            if (t.size() != 3) return failInvalid();
            i64 id;
            if (!parseInt(t[1], id) || id < 0 || id >= e.n_)
                return failInvalid();
            const Node& nd = e.nodes_[static_cast<size_t>(id)];
            auto it = nd.live_kv.find(t[2]);
            std::cout << "{\"op\":\"get\",\"node\":" << id << ",\"key\":\""
                      << jsonEscape(t[2]) << "\",\"found\":"
                      << (it != nd.live_kv.end() ? "true" : "false")
                      << ",\"value\":"
                      << (it != nd.live_kv.end() ? it->second : 0)
                      << "}\n";
        } else if (c == "STATE") {
            if (t.size() != 1) return failInvalid();
            printState(e);
        } else {
            return failInvalid();
        }
    }
    if (!any || !e.initialized()) return failInvalid();
    return 0;
}

// ---------------------------------------------------------------------------
// Built-in stress benchmark
// ---------------------------------------------------------------------------

#if defined(__APPLE__)
#include <mach/mach.h>
static double peakRssMiB() {
    mach_task_basic_info info;
    mach_msg_type_number_t cnt = MACH_TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO,
                  reinterpret_cast<task_info_t>(&info), &cnt) != KERN_SUCCESS)
        return 0.0;
    return static_cast<double>(info.resident_size_max) /
           (1024.0 * 1024.0);
}
#else
#include <sys/resource.h>
static double peakRssMiB() {
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    return static_cast<double>(ru.ru_maxrss) / 1024.0;  // Linux reports KiB
}
#endif

static double nowSec() {
    static const auto t0 = std::chrono::steady_clock::now();
    return std::chrono::duration<double>(
               std::chrono::steady_clock::now() - t0)
        .count();
}

static int findLeader(const Engine& e) {
    for (int i = 0; i < e.n_; ++i)
        if (e.nodes_[static_cast<size_t>(i)].alive &&
            e.nodes_[static_cast<size_t>(i)].role == 2)
            return i;
    return -1;
}

static void healAll(Engine& e) {
    for (auto& row : e.partition_)
        std::fill(row.begin(), row.end(), true);
}

static int runBench() {
    Engine e;
    e.doInit(5);
    const int N = 5;
    e.startElection(0);
    for (int k = 0; k < 4; ++k) e.step();

    const i64 kTotal = 5000;
    i64 proposed = 0;
    int autoSnap = 0;
    double t0 = nowSec();

    // A leader can only commit while it can reach a majority (incl. itself).
    auto leaderHasQuorum = [&](int ld) {
        int reachable = 1;
        for (int j = 0; j < N; ++j)
            if (j != ld && e.nodes_[static_cast<size_t>(j)].alive &&
                e.partition_[static_cast<size_t>(ld)][static_cast<size_t>(j)])
                ++reachable;
        return reachable > N / 2;
    };

    auto leaderAppend = [&](i64 cnt) {
        i64 done = 0;
        int idle = 0;
        while (done < cnt && idle < 64) {
            int ld = findLeader(e);
            if (ld < 0 || !leaderHasQuorum(ld)) {
                e.step();  // wait out an election or a partition window
                ++idle;
                continue;
            }
            idle = 0;
            Node& nd = e.nodes_[static_cast<size_t>(ld)];
            Entry en;
            en.term = nd.current_term;
            en.key = "k" + std::to_string(proposed % 64);
            en.op = (proposed & 1) ? 1 : 0;
            en.val = static_cast<i64>(proposed % 7) - 3;
            nd.log.push_back(en);
            i64 li = Engine::lastLogIndex(nd);
            nd.match_index[static_cast<size_t>(ld)] = li;
            nd.next_index[static_cast<size_t>(ld)] = li + 1;
            ++proposed;
            ++done;
            e.leaderSendRound(ld);
            if ((proposed % 25) == 0) e.step();
            if (proposed >= 700LL * (autoSnap + 1)) {
                ++autoSnap;
                if (nd.last_applied > nd.snap.index)
                    e.doSnapshot(ld, nd.last_applied);
            }
        }
        e.step();
        e.step();
    };

    // Reachability matrix with a single isolated node.
    auto isolate = [&](int vic) {
        std::vector<std::vector<bool>> reach(
            static_cast<size_t>(N),
            std::vector<bool>(static_cast<size_t>(N), false));
        for (int a = 0; a < N; ++a)
            for (int b = 0; b < N; ++b)
                reach[static_cast<size_t>(a)][static_cast<size_t>(b)] =
                    ((a == vic) == (b == vic));
        e.partition_ = reach;
    };

    int ev = 0;
    const i64 perEvent = kTotal / 30;
    while (ev < 30 && proposed < kTotal) {
        int ld0 = findLeader(e);
        if (ld0 < 0) ld0 = 0;
        switch (ev % 8) {
            case 0: {  // isolate leader, majority re-elects, heal, then write
                isolate(ld0);
                e.step();
                int cand = (ld0 + 1) % N;
                e.startElection(cand);
                for (int k = 0; k < 3; ++k) e.step();
                healAll(e);
                for (int k = 0; k < 6; ++k) e.step();
                leaderAppend(perEvent);
                break;
            }
            case 1: {  // isolate a follower; majority keeps serving
                isolate((ld0 + 1) % N);
                leaderAppend(perEvent);
                healAll(e);
                for (int k = 0; k < 4; ++k) e.step();
                break;
            }
            case 2: {  // 2|3 split with old leader in minority
                int a = (ld0 + 1) % N;
                std::vector<std::vector<bool>> reach(
                    static_cast<size_t>(N),
                    std::vector<bool>(static_cast<size_t>(N), false));
                auto minority = [&](int x) { return x == ld0 || x == a; };
                for (int x = 0; x < N; ++x)
                    for (int y = 0; y < N; ++y)
                        reach[static_cast<size_t>(x)]
                             [static_cast<size_t>(y)] =
                                 (minority(x) == minority(y));
                e.partition_ = reach;
                e.step();
                int cand = (ld0 + 2) % N;
                e.startElection(cand);
                for (int k = 0; k < 3; ++k) e.step();
                leaderAppend(perEvent / 2);
                healAll(e);
                for (int k = 0; k < 6; ++k) e.step();
                leaderAppend(perEvent / 2);
                break;
            }
            case 3: {  // crash follower, recover via snapshot catch-up
                int vic = (ld0 + 1) % N;
                e.doCrash(vic);
                leaderAppend(perEvent);
                e.doRecover(vic);
                for (int k = 0; k < 10; ++k) e.step();
                break;
            }
            case 4: {  // crash leader, elect replacement, revive old one
                e.doCrash(ld0);
                e.step();
                int cand = (ld0 + 1) % N;
                e.startElection(cand);
                for (int k = 0; k < 4; ++k) e.step();
                leaderAppend(perEvent / 2);
                e.doRecover(ld0);
                for (int k = 0; k < 10; ++k) e.step();
                leaderAppend(perEvent / 2);
                break;
            }
            case 5: {  // hold then release: delayed / reordered messages
                int vic = (ld0 + 2) % N;
                e.hold_[static_cast<size_t>(ld0)]
                       [static_cast<size_t>(vic)] = true;
                leaderAppend(perEvent / 2);
                e.hold_[static_cast<size_t>(ld0)]
                       [static_cast<size_t>(vic)] = false;
                e.releaseHold(ld0, vic);
                for (int k = 0; k < 6; ++k) e.step();
                leaderAppend(perEvent / 2);
                break;
            }
            case 6: {  // repeated follower restarts
                int vic = (ld0 + 1) % N;
                for (int r = 0; r < 3; ++r) {
                    e.doCrash(vic);
                    e.step();
                    e.doRecover(vic);
                    e.step();
                }
                leaderAppend(perEvent);
                for (int k = 0; k < 8; ++k) e.step();
                break;
            }
            case 7: {  // steady writes + leader-side compaction
                leaderAppend(perEvent);
                int ld = findLeader(e);
                if (ld >= 0) {
                    Node& nd = e.nodes_[static_cast<size_t>(ld)];
                    if (nd.last_applied > nd.snap.index)
                        e.doSnapshot(ld, nd.last_applied);
                }
                break;
            }
        }
        ++ev;
    }

    while (proposed < kTotal)
        leaderAppend(std::min<i64>(200, kTotal - proposed));

    healAll(e);
    for (int i = 0; i < N; ++i)
        if (!e.nodes_[static_cast<size_t>(i)].alive) e.doRecover(i);
    for (int k = 0; k < 40; ++k) e.step();

    double secs = nowSec() - t0;

    bool inv = e.checkElectionSafety() && e.checkLogMatching() &&
               e.checkStateMachineSafety() && e.checkCommittedMonotonic();
    int ld = findLeader(e);
    u64 h = ld >= 0 ? Engine::kvHash(
                          e.nodes_[static_cast<size_t>(ld)].live_kv)
                    : 0;
    bool converged = (ld >= 0);
    i64 targetApplied =
        ld >= 0 ? e.nodes_[static_cast<size_t>(ld)].last_applied : 0;
    for (int i = 0; i < N; ++i) {
        const Node& nd = e.nodes_[static_cast<size_t>(i)];
        if (!nd.alive || Engine::kvHash(nd.live_kv) != h ||
            nd.last_applied != targetApplied)
            converged = false;
    }
    double rss = peakRssMiB();
    bool ok = inv && converged && proposed == kTotal;

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"proposed\":" << proposed
              << ",\"committed\":"
              << (ld >= 0
                      ? e.nodes_[static_cast<size_t>(ld)].commit_index
                      : 0)
              << ",\"rpc_count\":" << e.rpc_count_
              << ",\"seconds\":" << secs
              << ",\"peak_rss_mib\":" << rss
              << ",\"invariants\":{\"election_safety\":"
              << (e.checkElectionSafety() ? "true" : "false")
              << ",\"log_matching\":"
              << (e.checkLogMatching() ? "true" : "false")
              << ",\"state_machine_safety\":"
              << (e.checkStateMachineSafety() ? "true" : "false")
              << ",\"committed_monotonic\":"
              << (e.checkCommittedMonotonic() ? "true" : "false")
              << "}}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "run" && argc == 3) return runScript(argv[2]);
    if (cmd == "bench" && argc == 2) return runBench();
    return 2;
}

