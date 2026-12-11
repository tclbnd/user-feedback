#include <algorithm>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

// Naive greedy prototype: fails on augmenting paths and odd cycles, produces no optimality certificate.
int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") {
        std::cout << "{\"ok\":false,\"graphs\":0,\"total_vertices\":0,\"all_certified\":false,\"seconds\":0.0}\n";
        return 1;
    }
    if (argc == 3 && std::string(argv[1]) == "solve") {
        std::ifstream ifs(argv[2]);
        if (!ifs) {
            std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
            return 1;
        }
        int n = 0, m = 0;
        std::string line, kw;
        bool got_hdr = false;
        std::vector<std::pair<int, int>> edges;
        while (std::getline(ifs, line)) {
            auto p = line.find('#');
            if (p != std::string::npos) line.resize(p);
            std::istringstream iss(line);
            if (!(iss >> kw)) continue;
            if (!got_hdr && kw == "GRAPH" && (iss >> n >> m)) {
                got_hdr = true;
            } else if (got_hdr && kw == "E") {
                int u, v;
                if (iss >> u >> v) edges.emplace_back(u, v);
            }
        }
        if (!got_hdr || n <= 0) {
            std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
            return 1;
        }
        std::vector<bool> used(static_cast<size_t>(n), false);
        std::vector<std::pair<int, int>> match;
        for (auto [u, v] : edges) {
            if (u >= 0 && u < n && v >= 0 && v < n && u != v && !used[static_cast<size_t>(u)] && !used[static_cast<size_t>(v)]) {
                used[static_cast<size_t>(u)] = used[static_cast<size_t>(v)] = true;
                match.emplace_back(std::min(u, v), std::max(u, v));
            }
        }
        std::sort(match.begin(), match.end());
        std::cout << "{\"ok\":true,\"n\":" << n << ",\"matching_size\":" << match.size()
                  << ",\"edges\":[";
        for (size_t i = 0; i < match.size(); ++i) {
            if (i) std::cout << ",";
            std::cout << "[" << match[i].first << "," << match[i].second << "]";
        }
        std::cout << "],\"barrier\":[],\"odd_components\":0,\"certified\":false}\n";
        return 0;
    }
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
}
