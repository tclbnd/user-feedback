#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

// Starter implementation: syntax-only parser stub without abstract interpretation,
// loop checking, register bounds/tnum refinement, stack byte tracking, or packet bounds.

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "check" && argc == 3) {
        std::ifstream in(argv[2]);
        if (!in) {
            std::cout << "{\"error\":\"INVALID\"}\n";
            return 1;
        }
        size_t n = 0;
        std::string line;
        while (std::getline(in, line)) {
            size_t hp = line.find('#');
            if (hp != std::string::npos) line.resize(hp);
            std::istringstream iss(line);
            std::string op;
            if (iss >> op) n++;
        }
        if (n == 0) {
            std::cout << "{\"error\":\"INVALID\"}\n";
            return 1;
        }
        // Naively accepts everything without safety verification!
        std::cout << "{\"ok\":true,\"insns\":" << n
                  << ",\"states_visited\":1,\"states_pruned\":0,\"max_pkt_range\":0}\n";
        return 0;
    }
    if (cmd == "bench" && argc == 2) {
        std::cout << "{\"ok\":false,\"programs\":0,\"accepted\":0,\"rejected\":0,\"seconds\":0.0}\n";
        return 1;
    }
    return 2;
}
