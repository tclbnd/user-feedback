#include <iostream>
#include <string>

int main(int argc, char** argv) {
    if (argc >= 2) {
        std::string c = argv[1];
        if (c == "encode" || c == "decode" || c == "bench") {
            std::cout << "{\"ok\":false,\"error\":\"NOT_IMPLEMENTED\"}\n";
            return 1;
        }
    }
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
}
