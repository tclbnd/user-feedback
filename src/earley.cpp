// earley.cpp — zero-dependency general CFG parser with exact derivation-tree
// counting, infinite-ambiguity detection and farthest failure reporting.
//
// Earley chart parsing with an explicit transition/bundle graph. Every
// distinct dotted item is a state keyed by (chart position, rule, dot,
// origin). Transitions (seed / scan / completion) are recorded as symbolic
// counting bundles. The bundle dependency graph is cycle-tested from the
// start accept states; an answer-reachable cycle means infinitely many
// derivation trees. Otherwise the graph is a DAG and counts are evaluated in
// postorder with an arbitrary-precision unsigned integer.

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <iomanip>
#include <sstream>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#if defined(__APPLE__) || defined(__linux__)
#include <sys/resource.h>
#endif

using namespace std;

// ---------------------------------------------------------------------------
// Minimal arbitrary-precision non-negative integer (base 1e9 limbs).
// ---------------------------------------------------------------------------
struct BigInt {
    static constexpr uint32_t BASE = 1000000000u;
    vector<uint32_t> d; // little-endian; empty vector means zero

    BigInt() = default;
    explicit BigInt(uint64_t x) {
        while (x != 0) {
            d.push_back(static_cast<uint32_t>(x % BASE));
            x /= BASE;
        }
    }

    void trim() {
        while (!d.empty() && d.back() == 0) d.pop_back();
    }

    void add(const BigInt& o) {
        uint64_t carry = 0;
        const size_t n = max(d.size(), o.d.size());
        if (d.size() < n) d.resize(n, 0);
        for (size_t i = 0; i < n; ++i) {
            const uint64_t cur =
                static_cast<uint64_t>(d[i]) +
                (i < o.d.size() ? static_cast<uint64_t>(o.d[i]) : 0ULL) + carry;
            d[i] = static_cast<uint32_t>(cur % BASE);
            carry = cur / BASE;
        }
        if (carry != 0) d.push_back(static_cast<uint32_t>(carry));
    }

    static BigInt multiply(const BigInt& a, const BigInt& b) {
        BigInt r;
        if (a.d.empty() || b.d.empty()) return r;
        r.d.assign(a.d.size() + b.d.size(), 0);
        for (size_t i = 0; i < a.d.size(); ++i) {
            uint64_t carry = 0;
            for (size_t j = 0; j < b.d.size(); ++j) {
                const uint64_t cur =
                    static_cast<uint64_t>(r.d[i + j]) +
                    static_cast<uint64_t>(a.d[i]) * b.d[j] + carry;
                r.d[i + j] = static_cast<uint32_t>(cur % BASE);
                carry = cur / BASE;
            }
            size_t k = i + b.d.size();
            while (carry != 0) {
                const uint64_t cur = static_cast<uint64_t>(r.d[k]) + carry;
                r.d[k] = static_cast<uint32_t>(cur % BASE);
                carry = cur / BASE;
                ++k;
            }
        }
        r.trim();
        return r;
    }

    string decimal() const {
        if (d.empty()) return string("0");
        string s = to_string(static_cast<unsigned>(d.back()));
        char buf[16];
        for (size_t i = d.size() - 1; i-- > 0;) {
            snprintf(buf, sizeof(buf), "%09u", static_cast<unsigned>(d[i]));
            s += buf;
        }
        return s;
    }
};

// ---------------------------------------------------------------------------
// Grammar representation and the documented grammar script format.
// ---------------------------------------------------------------------------
struct Grammar {
    vector<string> symbolName;
    unordered_map<string, int> symbolId;
    vector<unsigned char> isNonTerminal;
    struct Rule {
        int lhs = -1;
        vector<int> rhs; // empty => EPS production
    };
    vector<Rule> rules;
    vector<vector<int>> rulesByLhs;
    int start = -1;
};

static int internSymbol(Grammar& g, const string& name, bool nonTerminal) {
    auto it = g.symbolId.find(name);
    if (it != g.symbolId.end()) return it->second;
    const int id = static_cast<int>(g.symbolName.size());
    g.symbolId.emplace(name, id);
    g.symbolName.push_back(name);
    g.isNonTerminal.push_back(nonTerminal ? 1u : 0u);
    return id;
}

static bool isNonTerminalName(const string& s) {
    if (s.empty()) return false;
    if (s[0] < 'A' || s[0] > 'Z') return false;
    for (size_t i = 1; i < s.size(); ++i) {
        const char c = s[i];
        const bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                        (c >= '0' && c <= '9') || c == '_';
        if (!ok) return false;
    }
    if (s == "EPS" || s == "START" || s == "RULE") return false;
    return true;
}

static bool isTerminalName(const string& s) {
    if (s.empty() || s == "->") return false;
    if (s[0] >= 'A' && s[0] <= 'Z') return false;
    return true;
}

// Parses a grammar script stream. Returns false on any protocol violation.
static bool parseGrammarStream(istream& in, Grammar& g) {
    int startDecls = 0;
    unordered_set<string> seenProduction;
    string line;
    while (getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        size_t p = 0;
        while (p < line.size() && (line[p] == ' ' || line[p] == '\t')) ++p;
        if (p == line.size()) continue; // blank line
        if (line[p] == '#') continue;   // full-line comment

        istringstream iss(line);
        vector<string> tok;
        string word;
        while (iss >> word) tok.push_back(word);
        if (tok.empty()) continue;

        if (tok[0] == "START") {
            if (tok.size() != 2 || !isNonTerminalName(tok[1])) return false;
            ++startDecls;
            if (startDecls > 1) return false; // START must appear once
            g.start = internSymbol(g, tok[1], true);
        } else if (tok[0] == "RULE") {
            if (tok.size() < 4 || tok[2] != "->") return false;
            if (!isNonTerminalName(tok[1])) return false;
            const int lhs = internSymbol(g, tok[1], true);

            vector<int> rhs;
            const bool epsForm = (tok.size() == 4 && tok[3] == "EPS");
            if (!epsForm) {
                for (size_t k = 3; k < tok.size(); ++k) {
                    const string& s = tok[k];
                    if (s == "EPS") return false; // EPS only as sole marker
                    if (isNonTerminalName(s)) {
                        rhs.push_back(internSymbol(g, s, true));
                    } else if (isTerminalName(s)) {
                        rhs.push_back(internSymbol(g, s, false));
                    } else {
                        return false;
                    }
                }
                if (rhs.empty()) return false;
            }

            string dedupKey;
            for (size_t k = 1; k < tok.size(); ++k) {
                if (k > 1) dedupKey.push_back(' ');
                dedupKey += tok[k];
            }
            if (seenProduction.insert(dedupKey).second) {
                Grammar::Rule rule;
                rule.lhs = lhs;
                rule.rhs = std::move(rhs);
                g.rules.push_back(std::move(rule));
            }
        } else {
            return false; // unknown instruction
        }
    }

    if (startDecls != 1) return false; // missing or duplicated START
    if (g.rules.empty()) return false; // no productions after dedup
    g.rulesByLhs.assign(g.symbolName.size(), {});
    for (int r = 0; r < static_cast<int>(g.rules.size()); ++r) {
        g.rulesByLhs[g.rules[r].lhs].push_back(r);
    }
    return true;
}

static bool loadGrammarFile(const string& path, Grammar& g) {
    ifstream f(path.c_str());
    if (!f) return false;
    return parseGrammarStream(f, g);
}

static bool loadTokenFile(const string& path, vector<string>& tokens) {
    ifstream f(path.c_str());
    if (!f) return false;
    string word;
    while (f >> word) tokens.push_back(word);
    return true; // empty file = valid zero-length token sequence
}

// ---------------------------------------------------------------------------
// Earley chart engine with symbolic counting bundles.
// ---------------------------------------------------------------------------
struct ParseResult {
    bool accepted = false;
    bool cyclic = false;
    string trees = "0";
    int errorPos = 0;
    long long forestNodes = 0;
};

struct Key {
    uint32_t chart = 0;   // chart set holding the state (dot position)
    uint32_t rule = 0;    // grammar rule id
    uint32_t dot = 0;     // next RHS symbol index
    uint32_t origin = 0; // chart where the LHS occurrence started

    bool operator==(const Key& o) const {
        return chart == o.chart && rule == o.rule && dot == o.dot &&
               origin == o.origin;
    }
};

struct KeyHash {
    size_t operator()(const Key& k) const noexcept {
        uint64_t h = 1469598103934665603ULL;
        auto mix = [&h](uint32_t x) {
            h ^= static_cast<uint64_t>(x);
            h *= 1099511628211ULL;
        };
        mix(k.chart);
        mix(k.rule);
        mix(k.dot);
        mix(k.origin);
        return static_cast<size_t>(h);
    }
};

// Bundle kinds:
//  0 SEED  : empty RHS prefix, value 1 (only dot==0 states)
//  1 SCAN  : term consumed; value = value[a]
//  2 COMP  : nonterminal child completed; value = value[a] * value[b]
struct Bundle {
    uint32_t kind = 0;
    int a = -1;
    int b = -1;
};

struct State {
    Key key;
    vector<Bundle> bundles;
};

static inline uint64_t packPair(uint32_t x, uint32_t y) {
    return (static_cast<uint64_t>(x) << 32) | static_cast<uint64_t>(y);
}

class EarleyEngine {
public:
    const Grammar& g;
    const vector<int> terminalAt; // per token position: terminal id or -1
    int n;

    vector<State> states;
    unordered_map<Key, int, KeyHash> idOf;
    vector<vector<int>> chart;
    // waiters[(dotChart, ntId)] : states whose next symbol is that NT
    unordered_map<uint64_t, vector<int>> waiters;
    // completions[(originChart, ntId)] : complete states of that NT / origin
    unordered_map<uint64_t, vector<int>> completions;
    unordered_set<uint64_t> emittedPairs;

    EarleyEngine(const Grammar& grammar, const vector<int>& termAtVec, int tokenCount)
        : g(grammar), terminalAt(termAtVec), n(tokenCount) {}

    // Create a dot==0 seed state. Seeds are idempotent: repeated prediction of
    // the same empty prefix must not add another counting alternative.
    int seedState(const Key& k) {
        auto it = idOf.find(k);
        if (it != idOf.end()) return it->second;
        const int id = static_cast<int>(states.size());
        idOf.emplace(k, id);
        State s;
        s.key = k;
        s.bundles.push_back(Bundle{0u, -1, -1});
        states.push_back(std::move(s));
        chart[k.chart].push_back(id);
        registerIndices(id);
        return id;
    }

    // Create a non-seed state or append a distinct transition bundle to an
    // existing state key (different derivations reaching the same item).
    int transition(const Key& k, const Bundle& b) {
        auto it = idOf.find(k);
        if (it != idOf.end()) {
            states[it->second].bundles.push_back(b);
            return it->second;
        }
        const int id = static_cast<int>(states.size());
        idOf.emplace(k, id);
        State s;
        s.key = k;
        s.bundles.push_back(b);
        states.push_back(std::move(s));
        chart[k.chart].push_back(id);
        registerIndices(id);
        return id;
    }

    void registerIndices(int id) {
        const Key k = states[id].key; // value copy: no references across pushes
        const Grammar::Rule& rule = g.rules[k.rule];
        if (k.dot == static_cast<uint32_t>(rule.rhs.size())) {
            completions[packPair(k.origin, static_cast<uint32_t>(rule.lhs))].push_back(id);
        } else {
            const int sym = rule.rhs[k.dot];
            if (g.isNonTerminal[sym]) {
                waiters[packPair(k.chart, static_cast<uint32_t>(sym))].push_back(id);
            }
        }
    }

    // Emit the completion advance W + C -> target item. Each (W,C) pair is a
    // unique last-step combination and is emitted exactly once.
    void emitCompletion(int wId, int cId) {
        const Key kw = states[wId].key;
        const Key kc = states[cId].key;
        const uint64_t pairKey =
            (static_cast<uint64_t>(static_cast<uint32_t>(wId)) << 32) |
            static_cast<uint32_t>(cId);
        if (!emittedPairs.insert(pairKey).second) return;
        Key target;
        target.chart = kc.chart;
        target.rule = kw.rule;
        target.dot = kw.dot + 1;
        target.origin = kw.origin;
        transition(target, Bundle{2u, wId, cId});
    }

    // Process one state exactly once (chart vectors grow dynamically, so the
    // cursor loop reaches states appended later in the same chart).
    void processState(int id) {
        const Key k = states[id].key; // copy: transitions may reallocate states
        const Grammar::Rule& rule = g.rules[k.rule];

        if (k.dot == static_cast<uint32_t>(rule.rhs.size())) {
            // Complete item: advance every waiter located at its origin chart.
            auto it = waiters.find(packPair(k.origin, static_cast<uint32_t>(rule.lhs)));
            if (it != waiters.end()) {
                vector<int> ws = it->second; // stable snapshot vs. map mutation
                for (int w : ws) emitCompletion(w, id);
            }
            return;
        }

        const int sym = rule.rhs[k.dot];
        if (g.isNonTerminal[sym]) {
            // Prediction: add every production of the expected nonterminal.
            const vector<int>& prods = g.rulesByLhs[sym];
            for (int rid : prods) {
                Key pk;
                pk.chart = k.chart;
                pk.rule = static_cast<uint32_t>(rid);
                pk.dot = 0;
                pk.origin = k.chart;
                seedState(pk);
            }
            // Retroactive matching for zero-width (epsilon) completions that
            // were registered before this waiter existed.
            auto it = completions.find(packPair(k.chart, static_cast<uint32_t>(sym)));
            if (it != completions.end()) {
                vector<int> cs = it->second;
                for (int c : cs) emitCompletion(id, c);
            }
        } else {
            // Scan the next terminal against the current token position.
            if (k.chart < static_cast<uint32_t>(n)) {
                if (terminalAt[k.chart] == sym) {
                    Key sk;
                    sk.chart = k.chart + 1;
                    sk.rule = k.rule;
                    sk.dot = k.dot + 1;
                    sk.origin = k.origin;
                    transition(sk, Bundle{1u, id, -1});
                }
            }
        }
    }

    ParseResult run() {
        ParseResult result;
        chart.assign(static_cast<size_t>(n) + 1, {});

        // Seed all START productions at chart 0 / origin 0.
        const vector<int>& startProds = g.rulesByLhs[g.start];
        for (int rid : startProds) {
            Key k;
            k.chart = 0;
            k.rule = static_cast<uint32_t>(rid);
            k.dot = 0;
            k.origin = 0;
            seedState(k);
        }

        for (int p = 0; p <= n; ++p) {
            for (size_t i = 0; i < chart[p].size(); ++i) {
                processState(chart[p][i]);
            }
        }

        result.forestNodes = static_cast<long long>(states.size());

        vector<int> roots;
        for (int id = 0; id < static_cast<int>(states.size()); ++id) {
            const Key& k = states[id].key;
            const Grammar::Rule& rule = g.rules[k.rule];
            if (k.chart == static_cast<uint32_t>(n) &&
                k.origin == 0 &&
                k.dot == static_cast<uint32_t>(rule.rhs.size()) &&
                rule.lhs == g.start) {
                roots.push_back(id);
            }
        }

        if (roots.empty()) {
            result.accepted = false;
            int farthest = 0;
            for (int p = 0; p <= n; ++p) {
                if (!chart[p].empty()) farthest = p;
            }
            result.errorPos = farthest;
            result.trees = "0";
            result.cyclic = false;
            return result;
        }

        // Dependency graph of the counting equations, reachable from the
        // accept states.
        vector<vector<int>> deps(states.size());
        for (int id = 0; id < static_cast<int>(states.size()); ++id) {
            for (const Bundle& b : states[id].bundles) {
                if (b.kind == 1u) deps[id].push_back(b.a);
                else if (b.kind == 2u) {
                    deps[id].push_back(b.a);
                    deps[id].push_back(b.b);
                }
            }
        }

        // Iterative DFS: detect a reachable cycle and build postorder.
        vector<unsigned char> color(states.size(), 0);
        vector<int> order;
        order.reserve(states.size());
        bool cyclic = false;

        for (int root : roots) {
            if (color[root] != 0) continue;
            vector<pair<int, size_t>> stack;
            color[root] = 1;
            stack.push_back(make_pair(root, static_cast<size_t>(0)));
            while (!stack.empty()) {
                const int u = stack.back().first;
                size_t& idx = stack.back().second;
                if (idx < deps[u].size()) {
                    const int v = deps[u][idx++];
                    if (color[v] == 0) {
                        color[v] = 1;
                        stack.push_back(make_pair(v, static_cast<size_t>(0)));
                    } else if (color[v] == 1) {
                        cyclic = true;
                    }
                } else {
                    color[u] = 2;
                    order.push_back(u);
                    stack.pop_back();
                }
            }
        }

        if (cyclic) {
            result.accepted = true;
            result.cyclic = true;
            result.trees = "INF";
            return result;
        }

        // Acyclic: evaluate equations in dependency-first postorder.
        vector<BigInt> value(states.size());
        for (int u : order) {
            BigInt acc;
            for (const Bundle& b : states[u].bundles) {
                BigInt term(0);
                if (b.kind == 0u) {
                    term = BigInt(1);
                } else if (b.kind == 1u) {
                    term = value[b.a];
                } else if (b.kind == 2u) {
                    term = BigInt::multiply(value[b.a], value[b.b]);
                }
                acc.add(term);
            }
            value[u] = std::move(acc);
        }

        BigInt total(0);
        for (int r : roots) total.add(value[r]);

        result.accepted = true;
        result.cyclic = false;
        result.trees = total.decimal();
        return result;
    }
};

static ParseResult evaluateGrammar(const Grammar& g, const vector<string>& tokens) {
    vector<int> terminalAt(tokens.size(), -1);
    for (size_t i = 0; i < tokens.size(); ++i) {
        auto it = g.symbolId.find(tokens[i]);
        if (it != g.symbolId.end() && g.isNonTerminal[it->second] == 0u) {
            terminalAt[i] = it->second;
        }
    }
    EarleyEngine engine(g, terminalAt, static_cast<int>(tokens.size()));
    return engine.run();
}

// ---------------------------------------------------------------------------
// Built-in performance / correctness stress suite.
// ---------------------------------------------------------------------------
struct BenchCase {
    string name;
    string grammar;
    vector<string> tokens;
    bool expectAccepted = true;
    bool expectCyclic = false;
    string expectTrees = "0";
    int expectPos = -1;
    bool catalanFlag = false;
    bool cycleFlag = false;
};

static const char* const G_CAT =
    "START E\n"
    "RULE E -> E + E\n"
    "RULE E -> E * E\n"
    "RULE E -> n\n";

static const char* const G_SS =
    "START S\n"
    "RULE S -> S S\n"
    "RULE S -> a\n";

static const char* const G_LONG =
    "START S\n"
    "RULE S -> S A\n"
    "RULE S -> A\n"
    "RULE A -> L M t\n"
    "RULE L -> l L\n"
    "RULE L -> EPS\n"
    "RULE M -> m M\n"
    "RULE M -> EPS\n";

static const char* const G_DEEP =
    "START S\n"
    "RULE S -> S Q\n"
    "RULE S -> Q\n"
    "RULE Q -> P R N t\n"
    "RULE P -> u P\n"
    "RULE P -> EPS\n"
    "RULE R -> V W\n"
    "RULE V -> v V\n"
    "RULE V -> EPS\n"
    "RULE W -> w W\n"
    "RULE W -> EPS\n"
    "RULE N -> M\n"
    "RULE M -> EPS\n";

// Exact Catalan numbers C_0 .. C_24 (independent reference constants).
static const char* const CATALAN[25] = {
    "1", "1", "2", "5", "14", "42", "132", "429", "1430", "4862",
    "16796", "58786", "208012", "742900", "2674440", "9694845",
    "35357670", "129644790", "477638700", "1767263190",
    "6564120420", "24466267020", "91482563640", "343059613650",
    "1289904147324"
};

static vector<string> repeatedTokens(const string& s, int count) {
    vector<string> v;
    v.reserve(static_cast<size_t>(count));
    for (int i = 0; i < count; ++i) v.push_back(s);
    return v;
}

static vector<string> catalanAllPlus(int leaves) {
    vector<string> v;
    v.reserve(static_cast<size_t>(2 * leaves - 1));
    for (int i = 0; i < leaves; ++i) {
        if (i > 0) v.push_back("+");
        v.push_back("n");
    }
    return v;
}

static vector<string> catalanMixed(int leaves, int pattern) {
    vector<string> v;
    v.reserve(static_cast<size_t>(2 * leaves - 1));
    for (int i = 0; i < leaves; ++i) {
        if (i > 0) {
            char op;
            if (pattern == 0) op = (i % 2 == 0) ? '*' : '+';
            else if (pattern == 1) op = (i % 3 == 0) ? '*' : '+';
            else op = ((i * 7 + 3) % 5 < 2) ? '*' : '+';
            v.push_back(string(1, op));
        }
        v.push_back("n");
    }
    return v;
}

static vector<string> blockTokens(int lc, int mc, int blocks) {
    vector<string> v;
    v.reserve(static_cast<size_t>(blocks) * static_cast<size_t>(lc + mc + 1));
    for (int b = 0; b < blocks; ++b) {
        for (int i = 0; i < lc; ++i) v.push_back("l");
        for (int i = 0; i < mc; ++i) v.push_back("m");
        v.push_back("t");
    }
    return v;
}

static BenchCase acceptedCount(string name, string grammar, vector<string> tokens,
                               string expected, bool catalanFlag = false) {
    BenchCase c;
    c.name = std::move(name);
    c.grammar = std::move(grammar);
    c.tokens = std::move(tokens);
    c.expectAccepted = true;
    c.expectCyclic = false;
    c.expectTrees = std::move(expected);
    c.catalanFlag = catalanFlag;
    return c;
}

static BenchCase acceptedCycle(string name, string grammar, vector<string> tokens) {
    BenchCase c;
    c.name = std::move(name);
    c.grammar = std::move(grammar);
    c.tokens = std::move(tokens);
    c.expectAccepted = true;
    c.expectCyclic = true;
    c.expectTrees = "INF";
    c.cycleFlag = true;
    return c;
}

static BenchCase rejectedAt(string name, string grammar, vector<string> tokens, int pos) {
    BenchCase c;
    c.name = std::move(name);
    c.grammar = std::move(grammar);
    c.tokens = std::move(tokens);
    c.expectAccepted = false;
    c.expectCyclic = false;
    c.expectTrees = "0";
    c.expectPos = pos;
    return c;
}

static vector<BenchCase> buildBenchCases() {
    vector<BenchCase> cs;
    cs.reserve(96);
    auto add = [&cs](BenchCase c) { cs.push_back(std::move(c)); };

    // --- High-ambiguity expression grammar: exact Catalan counts -----------
    for (int leaves = 1; leaves <= 25; ++leaves) {
        const bool flagship = (leaves == 15 || leaves == 20 || leaves == 25);
        add(acceptedCount("cat_plus_leaves_" + to_string(leaves), G_CAT,
                          catalanAllPlus(leaves), CATALAN[leaves - 1], flagship));
    }
    add(acceptedCount("cat_mixed_15", G_CAT, catalanMixed(15, 0),
                      CATALAN[14], true));
    add(acceptedCount("cat_mixed_20", G_CAT, catalanMixed(20, 1),
                      CATALAN[19], true));
    add(acceptedCount("cat_mixed_25", G_CAT, catalanMixed(25, 2),
                      CATALAN[24], true));

    // --- Pure concatenation ambiguity S -> S S | a --------------------------
    const int ssK[] = {1, 2, 3, 4, 5, 6, 8, 10, 12};
    for (int k : ssK) {
        add(acceptedCount("ss_concat_" + to_string(k), G_SS,
                         repeatedTokens("a", k), CATALAN[k - 1]));
    }

    // --- Multi-layer nullable / empty-rule structures ----------------------
    add(acceptedCount("null_ab_empty",
        "START S\nRULE S -> A B\nRULE A -> EPS\nRULE B -> EPS\n",
        {}, "1"));
    add(acceptedCount("null_chain_3",
        "START A\nRULE A -> EPS\nRULE A -> C\nRULE C -> EPS\n",
        {}, "2"));
    add(acceptedCount("null_xyz",
        "START S\nRULE S -> A B C\nRULE A -> EPS\nRULE B -> EPS\n"
        "RULE C -> EPS\n",
        {}, "1"));
    add(acceptedCount("null_branch_chain",
        "START S\nRULE S -> A\nRULE A -> EPS\nRULE A -> B\nRULE B -> EPS\n"
        "RULE B -> C\nRULE C -> EPS\n",
        {}, "3"));
    add(acceptedCount("null_ab_a_present",
        "START S\nRULE S -> A B\nRULE A -> EPS\nRULE A -> a\nRULE B -> EPS\n",
        {"a"}, "1"));
    add(acceptedCount("null_ab_a_empty",
        "START S\nRULE S -> A B\nRULE A -> EPS\nRULE A -> a\nRULE B -> EPS\n",
        {}, "1"));
    add(acceptedCount("null_double_a_one",
        "START S\nRULE S -> A A\nRULE A -> EPS\nRULE A -> a\n",
        {"a"}, "2"));
    add(acceptedCount("null_double_a_empty",
        "START S\nRULE S -> A A\nRULE A -> EPS\nRULE A -> a\n",
        {}, "1"));
    add(acceptedCount("null_deep_layers",
        "START S\nRULE S -> X Y Z\nRULE X -> P Q\nRULE P -> EPS\n"
        "RULE Q -> EPS\nRULE Y -> EPS\nRULE Z -> R\nRULE R -> EPS\n",
        {}, "1"));
    add(acceptedCount("null_branch_product",
        "START S\nRULE S -> A B\nRULE A -> EPS\nRULE A -> C\nRULE C -> EPS\n"
        "RULE B -> EPS\nRULE B -> D\nRULE D -> EPS\n",
        {}, "4"));
    add(acceptedCount("null_double_a_three_reject",
        "START S\nRULE S -> A A\nRULE A -> EPS\nRULE A -> a\n",
        {"a", "a", "a"}, "0")); // handled below as rejection override
    cs.back().expectAccepted = false;
    cs.back().expectCyclic = false;
    cs.back().expectTrees = "0";
    cs.back().expectPos = 2;

    // --- Long sequences with nested nullable modifiers + left recursion ----
    add(acceptedCount("long_plain_t_1800", G_LONG, repeatedTokens("t", 1800), "1"));
    add(acceptedCount("long_blocks_2_3_x300", G_LONG, blockTokens(2, 3, 300), "1"));
    add(acceptedCount("long_plain_t_2500", G_LONG, repeatedTokens("t", 2500), "1"));
    add(acceptedCount("long_blocks_1_1_x700", G_LONG, blockTokens(1, 1, 700), "1"));
    add(acceptedCount("long_plain_t_1500", G_LONG, repeatedTokens("t", 1500), "1"));
    add(acceptedCount("long_blocks_3_2_x200", G_LONG, blockTokens(3, 2, 200), "1"));
    add(acceptedCount("long_deep_t_1200", G_DEEP, repeatedTokens("t", 1200), "1"));
    add(acceptedCount("long_blocks_4_4_x200", G_LONG, blockTokens(4, 4, 200), "1"));

    // --- Infinite ambiguity: reachable derivation cycles -------------------
    add(acceptedCycle("cyc_unit_basic",
        "START S\nRULE S -> A\nRULE A -> B\nRULE B -> A\nRULE B -> a\n",
        {"a"}));
    add(acceptedCycle("cyc_self_eps",
        "START S\nRULE S -> S\nRULE S -> EPS\n", {}));
    add(acceptedCycle("cyc_unit_eps",
        "START S\nRULE S -> A\nRULE A -> S\nRULE S -> EPS\n", {}));
    add(acceptedCycle("cyc_ab_a",
        "START A\nRULE A -> B\nRULE B -> A\nRULE A -> a\nRULE B -> b\n",
        {"a"}));
    add(acceptedCycle("cyc_ab_b",
        "START A\nRULE A -> B\nRULE B -> A\nRULE A -> a\nRULE B -> b\n",
        {"b"}));
    add(acceptedCycle("cyc_null_list_a",
        "START S\nRULE S -> A S\nRULE S -> EPS\nRULE A -> EPS\nRULE A -> a\n",
        {"a"}));
    add(acceptedCycle("cyc_null_list_empty",
        "START S\nRULE S -> A S\nRULE S -> EPS\nRULE A -> EPS\nRULE A -> a\n",
        {}));
    add(acceptedCycle("cyc_xy_eps",
        "START X\nRULE X -> Y\nRULE Y -> X\nRULE X -> EPS\n", {}));
    add(acceptedCycle("cyc_null_prefix_rec",
        "START S\nRULE S -> A S\nRULE S -> a\nRULE A -> EPS\n", {"a"}));
    add(acceptedCycle("cyc_s_t_u",
        "START S\nRULE S -> T\nRULE T -> S\nRULE S -> U\nRULE U -> a\n",
        {"a"}));
    add(acceptedCycle("cyc_deep_unit_ring",
        "START Z\nRULE Z -> Y\nRULE Y -> X\nRULE X -> W\nRULE W -> Z\n"
        "RULE W -> z\n", {"z"}));
    add(acceptedCycle("cyc_null_modifier_loop",
        "START S\nRULE S -> Q\nRULE Q -> P t\nRULE P -> U P\n"
        "RULE P -> EPS\nRULE U -> EPS\n", {"t"}));

    // Cycles present in the grammar but unreachable / non-pumping for the
    // concrete input must NOT be flagged as infinite.
    add(acceptedCount("cycle_dead_unreachable",
        "START S\nRULE S -> a\nRULE X -> Y\nRULE Y -> X\nRULE Y -> y\n",
        {"a"}, "1"));
    add(acceptedCount("leftrec_one_a",
        "START S\nRULE S -> S a\nRULE S -> a\n", {"a"}, "1"));
    add(acceptedCount("leftrec_two_a",
        "START S\nRULE S -> S a\nRULE S -> a\n", {"a", "a"}, "1"));
    add(acceptedCount("rightrec_long",
        "START S\nRULE S -> a S\nRULE S -> EPS\n",
        repeatedTokens("a", 50), "1"));

    // --- Farthest failure position cases ----------------------------------
    const char* const G_ABC = "START S\nRULE S -> a b c\n";
    const char* const G_AB = "START S\nRULE S -> A B\nRULE A -> a\nRULE B -> b\n";
    add(rejectedAt("err_double_plus", G_CAT,
                   {"n", "+", "+", "n"}, 2));
    add(rejectedAt("err_trailing_op", G_CAT, {"n", "+"}, 2));
    add(rejectedAt("err_leading_op", G_CAT, {"+", "n"}, 0));
    add(rejectedAt("err_end_op", G_CAT, {"n", "+", "n", "+"}, 4));
    add(rejectedAt("err_bad_last", G_CAT, {"n", "+", "n", "x"}, 3));
    add(rejectedAt("err_unknown_token", G_CAT, {"foo"}, 0));
    add(rejectedAt("err_deep_bad", G_CAT,
                   {"n", "+", "n", "+", "n", "+", "n", "+", "n", "?"}, 9));
    add(rejectedAt("err_abc_mid", G_ABC, {"a", "b", "x"}, 2));
    add(rejectedAt("err_abc_early", G_ABC, {"a", "x", "b"}, 1));
    add(rejectedAt("err_abc_incomplete", G_ABC, {"a", "b"}, 2));
    add(rejectedAt("err_abc_empty", G_ABC, {}, 0));
    add(rejectedAt("err_ab_third", G_AB, {"a", "b", "c"}, 2));
    add(rejectedAt("err_ab_second", G_AB, {"a", "c"}, 1));
    add(rejectedAt("err_long_then_l", G_LONG, {"t", "l"}, 2));
    add(rejectedAt("err_eps_start_token",
        "START S\nRULE S -> EPS\n", {"x"}, 0));
    add(rejectedAt("err_eps_grammar_long_token",
        "START S\nRULE S -> EPS\n", repeatedTokens("x", 10), 0));
    add(rejectedAt("err_gap_after_null",
        "START S\nRULE S -> A B\nRULE A -> EPS\nRULE A -> a\nRULE B -> b\n",
        {"a", "a"}, 1));

    return cs;
}

static long long peakRssBytes() {
#if defined(__APPLE__)
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0) return static_cast<long long>(ru.ru_maxrss);
    return 0; // Darwin reports ru_maxrss in bytes
#elif defined(__linux__)
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0)
        return static_cast<long long>(ru.ru_maxrss) * 1024LL; // Linux reports KiB
    return 0;
#else
    return 0;
#endif
}

static int runBench() {
    vector<BenchCase> cases = buildBenchCases();

    int failures = 0;
    int catalanChecks = 0;
    int cycleChecks = 0;
    bool catalanOk = true;
    bool cycleOk = true;
    long long totalTokens = 0;

    const auto t0 = chrono::steady_clock::now();
    for (const BenchCase& c : cases) {
        totalTokens += static_cast<long long>(c.tokens.size());

        Grammar g;
        istringstream gin(c.grammar);
        if (!parseGrammarStream(gin, g)) {
            cerr << "BENCH grammar invalid: " << c.name << "\n";
            ++failures;
            if (c.catalanFlag) catalanOk = false;
            if (c.cycleFlag) cycleOk = false;
            continue;
        }

        const ParseResult r = evaluateGrammar(g, c.tokens);
        bool pass = true;
        string got;
        string want;

        if (!c.expectAccepted) {
            if (r.accepted || r.errorPos != c.expectPos) {
                pass = false;
                got = string("accepted=") + (r.accepted ? "true" : "false") +
                      " error_pos=" + to_string(r.errorPos);
                want = string("rejected error_pos=") + to_string(c.expectPos);
            }
        } else if (c.expectCyclic) {
            if (!r.accepted || !r.cyclic || r.trees != "INF") {
                pass = false;
                got = string("accepted=") + (r.accepted ? "true" : "false") +
                      " cyclic=" + (r.cyclic ? "true" : "false") +
                      " trees=" + r.trees;
                want = "accepted cyclic=true trees=INF";
            }
        } else {
            if (!r.accepted || r.cyclic || r.trees != c.expectTrees) {
                pass = false;
                got = string("accepted=") + (r.accepted ? "true" : "false") +
                      " cyclic=" + (r.cyclic ? "true" : "false") +
                      " trees=" + r.trees + " error_pos=" + to_string(r.errorPos);
                want = string("accepted trees=") + c.expectTrees;
            }
        }

        if (c.catalanFlag) {
            ++catalanChecks;
            if (!pass) catalanOk = false;
        }
        if (c.cycleFlag) {
            ++cycleChecks;
            if (!(r.accepted && r.cyclic)) cycleOk = false;
        }

        if (!pass) {
            ++failures;
            cerr << "BENCH FAIL [" << c.name << "] got {" << got << "} want {"
                 << want << "}\n";
        }
    }
    const auto t1 = chrono::steady_clock::now();
    const double seconds =
        chrono::duration_cast<chrono::duration<double>>(t1 - t0).count();
    const long long rss = peakRssBytes();

    const bool scaleOk =
        static_cast<int>(cases.size()) >= 60 && totalTokens >= 12000;
    const bool ok = failures == 0 && scaleOk && catalanOk && cycleOk &&
                   catalanChecks >= 3 && cycleChecks >= 8;

    cout << "{\"ok\":" << (ok ? "true" : "false")
         << ",\"cases\":" << cases.size()
         << ",\"total_tokens\":" << totalTokens
         << ",\"catalan_ok\":" << (catalanOk ? "true" : "false")
         << ",\"cycle_ok\":" << (cycleOk ? "true" : "false")
         << ",\"failures\":" << failures
         << ",\"seconds\":" << fixed << setprecision(6) << seconds
         << ",\"peak_rss_bytes\":" << rss
         << "}\n";
    return ok ? 0 : 1;
}

static void printInvalidJson() {
    cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
}

static int runParse(const string grammarPath, const string tokensPath) {
    Grammar g;
    if (!loadGrammarFile(grammarPath, g)) {
        printInvalidJson();
        return 1;
    }
    vector<string> tokens;
    if (!loadTokenFile(tokensPath, tokens)) {
        printInvalidJson();
        return 1;
    }

    const ParseResult r = evaluateGrammar(g, tokens);
    if (!r.accepted) {
        cout << "{\"ok\":true,\"accepted\":false,\"error_pos\":" << r.errorPos
             << ",\"trees\":\"0\",\"cyclic\":false}\n";
    } else if (r.cyclic) {
        cout << "{\"ok\":true,\"accepted\":true,\"trees\":\"INF\","
                "\"cyclic\":true,\"forest_nodes\":" << r.forestNodes << "}\n";
    } else {
        cout << "{\"ok\":true,\"accepted\":true,\"trees\":\"" << r.trees
             << "\",\"cyclic\":false,\"forest_nodes\":" << r.forestNodes << "}\n";
    }
    return 0;
}

int main(int argc, char** argv) {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);

    if (argc == 2 && string(argv[1]) == "bench") {
        return runBench();
    }
    if (argc == 4 && string(argv[1]) == "parse") {
        return runParse(string(argv[2]), string(argv[3]));
    }
    printInvalidJson();
    return 1;
}

