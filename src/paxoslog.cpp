#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <deque>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <limits>
#include <map>
#include <memory>
#include <queue>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>
#include <sys/resource.h>

namespace {
using Word = uint64_t;
using Slot = uint32_t;
using Tick = uint64_t;
using Ballot = uint64_t;
using Votes = unsigned;

constexpr int max_nodes = 7;
constexpr unsigned keys = 32;
constexpr Slot last_slot = 1000000;
constexpr Word hash_start = 14695981039346656037ULL;
constexpr Word hash_prime = 1099511628211ULL;
constexpr Tick heartbeat_period = 12;
constexpr Tick lease_length = 24;
constexpr Tick maintenance_period = 4;
constexpr Tick read_timeout = 20;

enum class Op { Noop, Set, Add };
struct Command {
    Op op = Op::Noop;
    unsigned key = 0;
    Word value = 0;

    bool operator==(const Command& other) const {
        return op == other.op && key == other.key && value == other.value;
    }
};

std::ostream& signed_word(std::ostream& out, Word value) {
    if (value <= static_cast<Word>(std::numeric_limits<int64_t>::max())) return out << value;
    return out << '-' << (Word{0} - value);
}

struct Image {
    Slot through = 0;
    Slot writes = 0;
    Word hash = hash_start;
    std::array<Word, keys> values{};

    void apply(const Command& cmd) {
        ++through;
        hash = (hash ^ through) * hash_prime;
        hash = (hash ^ static_cast<unsigned>(cmd.op)) * hash_prime;
        hash = (hash ^ cmd.key) * hash_prime;
        hash = (hash ^ cmd.value) * hash_prime;
        if (cmd.op == Op::Set) values[cmd.key] = cmd.value;
        if (cmd.op == Op::Add) values[cmd.key] += cmd.value;
        if (cmd.op != Op::Noop) ++writes;
    }

    bool operator==(const Image& other) const {
        return through == other.through && writes == other.writes &&
               hash == other.hash && values == other.values;
    }
};

struct Record {
    Ballot ballot = 0;
    Command cmd;
};

struct Entry {
    Record accepted;
    Record learned;
};

enum class Kind { Prepare, Promise, Accept, Accepted, Commit, Ping, Pong, Reject, Install, Count };
constexpr std::array<std::string_view, static_cast<unsigned>(Kind::Count)> kind_names{
    "PREPARE", "PROMISE", "ACCEPT", "ACCEPTED", "COMMIT", "PING", "PONG", "REJECT", "INSTALL_SNAPSHOT"
};

struct Recovery {
    std::shared_ptr<const Image> snapshot;
    std::vector<std::pair<Slot, Record>> records;
};

struct Message {
    Kind kind;
    int from;
    int to;
    Ballot ballot;
    Slot slot = 0;
    Command cmd{};
    Ballot higher = 0;
    Word token = 0;
    Tick until = 0;
    std::shared_ptr<const Recovery> recovery{};
    std::shared_ptr<const Image> snapshot{};
};

struct Event {
    Tick due;
    Word order;
    Message message;

    bool operator<(const Event& other) const {
        return due != other.due ? due > other.due : order > other.order;
    }
};

struct Rule {
    Tick delay = 1;
    unsigned drop = 0;
    unsigned copies = 0;
};

struct Proposal {
    Command cmd;
    Votes votes = 0;
};

struct Read {
    unsigned key;
    std::string tag;
    Tick deadline;
};

enum class Role { Follower, Candidate, Leader };

struct Node {
    // Durable state. A process restart keeps this state and the simulator clock.
    Ballot promised = 0;
    Ballot issued = 0;
    Ballot grant_ballot = 0;
    Tick grant_until = 0;
    Image applied;
    std::shared_ptr<const Image> snapshot;
    std::map<Slot, Entry> log;

    bool up = true;
    Role role = Role::Follower;
    bool campaigning = false;
    unsigned attempts = 0;
    Ballot ballot = 0;
    Ballot seen = 0;
    Slot recovery_through = 0;
    Tick retry_at = 0;
    Tick transmit_at = 0;
    Votes promises = 0;
    std::shared_ptr<const Image> recovered_snapshot;
    std::map<Slot, Record> recovered;
    std::map<Slot, Proposal> proposals;
    Word lease_token = 0;
    Tick lease_until = 0;
    Tick read_until = 0;
    Votes grants = 0;
    std::deque<Read> reads;

    Slot floor() const { return snapshot ? snapshot->through : 0; }
};

struct Metrics {
    Word prepares = 0;
    Word elected = 0;
    Word decisions = 0;
    Word noops = 0;
    Word reordered = 0;
    Word snapshots = 0;
    Word installs = 0;
    Word trimmed = 0;
    Word dropped = 0;
    Word duplicates = 0;
    Word rejected = 0;
    Word conflicts = 0;
    Word lease_reads = 0;
    Word crashes = 0;
    Word restarts = 0;
    Word partitions = 0;
};

class Cluster {
public:
    Cluster(int count, Slot window, Slot compact_every, std::ostream* out = nullptr)
        : count_(count), window_(window), compact_every_(compact_every), out_(out) {
        for (auto& links : connected_) links.fill(true);
    }

    int size() const { return count_; }
    const Node& node(int id) const { return nodes_[id]; }
    const Metrics& metrics() const { return metrics_; }
    void audit(const std::vector<Command>& expected) { expected_ = &expected; }

    void link(int from, int to, bool up) { connected_[from][to] = up; }

    void cut(int a, int b, bool up) {
        link(a, b, up);
        link(b, a, up);
        if (!up) ++metrics_.partitions;
    }

    void wire(int from, int to, Kind kind, Rule rule) {
        rules_[from][to][static_cast<unsigned>(kind)] = rule;
    }

    void elect(int id) {
        Node& node = nodes_[id];
        if (!node.up) return;
        node.campaigning = true;
        node.attempts = 0;
        campaign(id);
    }

    void crash(int id) {
        Node& node = nodes_[id];
        if (!node.up) return;
        node.up = false;
        ++metrics_.crashes;
        yield(id);
        node.campaigning = false;
        node.seen = 0;
    }

    void restart(int id) {
        Node& node = nodes_[id];
        if (node.up) return;
        // promised, issued and the lease grant are durable: a restart must not
        // let a stale message from an old ballot overwrite newer decisions.
        node.up = true;
        ++metrics_.restarts;
    }

    std::string_view submit(int id, Slot slot, Command cmd) {
        Node& node = nodes_[id];
        if (!node.up || node.role != Role::Leader) return "unavailable";
        if (slot <= node.applied.through || node.proposals.count(slot)) return "occupied";
        if (slot - node.applied.through > window_) return "window";
        auto entry = node.log.find(slot);
        if (entry != node.log.end() && entry->second.learned.ballot) return "occupied";
        propose(id, slot, cmd);
        return "queued";
    }

    void read(int id, unsigned key, std::string tag) {
        Node& node = nodes_[id];
        Read read{key, std::move(tag), now_ + read_timeout};
        if (!node.up || node.role != Role::Leader) {
            read_result(id, read, false);
            return;
        }
        // A leader may only serve a read with a current majority lease and a
        // fully recovered log. Queue until then; the deadline bounds the wait.
        const bool first = node.reads.empty();
        node.reads.push_back(std::move(read));
        // Kick off lease acquisition immediately so the first queued read does
        // not have to wait for the next periodic heartbeat (or lease expiry).
        if (first && now_ >= node.read_until) heartbeat(id, true);
        finish_reads(id);
    }

    void sync(int id) {
        if (nodes_[id].up && nodes_[id].role == Role::Leader) heartbeat(id, false);
    }

    void compact(int id) {
        Node& node = nodes_[id];
        if (node.up && node.applied.through > node.floor()) replace_snapshot(node, node.applied);
    }

    void advance(Tick duration) {
        const Tick end = now_ + duration;
        while (true) {
            if (!events_.empty() && events_.top().due <= end && events_.top().due <= next_maintenance_) {
                const Event event = events_.top();
                events_.pop();
                now_ = event.due;
                const Message& msg = event.message;
                if (nodes_[msg.to].up && connected_[msg.from][msg.to]) receive(msg);
                else ++metrics_.dropped;
            } else if (next_maintenance_ <= end) {
                now_ = next_maintenance_;
                next_maintenance_ += maintenance_period;
                maintain();
            } else {
                now_ = end;
                return;
            }
        }
    }

    void print_state(int id) const {
        const Node& node = nodes_[id];
        const Image& image = node.applied;
        const char* role = "follower";
        if (node.role == Role::Candidate) role = "candidate";
        if (node.role == Role::Leader) role = "leader";
        *out_ << "{\"op\":\"state\",\"node\":" << id << ",\"up\":" << (node.up ? "true" : "false")
              << ",\"role\":\"" << role << "\",\"ballot\":" << node.ballot << ",\"promised\":" << node.promised
              << ",\"applied\":" << image.through << ",\"base\":" << node.floor()
              << ",\"writes\":" << image.writes << ",\"hash\":" << image.hash
              << ",\"retained\":" << node.log.size() << ",\"values\":[";
        for (unsigned key = 0; key < keys; ++key) {
            if (key) *out_ << ',';
            signed_word(*out_, image.values[key]);
        }
        *out_ << "]}\n";
    }

    void print_slot(int id, Slot slot) const {
        const Node& node = nodes_[id];
        *out_ << "{\"op\":\"slot\",\"node\":" << id << ",\"slot\":" << slot << ",\"status\":\"";
        if (slot <= node.floor()) {
            *out_ << "trimmed\"}\n";
            return;
        }
        const auto it = node.log.find(slot);
        if (it == node.log.end()) {
            *out_ << "empty\"}\n";
            return;
        }
        const Entry& entry = it->second;
        const Record& record = entry.learned.ballot ? entry.learned : entry.accepted;
        const Command& cmd = record.cmd;
        constexpr std::array<const char*, 3> names{"NOOP", "SET", "ADD"};
        *out_ << (entry.learned.ballot ? "chosen" : "accepted") << "\",\"ballot\":" << record.ballot
              << ",\"command\":\"" << names[static_cast<unsigned>(cmd.op)] << "\",\"key\":" << cmd.key
              << ",\"value\":";
        signed_word(*out_, cmd.value) << "}\n";
    }

    void print_metrics() const {
        *out_ << "{\"op\":\"metrics\",\"tick\":" << now_;
        write_metrics(*out_, metrics_);
        *out_ << "}\n";
    }

    static void write_metrics(std::ostream& out, const Metrics& m) {
        out << ",\"prepares\":" << m.prepares << ",\"elected\":" << m.elected
            << ",\"decisions\":" << m.decisions << ",\"noops\":" << m.noops
            << ",\"reordered\":" << m.reordered << ",\"snapshots\":" << m.snapshots
            << ",\"installs\":" << m.installs << ",\"trimmed\":" << m.trimmed
            << ",\"dropped\":" << m.dropped << ",\"duplicates\":" << m.duplicates
            << ",\"rejected\":" << m.rejected << ",\"conflicts\":" << m.conflicts
            << ",\"lease_reads\":" << m.lease_reads << ",\"crashes\":" << m.crashes
            << ",\"restarts\":" << m.restarts << ",\"partitions\":" << m.partitions;
    }

private:
    int count_;
    Slot window_;
    Slot compact_every_;
    std::ostream* out_;
    std::array<Node, max_nodes> nodes_;
    std::array<std::array<bool, max_nodes>, max_nodes> connected_;
    std::array<std::array<std::array<Rule, static_cast<unsigned>(Kind::Count)>, max_nodes>, max_nodes> rules_{};
    std::priority_queue<Event> events_;
    Tick now_ = 0;
    Tick next_maintenance_ = maintenance_period;
    Word serial_ = 0;
    Metrics metrics_;
    const std::vector<Command>* expected_ = nullptr;

    bool majority(Votes votes) const {
        unsigned received = 0;
        for (; votes; votes &= votes - 1) ++received;
        return received > static_cast<unsigned>(count_ / 2);
    }

    Tick retry_delay(int id, unsigned attempts) const {
        return (44 + static_cast<Tick>(id) * 13) << std::min(attempts, 22U);
    }

    void send(Message message) {
        if (message.from == message.to) {
            events_.push({now_, serial_++, std::move(message)});
            return;
        }
        auto& rule = rules_[message.from][message.to][static_cast<unsigned>(message.kind)];
        if (!connected_[message.from][message.to]) {
            ++metrics_.dropped;
            return;
        }
        if (rule.drop) {
            --rule.drop;
            ++metrics_.dropped;
            return;
        }
        const Tick arrival = now_ + rule.delay;
        for (unsigned i = 0; i < rule.copies; ++i) {
            events_.push({arrival + i + 1, serial_++, message});
            ++metrics_.duplicates;
        }
        events_.push({arrival, serial_++, std::move(message)});
    }

    void broadcast(Message message) {
        for (int peer = 0; peer < count_; ++peer) {
            message.to = peer;
            send(message);
        }
    }

    void read_result(int id, const Read& read, bool ok) {
        if (ok) ++metrics_.lease_reads;
        if (!out_) return;
        *out_ << "{\"op\":\"read\",\"node\":" << id << ",\"tag\":\"" << read.tag << "\",\"status\":\""
              << (ok ? "ok" : "unavailable") << "\",\"tick\":" << now_;
        if (ok) {
            *out_ << ",\"applied\":" << nodes_[id].applied.through << ",\"value\":";
            signed_word(*out_, nodes_[id].applied.values[read.key]);
        }
        *out_ << "}\n";
    }

    void finish_reads(int id) {
        Node& node = nodes_[id];
        while (!node.reads.empty()) {
            const Read& read = node.reads.front();
            if (read.deadline <= now_) {
                read_result(id, read, false);
            } else if (node.role == Role::Leader && now_ < node.read_until &&
                       node.applied.through >= node.recovery_through) {
                read_result(id, read, true);
            } else {
                break;
            }
            node.reads.pop_front();
        }
    }

    void yield(int id) {
        Node& node = nodes_[id];
        node.role = Role::Follower;
        node.promises = 0;
        node.grants = 0;
        node.lease_until = 0;
        node.read_until = 0;
        node.recovery_through = 0;
        node.recovered.clear();
        node.recovered_snapshot.reset();
        node.proposals.clear();
        for (const Read& read : node.reads) read_result(id, read, false);
        node.reads.clear();
    }

    void preempt(int id, Ballot newer) {
        Node& node = nodes_[id];
        node.seen = std::max(node.seen, newer);
        if (node.role != Role::Follower && newer > node.ballot) {
            yield(id);
            node.retry_at = now_ + retry_delay(id, node.attempts);
        }
    }

    void send_prepare(int id) {
        Node& node = nodes_[id];
        ++metrics_.prepares;
        broadcast({Kind::Prepare, id, 0, node.ballot, node.applied.through});
        node.transmit_at = now_ + heartbeat_period;
    }

    void campaign(int id) {
        Node& node = nodes_[id];
        yield(id);
        const Ballot prior = std::max({node.issued, node.promised, node.seen});
        node.issued = (prior / 8 + 1) * 8 + static_cast<unsigned>(id + 1);
        node.ballot = node.issued;
        node.role = Role::Candidate;
        node.retry_at = now_ + retry_delay(id, node.attempts);
        ++node.attempts;
        send_prepare(id);
    }

    bool authority(const Message& msg) {
        Node& node = nodes_[msg.to];
        if (msg.ballot < node.promised ||
            (now_ < node.grant_until && msg.ballot != node.grant_ballot)) {
            ++metrics_.rejected;
            send({Kind::Reject, msg.to, msg.from, msg.ballot, 0, {}, node.promised});
            return false;
        }
        node.promised = msg.ballot;
        preempt(msg.to, msg.ballot);
        return true;
    }

    void replace_snapshot(Node& node, const Image& image) {
        node.snapshot = std::make_shared<Image>(image);
        const auto end = node.log.upper_bound(image.through);
        metrics_.trimmed += static_cast<Word>(std::distance(node.log.begin(), end));
        node.log.erase(node.log.begin(), end);
        ++metrics_.snapshots;
    }

    void apply(int id) {
        Node& node = nodes_[id];
        while (true) {
            // Only the consecutive next slot may be applied. A gap means an
            // in-flight decision is still missing; skipping it would apply a
            // later command at the wrong position and diverge the state machine.
            auto entry = node.log.find(node.applied.through + 1);
            if (entry == node.log.end() || !entry->second.learned.ballot) break;
            node.applied.apply(entry->second.learned.cmd);
            node.proposals.erase(node.applied.through);
            if (compact_every_ && node.applied.through % compact_every_ == 0) compact(id);
        }
        finish_reads(id);
    }

    void install(int id, const Image& image) {
        Node& node = nodes_[id];
        // Snapshots advance the compaction frontier monotonically. A follower
        // that is many slots behind must be able to jump straight to the
        // leader's snapshot instead of waiting for an impossible applied+1.
        if (image.through <= node.applied.through) return;
        node.applied = image;
        replace_snapshot(node, image);
        node.proposals.erase(node.proposals.begin(), node.proposals.upper_bound(image.through));
        ++metrics_.installs;
        apply(id);
    }

    void learn(const Message& msg) {
        Node& node = nodes_[msg.to];
        if (msg.slot <= node.floor()) return;
        Entry& entry = node.log[msg.slot];
        if (entry.learned.ballot) {
            if (!(entry.learned.cmd == msg.cmd)) ++metrics_.conflicts;
            entry.learned.ballot = std::max(entry.learned.ballot, msg.ballot);
            return;
        }
        entry.learned = {msg.ballot, msg.cmd};
        if (msg.slot != node.applied.through + 1) ++metrics_.reordered;
        apply(msg.to);
    }

    void prepare(const Message& msg) {
        if (!authority(msg)) return;
        const Node& node = nodes_[msg.to];
        auto recovery = std::make_shared<Recovery>();
        if (node.floor() > msg.slot) recovery->snapshot = node.snapshot;
        for (auto it = node.log.upper_bound(msg.slot); it != node.log.end(); ++it) {
            const auto& [slot, entry] = *it;
            // Phase 1 must report the highest-ballot accepted record, whether
            // or not it has been learned. A value accepted by a quorum can
            // already be chosen; reporting only learned records lets a new
            // leader overwrite a chosen value with a NOOP or another command.
            const Record& record =
                entry.learned.ballot >= entry.accepted.ballot ? entry.learned : entry.accepted;
            if (record.ballot) recovery->records.emplace_back(slot, record);
        }
        Message reply{Kind::Promise, msg.to, msg.from, msg.ballot};
        reply.recovery = std::move(recovery);
        send(std::move(reply));
    }

    void promise(const Message& msg) {
        Node& node = nodes_[msg.to];
        if (node.role != Role::Candidate || msg.ballot != node.ballot) return;
        const Votes voter = 1U << msg.from;
        if (node.promises & voter) return;
        node.promises |= voter;
        const Recovery& recovery = *msg.recovery;
        if (recovery.snapshot &&
            (!node.recovered_snapshot || recovery.snapshot->through > node.recovered_snapshot->through)) {
            node.recovered_snapshot = recovery.snapshot;
        }
        for (const auto& [slot, record] : recovery.records) {
            if (slot <= node.applied.through) continue;
            auto& best = node.recovered[slot];
            if (record.ballot > best.ballot) best = record;
        }
        if (!majority(node.promises)) return;

        // The candidate's own log participates in recovery: its accepted
        // records may be the highest-ballot value for an open slot even if no
        // other voter still holds them.
        for (const auto& [slot, entry] : node.log) {
            if (slot <= node.applied.through) continue;
            const Record& record =
                entry.learned.ballot >= entry.accepted.ballot ? entry.learned : entry.accepted;
            if (!record.ballot) continue;
            auto& best = node.recovered[slot];
            if (record.ballot > best.ballot) best = record;
        }

        if (node.recovered_snapshot) install(msg.to, *node.recovered_snapshot);
        node.recovered_snapshot.reset();
        node.role = Role::Leader;
        node.campaigning = false;
        node.attempts = 0;
        ++metrics_.elected;
        node.recovery_through = node.recovered.empty() ? node.applied.through : node.recovered.rbegin()->first;
        for (Slot slot = node.applied.through + 1; slot <= node.recovery_through; ++slot) {
            auto it = node.recovered.find(slot);
            propose(msg.to, slot, it == node.recovered.end() ? Command{} : it->second.cmd);
        }
        node.recovered.clear();
        node.transmit_at = now_ + heartbeat_period;
        heartbeat(msg.to, false);
    }

    void send_accept(int id, Slot slot, const Command& cmd) {
        broadcast({Kind::Accept, id, 0, nodes_[id].ballot, slot, cmd});
    }

    void propose(int id, Slot slot, const Command& cmd) {
        nodes_[id].proposals.emplace(slot, Proposal{cmd});
        send_accept(id, slot, cmd);
    }

    void send_snapshot(int from, int to) {
        Message msg{Kind::Install, from, to, nodes_[from].ballot};
        msg.snapshot = nodes_[from].snapshot;
        send(std::move(msg));
    }

    void accept(const Message& msg) {
        if (!authority(msg)) return;
        Node& node = nodes_[msg.to];
        if (msg.slot <= node.floor()) {
            send_snapshot(msg.to, msg.from);
            return;
        }
        Entry& entry = node.log[msg.slot];
        // Never let an older ballot overwrite a newer accepted record, and
        // never accept a different value once the slot is learned.
        if ((entry.learned.ballot && !(entry.learned.cmd == msg.cmd)) ||
            (entry.accepted.ballot &&
             (msg.ballot < entry.accepted.ballot ||
              (msg.ballot == entry.accepted.ballot && !(entry.accepted.cmd == msg.cmd))))) {
            ++metrics_.rejected;
            return;
        }
        entry.accepted = {msg.ballot, msg.cmd};
        send({Kind::Accepted, msg.to, msg.from, msg.ballot, msg.slot});
    }

    void accepted(const Message& msg) {
        Node& node = nodes_[msg.to];
        if (node.role != Role::Leader || msg.ballot != node.ballot) return;
        auto it = node.proposals.find(msg.slot);
        if (it == node.proposals.end()) return;
        it->second.votes |= 1U << msg.from;
        if (!majority(it->second.votes)) return;
        const Command cmd = it->second.cmd;
        node.proposals.erase(it);
        ++metrics_.decisions;
        if (cmd.op == Op::Noop) ++metrics_.noops;
        if (expected_ && (msg.slot >= expected_->size() || !(cmd == (*expected_)[msg.slot]))) {
            ++metrics_.conflicts;
        }
        const Message commit{Kind::Commit, msg.to, msg.to, msg.ballot, msg.slot, cmd};
        learn(commit);
        for (int peer = 0; peer < count_; ++peer) {
            if (peer != msg.to) send({Kind::Commit, msg.to, peer, msg.ballot, msg.slot, cmd});
        }
    }

    void heartbeat(int id, bool lease) {
        Node& node = nodes_[id];
        if (lease && node.lease_until <= now_) {
            ++node.lease_token;
            node.lease_until = now_ + lease_length;
            node.grants = 0;
        }
        broadcast({Kind::Ping, id, 0, node.ballot, 0, {}, 0, lease ? node.lease_token : 0,
                   lease ? node.lease_until : 0});
    }

    void ping(const Message& msg) {
        if (!authority(msg)) return;
        Node& node = nodes_[msg.to];
        if (msg.from != msg.to && node.role == Role::Follower && node.campaigning) {
            // A heartbeat from a ballot this node has now acknowledged means a
            // leader exists for this term: stop campaigning instead of clearing
            // the backoff and immediately starting another preemption round.
            node.campaigning = false;
            node.attempts = 0;
        }
        if (msg.until > now_) {
            node.grant_ballot = msg.ballot;
            node.grant_until = std::max(node.grant_until, msg.until);
        }
        send({Kind::Pong, msg.to, msg.from, msg.ballot, node.applied.through, {}, 0, msg.token,
              msg.until > now_ ? msg.until : 0});
    }

    void pong(const Message& msg) {
        Node& node = nodes_[msg.to];
        if (node.role != Role::Leader || msg.ballot != node.ballot) return;
        if (msg.token && msg.token == node.lease_token && msg.until == node.lease_until && now_ < msg.until) {
            node.grants |= 1U << msg.from;
            if (majority(node.grants)) {
                node.read_until = msg.until;
                finish_reads(msg.to);
            }
        }
        if (msg.from == msg.to) return;
        if (msg.slot < node.floor()) send_snapshot(msg.to, msg.from);
        for (auto it = node.log.upper_bound(std::max(msg.slot, node.floor())); it != node.log.end(); ++it) {
            const auto& [slot, entry] = *it;
            if (entry.learned.ballot) {
                send({Kind::Commit, msg.to, msg.from, entry.learned.ballot, slot, entry.learned.cmd});
            }
        }
    }

    void receive(const Message& msg) {
        switch (msg.kind) {
            case Kind::Prepare: prepare(msg); break;
            case Kind::Promise: promise(msg); break;
            case Kind::Accept: accept(msg); break;
            case Kind::Accepted: accepted(msg); break;
            case Kind::Commit: learn(msg); break;
            case Kind::Ping: ping(msg); break;
            case Kind::Pong: pong(msg); break;
            case Kind::Reject:
                if (msg.ballot == nodes_[msg.to].ballot) preempt(msg.to, msg.higher);
                break;
            case Kind::Install: install(msg.to, *msg.snapshot); break;
            case Kind::Count: break;
        }
    }

    void maintain() {
        for (int id = 0; id < count_; ++id) {
            Node& node = nodes_[id];
            if (!node.up) continue;
            finish_reads(id);
            if (node.role == Role::Follower && node.campaigning && now_ >= node.retry_at) {
                campaign(id);
            } else if (node.role == Role::Candidate && now_ >= node.transmit_at) {
                // Keep the current ballot so slow responses can still complete this round.
                send_prepare(id);
            } else if (node.role == Role::Leader && now_ >= node.transmit_at) {
                heartbeat(id, !node.reads.empty() && now_ >= node.read_until);
                for (const auto& [slot, proposal] : node.proposals) send_accept(id, slot, proposal.cmd);
                node.transmit_at = now_ + heartbeat_period;
            }
        }
    }
};

class Line {
public:
    explicit Line(std::string_view text) : text_(text) {}

    std::string_view word() {
        const auto begin = text_.find_first_not_of(" \t\r");
        if (begin == std::string_view::npos) return {};
        text_ = text_.substr(begin);
        const auto end = text_.find_first_of(" \t\r");
        const auto token = text_.substr(0, end);
        text_ = text_.substr(token.size());
        return token;
    }

    template <class Int>
    Int number(Int min, Int max) {
        const auto token = word();
        if (token.empty()) throw std::runtime_error("missing number");
        Int value = 0;
        const auto result = std::from_chars(token.data(), token.data() + token.size(), value);
        if (result.ec != std::errc{} || result.ptr != token.data() + token.size() || value < min || value > max) {
            throw std::runtime_error("invalid number");
        }
        return value;
    }

    void end() {
        if (!word().empty()) throw std::runtime_error("unexpected argument");
    }

private:
    std::string_view text_;
};

Kind parse_kind(std::string_view text) {
    const auto it = std::find(kind_names.begin(), kind_names.end(), text);
    if (it == kind_names.end()) throw std::runtime_error("unknown message kind");
    return static_cast<Kind>(it - kind_names.begin());
}

bool parse_link(std::string_view text) {
    if (text == "UP") return true;
    if (text == "DOWN") return false;
    throw std::runtime_error("expected UP or DOWN");
}

std::string parse_tag(std::string_view text) {
    constexpr std::string_view allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-";
    if (text.empty() || text.size() > 32 || text.find_first_not_of(allowed) != std::string_view::npos) {
        throw std::runtime_error("invalid read tag");
    }
    return std::string(text);
}

void operation(Cluster& cluster, Line& line, std::string_view op) {
    if (op == "STEP") {
        const Tick duration = line.number<Tick>(0, 1000000);
        line.end();
        cluster.advance(duration);
        return;
    }
    if (op == "METRICS") {
        line.end();
        cluster.print_metrics();
        return;
    }
    const int id = line.number(0, cluster.size() - 1);
    if (op == "SET" || op == "ADD") {
        const Slot slot = line.number<Slot>(1, last_slot);
        const unsigned key = line.number<unsigned>(0, keys - 1);
        const auto value = line.number(std::numeric_limits<int64_t>::min(), std::numeric_limits<int64_t>::max());
        line.end();
        const Command cmd{op == "SET" ? Op::Set : Op::Add, key, static_cast<Word>(value)};
        const auto status = cluster.submit(id, slot, cmd);
        std::cout << "{\"op\":\"submit\",\"node\":" << id << ",\"slot\":" << slot
                  << ",\"status\":\"" << status << "\"}\n";
    } else if (op == "READ") {
        const unsigned key = line.number<unsigned>(0, keys - 1);
        auto tag = parse_tag(line.word());
        line.end();
        cluster.read(id, key, std::move(tag));
    } else if (op == "SLOT") {
        const Slot slot = line.number<Slot>(1, last_slot);
        line.end();
        cluster.print_slot(id, slot);
    } else if (op == "LINK" || op == "CUT" || op == "HEAL" || op == "WIRE") {
        const int other = line.number(0, cluster.size() - 1);
        if (id == other) throw std::runtime_error("expected distinct nodes");
        if (op == "LINK") {
            const bool up = parse_link(line.word());
            line.end();
            cluster.link(id, other, up);
        } else if (op == "WIRE") {
            const Kind kind = parse_kind(line.word());
            const Tick delay = line.number<Tick>(1, 1000000);
            const unsigned drop = line.number(0U, 1000000U);
            const unsigned copies = line.number(0U, 4U);
            line.end();
            cluster.wire(id, other, kind, {delay, drop, copies});
        } else {
            line.end();
            cluster.cut(id, other, op == "HEAL");
        }
    } else {
        line.end();
        if (op == "ELECT") cluster.elect(id);
        else if (op == "STATE") cluster.print_state(id);
        else if (op == "CRASH") cluster.crash(id);
        else if (op == "RESTART") cluster.restart(id);
        else if (op == "SNAP") cluster.compact(id);
        else if (op == "SYNC") cluster.sync(id);
        else throw std::runtime_error("unknown operation");
    }
}

int scenario(const char* path) {
    std::ifstream file(path);
    if (!file) throw std::runtime_error("cannot open scenario");
    std::unique_ptr<Cluster> cluster;
    std::string text;
    unsigned lineno = 0;
    try {
        while (std::getline(file, text)) {
            ++lineno;
            Line line(std::string_view(text).substr(0, text.find('#')));
            const auto op = line.word();
            if (op.empty()) continue;
            if (!cluster) {
                if (op != "CLUSTER") throw std::runtime_error("expected CLUSTER");
                const int count = line.number(3, max_nodes);
                if (count % 2 == 0) throw std::runtime_error("expected 3, 5 or 7 nodes");
                const Slot window = line.number<Slot>(1, 256);
                const Slot interval = line.number<Slot>(0, 65536);
                line.end();
                cluster = std::make_unique<Cluster>(count, window, interval, &std::cout);
            } else {
                operation(*cluster, line, op);
            }
        }
        if (file.bad()) throw std::runtime_error("scenario read error");
        if (!cluster) throw std::runtime_error("missing cluster");
    } catch (const std::runtime_error& error) {
        throw std::runtime_error("line " + std::to_string(lineno) + ": " + error.what());
    }
    return 0;
}

constexpr Slot bench_commands = 50000;
constexpr unsigned bench_switches = 40;

Command bench_command(Slot slot) {
    return {slot % 11 == 0 ? Op::Set : Op::Add, (slot / 3) % keys, (static_cast<Word>(slot) * 17) % 997};
}

struct BenchResult {
    int nodes = 0;
    unsigned switches = 0;
    bool consistent = true;
    std::array<Image, max_nodes> images{};
    Metrics metrics;
};

BenchResult workload(int count) {
    constexpr Slot batch = 32;
    std::vector<Command> expected(bench_commands + 1);
    Image oracle;
    for (Slot slot = 1; slot <= bench_commands; ++slot) {
        expected[slot] = bench_command(slot);
        oracle.apply(expected[slot]);
    }
    Cluster cluster(count, 64, 128);
    cluster.audit(expected);
    BenchResult result;
    result.nodes = count;
    Slot next = 1;
    int previous = -1;
    for (unsigned epoch = 0; epoch <= bench_switches; ++epoch) {
        const int leader = static_cast<int>(epoch) % count;
        const int offline = (leader + 2) % count;
        const int disrupted = (leader + 1) % count;
        const int spare = (leader + 3) % count;
        if (previous >= 0) {
            for (int peer = 0; peer < count; ++peer) {
                if (peer != previous) cluster.cut(previous, peer, false);
            }
            cluster.crash(offline);
        }
        cluster.elect(leader);
        cluster.advance(6);
        if (cluster.node(leader).role != Role::Leader) result.consistent = false;
        if (previous >= 0) {
            ++result.switches;
            cluster.wire(disrupted, leader, Kind::Accepted, {1, 1, 1});
            if (count == 7) cluster.wire(spare, leader, Kind::Accepted, {1, 1, 0});
        }
        const Slot end = (epoch + 1) * bench_commands / (bench_switches + 1);
        bool first_batch = true;
        while (next <= end) {
            const Slot limit = std::min(next + batch - 1, end);
            for (; next <= limit; ++next) {
                if (cluster.submit(leader, next, expected[next]) != "queued") result.consistent = false;
            }
            cluster.advance(first_batch && previous >= 0 ? 17 : 4);
            if (first_batch) {
                cluster.wire(disrupted, leader, Kind::Accepted, {});
                if (count == 7) cluster.wire(spare, leader, Kind::Accepted, {});
            }
            first_batch = false;
        }
        if (previous >= 0) {
            cluster.crash(previous);
            for (int peer = 0; peer < count; ++peer) {
                if (peer != previous) cluster.cut(previous, peer, true);
            }
            cluster.restart(offline);
            cluster.restart(previous);
            cluster.sync(leader);
            cluster.advance(16);
        }
        previous = leader;
    }
    for (int id = 0; id < count; ++id) {
        result.images[id] = cluster.node(id).applied;
        if (!(result.images[id] == oracle)) result.consistent = false;
    }
    result.metrics = cluster.metrics();
    if (result.metrics.conflicts) result.consistent = false;
    return result;
}

Word peak_rss_bytes() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("cannot measure peak RSS");
#ifdef __APPLE__
    return static_cast<Word>(usage.ru_maxrss);
#else
    return static_cast<Word>(usage.ru_maxrss) * 1024;
#endif
}

int bench() {
    const auto start = std::chrono::steady_clock::now();
    const std::array<BenchResult, 2> results{workload(5), workload(7)};
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    const Word rss = peak_rss_bytes();
    const bool consistent = results[0].consistent && results[1].consistent;
    std::cout << "{\"op\":\"bench\",\"seconds\":" << std::setprecision(6) << seconds
              << ",\"peak_rss_bytes\":" << rss << ",\"consistent\":" << (consistent ? "true" : "false")
              << ",\"clusters\":[";
    for (size_t index = 0; index < results.size(); ++index) {
        const auto& result = results[index];
        if (index) std::cout << ',';
        std::cout << "{\"nodes\":" << result.nodes << ",\"commands\":" << bench_commands
                  << ",\"switches\":" << result.switches << ",\"replicas\":[";
        for (int id = 0; id < result.nodes; ++id) {
            if (id) std::cout << ',';
            const Image& image = result.images[id];
            std::cout << "{\"applied\":" << image.through << ",\"writes\":" << image.writes
                      << ",\"hash\":" << image.hash << ",\"values\":[";
            for (unsigned key = 0; key < keys; ++key) {
                if (key) std::cout << ',';
                signed_word(std::cout, image.values[key]);
            }
            std::cout << "]}";
        }
        std::cout << ']';
        Cluster::write_metrics(std::cout, result.metrics);
        std::cout << '}';
    }
    std::cout << "]}\n";
    return consistent ? 0 : 1;
}
}

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") return scenario(argv[2]);
        if (argc == 2 && std::string_view(argv[1]) == "bench") return bench();
        std::cerr << "usage: paxoslog run SCENARIO | paxoslog bench\n";
        return 2;
    } catch (const std::exception& error) {
        std::cerr << "paxoslog: " << error.what() << '\n';
        return 2;
    }
}
