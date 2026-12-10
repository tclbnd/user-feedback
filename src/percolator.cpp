// Percolator-style cross-shard transaction storage engine.
//
// Pure C++17, no third-party dependencies.  Implements:
//   * multi-version three column families per key: data / write / lock
//   * a strictly monotonic global timestamp oracle (TSO) and logical clock
//   * hash routed shards, each protected by its own mutex
//   * two-phase commit with primary-lock arbitration (Percolator 2PC)
//   * write-write conflict detection and snapshot-isolation reads
//   * lazy self-healing of expired orphan locks (roll-forward / roll-back),
//     driven by any later read or prewrite request
//
// The engine is shared by the deterministic script runner (`run <case.txt>`)
// and the multi-threaded stress benchmark (`bench`).

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include <sys/resource.h>

namespace {

// ---------------------------------------------------------------------------
// Small utilities
// ---------------------------------------------------------------------------

uint64_t fnv1a64(const std::string& s) {
    uint64_t h = 1469598103934665603ULL;
    for (unsigned char c : s) {
        h ^= static_cast<uint64_t>(c);
        h *= 1099511628211ULL;
    }
    return h;
}

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 2);
    for (char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default: out.push_back(c); break;
        }
    }
    return out;
}

bool parse_i64(const std::string& s, int64_t& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (!end || *end != '\0') return false;
    out = static_cast<int64_t>(v);
    return true;
}

bool parse_u64(const std::string& s, uint64_t& out) {
    if (s.empty() || s[0] == '-') return false;
    char* end = nullptr;
    unsigned long long v = std::strtoull(s.c_str(), &end, 10);
    if (!end || *end != '\0') return false;
    out = static_cast<uint64_t>(v);
    return true;
}

// Splitmix64: deterministic, thread-local PRNG (one instance per worker).
struct Rng {
    uint64_t state;
    explicit Rng(uint64_t seed) : state(seed ? seed : 0x9e3779b97f4a7c15ULL) {}
    uint64_t next() {
        uint64_t z = (state += 0x9e3779b97f4a7c15ULL);
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return z ^ (z >> 31);
    }
};

// ---------------------------------------------------------------------------
// Storage engine
// ---------------------------------------------------------------------------

// write column family record: either PUT(start_ts) at commit_ts,
// or a ROLLBACK(start_ts) marker (stored at map key == start_ts).
struct WriteRec {
    uint64_t start_ts = 0;  // data version this record points at
    bool rollback = false;
};

struct DataRec {
    uint64_t start_ts = 0;
    int64_t value = 0;
};

struct LockRec {
    uint64_t start_ts = 0;
    std::string primary;
    uint64_t deadline = 0;  // logical clock (now_ms) expiry instant
};

struct KeyCell {
    std::map<uint64_t, WriteRec> writes;  // keyed by commit/rollback timestamp
    std::map<uint64_t, DataRec> datas;    // keyed by start_ts
    std::unique_ptr<LockRec> lock;        // at most one pending lock per key
};

struct Shard {
    std::mutex mu;
    std::unordered_map<std::string, KeyCell> cells;
};

enum class PrewriteResult { OK, CONFLICT, LOCKED, ABORTED };
enum class CommitResult { OK, ABORTED };

class Engine {
public:
    Engine(uint64_t num_shards, uint64_t ttl)
        : shards_(num_shards == 0 ? 1 : num_shards), ttl_(ttl) {}

    uint64_t num_shards() const { return shards_.size(); }
    uint64_t ttl() const { return ttl_; }
    uint64_t tso() const { return tso_.load(std::memory_order_acquire); }
    uint64_t now_ms() const { return now_ms_.load(std::memory_order_acquire); }
    uint64_t roll_forwards() const {
        return roll_forwards_.load(std::memory_order_acquire);
    }
    uint64_t roll_backs() const {
        return roll_backs_.load(std::memory_order_acquire);
    }

    uint64_t alloc_ts() {
        return tso_.fetch_add(1, std::memory_order_acq_rel) + 1;
    }

    void tick(uint64_t delta) {
        now_ms_.fetch_add(delta, std::memory_order_acq_rel);
    }

    uint64_t shard_of(const std::string& key) const {
        return fnv1a64(key) % shards_.size();
    }

    // Committed initial bootstrap value (uses its own fresh timestamp).
    void put_initial(const std::string& key, int64_t value) {
        uint64_t ts = alloc_ts();
        auto guards = lock_shards({shard_of(key)});
        KeyCell& cell = cell_of(key);
        cell.writes.emplace(ts, WriteRec{ts, false});
        cell.datas.emplace(ts, DataRec{ts, value});
    }

    // Phase 1 of 2PC.  `writes` is the full write set; `primary` must be one
    // of its keys.  On failure nothing is installed anywhere (atomic all-or-
    // nothing prewrite).  Expired locks encountered are self-healed first.
    PrewriteResult prewrite(const std::map<std::string, int64_t>& writes,
                            const std::string& primary, uint64_t start_ts) {
        std::vector<uint64_t> sids;
        sids.reserve(writes.size());
        for (const auto& e : writes) sids.push_back(shard_of(e.first));
        sort_dedup(sids);

        // Lazy recovery pass: any expired orphan lock blocking these keys is
        // resolved through primary arbitration before we acquire anything.
        // Prewrite-driven healing is stricter than read-driven healing: if a
        // key is already owned by a different live transaction, the stale
        // lock is simply left for that owner's own lifecycle.
        for (const auto& e : writes) heal_for_prewrite(e.first);

        for (int attempt = 0; attempt < 4; ++attempt) {
            auto guards = lock_shards(sids);
            bool must_retry = false;

            for (const auto& e : writes) {
                KeyCell& cell = cell_of(e.first);

                if (cell.lock) {
                    if (now_ms() >= cell.lock->deadline) {
                        // An expired lock appeared concurrently; heal & retry.
                        must_retry = true;
                        break;
                    }
                    return PrewriteResult::LOCKED;  // another live txn
                }

                // Write-write conflict: a committed version newer than our
                // snapshot would be overwritten (lost-update protection).
                for (auto it = cell.writes.lower_bound(start_ts);
                     it != cell.writes.end(); ++it) {
                    if (!it->second.rollback) {
                        return PrewriteResult::CONFLICT;
                    }
                }

                // This transaction was already rolled back via its primary.
                auto rb = cell.writes.find(start_ts);
                if (rb != cell.writes.end() && rb->second.rollback) {
                    return PrewriteResult::ABORTED;
                }
            }
            if (must_retry) continue;

            // All checks passed: install data versions and primary/secondary
            // locks together while every involved shard is held.
            uint64_t deadline = now_ms() + ttl_;
            for (const auto& e : writes) {
                KeyCell& cell = cell_of(e.first);
                cell.datas.emplace(start_ts, DataRec{start_ts, e.second});
                cell.lock.reset(new LockRec{start_ts, primary, deadline});
            }
            return PrewriteResult::OK;
        }
        return PrewriteResult::LOCKED;
    }

    // Phase 2a: commit the primary row.  This is the transaction's decision
    // point; once it succeeds the transaction is logically committed even if
    // every secondary commit is interrupted by a crash.
    CommitResult commit_primary(const std::string& primary, uint64_t start_ts,
                                uint64_t& commit_ts_out) {
        auto guards = lock_shards({shard_of(primary)});
        KeyCell& cell = cell_of(primary);

        for (const auto& e : cell.writes) {
            if (e.second.start_ts == start_ts && !e.second.rollback) {
                commit_ts_out = e.first;  // idempotent re-drive
                return CommitResult::OK;
            }
        }
        auto rb = cell.writes.find(start_ts);
        if (rb != cell.writes.end() && rb->second.rollback) {
            return CommitResult::ABORTED;
        }
        if (!cell.lock || cell.lock->start_ts != start_ts) {
            return CommitResult::ABORTED;
        }
        if (now_ms() >= cell.lock->deadline) {
            // TTL elapsed before the primary decision: the transaction dies.
            cell.writes.emplace(start_ts,
                                WriteRec{start_ts, true});
            cell.datas.erase(start_ts);
            cell.lock.reset();
            roll_backs_.fetch_add(1, std::memory_order_acq_rel);
            return CommitResult::ABORTED;
        }

        uint64_t cts = alloc_ts();
        cell.writes.emplace(cts, WriteRec{start_ts, false});
        cell.lock.reset();
        commit_ts_out = cts;
        return CommitResult::OK;
    }

    // Phase 2b: convert one secondary lock into a committed write at the
    // transaction's commit timestamp.  Idempotent and safe to re-drive after
    // a crash; a primary decision to commit always wins over lock expiry.
    CommitResult commit_secondary(const std::string& key, uint64_t start_ts,
                                  uint64_t commit_ts) {
        auto guards = lock_shards({shard_of(key)});
        KeyCell& cell = cell_of(key);

        for (const auto& e : cell.writes) {
            if (e.second.start_ts == start_ts) {
                return e.second.rollback ? CommitResult::ABORTED
                                         : CommitResult::OK;
            }
        }
        if (!cell.lock || cell.lock->start_ts != start_ts) {
            return CommitResult::ABORTED;
        }
        cell.writes.emplace(commit_ts,
                            WriteRec{start_ts, false});
        cell.lock.reset();
        return CommitResult::OK;
    }

    // Snapshot read at read_ts.  Returns false when a lock visible to this
    // snapshot (start_ts <= read_ts) is still unexpired (caller reports
    // LOCKED).  A visible but expired lock is healed inline.  A lock belonging
    // to a transaction younger than the snapshot is invisible to it and must
    // be ignored so the snapshot keeps observing the old committed version.
    // Read-your-writes is handled by the caller.
    bool read_at(const std::string& key, uint64_t read_ts, int64_t& value,
                 bool& found) {
        for (int attempt = 0; attempt < 8; ++attempt) {
            {
                auto guards = lock_shards({shard_of(key)});
                KeyCell& cell = cell_of(key);

                if (cell.lock && cell.lock->start_ts <= read_ts) {
                    if (now_ms() < cell.lock->deadline) {
                        return false;  // visible, still live: LOCKED
                    }
                    // Visible and expired: recover below, then re-read.
                } else {
                    // No lock, or only a younger (invisible) lock exists.
                    return pick_version(cell, read_ts, value, found);
                }
            }
            // Expired visible lock: run lazy recovery outside the shard
            // guard to avoid cross-shard lock-ordering deadlocks, then retry.
            heal_if_expired(key);
        }
        // Defensive fallback; the loop normally resolves after one heal.
        auto guards = lock_shards({shard_of(key)});
        KeyCell& cell = cell_of(key);
        if (cell.lock && cell.lock->start_ts <= read_ts &&
            now_ms() < cell.lock->deadline) {
            return false;
        }
        return pick_version(cell, read_ts, value, found);
    }

    // Bench fault injection: simulate a dead client by expiring every lock of
    // one transaction immediately (equivalent to CRASH_TX + TTL elapsing).
    void expire_tx_locks(const std::vector<std::string>& keys,
                         uint64_t start_ts) {
        std::vector<uint64_t> sids;
        sids.reserve(keys.size());
        for (const auto& k : keys) sids.push_back(shard_of(k));
        sort_dedup(sids);
        auto guards = lock_shards(sids);
        for (const auto& k : keys) {
            KeyCell& cell = cell_of(k);
            if (cell.lock && cell.lock->start_ts == start_ts) {
                cell.lock->deadline = 0;
            }
        }
    }

private:
    std::vector<Shard> shards_;
    uint64_t ttl_;
    std::atomic<uint64_t> tso_{0};
    std::atomic<uint64_t> now_ms_{0};
    std::atomic<uint64_t> roll_forwards_{0};
    std::atomic<uint64_t> roll_backs_{0};

    static void sort_dedup(std::vector<uint64_t>& v) {
        std::sort(v.begin(), v.end());
        v.erase(std::unique(v.begin(), v.end()), v.end());
    }

    // Acquire shard locks in global shard order: the only multi-shard lock
    // acquisition rule in the engine, which makes deadlocks impossible.
    std::vector<std::unique_lock<std::mutex>> lock_shards(
        const std::vector<uint64_t>& sorted_ids) {
        std::vector<std::unique_lock<std::mutex>> guards;
        guards.reserve(sorted_ids.size());
        for (uint64_t id : sorted_ids) {
            guards.emplace_back(shards_[id].mu);
        }
        return guards;
    }

    // Must be called with the key's shard lock held.
    KeyCell& cell_of(const std::string& key) {
        Shard& sh = shards_[shard_of(key)];
        auto it = sh.cells.find(key);
        if (it == sh.cells.end()) {
            return sh.cells.emplace(key, KeyCell{}).first->second;
        }
        return it->second;
    }

    // Newest PUT with commit_ts <= read_ts; ROLLBACK markers are skipped.
    static bool pick_version(const KeyCell& cell, uint64_t read_ts,
                             int64_t& value, bool& found) {
        for (auto it = cell.writes.upper_bound(read_ts);
             it != cell.writes.begin();) {
            --it;
            if (it->second.rollback) continue;
            auto d = cell.datas.find(it->second.start_ts);
            if (d != cell.datas.end()) {
                value = d->second.value;
                found = true;
                return true;
            }
        }
        value = 0;
        found = false;
        return true;
    }

    // Prewrite entry point to lazy recovery: heals an expired lock but never
    // disturbs a key currently owned by a different transaction's live lock.
    void heal_for_prewrite(const std::string& key) {
        bool is_expired = false;
        {
            auto guards = lock_shards({shard_of(key)});
            KeyCell& cell = cell_of(key);
            if (cell.lock) is_expired = now_ms() >= cell.lock->deadline;
        }
        if (is_expired) heal_if_expired(key);
    }

    // Lazy orphan-lock recovery.  Resolves the key only when its lock has
    // expired; never blocks on a live lock.  No shard lock is held on entry.
    // Every mutation re-checks that the lock still belongs to the same
    // transaction: a younger live lock on the same key makes the stale lock
    // unresolvable here (the key owner moved on), so we simply yield.
    void heal_if_expired(const std::string& key) {
        for (int attempt = 0; attempt < 4; ++attempt) {
            LockRec snapshot;
            {
                auto guards = lock_shards({shard_of(key)});
                KeyCell& cell = cell_of(key);
                if (!cell.lock) return;
                if (now_ms() < cell.lock->deadline) return;  // still live
                snapshot = *cell.lock;
            }

            if (snapshot.primary == key) {
                // Primary lock expired with no commit record: roll back.
                auto guards = lock_shards({shard_of(key)});
                KeyCell& cell = cell_of(key);
                if (!cell.lock ||
                    cell.lock->start_ts != snapshot.start_ts ||
                    cell.lock->primary != snapshot.primary) {
                    return;  // resolved concurrently or a younger owner
                }
                cell.writes.emplace(
                    snapshot.start_ts,
                    WriteRec{snapshot.start_ts, true});
                cell.datas.erase(snapshot.start_ts);
                cell.lock.reset();
                roll_backs_.fetch_add(1, std::memory_order_acq_rel);
                return;
            }

            // Secondary lock: arbitrate via the primary's current state.
            bool committed = false;
            uint64_t commit_ts = 0;
            bool primary_owned_by_younger = false;
            {
                auto pg = lock_shards({shard_of(snapshot.primary)});
                KeyCell& pcell = cell_of(snapshot.primary);
                if (pcell.lock &&
                    pcell.lock->start_ts != snapshot.start_ts) {
                    // The primary key moved on to a younger transaction.
                    primary_owned_by_younger = true;
                }
                // Historical commit/rollback records survive regardless of
                // the primary's current lock, so check them first.
                for (const auto& e : pcell.writes) {
                    if (e.second.start_ts != snapshot.start_ts) continue;
                    if (e.second.rollback) {
                        // Primary decision was abort: secondary rolls back.
                    } else {
                        committed = true;
                        commit_ts = e.first;
                    }
                }
                if (!committed) {
                    if (primary_owned_by_younger) {
                        // No decision record and the primary now belongs to a
                        // different live transaction: we cannot arbitrate the
                        // stale txn through this key, so leave its secondary
                        // locks untouched for now.  This is safe because the
                        // younger primary owner's own records remain intact.
                        return;
                    }
                    // Primary never decided.  Its lock has expired by the
                    // same deadline; abort the transaction and register the
                    // primary ROLLBACK marker.  A vanished lock leaves the
                    // marker behind so late prewrites still abort cleanly.
                    if (!pcell.lock ||
                        pcell.lock->start_ts == snapshot.start_ts) {
                        pcell.writes.emplace(
                            snapshot.start_ts,
                            WriteRec{snapshot.start_ts, true});
                        if (pcell.lock &&
                            pcell.lock->start_ts == snapshot.start_ts) {
                            pcell.datas.erase(snapshot.start_ts);
                            pcell.lock.reset();
                        }
                        roll_backs_.fetch_add(1, std::memory_order_acq_rel);
                    }
                }
            }

            // Resolve the secondary according to the arbitration result.
            auto sg = lock_shards({shard_of(key)});
            KeyCell& scell = cell_of(key);
            // Bail if the key no longer carries this exact lock: a younger
            // transaction may own it now, and overwriting would corrupt that
            // transaction's lock and buffered data version.
            if (!scell.lock || scell.lock->start_ts != snapshot.start_ts ||
                scell.lock->primary != snapshot.primary) {
                return;
            }
            if (committed) {
                scell.writes.emplace(
                    commit_ts,
                    WriteRec{snapshot.start_ts, false});
                scell.lock.reset();
                roll_forwards_.fetch_add(1, std::memory_order_acq_rel);
            } else {
                scell.writes.emplace(
                    snapshot.start_ts,
                    WriteRec{snapshot.start_ts, true});
                scell.datas.erase(snapshot.start_ts);
                scell.lock.reset();
                roll_backs_.fetch_add(1, std::memory_order_acq_rel);
            }
            return;
        }
    }
};

// ---------------------------------------------------------------------------
// Script runner
// ---------------------------------------------------------------------------

int print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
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

enum class TxState { ACTIVE, PREWRITTEN, PRIMARY_DONE, CRASHED };

struct ScriptTx {
    uint64_t start_ts = 0;
    std::map<std::string, int64_t> buf;
    std::string primary;
    uint64_t commit_ts = 0;
    TxState state = TxState::ACTIVE;
};

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return print_invalid();

    bool initialized = false;
    std::unique_ptr<Engine> eng;
    std::map<std::string, ScriptTx> txns;
    std::vector<std::string> toks;

    while (next_tokens(in, toks)) {
        const std::string& op = toks[0];

        if (op == "INIT") {
            if (toks.size() != 3) return print_invalid();
            uint64_t ns = 0, ttl = 0;
            if (!parse_u64(toks[1], ns) || !parse_u64(toks[2], ttl) ||
                ns == 0 || ttl == 0) {
                return print_invalid();
            }
            initialized = true;
            // Script mode keeps the full multi-version history.
            eng.reset(new Engine(ns, ttl));
            txns.clear();
            std::cout << "{\"op\":\"init\",\"ok\":true,\"shards\":" << ns
                      << ",\"ttl\":" << ttl << "}\n";
        } else if (op == "PUT_INIT") {
            if (!initialized || toks.size() != 3) return print_invalid();
            int64_t v = 0;
            if (!parse_i64(toks[2], v)) return print_invalid();
            eng->put_initial(toks[1], v);
            std::cout << "{\"op\":\"put_init\",\"ok\":true,\"key\":\""
                      << json_escape(toks[1]) << "\",\"value\":" << v
                      << "}\n";
        } else if (op == "TICK") {
            if (!initialized || toks.size() != 2) return print_invalid();
            uint64_t dt = 0;
            if (!parse_u64(toks[1], dt)) return print_invalid();
            eng->tick(dt);
            std::cout << "{\"op\":\"tick\",\"ok\":true,\"now\":"
                      << eng->now_ms() << "}\n";
        } else if (op == "BEGIN") {
            if (!initialized || toks.size() != 2 || txns.count(toks[1])) {
                return print_invalid();
            }
            ScriptTx tx;
            tx.start_ts = eng->alloc_ts();
            txns.emplace(toks[1], std::move(tx));
            std::cout << "{\"op\":\"begin\",\"ok\":true,\"tx\":\""
                      << json_escape(toks[1]) << "\",\"start_ts\":"
                      << txns[toks[1]].start_ts << "}\n";
        } else if (op == "GET") {
            if (!initialized || toks.size() != 3 || !txns.count(toks[1])) {
                return print_invalid();
            }
            ScriptTx& tx = txns[toks[1]];
            if (tx.state == TxState::CRASHED) return print_invalid();
            // Read-your-writes: buffered own writes win over the snapshot.
            auto own = tx.buf.find(toks[2]);
            if (own != tx.buf.end()) {
                std::cout << "{\"op\":\"get\",\"ok\":true,\"tx\":\""
                          << json_escape(toks[1]) << "\",\"key\":\""
                          << json_escape(toks[2])
                          << "\",\"found\":true,\"value\":" << own->second
                          << "}\n";
                continue;
            }
            int64_t value = 0;
            bool found = false;
            if (!eng->read_at(toks[2], tx.start_ts, value, found)) {
                std::cout << "{\"op\":\"get\",\"ok\":false,\"tx\":\""
                          << json_escape(toks[1]) << "\",\"key\":\""
                          << json_escape(toks[2])
                          << "\",\"error\":\"LOCKED\"}\n";
            } else {
                std::cout << "{\"op\":\"get\",\"ok\":true,\"tx\":\""
                          << json_escape(toks[1]) << "\",\"key\":\""
                          << json_escape(toks[2]) << "\",\"found\":"
                          << (found ? "true" : "false")
                          << ",\"value\":" << value << "}\n";
            }
        } else if (op == "SET") {
            if (!initialized || toks.size() != 4 || !txns.count(toks[1])) {
                return print_invalid();
            }
            ScriptTx& tx = txns[toks[1]];
            if (tx.state != TxState::ACTIVE) return print_invalid();
            int64_t v = 0;
            if (!parse_i64(toks[3], v)) return print_invalid();
            tx.buf[toks[2]] = v;
            std::cout << "{\"op\":\"set\",\"ok\":true,\"tx\":\""
                      << json_escape(toks[1]) << "\",\"key\":\""
                      << json_escape(toks[2]) << "\"}\n";
        } else if (op == "PREWRITE") {
            if (!initialized || toks.size() != 3 || !txns.count(toks[1])) {
                return print_invalid();
            }
            ScriptTx& tx = txns[toks[1]];
            if (tx.state != TxState::ACTIVE || tx.buf.empty() ||
                !tx.buf.count(toks[2])) {
                return print_invalid();
            }
            tx.primary = toks[2];
            PrewriteResult pr = eng->prewrite(tx.buf, tx.primary, tx.start_ts);
            if (pr == PrewriteResult::OK) {
                tx.state = TxState::PREWRITTEN;
                std::cout << "{\"op\":\"prewrite\",\"ok\":true,\"tx\":\""
                          << json_escape(toks[1]) << "\",\"primary\":\""
                          << json_escape(tx.primary) << "\"}\n";
            } else {
                const char* err = pr == PrewriteResult::CONFLICT ? "CONFLICT"
                                : pr == PrewriteResult::ABORTED  ? "ABORTED"
                                                                 : "LOCKED";
                std::cout << "{\"op\":\"prewrite\",\"ok\":false,\"tx\":\""
                          << json_escape(toks[1]) << "\",\"error\":\"" << err
                          << "\"}\n";
            }
        } else if (op == "COMMIT_PRIMARY") {
            if (!initialized || toks.size() != 2 || !txns.count(toks[1])) {
                return print_invalid();
            }
            ScriptTx& tx = txns[toks[1]];
            if (tx.state != TxState::PREWRITTEN) return print_invalid();
            uint64_t cts = 0;
            CommitResult cr =
                eng->commit_primary(tx.primary, tx.start_ts, cts);
            if (cr == CommitResult::OK) {
                tx.state = TxState::PRIMARY_DONE;
                tx.commit_ts = cts;
                std::cout << "{\"op\":\"commit_primary\",\"ok\":true,\"tx\":\""
                          << json_escape(toks[1])
                          << "\",\"commit_ts\":" << cts << "}\n";
            } else {
                std::cout << "{\"op\":\"commit_primary\",\"ok\":false,\"tx\":\""
                          << json_escape(toks[1])
                          << "\",\"error\":\"ABORTED\"}\n";
            }
        } else if (op == "COMMIT_SECONDARY") {
            if (!initialized || toks.size() != 3 || !txns.count(toks[1])) {
                return print_invalid();
            }
            ScriptTx& tx = txns[toks[1]];
            if (tx.state != TxState::PRIMARY_DONE ||
                !tx.buf.count(toks[2]) || toks[2] == tx.primary) {
                return print_invalid();
            }
            CommitResult cr =
                eng->commit_secondary(toks[2], tx.start_ts, tx.commit_ts);
            if (cr == CommitResult::OK) {
                std::cout << "{\"op\":\"commit_secondary\",\"ok\":true,\"tx\":\""
                          << json_escape(toks[1]) << "\",\"key\":\""
                          << json_escape(toks[2]) << "\"}\n";
            } else {
                std::cout << "{\"op\":\"commit_secondary\",\"ok\":false,\"tx\":\""
                          << json_escape(toks[1]) << "\",\"key\":\""
                          << json_escape(toks[2])
                          << "\",\"error\":\"ABORTED\"}\n";
            }
        } else if (op == "COMMIT") {
            if (!initialized || toks.size() != 3 || !txns.count(toks[1])) {
                return print_invalid();
            }
            ScriptTx& tx = txns[toks[1]];
            if (tx.state != TxState::ACTIVE || tx.buf.empty() ||
                !tx.buf.count(toks[2])) {
                return print_invalid();
            }
            tx.primary = toks[2];
            PrewriteResult pr = eng->prewrite(tx.buf, tx.primary, tx.start_ts);
            if (pr != PrewriteResult::OK) {
                const char* err = pr == PrewriteResult::CONFLICT ? "CONFLICT"
                                : pr == PrewriteResult::ABORTED  ? "ABORTED"
                                                                 : "LOCKED";
                std::cout << "{\"op\":\"commit\",\"ok\":false,\"tx\":\""
                          << json_escape(toks[1]) << "\",\"error\":\"" << err
                          << "\"}\n";
                continue;
            }
            tx.state = TxState::PREWRITTEN;
            uint64_t cts = 0;
            CommitResult cr =
                eng->commit_primary(tx.primary, tx.start_ts, cts);
            if (cr != CommitResult::OK) {
                std::cout << "{\"op\":\"commit\",\"ok\":false,\"tx\":\""
                          << json_escape(toks[1])
                          << "\",\"error\":\"ABORTED\"}\n";
                continue;
            }
            tx.state = TxState::PRIMARY_DONE;
            tx.commit_ts = cts;
            bool all_ok = true;
            for (const auto& e : tx.buf) {
                if (e.first == tx.primary) continue;
                if (eng->commit_secondary(e.first, tx.start_ts, cts) !=
                    CommitResult::OK) {
                    all_ok = false;
                }
            }
            std::cout << "{\"op\":\"commit\",\"ok\":"
                      << (all_ok ? "true" : "false") << ",\"tx\":\""
                      << json_escape(toks[1]) << "\",\"commit_ts\":" << cts
                      << "}\n";
        } else if (op == "CRASH_TX") {
            if (!initialized || toks.size() != 2 || !txns.count(toks[1])) {
                return print_invalid();
            }
            txns[toks[1]].state = TxState::CRASHED;
            std::cout << "{\"op\":\"crash_tx\",\"ok\":true,\"tx\":\""
                      << json_escape(toks[1]) << "\"}\n";
        } else if (op == "READ_SNAP") {
            if (!initialized || toks.size() != 2) return print_invalid();
            int64_t value = 0;
            bool found = false;
            if (!eng->read_at(toks[1], eng->tso(), value, found)) {
                std::cout << "{\"op\":\"read_snap\",\"ok\":false,\"key\":\""
                          << json_escape(toks[1])
                          << "\",\"error\":\"LOCKED\"}\n";
            } else {
                std::cout << "{\"op\":\"read_snap\",\"ok\":true,\"key\":\""
                          << json_escape(toks[1]) << "\",\"found\":"
                          << (found ? "true" : "false")
                          << ",\"value\":" << value << "}\n";
            }
        } else if (op == "AUDIT_SUM") {
            if (!initialized || toks.size() != 3) return print_invalid();
            uint64_t cnt = 0;
            if (!parse_u64(toks[2], cnt) || cnt == 0) return print_invalid();
            uint64_t rts = eng->tso();
            int64_t sum = 0;
            bool locked = false;
            for (uint64_t i = 0; i < cnt; ++i) {
                std::string k = toks[1] + std::to_string(i);
                int64_t value = 0;
                bool found = false;
                if (!eng->read_at(k, rts, value, found)) {
                    locked = true;
                    break;
                }
                if (found) sum += value;
            }
            if (locked) {
                std::cout << "{\"op\":\"audit_sum\",\"ok\":false,\"error\":"
                             "\"LOCKED\"}\n";
            } else {
                std::cout << "{\"op\":\"audit_sum\",\"ok\":true,\"sum\":" << sum
                          << ",\"roll_forwards\":" << eng->roll_forwards()
                          << ",\"roll_backs\":" << eng->roll_backs() << "}\n";
            }
        } else {
            return print_invalid();
        }
    }
    return 0;
}

// ---------------------------------------------------------------------------
// Benchmark: 16 shards, 8 concurrent transfer clients, 40k cross-shard
// transfers, with crash/expiry injection and concurrent snapshot readers.
// ---------------------------------------------------------------------------

double peak_rss_mib() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0.0;
#if defined(__APPLE__)
    return static_cast<double>(ru.ru_maxrss) / (1024.0 * 1024.0);  // bytes
#else
    return static_cast<double>(ru.ru_maxrss) / 1024.0;              // KiB
#endif
}

int run_bench() {
    const uint64_t kShards = 16;
    const uint64_t kKeys = 256;
    const uint64_t kTarget = 40000;
    const uint64_t kWorkers = 8;
    const uint64_t kReaders = 4;
    const uint64_t kTtl = 50;
    const int64_t kInitial = 1000;

    Engine eng(kShards, kTtl);  // full multi-version history, no background GC
    std::vector<std::string> keys;
    keys.reserve(kKeys);
    for (uint64_t i = 0; i < kKeys; ++i) {
        keys.push_back("k" + std::to_string(i));
        eng.put_initial(keys.back(), kInitial);
    }
    const int64_t initial_total = static_cast<int64_t>(kKeys) * kInitial;

    // Deterministic seed: one transaction dead after its primary committed
    // (guarantees a roll-forward), one dead before any decision (guarantees a
    // roll-back).  Both conserve the global balance.
    {
        uint64_t st = eng.alloc_ts();
        std::map<std::string, int64_t> ws = {
            {keys[0], kInitial - 100}, {keys[1], kInitial + 100}};
        if (eng.prewrite(ws, keys[0], st) != PrewriteResult::OK) return 1;
        uint64_t cts = 0;
        if (eng.commit_primary(keys[0], st, cts) != CommitResult::OK) return 1;
        eng.tick(kTtl + 10);  // secondary lock now orphaned and expired
    }
    {
        uint64_t st = eng.alloc_ts();
        std::map<std::string, int64_t> ws = {
            {keys[2], kInitial - 50}, {keys[3], kInitial + 50}};
        if (eng.prewrite(ws, keys[2], st) != PrewriteResult::OK) return 1;
        eng.tick(kTtl + 10);  // both locks orphaned and expired
    }

    std::atomic<uint64_t> done{0};
    std::atomic<uint64_t> attempts{0};
    std::atomic<uint64_t> torn_reads{0};

    auto worker = [&](uint64_t seed) {
        Rng rng(seed);
        while (done.load(std::memory_order_acquire) < kTarget) {
            uint64_t ia = rng.next() % kKeys;
            uint64_t ib = rng.next() % kKeys;
            if (ia == ib) ib = (ib + 1) % kKeys;
            const std::string& ka = keys[ia];
            const std::string& kb = keys[ib];

            uint64_t start_ts = eng.alloc_ts();
            int64_t va = 0, vb = 0;
            bool fa = false, fb = false;
            if (!eng.read_at(ka, start_ts, va, fa) ||
                !eng.read_at(kb, start_ts, vb, fb)) {
                std::this_thread::yield();  // live lock: retry with new ts
                continue;
            }
            int64_t amount = 1 + static_cast<int64_t>(rng.next() % 49);
            if (va < amount + 1) continue;  // keep balances strictly positive

            std::map<std::string, int64_t> ws;
            ws.emplace(ka, va - amount);
            ws.emplace(kb, vb + amount);
            const std::string& primary = (ka < kb ? ka : kb);

            attempts.fetch_add(1, std::memory_order_acq_rel);
            PrewriteResult pr = eng.prewrite(ws, primary, start_ts);
            if (pr != PrewriteResult::OK) continue;  // conflict/locked: retry

            uint64_t dice = rng.next() % 100;
            std::vector<std::string> wkeys;
            wkeys.reserve(ws.size());
            for (const auto& e : ws) wkeys.push_back(e.first);

            if (dice < 6) {
                // Client dies after prewrite: orphan locks expire; a later
                // reader must roll the whole transaction back.
                eng.expire_tx_locks(wkeys, start_ts);
                continue;
            }

            uint64_t cts = 0;
            if (eng.commit_primary(primary, start_ts, cts) !=
                CommitResult::OK) {
                continue;  // primary TTL race: transaction aborted
            }

            if (dice < 12) {
                // Client dies after the primary decision: the transaction is
                // logically committed; later readers must roll it forward.
                eng.expire_tx_locks(wkeys, start_ts);
                continue;
            }

            for (const auto& e : ws) {
                if (e.first == primary) continue;
                eng.commit_secondary(e.first, start_ts, cts);
            }
            done.fetch_add(1, std::memory_order_acq_rel);
        }
    };

    auto reader = [&](uint64_t seed) {
        Rng rng(seed);
        while (done.load(std::memory_order_acquire) < kTarget) {
            uint64_t rts = eng.tso();
            const std::string& k = keys[rng.next() % kKeys];
            int64_t v = 0;
            bool found = false;
            eng.read_at(k, rts, v, found);

            if (rng.next() % 64 == 0) {
                // Whole-snapshot audit at one fixed timestamp: a committed
                // transfer must show both legs or neither, otherwise the
                // global sum cannot conserve.
                int64_t total = 0;
                bool blocked = false;
                for (uint64_t i = 0; i < kKeys; ++i) {
                    int64_t val = 0;
                    bool f = false;
                    if (!eng.read_at(keys[i], rts, val, f)) {
                        blocked = true;
                        break;
                    }
                    if (f) total += val;
                }
                if (!blocked && total != initial_total) {
                    torn_reads.fetch_add(1, std::memory_order_acq_rel);
                }
            }
        }
    };

    auto t0 = std::chrono::steady_clock::now();
    std::vector<std::thread> pool;
    pool.reserve(kWorkers + kReaders);
    for (uint64_t i = 0; i < kWorkers; ++i) {
        pool.emplace_back(worker, 0x1234567ULL + i * 0x9e3779b97f4a7c15ULL);
    }
    for (uint64_t i = 0; i < kReaders; ++i) {
        pool.emplace_back(reader, 0xabcdef01ULL + i * 0xd1b54a32d192ed03ULL);
    }
    for (auto& t : pool) t.join();

    // Final reconciliation: every orphan must already have been healed by the
    // readers/workers; resolve any straggler and verify strict conservation.
    int64_t final_total = 0;
    bool final_locked = false;
    for (int pass = 0; pass < 4; ++pass) {
        final_total = 0;
        final_locked = false;
        uint64_t rts = eng.tso();
        for (uint64_t i = 0; i < kKeys; ++i) {
            int64_t val = 0;
            bool f = false;
            if (!eng.read_at(keys[i], rts, val, f)) {
                final_locked = true;
                break;
            }
            if (f) final_total += val;
        }
        if (!final_locked) break;
    }
    auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    double rss = peak_rss_mib();

    bool conserved = !final_locked && final_total == initial_total;
    bool ok = done.load() >= kTarget && conserved &&
              torn_reads.load() == 0 && eng.roll_forwards() > 0 &&
              eng.roll_backs() > 0 && seconds <= 0.65 && rss <= 64.0;

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"shards\":" << kShards
              << ",\"txns\":" << done.load()
              << ",\"attempts\":" << attempts.load()
              << ",\"conserved\":" << (conserved ? "true" : "false")
              << ",\"torn_reads\":" << torn_reads.load()
              << ",\"roll_forwards\":" << eng.roll_forwards()
              << ",\"roll_backs\":" << eng.roll_backs()
              << ",\"seconds\":" << seconds
              << ",\"peak_rss_mib\":" << rss << "}\n";
    return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    std::cerr << "usage: percolator run <case.txt> | bench\n";
    return 2;
}




