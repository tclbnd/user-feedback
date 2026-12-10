#include <algorithm>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

// Starter implementation: naive bounding-box approximation with floating-point
// arithmetic. Fails on concave polygons, holes, collinear edges, exact rational
// intersections, and large batch benchmarks.

namespace {

struct IPt {
    int64_t x = 0;
    int64_t y = 0;
};

struct Polygon {
    std::vector<std::vector<IPt>> rings;
};

static int fail_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

static bool bbox_of(const Polygon& p, int64_t& x0, int64_t& y0, int64_t& x1, int64_t& y1) {
    bool any = false;
    for (const auto& ring : p.rings) {
        for (const auto& pt : ring) {
            if (!any) {
                any = true;
                x0 = x1 = pt.x;
                y0 = y1 = pt.y;
            } else {
                x0 = std::min(x0, pt.x);
                x1 = std::max(x1, pt.x);
                y0 = std::min(y0, pt.y);
                y1 = std::max(y1, pt.y);
            }
        }
    }
    return any;
}

static int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return fail_invalid();
    Polygon polyA, polyB;
    bool hasA = false, hasB = false, hasLast = false;
    int64_t lx0 = 0, ly0 = 0, lx1 = 0, ly1 = 0;
    bool lvalid = false;

    std::string line;
    std::vector<std::vector<std::string>> lines;
    while (std::getline(in, line)) {
        size_t hp = line.find('#');
        if (hp != std::string::npos) line.resize(hp);
        std::istringstream iss(line);
        std::vector<std::string> toks;
        std::string tok;
        while (iss >> tok) toks.push_back(tok);
        if (!toks.empty()) lines.push_back(std::move(toks));
    }
    if (lines.empty()) return fail_invalid();

    size_t pos = 0;
    while (pos < lines.size()) {
        const auto& t = lines[pos++];
        if (t[0] == "POLY" && t.size() == 3) {
            int nr = std::stoi(t[2]);
            Polygon p;
            for (int r = 0; r < nr; ++r) {
                if (pos >= lines.size()) return fail_invalid();
                int k = std::stoi(lines[pos++][1]);
                std::vector<IPt> ring;
                for (int i = 0; i < k; ++i) {
                    if (pos >= lines.size()) return fail_invalid();
                    ring.push_back({std::stoll(lines[pos][0]), std::stoll(lines[pos][1])});
                    ++pos;
                }
                p.rings.push_back(std::move(ring));
            }
            if (t[1] == "A") { polyA = std::move(p); hasA = true; }
            else if (t[1] == "B") { polyB = std::move(p); hasB = true; }
            else return fail_invalid();
        } else if (t[0] == "OP" && t.size() == 2 && hasA && hasB) {
            int64_t ax0, ay0, ax1, ay1, bx0, by0, bx1, by1;
            bool va = bbox_of(polyA, ax0, ay0, ax1, ay1);
            bool vb = bbox_of(polyB, bx0, by0, bx1, by1);
            int64_t area = 0;
            lvalid = false;
            if (t[1] == "INTERSECT" && va && vb) {
                lx0 = std::max(ax0, bx0);
                ly0 = std::max(ay0, by0);
                lx1 = std::min(ax1, bx1);
                ly1 = std::min(ay1, by1);
                if (lx0 < lx1 && ly0 < ly1) {
                    area = (lx1 - lx0) * (ly1 - ly0);
                    lvalid = true;
                }
            } else if (t[1] == "UNION" && va && vb) {
                lx0 = std::min(ax0, bx0);
                ly0 = std::min(ay0, by0);
                lx1 = std::max(ax1, bx1);
                ly1 = std::max(ay1, by1);
                area = (lx1 - lx0) * (ly1 - ly0);
                lvalid = true;
            }
            hasLast = true;
            std::cout << "{\"op\":\"" << t[1] << "\",\"area_num\":\"" << area
                      << "\",\"area_den\":\"1\",\"outer_rings\":" << (lvalid ? 1 : 0)
                      << ",\"hole_rings\":0,\"total_vertices\":" << (lvalid ? 4 : 0)
                      << ",\"bbox\":";
            if (!lvalid) std::cout << "null";
            else std::cout << "[\"" << lx0 << "\",\"1\",\"" << ly0 << "\",\"1\",\""
                           << lx1 << "\",\"1\",\"" << ly1 << "\",\"1\"]";
            std::cout << "}\n";
        } else if (t[0] == "QUERY" && t.size() == 3 && hasLast) {
            int64_t qx = std::stoll(t[1]), qy = std::stoll(t[2]);
            std::string p = "OUTSIDE";
            if (lvalid && qx > lx0 && qx < lx1 && qy > ly0 && qy < ly1) p = "INSIDE";
            else if (lvalid && qx >= lx0 && qx <= lx1 && qy >= ly0 && qy <= ly1) p = "BOUNDARY";
            std::cout << "{\"op\":\"query\",\"x\":" << qx << ",\"y\":" << qy
                      << ",\"pos\":\"" << p << "\"}\n";
        } else {
            return fail_invalid();
        }
    }
    return 0;
}

static int run_bench() {
    std::cout << "{\"ok\":false,\"pairs\":0,\"ops\":0,\"seconds\":0.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "run" && argc == 3) return run_script(argv[2]);
    if (cmd == "bench" && argc == 2) return run_bench();
    return 2;
}
