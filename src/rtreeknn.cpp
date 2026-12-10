#include <algorithm>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

// Starter implementation: flat linear array scan without spatial indexing.
// O(N) per RANGE/KNN query and fails scalability/pruning benchmarks.

struct Item {
    int64_t id;
    int64_t x1, y1, x2, y2;
};

static int fail_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

static uint64_t rect_dist2(int64_t qx, int64_t qy, const Item& b) {
    uint64_t dx = (qx < b.x1) ? static_cast<uint64_t>(b.x1 - qx) : ((qx > b.x2) ? static_cast<uint64_t>(qx - b.x2) : 0ULL);
    uint64_t dy = (qy < b.y1) ? static_cast<uint64_t>(b.y1 - qy) : ((qy > b.y2) ? static_cast<uint64_t>(qy - b.y2) : 0ULL);
    return dx * dx + dy * dy;
}

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "run" && argc == 3) {
        std::ifstream in(argv[2]);
        if (!in) return fail_invalid();
        std::vector<Item> items;
        std::string raw;
        bool any = false;
        while (std::getline(in, raw)) {
            size_t hp = raw.find('#');
            if (hp != std::string::npos) raw.resize(hp);
            std::istringstream iss(raw);
            std::vector<std::string> t;
            std::string tok;
            while (iss >> tok) t.push_back(tok);
            if (t.empty()) continue;
            any = true;
            if (t[0] == "INSERT" && t.size() == 6) {
                Item it{std::stoll(t[1]), std::stoll(t[2]), std::stoll(t[3]), std::stoll(t[4]), std::stoll(t[5])};
                if (it.id < 0 || it.x1 > it.x2 || it.y1 > it.y2) return fail_invalid();
                items.push_back(it);
            } else if (t[0] == "DELETE" && t.size() == 2) {
                int64_t id = std::stoll(t[1]);
                bool found = false;
                for (size_t i = 0; i < items.size(); ++i) {
                    if (items[i].id == id) { items.erase(items.begin() + static_cast<std::ptrdiff_t>(i)); found = true; break; }
                }
                std::cout << "{\"op\":\"delete\",\"id\":" << id << ",\"found\":" << (found ? "true" : "false") << "}\n";
            } else if (t[0] == "UPDATE" && t.size() == 6) {
                int64_t id = std::stoll(t[1]);
                bool found = false;
                for (auto& x : items) {
                    if (x.id == id) { x.x1 = std::stoll(t[2]); x.y1 = std::stoll(t[3]); x.x2 = std::stoll(t[4]); x.y2 = std::stoll(t[5]); found = true; break; }
                }
                std::cout << "{\"op\":\"update\",\"id\":" << id << ",\"found\":" << (found ? "true" : "false") << "}\n";
            } else if (t[0] == "RANGE" && t.size() == 5) {
                int64_t x1 = std::stoll(t[1]), y1 = std::stoll(t[2]), x2 = std::stoll(t[3]), y2 = std::stoll(t[4]);
                std::vector<int64_t> ids;
                for (const auto& b : items) {
                    if (b.x1 <= x2 && b.x2 >= x1 && b.y1 <= y2 && b.y2 >= y1) ids.push_back(b.id);
                }
                std::sort(ids.begin(), ids.end());
                std::cout << "{\"op\":\"range\",\"count\":" << ids.size() << ",\"ids\":[";
                for (size_t i = 0; i < ids.size(); ++i) std::cout << (i ? "," : "") << ids[i];
                std::cout << "],\"nodes_visited\":" << items.size() << "}\n";
            } else if (t[0] == "KNN" && t.size() == 4) {
                int64_t qx = std::stoll(t[1]), qy = std::stoll(t[2]);
                size_t k = static_cast<size_t>(std::stoll(t[3]));
                std::vector<std::pair<uint64_t, int64_t>> res;
                for (const auto& b : items) res.emplace_back(rect_dist2(qx, qy, b), b.id);
                std::sort(res.begin(), res.end());
                if (res.size() > k) res.resize(k);
                std::cout << "{\"op\":\"knn\",\"count\":" << res.size() << ",\"items\":[";
                for (size_t i = 0; i < res.size(); ++i) std::cout << (i ? "," : "") << "[" << res[i].second << "," << res[i].first << "]";
                std::cout << "],\"nodes_visited\":" << items.size() << "}\n";
            } else if (t[0] == "STATS" && t.size() == 1) {
                std::cout << "{\"op\":\"stats\",\"size\":" << items.size() << ",\"height\":0,\"nodes\":0}\n";
            } else {
                return fail_invalid();
            }
        }
        return any ? 0 : fail_invalid();
    }
    if (cmd == "bench" && argc == 2) {
        std::cout << "{\"ok\":false,\"seconds\":0.0}\n";
        return 1;
    }
    return 2;
}
