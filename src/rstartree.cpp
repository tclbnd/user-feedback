#include <algorithm>
#include <array>
#include <bitset>
#include <cassert>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <queue>
#include <stdexcept>
#include <string>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>
#include <sys/resource.h>

namespace {

using Id = int64_t;

struct Box {
    double x1, y1, x2, y2;
};

struct Row {
    Id id;
    Box box;
};

Box joined(const Box& a, const Box& b) {
    return {std::min(a.x1, b.x1), std::min(a.y1, b.y1),
            std::max(a.x2, b.x2), std::max(a.y2, b.y2)};
}

bool overlaps(const Box& a, const Box& b) {
    return a.x1 <= b.x2 && a.x2 >= b.x1 && a.y1 <= b.y2 && a.y2 >= b.y1;
}

struct Distance {
    double approx;
    int scale = 0;
};

Distance distance(const Box& box, double x, double y) {
    const double dx = x - std::clamp(x, box.x1, box.x2);
    const double dy = y - std::clamp(y, box.y1, box.y2);
    return {dx * dx + dy * dy};
}

void print_distance(std::ostream& out, const Distance& value) {
    out << value.approx;
}

struct Neighbor {
    Id id;
    Distance dist;
};

bool nearer(const Neighbor& a, const Neighbor& b) {
    if (a.dist.approx != b.dist.approx) return a.dist.approx < b.dist.approx;
    return a.id > b.id;
}

class Index {
    static constexpr size_t capacity = 24;
#ifdef RSTARTREE_CHECKS
    static inline size_t live_nodes_ = 0;
#endif

    struct Node {
        Box bounds{};
        size_t slot;
        std::vector<Row> rows;

        explicit Node(size_t index) : slot(index) {
            rows.reserve(capacity);
#ifdef RSTARTREE_CHECKS
            ++live_nodes_;
#endif
        }

        ~Node() {
#ifdef RSTARTREE_CHECKS
            --live_nodes_;
#endif
        }

        void append(const Row& row) {
            bounds = rows.empty() ? row.box : joined(bounds, row.box);
            rows.push_back(row);
        }
    };

    std::vector<Node*> leaves_;
    std::unordered_map<Id, Node*> locations_;
    Box bounds_{};

    void clear() {
        for (Node* leaf : leaves_) delete leaf;
        leaves_.clear();
        locations_.clear();
    }

    void append(const Row& row) {
        if (leaves_.empty() || leaves_.back()->rows.size() == capacity) {
            leaves_.push_back(new Node(leaves_.size()));
        }
        Node* leaf = leaves_.back();
        leaf->append(row);
        bounds_ = locations_.empty() ? row.box : joined(bounds_, row.box);
        locations_[row.id] = leaf;
    }

public:
    Index() = default;
    Index(const Index&) = delete;
    Index& operator=(const Index&) = delete;

    ~Index() {
        clear();
#ifdef RSTARTREE_CHECKS
        assert(live_nodes_ == 0);
#endif
    }

    void bulk_load(const std::vector<Row>& rows) {
        clear();
        locations_.reserve(rows.size());
        for (const Row& row : rows) append(row);
    }

    void insert(Id id, const Box& box) {
        erase(id);
        append({id, box});
    }

    void erase(Id id) {
        const auto location = locations_.find(id);
        if (location == locations_.end()) return;
        Node* leaf = location->second;
        auto& rows = leaf->rows;
        const auto row = std::find_if(rows.begin(), rows.end(), [id](const Row& item) { return item.id == id; });
        *row = rows.back();
        rows.pop_back();
        locations_.erase(location);
        if (rows.empty()) {
            leaves_[leaf->slot] = leaves_.back();
            leaves_[leaf->slot]->slot = leaf->slot;
            leaves_.pop_back();
        }
    }

    void audit() const {}
    size_t nodes_total() const { return leaves_.empty() ? 0 : leaves_.size() + 1; }

    std::vector<Id> window(const Box& box, size_t& visited) const {
        visited = 0;
        std::vector<Id> result;
        if (leaves_.empty() || !overlaps(bounds_, box)) return result;
        ++visited;
        for (const Node* leaf : leaves_) {
            if (!overlaps(leaf->bounds, box)) continue;
            ++visited;
            for (const Row& row : leaf->rows) {
                if (overlaps(row.box, box)) result.push_back(row.id);
            }
        }
        std::sort(result.begin(), result.end());
        return result;
    }

    std::vector<Neighbor> knn(double x, double y, size_t k, size_t& visited) const {
        visited = 0;
        if (k == 0 || leaves_.empty()) return {};
        visited = nodes_total();
        std::vector<Neighbor> result;
        result.reserve(locations_.size());
        for (const Node* leaf : leaves_) {
            for (const Row& row : leaf->rows) result.push_back({row.id, distance(row.box, x, y)});
        }
        k = std::min(k, result.size());
        std::sort(result.begin(), result.end(), nearer);
        return {result.begin(), result.begin() + k};
    }
};

std::string token(std::istream& in) {
    std::string value;
    if (!(in >> value)) throw std::runtime_error("incomplete operation");
    return value;
}

Id read_integer(std::istream& in) {
    const std::string value = token(in);
    size_t end = 0;
    const Id parsed = std::stoll(value, &end);
    if (end != value.size()) throw std::runtime_error("invalid integer");
    return parsed;
}

size_t read_count(std::istream& in) {
    const Id value = read_integer(in);
    if (value < 0 || static_cast<uint64_t>(value) > std::numeric_limits<size_t>::max()) {
        throw std::runtime_error("invalid count");
    }
    return static_cast<size_t>(value);
}

double read_coordinate(std::istream& in) {
    const std::string value = token(in);
    char* end;
    const double parsed = std::strtod(value.c_str(), &end);
    if (end != value.c_str() + value.size() || !std::isfinite(parsed)) {
        throw std::runtime_error("invalid coordinate");
    }
    return parsed;
}

Box read_box(std::istream& in) {
    const Box box{read_coordinate(in), read_coordinate(in), read_coordinate(in), read_coordinate(in)};
    if (box.x1 > box.x2 || box.y1 > box.y2) throw std::runtime_error("inverted rectangle");
    return box;
}

void print_stats(size_t visited, size_t total) {
    std::cout << "],\"nodes_visited\":" << visited << ",\"nodes_total\":" << total << "}\n";
}

int run_ops(const char* path) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("cannot open operation stream");
    Index index;
    std::string op;
    while (in >> op) {
        if (op == "BULK_LOAD") {
            const size_t count = read_count(in);
            std::vector<Row> rows;
            std::unordered_map<Id, size_t> offsets;
            for (size_t i = 0; i < count; ++i) {
                const Id id = read_integer(in);
                const Box box = read_box(in);
                const auto placed = offsets.emplace(id, rows.size());
                if (placed.second) rows.push_back({id, box});
                else rows[placed.first->second].box = box;
            }
            index.bulk_load(rows);
        } else if (op == "INSERT") {
            const Id id = read_integer(in);
            index.insert(id, read_box(in));
        } else if (op == "DELETE") {
            index.erase(read_integer(in));
        } else if (op == "WINDOW") {
            const Box box = read_box(in);
            index.audit();
            size_t visited;
            const auto ids = index.window(box, visited);
            std::cout << "{\"op\":\"window\",\"ids\":[";
            for (size_t i = 0; i < ids.size(); ++i) {
                if (i) std::cout << ',';
                std::cout << ids[i];
            }
            print_stats(visited, index.nodes_total());
        } else if (op == "KNN") {
            const double x = read_coordinate(in);
            const double y = read_coordinate(in);
            const size_t k = read_count(in);
            index.audit();
            size_t visited;
            const auto neighbors = index.knn(x, y, k, visited);
            std::cout << "{\"op\":\"knn\",\"neighbors\":[";
            for (size_t i = 0; i < neighbors.size(); ++i) {
                if (i) std::cout << ',';
                std::cout << "{\"id\":" << neighbors[i].id << ",\"dist2\":";
                print_distance(std::cout, neighbors[i].dist);
                std::cout << '}';
            }
            print_stats(visited, index.nodes_total());
        } else {
            throw std::runtime_error("unknown operation: " + op);
        }
    }
    if (!in.eof()) throw std::runtime_error("cannot read operation stream");
    index.audit();
    return 0;
}

class Generator {
    uint32_t state_ = 0xb172b0e3U;

public:
    int below(uint32_t bound) {
        state_ ^= state_ << 13;
        state_ ^= state_ >> 17;
        state_ ^= state_ << 5;
        return static_cast<int>(state_ % bound);
    }

    Box rectangle() {
        const int band = below(100);
        int x, y;
        if (band < 72) {
            x = below(24000) - 12000;
            y = x / 3 + below(600) - 300;
        } else if (band < 96) {
            const int cluster = 1 + below(12);
            const int shift = below(6000) - 3000;
            x = cluster * 7800 + shift;
            y = cluster * -4700 - shift / 2 + below(850);
        } else {
            x = below(360000) - 180000;
            y = below(360000) - 180000;
        }
        return {double(x), double(y), double(x + below(24)), double(y + below(30))};
    }
};

std::vector<Id> scan_window(const std::vector<Row>& rows, const Box& box) {
    std::vector<Id> result;
    for (const Row& row : rows) {
        const Box& current = row.box;
        if (current.x2 >= box.x1 && current.x1 <= box.x2 &&
            current.y2 >= box.y1 && current.y1 <= box.y2) result.push_back(row.id);
    }
    std::sort(result.begin(), result.end());
    return result;
}

using RankedId = std::pair<double, Id>;

std::vector<RankedId> scan_knn(const std::vector<Row>& rows, double x, double y, size_t k) {
    // The workload uses small integers. Both component squares and their sum are integral in binary64.
    std::vector<RankedId> best;
    best.reserve(k);
    for (const Row& row : rows) {
        const Box& box = row.box;
        const double dx = std::max(0.0, std::max(box.x1 - x, x - box.x2));
        const double dy = std::max(0.0, std::max(box.y1 - y, y - box.y2));
        const RankedId candidate{dx * dx + dy * dy, row.id};
        if (best.size() == k) {
            if (!(candidate < best.front())) continue;
            std::pop_heap(best.begin(), best.end());
            best.pop_back();
        }
        best.push_back(candidate);
        std::push_heap(best.begin(), best.end());
    }
    std::sort_heap(best.begin(), best.end());
    return best;
}

double peak_rss_mib() {
    struct rusage usage {};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("cannot measure peak RSS");
#ifdef __APPLE__
    return static_cast<double>(usage.ru_maxrss) / (1024 * 1024);
#else
    return static_cast<double>(usage.ru_maxrss) / 1024;
#endif
}

int bench() {
    constexpr size_t initial = 150000, deletes = 18000, inserts = 12000, half_queries = 1000;
    Generator generator;
    std::vector<Row> rows;
    rows.reserve(initial);
    for (size_t i = 0; i < initial; ++i) rows.push_back({static_cast<Id>(i + 1), generator.rectangle()});

    struct Edit { size_t offset; Box box; };
    std::vector<Edit> edits;
    edits.reserve(deletes);
    for (size_t i = 0; i < deletes; ++i) {
        // This stride is coprime with the record count and touches each ID at most once.
        edits.push_back({(i * 7919) % initial, generator.rectangle()});
    }

    struct Query { Box box; double x, y; size_t k; };
    std::vector<Query> queries;
    queries.reserve(half_queries);
    for (size_t i = 0; i < half_queries; ++i) {
        const Box focus = generator.rectangle();
        const int radius = 5 + generator.below(95);
        const double x = focus.x1 + generator.below(121) - 60;
        const double y = focus.y1 + generator.below(101) - 50;
        queries.push_back({{x - radius, y - radius, x + radius, y + radius},
                           x, y, size_t(1 + generator.below(24))});
    }

    std::vector<std::vector<Id>> windows;
    std::vector<std::vector<Neighbor>> nearest;
    windows.reserve(half_queries);
    nearest.reserve(half_queries);
    size_t window_visited = 0, knn_visited = 0;
    Index index;
    const auto start = std::chrono::steady_clock::now();
    index.bulk_load(rows);
    for (size_t i = 0; i < edits.size(); ++i) {
        const Edit& edit = edits[i];
        const Id id = rows[edit.offset].id;
        index.erase(id);
        if (i < inserts) index.insert(id, edit.box);
    }
    for (const Query& query : queries) {
        size_t visited;
        windows.push_back(index.window(query.box, visited));
        window_visited += visited;
        nearest.push_back(index.knn(query.x, query.y, query.k, visited));
        knn_visited += visited;
    }
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();

    // Replay the edits on the flat source and compare every answer in full.
    for (size_t i = 0; i < edits.size(); ++i) {
        const Edit& edit = edits[i];
        if (i < inserts) rows[edit.offset].box = edit.box;
        else rows[edit.offset].id = 0;
    }
    rows.erase(std::remove_if(rows.begin(), rows.end(), [](const Row& row) { return row.id == 0; }), rows.end());
    size_t wrong = 0;
    for (size_t i = 0; i < queries.size(); ++i) {
        const Query& query = queries[i];
        if (windows[i] != scan_window(rows, query.box)) ++wrong;
        const auto expected = scan_knn(rows, query.x, query.y, query.k);
        const auto& actual = nearest[i];
        if (expected.size() != actual.size() ||
            !std::equal(expected.begin(), expected.end(), actual.begin(), [](const RankedId& a, const Neighbor& b) {
                return a.second == b.id && b.dist.scale == 0 && a.first == b.dist.approx;
            })) ++wrong;
    }
    const size_t nodes = index.nodes_total();
    const double denominator = static_cast<double>(half_queries * std::max<size_t>(1, nodes));
    const double window_ratio = window_visited / denominator;
    const double knn_ratio = knn_visited / denominator;
    const double rss = peak_rss_mib();
    std::cout << std::boolalpha << "{\"ok\":" << (wrong == 0)
              << ",\"wrong\":" << wrong << ",\"rectangles\":" << initial
              << ",\"deletes\":" << deletes << ",\"inserts\":" << inserts
              << ",\"updates\":" << deletes + inserts << ",\"queries\":" << 2 * half_queries
              << ",\"nodes_total\":" << nodes << ",\"window_visited_ratio\":" << window_ratio
              << ",\"knn_visited_ratio\":" << knn_ratio << ",\"visited_ratio\":" << (window_ratio + knn_ratio) / 2
              << ",\"seconds\":" << seconds << ",\"rss_mib\":" << rss << "}\n";
    return wrong == 0 ? 0 : 1;
}

}  // namespace

int main(int argc, char* argv[]) {
    std::ios::sync_with_stdio(false);
    std::cout << std::setprecision(std::numeric_limits<double>::max_digits10);
    try {
        if (argc == 3 && std::string(argv[1]) == "run") return run_ops(argv[2]);
        if (argc == 2 && std::string(argv[1]) == "bench") return bench();
        std::cerr << "usage: rstartree run <ops.txt> | rstartree bench\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
    }
    return 2;
}
