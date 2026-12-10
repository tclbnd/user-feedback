#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

static constexpr int64_t MAX_CONST = 1000000000000LL;

using i128 = __int128_t;
static const i128 INF128 = (i128(1) << 120);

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
        while (parent[x] != x) {
            parent[x] = parent[parent[x]];
            x = parent[x];
        }
        return x;
    }
    bool unite(int a, int b) {
        a = find(a);
        b = find(b);
        if (a == b) return false;
        parent[b] = a;
        return true;
    }
};

struct Edge {
    int from = 0;
    int to = 0;
    i128 weight = 0;
};

struct SolveResult {
    bool sat = false;
    std::vector<i128> values;
    std::vector<int> core;
};

static std::string to_string_i128(i128 x) {
    if (x == 0) return "0";
    bool negative = x < 0;
    if (negative) x = -x;
    std::string out;
    while (x > 0) {
        out.push_back(static_cast<char>('0' + static_cast<int>(x % 10)));
        x /= 10;
    }
    if (negative) out.push_back('-');
    std::reverse(out.begin(), out.end());
    return out;
}

static bool evaluate_literal(const Literal& lit, const std::vector<i128>& values) {
    switch (lit.kind) {
        case LitKind::EQ:
            return values[lit.lhs] == values[lit.rhs];
        case LitKind::NEQ:
            return values[lit.lhs] != values[lit.rhs];
        case LitKind::DIFF:
            return values[lit.lhs] - values[lit.rhs] <= static_cast<i128>(lit.bound);
    }
    return false;
}

static bool verify_literals(const std::vector<Literal>& literals,
                           const std::vector<i128>& values) {
    for (const Literal& lit : literals) {
        if (!evaluate_literal(lit, values)) return false;
    }
    return true;
}

static bool verify_clause_indices(const Instance& inst,
                                 const std::vector<i128>& values,
                                 const std::vector<int>& indices) {
    for (int ci : indices) {
        bool satisfied = false;
        for (const Literal& lit : inst.clauses[ci].lits) {
            if (evaluate_literal(lit, values)) {
                satisfied = true;
                break;
            }
        }
        if (!satisfied) return false;
    }
    return true;
}

// Independent EUF congruence check over the integer values in a candidate model.
static bool verify_congruence(const Instance& inst, const std::vector<i128>& values) {
    std::map<std::pair<std::string, std::vector<i128>>, i128> seen;
    for (int i = 0; i < static_cast<int>(inst.terms.size()); ++i) {
        const Term& term = inst.terms[i];
        if (term.is_var()) continue;
        std::vector<i128> arg_values;
        arg_values.reserve(term.args.size());
        for (int arg : term.args) arg_values.push_back(values[arg]);
        std::pair<std::string, std::vector<i128>> key{term.sym, std::move(arg_values)};
        auto it = seen.find(key);
        if (it == seen.end()) {
            seen.emplace(std::move(key), values[i]);
        } else if (it->second != values[i]) {
            return false;
        }
    }
    return true;
}

// Close all congruence consequences until the DSU reaches a fixed point.
static bool congruence_fixpoint(DSU& dsu, const Instance& inst) {
    bool changed_any = false;
    while (true) {
        bool changed = false;
        std::map<std::pair<std::string, std::vector<int>>, int> signature;
        for (int i = 0; i < static_cast<int>(inst.terms.size()); ++i) {
            const Term& term = inst.terms[i];
            if (term.is_var()) continue;
            std::vector<int> roots;
            roots.reserve(term.args.size());
            for (int arg : term.args) roots.push_back(dsu.find(arg));
            std::pair<std::string, std::vector<int>> key{term.sym, std::move(roots)};
            auto it = signature.find(key);
            if (it == signature.end()) {
                signature.emplace(std::move(key), i);
            } else if (dsu.unite(i, it->second)) {
                changed = true;
                changed_any = true;
            }
        }
        if (!changed) return changed_any;
    }
}

static bool floyd_warshall_feasible(std::vector<std::vector<i128>>& dist) {
    const int n = static_cast<int>(dist.size());
    for (int k = 0; k < n; ++k) {
        for (int i = 0; i < n; ++i) {
            if (dist[i][k] >= INF128 / 2) continue;
            for (int j = 0; j < n; ++j) {
                if (dist[k][j] >= INF128 / 2) continue;
                i128 candidate = dist[i][k] + dist[k][j];
                if (candidate < dist[i][j]) dist[i][j] = candidate;
            }
        }
    }
    for (int i = 0; i < n; ++i) {
        if (dist[i][i] < 0) return false;
    }
    return true;
}

struct TheoryAnalysis {
    bool ok = false;
    DSU dsu;
    std::vector<int> roots;
    std::vector<Edge> edges;
};

// Joint EUF + integer difference analysis.  Difference bounds that force two
// classes to be equal are fed back into congruence closure, and the process is
// iterated to a fixed point.  Every call owns its DSU, so branch backtracking
// cannot leak equivalence state.
static TheoryAnalysis analyze_theory(const Instance& inst,
                                    const std::vector<Literal>& assumptions) {
    const int n = static_cast<int>(inst.terms.size());
    TheoryAnalysis result;
    result.dsu = DSU(n);

    for (const Literal& lit : assumptions) {
        if (lit.kind == LitKind::EQ) result.dsu.unite(lit.lhs, lit.rhs);
    }

    for (int step = 0; step <= n + 2; ++step) {
        congruence_fixpoint(result.dsu, inst);

        std::vector<std::vector<i128>> dist(n, std::vector<i128>(n, INF128));
        for (int i = 0; i < n; ++i) dist[i][i] = 0;

        for (const Literal& lit : assumptions) {
            if (lit.kind != LitKind::DIFF) continue;
            // t1 - t2 <= c is the edge root(t2) -> root(t1) with weight c.
            int from = result.dsu.find(lit.rhs);
            int to = result.dsu.find(lit.lhs);
            i128 weight = static_cast<i128>(lit.bound);
            if (weight < dist[from][to]) dist[from][to] = weight;
        }

        if (!floyd_warshall_feasible(dist)) return result;

        std::vector<int> roots;
        roots.reserve(n);
        for (int i = 0; i < n; ++i) {
            if (result.dsu.parent[i] == i) roots.push_back(i);
        }

        bool equality_merged = false;
        for (size_t x = 0; x < roots.size(); ++x) {
            int a = roots[x];
            for (size_t y = x + 1; y < roots.size(); ++y) {
                int b = roots[y];
                // Zero-weight paths in both directions imply va <= vb and
                // vb <= va over the integer difference theory.
                if (dist[a][b] == 0 && dist[b][a] == 0) {
                    if (result.dsu.unite(a, b)) equality_merged = true;
                }
            }
        }

        if (!equality_merged) {
            result.roots = std::move(roots);
            for (const Literal& lit : assumptions) {
                if (lit.kind != LitKind::DIFF) continue;
                int from = result.dsu.find(lit.rhs);
                int to = result.dsu.find(lit.lhs);
                result.edges.push_back(Edge{from, to, static_cast<i128>(lit.bound)});
            }
            for (const Literal& lit : assumptions) {
                if (lit.kind == LitKind::NEQ &&
                    result.dsu.find(lit.lhs) == result.dsu.find(lit.rhs)) {
                    return result;
                }
            }
            result.ok = true;
            return result;
        }
    }

    return result;
}

// Bellman-Ford model construction.  Initializing every vertex at zero is the
// same as adding a zero-weight super-source edge to every variable.
static bool bellman_ford_model(const std::vector<Edge>& edges, int n,
                               std::vector<i128>& values) {
    values.assign(n, 0);
    for (int pass = 0; pass < n; ++pass) {
        bool changed = false;
        for (const Edge& edge : edges) {
            i128 candidate = values[edge.from] + edge.weight;
            if (candidate < values[edge.to]) {
                values[edge.to] = candidate;
                changed = true;
            }
        }
        if (!changed) break;
    }
    for (const Edge& edge : edges) {
        if (values[edge.to] > values[edge.from] + edge.weight) return false;
    }
    return true;
}

// Construct a model in which distinct closed equivalence classes receive
// distinct integers.  This avoids accidental argument equalities that would
// require additional congruence merges.  If the difference system forces two
// classes to be equal, the exhaustive orientation search fails and the caller
// has already merged such pairs in analyze_theory.
struct DistinctModelBuilder {
    const std::vector<Edge>& base_edges;
    int vertex_count;
    const std::vector<int>& roots;
    std::vector<Edge> extra_edges;
    std::vector<i128> answer;

    bool build() { return dfs(); }

    bool dfs() {
        std::vector<Edge> all_edges = base_edges;
        all_edges.reserve(base_edges.size() + extra_edges.size());
        all_edges.insert(all_edges.end(), extra_edges.begin(), extra_edges.end());

        std::vector<i128> current;
        if (!bellman_ford_model(all_edges, vertex_count, current)) return false;

        int tied_a = -1;
        int tied_b = -1;
        for (size_t x = 0; x < roots.size() && tied_a < 0; ++x) {
            for (size_t y = x + 1; y < roots.size(); ++y) {
                if (current[roots[x]] == current[roots[y]]) {
                    tied_a = roots[x];
                    tied_b = roots[y];
                    break;
                }
            }
        }

        if (tied_a < 0) {
            answer = std::move(current);
            return true;
        }

        // Force tied_a < tied_b: value[a] - value[b] <= -1.
        extra_edges.push_back(Edge{tied_b, tied_a, -1});
        if (dfs()) return true;
        extra_edges.pop_back();

        // Force tied_b < tied_a.
        extra_edges.push_back(Edge{tied_a, tied_b, -1});
        if (dfs()) return true;
        extra_edges.pop_back();

        return false;
    }
};

static bool solve_conjunction_model(const Instance& inst,
                                   const std::vector<Literal>& assumptions,
                                   std::vector<i128>& term_values) {
    TheoryAnalysis analysis = analyze_theory(inst, assumptions);
    if (!analysis.ok) return false;

    DistinctModelBuilder builder{analysis.edges, static_cast<int>(inst.terms.size()),
                                analysis.roots, {}, {}};
    if (!builder.build()) return false;

    term_values.resize(inst.terms.size());
    for (int i = 0; i < static_cast<int>(inst.terms.size()); ++i) {
        term_values[i] = builder.answer[analysis.dsu.find(i)];
    }

    if (!verify_literals(assumptions, term_values)) return false;
    if (!verify_congruence(inst, term_values)) return false;
    return true;
}

// Enumerate one satisfied literal from every requested clause.  Theory checks
// prune branches as soon as their accumulated conjunction is impossible.
// All search state is local to this call; no DSU is shared between branches.
static SolveResult solve_indices(const Instance& inst,
                                 const std::vector<int>& requested_indices) {
    SolveResult result;

    std::vector<int> order = requested_indices;
    std::sort(order.begin(), order.end(), [&](int a, int b) {
        size_t na = inst.clauses[a].lits.size();
        size_t nb = inst.clauses[b].lits.size();
        if (na != nb) return na < nb;
        return a < b;
    });

    std::vector<Literal> active;
    active.reserve(order.size() + 16);

    std::function<bool(size_t)> dfs = [&](size_t position) -> bool {
        if (position == order.size()) {
            std::vector<i128> values;
            if (!solve_conjunction_model(inst, active, values)) return false;
            if (!verify_clause_indices(inst, values, order)) return false;
            result.sat = true;
            result.values = std::move(values);
            return true;
        }

        const Clause& clause = inst.clauses[order[position]];
        for (const Literal& literal : clause.lits) {
            active.push_back(literal);

            TheoryAnalysis partial = analyze_theory(inst, active);
            if (partial.ok && dfs(position + 1)) return true;

            active.pop_back();
        }
        return false;
    };

    if (dfs(0)) return result;
    result.sat = false;
    return result;
}

static SolveResult solve_instance(const Instance& inst) {
    std::vector<int> all_clauses(inst.clauses.size());
    for (int i = 0; i < static_cast<int>(inst.clauses.size()); ++i) {
        all_clauses[i] = i;
    }

    SolveResult full = solve_indices(inst, all_clauses);
    if (full.sat) return full;

    // Deletion-based inclusion-minimal unsat core.  Every retained index is
    // necessary in the current reduced core when its removal is tested.
    std::vector<int> core = all_clauses;
    for (size_t i = 0; i < core.size();) {
        std::vector<int> candidate;
        candidate.reserve(core.size() - 1);
        for (size_t j = 0; j < core.size(); ++j) {
            if (j != i) candidate.push_back(core[j]);
        }

        SolveResult reduced = solve_indices(inst, candidate);
        if (!reduced.sat) {
            core.erase(core.begin() + static_cast<std::ptrdiff_t>(i));
        } else {
            ++i;
        }
    }

    SolveResult unsat;
    unsat.sat = false;
    unsat.core = std::move(core);
    return unsat;
}

std::string json_escape(const std::string& s) {
    std::string out;
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { out.push_back('\\'); out.push_back(static_cast<char>(c)); }
        else out.push_back(static_cast<char>(c));
    }
    return out;
}

static void print_solve_json(const Instance& inst, const SolveResult& sr) {
    std::cout << "{\"case\":\"" << json_escape(inst.name) << "\",\"status\":\"";
    if (sr.sat) {
        std::map<std::string, i128> variables;
        std::map<std::string, std::map<std::string, i128>> functions;
        for (size_t i = 0; i < inst.terms.size(); ++i) {
            const Term& term = inst.terms[i];
            if (term.is_var()) {
                variables[term.sym] = sr.values[i];
            } else {
                std::string key;
                for (size_t j = 0; j < term.args.size(); ++j) {
                    if (j) key.push_back(',');
                    key += to_string_i128(sr.values[term.args[j]]);
                }
                functions[term.sym][key] = sr.values[i];
            }
        }
        std::cout << "SAT\",\"verified\":true,\"model\":{";
        bool first = true;
        for (const auto& kv : variables) {
            if (!first) std::cout << ",";
            first = false;
            std::cout << "\"" << json_escape(kv.first) << "\":"
                      << to_string_i128(kv.second);
        }
        std::cout << "},\"functions\":{";
        bool first_function = true;
        for (const auto& function : functions) {
            if (!first_function) std::cout << ",";
            first_function = false;
            std::cout << "\"" << json_escape(function.first) << "\":{";
            bool first_argument = true;
            for (const auto& argument : function.second) {
                if (!first_argument) std::cout << ",";
                first_argument = false;
                std::cout << "\"" << json_escape(argument.first) << "\":"
                          << to_string_i128(argument.second);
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
            SolveResult sr = solve_instance(inst);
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

static void bench_add_clause(Instance& inst, const std::string& text) {
    Parser parser{text, 0, inst};
    Clause clause;
    if (!parser.parse_clause(clause) || !parser.eof()) {
        std::fprintf(stderr, "invalid benchmark clause: %s\n", text.c_str());
        std::abort();
    }
    inst.clauses.push_back(std::move(clause));
}

static std::string nested_unary(const std::string& function, int depth,
                               const std::string& base) {
    std::string result = base;
    for (int i = 0; i < depth; ++i) {
        result = function + "(" + result + ")";
    }
    return result;
}

// 120 deterministic mixed cases: deep nested EUF, cross-theory clamping,
// hidden negative cycles, multi-literal branches and core localization.
static Instance make_bench_case(int index) {
    Instance inst;
    inst.name = "bench_" + std::to_string(index);
    int family = index % 12;
    int repeat = index / 12;

    switch (family) {
        case 0: { // Deep congruence chain, satisfiable model.
            int depth = 2 + repeat % 5;
            for (int j = 0; j < depth; ++j) {
                bench_add_clause(inst, "v" + std::to_string(j) + " = v" +
                                        std::to_string(j + 1));
            }
            std::string left = nested_unary("g", depth, "v0");
            std::string right = nested_unary("g", depth, "v" + std::to_string(depth));
            bench_add_clause(inst, left + " = out_left");
            bench_add_clause(inst, right + " = out_right");
            bench_add_clause(inst, "trace_" + std::to_string(repeat) +
                                   " != trace_z | " + left + " = out_left");
            break;
        }
        case 1: { // Deep nested mapping conflict through a long equality chain.
            int depth = 2 + repeat % 6;
            for (int j = 0; j < depth; ++j) {
                bench_add_clause(inst, "v" + std::to_string(j) + " = v" +
                                        std::to_string(j + 1));
            }
            std::string left = nested_unary("f", depth, "v0");
            std::string right = nested_unary("f", depth, "v" + std::to_string(depth));
            bench_add_clause(inst, left + " != " + right);
            break;
        }
        case 2: { // Difference cycle with a repeat-dependent total bound.
            int edges = 3 + repeat % 4;
            for (int j = 0; j < edges; ++j) {
                bench_add_clause(inst, "x" + std::to_string(j) + " - x" +
                                        std::to_string(j + 1) + " <= 1");
            }
            int closing = repeat - 6;
            bench_add_clause(inst, "x" + std::to_string(edges) + " - x0 <= " +
                                    std::to_string(closing));
            bench_add_clause(inst, "x0 = x0");
            break;
        }
        case 3: { // Offset paths clamp a and b to equality; same map must agree.
            int depth = 2 + 2 * (repeat % 3);
            std::string previous = "b";
            for (int j = 1; j <= depth; ++j) {
                std::string current = "fp" + std::to_string(repeat) + "_" + std::to_string(j);
                int weight = (j & 1) ? repeat + 1 : -(repeat + 1);
                bench_add_clause(inst, current + " - " + previous + " <= " +
                                        std::to_string(weight));
                previous = current;
            }
            bench_add_clause(inst, "a - " + previous + " <= 0");

            previous = "a";
            for (int j = 1; j <= depth; ++j) {
                std::string current = "rp" + std::to_string(repeat) + "_" + std::to_string(j);
                int weight = (j & 1) ? -(repeat + 1) : repeat + 1;
                bench_add_clause(inst, current + " - " + previous + " <= " +
                                        std::to_string(weight));
                previous = current;
            }
            bench_add_clause(inst, "b - " + previous + " <= 0");
            bench_add_clause(inst, "f(a) != f(b)");
            break;
        }
        case 4: { // Boolean traps after cross-theory equality propagation.
            bench_add_clause(inst, "a - b <= 0");
            bench_add_clause(inst, "b - a <= 0");
            int branches = 3 + repeat % 3;
            for (int j = 0; j < branches; ++j) {
                std::string safe = "safe" + std::to_string(repeat) + "_" + std::to_string(j);
                bench_add_clause(inst, "f(a) != f(b) | " + safe + " = " + safe);
                bench_add_clause(inst, "h(a) - h(b) <= 0");
            }
            bench_add_clause(inst, "z - q <= " + std::to_string(repeat));
            break;
        }
        case 5: { // Inner parameter equivalence reaches an outer nested map.
            int depth = 2 + repeat % 4;
            for (int j = 0; j < depth; ++j) {
                bench_add_clause(inst, "e" + std::to_string(j) + " = e" +
                                        std::to_string(j + 1));
            }
            std::string left = "h(p(e0))";
            std::string right = "h(p(e" + std::to_string(depth) + "))";
            if ((repeat & 1) == 0) {
                bench_add_clause(inst, left + " != " + right);
            } else {
                bench_add_clause(inst, left + " = " + right);
            }
            bench_add_clause(inst, "p(e0) != p(e" + std::to_string(depth) +
                                    ") | e0 = e0");
            break;
        }
        case 6: { // Large hidden negative cycle.
            int big = 1000000000 + repeat * 1000;
            bench_add_clause(inst, "u - v <= " + std::to_string(big));
            bench_add_clause(inst, "v - w <= " + std::to_string(big));
            bench_add_clause(inst, "w - u <= " + std::to_string(-(2 * big + 1)));
            bench_add_clause(inst, "decoy = decoy");
            break;
        }
        case 7: { // Repeated mapping constraints with false alternative literals.
            int count = 3 + repeat % 4;
            bench_add_clause(inst, "base - base <= 0");
            for (int j = 0; j < count; ++j) {
                std::string x = "m" + std::to_string(j);
                bench_add_clause(inst, x + " - base <= " + std::to_string(j));
                bench_add_clause(inst, "f(" + x + ") = f(base) | " + x + " != " + x);
            }
            break;
        }
        case 8: { // Decoy clauses followed by a small localized conflict core.
            int decoys = 5 + repeat % 5;
            for (int j = 0; j < decoys; ++j) {
                bench_add_clause(inst, "dec" + std::to_string(j) + " = dec" +
                                        std::to_string(j));
            }
            bench_add_clause(inst, "c0 - c1 <= 0");
            bench_add_clause(inst, "c1 - c0 <= 0");
            bench_add_clause(inst, "F(c0) != F(c1)");
            bench_add_clause(inst, "zz = zz | qq != qq");
            break;
        }
        case 9: { // Deep binary nesting and an intrinsic disequality conflict.
            int depth = 2 + repeat % 4;
            std::string a = "a0";
            std::string b = "b0";
            for (int j = 0; j < depth; ++j) {
                bench_add_clause(inst, "a" + std::to_string(j) + " = a" +
                                        std::to_string(j + 1));
                bench_add_clause(inst, "b" + std::to_string(j) + " = b" +
                                        std::to_string(j + 1));
                a = "P(" + a + ",b" + std::to_string(j) + ")";
                b = "Q(" + b + ",a" + std::to_string(j + 1) + ")";
            }
            bench_add_clause(inst, a + " = " + a);
            bench_add_clause(inst, "R(" + a + ") != R(" + a + ")");
            break;
        }
        case 10: { // Cross-theory conflict with unrelated branch-shaped clauses.
            int count = 2 + repeat % 5;
            for (int j = 0; j < count; ++j) {
                bench_add_clause(inst, "p" + std::to_string(j) + " - q" +
                                        std::to_string(j) + " <= " + std::to_string(j - 1));
            }
            bench_add_clause(inst, "a = b | p0 - q0 <= 100");
            bench_add_clause(inst, "b = c | q0 - p0 <= -100");
            bench_add_clause(inst, "a = b");
            bench_add_clause(inst, "b = c");
            bench_add_clause(inst, "X(a) != X(c)");
            break;
        }
        case 11: { // Many branch traps over a deep shared nested equivalence.
            for (int j = 0; j < 7; ++j) {
                bench_add_clause(inst, "s" + std::to_string(j) + " = s" +
                                        std::to_string(j + 1));
            }
            std::string left = nested_unary("M", 4, "s0");
            std::string right = nested_unary("M", 4, "s6");
            int branches = 4 + repeat % 5;
            for (int j = 0; j < branches; ++j) {
                std::string safe = "branch_safe_" + std::to_string(j) + "_" +
                                   std::to_string(repeat);
                bench_add_clause(inst, left + " != " + right + " | " + safe +
                                        " = " + safe + " | " + safe + " - " + safe +
                                        " <= 0");
            }
            break;
        }
    }
    return inst;
}

static int run_bench() {
    const auto start = std::chrono::steady_clock::now();
    int sat_count = 0;
    int unsat_count = 0;
    int verified_models = 0;
    int validated_cores = 0;
    int core_clauses_saved = 0;
    bool ok = true;

    for (int i = 0; i < 120; ++i) {
        Instance inst = make_bench_case(i);
        SolveResult result = solve_instance(inst);

        if (result.sat) {
            ++sat_count;
            std::vector<int> all;
            all.reserve(inst.clauses.size());
            for (int j = 0; j < static_cast<int>(inst.clauses.size()); ++j) {
                all.push_back(j);
            }
            if (verify_congruence(inst, result.values) &&
                verify_clause_indices(inst, result.values, all)) {
                ++verified_models;
            } else {
                ok = false;
                std::fprintf(stderr, "bench case %d produced invalid model\n", i);
            }
        } else {
            ++unsat_count;
            core_clauses_saved += static_cast<int>(inst.clauses.size()) -
                                  static_cast<int>(result.core.size());
            for (int j = 1; j < static_cast<int>(result.core.size()); ++j) {
                if (result.core[j - 1] >= result.core[j]) ok = false;
            }
            SolveResult core_check = solve_indices(inst, result.core);
            if (core_check.sat) {
                ok = false;
                std::fprintf(stderr, "bench case %d core is satisfiable\n", i);
            } else {
                ++validated_cores;
            }
        }
    }

    const auto finish = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(finish - start).count();

    struct rusage usage;
    long peak_rss_kb = -1;
    if (getrusage(RUSAGE_SELF, &usage) == 0) {
        peak_rss_kb = usage.ru_maxrss;
#if defined(__APPLE__)
        peak_rss_kb /= 1024; // macOS reports bytes.
#endif
    }

    bool time_ok = seconds <= 0.65;
    ok = ok && time_ok && sat_count + unsat_count == 120 &&
         verified_models == sat_count && validated_cores == unsat_count;

    std::cout << std::fixed << std::setprecision(6)
              << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"instances\":120,\"sat\":" << sat_count
              << ",\"unsat\":" << unsat_count
              << ",\"verified_models\":" << verified_models
              << ",\"validated_cores\":" << validated_cores
              << ",\"core_clauses_saved\":" << core_clauses_saved
              << ",\"seconds\":" << seconds
              << ",\"time_limit\":0.65,\"time_ok\":" << (time_ok ? "true" : "false")
              << ",\"peak_rss_kb\":" << peak_rss_kb << "}\n";
    return ok ? 0 : 1;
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
