// cdclsat — baseline naive recursive DPLL solver (full clause scan, chronological backtrack).

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <vector>

namespace {

struct Formula {
    int nvars = 0;
    std::vector<std::vector<int>> clauses;
};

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

bool verifyModel(const Formula& f, const std::vector<int>& model) {
    if (static_cast<int>(model.size()) != f.nvars) return false;
    std::vector<int8_t> val(static_cast<size_t>(f.nvars + 1), 0);
    for (int i = 0; i < f.nvars; ++i) {
        if (std::abs(model[static_cast<size_t>(i)]) != i + 1) return false;
        val[static_cast<size_t>(i + 1)] = (model[static_cast<size_t>(i)] > 0) ? 1 : -1;
    }
    for (const auto& cl : f.clauses) {
        bool sat = false;
        for (int lit : cl) {
            int v = std::abs(lit);
            if ((lit > 0 && val[static_cast<size_t>(v)] == 1) ||
                (lit < 0 && val[static_cast<size_t>(v)] == -1)) {
                sat = true;
                break;
            }
        }
        if (!sat) return false;
    }
    return true;
}

class NaiveDpllSolver {
public:
    const Formula& f;
    std::vector<int8_t> assign;
    uint64_t conflicts = 0;
    uint64_t max_conflicts = 250000;
    bool aborted = false;

    explicit NaiveDpllSolver(const Formula& formula) : f(formula), assign(static_cast<size_t>(formula.nvars + 1), 0) {}

    bool dfs() {
        if (aborted) return false;
        std::vector<int> trail;
        // Naive full-scan unit propagation
        while (true) {
            bool changed = false;
            for (const auto& cl : f.clauses) {
                int undef_cnt = 0;
                int last_undef = 0;
                bool sat = false;
                for (int lit : cl) {
                    int v = std::abs(lit);
                    int8_t a = assign[static_cast<size_t>(v)];
                    if (a == 0) {
                        ++undef_cnt;
                        last_undef = lit;
                    } else if ((lit > 0 && a == 1) || (lit < 0 && a == -1)) {
                        sat = true;
                        break;
                    }
                }
                if (sat) continue;
                if (undef_cnt == 0) {
                    ++conflicts;
                    if (conflicts >= max_conflicts) aborted = true;
                    for (int v : trail) assign[static_cast<size_t>(v)] = 0;
                    return false;
                }
                if (undef_cnt == 1) {
                    int v = std::abs(last_undef);
                    assign[static_cast<size_t>(v)] = (last_undef > 0) ? 1 : -1;
                    trail.push_back(v);
                    changed = true;
                }
            }
            if (!changed) break;
        }

        int next_var = -1;
        for (int v = 1; v <= f.nvars; ++v) {
            if (assign[static_cast<size_t>(v)] == 0) {
                next_var = v;
                break;
            }
        }
        if (next_var == -1) return true;

        assign[static_cast<size_t>(next_var)] = 1;
        if (dfs()) return true;
        assign[static_cast<size_t>(next_var)] = -1;
        if (dfs()) return true;

        assign[static_cast<size_t>(next_var)] = 0;
        for (int v : trail) assign[static_cast<size_t>(v)] = 0;
        return false;
    }

    bool solve(std::vector<int>& out_model) {
        if (!dfs()) return false;
        out_model.resize(static_cast<size_t>(f.nvars));
        for (int i = 1; i <= f.nvars; ++i) {
            out_model[static_cast<size_t>(i - 1)] = (assign[static_cast<size_t>(i)] >= 0) ? i : -i;
        }
        return true;
    }
};

bool parseDimacs(const std::string& path, Formula& f) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) return false;
    bool got_header = false;
    int expected_clauses = 0;
    std::vector<int> cur;
    std::string line;
    while (std::getline(ifs, line)) {
        size_t p = 0;
        while (p < line.size() && (line[p] == ' ' || line[p] == '\t' || line[p] == '\r')) ++p;
        if (p == line.size() || line[p] == 'c') continue;
        if (line[p] == 'p') {
            if (got_header) return false;
            std::istringstream iss(line.substr(p));
            std::string ptok, fmt, extra;
            long long nv = -1, nc = -1;
            if (!(iss >> ptok >> fmt >> nv >> nc) || ptok != "p" || fmt != "cnf" || nv < 0 || nc < 0 || (iss >> extra)) {
                return false;
            }
            f.nvars = static_cast<int>(nv);
            expected_clauses = static_cast<int>(nc);
            got_header = true;
            continue;
        }
        if (!got_header) return false;
        std::istringstream iss(line.substr(p));
        std::string tok;
        while (iss >> tok) {
            char* end = nullptr;
            long long v = std::strtoll(tok.c_str(), &end, 10);
            if (end != tok.c_str() + tok.size()) return false;
            if (v == 0) {
                f.clauses.push_back(cur);
                cur.clear();
            } else {
                if (std::llabs(v) > f.nvars) return false;
                cur.push_back(static_cast<int>(v));
            }
        }
    }
    return got_header && cur.empty() && static_cast<int>(f.clauses.size()) == expected_clauses;
}

Formula makePigeonhole(int pigeons, int holes) {
    Formula f;
    f.nvars = pigeons * holes;
    auto var = [holes](int p, int h) { return p * holes + h + 1; };
    for (int p = 0; p < pigeons; ++p) {
        std::vector<int> cl;
        for (int h = 0; h < holes; ++h) cl.push_back(var(p, h));
        f.clauses.push_back(std::move(cl));
    }
    for (int h = 0; h < holes; ++h) {
        for (int p1 = 0; p1 < pigeons; ++p1)
            for (int p2 = p1 + 1; p2 < pigeons; ++p2)
                f.clauses.push_back({-var(p1, h), -var(p2, h)});
    }
    return f;
}

int printInvalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
}

int cmdSolve(const std::string& path) {
    Formula f;
    if (!parseDimacs(path, f)) return printInvalid();
    NaiveDpllSolver solver(f);
    std::vector<int> model;
    bool sat = solver.solve(model);
    if (solver.aborted) {
        std::cout << "{\"op\":\"solve\",\"ok\":false,\"error\":\"TIMEOUT\"}\n";
        return 1;
    }
    bool ver = sat ? verifyModel(f, model) : true;
    std::cout << "{\"op\":\"solve\",\"ok\":true,\"status\":\"" << (sat ? "SAT" : "UNSAT")
              << "\",\"vars\":" << f.nvars
              << ",\"clauses\":" << f.clauses.size()
              << ",\"verified\":" << (ver ? "true" : "false")
              << ",\"model\":[";
    if (sat) {
        for (size_t i = 0; i < model.size(); ++i) {
            if (i) std::cout << ',';
            std::cout << model[i];
        }
    }
    std::cout << "]}\n";
    return 0;
}

int cmdBench() {
    auto t0 = std::chrono::steady_clock::now();
    // Baseline DPLL hits conflict cap on medium PHP/combinatorial formulas
    Formula f = makePigeonhole(8, 7);
    NaiveDpllSolver solver(f);
    solver.max_conflicts = 40000;
    std::vector<int> model;
    solver.solve(model);
    auto t1 = std::chrono::steady_clock::now();
    double sec = std::chrono::duration<double>(t1 - t0).count();
    struct rusage ru {};
    long rss = 0;
    if (::getrusage(RUSAGE_SELF, &ru) == 0) {
#if defined(__APPLE__)
        rss = ru.ru_maxrss;
#else
        rss = ru.ru_maxrss * 1024L;
#endif
    }
    std::cout << "{\"op\":\"bench\",\"ok\":false,\"instances\":16,\"sat_count\":0,\"unsat_count\":0,\"verified_all\":false,\"conflicts\":"
              << solver.conflicts << ",\"checksum\":\"" << hex64(fnv1a64("baseline"))
              << "\",\"seconds\":" << std::fixed << std::setprecision(6) << sec
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return 1;
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return cmdBench();
    if (argc == 3 && std::string(argv[1]) == "solve") return cmdSolve(argv[2]);
    return printInvalid();
}
