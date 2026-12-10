#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

using Vector = std::vector<double>;
using Clock = std::chrono::steady_clock;

struct Point { double x, y; };
struct Material { double kxx, kxy, kyy, lambda, mu, alpha, tref; };
struct Triangle {
    std::array<int, 3> nodes;
    int material;
    std::array<double, 3> source;
    double area = 0;
    std::array<Point, 3> grad{};
};
struct Prescription { int node, component; double value; };
struct Boundary { int a, b, component; double coefficient, end_a, end_b; bool robin = false; };
struct Edge { int a, b; bool exterior; };
enum Mode { Heat, Elastic, Thermo };
struct Mesh {
    Mode mode = Heat;
    std::vector<Point> points;
    std::vector<Material> materials;
    std::vector<Triangle> triangles;
    std::vector<Prescription> prescriptions;
    std::vector<Boundary> boundary;
};
struct Result {
    Vector values, reactions;
    std::array<double, 2> balance{};
    double residual = 0;
    int iterations = 0;
};

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

class Reader {
    std::istream& in_;
public:
    explicit Reader(std::istream& in) : in_(in) {}
    std::string token() {
        std::string value;
        require(bool(in_ >> value), "missing input token");
        return value;
    }
    void expect(const char* label) {
        require(token() == label, "unexpected section or format version");
    }
    int integer(int low, int high) {
        const auto word = token();
        int value = 0;
        const auto last = word.data() + word.size();
        const auto number = std::from_chars(word.data(), last, value);
        require(number.ec == std::errc{} && number.ptr == last &&
                    value >= low && value <= high, "integer out of range");
        return value;
    }
    double real() {
        double value = 0;
        require(bool(in_ >> value) && std::isfinite(value), "invalid finite number");
        return value;
    }
    void finish() {
        std::string extra;
        require(!(in_ >> extra) && in_.eof(), "trailing input");
    }
};

Mesh read_mesh(std::istream& in) {
    Reader r(in);
    Mesh mesh;
    r.expect("ELASTO2D");
    r.expect("1");
    const auto mode = r.token();
    require(mode == "HEAT" || mode == "ELASTIC" || mode == "THERMO", "invalid physics mode");
    mesh.mode = mode == "HEAT" ? Heat : mode == "ELASTIC" ? Elastic : Thermo;

    r.expect("NODES");
    const int count = r.integer(3, 200000);
    auto node = [&] { return r.integer(0, count - 1); };
    auto component = [&] {
        const auto part = r.token();
        if (part == "T" && mesh.mode != Elastic) return 0;
        if (part == "X" && mesh.mode != Heat) return 1;
        if (part == "Y" && mesh.mode != Heat) return 2;
        throw std::runtime_error("component inactive in this mode");
    };
    mesh.points.resize(count);
    for (auto& p : mesh.points) p = {r.real(), r.real()};
    r.expect("MATERIALS");
    mesh.materials.resize(r.integer(1, 200000));
    for (auto& m : mesh.materials) {
        m = {r.real(), r.real(), r.real(), r.real(), r.real(), r.real(), r.real()};
        require(m.kxx > 0 && m.kyy > 0 &&
                    std::abs(m.kxy) / std::sqrt(m.kxx) < std::sqrt(m.kyy),
                "conductivity must be positive definite");
        require(m.mu > 0 && m.lambda > -(2.0 / 3.0) * m.mu,
                "invalid Lame coefficients");
    }
    r.expect("TRIANGLES");
    mesh.triangles.resize(r.integer(1, 400000));
    for (auto& t : mesh.triangles) {
        t.nodes = {node(), node(), node()};
        t.material = r.integer(0, static_cast<int>(mesh.materials.size()) - 1);
        t.source = {r.real(), r.real(), r.real()};
    }
    r.expect("DIRICHLET");
    mesh.prescriptions.resize(r.integer(0, 1200000));
    for (auto& d : mesh.prescriptions) d = {node(), component(), r.real()};
    for (const bool robin : {false, true}) {
        r.expect(robin ? "ROBIN" : "NEUMANN");
        const int n = r.integer(0, 1200000);
        for (int i = 0; i < n; ++i) {
            const int a = node(), b = node(), c = component();
            const double h = robin ? r.real() : 0;
            require(h >= 0, "negative Robin coefficient");
            mesh.boundary.push_back({a, b, c, h, r.real(), r.real(), robin});
        }
    }
    r.expect("END");
    r.finish();
    return mesh;
}

class Components {
    std::vector<int> parent_, size_;
public:
    explicit Components(int n) : parent_(n), size_(n, 1) {
        std::iota(parent_.begin(), parent_.end(), 0);
    }
    int root(int x) {
        while (parent_[x] != x) {
            parent_[x] = parent_[parent_[x]];
            x = parent_[x];
        }
        return x;
    }
    void join(int a, int b) {
        a = root(a);
        b = root(b);
        if (a == b) return;
        if (size_[a] < size_[b]) std::swap(a, b);
        parent_[b] = a;
        size_[a] += size_[b];
    }
};

struct EdgeUse {
    int a, b, start, end;
};

std::vector<Edge> prepare(Mesh& mesh) {
    std::vector<EdgeUse> uses;
    uses.reserve(3 * mesh.triangles.size());
    const int n = static_cast<int>(mesh.triangles.size());
    for (int i = 0; i < n; ++i) {
        auto& t = mesh.triangles[i];
        const auto& a = mesh.points[t.nodes[0]];
        const auto& b = mesh.points[t.nodes[1]];
        const auto& c = mesh.points[t.nodes[2]];
        const Point ab{b.x - a.x, b.y - a.y}, ac{c.x - a.x, c.y - a.y};
        const double ad = ab.x * ac.y, bc = ab.y * ac.x;
        const double det = (ad - bc) + (std::fma(ab.x, ac.y, -ad) - std::fma(ab.y, ac.x, -bc));
        require(std::isfinite(det) && det != 0, "degenerate triangle");
        if (det < 0) std::swap(t.nodes[1], t.nodes[2]);
        const double twice_area = std::abs(det);
        t.area = 0.5 * twice_area;
        require(t.area != 0, "degenerate triangle");
        for (int j = 0; j < 3; ++j) {
            const int next = (j + 1) % 3, last = (j + 2) % 3;
            const auto& p = mesh.points[t.nodes[next]];
            const auto& q = mesh.points[t.nodes[last]];
            t.grad[j] = {(p.y - q.y) / twice_area, (q.x - p.x) / twice_area};
            const int a_node = t.nodes[j], b_node = t.nodes[next];
            uses.push_back({std::min(a_node, b_node), std::max(a_node, b_node),
                            3 * i + j, 3 * i + next});
        }
    }
    const auto key = [](const auto& e) { return std::make_pair(e.a, e.b); };
    std::sort(uses.begin(), uses.end(), [&](const auto& a, const auto& b) {
        return key(a) < key(b);
    });
    std::vector<Edge> edges;
    edges.reserve(uses.size() / 2 + mesh.points.size());
    Components fans(3 * n);
    for (size_t i = 0; i < uses.size();) {
        size_t end = i + 1;
        while (end < uses.size() && key(uses[end]) == key(uses[i])) ++end;
        require(end - i <= 2, "non-manifold edge");
        const auto& e = uses[i];
        if (end - i == 2) {
            const auto& f = uses[i + 1];
            require(mesh.triangles[e.start / 3].nodes[e.start % 3] !=
                    mesh.triangles[f.start / 3].nodes[f.start % 3],
                    "overlapping triangles at shared edge");
            fans.join(e.start, f.end);
            fans.join(e.end, f.start);
        }
        edges.push_back({e.a, e.b, end - i == 1});
        i = end;
    }
    std::vector<int> fan(mesh.points.size(), -1);
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j < 3; ++j) {
            const int root = fans.root(3 * i + j), p = mesh.triangles[i].nodes[j];
            require(fan[p] < 0 || fan[p] == root, "non-manifold vertex");
            fan[p] = root;
        }
    }
    require(std::find(fan.begin(), fan.end(), -1) == fan.end(), "isolated vertex");
    for (const auto& b : mesh.boundary) {
        const auto wanted = std::minmax(b.a, b.b);
        const auto edge = std::lower_bound(edges.begin(), edges.end(), wanted,
            [](const Edge& e, const auto& pair) {
                return e.a < pair.first || (e.a == pair.first && e.b < pair.second);
            });
        require(edge != edges.end() && edge->a == wanted.first &&
                    edge->b == wanted.second && edge->exterior, "boundary requires an exterior edge");
    }
    return edges;
}

struct Graph {
    std::vector<int> offset, node;
    explicit Graph(const Mesh& mesh) {
        const int n = static_cast<int>(mesh.points.size());
        offset.assign(n + 1, 0);
        for (const auto& triangle : mesh.triangles) {
            for (int vertex : triangle.nodes) offset[vertex + 1] += 3;
        }
        for (int vertex = 1; vertex <= n; ++vertex) offset[vertex] += offset[vertex - 1];

        node.resize(offset[n]);
        std::vector<int> cursor(offset.begin(), offset.end());
        for (const auto& triangle : mesh.triangles) {
            for (int vertex : triangle.nodes) {
                int at = cursor[vertex];
                for (int neighbor : triangle.nodes) node[at++] = neighbor;
                cursor[vertex] = at;
            }
        }

        std::vector<int> compact;
        compact.reserve(node.size());
        std::vector<int> compact_offset(n + 1);
        for (int vertex = 0; vertex < n; ++vertex) {
            const auto first = node.begin() + offset[vertex];
            const auto last = node.begin() + offset[vertex + 1];
            std::sort(first, last);
            compact_offset[vertex] = static_cast<int>(compact.size());
            for (auto it = first; it != last;) {
                const int neighbor = *it;
                compact.push_back(neighbor);
                do { ++it; } while (it != last && *it == neighbor);
            }
        }
        compact_offset[n] = static_cast<int>(compact.size());
        offset.swap(compact_offset);
        node.swap(compact);
    }
    int slot(int a, int b) const {
        return static_cast<int>(std::lower_bound(node.begin() + offset[a],
                                                node.begin() + offset[a + 1], b) - node.begin());
    }
};

struct Matrix {
    int width;
    std::vector<int> row, col, diag, column_start;
    Vector value;
    Matrix(const Graph& graph, int components)
        : width(components), row((graph.offset.size() - 1) * width + 1),
          col(graph.node.size() * width), diag(row.size() - 1), column_start(diag.size()),
          value(col.size() * width) {
        for (int i = 0; i < size(); ++i) {
            const int vertex = i / width;
            const int degree = graph.offset[vertex + 1] - graph.offset[vertex];
            row[i + 1] = row[i] + degree * width;
            int at = row[i];
            column_start[i] = graph.offset[vertex] * width - at;
            for (int k = graph.offset[vertex]; k < graph.offset[vertex + 1]; ++k) {
                const int j = graph.node[k] * width;
                for (int c = 0; c < width; ++c) {
                    if (i == j + c) diag[i] = at;
                    if (i % width == 0) col[at + column_start[i]] = j + c;
                    ++at;
                }
            }
        }
    }
    int size() const { return static_cast<int>(diag.size()); }
    int column(int i, int k) const { return col[k + column_start[i]]; }
    void multiply(const Vector& x, Vector& out) const {
        for (int i = 0; i < size(); ++i) {
            double entry = 0;
            for (int k = row[i]; k < row[i + 1]; ++k) entry += value[k] * x[column(i, k)];
            out[i] = entry;
        }
    }
};

struct Conditions {
    std::vector<unsigned char> prescribed;
    Vector values;
};

Conditions constraints(const Mesh& mesh, const std::vector<Edge>& edges, bool heat) {
    const int n = static_cast<int>(mesh.points.size()), width = heat ? 1 : 2;
    Conditions result{std::vector<unsigned char>(n * width), Vector(n * width)};
    Components parts(n);
    for (const auto& edge : edges) parts.join(edge.a, edge.b);
    std::vector<int> first_x(n, -1), first_y(n, -1);
    std::vector<unsigned char> rotation(n);
    const auto restrain = [&](int node, int c) {
        const int r = parts.root(node);
        auto& first = c == 0 ? first_x[r] : first_y[r];
        if (first < 0) first = node;
        const auto& a = mesh.points[first];
        const auto& b = mesh.points[node];
        if ((c == 0 && a.y != b.y) || (c == 1 && a.x != b.x)) rotation[r] = 1;
    };
    for (const auto& d : mesh.prescriptions) {
        if (heat != (d.component == 0)) continue;
        const int c = heat ? 0 : d.component - 1, i = d.node * width + c;
        require(!result.prescribed[i] || result.values[i] == d.value, "conflicting prescribed values");
        result.prescribed[i] = 1;
        result.values[i] = d.value;
        restrain(d.node, c);
    }
    for (const auto& b : mesh.boundary) {
        if (heat != (b.component == 0) || b.coefficient == 0) continue;
        const int c = heat ? 0 : b.component - 1;
        restrain(b.a, c);
        restrain(b.b, c);
    }
    for (int i = 0; i < n; ++i) {
        if (parts.root(i) == i) {
            require(first_x[i] >= 0 && (heat || (first_y[i] >= 0 && rotation[i])),
                    "unrestrained component");
        }
    }
    return result;
}

struct Strain { double x, y, shear; };

Strain basis_strain(const Point& g, int c) {
    return c == 0 ? Strain{g.x, 0, g.y} : Strain{0, g.y, g.x};
}

double stiffness(const Material& m, const Triangle& t, int i, int j, bool heat) {
    if (heat) {
        const auto& a = t.grad[i];
        const auto& b = t.grad[j];
        return t.area * (a.x * (m.kxx * b.x + m.kxy * b.y) +
                         a.y * (m.kxy * b.x + m.kyy * b.y));
    }
    const auto a = basis_strain(t.grad[i / 2], i % 2);
    const auto b = basis_strain(t.grad[j / 2], j % 2);
    return t.area * (m.lambda * (a.x + a.y) * (b.x + b.y) +
        m.mu * (2 * a.x * b.x + 2 * a.y * b.y + a.shear * b.shear));
}

double thermal_stress(const Material& m, const Triangle& t, const Vector* temperature) {
    if (!temperature || m.alpha == 0) return 0;
    const auto& u = *temperature;
    const double offset = ((u[t.nodes[0]] - m.tref) + (u[t.nodes[1]] - m.tref) +
                           (u[t.nodes[2]] - m.tref)) / 3;
    return (3 * m.lambda + 2 * m.mu) * m.alpha * offset;
}

double edge_weight(const Mesh& mesh, const Boundary& b) {
    const auto& a = mesh.points[b.a];
    const auto& z = mesh.points[b.b];
    return std::hypot(a.x - z.x, a.y - z.y) / 6;
}

void assemble(const Mesh& mesh, const Graph& graph, Matrix& a, Vector& rhs,
              bool heat, const Vector* temperature) {
    const int width = a.width;
    for (const auto& t : mesh.triangles) {
        const auto& m = mesh.materials[t.material];
        const double thermal = thermal_stress(m, t, temperature);
        for (int r = 0; r < 3; ++r) {
            const int node = t.nodes[r];
            for (int c = 0; c < width; ++c) {
                const int i = node * width + c;
                const auto& g = t.grad[r];
                rhs[i] += t.area * (t.source[heat ? 0 : c + 1] / 3 +
                                    thermal * (c == 0 ? g.x : g.y));
                for (int s = r; s < 3; ++s) {
                    const int neighbor = t.nodes[s], j = neighbor * width;
                    const int at = a.row[i] + (graph.slot(node, neighbor) - graph.offset[node]) * width;
                    const int back = (graph.slot(neighbor, node) - graph.offset[neighbor]) * width + c;
                    for (int d = s == r ? c : 0; d < width; ++d) {
                        const double k = stiffness(m, t, r * width + c, s * width + d, heat);
                        a.value[at + d] += k;
                        if (i != j + d) a.value[a.row[j + d] + back] += k;
                    }
                }
            }
        }
    }
    for (const auto& b : mesh.boundary) {
        if (heat != (b.component == 0)) continue;
        const int c = heat ? 0 : b.component - 1;
        const int i = b.a * width + c, j = b.b * width + c;
        const double w = edge_weight(mesh, b);
        const double h = b.coefficient;
        rhs[i] += w * (2 * b.end_a + b.end_b) * (b.robin ? h : 1);
        rhs[j] += w * (b.end_a + 2 * b.end_b) * (b.robin ? h : 1);
        if (h > 0) {
            const int ij = (graph.slot(b.a, b.b) - graph.offset[b.a]) * width + c;
            const int ji = (graph.slot(b.b, b.a) - graph.offset[b.b]) * width + c;
            a.value[a.diag[i]] += 2 * w * h;
            a.value[a.diag[j]] += 2 * w * h;
            a.value[a.row[i] + ij] += w * h;
            a.value[a.row[j] + ji] += w * h;
        }
    }
}

void eliminate(Matrix& a, Vector& rhs, const Conditions& boundary) {
    // Apply Dirichlet values by reducing the free equations and turning the
    // constrained block into identity rows.  Zeroing both sides of each
    // constrained column keeps the operator symmetric for CG.
    for (int row = 0; row < a.size(); ++row) {
        for (int k = a.row[row]; k < a.row[row + 1]; ++k) {
            const int column = a.column(row, k);
            if (!boundary.prescribed[column]) continue;
            if (!boundary.prescribed[row]) {
                rhs[row] -= a.value[k] * boundary.values[column];
            }
            a.value[k] = 0.0;
        }
    }
    for (int i = 0; i < a.size(); ++i) {
        if (!boundary.prescribed[i]) continue;
        std::fill(a.value.begin() + a.row[i], a.value.begin() + a.row[i + 1], 0);
        a.value[a.diag[i]] = 1;
        rhs[i] = boundary.values[i];
    }
}

double dot(const Vector& a, const Vector& b) {
    return std::inner_product(a.begin(), a.end(), b.begin(), 0.0);
}

struct BlockIncompleteCholesky {
    int width = 1;
    int vertices = 0;
    std::vector<int> row_start, column;
    std::vector<double> factor_value;
    std::vector<std::array<double, 4>> diagonal_block;
    std::vector<int> transpose_start, transpose_row;
    std::vector<double> transpose_value;
    std::vector<double> work;

    static void multiply_transpose(const std::array<double, 4>& left,
                                  const std::array<double, 4>& right, int w,
                                  std::array<double, 4>& out) {
        out.fill(0.0);
        for (int c = 0; c < w; ++c) {
            for (int d = 0; d < w; ++d) {
                double sum = 0.0;
                for (int k = 0; k < w; ++k) {
                    sum += left[c * w + k] * right[d * w + k]; // right^T[k,d] = right[d,k]
                }
                out[c * w + d] = sum;
            }
        }
    }

    static void subtract_product(std::array<double, 4>& target,
                                 const std::array<double, 4>& left,
                                 const std::array<double, 4>& right_transpose, int w) {
        std::array<double, 4> product{};
        multiply_transpose(left, right_transpose, w, product);
        for (int i = 0; i < w * w; ++i) target[i] -= product[i];
    }

    // Solve X * L^T = rhs, where L is the lower triangular Cholesky block.
    static std::array<double, 4> solve_right_lt(const std::array<double, 4>& l,
                                                const std::array<double, 4>& rhs, int w) {
        std::array<double, 4> x = rhs;
        for (int c = 0; c < w; ++c) {
            for (int d = 0; d < w; ++d) {
                double value = x[c * w + d];
                for (int k = 0; k < d; ++k) {
                    value -= x[c * w + k] * l[d * w + k]; // (L^T)[k,d] = L[d,k]
                }
                x[c * w + d] = value / l[d * w + d];
            }
        }
        return x;
    }

    static bool cholesky_block(std::array<double, 4>& matrix, int w) {
        for (int c = 0; c < w; ++c) {
            for (int d = 0; d <= c; ++d) {
                double sum = matrix[c * w + d];
                for (int k = 0; k < d; ++k) sum -= matrix[c * w + k] * matrix[d * w + k];
                if (c == d) {
                    if (!std::isfinite(sum) || !(sum > 1e-14)) return false;
                    matrix[c * w + c] = std::sqrt(sum);
                } else {
                    matrix[c * w + d] = sum / matrix[d * w + d];
                }
            }
        }
        return true;
    }

    bool build(const Matrix& matrix, double shift, int max_level) {
        width = matrix.width;
        vertices = matrix.size() / width;
        const int w = width;
        std::vector<std::vector<std::pair<int, std::array<double, 4>>>> lower(vertices);
        std::vector<std::array<double, 4>> diagonal_a(vertices);
        for (int v = 0; v < vertices; ++v) {
            diagonal_a[v].fill(0.0);
            for (int c = 0; c < w; ++c) {
                const int row = v * w + c;
                for (int k = matrix.row[row]; k < matrix.row[row + 1]; ++k) {
                    const int column = matrix.column(row, k);
                    const int u = column / w;
                    const int component = column % w;
                    const double value = matrix.value[k];
                    if (u == v) {
                        diagonal_a[v][c * w + component] = value;
                    } else if (u < v) {
                        auto& blocks = lower[v];
                        auto found = std::lower_bound(blocks.begin(), blocks.end(), u,
                            [](const auto& entry, int value_id) { return entry.first < value_id; });
                        if (found == blocks.end() || found->first != u) {
                            std::array<double, 4> zero{};
                            found = blocks.insert(found, {u, zero});
                        }
                        found->second[c * w + component] = value;
                    }
                }
            }
            std::sort(lower[v].begin(), lower[v].end(),
                      [](const auto& a, const auto& b) { return a.first < b.first; });
        }

        std::vector<std::vector<std::pair<int, int>>> level_adjacency(vertices);
        for (int v = 0; v < vertices; ++v) {
            for (const auto& entry : lower[v]) {
                level_adjacency[v].push_back({entry.first, 0});
                level_adjacency[entry.first].push_back({v, 0});
            }
        }
        auto compact_levels = [](std::vector<std::pair<int, int>>& entries) {
            std::sort(entries.begin(), entries.end(),
                      [](const auto& a, const auto& b) {
                          return a.first != b.first ? a.first < b.first : a.second < b.second;
                      });
            size_t write = 0;
            for (size_t read = 0; read < entries.size();) {
                const int neighbor = entries[read].first;
                int best = entries[read].second;
                size_t next = read + 1;
                while (next < entries.size() && entries[next].first == neighbor) {
                    best = std::min(best, entries[next].second);
                    ++next;
                }
                entries[write++] = {neighbor, best};
                read = next;
            }
            entries.resize(write);
        };
        for (auto& entries : level_adjacency) compact_levels(entries);

        for (int pivot = 0; pivot < vertices; ++pivot) {
            std::vector<std::pair<int, int>> later;
            for (const auto& entry : level_adjacency[pivot]) {
                if (entry.first > pivot) later.push_back(entry);
            }
            for (size_t i = 0; i < later.size(); ++i) {
                for (size_t j = i + 1; j < later.size(); ++j) {
                    const int level = later[i].second + later[j].second + 1;
                    if (level > max_level) continue;
                    level_adjacency[later[i].first].push_back({later[j].first, level});
                    level_adjacency[later[j].first].push_back({later[i].first, level});
                }
            }
            for (const auto& entry : later) compact_levels(level_adjacency[entry.first]);
        }
        std::vector<std::vector<int>> pattern(vertices);
        for (int v = 0; v < vertices; ++v) {
            for (const auto& entry : level_adjacency[v]) {
                if (entry.first < v) pattern[v].push_back(entry.first);
            }
        }

        row_start.assign(vertices + 1, 0);
        column.clear();
        factor_value.clear();
        diagonal_block.assign(vertices, {});
        std::vector<std::array<double, 4>> current_row;
        for (int v = 0; v < vertices; ++v) {
            row_start[v] = static_cast<int>(column.size());
            current_row.resize(pattern[v].size());
            for (int q = 0; q < static_cast<int>(pattern[v].size()); ++q) {
                const int u = pattern[v][q];
                std::array<double, 4> rhs{};
                const auto& originals = lower[v];
                const auto original = std::lower_bound(originals.begin(), originals.end(), u,
                    [](const auto& entry, int value_id) { return entry.first < value_id; });
                if (original != originals.end() && original->first == u) rhs = original->second;
                for (int p = 0; p < q; ++p) {
                    const int k = pattern[v][p];
                    const auto begin = column.begin() + row_start[u];
                    const auto end = column.begin() + row_start[u + 1];
                    const auto found = std::lower_bound(begin, end, k);
                    if (found != end && *found == k) {
                        const int position = static_cast<int>(found - column.begin());
                        std::array<double, 4> parent_block{};
                        for (int i = 0; i < w * w; ++i) {
                            parent_block[i] = factor_value[position * w * w + i];
                        }
                        subtract_product(rhs, current_row[p], parent_block, w);
                    }
                }
                current_row[q] = solve_right_lt(diagonal_block[u], rhs, w);
            }

            auto pivot = diagonal_a[v];
            for (int c = 0; c < w; ++c) pivot[c * w + c] += shift * std::max(1.0, std::abs(diagonal_a[v][c * w + c]));
            for (const auto& block : current_row) {
                std::array<double, 4> product{};
                multiply_transpose(block, block, w, product);
                for (int i = 0; i < w * w; ++i) pivot[i] -= product[i];
            }
            if (!cholesky_block(pivot, w)) return false;
            diagonal_block[v] = pivot;
            for (int q = 0; q < static_cast<int>(pattern[v].size()); ++q) {
                column.push_back(pattern[v][q]);
                for (int i = 0; i < w * w; ++i) {
                    factor_value.push_back(current_row[q][i]);
                }
            }
            row_start[v + 1] = static_cast<int>(column.size());
        }

        std::vector<int> count(vertices, 0);
        for (int u : column) ++count[u];
        transpose_start.assign(vertices + 1, 0);
        for (int v = 0; v < vertices; ++v) transpose_start[v + 1] = transpose_start[v] + count[v];
        std::vector<int> cursor = transpose_start;
        transpose_row.resize(column.size());
        transpose_value.resize(column.size() * w * w);
        for (int v = 0; v < vertices; ++v) {
            for (int position = row_start[v]; position < row_start[v + 1]; ++position) {
                const int u = column[position];
                const int at = cursor[u]++;
                transpose_row[at] = v;
                std::array<double, 4> transposed{};
                for (int c = 0; c < w; ++c)
                    for (int d = 0; d < w; ++d)
                        transposed[c * w + d] =
                            factor_value[position * w * w + d * w + c];
                for (int i = 0; i < w * w; ++i) {
                    transpose_value[at * w * w + i] = transposed[i];
                }
            }
        }
        work.assign(vertices * w, 0.0);
        return true;
    }

    void apply(const Vector& rhs, Vector& solution) {
        const int w = width;
        Vector& forward = work;
        for (int v = 0; v < vertices; ++v) {
            for (int c = 0; c < w; ++c) {
                double value = rhs[v * w + c];
                for (int position = row_start[v]; position < row_start[v + 1]; ++position) {
                    const int u = column[position];
                    const double* block = factor_value.data() + position * w * w;
                    for (int d = 0; d < w; ++d) {
                        value -= block[c * w + d] * forward[u * w + d];
                    }
                }
                for (int d = 0; d < c; ++d) {
                    value -= diagonal_block[v][c * w + d] * forward[v * w + d];
                }
                forward[v * w + c] = value / diagonal_block[v][c * w + c];
            }
        }
        for (int v = vertices - 1; v >= 0; --v) {
            for (int c = w - 1; c >= 0; --c) {
                double value = forward[v * w + c];
                for (int position = transpose_start[v];
                     position < transpose_start[v + 1]; ++position) {
                    const int u = transpose_row[position];
                    const double* block_t =
                        transpose_value.data() + position * w * w;
                    for (int d = 0; d < w; ++d) {
                        value -= block_t[c * w + d] * solution[u * w + d];
                    }
                }
                for (int d = c + 1; d < w; ++d) {
                    value -= diagonal_block[v][d * w + c] * solution[v * w + d];
                }
                solution[v * w + c] = value / diagonal_block[v][c * w + c];
            }
        }
    }
};

Result iterate(const Matrix& a, const Vector& rhs) {
    Result solution;
    const int n = a.size();
    auto& x = solution.values;
    x.resize(n);
    Vector r(rhs), z(n), p(n), ap(n);
    const double rhs_norm_squared = dot(rhs, rhs);
    if (rhs_norm_squared == 0.0) return solution;

    for (int i = 0; i < n; ++i) {
        const double diagonal = a.value[a.diag[i]];
        require(std::isfinite(diagonal) && diagonal > 0, "nonpositive stiffness");
    }

    BlockIncompleteCholesky preconditioner;
    bool preconditioned = false;
    const double shifts[] = {0.0, 1e-12, 1e-10, 1e-8, 1e-6, 1e-4, 1e-2};
    for (int level = 2; level >= 0 && !preconditioned; --level) {
        for (double shift : shifts) {
            if (preconditioner.build(a, shift, level)) {
                preconditioned = true;
                break;
            }
        }
    }
    require(preconditioned, "block incomplete Cholesky factorization broke down");

    preconditioner.apply(r, z);
    p = z;
    double rho = dot(r, z);
    for (int it = 1; it <= 5000; ++it) {
        a.multiply(p, ap);
        const double curvature = dot(p, ap);
        require(std::isfinite(curvature) && curvature > 0, "nonpositive search curvature");
        const double step = rho / curvature;
        for (int i = 0; i < n; ++i) {
            x[i] += step * p[i];
            r[i] -= step * ap[i];
        }
        preconditioner.apply(r, z);
        solution.residual = std::sqrt(dot(r, r) / rhs_norm_squared);
        if (solution.residual <= 1e-12) {
            solution.iterations = it;
            return solution;
        }
        const double next = dot(r, z);
        require(std::isfinite(next) && next >= 0.0, "CG preconditioned residual broke down");
        const double beta = next / rho;
        for (int i = 0; i < n; ++i) p[i] = z[i] + beta * p[i];
        rho = next;
    }
    throw std::runtime_error("PCG iteration limit reached");
}

std::array<double, 2> internal_flux(const Mesh& mesh, const Triangle& t, const Vector& u,
                                    bool heat, double thermal, double& second_y) {
    const auto& m = mesh.materials[t.material];
    if (heat) {
        double dx = 0, dy = 0;
        for (int i = 1; i < 3; ++i) {
            const double du = u[t.nodes[i]] - u[t.nodes[0]];
            dx += du * t.grad[i].x;
            dy += du * t.grad[i].y;
        }
        return {m.kxx * dx + m.kxy * dy, m.kxy * dx + m.kyy * dy};
    }
    Strain e{};
    for (int i = 1; i < 3; ++i) {
        const double dx = u[2 * t.nodes[i]] - u[2 * t.nodes[0]];
        const double dy = u[2 * t.nodes[i] + 1] - u[2 * t.nodes[0] + 1];
        e.x += dx * t.grad[i].x;
        e.y += dy * t.grad[i].y;
        e.shear += dx * t.grad[i].y + dy * t.grad[i].x;
    }
    const double hydrostatic = m.lambda * (e.x + e.y) - thermal;
    second_y = hydrostatic + 2 * m.mu * e.y;
    return {hydrostatic + 2 * m.mu * e.x, m.mu * e.shear};
}

void recover(const Mesh& mesh, bool heat, const Vector* temperature,
             const Conditions& bc, Result& out, Vector& imbalance) {
    const int width = heat ? 1 : 2;
    const auto& u = out.values;
    out.reactions.assign(u.size(), 0);
    std::fill(imbalance.begin(), imbalance.end(), 0);
    std::array<long double, 2> net{}, absolute{}, rounding_scale{};
    const auto external = [&](int i, double load) {
        const int c = i % width;
        net[c] += load;
        absolute[c] += std::abs(load);
        imbalance[i] += load;
    };
    for (const auto& t : mesh.triangles) {
        const auto& m = mesh.materials[t.material];
        const double thermal = thermal_stress(m, t, temperature);
        double yy = 0;
        const auto flux = internal_flux(mesh, t, u, heat, thermal, yy);
        double gradient_scale = 0;
        for (int j = 0; j < 3; ++j) {
            const auto& g = t.grad[j];
            const int i = t.nodes[j] * width;
            const double magnitude = heat ? std::abs(u[i]) : std::max(std::abs(u[i]), std::abs(u[i + 1]));
            gradient_scale += (std::abs(g.x) + std::abs(g.y)) * magnitude;
        }
        const double constitutive_scale = heat ? std::max(m.kxx, m.kyy) + std::abs(m.kxy)
                                                : 2 * (std::abs(m.lambda) + m.mu);
        const double stress_scale = constitutive_scale * gradient_scale + std::abs(thermal);
        for (int j = 0; j < 3; ++j) {
            const int i = t.nodes[j] * width;
            const auto& g = t.grad[j];
            const double force_scale = std::abs(t.area) * (std::abs(g.x) + std::abs(g.y)) * stress_scale;
            rounding_scale[0] += force_scale;
            if (!heat) rounding_scale[1] += force_scale;
            external(i, t.area * t.source[heat ? 0 : 1] / 3);
            imbalance[i] -= t.area * (g.x * flux[0] + g.y * flux[1]);
            if (!heat) {
                external(i + 1, t.area * t.source[2] / 3);
                imbalance[i + 1] -= t.area * (g.x * flux[1] + g.y * yy);
            }
        }
    }
    for (const auto& b : mesh.boundary) {
        if (heat != (b.component == 0)) continue;
        const int c = heat ? 0 : b.component - 1;
        const int i = b.a * width + c, j = b.b * width + c;
        const double w = edge_weight(mesh, b);
        const double qa = b.robin ? b.coefficient * (b.end_a - u[i]) : b.end_a;
        const double qb = b.robin ? b.coefficient * (b.end_b - u[j]) : b.end_b;
        if (b.robin) {
            rounding_scale[c] += 3 * w * b.coefficient *
                (std::abs(b.end_a) + std::abs(b.end_b) + std::abs(u[i]) + std::abs(u[j]));
        }
        external(i, w * (2 * qa + qb));
        external(j, w * (qa + 2 * qb));
    }
    for (size_t i = 0; i < u.size(); ++i) {
        require(std::isfinite(u[i]) && std::isfinite(imbalance[i]), "non-finite solution");
        if (bc.prescribed[i]) {
            out.reactions[i] = -imbalance[i];
            imbalance[i] = 0;
        }
        net[i % width] += out.reactions[i];
        absolute[i % width] += std::abs(out.reactions[i]);
    }
    for (int c = 0; c < width; ++c) {
        // A nominally unloaded component can have reaction-sized roundoff.
        const long double roundoff = 32 * std::numeric_limits<double>::epsilon() * rounding_scale[c];
        out.balance[c] = std::isfinite(roundoff) && absolute[c] <= roundoff ? 0 :
            static_cast<double>(std::abs(net[c]) / absolute[c]);
        require(std::isfinite(out.balance[c]), "non-finite balance");
    }
}

Result solve(const Mesh& mesh, const std::vector<Edge>& edges, const Graph& graph,
             bool heat, const Vector* temperature = nullptr) {
    const auto bc = constraints(mesh, edges, heat);
    Matrix a(graph, heat ? 1 : 2);
    Vector rhs(a.size());
    assemble(mesh, graph, a, rhs, heat, temperature);
    eliminate(a, rhs, bc);
    auto result = iterate(a, rhs);
    Vector imbalance(a.size());
    recover(mesh, heat, temperature, bc, result, imbalance);
    return result;
}

struct Fields {
    Result heat, elastic;
};

Fields simulate(Mesh& mesh) {
    const int node_count = static_cast<int>(mesh.points.size());
    std::vector<std::vector<int>> adjacency(node_count);
    for (const auto& triangle : mesh.triangles) {
        for (int i = 0; i < 3; ++i) {
            for (int j = i + 1; j < 3; ++j) {
                adjacency[triangle.nodes[i]].push_back(triangle.nodes[j]);
                adjacency[triangle.nodes[j]].push_back(triangle.nodes[i]);
            }
        }
    }
    for (auto& neighbors : adjacency) {
        std::sort(neighbors.begin(), neighbors.end());
        neighbors.erase(std::unique(neighbors.begin(), neighbors.end()), neighbors.end());
    }

    std::vector<int> order;
    order.reserve(node_count);
    std::vector<unsigned char> seen(node_count, 0);
    for (int start = 0; start < node_count; ++start) {
        if (seen[start]) continue;
        std::vector<int> cm_order, queue;
        queue.push_back(start);
        seen[start] = 1;
        for (size_t head = 0; head < queue.size(); ++head) {
            const int vertex = queue[head];
            cm_order.push_back(vertex);
            std::vector<int> neighbors;
            for (int neighbor : adjacency[vertex]) {
                if (!seen[neighbor]) neighbors.push_back(neighbor);
            }
            std::sort(neighbors.begin(), neighbors.end(), [&](int a, int b) {
                if (adjacency[a].size() != adjacency[b].size())
                    return adjacency[a].size() < adjacency[b].size();
                return a < b;
            });
            for (int neighbor : neighbors) {
                if (!seen[neighbor]) {
                    seen[neighbor] = 1;
                    queue.push_back(neighbor);
                }
            }
        }
        std::reverse(cm_order.begin(), cm_order.end());
        order.insert(order.end(), cm_order.begin(), cm_order.end());
    }

    std::vector<int> new_id(node_count);
    for (int position = 0; position < node_count; ++position) {
        new_id[order[position]] = position;
    }

    Mesh ordered = mesh;
    ordered.points.resize(node_count);
    for (int position = 0; position < node_count; ++position) {
        ordered.points[position] = mesh.points[order[position]];
    }
    for (auto& triangle : ordered.triangles) {
        for (int& node : triangle.nodes) node = new_id[node];
    }
    for (auto& prescription : ordered.prescriptions) prescription.node = new_id[prescription.node];
    for (auto& boundary : ordered.boundary) {
        boundary.a = new_id[boundary.a];
        boundary.b = new_id[boundary.b];
    }
    std::vector<std::vector<int>>().swap(adjacency);
    std::vector<int>().swap(order);
    std::vector<unsigned char>().swap(seen);

    auto edges = prepare(ordered);
    const Graph graph(ordered);
    Fields result;
    if (ordered.mode != Elastic) result.heat = solve(ordered, edges, graph, true);
    if (ordered.mode != Heat) {
        const auto* temperature = ordered.mode == Thermo ? &result.heat.values : nullptr;
        result.elastic = solve(ordered, edges, graph, false, temperature);
    }

    auto map_back = [&](Result& field, int width) {
        if (field.values.empty()) return;
        Vector values(field.values.size()), reactions(field.reactions.size());
        for (int old_node = 0; old_node < node_count; ++old_node) {
            const int new_node = new_id[old_node];
            for (int c = 0; c < width; ++c) {
                values[old_node * width + c] = field.values[new_node * width + c];
                reactions[old_node * width + c] = field.reactions[new_node * width + c];
            }
        }
        field.values.swap(values);
        field.reactions.swap(reactions);
    };
    map_back(result.heat, 1);
    map_back(result.elastic, 2);
    return result;
}

void write_vector(const Vector& v) {
    std::cout << '[';
    for (size_t i = 0; i < v.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << v[i];
    }
    std::cout << ']';
}

void write_field(const char* name, const Result& field, int width,
                 const std::vector<int>& sample = {}) {
    std::cout << ",\"" << name << "\":{\"iterations\":" << field.iterations
              << ",\"residual\":" << field.residual << ",\"balance\":["
              << field.balance[0];
    if (width == 2) std::cout << ',' << field.balance[1];
    std::cout << ']';
    if (sample.empty()) {
        std::cout << ",\"values\":";
        write_vector(field.values);
        std::cout << ",\"reactions\":";
        write_vector(field.reactions);
    } else {
        Vector values;
        for (int node : sample) {
            for (int c = 0; c < width; ++c) values.push_back(field.values[node * width + c]);
        }
        std::cout << ",\"samples\":";
        write_vector(values);
    }
    std::cout << '}';
}

void write_results(const Mesh& mesh, const Fields& fields, double seconds = -1,
                   const std::vector<int>& sample = {}) {
    std::cout << std::setprecision(17) << "{\"nodes\":" << mesh.points.size()
              << ",\"triangles\":" << mesh.triangles.size();
    if (seconds >= 0) std::cout << ",\"seconds\":" << seconds;
    if (!fields.heat.values.empty()) write_field("heat", fields.heat, 1, sample);
    if (!fields.elastic.values.empty()) write_field("elastic", fields.elastic, 2, sample);
    std::cout << "}\n";
}

std::uint32_t mix(std::uint32_t n) {
    n ^= n >> 16;
    n *= 0x7feb352du;
    n ^= n >> 15;
    n *= 0x846ca68bu;
    return n ^ (n >> 16);
}

Mesh benchmark_mesh() {
    constexpr int cols = 593, rows = 59;
    Mesh mesh;
    mesh.mode = Thermo;
    mesh.materials = {
        {1.7, -0.21, 0.9, 1.6, 0.85, 2e-4, 0.4},
        {1.7e6, -2.1e5, 9e5, 1.6e6, 8.5e5, 3e-5, 0.4},
    };
    mesh.points.reserve(cols * rows);
    mesh.triangles.reserve(2 * (cols - 1) * (rows - 1));
    for (int y = 0; y < rows; ++y) {
        for (int x = 0; x < cols; ++x) {
            const int i = y * cols + x;
            const std::uint32_t random = mix(i + 11);
            const bool interior = x > 0 && x < cols - 1 && y > 0 && y < rows - 1;
            const double dx = interior ? (static_cast<int>(random & 255) - 127) / 640.0 : 0;
            const double dy = interior ? (static_cast<int>((random >> 8) & 255) - 127) / 640.0 : 0;
            mesh.points.push_back({8 * (x + dx) / (cols - 1), (y + dy) / (rows - 1)});
            if (x == 0) {
                mesh.prescriptions.push_back({i, 0, 0.15 * y / (rows - 1)});
                mesh.prescriptions.push_back({i, 1, 0.018 * y * y / ((rows - 1) * (rows - 1))});
                mesh.prescriptions.push_back({i, 2, 0.02 * y / (rows - 1)});
            }
            if (y == rows - 1 && x > 0) mesh.prescriptions.push_back({i, 2, 0});
            if (x == cols - 1 && y <= 13) mesh.prescriptions.push_back({i, 0, 0.35});
            if (y > 0 && x == cols - 1) {
                mesh.boundary.push_back({i, i - cols, 0, 1.4, 1.2, 1.2, true});
                mesh.boundary.push_back({i, i - cols, 1, 0.6, 0.08, 0.08, true});
                mesh.boundary.push_back({i, i - cols, 2, 0, -0.05, -0.05});
            }
            if (x > 0 && y == rows - 1) {
                mesh.boundary.push_back({i, i - 1, 0, 0, 0.25, 0.25});
                mesh.boundary.push_back({i, i - 1, 2, 0, -0.07, -0.07});
            }
            if (x + 1 == cols || y + 1 == rows) continue;
            const int material = (x % 17 >= 6 && x % 17 <= 9 && y % 19 >= 7 && y % 19 <= 10) ||
                                 (x < 7 && y > 15 && y < 42) ||
                                 (x >= cols - 8 && y > 3 && y < 13);
            const std::array<double, 3> load{0.2 + x / 930.0, 0.1, -0.12 + y / 1550.0};
            const int a = i, b = i + 1, c = i + cols + 1, d = i + cols;
            if (random & (1u << 16)) {
                mesh.triangles.push_back({{a, b, c}, material, load});
                mesh.triangles.push_back({{a, d, c}, material, load});
            } else {
                mesh.triangles.push_back({{a, b, d}, material, load});
                mesh.triangles.push_back({{b, c, d}, material, load});
            }
        }
    }
    return mesh;
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string(argv[1]) == "run") {
            std::ifstream in(argv[2]);
            require(bool(in), "cannot open mesh");
            auto mesh = read_mesh(in);
            const auto fields = simulate(mesh);
            write_results(mesh, fields);
        } else if (argc == 2 && std::string(argv[1]) == "bench") {
            const auto start = Clock::now();
            auto mesh = benchmark_mesh();
            const auto fields = simulate(mesh);
            const double elapsed = std::chrono::duration<double>(Clock::now() - start).count();
            write_results(mesh, fields, elapsed, {7113, 17321, 24789, 34563});
        } else {
            throw std::runtime_error("usage: elasto2d run <mesh_case.txt> | elasto2d bench");
        }
    } catch (const std::exception& error) {
        std::cerr << "elasto2d: " << error.what() << '\n';
        return 2;
    }
    return 0;
}
