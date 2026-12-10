#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <queue>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

using Value = std::uint64_t;
using Weight = std::array<Value, 3>;
constexpr Value infinity = std::numeric_limits<Value>::max();
constexpr Value max_budget = std::numeric_limits<std::int64_t>::max();

struct Edge {
    int from;
    int to;
    Weight weight;
};

struct Answer {
    std::vector<Weight> points;
    std::vector<int> path;
};

static Weight plus(const Weight& a, const Weight& b) {
    return {a[0] + b[0], a[1] + b[1], a[2] + b[2]};
}

static bool within(const Weight& a, const Weight& b) {
    return a[0] <= b[0] && a[1] <= b[1] && a[2] <= b[2];
}

class Graph {
    int count_;
    std::map<Value, Edge> edges_;
    using Key = std::tuple<int, int, Value, Value, bool>;
    std::map<Key, Answer> recent_;

public:
    explicit Graph(int count) : count_(count) {}
    int size() const { return count_; }

    bool add(Value id, const Edge& edge) {
        return edges_.emplace(id, edge).second;
    }

    bool update(Value id, const Weight& weight) {
        auto edge = edges_.find(id);
        if (edge == edges_.end()) return false;
        edge->second.weight = weight;
        return true;
    }

    bool remove(Value id) {
        return edges_.erase(id) != 0;
    }

    Answer query(int src, int dst, Value cap1, Value cap2, bool frontier) {
        const Key key{src, dst, cap1, cap2, frontier};
        const auto saved = recent_.find(key);
        if (saved != recent_.end()) return saved->second;

        std::vector<std::map<int, Weight>> neighbors(count_);
        for (const auto& item : edges_) {
            const Edge& edge = item.second;
            neighbors[edge.from].emplace(edge.to, edge.weight);
        }

        using Item = std::pair<Weight, int>;
        std::priority_queue<Item, std::vector<Item>, std::greater<Item>> queue;
        std::vector<Weight> dist(count_, {infinity, infinity, infinity});
        std::vector<int> previous(count_, -1);
        dist[src] = {};
        queue.emplace(dist[src], src);
        while (!queue.empty()) {
            const auto [distance, node] = queue.top();
            queue.pop();
            if (distance != dist[node]) continue;
            for (const auto& arc : neighbors[node]) {
                const auto [next, weight] = arc;
                const Weight candidate = plus(distance, weight);
                if (!within(candidate, {max_budget, cap1, cap2}) || candidate >= dist[next]) {
                    continue;
                }
                dist[next] = candidate;
                previous[next] = node;
                queue.emplace(candidate, next);
            }
        }

        Answer answer;
        if (dist[dst][0] != infinity) {
            answer.points.push_back(dist[dst]);
            if (!frontier) {
                for (int node = dst; node != -1; node = previous[node]) {
                    answer.path.push_back(node);
                }
                std::reverse(answer.path.begin(), answer.path.end());
            }
        }
        recent_.emplace(key, answer);
        return answer;
    }
};

static void print_weight(const Weight& weight) {
    std::cout << '[' << weight[0] << ',' << weight[1] << ',' << weight[2] << ']';
}

static void print_answer(const Answer& answer, bool frontier) {
    if (frontier) {
        std::cout << "{\"op\":\"frontier\",\"frontier\":[";
        bool comma = false;
        for (const Weight& point : answer.points) {
            if (comma) std::cout << ',';
            print_weight(point);
            comma = true;
        }
        std::cout << "]}\n";
    } else if (answer.points.empty()) {
        std::cout << "{\"op\":\"rcsp\",\"found\":false}\n";
    } else {
        const auto [cost, res1, res2] = answer.points.front();
        std::cout << "{\"op\":\"rcsp\",\"found\":true,\"cost\":" << cost
                  << ",\"res1\":" << res1 << ",\"res2\":" << res2 << ",\"path\":[";
        for (std::size_t i = 0; i < answer.path.size(); ++i) {
            if (i) std::cout << ',';
            std::cout << answer.path[i];
        }
        std::cout << "]}\n";
    }
}

static Value read_number(std::istream& input, Value limit) {
    std::string token;
    if (!(input >> token)) throw std::runtime_error("missing number");
    Value value = 0;
    const auto end = token.data() + token.size();
    const auto parsed = std::from_chars(token.data(), end, value);
    if (parsed.ec != std::errc{} || parsed.ptr != end || value > limit) {
        throw std::runtime_error("invalid unsigned integer");
    }
    return value;
}

static Weight read_weight(std::istream& input) {
    constexpr Value max_edge = std::numeric_limits<std::uint32_t>::max();
    return {read_number(input, max_edge), read_number(input, max_edge),
            read_number(input, max_edge)};
}

static void end_of_line(std::istream& input) {
    std::string extra;
    if (input >> extra) throw std::runtime_error("unexpected argument");
}

static int run_file(const char* path) {
    std::ifstream ops(path);
    if (!ops) throw std::runtime_error("cannot open operations file");

    std::unique_ptr<Graph> graph;
    std::size_t line_number = 0;
    std::string line;
    try {
        while (std::getline(ops, line)) {
            ++line_number;
            const auto comment = line.find('#');
            if (comment != std::string::npos) line.erase(comment);
            std::istringstream fields(line);
            std::string op;
            if (!(fields >> op)) continue;
            if (op == "GRAPH") {
                if (graph) throw std::runtime_error("repeated GRAPH");
                const Value count = read_number(fields, std::numeric_limits<int>::max());
                end_of_line(fields);
                if (!count) throw std::runtime_error("empty vertex set");
                graph = std::make_unique<Graph>(static_cast<int>(count));
                continue;
            }
            if (!graph) throw std::runtime_error("GRAPH must be first");
            const auto read_node = [&]() {
                return static_cast<int>(read_number(fields, graph->size() - 1));
            };
            if (op == "ADD_EDGE") {
                const Value id = read_number(fields, infinity);
                const int from = read_node();
                const int to = read_node();
                const Weight weight = read_weight(fields);
                end_of_line(fields);
                if (!graph->add(id, {from, to, weight})) {
                    throw std::runtime_error("edge ID already present");
                }
            } else if (op == "UPDATE_EDGE") {
                const Value id = read_number(fields, infinity);
                const Weight weight = read_weight(fields);
                end_of_line(fields);
                if (!graph->update(id, weight)) throw std::runtime_error("unknown edge ID");
            } else if (op == "DEL_EDGE") {
                const Value id = read_number(fields, infinity);
                end_of_line(fields);
                if (!graph->remove(id)) throw std::runtime_error("unknown edge ID");
            } else if (op == "QUERY_RCSP" || op == "QUERY_FRONTIER") {
                const int src = read_node();
                const int dst = read_node();
                const Value cap1 = read_number(fields, max_budget);
                const Value cap2 = read_number(fields, max_budget);
                end_of_line(fields);
                const bool frontier = op == "QUERY_FRONTIER";
                print_answer(graph->query(src, dst, cap1, cap2, frontier), frontier);
            } else {
                throw std::runtime_error("unknown operation");
            }
        }
        if (ops.bad()) throw std::runtime_error("cannot read operations file");
        if (!graph) throw std::runtime_error("missing GRAPH");
    } catch (const std::exception& exc) {
        std::cerr << "line " << line_number << " — " << exc.what() << '\n';
        return 2;
    }
    return 0;
}

namespace benchmark {

constexpr int nodes = 20000;
constexpr int lanes = 4;
constexpr int block_size = 100;
constexpr int queries = 600;
constexpr int edits = 2000;
using Roads = std::vector<std::array<Edge, lanes>>;

static Weight weight(int node, int lane, int step) {
    const unsigned value = static_cast<unsigned>(node * 7919 + lane * 41 + step * 131);
    const unsigned mixed = (value ^ (value >> 7)) * 2654435761u;
    return {mixed % 29, 1 + (mixed >> 8) % 5, 1 + (mixed >> 19) % 6};
}

static Roads load(Graph& graph) {
    constexpr std::array<int, 3> offsets{1, 4, 11};
    Roads roads(nodes);
    for (int node = 0; node < nodes; ++node) {
        const int local = node % block_size;
        for (int lane = 0; lane < lanes; ++lane) {
            Edge edge{node, (node + 97) % nodes, {1, 128, 128}};
            if (lane < 3) {
                const int next = local + offsets[lane];
                edge.to = node - local + next % block_size;
                edge.weight = next < block_size ? weight(node, lane, 0) : Weight{0, 128, 128};
            }
            graph.add(node * lanes + lane, edge);
            roads[node][lane] = edge;
        }
    }
    return roads;
}

// Independent dynamic program for this workload's budget-feasible forward corridors.
static Answer oracle(const Roads& roads, int src, int dst, int cap1, int cap2, bool frontier) {
    constexpr int unreachable = std::numeric_limits<int>::max();
    const int width = cap2 + 1;
    const int stride = (cap1 + 1) * width;
    std::vector<int> costs((dst - src + 1) * stride, unreachable);
    const auto row = [&](int node) { return costs.data() + (node - src) * stride; };
    row(dst)[0] = 0;
    for (int node = dst - 1; node >= src; --node) {
        int* here = row(node);
        for (const Edge& edge : roads[node]) {
            const auto [cost, res1, res2] = edge.weight;
            if (edge.to <= node || edge.to > dst || res1 > static_cast<Value>(cap1) ||
                res2 > static_cast<Value>(cap2)) continue;
            const int dr1 = static_cast<int>(res1);
            const int dr2 = static_cast<int>(res2);
            const int offset = dr1 * width + dr2;
            const int* beyond = row(edge.to);
            for (int r1 = 0; r1 <= cap1 - dr1; ++r1) {
                for (int r2 = 0; r2 <= cap2 - dr2; ++r2) {
                    const int index = r1 * width + r2;
                    const int tail_cost = beyond[index];
                    if (tail_cost != unreachable) {
                        here[index + offset] = std::min(here[index + offset],
                                                        tail_cost + static_cast<int>(cost));
                    }
                }
            }
        }
    }

    Answer answer;
    const int* start = row(src);
    if (frontier) {
        std::vector<int> rectangle_min(stride, unreachable);
        for (int r1 = 0; r1 <= cap1; ++r1) {
            for (int r2 = 0; r2 <= cap2; ++r2) {
                const int i = r1 * width + r2;
                int cheaper = unreachable;
                if (r1) cheaper = rectangle_min[i - width];
                if (r2) cheaper = std::min(cheaper, rectangle_min[i - 1]);
                if (start[i] < cheaper) {
                    answer.points.push_back({static_cast<Value>(start[i]), static_cast<Value>(r1),
                                             static_cast<Value>(r2)});
                }
                rectangle_min[i] = std::min(cheaper, start[i]);
            }
        }
        std::sort(answer.points.begin(), answer.points.end());
        return answer;
    }

    const int* best = std::min_element(start, start + stride);
    if (*best == unreachable) return answer;
    const int index = static_cast<int>(best - start);
    int r1 = index / width;
    int r2 = index % width;
    int cost = *best;
    answer.points.push_back({static_cast<Value>(cost), static_cast<Value>(r1),
                             static_cast<Value>(r2)});
    answer.path.push_back(src);
    for (int node = src; node != dst;) {
        const Edge* chosen = nullptr;
        for (const Edge& edge : roads[node]) {
            const auto [weight, dr1, dr2] = edge.weight;
            if (edge.to <= node || edge.to > dst || weight > static_cast<Value>(cost) ||
                dr1 > static_cast<Value>(r1) || dr2 > static_cast<Value>(r2)) continue;
            const int left = (r1 - static_cast<int>(dr1)) * width + r2 - static_cast<int>(dr2);
            if (row(edge.to)[left] == cost - static_cast<int>(weight) &&
                (!chosen || edge.to < chosen->to)) chosen = &edge;
        }
        if (!chosen) throw std::logic_error("benchmark path is inconsistent");
        cost -= static_cast<int>(chosen->weight[0]);
        r1 -= static_cast<int>(chosen->weight[1]);
        r2 -= static_cast<int>(chosen->weight[2]);
        node = chosen->to;
        answer.path.push_back(node);
    }
    return answer;
}

static int run() {
    const auto begin = std::chrono::steady_clock::now();
    Graph graph(nodes);
    auto roads = load(graph);
    int mismatches = 0;
    int changed = 0;
    int rcsp = 0;
    int feasible = 0;
    std::size_t points = 0;
    for (int step = 0; step < queries; ++step) {
        const int block = (step / 3 * 37) % (nodes / block_size);
        const int start = block * block_size;
        const int src = start + 3 + block % 9;
        const int dst = start + 71 + block % 17;
        const int first = start + 12 + (step * 11) % 47;
        const int second = start + 12 + (step * 7) % 48;
        const auto update = [&](int node, int lane) {
            const Weight next = weight(node, lane, step + 1);
            graph.update(node * lanes + lane, next);
            roads[node][lane].weight = next;
            ++changed;
        };
        update(first, 2);
        graph.remove(second * lanes + 1);
        const Edge replacement{second, second + (step % 2 ? 2 : 8),
                               weight(second, 1, step + 1)};
        graph.add(second * lanes + 1, replacement);
        roads[second][1] = replacement;
        changed += 2;
        if (step < 200) update(src, 0);

        const bool frontier = step % 3 == 1;
        const int cap1 = step % 3 == 2 ? 16 + block % 11 : 26 + block % 5;
        const int cap2 = step % 3 == 2 ? 17 + block % 9 : 28 + block % 7;
        const Answer actual = graph.query(src, dst, cap1, cap2, frontier);
        const Answer expected = oracle(roads, src, dst, cap1, cap2, frontier);
        mismatches += actual.points != expected.points || actual.path != expected.path;
        rcsp += !frontier;
        feasible += !expected.points.empty();
        if (frontier) points += expected.points.size();
    }
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() -
                                                         begin).count();
    const bool ok = mismatches == 0 && changed == edits;
    std::cout << "{\"ok\":" << (ok ? "true" : "false") << ",\"nodes\":" << nodes
              << ",\"edges\":" << nodes * lanes << ",\"edits\":" << changed
              << ",\"queries\":" << queries << ",\"rcsp\":" << rcsp
              << ",\"frontier\":" << queries - rcsp << ",\"feasible\":" << feasible
              << ",\"frontier_points\":" << points << ",\"wrong\":" << mismatches
              << ",\"seconds\":" << std::setprecision(9) << seconds << "}\n";
    return ok ? 0 : 1;
}

}  // namespace benchmark

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string(argv[1]) == "run") return run_file(argv[2]);
        if (argc == 2 && std::string(argv[1]) == "bench") return benchmark::run();
        std::cerr << "usage: rcspgraph run <ops.txt> | rcspgraph bench\n";
        return 2;
    } catch (const std::exception& exc) {
        std::cerr << exc.what() << '\n';
        return 2;
    }
}
