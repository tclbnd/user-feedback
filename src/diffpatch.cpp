#include <algorithm>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

// Starter implementation: naive line-by-line index comparison without shortest
// edit script, unified diff hunks, offset patch validation, or diff3 merge.

namespace {

static bool read_lines(const std::string& path, std::vector<std::string>& lines) {
    std::ifstream in(path, std::ios::binary);
    if (!in) return false;
    lines.clear();
    std::string s;
    while (std::getline(in, s)) lines.push_back(s);
    return true;
}

static int fail_err(const char* code) {
    std::cout << "{\"error\":\"" << code << "\"}\n";
    return 1;
}

static int cmd_diff(const std::string& fa, const std::string& fb, const std::string& fp) {
    std::vector<std::string> a, b;
    if (!read_lines(fa, a) || !read_lines(fb, b)) return fail_err("INVALID");
    std::ofstream out(fp);
    if (!out) return fail_err("INVALID");
    size_t n = std::max(a.size(), b.size());
    int ins = 0, del = 0;
    for (size_t i = 0; i < n; ++i) {
        if (i >= a.size()) ins++;
        else if (i >= b.size()) del++;
        else if (a[i] != b[i]) { ins++; del++; }
    }
    std::cout << "{\"op\":\"diff\",\"lines_a\":" << a.size()
              << ",\"lines_b\":" << b.size()
              << ",\"edit_distance\":" << (ins + del)
              << ",\"insertions\":" << ins
              << ",\"deletions\":" << del
              << ",\"hunks\":0}\n";
    return 0;
}

static int cmd_apply(const std::string& fa, const std::string& fp, const std::string& fout) {
    std::vector<std::string> a, p;
    if (!read_lines(fa, a) || !read_lines(fp, p)) return fail_err("INVALID");
    std::ofstream out(fout);
    for (const auto& s : a) out << s << "\n";
    std::cout << "{\"op\":\"apply\",\"ok\":true,\"hunks_applied\":0,\"max_offset\":0,\"out_lines\":" << a.size() << "}\n";
    return 0;
}

static int cmd_merge3(const std::string& fb, const std::string& fo,
                      const std::string& ft, const std::string& fout) {
    std::vector<std::string> b, o, t;
    if (!read_lines(fb, b) || !read_lines(fo, o) || !read_lines(ft, t)) return fail_err("INVALID");
    std::ofstream out(fout);
    for (const auto& s : o) out << s << "\n";
    std::cout << "{\"op\":\"merge3\",\"clean\":true,\"conflicts\":0,\"convergent_merges\":0,\"out_lines\":" << o.size() << "}\n";
    return 0;
}

static int cmd_bench() {
    std::cout << "{\"ok\":false,\"base_lines\":0,\"seconds\":0.0}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "diff" && argc == 5) return cmd_diff(argv[2], argv[3], argv[4]);
    if (cmd == "apply" && argc == 5) return cmd_apply(argv[2], argv[3], argv[4]);
    if (cmd == "merge3" && argc == 6) return cmd_merge3(argv[2], argv[3], argv[4], argv[5]);
    if (cmd == "bench" && argc == 2) return cmd_bench();
    return 2;
}
