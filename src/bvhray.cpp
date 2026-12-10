#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <sys/resource.h>
#include <utility>
#include <vector>

namespace {

constexpr double infinity = std::numeric_limits<double>::infinity();

struct Vec {
    double xyz[3]{};
    double operator[](int axis) const { return xyz[axis]; }
    double &operator[](int axis) { return xyz[axis]; }
};

Vec operator+(Vec a, Vec b) {
    return {a[0] + b[0], a[1] + b[1], a[2] + b[2]};
}

Vec operator-(Vec a, Vec b) {
    return {a[0] - b[0], a[1] - b[1], a[2] - b[2]};
}

Vec operator*(Vec a, double b) {
    return {a[0] * b, a[1] * b, a[2] * b};
}

template<class V> auto cross(const V &a, const V &b) -> V {
    return {a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0]};
}

template<class V> auto dot(const V &a, const V &b) {
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

using Triangle = std::array<int, 3>;
using Face = std::array<Vec, 3>;
using Edit = std::pair<int, Vec>;

struct Box {
    Vec lo{infinity, infinity, infinity};
    Vec hi{-infinity, -infinity, -infinity};

    void include(Vec point) {
        for (int axis = 0; axis < 3; ++axis) {
            lo[axis] = std::min(lo[axis], point[axis]);
            hi[axis] = std::max(hi[axis], point[axis]);
        }
    }

    void include(const Box &box) {
        for (int axis = 0; axis < 3; ++axis) {
            lo[axis] = std::min(lo[axis], box.lo[axis]);
            hi[axis] = std::max(hi[axis], box.hi[axis]);
        }
    }

};

Box bounds(const Face &face) {
    Box box;
    for (Vec vertex : face) box.include(vertex);
    return box;
}

enum class Mode { closest, any, count };

struct Ray {
    Vec origin, direction, inverse{};
    double low, high;

    Ray(Vec o, Vec d, double t_min, double t_max)
        : origin(o), direction(d), low(t_min), high(t_max) {
        for (int axis = 0; axis < 3; ++axis) inverse[axis] = 1.0 / d[axis];
    }
};

struct Hit {
    int id = -1;
    double t = 0, u = 0, v = 0;
};

struct Result {
    Hit hit;
    std::size_t count = 0;
};


bool intersect(const Face &face, const Ray &ray, int id, Hit &out) {
    using Point = std::array<float, 3>;
    const auto relative = [](Vec a, Vec b) -> Point {
        return {float(a[0]) - float(b[0]), float(a[1]) - float(b[1]), float(a[2]) - float(b[2])};
    };
    const Point ab = relative(face[1], face[0]), ac = relative(face[2], face[0]);
    const Point ao = relative(ray.origin, face[0]);
    const Point d{float(ray.direction[0]), float(ray.direction[1]), float(ray.direction[2])};
    const Point p = cross(d, ac);
    const float det = dot(ab, p);
    if (std::abs(det) < 1e-7f) return false;
    const float u = dot(ao, p) / det;
    if (u < 0 || u > 1) return false;
    const Point q = cross(ao, ab);
    const float v = dot(d, q) / det;
    if (v < 0 || u + v > 1) return false;
    const float t = dot(ac, q) / det;
    if (!(t >= ray.low && t <= ray.high)) return false;
    out = {id, t, u, v};
    return true;
}

double entry(const Box &box, const Ray &ray, double upper) {
    double near = ray.low;
    double far = upper;
    for (int axis = 0; axis < 3; ++axis) {
        double a = (box.lo[axis] - ray.origin[axis]) * ray.inverse[axis];
        double b = (box.hi[axis] - ray.origin[axis]) * ray.inverse[axis];
        near = std::max(near, std::fmin(a, b));
        far = std::min(far, std::fmax(a, b));
        if (near > far) return infinity;
    }
    return near;
}

class Mesh {
    struct Leaf {
        Box box;
        int begin, end;
    };
    static constexpr int leaf_size = 4;
    std::vector<Vec> vertices_;
    std::vector<Triangle> triangles_;
    std::vector<Leaf> leaves_;
    Box scene_box_;

    Box leaf_box(int begin, int end) const {
        Box box;
        for (int id = begin; id < end; ++id) box.include(bounds(face(id)));
        return box;
    }

public:
    Mesh(std::vector<Vec> vertices, std::vector<Triangle> triangles)
        : vertices_(std::move(vertices)), triangles_(std::move(triangles)) {
        for (int i = 0; i < int(triangles_.size()); i += leaf_size) {
            const int end = std::min(i + leaf_size, int(triangles_.size()));
            const Box box = leaf_box(i, end);
            leaves_.push_back({box, i, end});
            scene_box_.include(box);
        }
    }

    Face face(int id) const {
        const auto &idx = triangles_[id];
        return {vertices_[idx[0]], vertices_[idx[1]], vertices_[idx[2]]};
    }

    void refit(const std::vector<Edit> &edits) {
        for (const auto &edit : edits) vertices_[edit.first] = edit.second;
        for (auto &leaf : leaves_) leaf.box = leaf_box(leaf.begin, leaf.end);
    }

    Result query(const Ray &ray, Mode mode) const {
        Result result{};
        double upper = ray.high;
        if (leaves_.empty() || entry(scene_box_, ray, upper) == infinity) return result;
        for (const auto &leaf : leaves_) {
            if (entry(leaf.box, ray, upper) == infinity) continue;
            for (int id = leaf.begin; id < leaf.end; ++id) {
                Hit hit;
                if (!intersect(face(id), ray, id, hit)) continue;
                if (mode == Mode::any) return {hit, 1};
                if (mode == Mode::count) {
                    ++result.count;
                } else if (result.hit.id < 0 || hit.t < result.hit.t) {
                    result.hit = hit;
                    upper = hit.t;
                }
            }
        }
        return result;
    }
};

void expect(std::istream &in, const char *word) {
    std::string value;
    if (!(in >> value) || value != word) throw std::runtime_error(std::string("expected ") + word);
}

int read_count(std::istream &in, int limit, const char *label) {
    std::string token;
    if (!(in >> token) || token.empty() || token.find_first_not_of("0123456789") != std::string::npos)
        throw std::runtime_error(std::string("invalid ") + label);
    int value = 0;
    for (char digit : token) {
        if (value > limit / 10 || (value == limit / 10 && digit - '0' > limit % 10))
            throw std::runtime_error(std::string("invalid ") + label);
        value = 10 * value + digit - '0';
    }
    return value;
}

int read_index(std::istream &in, int count) {
    if (!count) throw std::runtime_error("vertex index in empty mesh");
    return read_count(in, count - 1, "vertex index");
}

double read_number(std::istream &in) {
    std::string token;
    if (!(in >> token)) throw std::runtime_error("expected a finite number");
    char *end = nullptr;
    const double value = std::strtod(token.c_str(), &end);
    if (end != token.c_str() + token.size() || !std::isfinite(value))
        throw std::runtime_error("expected a finite number");
    return value;
}

Vec read_vertex(std::istream &in) {
    return {read_number(in), read_number(in), read_number(in)};
}

Mode read_mode(const std::string &command) {
    if (command == "CLOSEST_HIT") return Mode::closest;
    if (command == "ANY_HIT") return Mode::any;
    if (command == "COUNT_HITS") return Mode::count;
    throw std::runtime_error("unknown command: " + command);
}

void run_scene(const char *path) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("cannot open scene");
    expect(in, "BVHRAY");
    expect(in, "1");
    expect(in, "VERTICES");
    constexpr int max_count = std::numeric_limits<int>::max() / 3;
    const int nv = read_count(in, max_count, "vertex count");
    std::vector<Vec> vertices;
    for (int i = 0; i < nv; ++i) vertices.push_back(read_vertex(in));
    expect(in, "TRIANGLES");
    const int nt = read_count(in, max_count, "triangle count");
    std::vector<Triangle> triangles;
    for (int i = 0; i < nt; ++i)
        triangles.push_back({read_index(in, nv), read_index(in, nv), read_index(in, nv)});
    Mesh mesh(std::move(vertices), std::move(triangles));
    std::cout << std::setprecision(17);
    std::string command;
    while (in >> command) {
        if (command == "REFIT") {
            const int count = read_count(in, max_count, "edit count");
            std::vector<Edit> edits;
            for (int i = 0; i < count; ++i) {
                const int index = read_index(in, nv);
                edits.emplace_back(index, read_vertex(in));
            }
            mesh.refit(edits);
            continue;
        }
        const Mode mode = read_mode(command);
        const Vec o = read_vertex(in), d = read_vertex(in);
        const double lo = read_number(in), hi = read_number(in);
        if ((d[0] == 0 && d[1] == 0 && d[2] == 0) || lo > hi)
            throw std::runtime_error("invalid ray");
        const Result result = mesh.query(Ray(o, d, lo, hi), mode);
        if (mode == Mode::any) std::cout << "ANY " << (result.hit.id >= 0) << '\n';
        if (mode == Mode::count) std::cout << "COUNT " << result.count << '\n';
        if (mode != Mode::closest) continue;
        if (result.hit.id < 0) {
            std::cout << "MISS\n";
        } else {
            const auto &h = result.hit;
            std::cout << "HIT " << h.id << ' ' << h.t << ' ' << h.u << ' ' << h.v << '\n';
        }
    }
}

constexpr int patch_width = 50, patch_height = 100;
constexpr int patch_vertices = (patch_width + 1) * (patch_height + 1);
constexpr int patches = 5, layers = 2;

Vec terrain(int patch, int layer, int x, int y) {
    return {128.0 * patch + x + (y % 4) / 16.0,
            y + 32.0 * (patch % 2) + (x % 4) / 16.0,
            4.0 * layer + ((7 * x + 13 * y + 19 * patch + layer) % 17) / 16.0};
}

void make_terrain(std::vector<Vec> &vertices, std::vector<Triangle> &triangles) {
    vertices.reserve(patches * layers * patch_vertices);
    triangles.reserve(patches * layers * patch_width * patch_height * 2);
    for (int patch = 0; patch < patches; ++patch) {
        for (int layer = 0; layer < layers; ++layer) {
            const int base = int(vertices.size());
            for (int y = 0; y <= patch_height; ++y)
                for (int x = 0; x <= patch_width; ++x)
                    vertices.push_back(terrain(patch, layer, x, y));
            for (int y = 0; y < patch_height; ++y) {
                for (int x = 0; x < patch_width; ++x) {
                    const int a = base + y * (patch_width + 1) + x, b = a + 1;
                    const int c = a + patch_width + 1, d = c + 1;
                    triangles.push_back({a, b, d});
                    triangles.push_back({a, d, c});
                }
            }
        }
    }
}

std::uint32_t random_word(std::uint32_t &state) {
    state ^= state << 13;
    state ^= state >> 17;
    state ^= state << 5;
    return state;
}

std::vector<Edit> reshape(const std::vector<Vec> &original, int phase) {
    std::vector<Edit> edits;
    edits.reserve(1200);
    std::uint32_t state = 0x6bc21ad8 + phase;
    for (int i = 0; i < 1200; ++i) {
        const int id = random_word(state) % original.size();
        Vec p = original[id];
        p[0] += (i % 5 - 2) / 32.0;
        p[1] += (i % 7 - 3) / 32.0;
        p[2] += (i % 15 - 7) / 16.0 * phase;
        edits.emplace_back(id, p);
    }
    return edits;
}

Ray terrain_ray(std::uint32_t &state, int index) {
    const int patch = random_word(state) % patches;
    const double x = random_word(state) % patch_width + 0.293 + 128.0 * patch;
    const double y = random_word(state) % patch_height + 0.631 + 32.0 * (patch % 2);
    const double from = index % 7 ? 9.0 : -2.0;
    const double width = index % 17 ? 0.17 : 0.0;
    const double dx = (int(random_word(state) % 31) - 15) / 320.0;
    const double dy = (int(random_word(state) % 31) - 15) / 320.0;
    return Ray({x + (index % 6 ? 0 : 62.0), y, from},
               {dx * width, dy * width, from > 0 ? -1.0 : 1.0},
               index % 13 ? 0.0 : 5.0, index % 11 ? 12.0 : 6.25);
}

// The benchmark's sampled oracle uses a direct 3-D determinant test
// and visits every face for every sample.
Hit brute(const Mesh &mesh, int count, const Ray &ray) {
    Hit best;
    for (int id = 0; id < count; ++id) {
        const Face f = mesh.face(id);
        const Vec ab = f[1] - f[0], ac = f[2] - f[0], ao = ray.origin - f[0];
        const Vec p = cross(ray.direction, ac);
        const double det = dot(ab, p);
        if (det == 0) continue;
        const double u = dot(ao, p) / det;
        if (u < 0 || u > 1) continue;
        const Vec q = cross(ao, ab);
        const double v = dot(ray.direction, q) / det;
        if (v < 0 || u + v > 1) continue;
        const double t = dot(ac, q) / det;
        if (t >= ray.low && t <= ray.high && (best.id < 0 || t < best.t))
            best = {id, t, u, v};
    }
    return best;
}

bool agrees(const Result &fast, const Hit &slow, Mode mode) {
    if (mode == Mode::any) return (fast.hit.id >= 0) == (slow.id >= 0);
    if (fast.hit.id != slow.id) return false;
    if (slow.id < 0) return true;
    return std::abs(fast.hit.t - slow.t) <= 1e-10 &&
           std::abs(fast.hit.u - slow.u) <= 1e-10 &&
           std::abs(fast.hit.v - slow.v) <= 1e-10;
}

std::pair<int, int> seam_test() {
    const std::vector<Vec> corners{{-1,-1,-1}, {1,-1,-1}, {1,1,-1}, {-1,1,-1},
                                   {-1,-1,1}, {1,-1,1}, {1,1,1}, {-1,1,1}};
    const std::vector<Triangle> triangles{{0,2,1}, {0,3,2}, {4,5,6}, {4,6,7},
                                         {0,1,5}, {0,5,4}, {1,2,6}, {1,6,5},
                                         {2,3,7}, {2,7,6}, {3,0,4}, {3,4,7}};
    int checked = 0, missed = 0;
    for (int variant = 0; variant < 12; ++variant) {
        const Vec center = variant % 2 ? Vec{100000, -100000, 100000} : Vec{0, 0, 0};
        std::vector<Vec> points;
        for (const Vec p : corners) {
            points.push_back(center + Vec{2 * p[0] + p[1] / 128 + p[2] / 64,
                                          p[0] / 32 + p[1] / 64 + p[2] / 128,
                                          p[1] / 32 + p[2] / 256 + variant * p[0] / 32});
        }
        Mesh cube(points, triangles);
        const auto check = [&](Vec target) {
            const Vec d = center - target;
            const Ray ray(target - d * 3, d, 3, 3);
            ++checked;
            if (cube.query(ray, Mode::closest).hit.id == -1) ++missed;
        };
        for (Vec point : points) check(point);
        for (const Triangle &tri : triangles)
            for (int i = 0; i < 3; ++i) {
                const Vec a = points[tri[i]], b = points[tri[(i + 1) % 3]];
                for (int j = 1; j < 8; ++j) check(a + (b - a) * (j / 8.0));
            }
    }
    return {checked, missed};
}

long long peak_rss() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("cannot read peak RSS");
#if defined(__APPLE__)
    return usage.ru_maxrss;
#else
    return static_cast<long long>(usage.ru_maxrss) * 1024;
#endif
}

int bench() {
    const auto start = std::chrono::steady_clock::now();
    std::vector<Vec> vertices;
    std::vector<Triangle> triangles;
    make_terrain(vertices, triangles);
    const int triangle_count = int(triangles.size());
    Mesh mesh(vertices, std::move(triangles));
    constexpr int rays_per_phase = 37500;
    constexpr int phases = 4;
    int closest_hits = 0, occluded = 0, samples = 0, mismatches = 0;
    std::uint64_t checksum = 14695981039346656037ull;
    std::uint32_t state = 0xc4c79a7f;
    for (int phase = 0; phase < phases; ++phase) {
        if (phase) mesh.refit(reshape(vertices, phase));
        for (int i = 0; i < rays_per_phase; ++i) {
            const auto ray = terrain_ray(state, i);
            const auto mode = i % 2 ? Mode::any : Mode::closest;
            const Result result = mesh.query(ray, mode);
            if (result.hit.id >= 0) {
                if (mode == Mode::closest) ++closest_hits;
                else ++occluded;
            }
            checksum ^= mode == Mode::any ? std::uint64_t(result.hit.id >= 0)
                                          : std::uint64_t(result.hit.id + 1);
            checksum *= 1099511628211ull;
            if (i % 1597 == 0 || i % 1597 == 1) {
                ++samples;
                if (!agrees(result, brute(mesh, triangle_count, ray), mode)) ++mismatches;
            }
        }
    }
    const auto seams = seam_test();
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    std::cout << std::setprecision(9) << "{\"triangles\":" << triangle_count
              << ",\"refits\":" << phases - 1 << ",\"rays\":" << phases * rays_per_phase
              << ",\"closest_hits\":" << closest_hits << ",\"occluded\":" << occluded
              << ",\"samples\":" << samples << ",\"mismatches\":" << mismatches
              << ",\"seam_rays\":" << seams.first << ",\"seam_misses\":" << seams.second
              << ",\"checksum\":\"" << std::hex << checksum << std::dec
              << "\",\"seconds\":" << seconds << ",\"peak_rss_bytes\":" << peak_rss() << "}\n";
    return mismatches || seams.second ? 1 : 0;
}

}  // namespace

int main(int argc, char **argv) {
    std::ios::sync_with_stdio(false);
    try {
        if (argc == 3 && std::string(argv[1]) == "run") {
            run_scene(argv[2]);
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "bench") return bench();
        throw std::runtime_error("usage: bvhray run <scene.txt> | bvhray bench");
    } catch (const std::exception &error) {
        std::cerr << "bvhray: " << error.what() << '\n';
        return 2;
    }
}
