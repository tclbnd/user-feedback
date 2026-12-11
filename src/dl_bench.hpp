#pragma once

#include "dl_engine.hpp"

#include <chrono>
#include <iomanip>
#include <sstream>
#include <sys/resource.h>

namespace dl {

constexpr int BENCH_N = 300;   // nodes in the bidirectional chain
constexpr int BENCH_U = 500;   // users
constexpr int BENCH_R = 8;     // roles
constexpr int BENCH_P = 6;     // permissions per role

// Generates the documented 3-stratum program:
//   stratum 0: 1,900+ facts, positive transitive closure, bidirectional
//               intersection and multi-condition permission joins;
//   stratum 1: first negation complement sets;
//   stratum 2: second negation layer over the complements.
inline std::string makeBenchSource() {
    std::string b;
    b.reserve(200000);
    auto add = [&](const std::string& line) {
        b += line;
        b.push_back('\n');
    };
    auto num = [](int x) { return std::to_string(x); };

    add("# built-in stratified datalog stress program");

    // ---- base facts: nodes + bidirectional chain edges ----
    for (int i = 0; i < BENCH_N; ++i)
        add("FACT node(" + num(i) + ").");
    for (int i = 0; i + 1 < BENCH_N; ++i) {
        add("FACT edge(" + num(i) + "," + num(i + 1) + ").");
        add("FACT edge(" + num(i + 1) + "," + num(i) + ").");
    }

    // ---- permission / call-audit facts with string constants ----
    for (int u = 0; u < BENCH_U; ++u)
        add("FACT user(" + num(u) + ").");
    for (int u = 0; u < BENCH_U; ++u) {
        int r = u % BENCH_R;
        add("FACT has_role(" + num(u) + ",\"r" + num(r) + "\").");
    }
    for (int r = 0; r < BENCH_R; ++r) {
        for (int p = 0; p < BENCH_P; ++p) {
            add("FACT role_perm(\"r" + num(r) + "\",\"p" + num(p) + "\").");
        }
        add("FACT role_perm(\"r" + num(r) + "\",\"audit\").");
    }
    add("FACT role_perm(\"r0\",\"admin\").");

    // ---- stratum 0: positive recursion + joins ----
    add("RULE reach(X, Y) :- edge(X, Y).");
    add("RULE reach(X, Z) :- edge(X, Y), reach(Y, Z).");
    add("RULE mutual(X, Y) :- reach(X, Y), reach(Y, X).");
    add("RULE reachable(X) :- reach(X, _).");
    add("RULE trusted_user(U) :- user(U), has_role(U, R), role_perm(R, \"admin\").");
    add("RULE trusted_node(X) :- node(X), trusted_user(X).");

    // ---- stratum 1: first negation complement layer ----
    add("RULE unreachable(X) :- node(X), NOT reachable(X).");
    add("RULE risk_set(X) :- node(X), NOT trusted_node(X).");

    // ---- stratum 2: second negation layer over stratum-1 sets ----
    add("RULE quarantine(X) :- node(X), NOT unreachable(X), NOT risk_set(X).");

    add("QUERY reachable");
    add("QUERY unreachable");
    add("QUERY risk_set");
    add("QUERY quarantine");
    return b;
}

inline uint64_t peakRssBytes() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#if defined(__APPLE__)
    return static_cast<uint64_t>(ru.ru_maxrss); // bytes on Darwin
#else
    return static_cast<uint64_t>(ru.ru_maxrss) * 1024ULL; // KiB -> bytes
#endif
}

inline std::unordered_set<std::string> unaryValueSet(const Engine& eng,
                                                     const Plan& plan,
                                                     const char* pred) {
    std::unordered_set<std::string> out;
    int pid = plan.schema.pid(pred);
    if (pid < 0) return out;
    const Relation& r = eng.rels[pid];
    std::vector<uint32_t> order = sortRows(r, eng.pool);
    for (uint32_t rr : order) {
        StrSink s;
        writeRVal(s, r.row(rr)[0], eng.pool);
        out.insert(std::move(s.s));
    }
    return out;
}

// Complement identity: A and B are disjoint and partition all.
inline bool partitionIdentity(const std::unordered_set<std::string>& all,
                              const std::unordered_set<std::string>& a,
                              const std::unordered_set<std::string>& b) {
    if (a.size() + b.size() != all.size()) return false;
    for (const auto& x : a) {
        if (!all.count(x) || b.count(x)) return false;
    }
    for (const auto& x : b) {
        if (!all.count(x) || a.count(x)) return false;
    }
    for (const auto& x : all) {
        if (!a.count(x) && !b.count(x)) return false;
    }
    return true;
}

inline bool benchComplementOk(const Engine& eng, const Plan& plan) {
    auto node = unaryValueSet(eng, plan, "node");
    auto reachable = unaryValueSet(eng, plan, "reachable");
    auto unreachable = unaryValueSet(eng, plan, "unreachable");
    auto trusted = unaryValueSet(eng, plan, "trusted_node");
    auto risk = unaryValueSet(eng, plan, "risk_set");
    auto quarantine = unaryValueSet(eng, plan, "quarantine");
    if (!partitionIdentity(node, reachable, unreachable)) return false;
    if (!partitionIdentity(node, trusted, risk)) return false;
    // Quarantine is the intersection of the two positive sides.
    for (const auto& x : quarantine)
        if (!reachable.count(x) || risk.count(x)) return false;
    return quarantine.size() == trusted.size();
}

inline std::string benchChecksum(const Engine& eng, const Plan& plan) {
    FnvSink sink;
    static const char* names[] = {
        "reach", "mutual", "reachable", "unreachable",
        "trusted_user", "trusted_node", "risk_set", "quarantine"
    };
    for (const char* nm : names) {
        int pid = plan.schema.pid(nm);
        if (pid < 0) continue;
        const Relation& r = eng.rels[pid];
        std::vector<uint32_t> order = sortRows(r, eng.pool);
        writeTuples(sink, r, order, eng.pool);
        sink.ch('\n');
    }
    return fnvHex(sink.h);
}

struct BenchRun {
    long long derived = 0;
    bool complement = false;
    std::string checksum;
    int strata = 0;
};

inline BenchRun runBenchSolve(const Program& prog, StringPool& pool) {
    Plan plan = buildPlan(prog, pool);
    Engine eng(prog, plan, pool);
    eng.loadFacts();
    eng.evaluate();
    BenchRun br;
    br.derived = eng.derivedCount;
    br.complement = benchComplementOk(eng, plan);
    br.checksum = benchChecksum(eng, plan);
    br.strata = plan.strataCount;
    return br;
}

inline std::string formatSeconds(double sec) {
    std::ostringstream oss;
    oss << std::fixed << std::setprecision(6) << sec;
    return oss.str();
}

inline int runBench() {
    using clock = std::chrono::steady_clock;
    auto t0 = clock::now();

    std::string src = makeBenchSource();
    Program prog;
    try {
        prog = parseProgramText(src);
    } catch (const std::exception&) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }

    BenchRun r1, r2;
    try {
        StringPool poolA;
        r1 = runBenchSolve(prog, poolA);
        StringPool poolB;
        r2 = runBenchSolve(prog, poolB);
    } catch (const RuleError& e) {
        std::cout << "{\"ok\":false,\"error\":\"" << e.code << "\"}\n";
        return 1;
    } catch (const std::exception&) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }

    double seconds =
        std::chrono::duration<double>(clock::now() - t0).count();
    uint64_t rss = peakRssBytes();

    bool deterministic =
        (r1.checksum == r2.checksum) &&
        (r1.derived == r2.derived) &&
        (r1.complement == r2.complement) &&
        (r1.strata == r2.strata);
    bool ok = deterministic && r1.complement &&
              r1.derived >= 120000 && r1.strata >= 3 &&
              seconds <= 0.45 && rss <= 48ULL * 1024 * 1024;

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"strata\":" << r1.strata
              << ",\"derived_facts\":" << r1.derived
              << ",\"complement_ok\":" << (r1.complement ? "true" : "false")
              << ",\"checksum\":\"" << r1.checksum << "\""
              << ",\"seconds\":" << formatSeconds(seconds)
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return ok ? 0 : 1;
}

} // namespace dl
