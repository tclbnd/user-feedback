#include <cstdint>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

// Starter implementation: naive fixed-header counter without incremental chunk
// state machine, HPACK decoding, continuation guards, or flow-control checks.

namespace {

static int fail_err(const char* code) {
    std::cout << "{\"error\":\"" << code << "\"}\n";
    return 1;
}

static int cmd_encode(const std::string& script_path, const std::string& out_path) {
    std::ifstream in(script_path);
    if (!in) return fail_err("INVALID");
    std::ofstream out(out_path, std::ios::binary);
    if (!out) return fail_err("INVALID");
    const char* pre = "PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n";
    out.write(pre, 24);
    std::cout << "{\"op\":\"encode\",\"frames\":0,\"bytes\":24}\n";
    return 0;
}

static int cmd_parse(const std::string& bin_path, const std::string& /*chunk_spec*/) {
    std::ifstream in(bin_path, std::ios::binary);
    if (!in) return fail_err("INVALID");
    std::cout << "{\"op\":\"parse\",\"ok\":true,\"frames\":0,\"streams\":0,"
                 "\"headers_decoded\":0,\"data_bytes\":0,\"dyn_table_size\":0,"
                 "\"conn_window\":65535,\"stream_hash\":\"0000000000000000\"}\n";
    return 0;
}

static int cmd_bench() {
    std::cout << "{\"ok\":false,\"frames\":0,\"seconds\":0.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "encode" && argc == 4) return cmd_encode(argv[2], argv[3]);
    if (cmd == "parse" && argc == 4) return cmd_parse(argv[2], argv[3]);
    if (cmd == "bench" && argc == 2) return cmd_bench();
    return 2;
}
