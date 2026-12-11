#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <utility>
#include <vector>

namespace {

uint64_t fnv1a64(const std::string& s) {
    uint64_t h = 14695981039346656037ULL;
    for (unsigned char c : s) {
        h ^= static_cast<uint64_t>(c);
        h *= 1099511628211ULL;
    }
    return h;
}

std::string hex64(uint64_t v) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx", static_cast<unsigned long long>(v));
    return std::string(buf);
}

size_t getPeakRssBytes() {
    struct rusage ru {};
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#ifdef __APPLE__
    return static_cast<size_t>(ru.ru_maxrss);
#else
    return static_cast<size_t>(ru.ru_maxrss) * 1024ULL;
#endif
}

// Minimal strict JSON parser
struct JVal {
    enum Type { Null, Bool, Int, Str, Arr, Obj } type = Null;
    bool b = false;
    int64_t i = 0;
    std::string s;
    std::vector<JVal> arr;
    std::map<std::string, JVal> obj;

    bool has(const std::string& k) const { return type == Obj && obj.find(k) != obj.end(); }
    const JVal* get(const std::string& k) const {
        if (type != Obj) return nullptr;
        auto it = obj.find(k);
        return it == obj.end() ? nullptr : &it->second;
    }
};

struct JParser {
    const std::string& src;
    size_t pos = 0;
    bool ok = true;

    void skipWs() {
        while (pos < src.size() && (src[pos] == ' ' || src[pos] == '\t' || src[pos] == '\r' || src[pos] == '\n'))
            ++pos;
    }

    JVal parseValue() {
        skipWs();
        if (pos >= src.size()) { ok = false; return {}; }
        char c = src[pos];
        if (c == '{') return parseObj();
        if (c == '[') return parseArr();
        if (c == '"') return parseStr();
        if (c == 't' && src.compare(pos, 4, "true") == 0) { pos += 4; JVal v; v.type = JVal::Bool; v.b = true; return v; }
        if (c == 'f' && src.compare(pos, 5, "false") == 0) { pos += 5; JVal v; v.type = JVal::Bool; v.b = false; return v; }
        if (c == 'n' && src.compare(pos, 4, "null") == 0) { pos += 4; return {}; }
        if (c == '-' || (c >= '0' && c <= '9')) return parseInt();
        ok = false;
        return {};
    }

    JVal parseStr() {
        JVal v; v.type = JVal::Str;
        if (pos >= src.size() || src[pos] != '"') { ok = false; return v; }
        ++pos;
        while (pos < src.size()) {
            char c = src[pos++];
            if (c == '"') return v;
            if (static_cast<unsigned char>(c) < 0x20) { ok = false; return v; }
            if (c == '\\') {
                if (pos >= src.size()) { ok = false; return v; }
                char e = src[pos++];
                switch (e) {
                    case '"': v.s.push_back('"'); break;
                    case '\\': v.s.push_back('\\'); break;
                    case '/': v.s.push_back('/'); break;
                    case 'b': v.s.push_back('\b'); break;
                    case 'f': v.s.push_back('\f'); break;
                    case 'n': v.s.push_back('\n'); break;
                    case 'r': v.s.push_back('\r'); break;
                    case 't': v.s.push_back('\t'); break;
                    default: ok = false; return v;
                }
            } else {
                v.s.push_back(c);
            }
        }
        ok = false;
        return v;
    }

    JVal parseInt() {
        JVal v; v.type = JVal::Int;
        bool neg = false;
        if (src[pos] == '-') { neg = true; ++pos; }
        if (pos >= src.size() || src[pos] < '0' || src[pos] > '9') { ok = false; return v; }
        if (src[pos] == '0' && pos + 1 < src.size() && src[pos + 1] >= '0' && src[pos + 1] <= '9') { ok = false; return v; }
        int64_t val = 0;
        while (pos < src.size() && src[pos] >= '0' && src[pos] <= '9') {
            int d = src[pos++] - '0';
            if (val > (INT64_MAX - d) / 10) { ok = false; return v; }
            val = val * 10 + d;
        }
        if (pos < src.size() && (src[pos] == '.' || src[pos] == 'e' || src[pos] == 'E')) { ok = false; return v; }
        v.i = neg ? -val : val;
        return v;
    }

    JVal parseArr() {
        JVal v; v.type = JVal::Arr;
        ++pos;
        skipWs();
        if (pos < src.size() && src[pos] == ']') { ++pos; return v; }
        while (ok) {
            v.arr.push_back(parseValue());
            skipWs();
            if (pos >= src.size()) { ok = false; return v; }
            if (src[pos] == ']') { ++pos; return v; }
            if (src[pos] != ',') { ok = false; return v; }
            ++pos;
        }
        return v;
    }

    JVal parseObj() {
        JVal v; v.type = JVal::Obj;
        ++pos;
        skipWs();
        if (pos < src.size() && src[pos] == '}') { ++pos; return v; }
        while (ok) {
            skipWs();
            JVal k = parseStr();
            if (!ok) return v;
            skipWs();
            if (pos >= src.size() || src[pos] != ':') { ok = false; return v; }
            ++pos;
            JVal val = parseValue();
            if (!ok) return v;
            v.obj[k.s] = std::move(val);
            skipWs();
            if (pos >= src.size()) { ok = false; return v; }
            if (src[pos] == '}') { ++pos; return v; }
            if (src[pos] != ',') { ok = false; return v; }
            ++pos;
        }
        return v;
    }
};

bool parseJsonLine(const std::string& line, JVal& out) {
    JParser p{line, 0, true};
    out = p.parseValue();
    p.skipWs();
    return p.ok && p.pos == line.size() && out.type == JVal::Obj;
}

struct LogEntry {
    int64_t index = 0;
    int64_t term = 0;
    std::string cmd;
};

enum class Role { Follower, Candidate, Leader };

const char* roleName(Role r) {
    switch (r) {
        case Role::Follower: return "follower";
        case Role::Candidate: return "candidate";
        case Role::Leader: return "leader";
    }
    return "follower";
}

enum class MsgType {
    RequestVoteReq,
    RequestVoteResp,
    AppendEntriesReq,
    AppendEntriesResp,
    InstallSnapshotReq,
    InstallSnapshotResp
};

struct Message {
    MsgType type = MsgType::RequestVoteReq;
    int from = -1;
    int to = -1;
    int64_t term = 0;
    // RequestVote
    int64_t last_log_index = 0;
    int64_t last_log_term = 0;
    bool vote_granted = false;
    // AppendEntries
    int64_t prev_log_index = 0;
    int64_t prev_log_term = 0;
    std::vector<LogEntry> entries;
    int64_t leader_commit = 0;
    bool success = false;
    int64_t match_index = 0;
    // InstallSnapshot
    int64_t last_included_index = 0;
    int64_t last_included_term = 0;
    std::map<std::string, std::string> snapshot_kv;
};

struct Node {
    int id = 0;
    bool alive = true;
    Role role = Role::Follower;

    // Persistent state
    int64_t current_term = 0;
    int voted_for = -1;
    int64_t snapshot_index = 0;
    int64_t snapshot_term = 0;
    std::map<std::string, std::string> snapshot_kv;
    std::vector<LogEntry> log; // log[0] is sentinel {snapshot_index, snapshot_term, ""}

    // Volatile state
    int64_t commit_index = 0;
    int64_t last_applied = 0;
    std::map<std::string, std::string> kv;
    std::vector<int64_t> next_index;
    std::vector<int64_t> match_index;
    std::set<int> votes_granted;

    void init(int node_id) {
        id = node_id;
        alive = true;
        role = Role::Follower;
        current_term = 0;
        voted_for = -1;
        snapshot_index = 0;
        snapshot_term = 0;
        snapshot_kv.clear();
        log.clear();
        log.push_back(LogEntry{0, 0, ""});
        commit_index = 0;
        last_applied = 0;
        kv.clear();
        next_index.clear();
        match_index.clear();
        votes_granted.clear();
    }

    int64_t lastLogIndex() const {
        return log.back().index;
    }

    int64_t lastLogTerm() const {
        return log.back().term;
    }

    bool hasEntry(int64_t idx) const {
        return idx >= snapshot_index && idx <= lastLogIndex();
    }

    int64_t termAt(int64_t idx) const {
        if (idx < snapshot_index || idx > lastLogIndex()) return -1;
        return log[static_cast<size_t>(idx - snapshot_index)].term;
    }

    const std::string& cmdAt(int64_t idx) const {
        return log[static_cast<size_t>(idx - snapshot_index)].cmd;
    }

    std::string kvHash() const {
        std::string buf;
        for (const auto& kvp : kv) {
            buf += kvp.first;
            buf.push_back('=');
            buf += kvp.second;
            buf.push_back('\n');
        }
        return hex64(fnv1a64(buf));
    }
};

bool applyCommandToKv(const std::string& cmd, std::map<std::string, std::string>& kv) {
    if (cmd.empty()) return true;
    std::istringstream iss(cmd);
    std::string op;
    iss >> op;
    if (op == "PUT") {
        std::string k, v;
        if (!(iss >> k >> v)) return false;
        std::string extra;
        if (iss >> extra) return false;
        kv[k] = v;
        return true;
    }
    if (op == "DEL") {
        std::string k;
        if (!(iss >> k)) return false;
        std::string extra;
        if (iss >> extra) return false;
        kv.erase(k);
        return true;
    }
    return false;
}

bool validCommand(const std::string& cmd) {
    std::map<std::string, std::string> dummy;
    return !cmd.empty() && applyCommandToKv(cmd, dummy);
}

struct Cluster {
    int n = 0;
    std::vector<Node> nodes;
    std::vector<int> group_id;
    std::deque<Message> net;

    // Safety & metrics audit
    std::map<int64_t, std::set<int>> leaders_by_term;
    std::map<int64_t, std::pair<int64_t, std::string>> committed_log; // idx -> (term, cmd)
    std::map<int64_t, std::string> applied_log;                       // idx -> cmd
    bool election_safety = true;
    bool log_matching = true;
    bool leader_completeness = true;
    bool state_machine_safety = true;
    int64_t snapshots_taken = 0;
    int64_t restarts_done = 0;

    void init(int num_nodes) {
        n = num_nodes;
        nodes.assign(static_cast<size_t>(n), Node{});
        group_id.assign(static_cast<size_t>(n), 0);
        for (int i = 0; i < n; ++i) nodes[static_cast<size_t>(i)].init(i);
        net.clear();
        leaders_by_term.clear();
        committed_log.clear();
        applied_log.clear();
        election_safety = true;
        log_matching = true;
        leader_completeness = true;
        state_machine_safety = true;
        snapshots_taken = 0;
        restarts_done = 0;
    }

    int quorum() const { return n / 2 + 1; }

    bool canDeliver(int from, int to) const {
        if (from < 0 || from >= n || to < 0 || to >= n) return false;
        if (!nodes[static_cast<size_t>(from)].alive || !nodes[static_cast<size_t>(to)].alive) return false;
        return group_id[static_cast<size_t>(from)] == group_id[static_cast<size_t>(to)];
    }

    void recordCommittedFromNode(const Node& nd) {
        int64_t start = std::max<int64_t>(1, nd.snapshot_index + 1);
        int64_t end = std::min(nd.commit_index, nd.lastLogIndex());
        for (int64_t idx = start; idx <= end; ++idx) {
            auto entry = std::make_pair(nd.termAt(idx), nd.cmdAt(idx));
            auto it = committed_log.find(idx);
            if (it == committed_log.end()) {
                committed_log[idx] = entry;
            } else if (it->second != entry) {
                state_machine_safety = false;
            }
        }
    }

    void auditLogMatching() {
        for (int i = 0; i < n; ++i) {
            if (!nodes[static_cast<size_t>(i)].alive) continue;
            for (int j = i + 1; j < n; ++j) {
                if (!nodes[static_cast<size_t>(j)].alive) continue;
                const Node& a = nodes[static_cast<size_t>(i)];
                const Node& b = nodes[static_cast<size_t>(j)];
                int64_t lo = std::max(a.snapshot_index, b.snapshot_index) + 1;
                int64_t hi = std::min(a.lastLogIndex(), b.lastLogIndex());
                bool matched_higher = false;
                for (int64_t idx = hi; idx >= lo; --idx) {
                    if (a.termAt(idx) == b.termAt(idx)) {
                        if (a.cmdAt(idx) != b.cmdAt(idx)) {
                            log_matching = false;
                        }
                        matched_higher = true;
                    } else if (matched_higher) {
                        log_matching = false;
                    }
                }
            }
        }
    }

    void auditLeaderCompleteness(const Node& leader) {
        for (const auto& kvp : committed_log) {
            int64_t idx = kvp.first;
            if (leader.lastLogIndex() < idx) {
                leader_completeness = false;
                continue;
            }
            if (idx > leader.snapshot_index) {
                if (leader.termAt(idx) != kvp.second.first || leader.cmdAt(idx) != kvp.second.second) {
                    leader_completeness = false;
                }
            } else if (idx == leader.snapshot_index) {
                if (leader.snapshot_term != kvp.second.first) {
                    leader_completeness = false;
                }
            }
        }
    }

    void stepDown(Node& nd, int64_t new_term) {
        nd.current_term = new_term;
        nd.role = Role::Follower;
        // Persistent state: a higher term invalidates any vote cast in an older term.
        nd.voted_for = -1;
        nd.votes_granted.clear();
    }

    void becomeLeader(Node& nd) {
        nd.role = Role::Leader;
        nd.next_index.assign(static_cast<size_t>(n), nd.lastLogIndex() + 1);
        nd.match_index.assign(static_cast<size_t>(n), 0);
        nd.match_index[static_cast<size_t>(nd.id)] = nd.lastLogIndex();
        leaders_by_term[nd.current_term].insert(nd.id);
        if (leaders_by_term[nd.current_term].size() > 1) {
            election_safety = false;
        }
        auditLeaderCompleteness(nd);
    }

    void startElection(int node_id) {
        Node& nd = nodes[static_cast<size_t>(node_id)];
        if (!nd.alive) return;
        nd.current_term += 1;
        nd.role = Role::Candidate;
        nd.voted_for = nd.id;
        nd.votes_granted.clear();
        nd.votes_granted.insert(nd.id);

        for (int p = 0; p < n; ++p) {
            if (p == nd.id) continue;
            Message m;
            m.type = MsgType::RequestVoteReq;
            m.from = nd.id;
            m.to = p;
            m.term = nd.current_term;
            m.last_log_index = nd.lastLogIndex();
            m.last_log_term = nd.lastLogTerm();
            net.push_back(std::move(m));
        }
    }

    void propose(int node_id, const std::string& cmd) {
        Node& nd = nodes[static_cast<size_t>(node_id)];
        if (!nd.alive || nd.role != Role::Leader) return;
        int64_t next_idx = nd.lastLogIndex() + 1;
        nd.log.push_back(LogEntry{next_idx, nd.current_term, cmd});
        nd.match_index[static_cast<size_t>(nd.id)] = next_idx;
        nd.next_index[static_cast<size_t>(nd.id)] = next_idx + 1;
    }

    void sendSyncToPeer(const Node& nd, int peer) {
        int64_t ni = nd.next_index[static_cast<size_t>(peer)];
        if (ni <= nd.snapshot_index) {
            Message m;
            m.type = MsgType::InstallSnapshotReq;
            m.from = nd.id;
            m.to = peer;
            m.term = nd.current_term;
            m.last_included_index = nd.snapshot_index;
            m.last_included_term = nd.snapshot_term;
            m.snapshot_kv = nd.snapshot_kv;
            net.push_back(std::move(m));
        } else {
            Message m;
            m.type = MsgType::AppendEntriesReq;
            m.from = nd.id;
            m.to = peer;
            m.term = nd.current_term;
            m.prev_log_index = ni - 1;
            m.prev_log_term = nd.termAt(ni - 1);
            for (int64_t idx = ni; idx <= nd.lastLogIndex(); ++idx) {
                m.entries.push_back(nd.log[static_cast<size_t>(idx - nd.snapshot_index)]);
            }
            m.leader_commit = nd.commit_index;
            net.push_back(std::move(m));
        }
    }

    void replicate(int node_id) {
        Node& nd = nodes[static_cast<size_t>(node_id)];
        if (!nd.alive || nd.role != Role::Leader) return;
        for (int p = 0; p < n; ++p) {
            if (p == nd.id) continue;
            sendSyncToPeer(nd, p);
        }
    }

    void advanceLeaderCommit(Node& nd) {
        if (nd.role != Role::Leader) return;
        // Raft current-term rule: commit_index may only advance through an entry
        // whose term equals the leader's current term. Older-term entries get
        // committed indirectly once a current-term entry is committed.
        for (int64_t idx = nd.lastLogIndex(); idx > nd.commit_index; --idx) {
            if (idx <= nd.snapshot_index) break;
            if (nd.termAt(idx) != nd.current_term) continue;
            int cnt = 0;
            for (int p = 0; p < n; ++p) {
                if (nd.match_index[static_cast<size_t>(p)] >= idx) ++cnt;
            }
            if (cnt >= quorum()) {
                nd.commit_index = idx;
                recordCommittedFromNode(nd);
                break;
            }
        }
    }

    void handleRequestVoteReq(Node& nd, const Message& m) {
        if (m.term > nd.current_term) {
            stepDown(nd, m.term);
        }
        bool grant = false;
        if (m.term == nd.current_term) {
            bool can_vote = (nd.voted_for == -1 || nd.voted_for == m.from);
            int64_t my_term = nd.lastLogTerm();
            int64_t my_idx = nd.lastLogIndex();
            // Raft up-to-date rule: higher last term wins; on equal term the
            // longer (>=) log wins. A stale candidate must never get a vote.
            bool up_to_date = (m.last_log_term > my_term) ||
                              (m.last_log_term == my_term && m.last_log_index >= my_idx);
            if (can_vote && up_to_date) {
                // voted_for is persistent and must be recorded before granting.
                nd.voted_for = m.from;
                grant = true;
            }
        }
        Message resp;
        resp.type = MsgType::RequestVoteResp;
        resp.from = nd.id;
        resp.to = m.from;
        resp.term = nd.current_term;
        resp.vote_granted = grant;
        net.push_back(std::move(resp));
    }

    void handleRequestVoteResp(Node& nd, const Message& m) {
        if (m.term > nd.current_term) {
            stepDown(nd, m.term);
            return;
        }
        if (nd.role != Role::Candidate || m.term != nd.current_term) return;
        if (m.vote_granted) {
            nd.votes_granted.insert(m.from);
            if (static_cast<int>(nd.votes_granted.size()) >= quorum()) {
                becomeLeader(nd);
            }
        }
    }

    // Merge incoming entries into the local log. The log is truncated only at
    // the first existing entry whose term differs from the incoming one;
    // identical entries are left untouched, so delayed/duplicated historical
    // packets never erase later valid log.
    void mergeEntries(Node& nd, const std::vector<LogEntry>& entries, size_t begin_k) {
        for (size_t k = begin_k; k < entries.size(); ++k) {
            const LogEntry& e = entries[k];
            int64_t idx = e.index;
            if (idx <= nd.snapshot_index) continue; // covered by local snapshot
            if (idx <= nd.lastLogIndex()) {
                if (nd.termAt(idx) == e.term) {
                    // Same index+term => identical command (Log Matching); keep local.
                    continue;
                }
                // First genuine conflict at this index: drop it and everything after.
                nd.log.resize(static_cast<size_t>(idx - nd.snapshot_index));
            }
            nd.log.push_back(e);
        }
    }

    void handleAppendEntriesReq(Node& nd, const Message& m) {
        if (m.term < nd.current_term) {
            Message resp;
            resp.type = MsgType::AppendEntriesResp;
            resp.from = nd.id;
            resp.to = m.from;
            resp.term = nd.current_term;
            resp.success = false;
            resp.match_index = 0;
            net.push_back(std::move(resp));
            return;
        }
        if (m.term > nd.current_term) {
            stepDown(nd, m.term);
        } else if (nd.role == Role::Candidate) {
            nd.role = Role::Follower;
            nd.votes_granted.clear();
        }

        Message resp;
        resp.type = MsgType::AppendEntriesResp;
        resp.from = nd.id;
        resp.to = m.from;
        resp.term = nd.current_term;

        int64_t last_new_index = m.prev_log_index + static_cast<int64_t>(m.entries.size());

        // AppendEntries whose prev_log_index falls behind our local snapshot.
        if (m.prev_log_index < nd.snapshot_index) {
            // Entire request is already contained in the snapshot.
            if (last_new_index <= nd.snapshot_index) {
                if (m.leader_commit > nd.commit_index) {
                    nd.commit_index = std::max(nd.commit_index, nd.snapshot_index);
                    recordCommittedFromNode(nd);
                }
                resp.success = true;
                resp.match_index = nd.snapshot_index;
                net.push_back(std::move(resp));
                return;
            }
            size_t skip = static_cast<size_t>(nd.snapshot_index - m.prev_log_index);
            // entries[skip-1] is the entry at snapshot_index; its term must match.
            if (skip - 1 >= m.entries.size() || m.entries[skip - 1].term != nd.snapshot_term) {
                resp.success = false;
                resp.match_index = nd.snapshot_index;
                net.push_back(std::move(resp));
                return;
            }
            mergeEntries(nd, m.entries, skip);
            if (m.leader_commit > nd.commit_index) {
                nd.commit_index = std::max(nd.commit_index, std::min(m.leader_commit, last_new_index));
                recordCommittedFromNode(nd);
            }
            resp.success = true;
            resp.match_index = std::min(last_new_index, nd.lastLogIndex());
            net.push_back(std::move(resp));
            return;
        }

        // Standard prev_log check: entry at prev_log_index must exist with the same term.
        if (m.prev_log_index > nd.lastLogIndex() || nd.termAt(m.prev_log_index) != m.prev_log_term) {
            resp.success = false;
            resp.match_index = std::min(nd.lastLogIndex(), m.prev_log_index - 1);
            net.push_back(std::move(resp));
            return;
        }

        // Conflict-aware merge: never blindly truncate the local suffix.
        mergeEntries(nd, m.entries, 0);

        if (m.leader_commit > nd.commit_index) {
            nd.commit_index = std::max(nd.commit_index, std::min(m.leader_commit, last_new_index));
            recordCommittedFromNode(nd);
        }

        resp.success = true;
        resp.match_index = std::min(last_new_index, nd.lastLogIndex());
        net.push_back(std::move(resp));
    }

    void handleAppendEntriesResp(Node& nd, const Message& m) {
        if (m.term > nd.current_term) {
            stepDown(nd, m.term);
            return;
        }
        if (nd.role != Role::Leader || m.term != nd.current_term) return;
        int peer = m.from;
        if (m.success) {
            if (m.match_index > nd.match_index[static_cast<size_t>(peer)]) {
                nd.match_index[static_cast<size_t>(peer)] = m.match_index;
            }
            if (m.match_index + 1 > nd.next_index[static_cast<size_t>(peer)]) {
                nd.next_index[static_cast<size_t>(peer)] = m.match_index + 1;
            }
            advanceLeaderCommit(nd);
        } else {
            int64_t cur = nd.next_index[static_cast<size_t>(peer)];
            int64_t dec = std::max<int64_t>(1, cur - 1);
            if (m.match_index >= 0 && m.match_index + 1 < dec) {
                dec = std::max<int64_t>(1, m.match_index + 1);
            }
            nd.next_index[static_cast<size_t>(peer)] = dec;
        }
    }

    void handleInstallSnapshotReq(Node& nd, const Message& m) {
        if (m.term < nd.current_term) {
            Message resp;
            resp.type = MsgType::InstallSnapshotResp;
            resp.from = nd.id;
            resp.to = m.from;
            resp.term = nd.current_term;
            resp.success = false;
            resp.last_included_index = nd.snapshot_index;
            net.push_back(std::move(resp));
            return;
        }
        if (m.term > nd.current_term) {
            stepDown(nd, m.term);
        } else if (nd.role == Role::Candidate) {
            nd.role = Role::Follower;
            nd.votes_granted.clear();
        }

        // Stale / duplicate snapshot: never roll back any durable progress.
        if (m.last_included_index <= nd.snapshot_index ||
            m.last_included_index <= nd.commit_index) {
            Message resp;
            resp.type = MsgType::InstallSnapshotResp;
            resp.from = nd.id;
            resp.to = m.from;
            resp.term = nd.current_term;
            resp.success = true;
            resp.last_included_index = nd.snapshot_index;
            net.push_back(std::move(resp));
            return;
        }

        // Retain the local suffix when the log at the snapshot boundary matches;
        // otherwise discard the old log and start from a fresh snapshot sentinel.
        bool retain_suffix = false;
        if (nd.hasEntry(m.last_included_index) && nd.termAt(m.last_included_index) == m.last_included_term) {
            retain_suffix = true;
        }

        if (retain_suffix) {
            size_t cut = static_cast<size_t>(m.last_included_index - nd.snapshot_index);
            std::vector<LogEntry> new_log;
            new_log.push_back(LogEntry{m.last_included_index, m.last_included_term, ""});
            for (size_t k = cut + 1; k < nd.log.size(); ++k) {
                new_log.push_back(nd.log[k]);
            }
            nd.log = std::move(new_log);
        } else {
            std::vector<LogEntry> new_log;
            new_log.push_back(LogEntry{m.last_included_index, m.last_included_term, ""});
            nd.log = std::move(new_log);
        }

        nd.snapshot_index = m.last_included_index;
        nd.snapshot_term = m.last_included_term;
        nd.snapshot_kv = m.snapshot_kv;
        nd.kv = m.snapshot_kv;
        nd.commit_index = std::max(nd.commit_index, m.last_included_index);
        nd.last_applied = std::max(nd.last_applied, m.last_included_index);

        Message resp;
        resp.type = MsgType::InstallSnapshotResp;
        resp.from = nd.id;
        resp.to = m.from;
        resp.term = nd.current_term;
        resp.success = true;
        resp.last_included_index = nd.snapshot_index;
        net.push_back(std::move(resp));
    }

    void handleInstallSnapshotResp(Node& nd, const Message& m) {
        if (m.term > nd.current_term) {
            stepDown(nd, m.term);
            return;
        }
        if (nd.role != Role::Leader || m.term != nd.current_term) return;
        int peer = m.from;
        if (m.success) {
            if (m.last_included_index > nd.match_index[static_cast<size_t>(peer)]) {
                nd.match_index[static_cast<size_t>(peer)] = m.last_included_index;
            }
            if (m.last_included_index + 1 > nd.next_index[static_cast<size_t>(peer)]) {
                nd.next_index[static_cast<size_t>(peer)] = m.last_included_index + 1;
            }
            advanceLeaderCommit(nd);
        }
    }

    bool deliverOne(bool from_back) {
        if (net.empty()) return false;
        Message m = from_back ? std::move(net.back()) : std::move(net.front());
        if (from_back) net.pop_back();
        else net.pop_front();

        if (!canDeliver(m.from, m.to)) return true;
        Node& dst = nodes[static_cast<size_t>(m.to)];
        switch (m.type) {
            case MsgType::RequestVoteReq: handleRequestVoteReq(dst, m); break;
            case MsgType::RequestVoteResp: handleRequestVoteResp(dst, m); break;
            case MsgType::AppendEntriesReq: handleAppendEntriesReq(dst, m); break;
            case MsgType::AppendEntriesResp: handleAppendEntriesResp(dst, m); break;
            case MsgType::InstallSnapshotReq: handleInstallSnapshotReq(dst, m); break;
            case MsgType::InstallSnapshotResp: handleInstallSnapshotResp(dst, m); break;
        }
        auditLogMatching();
        return true;
    }

    void takeSnapshot(int node_id, int64_t idx) {
        Node& nd = nodes[static_cast<size_t>(node_id)];
        if (!nd.alive) return;
        if (idx <= nd.snapshot_index || idx > nd.last_applied || idx > nd.lastLogIndex()) return;
        // Build exact KV state at index `idx` by replaying from snapshot_kv through idx
        std::map<std::string, std::string> snap_kv = nd.snapshot_kv;
        for (int64_t i = nd.snapshot_index + 1; i <= idx; ++i) {
            applyCommandToKv(nd.cmdAt(i), snap_kv);
        }
        int64_t snap_term = nd.termAt(idx);
        std::vector<LogEntry> new_log;
        new_log.push_back(LogEntry{idx, snap_term, ""});
        for (int64_t i = idx + 1; i <= nd.lastLogIndex(); ++i) {
            new_log.push_back(nd.log[static_cast<size_t>(i - nd.snapshot_index)]);
        }
        nd.snapshot_index = idx;
        nd.snapshot_term = snap_term;
        nd.snapshot_kv = std::move(snap_kv);
        nd.log = std::move(new_log);
        ++snapshots_taken;
    }

    void crashNode(int node_id) {
        Node& nd = nodes[static_cast<size_t>(node_id)];
        if (!nd.alive) return;
        nd.alive = false;
        nd.role = Role::Follower;
        nd.commit_index = 0;
        nd.last_applied = 0;
        nd.kv.clear();
        nd.next_index.clear();
        nd.match_index.clear();
        nd.votes_granted.clear();
    }

    void restartNode(int node_id) {
        Node& nd = nodes[static_cast<size_t>(node_id)];
        if (nd.alive) return;
        nd.alive = true;
        nd.role = Role::Follower;
        // current_term and voted_for are PERSISTENT: they must survive a crash,
        // otherwise the node could cast a second vote in the same term.
        nd.kv = nd.snapshot_kv;
        nd.commit_index = nd.snapshot_index;
        nd.last_applied = nd.snapshot_index;
        nd.next_index.clear();
        nd.match_index.clear();
        nd.votes_granted.clear();
        ++restarts_done;
    }

    void tickApply() {
        for (Node& nd : nodes) {
            if (!nd.alive) continue;
            if (nd.last_applied < nd.snapshot_index) {
                nd.kv = nd.snapshot_kv;
                nd.last_applied = nd.snapshot_index;
            }
            int64_t target = std::min(nd.commit_index, nd.lastLogIndex());
            while (nd.last_applied < target) {
                nd.last_applied += 1;
                const std::string& cmd = nd.cmdAt(nd.last_applied);
                applyCommandToKv(cmd, nd.kv);
                auto it = applied_log.find(nd.last_applied);
                if (it == applied_log.end()) {
                    applied_log[nd.last_applied] = cmd;
                } else if (it->second != cmd) {
                    state_machine_safety = false;
                }
            }
            recordCommittedFromNode(nd);
        }
        auditLogMatching();
    }

    int safetyViolations() const {
        int v = 0;
        if (!election_safety) ++v;
        if (!log_matching) ++v;
        if (!leader_completeness) ++v;
        if (!state_machine_safety) ++v;
        return v;
    }

    int64_t committedCount() const {
        int64_t mx = 0;
        for (const auto& nd : nodes) {
            if (nd.alive && nd.commit_index > mx) mx = nd.commit_index;
        }
        if (!committed_log.empty() && committed_log.rbegin()->first > mx) {
            mx = committed_log.rbegin()->first;
        }
        return mx;
    }

    std::string stateChecksum() const {
        std::ostringstream oss;
        oss << n << "|" << committedCount() << "|" << safetyViolations() << "|";
        for (const auto& nd : nodes) {
            oss << nd.id << ":" << (nd.alive ? 1 : 0) << ":" << roleName(nd.role) << ":"
                << nd.current_term << ":" << nd.voted_for << ":" << nd.commit_index << ":"
                << nd.last_applied << ":" << nd.snapshot_index << ":" << nd.snapshot_term << ":"
                << nd.lastLogIndex() << ":" << nd.lastLogTerm() << ":" << nd.kvHash() << ";";
        }
        return hex64(fnv1a64(oss.str()));
    }
};

void printInvalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
}

int cmdSimulate(const std::string& path) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) {
        printInvalid();
        return 1;
    }

    Cluster cl;
    bool initialized = false;
    int64_t events = 0;
    std::string line;
    while (std::getline(ifs, line)) {
        bool blank = true;
        for (char c : line) {
            if (c != ' ' && c != '\t' && c != '\r' && c != '\n') { blank = false; break; }
        }
        if (blank) continue;
        JVal ev;
        if (!parseJsonLine(line, ev)) { printInvalid(); return 1; }
        const JVal* opv = ev.get("op");
        if (!opv || opv->type != JVal::Str) { printInvalid(); return 1; }
        const std::string& op = opv->s;
        ++events;

        if (!initialized) {
            if (op != "init") { printInvalid(); return 1; }
            const JVal* nv = ev.get("nodes");
            if (!nv || nv->type != JVal::Int || nv->i < 3 || nv->i > 9 || (nv->i % 2) == 0) {
                printInvalid();
                return 1;
            }
            cl.init(static_cast<int>(nv->i));
            initialized = true;
            continue;
        }

        auto getNodeId = [&](int& out_id) -> bool {
            const JVal* v = ev.get("node");
            if (!v || v->type != JVal::Int || v->i < 0 || v->i >= cl.n) return false;
            out_id = static_cast<int>(v->i);
            return true;
        };

        if (op == "init") {
            printInvalid();
            return 1;
        } else if (op == "partition") {
            const JVal* gv = ev.get("groups");
            if (!gv || gv->type != JVal::Arr) { printInvalid(); return 1; }
            if (gv->arr.empty()) {
                cl.group_id.assign(static_cast<size_t>(cl.n), 0);
            } else {
                std::vector<int> gid(static_cast<size_t>(cl.n), -1);
                int gidx = 0;
                for (const auto& grp : gv->arr) {
                    if (grp.type != JVal::Arr) { printInvalid(); return 1; }
                    for (const auto& m : grp.arr) {
                        if (m.type != JVal::Int || m.i < 0 || m.i >= cl.n) { printInvalid(); return 1; }
                        if (gid[static_cast<size_t>(m.i)] != -1) { printInvalid(); return 1; }
                        gid[static_cast<size_t>(m.i)] = gidx;
                    }
                    ++gidx;
                }
                for (int i = 0; i < cl.n; ++i) {
                    if (gid[static_cast<size_t>(i)] == -1) gid[static_cast<size_t>(i)] = gidx++;
                }
                cl.group_id = std::move(gid);
            }
        } else if (op == "start_election") {
            int id = 0;
            if (!getNodeId(id)) { printInvalid(); return 1; }
            cl.startElection(id);
        } else if (op == "propose") {
            int id = 0;
            if (!getNodeId(id)) { printInvalid(); return 1; }
            const JVal* cv = ev.get("cmd");
            if (!cv || cv->type != JVal::Str || !validCommand(cv->s)) { printInvalid(); return 1; }
            cl.propose(id, cv->s);
        } else if (op == "replicate") {
            int id = 0;
            if (!getNodeId(id)) { printInvalid(); return 1; }
            cl.replicate(id);
        } else if (op == "deliver_one") {
            cl.deliverOne(false);
        } else if (op == "deliver_back") {
            cl.deliverOne(true);
        } else if (op == "deliver_all" || op == "deliver_reverse") {
            int64_t k = 10000;
            if (ev.has("max_steps")) {
                const JVal* kv = ev.get("max_steps");
                if (!kv || kv->type != JVal::Int || kv->i < 1 || kv->i > 100000) { printInvalid(); return 1; }
                k = kv->i;
            }
            bool rev = (op == "deliver_reverse");
            for (int64_t s = 0; s < k && !cl.net.empty(); ++s) {
                cl.deliverOne(rev);
            }
        } else if (op == "drop_front") {
            if (!cl.net.empty()) cl.net.pop_front();
        } else if (op == "drop_back") {
            if (!cl.net.empty()) cl.net.pop_back();
        } else if (op == "duplicate_front") {
            if (!cl.net.empty()) cl.net.push_back(cl.net.front());
        } else if (op == "snapshot") {
            int id = 0;
            if (!getNodeId(id)) { printInvalid(); return 1; }
            const JVal* iv = ev.get("index");
            if (!iv || iv->type != JVal::Int || iv->i < 0) { printInvalid(); return 1; }
            cl.takeSnapshot(id, iv->i);
        } else if (op == "crash") {
            int id = 0;
            if (!getNodeId(id)) { printInvalid(); return 1; }
            cl.crashNode(id);
        } else if (op == "restart") {
            int id = 0;
            if (!getNodeId(id)) { printInvalid(); return 1; }
            cl.restartNode(id);
        } else if (op == "tick_apply") {
            cl.tickApply();
        } else {
            printInvalid();
            return 1;
        }
    }

    if (!initialized) {
        printInvalid();
        return 1;
    }

    std::ostringstream oss;
    oss << "{\"ok\":true,\"nodes\":" << cl.n << ",\"events\":" << events << ",\"leaders_by_term\":{";
    bool first_t = true;
    for (const auto& kvp : cl.leaders_by_term) {
        if (!first_t) oss << ",";
        first_t = false;
        oss << "\"" << kvp.first << "\":[";
        bool first_n = true;
        for (int nid : kvp.second) {
            if (!first_n) oss << ",";
            first_n = false;
            oss << nid;
        }
        oss << "]";
    }
    oss << "},\"committed_count\":" << cl.committedCount()
        << ",\"safety\":{\"election_safety\":" << (cl.election_safety ? "true" : "false")
        << ",\"log_matching\":" << (cl.log_matching ? "true" : "false")
        << ",\"leader_completeness\":" << (cl.leader_completeness ? "true" : "false")
        << ",\"state_machine_safety\":" << (cl.state_machine_safety ? "true" : "false")
        << "},\"node_states\":[";
    for (int i = 0; i < cl.n; ++i) {
        if (i > 0) oss << ",";
        const Node& nd = cl.nodes[static_cast<size_t>(i)];
        oss << "{\"id\":" << nd.id
            << ",\"alive\":" << (nd.alive ? "true" : "false")
            << ",\"role\":\"" << roleName(nd.role) << "\""
            << ",\"term\":" << nd.current_term
            << ",\"voted_for\":" << nd.voted_for
            << ",\"commit_index\":" << nd.commit_index
            << ",\"last_applied\":" << nd.last_applied
            << ",\"snapshot_index\":" << nd.snapshot_index
            << ",\"snapshot_term\":" << nd.snapshot_term
            << ",\"last_log_index\":" << nd.lastLogIndex()
            << ",\"last_log_term\":" << nd.lastLogTerm()
            << ",\"kv_hash\":\"" << nd.kvHash() << "\"}";
    }
    oss << "],\"checksum\":\"" << cl.stateChecksum() << "\"}";
    std::cout << oss.str() << "\n";
    return 0;
}

uint64_t splitmix64(uint64_t& x) {
    uint64_t z = (x += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

int findLeader(const Cluster& cl) {
    int best = -1;
    int64_t best_term = -1;
    for (const auto& nd : cl.nodes) {
        if (nd.alive && nd.role == Role::Leader && nd.current_term > best_term) {
            best = nd.id;
            best_term = nd.current_term;
        }
    }
    return best;
}

int cmdBench() {
    auto t0 = std::chrono::steady_clock::now();
    Cluster cl;
    cl.init(5);

    uint64_t rng = 0x20261211cafebabeULL;
    constexpr int TOTAL_STEPS = 3000;
    int prop_seq = 0;

    // Phase 0: Built-in Figure 8 adversarial prelude
    cl.startElection(0);
    for (int i = 0; i < 60 && !cl.net.empty(); ++i) cl.deliverOne(false);
    cl.propose(0, "PUT f8_init v0");
    cl.replicate(0);
    for (int i = 0; i < 60 && !cl.net.empty(); ++i) cl.deliverOne(false);
    cl.replicate(0);
    for (int i = 0; i < 60 && !cl.net.empty(); ++i) cl.deliverOne(false);
    cl.tickApply();
    cl.group_id = {0, 0, 1, 1, 1};
    cl.propose(0, "PUT f8_old v_old");
    cl.replicate(0);
    for (int i = 0; i < 40 && !cl.net.empty(); ++i) cl.deliverOne(false);
    cl.crashNode(0);
    cl.startElection(2);
    for (int i = 0; i < 60 && !cl.net.empty(); ++i) cl.deliverOne(false);
    cl.propose(2, "PUT f8_t2 v_t2");
    cl.crashNode(2);
    cl.group_id = {0, 0, 0, 0, 0};
    cl.restartNode(0);
    cl.startElection(0);
    for (int i = 0; i < 60 && !cl.net.empty(); ++i) cl.deliverOne(false);
    cl.group_id = {0, 0, 1, 0, 1};
    cl.replicate(0);
    for (int i = 0; i < 60 && !cl.net.empty(); ++i) cl.deliverOne(false);
    cl.tickApply();
    cl.crashNode(0);
    cl.group_id = {0, 0, 0, 0, 0};
    cl.restartNode(2);
    cl.startElection(2);
    for (int i = 0; i < 60 && !cl.net.empty(); ++i) cl.deliverOne(false);
    cl.restartNode(0);
    cl.propose(2, "PUT f8_final v_ok");
    for (int round = 0; round < 4; ++round) {
        cl.replicate(2);
        for (int i = 0; i < 80 && !cl.net.empty(); ++i) cl.deliverOne(false);
    }
    cl.tickApply();

    // Main 3000-step deterministic chaos workload
    for (int step = 0; step < TOTAL_STEPS; ++step) {
        uint64_t r = splitmix64(rng);
        int mod = static_cast<int>(r % 100);

        if (step % 400 == 160) {
            int shift = static_cast<int>((r >> 8) % 5);
            for (int i = 0; i < 5; ++i) {
                cl.group_id[static_cast<size_t>((i + shift) % 5)] = (i < 2) ? 0 : 1;
            }
        } else if (step % 400 == 230) {
            cl.group_id.assign(5, 0);
        }

        if (step % 220 == 70) {
            int alive_cnt = 0;
            for (const auto& nd : cl.nodes) if (nd.alive) ++alive_cnt;
            if (alive_cnt >= 4) {
                int target = static_cast<int>((r >> 16) % 5);
                if (cl.nodes[static_cast<size_t>(target)].alive) cl.crashNode(target);
            }
        } else if (step % 220 == 120) {
            for (int i = 0; i < 5; ++i) {
                if (!cl.nodes[static_cast<size_t>(i)].alive) cl.restartNode(i);
            }
        }

        int leader = findLeader(cl);
        if (leader < 0 || (step % 260 == 259)) {
            int cand = static_cast<int>((r >> 24) % 5);
            for (int tries = 0; tries < 5; ++tries) {
                int id = (cand + tries) % 5;
                if (cl.nodes[static_cast<size_t>(id)].alive) {
                    cl.startElection(id);
                    break;
                }
            }
            for (int k = 0; k < 24 && !cl.net.empty(); ++k) cl.deliverOne(false);
        } else if (mod < 30) {
            int key_id = static_cast<int>((r >> 32) % 48);
            std::string cmd = ((r & 7) == 0)
                ? ("DEL k" + std::to_string(key_id))
                : ("PUT k" + std::to_string(key_id) + " v" + std::to_string(++prop_seq));
            cl.propose(leader, cmd);
            cl.replicate(leader);
            for (int k = 0; k < 16 && !cl.net.empty(); ++k) cl.deliverOne(false);
        } else if (mod < 55) {
            cl.replicate(leader);
            if (!cl.net.empty() && ((r >> 40) & 3) == 0) {
                cl.net.push_back(cl.net.front());
            }
            bool rev = ((r >> 44) & 3) == 0;
            for (int k = 0; k < 24 && !cl.net.empty(); ++k) cl.deliverOne(rev);
        } else if (mod < 78) {
            bool rev = ((r >> 44) & 3) == 0;
            for (int k = 0; k < 24 && !cl.net.empty(); ++k) cl.deliverOne(rev);
        } else if (mod < 90) {
            cl.tickApply();
        } else {
            for (int i = 0; i < 5; ++i) {
                const Node& nd = cl.nodes[static_cast<size_t>(i)];
                if (nd.alive && nd.last_applied >= nd.snapshot_index + 24) {
                    cl.takeSnapshot(i, nd.last_applied);
                    break;
                }
            }
        }
    }

    // Converge all 5 nodes cleanly at the end
    cl.group_id.assign(5, 0);
    for (int i = 0; i < 5; ++i) {
        if (!cl.nodes[static_cast<size_t>(i)].alive) cl.restartNode(i);
    }
    int leader = findLeader(cl);
    if (leader < 0) {
        for (int c = 0; c < 5 && leader < 0; ++c) {
            cl.startElection(c);
            for (int i = 0; i < 200 && !cl.net.empty(); ++i) cl.deliverOne(false);
            leader = findLeader(cl);
        }
    }
    if (leader >= 0) {
        cl.propose(leader, "PUT final_barrier done");
        for (int round = 0; round < 30; ++round) {
            cl.replicate(leader);
            for (int i = 0; i < 300 && !cl.net.empty(); ++i) cl.deliverOne(false);
        }
    }
    cl.tickApply();

    // Verify all 5 nodes converged to identical KV hash
    std::string h0 = cl.nodes[0].kvHash();
    bool converged = true;
    for (int i = 1; i < 5; ++i) {
        if (cl.nodes[static_cast<size_t>(i)].kvHash() != h0) converged = false;
    }

    auto t1 = std::chrono::steady_clock::now();
    double sec = std::chrono::duration<double>(t1 - t0).count();
    size_t rss = getPeakRssBytes();
    bool all_ok = converged && cl.safetyViolations() == 0 && cl.committedCount() >= 250 &&
                  cl.snapshots_taken >= 8 && cl.restarts_done >= 10;

    std::cout << std::fixed << std::setprecision(6)
              << "{\"ok\":" << (all_ok ? "true" : "false")
              << ",\"nodes\":5,\"steps\":" << TOTAL_STEPS
              << ",\"committed\":" << cl.committedCount()
              << ",\"snapshots\":" << cl.snapshots_taken
              << ",\"restarts\":" << cl.restarts_done
              << ",\"safety_violations\":" << cl.safetyViolations()
              << ",\"kv_hash\":\"" << h0 << "\""
              << ",\"checksum\":\"" << cl.stateChecksum() << "\""
              << ",\"seconds\":" << sec
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return all_ok ? 0 : 1;
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "bench") == 0) {
        return cmdBench();
    }
    if (argc == 3 && std::strcmp(argv[1], "simulate") == 0) {
        return cmdSimulate(argv[2]);
    }
    printInvalid();
    return 1;
}
