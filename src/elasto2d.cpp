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
        t.area = 0.5 * det;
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
    explicit Graph(const Mesh& mesh) : offset(mesh.points.size() + 1) {
        node.reserve(mesh.points.size() + 6 * mesh.triangles.size());
        for (int vertex = 0; vertex < static_cast<int>(mesh.points.size()); ++vertex) {
            const auto begin = offset[vertex];
            for (const auto& triangle : mesh.triangles) {
                const auto& corners = triangle.nodes;
                if (std::find(corners.begin(), corners.end(), vertex) != corners.end()) {
                    node.insert(node.end(), corners.begin(), corners.end());
                }
            }
            std::sort(node.begin() + begin, node.end());
            node.erase(std::unique(node.begin() + begin, node.end()), node.end());
            offset[vertex + 1] = static_cast<int>(node.size());
        }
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
        const double w = b.robin ? edge_weight(mesh, b) : 1.0 / 6;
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

Result iterate(const Matrix& a, const Vector& rhs) {
    Result solution;
    const int n = a.size();
    auto& x = solution.values;
    x.resize(n);
    Vector r(rhs), z(n), p(n), ap(n), inverse(n);
    const double norm = dot(rhs, rhs);
    if (norm == 0) return solution;
    for (int i = 0; i < n; ++i) {
        const double diagonal = a.value[a.diag[i]];
        require(std::isfinite(diagonal) && diagonal > 0, "nonpositive stiffness");
        inverse[i] = 1 / diagonal;
        p[i] = z[i] = inverse[i] * r[i];
    }
    double rho = dot(r, z);
    for (int it = 1; it <= 120; ++it) {
        a.multiply(p, ap);
        const double curvature = dot(p, ap);
        require(curvature > 0, "nonpositive search curvature");
        const double step = rho / curvature;
        for (int i = 0; i < n; ++i) {
            x[i] += step * p[i];
            r[i] -= step * ap[i];
            z[i] = inverse[i] * r[i];
        }
        solution.residual = std::sqrt(dot(r, r) / norm);
        if (solution.residual <= 1e-11) {
            solution.iterations = it;
            return solution;
        }
        const double next = dot(r, z);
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
    auto edges = prepare(mesh);
    const Graph graph(mesh);
    Fields result;
    if (mesh.mode != Elastic) result.heat = solve(mesh, edges, graph, true);
    if (mesh.mode != Heat) {
        const auto* temp = mesh.mode == Thermo ? &result.heat.values : nullptr;
        result.elastic = solve(mesh, edges, graph, false, temp);
    }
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
