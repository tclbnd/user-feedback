#include <iostream>
#include <string>

// Starter implementation: unimplemented DEFLATE compressor and streaming decoder stub.

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "bench" && argc == 2) {
        std::cout << "{\"ok\":false,\"raw_bytes\":0,\"ratio\":0.0,\"seconds\":0.0}\n";
        return 1;
    }
    if (cmd == "compress" || cmd == "decompress") {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    return 2;
}
