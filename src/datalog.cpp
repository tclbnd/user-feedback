#include "dl_common.hpp"
#include "dl_parse.hpp"
#include "dl_engine.hpp"
#include "dl_bench.hpp"

#include <iostream>
#include <string>

int main(int argc, char** argv) {
    if (argc >= 2 && std::string(argv[1]) == "bench") {
        return dl::runBench();
    }
    if (argc >= 2 && std::string(argv[1]) == "eval") {
        if (argc < 3) {
            std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
            return 1;
        }
        return dl::runEval(argv[2]);
    }
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
}
