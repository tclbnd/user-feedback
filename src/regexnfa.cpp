#include <iostream>
#include <regex>
#include <string>

// Starter implementation: broken stub that fails ReDoS and script protocol.

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "bench" && argc == 2) {
        std::cout << "{\"ok\":false,\"redos_cases\":0,\"seconds\":0.0}\n";
        return 1;
    }
    if (cmd == "run" && argc == 3) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    return 2;
}
