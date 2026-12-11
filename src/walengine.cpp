#include <iostream>
#include <string>

int main(int argc, char** argv) {
    if (argc >= 2 && std::string(argv[1]) == "bench") {
        std::cout << "{\"ok\":false,\"ops\":0,\"recovery_ok\":false,\"no_resurrection\":false,\"seconds\":0.0}\n";
        return 1;
    }
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
}
