#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

// Starter implementation: uncompressed raw stub without Gorilla bit-packing,
// CRC32 corruption isolation, block-level timestamp pruning, or rollup.

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "bench" && argc == 2) {
        std::cout << "{\"ok\":false,\"points\":0,\"compression_ratio\":0.0,\"seconds\":0.0}\n";
        return 1;
    }
    if (cmd == "encode" || cmd == "query" || cmd == "rollup" || cmd == "inspect") {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    return 2;
}
