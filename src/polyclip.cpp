#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <cmath>
#include <cstdio>
#include <numeric>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

struct Coordinate {
    long double value = 0;

    Coordinate() = default;
    Coordinate(long double n) : value(n) {}

    static Coordinate parse(const std::string& token) {
        const auto integer = [](const std::string& s) {
            const auto start = !s.empty() && (s[0] == '-' || s[0] == '+') ? 1u : 0u;
            if (start == s.size() || s.find_first_not_of("0123456789", start) != std::string::npos)
                throw std::runtime_error("invalid coordinate: " + s);
            return std::stold(s);
        };
        const auto slash = token.find('/');
        if (slash == std::string::npos) return integer(token);
        const auto denominator = integer(token.substr(slash + 1));
        if (denominator == 0) throw std::runtime_error("zero denominator");
        return integer(token.substr(0, slash)) / denominator;
    }
    int sign() const { return (value > 0) - (value < 0); }
    std::string str() const {
        if (!std::isfinite(value)) throw std::runtime_error("coordinate outside numeric range");
        const auto whole = std::round(value);
        if (std::abs(value - whole) < 1e-12L || std::abs(value) > 9e9L) {
            const auto integer = whole == 0 ? 0.0L : whole;
            const auto size = std::snprintf(nullptr, 0, "%.0Lf", integer);
            if (size < 0) throw std::runtime_error("cannot format coordinate");
            std::string out(static_cast<std::size_t>(size) + 1, '\0');
            std::snprintf(out.data(), out.size(), "%.0Lf", integer);
            out.pop_back();
            return out;
        }
        constexpr std::int64_t scale = 1000000000;
        const auto num = static_cast<std::int64_t>(std::round(value * scale));
        const auto divisor = std::gcd(num, scale);
        if (scale == divisor) return std::to_string(num / divisor);
        return std::to_string(num / divisor) + "/" + std::to_string(scale / divisor);
    }
    friend bool operator==(Coordinate a, Coordinate b) { return a.value == b.value; }
    friend bool operator<(Coordinate a, Coordinate b) { return a.value < b.value; }
    friend Coordinate operator+(Coordinate a, Coordinate b) { return a.value + b.value; }
    friend Coordinate operator-(Coordinate a, Coordinate b) { return a.value - b.value; }
    friend Coordinate operator*(Coordinate a, Coordinate b) { return a.value * b.value; }
    friend Coordinate operator/(Coordinate a, Coordinate b) { return a.value / b.value; }
};

template<class R>
struct Point {
    R x, y;
    friend bool operator==(const Point& a, const Point& b) { return a.x == b.x && a.y == b.y; }
    friend bool operator<(const Point& a, const Point& b) {
        return a.x == b.x ? a.y < b.y : a.x < b.x;
    }
    friend Point operator+(const Point& a, const Point& b) { return {a.x + b.x, a.y + b.y}; }
    friend Point operator-(const Point& a, const Point& b) { return {a.x - b.x, a.y - b.y}; }
    friend Point operator*(const Point& a, const R& scale) { return {a.x * scale, a.y * scale}; }
};

template<class R>
R cross(const Point<R>& a, const Point<R>& b) { return a.x * b.y - a.y * b.x; }

template<class R> using Ring = std::vector<Point<R>>;
template<class R> using Input = std::array<std::vector<Ring<R>>, 2>;
using Rules = std::array<bool, 2>;
using Winding = std::array<int, 2>;
enum Operation { Union, Intersect, Diff, Xor, OnlyA, OnlyB };

bool selected(Winding w, const Rules& parity, Operation op) {
    const bool a = parity[0] ? w[0] % 2 != 0 : w[0] != 0;
    const bool b = parity[1] ? w[1] % 2 != 0 : w[1] != 0;
    switch (op) {
        case Union: return a || b;
        case Intersect: return a && b;
        case Diff: return a && !b;
        case Xor: return a != b;
        case OnlyA: return a;
        case OnlyB: return b;
    }
    return false;
}

template<class R>
int crossing(const Point<R>& p, const Point<R>& a, const Point<R>& b) {
    if ((p.y < a.y) == (p.y < b.y) || !(p.x < std::max(a.x, b.x))) return 0;
    const int side = cross(b - a, p - a).sign();
    if (!(p.y < a.y)) return side > 0 ? 1 : 0;
    return side < 0 ? -1 : 0;
}

template<class R>
struct Bounds {
    R left, bottom, right, top;
    explicit Bounds(const Point<R>& p) : left(p.x), bottom(p.y), right(p.x), top(p.y) {}
    void add(const Point<R>& p) {
        left = std::min(left, p.x); right = std::max(right, p.x);
        bottom = std::min(bottom, p.y); top = std::max(top, p.y);
    }
    bool contains(const Bounds& b) const {
        return !(b.left < left || right < b.right || b.bottom < bottom || top < b.top);
    }
    bool overlaps(const Bounds& b) const {
        return !(right < b.left || b.right < left || top < b.bottom || b.top < bottom);
    }
};

template<class R>
struct Contour {
    Ring<R> ring;
    R twice;
    Bounds<R> bounds;
    explicit Contour(Ring<R> vertices) : ring(std::move(vertices)), bounds(ring.front()) {
        const auto& origin = ring.front();
        for (std::size_t i = 1; i < ring.size(); ++i) {
            bounds.add(ring[i]);
            if (i > 1) twice = twice + cross(ring[i - 1] - origin, ring[i] - origin);
        }
    }
};

template<class R>
struct Polygon {
    Contour<R> outer;
    std::vector<Contour<R>> holes;
};

template<class R>
bool contains(const Ring<R>& ring, const Point<R>& p) {
    int winding = 0;
    for (std::size_t i = 0; i < ring.size(); ++i)
        winding += crossing(p, ring[i], ring[(i + 1) % ring.size()]);
    return winding != 0;
}

template<class R>
std::vector<Polygon<R>> group(std::vector<Contour<R>> contours) {
    std::vector<Polygon<R>> polygons;
    for (auto& c : contours)
        if (c.twice.sign() > 0) polygons.push_back({std::move(c), {}});
    for (auto& hole : contours) {
        if (hole.ring.empty() || hole.twice.sign() >= 0) continue;
        const auto sample = (hole.ring[0] + hole.ring[1]) * (R(1) / R(2));
        Polygon<R>* parent = nullptr;
        for (auto& p : polygons) {
            if (p.outer.bounds.contains(hole.bounds) &&
                (!parent || p.outer.twice < parent->outer.twice) &&
                contains(p.outer.ring, sample)) parent = &p;
        }
        if (!parent) throw std::runtime_error("unowned hole");
        parent->holes.push_back(std::move(hole));
    }
    auto less = [](const auto& a, const auto& b) { return a.ring < b.ring; };
    for (auto& p : polygons) std::sort(p.holes.begin(), p.holes.end(), less);
    std::sort(polygons.begin(), polygons.end(), [&](const auto& a, const auto& b) {
        return less(a.outer, b.outer);
    });
    return polygons;
}

template<class R>
class Arrangement {
    struct Segment {
        Point<R> a, b;
        std::vector<std::pair<long double, Point<R>>> cuts;
    };
    struct Edge { Point<R> from, to; };
    const Input<R>& input_;
    std::vector<Edge> pieces_;

    static Point<R> snap(const Point<R>& p) {
        const auto snap_axis = [](R v) { return std::round(v.value * 1e10L) / 1e10L; };
        return {snap_axis(p.x), snap_axis(p.y)};
    }
    Winding sample(const Point<R>& p) const {
        Winding w{};
        for (std::size_t i = 0; i < input_.size(); ++i) {
            for (const auto& ring : input_[i]) {
                int local = 0;
                for (std::size_t j = 0; j < ring.size(); ++j)
                    local += crossing(p, ring[j], ring[(j + 1) % ring.size()]);
                w[i] += std::abs(local);
            }
        }
        return w;
    }

public:
    explicit Arrangement(const Input<R>& input) : input_(input) {
        std::vector<Segment> segments;
        for (const auto& walks : input)
            for (const auto& walk : walks)
                for (std::size_t i = 0; i < walk.size(); ++i) {
                    const auto a = snap(walk[i]), b = snap(walk[(i + 1) % walk.size()]);
                    if (!(a == b)) segments.push_back({a, b, {{0, a}, {1, b}}});
                }
        for (std::size_t i = 0; i < segments.size(); ++i) {
            auto& s = segments[i];
            const auto u = s.b - s.a;
            for (std::size_t j = i + 1; j < segments.size(); ++j) {
                auto& t = segments[j];
                const auto v = t.b - t.a;
                const auto det = cross(u, v).value;
                if (std::abs(det) < 1e-12L) continue;
                const auto p = cross(t.a - s.a, v).value / det;
                const auto q = cross(t.a - s.a, u).value / det;
                if (p < 0 || q < 0 || p > 1 || q > 1) continue;
                const auto point = snap(s.a + u * R(p));
                s.cuts.push_back({p, point});
                t.cuts.push_back({q, point});
            }
        }
        for (auto& s : segments) {
            std::sort(s.cuts.begin(), s.cuts.end());
            for (std::size_t i = 1; i < s.cuts.size(); ++i)
                if (!(s.cuts[i - 1].second == s.cuts[i].second))
                    pieces_.push_back({s.cuts[i - 1].second, s.cuts[i].second});
        }
    }

    std::vector<Polygon<R>> result(const Rules& parity, Operation op) const {
        std::vector<Edge> boundary;
        for (const auto& e : pieces_) {
            const auto middle = (e.from + e.to) * R(0.5L);
            const auto d = e.to - e.from;
            const auto scale = 1e-7L / std::hypot(d.x.value, d.y.value);
            const Point<R> normal{-d.y.value * scale, d.x.value * scale};
            const bool left = selected(sample(middle + normal), parity, op);
            const bool right = selected(sample(middle - normal), parity, op);
            if (left != right) boundary.push_back(left ? e : Edge{e.to, e.from});
        }
        std::sort(boundary.begin(), boundary.end(), [](const Edge& a, const Edge& b) {
            return std::pair{a.from, a.to} < std::pair{b.from, b.to};
        });
        std::vector<bool> used(boundary.size());
        std::vector<Contour<R>> contours;
        for (std::size_t first = 0; first < boundary.size(); ++first) {
            if (used[first]) continue;
            Ring<R> ring;
            auto at = first;
            const auto start = boundary[first].from;
            bool closed = false;
            while (at < boundary.size()) {
                const auto& e = boundary[at];
                if (!used[at]) ring.push_back(e.from);
                used[at] = true;
                if (e.to == start) { closed = true; break; }
                const auto next = std::lower_bound(boundary.begin(), boundary.end(), e.to,
                    [](const Edge& item, const Point<R>& value) { return item.from < value; });
                at = static_cast<std::size_t>(next - boundary.begin());
                if (at < boundary.size() && !(boundary[at].from == e.to)) break;
            }
            if (!closed || ring.size() < 3) continue;
            bool removed;
            do {
                removed = false;
                for (std::size_t i = 0; ring.size() >= 3 && i < ring.size(); ++i) {
                    const auto prev = (i + ring.size() - 1) % ring.size();
                    const auto next = (i + 1) % ring.size();
                    if (std::abs(cross(ring[i] - ring[prev], ring[next] - ring[i]).value) < 1e-12L) {
                        ring.erase(ring.begin() + i);
                        removed = true;
                        break;
                    }
                }
            } while (removed);
            if (ring.size() < 3) continue;
            std::rotate(ring.begin(), std::min_element(ring.begin(), ring.end()), ring.end());
            Contour<R> contour(std::move(ring));
            if (contour.twice.sign()) contours.push_back(std::move(contour));
        }
        return group<R>(std::move(contours));
    }
};

template<class R>
R area(const std::vector<Polygon<R>>& polygons) {
    R twice;
    for (const auto& p : polygons) {
        twice = twice + p.outer.twice;
        for (const auto& hole : p.holes) twice = twice + hole.twice;
    }
    return twice / R(2);
}

template<class R>
bool canonical(const std::vector<Polygon<R>>& polygons) {
    struct Edge {
        const Point<R>* a;
        const Point<R>* b;
        Bounds<R> box;
        std::size_t ring, edge, size;
    };
    std::vector<Edge> edges;
    std::size_t ring_id = 0;
    const auto valid = [&](const Contour<R>& c, int direction) {
        const auto n = c.ring.size();
        if (n < 3 || c.twice.sign() != direction ||
            !(c.ring.front() == *std::min_element(c.ring.begin(), c.ring.end()))) return false;
        for (std::size_t i = 0; i < n; ++i) {
            const auto& a = c.ring[i];
            const auto& b = c.ring[(i + 1) % n];
            const auto& d = c.ring[(i + 2) % n];
            if (!cross(b - a, d - b).sign()) return false;
            Bounds<R> box(a);
            box.add(b);
            edges.push_back({&a, &b, box, ring_id, i, n});
        }
        ++ring_id;
        return true;
    };
    for (const auto& p : polygons) {
        if (!valid(p.outer, 1)) return false;
        for (const auto& h : p.holes) {
            if (!valid(h, -1) || !p.outer.bounds.contains(h.bounds) ||
                !contains(p.outer.ring, (h.ring[0] + h.ring[1]) * (R(1) / R(2)))) return false;
        }
    }
    std::sort(edges.begin(), edges.end(), [](const Edge& a, const Edge& b) {
        return a.box.left < b.box.left;
    });
    for (std::size_t i = 0; i < edges.size(); ++i) {
        const auto& a = edges[i];
        for (std::size_t j = i + 1; j < edges.size(); ++j) {
            const auto& b = edges[j];
            if (a.box.right < b.box.left) break;
            if (!a.box.overlaps(b.box)) continue;
            const bool same = a.ring == b.ring;
            if (same && ((a.edge + 1) % a.size == b.edge || (b.edge + 1) % b.size == a.edge)) continue;
            const auto u = *a.b - *a.a, v = *b.b - *b.a;
            const int c = cross(u, *b.a - *a.a).sign(), d = cross(u, *b.b - *a.a).sign();
            const int p = cross(v, *a.a - *b.a).sign(), q = cross(v, *a.b - *b.a).sign();
            if (same && c * d <= 0 && p * q <= 0) return false;
            if (c * d < 0 && p * q < 0) return false;
            if (!(c || d || p || q)) {
                if (std::max(a.box.left, b.box.left) < std::min(a.box.right, b.box.right) ||
                    std::max(a.box.bottom, b.box.bottom) < std::min(a.box.top, b.box.top)) return false;
            }
        }
    }
    return true;
}

template<class R>
void write(const std::vector<Polygon<R>>& polygons) {
    const auto area_text = area(polygons).str();
    std::cout << "{\"area\":\"" << area_text << "\",\"polygons\":[";
    const auto ring = [](const Ring<R>& points) {
        std::cout << '[';
        for (std::size_t i = 0; i < points.size(); ++i) {
            if (i) std::cout << ',';
            std::cout << "[\"" << points[i].x.str() << "\",\"" << points[i].y.str() << "\"]";
        }
        std::cout << ']';
    };
    for (std::size_t i = 0; i < polygons.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << "{\"outer\":";
        ring(polygons[i].outer.ring);
        std::cout << ",\"holes\":[";
        const auto& holes = polygons[i].holes;
        for (std::size_t j = 0; j < holes.size(); ++j) {
            if (j) std::cout << ',';
            ring(holes[j].ring);
        }
        std::cout << "]}";
    }
    std::cout << "]}\n";
}

template<class R>
void run(const std::string& name) {
    std::ifstream f(name);
    if (!f) throw std::runtime_error("cannot open case");
    const auto token = [&] {
        std::string s;
        if (!(f >> s)) throw std::runtime_error("incomplete case");
        return s;
    };
    const auto count = [&] {
        const auto s = token();
        if (s.find_first_not_of("0123456789") != std::string::npos)
            throw std::runtime_error("invalid count");
        return std::stoull(s);
    };
    const std::array<std::string, 4> names{"UNION", "INTERSECT", "DIFF", "XOR"};
    const auto op = token();
    const auto operation = std::find(names.begin(), names.end(), op);
    if (operation == names.end()) throw std::runtime_error("invalid operation");

    Rules parity;
    for (auto& rule : parity) {
        const auto s = token();
        if (s != "EVEN_ODD" && s != "NON_ZERO") throw std::runtime_error("invalid fill rule");
        rule = s == "EVEN_ODD";
    }
    Input<R> input;
    for (auto& walks : input) {
        const auto n = count();
        for (std::size_t i = 0; i < n; ++i) {
            const auto length = count();
            if (length < 3) throw std::runtime_error("walk shorter than three vertices");
            Ring<R> vertices;
            for (std::size_t j = 0; j < length; ++j)
                vertices.push_back({R::parse(token()), R::parse(token())});
            walks.push_back(std::move(vertices));
        }
    }
    std::string extra;
    if (f >> extra) throw std::runtime_error("trailing tokens");
    const Arrangement<R> arrangement(input);
    write(arrangement.result(parity, static_cast<Operation>(operation - names.begin())));
}

template<class R>
Ring<R> rectangle(int x, int y, int width, int height, bool ccw = true) {
    Ring<R> ring{{x, y}, {x + width, y}, {x + width, y + height}, {x, y + height}};
    if (!ccw) std::reverse(ring.begin(), ring.end());
    return ring;
}

template<class R>
Input<R> workload(int n) {
    Input<R> input;
    auto& a = input[0];
    auto& b = input[1];
    for (int tile = 0; tile < 6; ++tile) {
        const int x = 132 * tile - 70, y = (tile % 3) * 145 - n;
        const int phase = (n + tile) % 5;
        switch ((tile + n) % 3) {
            case 0:
                for (int i = 0; i < 8; ++i) {
                    a.push_back(rectangle<R>(x + i * 9, y, 4 + phase % 2, 78));
                    b.push_back(rectangle<R>(x - 3, y + i * 9 + phase, 78, 4));
                }
                a.push_back({{x + 7, y - 2}, {x + 16, y - 2}, {x + 12, y + 4}});
                break;
            case 1:
                for (int i = 0; i < 6; ++i) {
                    a.push_back(rectangle<R>(x + 10 * i, y, 17, 24, i % 2 == 0));
                    b.push_back(rectangle<R>(x + 10 * i + phase, y, 17, 24));
                    b.push_back(rectangle<R>(x + 10 * i, y + 24, 10, 12));
                }
                a.push_back({{x, y}, {x + 10, y + 12}, {x, y + 24},
                             {x + 10, y + 12}, {x, y}});
                break;
            case 2:
                for (int i = 0; i < 8; ++i) {
                    a.push_back(rectangle<R>(x + 3 * i, y + 3 * i, 76 - 6 * i,
                                             76 - 6 * i, i % 2 == 0));
                    b.push_back(rectangle<R>(x + 8 + 3 * i, y + 5 + 3 * i, 58 - 6 * i,
                                             67 - 6 * i, i % 2 == 0));
                }
                b.push_back({{x + 76, y + 31}, {x + 87, y + 35}, {x + 87, y + 35},
                             {x + 90, y + 39}, {x + 87, y + 43}});
                break;
        }
    }
    return input;
}

template<class R>
bool bench() {
    const auto start = std::chrono::steady_clock::now();
    constexpr int cases = 60;
    int input_edges = 0, area_checks = 0, topology_errors = 0;
    std::size_t polygons = 0;
    for (int i = 0; i < cases; ++i) {
        const auto input = workload<R>(i);
        for (const auto& walks : input)
            for (const auto& ring : walks)
                for (std::size_t j = 0; j < ring.size(); ++j)
                    input_edges += !(ring[j] == ring[(j + 1) % ring.size()]);
        const Arrangement<R> arrangement(input);
        const Rules parity{i % 2 != 0, i % 4 >= 2};
        std::array<R, 6> areas;
        for (auto op : {Union, Intersect, Diff, Xor, OnlyA, OnlyB}) {
            const auto output = arrangement.result(parity, op);
            areas[op] = area(output);
            if (op <= Xor) {
                topology_errors += !canonical(output);
                polygons += output.size();
            }
        }
        if (areas[Union] + areas[Intersect] == areas[OnlyA] + areas[OnlyB] &&
            areas[Xor] == areas[Union] - areas[Intersect] &&
            areas[Diff] == areas[OnlyA] - areas[Intersect]) ++area_checks;
    }
    const auto seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    const bool ok = area_checks == cases && topology_errors == 0;
    std::cout << "{\"ok\":" << (ok ? "true" : "false") << ",\"cases\":" << cases
              << ",\"input_edges\":" << input_edges << ",\"area_checks\":" << area_checks
              << ",\"topology_errors\":" << topology_errors << ",\"polygons\":" << polygons
              << ",\"seconds\":" << seconds << "}\n";
    return ok;
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string(argv[1]) == "run") {
            run<Coordinate>(argv[2]);
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "bench") return bench<Coordinate>() ? 0 : 1;
        std::cerr << "usage: polyclip run <case> | polyclip bench\n";
    } catch (const std::exception& e) {
        std::cerr << "polyclip: " << e.what() << '\n';
    }
    return 2;
}
