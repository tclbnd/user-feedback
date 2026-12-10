#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

// Starter implementation: uncompressed raw text dump without CRC32, binary
// encoding, malformed-stream guards, or ZoneMap predicate pushdown.

namespace {

static int fail_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

static int cmd_encode(const std::string& tsv_path, const std::string& out_path) {
    std::ifstream in(tsv_path, std::ios::binary);
    if (!in) return fail_invalid();
    std::string data((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    std::ofstream out(out_path, std::ios::binary);
    if (!out) return fail_invalid();
    out.write(data.data(), static_cast<std::streamsize>(data.size()));
    std::cout << "{\"op\":\"encode\",\"rows\":0,\"cols\":0,\"row_groups\":1,"
                 "\"raw_bytes\":" << data.size() << ",\"compressed_bytes\":" << data.size()
              << ",\"compression_ratio\":1.0}\n";
    return 0;
}

static int cmd_decode(const std::string& bin_path) {
    std::ifstream in(bin_path, std::ios::binary);
    if (!in) return fail_invalid();
    std::cout << "{\"op\":\"decode\",\"valid\":true,\"rows\":0,\"cols\":0,"
                 "\"row_groups\":0,\"null_cells\":0,\"row_hash\":\"0000000000000000\"}\n";
    return 0;
}

static int cmd_query(const std::string& bin_path, const std::string& q_path) {
    std::ifstream in1(bin_path), in2(q_path);
    if (!in1 || !in2) return fail_invalid();
    std::cout << "{\"op\":\"query\",\"groups_total\":1,\"groups_scanned\":1,"
                 "\"groups_skipped\":0,\"matched_rows\":0,\"result\":0}\n";
    return 0;
}

static int cmd_bench() {
    std::cout << "{\"ok\":false,\"rows\":0,\"seconds\":0.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "encode" && argc == 4) return cmd_encode(argv[2], argv[3]);
    if (cmd == "decode" && argc == 3) return cmd_decode(argv[2]);
    if (cmd == "query" && argc == 4) return cmd_query(argv[2], argv[3]);
    if (cmd == "bench" && argc == 2) return cmd_bench();
    return 2;
}
