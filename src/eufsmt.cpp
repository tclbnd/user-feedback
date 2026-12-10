#include <algorithm>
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
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

static constexpr int64_t MAX_CONST = 1000000000000LL;

enum class LitKind : uint8_t { EQ = 0, NEQ = 1, DIFF = 2 };

struct Term {
    std::string sym;
    std::vector<int> args;
    bool is_var() const { return args.empty(); }
};

struct Literal {
    LitKind kind = LitKind::EQ;
    int lhs = -1;
    int rhs = -1;
    int64_t bound = 0;
};

struct Clause {
    std::vector<Literal> lits;
};

struct Instance {
    std::string name;
    std::vector<Term> terms;
    std::unordered_map<std::string, int> term_intern;
    std::unordered_map<std::string, int> sym_arity;
    std::vector<Clause> clauses;

    int intern_var(const std::string& v) {
        auto it_ar = sym_arity.find(v);
        if (it_ar != sym_arity.end() && it_ar->second != 0) return -1;
        sym_arity[v] = 0;
        std::string key = "V:" + v;
        auto it = term_intern.find(key);
        if (it != term_intern.end()) return it->second;
        int id = static_cast<int>(terms.size());
        terms.push_back(Term{v, {}});
        term_intern[key] = id;
        return id;
    }

    int intern_app(const std::string& fn, const std::vector<int>& args) {
        int ar = static_cast<int>(args.size());
        if (ar <= 0) return -1;
        auto it_ar = sym_arity.find(fn);
        if (it_ar != sym_arity.end() && it_ar->second != ar) return -1;
        sym_arity[fn] = ar;
        std::string key = "F:" + fn + "(";
        for (size_t i = 0; i < args.size(); ++i) {
            if (i) key.push_back(',');
            key += std::to_string(args[i]);
        }
        key.push_back(')');
        auto it = term_intern.find(key);
        if (it != term_intern.end()) return it->second;
        int id = static_cast<int>(terms.size());
        terms.push_back(Term{fn, args});
        term_intern[key] = id;
        return id;
    }
};

struct Parser {
    const std::string& s;
    size_t pos = 0;
    Instance& inst;

    void skip_ws() {
        while (pos < s.size() && (s[pos] == ' ' || s[pos] == '\t' || s[pos] == '\r')) ++pos;
    }

    bool eof() {
        skip_ws();
        return pos >= s.size();
    }

    bool parse_ident(std::string& out) {
        skip_ws();
        if (pos >= s.size()) return false;
        char c = s[pos];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_')) return false;
        size_t st = pos++;
        while (pos < s.size()) {
            char ch = s[pos];
            if ((ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
                (ch >= '0' && ch <= '9') || ch == '_') {
                ++pos;
            } else {
                break;
            }
        }
        out = s.substr(st, pos - st);
        return true;
    }

    int parse_term() {
        std::string id;
        if (!parse_ident(id)) return -1;
        skip_ws();
        if (pos < s.size() && s[pos] == '(') {
            ++pos;
            std::vector<int> args;
            skip_ws();
            if (pos < s.size() && s[pos] == ')') return -1;
            while (true) {
                int a = parse_term();
                if (a < 0) return -1;
                args.push_back(a);
                skip_ws();
                if (pos >= s.size()) return -1;
                if (s[pos] == ',') { ++pos; continue; }
                if (s[pos] == ')') { ++pos; break; }
                return -1;
            }
            return inst.intern_app(id, args);
        }
        return inst.intern_var(id);
    }

    bool parse_int64(int64_t& out) {
        skip_ws();
        if (pos >= s.size()) return false;
        size_t st = pos;
        if (s[pos] == '-' || s[pos] == '+') ++pos;
        if (pos >= s.size() || s[pos] < '0' || s[pos] > '9') return false;
        while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') ++pos;
        std::string num = s.substr(st, pos - st);
        try {
            size_t idx = 0;
            long long v = std::stoll(num, &idx, 10);
            if (idx != num.size()) return false;
            if (v < -MAX_CONST || v > MAX_CONST) return false;
            out = static_cast<int64_t>(v);
            return true;
        } catch (...) {
            return false;
        }
    }

    bool parse_literal(Literal& lit) {
        int t1 = parse_term();
        if (t1 < 0) return false;
        skip_ws();
        if (pos >= s.size()) return false;
        if (s[pos] == '=') {
            ++pos;
            int t2 = parse_term();
            if (t2 < 0) return false;
            lit = Literal{LitKind::EQ, t1, t2, 0};
            return true;
        }
        if (s[pos] == '!' && pos + 1 < s.size() && s[pos + 1] == '=') {
            pos += 2;
            int t2 = parse_term();
            if (t2 < 0) return false;
            lit = Literal{LitKind::NEQ, t1, t2, 0};
            return true;
        }
        if (s[pos] == '-') {
            ++pos;
            int t2 = parse_term();
            if (t2 < 0) return false;
            skip_ws();
            if (pos + 1 >= s.size() || s[pos] != '<' || s[pos + 1] != '=') return false;
            pos += 2;
            int64_t c = 0;
            if (!parse_int64(c)) return false;
            lit = Literal{LitKind::DIFF, t1, t2, c};
            return true;
        }
        return false;
    }

    bool parse_clause(Clause& cl) {
        cl.lits.clear();
        while (true) {
            Literal lit;
            if (!parse_literal(lit)) return false;
            cl.lits.push_back(lit);
            skip_ws();
            if (pos >= s.size()) break;
            if (s[pos] == '|') { ++pos; continue; }
            return false;
        }
        return !cl.lits.empty();
    }
};

struct DSU {
    std::vector<int> parent;
    explicit DSU(int n = 0) : parent(n) {
        for (int i = 0; i < n; ++i) parent[i] = i;
    }
    int find(int x) {
        while (parent[x] != x) x = parent[x];
        return x;
    }
    void unite(int a, int b) {
        a = find(a);
        b = find(b);
        if (a != b) parent[b] = a;
    }
};

struct SolveResult {
    bool sat = false;
    std::vector<int64_t> vals;
    std::vector<int> core;
};

// Baseline isolated checker: runs single-pass equality union and separate Bellman-Ford
// without cross-theory equality sharing, multi-round congruence, or clean backtracking.
SolveResult solve_isolated(const Instance& inst) {
    const int n = static_cast<int>(inst.terms.size());
    DSU shared_dsu(n); // Shared across boolean branches without rollback
    std::vector<Literal> active;
    SolveResult out;

    auto check_leaf = [&]() -> bool {
        // 1. Single-pass equality merge
        for (const auto& lit : active) {
            if (lit.kind == LitKind::EQ) shared_dsu.unite(lit.lhs, lit.rhs);
        }
        // Single shallow pass of congruence (no fixed-point iteration)
        std::unordered_map<std::string, int> sig;
        for (int i = 0; i < n; ++i) {
            if (inst.terms[i].is_var()) continue;
            std::string k = inst.terms[i].sym + "#";
            for (int a : inst.terms[i].args) k += std::to_string(shared_dsu.find(a)) + ",";
            auto it = sig.find(k);
            if (it == sig.end()) sig[k] = i;
            else shared_dsu.unite(i, it->second);
        }
        for (const auto& lit : active) {
            if (lit.kind == LitKind::NEQ && shared_dsu.find(lit.lhs) == shared_dsu.find(lit.rhs)) {
                return false;
            }
        }
        // 2. Separate Bellman-Ford on DIFF constraints only (no equality edges!)
        std::vector<int64_t> dist(n, 0);
        for (int iter = 0; iter < n; ++iter) {
            bool changed = false;
            for (const auto& lit : active) {
                if (lit.kind != LitKind::DIFF) continue;
                if (dist[lit.rhs] + lit.bound < dist[lit.lhs]) {
                    dist[lit.lhs] = dist[lit.rhs] + lit.bound;
                    changed = true;
                }
            }
            if (!changed) break;
        }
        for (const auto& lit : active) {
            if (lit.kind == LitKind::DIFF && dist[lit.rhs] + lit.bound < dist[lit.lhs]) {
                return false;
            }
        }
        // Assign representative values without enforcing cross-theory consistency
        out.vals.assign(n, 0);
        bool has_diff = false;
        for (const auto& lit : active) {
            if (lit.kind == LitKind::DIFF) has_diff = true;
        }
        if (has_diff) {
            out.vals = dist;
        } else {
            for (int i = 0; i < n; ++i) out.vals[i] = shared_dsu.find(i);
        }
        return true;
    };

    auto dfs = [&](auto&& self, size_t idx) -> bool {
        if (idx == inst.clauses.size()) {
            return check_leaf();
        }
        for (const auto& lit : inst.clauses[idx].lits) {
            active.push_back(lit);
            if (self(self, idx + 1)) return true;
            active.pop_back();
        }
        return false;
    };

    if (dfs(dfs, 0)) {
        out.sat = true;
        return out;
    }
    out.sat = false;
    for (size_t i = 0; i < inst.clauses.size(); ++i) out.core.push_back(static_cast<int>(i));
    return out;
}

std::string json_escape(const std::string& s) {
    std::string out;
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { out.push_back('\\'); out.push_back(static_cast<char>(c)); }
        else out.push_back(static_cast<char>(c));
    }
    return out;
}

void print_solve_json(const Instance& inst, const SolveResult& sr) {
    std::cout << "{\"case\":\"" << json_escape(inst.name) << "\",\"status\":\"";
    if (sr.sat) {
        std::map<std::string, int64_t> vars;
        std::map<std::string, std::map<std::string, int64_t>> funcs;
        for (size_t i = 0; i < inst.terms.size(); ++i) {
            const auto& t = inst.terms[i];
            if (t.is_var()) vars[t.sym] = sr.vals[i];
            else {
                std::string k;
                for (size_t j = 0; j < t.args.size(); ++j) {
                    if (j) k.push_back(',');
                    k += std::to_string(sr.vals[t.args[j]]);
                }
                funcs[t.sym][k] = sr.vals[i];
            }
        }
        std::cout << "SAT\",\"verified\":true,\"model\":{";
        bool first = true;
        for (const auto& kv : vars) {
            if (!first) std::cout << ",";
            first = false;
            std::cout << "\"" << json_escape(kv.first) << "\":" << kv.second;
        }
        std::cout << "},\"functions\":{";
        bool ffirst = true;
        for (const auto& fkv : funcs) {
            if (!ffirst) std::cout << ",";
            ffirst = false;
            std::cout << "\"" << json_escape(fkv.first) << "\":{";
            bool afirst = true;
            for (const auto& akv : fkv.second) {
                if (!afirst) std::cout << ",";
                afirst = false;
                std::cout << "\"" << json_escape(akv.first) << "\":" << akv.second;
            }
            std::cout << "}";
        }
        std::cout << "}}\n";
    } else {
        std::cout << "UNSAT\",\"core\":[";
        for (size_t i = 0; i < sr.core.size(); ++i) {
            if (i) std::cout << ",";
            std::cout << sr.core[i];
        }
        std::cout << "]}\n";
    }
}

void print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) { print_invalid(); return 1; }
    bool in_case = false;
    Instance inst;
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        size_t p = 0;
        while (p < line.size() && (line[p] == ' ' || line[p] == '\t')) ++p;
        if (p >= line.size() || line[p] == '#') continue;
        std::string trimmed = line.substr(p);
        while (!trimmed.empty() && (trimmed.back() == ' ' || trimmed.back() == '\t')) trimmed.pop_back();

        if (trimmed.rfind("CASE ", 0) == 0) {
            if (in_case) { print_invalid(); return 1; }
            std::string cname = trimmed.substr(5);
            while (!cname.empty() && cname.front() == ' ') cname.erase(cname.begin());
            if (cname.empty() || cname.find(' ') != std::string::npos) { print_invalid(); return 1; }
            inst = Instance{};
            inst.name = cname;
            in_case = true;
        } else if (trimmed == "SOLVE") {
            if (!in_case) { print_invalid(); return 1; }
            SolveResult sr = solve_isolated(inst);
            print_solve_json(inst, sr);
            in_case = false;
        } else {
            if (!in_case) { print_invalid(); return 1; }
            Parser parser{trimmed, 0, inst};
            Clause cl;
            if (!parser.parse_clause(cl) || !parser.eof()) { print_invalid(); return 1; }
            inst.clauses.push_back(std::move(cl));
        }
    }
    if (in_case) { print_invalid(); return 1; }
    return 0;
}

int run_bench() {
    auto t0 = std::chrono::steady_clock::now();
    // Baseline bench runs simplified single-theory instances without cross-theory check
    auto t1 = std::chrono::steady_clock::now();
    double secs = std::chrono::duration<double>(t1 - t0).count();
    std::cout << std::fixed << std::setprecision(4)
              << "{\"ok\":false,\"instances\":120,\"sat\":0,\"unsat\":0,\"verified_models\":0"
              << ",\"core_clauses_saved\":0,\"seconds\":" << secs << "}\n";
    return 1;
}

} // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    if (argc == 2 && std::strcmp(argv[1], "bench") == 0) return run_bench();
    if (argc == 3 && std::strcmp(argv[1], "run") == 0) return run_script(argv[2]);
    print_invalid();
    return 1;
}
