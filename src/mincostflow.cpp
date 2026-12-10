#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <deque>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

using I64 = std::int64_t;
using U64 = std::uint64_t;
using Wide = __int128_t;
using UWide = __uint128_t;

constexpr Wide infinity = Wide{1} << 120;
constexpr int max_vertices = 200000;
constexpr std::size_t max_edges = 1000000;

// One product fits in 128 signed bits. Keep the carry across products too.
class CostSum {
    UWide low = 0;
    I64 high = 0;

public:
    void add(Wide term) {
        const UWide before = low;
        low += static_cast<UWide>(term);
        high += static_cast<int>(low < before) - static_cast<int>(term < 0);
    }

    U64 low_word() const { return static_cast<U64>(low); }

    std::string decimal() const {
        const bool negative = high < 0;
        const UWide magnitude = negative ? -low : low;
        const U64 top = negative ? U64{0} - static_cast<U64>(high) - (low != 0)
                                 : static_cast<U64>(high);
        std::array<U64, 3> words{top, static_cast<U64>(magnitude >> 64),
                                 static_cast<U64>(magnitude)};
        std::string digits;
        do {
            UWide remainder = 0;
            for (U64& word : words) {
                const UWide part = (remainder << 64) | word;
                word = static_cast<U64>(part / 10);
                remainder = part % 10;
            }
            digits.push_back(static_cast<char>('0' + remainder));
        } while (words[0] || words[1] || words[2]);
        if (negative) {
            digits.push_back('-');
        }
        std::reverse(digits.begin(), digits.end());
        return digits;
    }
};

std::string decimal(Wide value) {
    CostSum number;
    number.add(value);
    return number.decimal();
}

struct Edge {
    int from;
    int to;
    I64 lower;
    I64 upper;
    I64 cost;
    int arc = -1;
};

struct Query {
    bool multiple;
    int source;
    int sink;
    Wide target;  // -1 requests maximum throughput.

    bool operator==(const Query& other) const {
        return multiple == other.multiple && source == other.source &&
               sink == other.sink && target == other.target;
    }
};

struct Result {
    bool feasible = false;
    Wide flow = 0;
    CostSum cost;
    std::vector<std::pair<I64, I64>> edges;
    std::vector<std::pair<I64, I64>> sources;
    std::vector<std::pair<I64, I64>> sinks;
};

struct Arc {
    int to;
    Wide capacity;
    Wide cost;
    int reverse;
};

class Engine {
    int vertices;
    std::map<I64, Edge> edges;
    std::map<int, I64> sources;
    std::map<int, I64> sinks;
    std::map<I64, I64> saved;
    std::unique_ptr<Query> last_query;
    Wide last_value = 0;

public:
    explicit Engine(int count) : vertices(count) {}

    void add(I64 id, const Edge& edge) {
        if (edges.size() == max_edges || !edges.emplace(id, edge).second) {
            throw std::runtime_error("unavailable edge id");
        }
    }

    void capacity(I64 id, I64 lower, I64 upper) {
        Edge& edge = edges.at(id);
        edge.lower = lower;
        edge.upper = upper;
    }

    void price(I64 id, I64 cost) { edges.at(id).cost = cost; }

    void remove(I64 id) {
        if (edges.erase(id) == 0) {
            throw std::runtime_error("unknown edge id");
        }
        saved.erase(id);
    }

    void terminal(bool source, int vertex, I64 limit) {
        auto& ports = source ? sources : sinks;
        if (limit < 0) {
            if (ports.erase(vertex) == 0) {
                throw std::runtime_error("unknown terminal");
            }
        } else {
            ports[vertex] = limit;
        }
    }

    Result solve(const Query& query, bool allocations = true) {
        const int count = vertices + 2;
        const int source = query.multiple ? vertices : query.source;
        const int sink = query.multiple ? vertices + 1 : query.sink;
        std::vector<std::vector<int>> outgoing(count);
        std::vector<Arc> arcs;
        arcs.reserve(2 * (edges.size() + sources.size() + sinks.size()));
        const auto add_arc = [&](int from, int to, I64 limit, I64 initial, I64 cost) {
            const int index = static_cast<int>(arcs.size());
            outgoing[from].push_back(index);
            outgoing[to].push_back(index + 1);
            arcs.push_back({to, limit - initial, cost, index + 1});
            arcs.push_back({from, initial, -Wide{cost}, index});
            return index;
        };
        if (!last_query || !(*last_query == query)) {
            saved.clear();
            last_value = 0;
        }
        for (auto& [id, edge] : edges) {
            edge.arc = add_arc(edge.from, edge.to, edge.upper,
                               std::min(saved[id], edge.upper), edge.cost);
        }
        std::vector<std::pair<I64, int>> entries;
        std::vector<std::pair<I64, int>> exits;
        if (query.multiple) {
            for (const auto& [vertex, limit] : sources) {
                entries.emplace_back(vertex, add_arc(source, vertex, limit, 0, 0));
            }
            for (const auto& [vertex, limit] : sinks) {
                exits.emplace_back(vertex, add_arc(vertex, sink, limit, 0, 0));
            }
        }

        Wide value = last_value;
        const Wide limit = query.target < 0 ? infinity : query.target;
        std::vector<Wide> distance(count);
        std::vector<int> parent(count);
        std::vector<bool> queued(count);
        while (value < limit) {
            std::fill(distance.begin(), distance.end(), infinity);
            std::fill(parent.begin(), parent.end(), -1);
            std::deque<int> pending{source};
            distance[source] = 0;
            queued[source] = true;
            while (!pending.empty()) {
                const int vertex = pending.front();
                pending.pop_front();
                queued[vertex] = false;
                for (int index : outgoing[vertex]) {
                    const Arc& arc = arcs[index];
                    const Wide next = distance[vertex] + arc.cost;
                    if (arc.to == vertex || arc.capacity == 0 || next >= distance[arc.to]) {
                        continue;
                    }
                    distance[arc.to] = next;
                    parent[arc.to] = index;
                    if (!queued[arc.to]) {
                        pending.push_back(arc.to);
                        queued[arc.to] = true;
                    }
                }
            }
            if (parent[sink] < 0) {
                break;
            }
            Wide amount = limit - value;
            for (int vertex = sink; vertex != source;) {
                const Arc& arc = arcs[parent[vertex]];
                amount = std::min(amount, arc.capacity);
                vertex = arcs[arc.reverse].to;
            }
            for (int vertex = sink; vertex != source;) {
                Arc& arc = arcs[parent[vertex]];
                arc.capacity -= amount;
                arcs[arc.reverse].capacity += amount;
                vertex = arcs[arc.reverse].to;
            }
            value += amount;
        }
        Result result;
        if (query.target >= 0 && value != query.target) {
            return result;
        }
        result.feasible = true;
        result.flow = value;
        U64 total = 0;
        for (const auto& [id, edge] : edges) {
            const I64 flow = static_cast<I64>(arcs[edge.arc ^ 1].capacity);
            saved[id] = flow;
            total += static_cast<U64>(flow) * static_cast<U64>(edge.cost);
            if (allocations) {
                result.edges.emplace_back(id, flow);
            }
        }
        const Wide signed_total = total <= U64{0x7fffffffffffffff}
                                      ? Wide{total}
                                      : Wide{total} - (Wide{1} << 64);
        result.cost.add(signed_total);
        if (allocations) {
            for (const auto& [vertex, index] : entries) {
                result.sources.emplace_back(vertex, static_cast<I64>(arcs[index ^ 1].capacity));
            }
            for (const auto& [vertex, index] : exits) {
                result.sinks.emplace_back(vertex, static_cast<I64>(arcs[index ^ 1].capacity));
            }
        }
        last_query = std::make_unique<Query>(query);
        last_value = value;
        return result;
    }
};

I64 integer(const std::string& text) {
    I64 value = 0;
    const auto end = text.data() + text.size();
    const auto parsed = std::from_chars(text.data(), end, value);
    if (parsed.ec != std::errc{} || parsed.ptr != end) {
        throw std::runtime_error("invalid integer: " + text);
    }
    return value;
}

I64 nonnegative(const std::string& text) {
    const I64 value = integer(text);
    if (value < 0) {
        throw std::runtime_error("expected a nonnegative integer");
    }
    return value;
}

Wide target_flow(const std::string& text) {
    Wide value = 0;
    for (const char ch : text) {
        if (ch < '0' || ch > '9' || value > (infinity - 1 - (ch - '0')) / 10) {
            throw std::runtime_error("target flow is out of range");
        }
        value = value * 10 + (ch - '0');
    }
    return value;
}

void print_pairs(const std::vector<std::pair<I64, I64>>& entries) {
    const char* separator = "";
    std::cout << '[';
    for (const auto& [id, flow] : entries) {
        std::cout << separator << '[' << id << ',' << flow << ']';
        separator = ",";
    }
    std::cout << ']';
}

void print_result(const Result& result, bool multiple) {
    if (!result.feasible) {
        std::cout << "{\"feasible\":false}\n";
        return;
    }
    std::cout << "{\"feasible\":true,\"flow\":" << decimal(result.flow)
              << ",\"cost\":" << result.cost.decimal() << ",\"edge_flows\":";
    print_pairs(result.edges);
    if (multiple) {
        std::cout << ",\"sources\":";
        print_pairs(result.sources);
        std::cout << ",\"sinks\":";
        print_pairs(result.sinks);
    }
    std::cout << "}\n";
}

int run(const char* filename) {
    std::ifstream input(filename);
    if (!input) {
        std::cerr << "cannot open " << filename << '\n';
        return 2;
    }
    std::unique_ptr<Engine> engine;
    I64 vertices = 0;
    std::size_t line_number = 0;
    std::string line;
    try {
        while (std::getline(input, line)) {
            ++line_number;
            const auto comment = line.find('#');
            std::istringstream words(line.substr(0, comment));
            std::vector<std::string> arg;
            for (std::string word; words >> word;) {
                arg.push_back(word);
            }
            if (arg.empty()) {
                continue;
            }
            const auto& op = arg[0];
            const auto arity = [&](std::size_t expected) {
                if (arg.size() != expected) {
                    throw std::runtime_error("incorrect argument count for " + op);
                }
            };
            const auto node = [&](std::size_t index) {
                const I64 value = nonnegative(arg[index]);
                if (value >= vertices) {
                    throw std::runtime_error("vertex out of range");
                }
                return static_cast<int>(value);
            };
            if (op == "NODES") {
                arity(2);
                vertices = nonnegative(arg[1]);
                if (engine || vertices == 0 || vertices > max_vertices) {
                    throw std::runtime_error("invalid NODES declaration");
                }
                engine = std::make_unique<Engine>(static_cast<int>(vertices));
            } else if (!engine) {
                throw std::runtime_error("expected NODES");
            } else if (op == "ADD") {
                arity(7);
                engine->add(nonnegative(arg[1]), {node(2), node(3), nonnegative(arg[4]),
                                                 nonnegative(arg[5]), integer(arg[6])});
            } else if (op == "CAP") {
                arity(4);
                engine->capacity(nonnegative(arg[1]), nonnegative(arg[2]), nonnegative(arg[3]));
            } else if (op == "COST") {
                arity(3);
                engine->price(nonnegative(arg[1]), integer(arg[2]));
            } else if (op == "DEL") {
                arity(2);
                engine->remove(nonnegative(arg[1]));
            } else if (op == "SOURCE" || op == "SINK") {
                arity(3);
                engine->terminal(op == "SOURCE", node(1), nonnegative(arg[2]));
            } else if (op == "UNSOURCE" || op == "UNSINK") {
                arity(2);
                engine->terminal(op == "UNSOURCE", node(1), -1);
            } else if (op == "MAX" || op == "TARGET") {
                const bool exact = op == "TARGET";
                const bool multiple = arg.size() == (exact ? 2U : 1U);
                arity((multiple ? 1U : 3U) + exact);
                const int source = multiple ? -1 : node(1);
                const int sink = multiple ? -1 : node(2);
                if (!multiple && source == sink) {
                    throw std::runtime_error("source equals sink");
                }
                const Wide target = exact ? target_flow(arg.back()) : -1;
                print_result(engine->solve({multiple, source, sink, target}), multiple);
            } else {
                throw std::runtime_error("unknown operation: " + op);
            }
        }
        if (!engine || input.bad()) {
            throw std::runtime_error("missing graph or read error");
        }
    } catch (const std::exception& error) {
        std::cerr << "line " << line_number << ": " << error.what() << '\n';
        return 2;
    }
    return 0;
}

int bench() {
    constexpr int vertices = 8000;
    constexpr int stages = 3999;
    constexpr int count = 32000;
    constexpr int updates = 120;
    constexpr int terminal = vertices - 1;
    const auto start = std::chrono::steady_clock::now();
    Engine engine(vertices);
    I64 id = 0;
    for (int u = 0; u < stages; ++u) {
        const int v = u + 1;
        const int relay = stages + 1 + u;
        const I64 credit = 5 + u % 17;
        engine.add(id++, {u, v, 1, 3, 3});
        engine.add(id++, {u, v, 0, 2, 1});
        engine.add(id++, {u, relay, 0, 3, -credit});
        engine.add(id++, {relay, v, 0, 3, credit + 2});
        engine.add(id++, {v, u, 0, 1, 20});
        engine.add(id++, {u, u, 0, 2, -1});
        engine.add(id++, {relay, relay, 0, 1, 1});
        engine.add(id++, {v, relay, 0, 1, 20});
    }
    engine.add(id++, {stages, terminal, 0, 5, 1});
    engine.add(id++, {terminal, terminal, 1, 2, 2});
    while (id < count) {
        engine.add(id++, {terminal, terminal, 0, 2, 2});
    }
    const Query query{false, 0, terminal, -1};
    bool ok = true;
    U64 checksum = 0;
    const auto solve = [&] {
        const Result result = engine.solve(query, false);
        ok = ok && result.feasible && result.flow == 5;
        checksum = (checksum * 1099511628211ULL) ^ result.cost.low_word();
        checksum = (checksum * 1099511628211ULL) ^ static_cast<U64>(result.flow);
    };
    solve();
    for (int i = 0; i < updates; ++i) {
        engine.price(8 * ((i / 2 * 137) % stages) + 1, i % 2 == 0 ? 9 : 1);
        solve();
    }
    const std::chrono::duration<double> elapsed = std::chrono::steady_clock::now() - start;
    std::cout << "{\"ok\":" << (ok ? "true" : "false") << ",\"nodes\":" << vertices
              << ",\"edges\":" << count << ",\"updates\":" << updates
              << ",\"checksum\":" << checksum << ",\"seconds\":"
              << std::setprecision(9) << elapsed.count() << "}\n";
    return ok ? 0 : 1;
}

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    if (argc == 3 && std::string(argv[1]) == "run") {
        return run(argv[2]);
    }
    if (argc == 2 && std::string(argv[1]) == "bench") {
        return bench();
    }
    std::cerr << "usage: mincostflow run <ops.txt> | mincostflow bench\n";
    return 2;
}
