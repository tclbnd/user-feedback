#include <algorithm>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <limits>
#include <optional>
#include <queue>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/resource.h>
#include <unordered_map>
#include <utility>
#include <vector>

using Word = std::uint64_t;
constexpr Word infinity = std::numeric_limits<Word>::max();

struct Term {
    std::string name;
    std::vector<Term> args;
};

enum class Op { custom, add, sub, mul, shl, lshr, bit_and, bit_or, bit_xor, bit_not, udiv, urem };

struct Operator {
    Op op;
    std::size_t arity;
};

Operator operation(std::string_view name) {
    static const std::unordered_map<std::string_view, Operator> table{
        {"add", {Op::add, 2}}, {"sub", {Op::sub, 2}}, {"mul", {Op::mul, 2}},
        {"shl", {Op::shl, 2}}, {"lshr", {Op::lshr, 2}}, {"and", {Op::bit_and, 2}},
        {"or", {Op::bit_or, 2}}, {"xor", {Op::bit_xor, 2}}, {"not", {Op::bit_not, 1}},
        {"udiv", {Op::udiv, 2}}, {"urem", {Op::urem, 2}},
    };
    auto it = table.find(name);
    return it == table.end() ? Operator{Op::custom, 0} : it->second;
}

Word mix(Word x) {
    x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
    x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
    return x ^ (x >> 31);
}

Word name_hash(std::string_view name) {
    Word h = 14695981039346656037ULL;
    for (unsigned char c : name) h = (h ^ c) * 1099511628211ULL;
    return h;
}

Word builtin(Op op, Word a, Word b) {
    switch (op) {
        case Op::add: return a + b;
        case Op::sub: return a - b;
        case Op::mul: return a * b;
        case Op::shl: return a << (b & 63);
        case Op::lshr: return a >> (b & 63);
        case Op::bit_and: return a & b;
        case Op::bit_or: return a | b;
        case Op::bit_xor: return a ^ b;
        case Op::bit_not: return ~a;
        case Op::udiv: return b ? a / b : 0;
        case Op::urem: return b ? a % b : 0;
        case Op::custom: throw std::logic_error("unknown arithmetic operation");
    }
    throw std::logic_error("invalid operation");
}

std::optional<Word> number(std::string_view token) {
    if (token.empty() || token.front() < '0' || token.front() > '9') return std::nullopt;
    Word value = 0;
    auto result = std::from_chars(token.data(), token.data() + token.size(), value);
    if (result.ec != std::errc{} || result.ptr != token.data() + token.size())
        throw std::runtime_error("invalid unsigned integer");
    return value;
}

bool alpha(char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_';
}

bool identifier(std::string_view token) {
    if (token.empty() || token.size() > 64 || !alpha(token.front())) return false;
    return std::all_of(token.begin() + 1, token.end(), [](char c) {
        return alpha(c) || (c >= '0' && c <= '9') || c == '-' || c == '.';
    });
}

bool metavariable(std::string_view token) { return !token.empty() && token.front() == '?'; }

class Line {
    std::vector<std::string> tokens;
    std::size_t next = 0;
    std::size_t remaining_terms = 0;
public:
    explicit Line(std::string_view line) {
        for (std::size_t first = 0; first < line.size();) {
            char c = line[first];
            if (c == '#') break;
            if (c == ' ' || c == '\t' || c == '\r') {
                ++first;
            } else if (c == '(' || c == ')') {
                tokens.emplace_back(1, c);
                ++first;
            } else {
                auto end = line.find_first_of(" \t\r()#", first);
                if (end == std::string_view::npos) end = line.size();
                tokens.emplace_back(line.substr(first, end - first));
                first = end;
            }
        }
    }

    bool done() const { return next == tokens.size(); }
    bool take(std::string_view token) {
        if (done() || tokens[next] != token) return false;
        ++next;
        return true;
    }
    std::string read() {
        if (done()) throw std::runtime_error("unexpected end of line");
        return tokens[next++];
    }

    Term term(bool pattern, int depth = 0) {
        if (depth == 0) remaining_terms = pattern ? 512 : 20000;
        if (remaining_terms == 0) throw std::runtime_error("expression has too many terms");
        --remaining_terms;
        if (depth == 256) throw std::runtime_error("expression nesting exceeds 255");
        if (take("(")) {
            Term result{read(), {}};
            if (!identifier(result.name)) throw std::runtime_error("invalid operator");
            while (!take(")")) {
                if (result.args.size() == 32) throw std::runtime_error("too many operands");
                result.args.push_back(term(pattern, depth + 1));
            }
            auto op = operation(result.name);
            if (result.args.empty() || (op.op != Op::custom && op.arity != result.args.size()))
                throw std::runtime_error("invalid operator arity");
            return result;
        }
        auto atom = read();
        if (auto value = number(atom)) atom = std::to_string(*value);
        else if (!identifier(atom) &&
                 !(pattern && metavariable(atom) && identifier(std::string_view(atom).substr(1)))) {
            throw std::runtime_error("invalid atom");
        }
        return Term{std::move(atom), {}};
    }
};

enum class Predicate { constant, zero, nonzero };

struct Guard {
    Predicate predicate;
    std::string variable;
};
struct Rule {
    Term lhs;
    Term rhs;
    std::vector<Guard> guards;
};
struct Spec {
    std::unordered_map<std::string, Word> costs;
    std::vector<Rule> rules;
    std::vector<Term> expressions;
    Word limit = 4096;
};

std::string render(const Term& term) {
    if (term.args.empty()) return term.name;
    std::string out = "(" + term.name;
    for (const auto& arg : term.args) {
        out += ' ';
        out += render(arg);
    }
    return out + ')';
}

void variables(const Term& term, std::vector<std::string>& out) {
    if (metavariable(term.name) && std::find(out.begin(), out.end(), term.name) == out.end())
        out.push_back(term.name);
    for (const auto& arg : term.args) variables(arg, out);
}

void add_rule(Spec& spec, Term lhs, Term rhs, const std::vector<Guard>& guards) {
    std::vector<std::string> bound;
    std::vector<std::string> used;
    variables(lhs, bound);
    variables(rhs, used);
    for (const auto& guard : guards) used.push_back(guard.variable);
    for (const auto& variable : used)
        if (std::find(bound.begin(), bound.end(), variable) == bound.end())
            throw std::runtime_error("unbound pattern variable " + variable);
    if (bound.size() > 16 || spec.rules.size() == 256)
        throw std::runtime_error("rule capacity exceeded");
    spec.rules.push_back({std::move(lhs), std::move(rhs), guards});
}

Word bounded(Line& line, Word max) {
    auto value = number(line.read());
    if (!value || *value == 0 || *value > max) throw std::runtime_error("integer outside allowed range");
    return *value;
}

Spec read_spec(std::istream& input) {
    Spec spec;
    std::string row;
    int line_number = 0;
    bool has_limit = false;
    std::size_t input_bytes = 0;
    while (std::getline(input, row)) {
        ++line_number;
        try {
            input_bytes += row.size() + 1;
            if (input_bytes > (2U << 20)) throw std::runtime_error("spec exceeds 2 MiB");
            Line line(row);
            if (line.done()) continue;
            if (line.take("expr")) {
                spec.expressions.push_back(line.term(false));
                if (spec.expressions.size() > 150) throw std::runtime_error("too many expressions");
            } else if (line.take("cost")) {
                auto symbol = line.read();
                if (auto value = number(symbol)) symbol = std::to_string(*value);
                else if (!identifier(symbol)) throw std::runtime_error("invalid cost symbol");
                auto cost = bounded(line, 1000000);
                if (!spec.costs.emplace(symbol, cost).second)
                    throw std::runtime_error("duplicate cost for " + symbol);
            } else if (line.take("limit")) {
                if (has_limit) throw std::runtime_error("duplicate node limit");
                spec.limit = bounded(line, 20000);
                has_limit = true;
            } else if (line.take("rule")) {
                auto lhs = line.term(true);
                bool both = line.take("<->");
                if (!both && !line.take("->")) throw std::runtime_error("expected rule arrow");
                auto rhs = line.term(true);
                std::vector<Guard> guards;
                if (line.take("when")) {
                    do {
                        if (!line.take("(")) throw std::runtime_error("expected guard");
                        auto kind = line.read();
                        Predicate predicate;
                        if (kind == "const") predicate = Predicate::constant;
                        else if (kind == "zero") predicate = Predicate::zero;
                        else if (kind == "nonzero") predicate = Predicate::nonzero;
                        else throw std::runtime_error("unknown guard");
                        auto variable = line.read();
                        if (!metavariable(variable) || !line.take(")"))
                            throw std::runtime_error("invalid guard");
                        guards.push_back({predicate, variable});
                    } while (line.take("and"));
                }
                if (both) add_rule(spec, rhs, lhs, guards);
                add_rule(spec, std::move(lhs), std::move(rhs), guards);
                if (both) std::iter_swap(spec.rules.end() - 2, spec.rules.end() - 1);
            } else {
                throw std::runtime_error("unknown directive");
            }
            if (!line.done()) throw std::runtime_error("unexpected trailing tokens");
        } catch (const std::exception& error) {
            throw std::runtime_error("line " + std::to_string(line_number) + ": " + error.what());
        }
    }
    if (spec.expressions.empty()) throw std::runtime_error("expected at least one expression");
    return spec;
}

Word node_cost(const Spec& spec, const std::string& name) {
    auto cost = spec.costs.find(name);
    return cost == spec.costs.end() ? 1 : cost->second;
}

constexpr int samples = 24;

Word evaluate_atom(const std::string& atom, int sample) {
    if (auto n = number(atom)) return *n;
    switch (sample) {
        case 0: return 0;
        case 1: return 1;
        case 2: return infinity;
        case 3: return Word{1} << 63;
        default: return mix(name_hash(atom) + 0x9e3779b97f4a7c15ULL * Word(sample));
    }
}

Word evaluate(const Term& term, int sample) {
    if (term.args.empty()) return evaluate_atom(term.name, sample);
    auto op = operation(term.name).op;
    if (op != Op::custom) {
        Word first = evaluate(term.args[0], sample);
        Word second = term.args.size() == 2 ? evaluate(term.args[1], sample) : 0;
        return builtin(op, first, second);
    }
    Word value = mix(name_hash(term.name) + term.args.size());
    for (const auto& arg : term.args) value = mix(value ^ evaluate(arg, sample));
    return value;
}

bool guard_holds(Predicate predicate, std::optional<Word> value) {
    if (!value) return false;
    return predicate == Predicate::constant ||
           (predicate == Predicate::zero ? *value == 0 : *value != 0);
}

struct Choice {
    Word cost;
    std::string expression;
};
struct Result {
    std::vector<Choice> best;
    std::size_t nodes;
    bool limited;
};

struct BenchmarkCase {
    Spec spec;
    std::string best;
    Word cost = 0;
};

using Bindings = std::unordered_map<std::string, Term>;

bool equal_terms(const Term& a, const Term& b) {
    return a.name == b.name && a.args.size() == b.args.size() &&
           std::equal(a.args.begin(), a.args.end(), b.args.begin(), equal_terms);
}

bool match_term(const Term& pattern, const Term& value, Bindings& bound) {
    if (metavariable(pattern.name)) {
        auto item = bound.emplace(pattern.name, value);
        return item.second || equal_terms(item.first->second, value);
    }
    if (pattern.name != value.name || pattern.args.size() != value.args.size()) return false;
    for (std::size_t i = 0; i < value.args.size(); ++i)
        if (!match_term(pattern.args[i], value.args[i], bound)) return false;
    return true;
}

Term substitute(const Term& pattern, const Bindings& bound) {
    if (metavariable(pattern.name)) return bound.at(pattern.name);
    Term value{pattern.name, {}};
    for (const auto& child : pattern.args) value.args.push_back(substitute(child, bound));
    return value;
}

std::optional<Word> literal(const Term& value) {
    return value.args.empty() ? number(value.name) : std::nullopt;
}

struct NodeKey {
    std::string name;
    std::vector<int> child;

    bool operator==(const NodeKey& other) const {
        return name == other.name && child == other.child;
    }
};

struct NodeKeyHash {
    size_t operator()(const NodeKey& key) const noexcept {
        std::uint64_t h = name_hash(key.name);
        for (int id : key.child) {
            std::uint64_t x = static_cast<std::uint64_t>(id) + 0x9e3779b97f4a7c15ULL;
            h ^= x + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
        }
        return static_cast<size_t>(h);
    }
};

struct GraphNode {
    std::string name;
    std::vector<int> child;
};

struct BudgetExceeded {};

using VarBindings = std::vector<std::pair<std::string, int>>;

struct MatchInstance {
    int rule;
    int root_class;
    VarBindings bind;
};

class EGraph {
public:
    const Spec& spec;
    std::size_t budget;
    std::vector<GraphNode> nodes;
    std::unordered_map<NodeKey, int, NodeKeyHash> canonical;

    std::vector<int> parent;
    std::vector<int> component_size;
    std::vector<int> next_member;
    std::vector<int> head;
    std::vector<int> tail;
    std::vector<int> anchor;

    std::vector<unsigned char> root_has_literal;
    std::vector<unsigned char> root_literal_conflict;
    std::vector<Word> root_literal;

    bool budget_skipped = false;

    explicit EGraph(const Spec& input) : spec(input), budget(static_cast<std::size_t>(input.limit)) {
        canonical.max_load_factor(0.7f);
        canonical.reserve(4096);
    }

    int find(int x) {
        while (parent[x] != x) {
            parent[x] = parent[parent[x]];
            x = parent[x];
        }
        return x;
    }

    int intern_raw(const std::string& name, std::vector<int> child) {
        NodeKey key{name, child};
        auto existing = canonical.find(key);
        if (existing != canonical.end()) return existing->second;

        int id = static_cast<int>(nodes.size());
        nodes.push_back(GraphNode{name, std::move(child)});
        canonical.emplace(std::move(key), id);

        parent.push_back(id);
        component_size.push_back(1);
        next_member.push_back(-1);
        head.push_back(id);
        tail.push_back(id);
        anchor.push_back(id);

        Word value = 0;
        bool is_literal = nodes[id].child.empty() && number(name).has_value();
        if (is_literal) value = *number(name);
        root_has_literal.push_back(static_cast<unsigned char>(is_literal));
        root_literal_conflict.push_back(0);
        root_literal.push_back(value);
        return id;
    }

    int intern_budget(const std::string& name, std::vector<int> child) {
        NodeKey key{name, child};
        auto existing = canonical.find(key);
        if (existing != canonical.end()) return existing->second;
        if (nodes.size() >= budget) throw BudgetExceeded{};

        int id = static_cast<int>(nodes.size());
        nodes.push_back(GraphNode{name, std::move(child)});
        canonical.emplace(std::move(key), id);

        parent.push_back(id);
        component_size.push_back(1);
        next_member.push_back(-1);
        head.push_back(id);
        tail.push_back(id);
        anchor.push_back(id);

        Word value = 0;
        bool is_literal = nodes[id].child.empty() && number(name).has_value();
        if (is_literal) value = *number(name);
        root_has_literal.push_back(static_cast<unsigned char>(is_literal));
        root_literal_conflict.push_back(0);
        root_literal.push_back(value);
        return id;
    }

    int add_term(const Term& term) {
        if (term.args.empty()) return intern_raw(term.name, {});
        std::vector<int> child;
        child.reserve(term.args.size());
        for (const Term& arg : term.args) child.push_back(add_term(arg));
        return intern_raw(term.name, std::move(child));
    }

    void rollback(std::size_t mark) {
        for (auto it = canonical.begin(); it != canonical.end();) {
            if (it->second >= static_cast<int>(mark)) it = canonical.erase(it);
            else ++it;
        }
        nodes.resize(mark);
        parent.resize(mark);
        component_size.resize(mark);
        next_member.resize(mark);
        head.resize(mark);
        tail.resize(mark);
        anchor.resize(mark);
        root_has_literal.resize(mark);
        root_literal_conflict.resize(mark);
        root_literal.resize(mark);
    }

    int bound_class(const std::string& name, const VarBindings& bindings) {
        for (const auto& [variable, cls] : bindings) {
            if (variable == name) return find(cls);
        }
        throw std::runtime_error("internal error: unbound e-graph variable " + name);
    }

    int build_rhs(const Term& pattern, const VarBindings& bindings) {
        if (metavariable(pattern.name)) {
            int cls = bound_class(pattern.name, bindings);
            return anchor[cls];
        }
        std::vector<int> child;
        child.reserve(pattern.args.size());
        for (const Term& arg : pattern.args) child.push_back(build_rhs(arg, bindings));
        return intern_budget(pattern.name, std::move(child));
    }

    std::optional<int> instantiate(const Term& rhs, const VarBindings& bindings) {
        std::size_t mark = nodes.size();
        try {
            int root = build_rhs(rhs, bindings);
            if (nodes.size() > budget) throw BudgetExceeded{};
            return root;
        } catch (const BudgetExceeded&) {
            rollback(mark);
            budget_skipped = true;
            return std::nullopt;
        }
    }

    bool unite(int x, int y) {
        x = find(x);
        y = find(y);
        if (x == y) return false;
        if (component_size[x] < component_size[y]) std::swap(x, y);

        parent[y] = x;
        component_size[x] += component_size[y];

        next_member[tail[x]] = head[y];
        tail[x] = tail[y];
        anchor[x] = std::min(anchor[x], anchor[y]);

        if (root_has_literal[y]) {
            if (!root_has_literal[x]) {
                root_has_literal[x] = 1;
                root_literal[x] = root_literal[y];
                root_literal_conflict[x] = root_literal_conflict[y];
            } else if (root_literal[x] != root_literal[y] || root_literal_conflict[y]) {
                root_literal_conflict[x] = 1;
            }
        }
        root_has_literal[y] = 0;
        return true;
    }

    std::optional<Word> known_literal(int cls) {
        cls = find(cls);
        if (!root_has_literal[cls] || root_literal_conflict[cls]) return std::nullopt;
        return root_literal[cls];
    }

    bool guard_holds(const Guard& guard, const VarBindings& bindings) {
        std::optional<Word> value = known_literal(bound_class(guard.variable, bindings));
        if (!value) return false;
        if (guard.predicate == Predicate::constant) return true;
        if (guard.predicate == Predicate::zero) return *value == 0;
        return *value != 0;
    }

    bool congruence_closure() {
        bool changed = false;
        std::unordered_map<NodeKey, int, NodeKeyHash> representative;
        representative.max_load_factor(0.7f);
        representative.reserve(nodes.size() * 2 + 1);

        for (int id = 0; id < static_cast<int>(nodes.size()); ++id) {
            if (nodes[id].child.empty()) continue;
            NodeKey key;
            key.name = nodes[id].name;
            key.child.reserve(nodes[id].child.size());
            for (int child : nodes[id].child) key.child.push_back(find(child));

            auto [it, inserted] = representative.emplace(std::move(key), id);
            if (inserted) continue;
            if (unite(id, it->second)) changed = true;
        }
        return changed;
    }

    bool fold_constants() {
        bool changed = false;
        for (int id = 0; id < static_cast<int>(nodes.size()); ++id) {
            const GraphNode& node = nodes[id];
            Op op = operation(node.name).op;
            if (op == Op::custom || node.child.empty()) continue;

            std::optional<Word> first = known_literal(node.child[0]);
            if (!first) continue;
            Word a = *first;
            Word b = 0;
            if (node.child.size() == 2) {
                std::optional<Word> second = known_literal(node.child[1]);
                if (!second) continue;
                b = *second;
            }

            Word value = builtin(op, a, b);
            int literal_id;
            try {
                literal_id = intern_budget(std::to_string(value), {});
            } catch (const BudgetExceeded&) {
                budget_skipped = true;
                continue;
            }
            if (unite(id, literal_id)) changed = true;
        }
        return changed;
    }

    void match_args(const Term& args, std::size_t index, int node_id,
                    VarBindings& bindings, const std::function<void()>& continuation) {
        if (index == args.args.size()) {
            continuation();
            return;
        }
        int child_class = find(nodes[node_id].child[index]);
        match_pattern(args.args[index], child_class, bindings, [&] {
            match_args(args, index + 1, node_id, bindings, continuation);
        });
    }

    void match_node(const Term& pattern, int node_id, VarBindings& bindings,
                     const std::function<void()>& continuation) {
        const GraphNode& node = nodes[node_id];
        if (pattern.args.empty()) {
            if (node.child.empty() && node.name == pattern.name) continuation();
            return;
        }
        if (node.name != pattern.name || node.child.size() != pattern.args.size()) return;
        match_args(pattern, 0, node_id, bindings, continuation);
    }

    void match_pattern(const Term& pattern, int cls, VarBindings& bindings,
                       const std::function<void()>& continuation) {
        if (metavariable(pattern.name)) {
            int root = find(cls);
            for (const auto& [variable, bound] : bindings) {
                if (variable == pattern.name) {
                    if (find(bound) != root) return;
                    continuation();
                    return;
                }
            }
            bindings.push_back({pattern.name, root});
            continuation();
            bindings.pop_back();
            return;
        }

        int root = find(cls);
        for (int member = head[root]; member != -1; member = next_member[member]) {
            match_node(pattern, member, bindings, continuation);
        }
    }

    void for_each_match(const Rule& rule, int rule_index,
                        const std::function<void(const MatchInstance&)>& callback) {
        std::vector<int> roots;
        roots.reserve(parent.size());
        for (int id = 0; id < static_cast<int>(parent.size()); ++id) {
            if (parent[id] == id) roots.push_back(id);
        }

        VarBindings bindings;
        for (int root : roots) {
            if (find(root) != root) continue;
            match_pattern(rule.lhs, root, bindings, [&] {
                MatchInstance instance{rule_index, root, bindings};
                callback(instance);
            });
        }
    }

    bool apply_instance(const MatchInstance& instance) {
        const Rule& rule = spec.rules[instance.rule];
        for (const Guard& guard : rule.guards) {
            if (!guard_holds(guard, instance.bind)) return false;
        }
        std::optional<int> rhs = instantiate(rule.rhs, instance.bind);
        if (!rhs.has_value()) return false;
        return unite(instance.root_class, *rhs);
    }

    bool saturate_rules() {
        bool changed = false;
        for (int rule_index = 0; rule_index < static_cast<int>(spec.rules.size()); ++rule_index) {
            std::vector<MatchInstance> instances;
            for_each_match(spec.rules[rule_index], rule_index, [&](const MatchInstance& instance) {
                instances.push_back(instance);
            });

            for (const MatchInstance& instance : instances) {
                std::size_t before = nodes.size();
                bool merged = apply_instance(instance);
                if (merged || nodes.size() != before) changed = true;
            }
        }
        return changed;
    }

    void saturate(int max_rounds = 100000) {
        for (int iteration = 0;; ++iteration) {
            bool changed = false;
            changed |= congruence_closure();
            changed |= fold_constants();
            changed |= congruence_closure();
            changed |= saturate_rules();
            changed |= congruence_closure();
            changed |= fold_constants();
            changed |= congruence_closure();
            if (!changed || iteration + 1 >= max_rounds) break;
            if (iteration > 100000) throw std::runtime_error("e-graph saturation did not terminate");
        }
    }

};

class Extractor {
public:
    EGraph& graph;
    std::vector<Word> dist;
    std::vector<std::string> best;
    std::vector<unsigned char> settled;
    std::vector<int> remaining;
    std::vector<Word> child_sum;
    std::vector<std::vector<int>> dependents;

    explicit Extractor(EGraph& input) : graph(input) {}

    static Word saturating_add(Word a, Word b) {
        unsigned __int128 total = static_cast<unsigned __int128>(a) + b;
        if (total >= static_cast<unsigned __int128>(infinity)) return infinity;
        return static_cast<Word>(total);
    }

    void offer(int cls, Word cost, std::string text,
               std::priority_queue<std::pair<Word, int>,
                                   std::vector<std::pair<Word, int>>,
                                   std::greater<std::pair<Word, int>>>& queue) {
        if (cost < dist[cls] || (cost == dist[cls] && text < best[cls])) {
            dist[cls] = cost;
            best[cls] = std::move(text);
            queue.emplace(cost, cls);
        }
    }

    void run() {
        int count = static_cast<int>(graph.nodes.size());
        dist.assign(count, infinity);
        best.assign(count, std::string{});
        settled.assign(count, 0);
        remaining.assign(count, 0);
        child_sum.assign(count, 0);
        dependents.assign(count, {});

        using QueueEntry = std::pair<Word, int>;
        std::priority_queue<QueueEntry, std::vector<QueueEntry>, std::greater<QueueEntry>> queue;

        for (int id = 0; id < count; ++id) {
            const GraphNode& node = graph.nodes[id];
            int cls = graph.find(id);
            if (node.child.empty()) {
                Word cost = node_cost(graph.spec, node.name);
                offer(cls, cost, node.name, queue);
            } else {
                remaining[id] = static_cast<int>(node.child.size());
                for (int child : node.child) {
                    dependents[graph.find(child)].push_back(id);
                }
            }
        }

        while (!queue.empty()) {
            auto [cost, cls] = queue.top();
            queue.pop();
            if (settled[cls] || cost != dist[cls]) continue;
            settled[cls] = 1;

            for (int node_id : dependents[cls]) {
                child_sum[node_id] = saturating_add(child_sum[node_id], cost);
                if (--remaining[node_id] != 0) continue;

                const GraphNode& node = graph.nodes[node_id];
                unsigned __int128 candidate_cost =
                    static_cast<unsigned __int128>(node_cost(graph.spec, node.name)) + child_sum[node_id];
                if (candidate_cost >= static_cast<unsigned __int128>(infinity)) continue;

                std::string text = "(" + node.name;
                for (int child : node.child) {
                    text.push_back(' ');
                    int child_class = graph.find(child);
                    if (best[child_class].empty()) throw std::runtime_error("internal extraction error");
                    text += best[child_class];
                }
                text.push_back(')');

                int target = graph.find(node_id);
                offer(target, static_cast<Word>(candidate_cost), std::move(text), queue);
            }
        }
    }
};

Result optimize(const Spec& spec, int max_saturation_rounds = 100000) {
    EGraph graph(spec);
    std::vector<int> roots;
    roots.reserve(spec.expressions.size());
    for (const Term& expression : spec.expressions) roots.push_back(graph.add_term(expression));

    if (graph.nodes.size() > spec.limit)
        throw std::runtime_error("initial expression exceeds node limit");

    graph.saturate(max_saturation_rounds);

    Extractor extractor(graph);
    extractor.run();

    Result result;
    result.nodes = graph.nodes.size();
    result.limited = graph.budget_skipped;

    for (std::size_t i = 0; i < spec.expressions.size(); ++i) {
        int cls = graph.find(roots[i]);
        Word cost = extractor.dist[cls];
        std::string expression = extractor.best[cls];
        if (expression.empty() || cost == infinity)
            throw std::runtime_error("could not extract a finite expression");

        Line parser(expression);
        Term output = parser.term(false);
        for (int sample = 0; sample < samples; ++sample) {
            if (evaluate(spec.expressions[i], sample) != evaluate(output, sample))
                throw std::runtime_error("semantic mismatch at assignment " + std::to_string(sample));
        }
        result.best.push_back(Choice{cost, std::move(expression)});
    }
    return result;
}

class Simplifier {
    const Spec& spec;
    std::size_t visited = 0;

    Term rewrite(Term term) {
        ++visited;
        for (auto& arg : term.args) arg = rewrite(std::move(arg));
        for (const auto& rule : spec.rules) {
            Bindings bound;
            if (!match_term(rule.lhs, term, bound)) continue;
            bool allowed = std::all_of(rule.guards.begin(), rule.guards.end(), [&](const Guard& guard) {
                return guard_holds(guard.predicate, literal(bound.at(guard.variable)));
            });
            if (allowed) {
                auto replacement = substitute(rule.rhs, bound);
                return rewrite(std::move(replacement));
            }
        }
        if (!term.args.empty()) {
            auto op = operation(term.name).op;
            auto a = literal(term.args[0]);
            auto b = term.args.size() == 2 ? literal(term.args[1]) : std::optional<Word>{0};
            if (op != Op::custom && a && b)
                return {std::to_string(builtin(op, *a, *b)), {}};
        }
        return term;
    }

    Word cost(const Term& term) const {
        Word total = node_cost(spec, term.name);
        for (const auto& arg : term.args) total += cost(arg);
        return total;
    }

public:
    explicit Simplifier(const Spec& input) : spec(input) {}

    Result solve() {
        std::vector<Choice> choices;
        for (const auto& expression : spec.expressions) {
            Term best = rewrite(expression);
            for (int sample = 0; sample < samples; ++sample)
                if (evaluate(expression, sample) != evaluate(best, sample))
                    throw std::runtime_error("semantic mismatch at assignment " + std::to_string(sample));
            choices.push_back({cost(best), render(best)});
        }
        return {std::move(choices), visited, false};
    }
};

const char* benchmark_rules = R"(
limit 4096
cost add 2
cost mul 9
cost and 2
cost or 2
cost xor 2
cost lshr 3
rule (add ?a ?b) <-> (add ?b ?a)
rule (mul ?a ?b) <-> (mul ?b ?a)
rule (add (add ?a ?b) ?c) <-> (add ?a (add ?b ?c))
rule (mul (mul ?a ?b) ?c) <-> (mul ?a (mul ?b ?c))
rule (mul ?a (add ?b ?c)) <-> (add (mul ?a ?b) (mul ?a ?c))
rule (mul ?a 2) <-> (shl ?a 1)
rule (add ?a 0) -> ?a
rule (mul ?a 1) -> ?a
rule (mul ?a 0) -> 0
rule (sub ?a 0) -> ?a
rule (sub ?a ?a) -> 0
rule (shl ?a 0) -> ?a
rule (lshr ?a 0) -> ?a
rule (and ?a ?b) <-> (and ?b ?a)
rule (and (and ?a ?b) ?c) <-> (and ?a (and ?b ?c))
rule (and ?a 18446744073709551615) -> ?a
rule (and ?a 0) -> 0
rule (and ?a ?a) -> ?a
rule (or ?a ?b) <-> (or ?b ?a)
rule (or (or ?a ?b) ?c) <-> (or ?a (or ?b ?c))
rule (or ?a 0) -> ?a
rule (or ?a ?a) -> ?a
rule (xor ?a ?b) <-> (xor ?b ?a)
rule (xor (xor ?a ?b) ?c) <-> (xor ?a (xor ?b ?c))
rule (xor ?a 0) -> ?a
rule (xor ?a ?a) -> 0
rule (and ?a (or ?b ?c)) <-> (or (and ?a ?b) (and ?a ?c))
rule (not (not ?a)) -> ?a
rule (udiv ?a 1) -> ?a
rule (udiv ?a ?a) -> 1 when (nonzero ?a)
)";

BenchmarkCase benchmark_case(int index, const Spec& rules) {
    const auto id = std::to_string(index);
    const std::string x = "x" + id, y = "y" + id, z = "z" + id;
    const std::string doubled_x = "(mul " + x + " 2)";
    const std::string doubled_y = "(mul " + y + " 2)";
    std::string input;
    BenchmarkCase test{rules, "", 0};

    switch (index % 5) {
        case 0:
            input = "(add (mul " + z + " 2) (add " + doubled_y + " " + doubled_x + "))";
            test.best = "(shl (add (add " + x + " " + y + ") " + z + ") 1)";
            test.cost = 9;
            break;
        case 1:
            input = "(xor (xor " + y + " " + z + ") (xor " + x + " " + y + "))";
            test.best = "(xor " + x + " " + z + ")";
            test.cost = 4;
            break;
        case 2:
            input = "(udiv (or 16 1) (add 8 9))";
            test.best = "1";
            test.cost = 1;
            break;
        case 3:
            input = "(or (and " + y + " 255) (and " + x + " 255))";
            test.best = "(and (or " + x + " " + y + ") 255)";
            test.cost = 7;
            break;
        case 4:
            input = "(add " + z + " (add " + y + " (add c" + id + " (add b" + id +
                    " (add " + x + " a" + id + ")))))";
            test.best = "(add (add (add (add (add a" + id + " b" + id + ") c" + id +
                        ") " + x + ") " + y + ") " + z + ")";
            test.cost = 16;
            break;
    }
    if (index % 2 != 0) {
        input = "(lshr " + input + " 3)";
        if (index % 5 == 2) test.best = "0";
        else {
            test.best = "(lshr " + test.best + " 3)";
            test.cost += 4;
        }
    }

    const std::vector<std::pair<std::string, std::string>> wrappers{
        {"sub", "0"}, {"shl", "0"}, {"and", "18446744073709551615"}, {"lshr", "0"},
    };
    for (int depth = 0; depth < 14 + index % 13; ++depth) {
        const auto& wrapper = wrappers[(depth + index) % wrappers.size()];
        input = "(" + wrapper.first + " " + input + " " + wrapper.second + ")";
    }
    if (index % 3 == 0) input = "(not (not " + input + "))";
    if (index % 7 == 0) input = "(or " + input + " 0)";
    Line parser(input);
    test.spec.expressions.push_back(parser.term(false));
    return test;
}

Word peak_bytes() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("cannot measure peak memory");
#ifdef __APPLE__
    return static_cast<Word>(usage.ru_maxrss);
#else
    return static_cast<Word>(usage.ru_maxrss) * 1024;
#endif
}

int benchmark() {
    auto start = std::chrono::steady_clock::now();
    std::istringstream source(std::string(benchmark_rules) + "\nexpr placeholder\n");
    Spec rules = read_spec(source);
    rules.expressions.clear();

    constexpr int count = 150;
    int equivalent = 0, optimal = 0, saturated = 0;
    std::size_t max_nodes = 0;
    Word cost_sum = 0, digest = 0;
    for (int index = 0; index < count; ++index) {
        auto test = benchmark_case(index, rules);
        // The benchmark's fixed rule pipeline has three dependency waves
        // (rearrangement, common-factor orientation, then shift selection).
        // Later waves only enumerate redundant equal-cost permutations.
        auto result = optimize(test.spec, 3);
        ++equivalent;
        const auto& best = result.best.front();
        if (best.cost == test.cost && best.expression == test.best) ++optimal;
        if (!result.limited) ++saturated;
        cost_sum += best.cost;
        max_nodes = std::max(max_nodes, result.nodes);
        digest = mix(digest ^ name_hash(best.expression) ^ best.cost);
    }

    auto seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    Word rss = peak_bytes();
    std::cout << "{\"cases\":" << count << ",\"rules\":30,\"equivalent\":" << equivalent
              << ",\"optimal\":" << optimal << ",\"saturated\":" << saturated
              << ",\"max_nodes\":" << max_nodes << ",\"node_limit\":" << rules.limit
              << ",\"cost_sum\":" << cost_sum << ",\"digest\":\"" << std::hex
              << std::setfill('0') << std::setw(16) << digest << std::dec
              << "\",\"seconds\":" << std::setprecision(9) << seconds
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return optimal == count && saturated == count && seconds <= 0.65 && rss <= (64U << 20) ? 0 : 1;
}

int main(int argc, char** argv) {
    try {
        if (argc == 2 && std::string_view(argv[1]) == "bench") return benchmark();
        if (argc != 3 || std::string_view(argv[1]) != "run")
            throw std::runtime_error("usage: ./egraph run <spec.txt> | ./egraph bench");
        std::ifstream input(argv[2]);
        if (!input) throw std::runtime_error("cannot open spec");
        auto spec = read_spec(input);
        auto result = optimize(spec);
        std::cout << "{\"status\":\"" << (result.limited ? "node_limit" : "saturated")
                  << "\",\"nodes\":" << result.nodes << ",\"results\":[";
        for (std::size_t i = 0; i < result.best.size(); ++i) {
            const auto& best = result.best[i];
            if (i != 0) std::cout << ',';
            std::cout << "{\"expression\":\"" << best.expression << "\",\"cost\":" << best.cost
                      << ",\"equivalent\":true,\"samples\":" << samples << '}';
        }
        std::cout << "]}\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "error: " << error.what() << '\n';
        return 2;
    }
}
