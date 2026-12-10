#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/resource.h>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

constexpr uint64_t modulus = 1000000007;
constexpr uint64_t ceiling = std::numeric_limits<uint64_t>::max();
constexpr int absent = -1;
constexpr int unreachable = std::numeric_limits<int>::max();

struct Count {
    uint64_t saturated = 0;
    uint64_t modular = 0;
};

const Count one{1, 1};

Count operator+(Count a, Count b) {
    return {a.saturated > ceiling - b.saturated ? ceiling : a.saturated + b.saturated,
            (a.modular + b.modular) % modulus};
}

Count operator*(Count a, Count b) {
    return {b.saturated != 0 && a.saturated > ceiling / b.saturated
                ? ceiling : a.saturated * b.saturated,
            a.modular * b.modular % modulus};
}

struct Rule {
    int lhs;
    std::vector<int> rhs;
};

struct Grammar {
    std::vector<Rule> rules;
    std::vector<std::vector<int>> by_lhs;
    std::unordered_map<std::string, int> terminals;
    int start;

    Grammar(const std::string& start_name, const std::vector<std::vector<std::string>>& lines) {
        std::unordered_map<std::string, int> names;
        for (const auto& line : lines) {
            names.try_emplace(line[0], static_cast<int>(names.size()));
        }
        if (!names.count(start_name)) {
            throw std::runtime_error("start symbol has no declaration");
        }
        start = names.at(start_name);
        by_lhs.resize(names.size());
        for (const auto& line : lines) {
            Rule rule{names.at(line[0]), {}};
            for (size_t i = 2; i < line.size() && line[i] != "EPS"; ++i) {
                auto name = names.find(line[i]);
                if (name != names.end()) {
                    rule.rhs.push_back(name->second);
                } else {
                    int next = static_cast<int>(names.size() + terminals.size());
                    rule.rhs.push_back(terminals.try_emplace(line[i], next).first->second);
                }
            }
            by_lhs[rule.lhs].push_back(static_cast<int>(rules.size()));
            rules.push_back(std::move(rule));
        }
    }

    bool nonterminal(int symbol) const {
        return symbol >= 0 && symbol < static_cast<int>(by_lhs.size());
    }

    int token(const std::string& word) const {
        auto it = terminals.find(word);
        return it == terminals.end() ? absent : it->second;
    }
};

struct Tree {
    // The first word of each row is its production ID.
    std::vector<std::vector<int>> rows;
    std::map<std::vector<int>, int> ids;

    int add(std::vector<int> row) {
        int id = static_cast<int>(rows.size());
        auto result = ids.emplace(row, id);
        if (result.second) rows.push_back(std::move(row));
        return result.first->second;
    }

    std::string digest() const {
        uint64_t hash = UINT64_C(14695981039346656037);
        const auto word = [&hash](uint32_t value) {
            for (int i = 0; i < 4; ++i) {
                hash = (hash ^ (value & 255u)) * UINT64_C(1099511628211);
                value >>= 8;
            }
        };
        word(static_cast<uint32_t>(rows.size()));
        for (const auto& row : rows) {
            word(row.front());
            word(static_cast<uint32_t>(row.size() - 1));
            for (size_t i = 1; i < row.size(); ++i) word(row[i]);
        }
        std::ostringstream out;
        out << std::hex << std::setw(16) << std::setfill('0') << hash;
        return out.str();
    }
};

struct Result {
    int error_pos = 0;
    int depth = 0;
    bool cyclic = false;
    Count count;
    Tree tree;

    bool accepted() const { return depth != 0; }
};

void write_result(std::ostream& out, const Result& result, bool with_tree) {
    out << "{\"accepted\":" << (result.accepted() ? "true" : "false")
        << ",\"error_pos\":" << result.error_pos
        << ",\"cyclic\":" << (result.cyclic ? "true" : "false")
        << ",\"count_mod\":";
    if (result.cyclic) out << "null";
    else out << result.count.modular;
    out << ",\"count_sat\":" << result.count.saturated
        << ",\"depth\":" << result.depth << ",\"digest\":";
    if (result.accepted()) out << '"' << result.tree.digest() << '"';
    else out << "null";
    if (with_tree) {
        out << ",\"tree\":[";
        for (size_t i = 0; i < result.tree.rows.size(); ++i) {
            const auto& node = result.tree.rows[i];
            if (i) out << ',';
            out << "{\"rule\":" << node[0] << ",\"children\":[";
            for (size_t j = 1; j < node.size(); ++j) {
                if (j > 1) out << ',';
                out << node[j];
            }
            out << "]}";
        }
        out << ']';
    }
    out << '}';
}

class Parser {
public:
    virtual ~Parser() = default;
    virtual void feed(int token) = 0;
    virtual Result finish() = 0;
};


class RecursiveParser : public Parser {
    struct Match {
        Count count;
        int depth = unreachable;
        int node = absent;
    };
    struct Sequence {
        Count count;
        int depth = unreachable;
        std::vector<int> children;
    };

    const Grammar& grammar;
    std::vector<int> tokens;
    bool dead = false;
    Tree tree;

    Sequence sequence(const Rule& rule, size_t dot, int begin, int end) {
        if (dot == rule.rhs.size()) return begin == end ? Sequence{one, 0, {}} : Sequence{};
        int symbol = rule.rhs[dot];
        if (!grammar.nonterminal(symbol)) {
            if (begin == end || tokens[begin] != symbol) return {};
            return sequence(rule, dot + 1, begin + 1, end);
        }

        Sequence result;
        int first_end = begin + (rule.rhs.size() > 1);
        int last_end = end - static_cast<int>(rule.rhs.size() - dot - 1);
        for (int cut = first_end; cut <= last_end; ++cut) {
            if (dot == 0 && cut == end && symbol == rule.lhs) continue;
            Match left = match(symbol, begin, cut);
            if (left.depth == unreachable) continue;
            Sequence right = sequence(rule, dot + 1, cut, end);
            if (right.depth == unreachable) continue;
            result.count = result.count + left.count * right.count;
            int depth = std::max(left.depth, right.depth);
            if (depth < result.depth) {
                result.depth = depth;
                result.children = {left.node};
                result.children.insert(result.children.end(), right.children.begin(), right.children.end());
            }
        }
        return result;
    }

    Match match(int symbol, int begin, int end) {
        Match result;
        std::vector<int> choice;
        for (int id : grammar.by_lhs[symbol]) {
            Sequence candidate = sequence(grammar.rules[id], 0, begin, end);
            if (candidate.depth == unreachable) continue;
            result.count = result.count + candidate.count;
            if (candidate.depth + 1 < result.depth) {
                result.depth = candidate.depth + 1;
                choice = {id};
                choice.insert(choice.end(), candidate.children.begin(), candidate.children.end());
            }
        }
        if (!choice.empty()) result.node = tree.add(std::move(choice));
        return result;
    }

    void copy_choice(int id, Tree& chosen, std::unordered_map<int, int>& copies) const {
        if (copies.count(id)) return;
        auto row = tree.rows[id];
        for (size_t i = 1; i < row.size(); ++i) {
            copy_choice(row[i], chosen, copies);
            row[i] = copies.at(row[i]);
        }
        copies.emplace(id, chosen.add(std::move(row)));
    }

public:
    explicit RecursiveParser(const Grammar& input) : grammar(input) {}

    void feed(int token) override {
        if (token == absent) dead = true;
        if (!dead) tokens.push_back(token);
    }

    Result finish() override {
        Result result;
        result.error_pos = static_cast<int>(tokens.size());
        if (dead) return result;
        Match parsed = match(grammar.start, 0, result.error_pos);
        if (parsed.depth != unreachable) {
            result.depth = parsed.depth;
            result.count = parsed.count;
            std::unordered_map<int, int> copies;
            copy_choice(parsed.node, result.tree, copies);
        }
        return result;
    }
};

std::unique_ptr<Parser> make_parser(const Grammar& grammar) {
    return std::make_unique<RecursiveParser>(grammar);
}

std::vector<std::string> words(const std::string& line) {
    std::istringstream input(line);
    std::vector<std::string> result;
    for (std::string word; input >> word;) result.push_back(std::move(word));
    return result;
}

Result read_case(std::istream& input) {
    std::string start;
    std::vector<std::vector<std::string>> lines;
    std::unique_ptr<Grammar> grammar;
    std::unique_ptr<Parser> parser;
    bool ended = false;
    int line_number = 0;
    for (std::string line; std::getline(input, line);) {
        ++line_number;
        auto parts = words(line);
        if (parts.empty() || parts[0][0] == '#') continue;
        const auto malformed = [line_number]() {
            throw std::runtime_error("invalid case line " + std::to_string(line_number));
        };
        if (ended) malformed();
        if (parts[0] == "START") {
            if (!start.empty() || !lines.empty() || parts.size() != 2 ||
                parts[1] == "EPS" || parts[1] == "->") malformed();
            start = parts[1];
        } else if (parts[0] == "FEED" || parts[0] == "END") {
            if (start.empty()) malformed();
            if (!parser) {
                grammar = std::make_unique<Grammar>(start, lines);
                parser = make_parser(*grammar);
            }
            if (parts[0] == "END") {
                if (parts.size() != 1) malformed();
                ended = true;
            } else {
                for (size_t i = 1; i < parts.size(); ++i) parser->feed(grammar->token(parts[i]));
            }
        } else {
            if (start.empty() || parser || parts.size() < 3 || parts[1] != "->" ||
                parts[0] == "EPS" || parts[0] == "->" ||
                std::find(parts.begin() + 2, parts.end(), "->") != parts.end() ||
                (parts.size() != 3 && std::find(parts.begin() + 2, parts.end(), "EPS") != parts.end())) {
                malformed();
            }
            lines.push_back(std::move(parts));
        }
    }
    if (!ended || input.bad()) throw std::runtime_error("missing END or read failure");
    return parser->finish();
}

template <typename Token>
Result feed_bench(const Grammar& grammar, int size, Token token) {
    auto parser = make_parser(grammar);
    const int widths[] = {1, 13, 2, 37, 5, 64, 3};
    for (int position = 0, chunk = 0; position < size; ++chunk) {
        const int end = std::min(position + widths[chunk % 7], size);
        for (; position < end; ++position) parser->feed(grammar.token(token(position)));
    }
    return parser->finish();
}

uint64_t peak_rss() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage failed");
#ifdef __APPLE__
    return static_cast<uint64_t>(usage.ru_maxrss);
#else
    return static_cast<uint64_t>(usage.ru_maxrss) * 1024;
#endif
}

void bench() {
    auto start = std::chrono::steady_clock::now();
    const int binary_tokens = 1024;
    const int expression_tokens = 2049;
    const int chain_tokens = 8192;
    Grammar binary("S", {{"S", "->", "S", "S"}, {"S", "->", "a"}});
    Grammar expression("E", {{"E", "->", "E", "+", "E"}, {"E", "->", "E", "*", "E"},
                        {"E", "->", "a"}, {"E", "->", "b"}});
    Grammar chain("A", {{"A", "->", "a", "B"}, {"A", "->", "z"},
                        {"B", "->", "b", "A"}, {"B", "->", "z"}});
    auto left = feed_bench(binary, binary_tokens, [](int) { return "a"; });
    auto middle = feed_bench(expression, expression_tokens, [](int i) {
        return i % 2 ? (i % 4 == 1 ? "+" : "*") : (i % 6 ? "a" : "b");
    });
    auto right = feed_bench(chain, chain_tokens, [](int i) {
        return i == chain_tokens - 1 ? "z" : (i % 2 ? "b" : "a");
    });
    std::ostringstream payload;
    payload << "\"binary_tokens\":" << binary_tokens << ",\"binary\":";
    write_result(payload, left, false);
    payload << ",\"expression_tokens\":" << expression_tokens << ",\"expression\":";
    write_result(payload, middle, false);
    payload << ",\"chain_tokens\":" << chain_tokens << ",\"chain\":";
    write_result(payload, right, false);
    double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    std::cout << '{' << payload.str() << ",\"seconds\":" << std::setprecision(9)
              << seconds << ",\"peak_rss_bytes\":" << peak_rss() << "}\n";
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 2 && std::string(argv[1]) == "bench") {
            bench();
        } else if (argc == 3 && std::string(argv[1]) == "run") {
            std::ifstream input(argv[2]);
            if (!input) throw std::runtime_error("cannot open case");
            write_result(std::cout, read_case(input), true);
            std::cout << '\n';
        } else {
            throw std::runtime_error("usage: earley run <case.txt> | earley bench");
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 2;
    }
}
