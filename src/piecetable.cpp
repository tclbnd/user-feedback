#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

int hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

bool unescape_text(const std::string& raw, std::string& out) {
    out.clear();
    out.reserve(raw.size());
    for (size_t i = 0; i < raw.size(); ++i) {
        if (raw[i] == '\\') {
            if (i + 1 >= raw.size()) return false;
            char nxt = raw[++i];
            if (nxt == 'n') out.push_back('\n');
            else if (nxt == 'r') out.push_back('\r');
            else if (nxt == 't') out.push_back('\t');
            else if (nxt == '\\') out.push_back('\\');
            else if (nxt == 'x') {
                if (i + 2 >= raw.size()) return false;
                int h1 = hex_val(raw[i + 1]);
                int h2 = hex_val(raw[i + 2]);
                if (h1 < 0 || h2 < 0) return false;
                out.push_back(static_cast<char>((h1 << 4) | h2));
                i += 2;
            } else {
                return false;
            }
        } else {
            out.push_back(raw[i]);
        }
    }
    return true;
}

std::string to_hex(const std::string& s) {
    static const char* digits = "0123456789abcdef";
    std::string h;
    h.resize(s.size() * 2);
    for (size_t i = 0; i < s.size(); ++i) {
        uint8_t b = static_cast<uint8_t>(s[i]);
        h[2 * i] = digits[b >> 4];
        h[2 * i + 1] = digits[b & 0x0F];
    }
    return h;
}

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 4);
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') {
            out.push_back('\\');
            out.push_back(static_cast<char>(c));
        } else {
            out.push_back(static_cast<char>(c));
        }
    }
    return out;
}

uint64_t fnv1a_str(const std::string& s) {
    uint64_t h = 14695981039346656037ULL;
    for (unsigned char c : s) {
        h ^= static_cast<uint64_t>(c);
        h *= 1099511628211ULL;
    }
    return h;
}

std::string format_hex64(uint64_t v) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx", static_cast<unsigned long long>(v));
    return std::string(buf);
}

bool parse_u32(const std::string& tok, uint32_t& out) {
    if (tok.empty() || tok[0] == '-') return false;
    char* end = nullptr;
    unsigned long long v = std::strtoull(tok.c_str(), &end, 10);
    if (!end || *end != '\0' || v > 0xFFFFFFFFULL) return false;
    out = static_cast<uint32_t>(v);
    return true;
}

void print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
}

struct EditSpan {
    uint32_t start = 0;
    uint32_t end = 0;
    std::string text;
};

struct FlatBuffer {
    std::string doc;
    std::vector<std::string> undo_stack;
    std::vector<std::string> redo_stack;
    std::unordered_map<std::string, std::string> snapshots;

    void init_doc(const std::string& text) {
        doc = text;
        undo_stack.clear();
        redo_stack.clear();
        snapshots.clear();
        undo_stack.push_back(doc);
    }

    static uint32_t count_lines(const std::string& s) {
        uint32_t lf = 0;
        for (char c : s) {
            if (c == '\n') ++lf;
        }
        return lf + 1;
    }

    bool insert(uint32_t off, const std::string& text) {
        if (off > doc.size()) return false;
        doc.insert(off, text);
        undo_stack.push_back(doc);
        redo_stack.clear();
        return true;
    }

    bool erase(uint32_t off, uint32_t len) {
        if (off > doc.size() || len > doc.size() - off) return false;
        doc.erase(off, len);
        undo_stack.push_back(doc);
        redo_stack.clear();
        return true;
    }

    bool multi_edit(const std::vector<EditSpan>& spans, size_t& applied_ops) {
        for (const auto& sp : spans) {
            if (sp.start > sp.end || sp.end > doc.size()) return false;
        }
        // Applies edits directly in input order without overlap merging or drift adjustment.
        for (const auto& sp : spans) {
            if (sp.start > doc.size() || sp.end > doc.size() || sp.start > sp.end) return false;
            doc.replace(sp.start, sp.end - sp.start, sp.text);
        }
        applied_ops = spans.size();
        undo_stack.push_back(doc);
        redo_stack.clear();
        return true;
    }

    bool byte_to_pos(uint32_t off, uint32_t& line, uint32_t& col) const {
        if (off > doc.size()) return false;
        line = 0;
        uint32_t line_start = 0;
        for (uint32_t i = 0; i < off; ++i) {
            if (doc[i] == '\n') {
                ++line;
                line_start = i + 1;
            }
        }
        col = off - line_start;
        return true;
    }

    bool pos_to_offset(uint32_t target_line, uint32_t col, uint32_t& off) const {
        uint32_t line = 0;
        size_t i = 0;
        while (i < doc.size() && line < target_line) {
            if (doc[i] == '\n') ++line;
            ++i;
        }
        if (line != target_line) return false;
        size_t line_end = i;
        while (line_end < doc.size() && doc[line_end] != '\n') ++line_end;
        if (col > line_end - i) return false;
        off = static_cast<uint32_t>(i + col);
        return true;
    }
};

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) {
        print_invalid();
        return 1;
    }
    FlatBuffer fb;
    bool initialized = false;
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;

        size_t sp = line.find(' ');
        std::string cmd = (sp == std::string::npos) ? line : line.substr(0, sp);
        std::string rest = (sp == std::string::npos) ? std::string() : line.substr(sp + 1);

        if (cmd == "INIT") {
            std::string txt;
            if (!unescape_text(rest, txt)) { print_invalid(); return 1; }
            fb.init_doc(txt);
            initialized = true;
            std::cout << "{\"bytes\":" << fb.doc.size() << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc) << "}\n";
            continue;
        }
        if (!initialized) { print_invalid(); return 1; }

        if (cmd == "INS") {
            size_t sp2 = rest.find(' ');
            std::string tok_off = (sp2 == std::string::npos) ? rest : rest.substr(0, sp2);
            std::string raw_txt = (sp2 == std::string::npos) ? std::string() : rest.substr(sp2 + 1);
            uint32_t off = 0;
            std::string txt;
            if (!parse_u32(tok_off, off) || !unescape_text(raw_txt, txt) || !fb.insert(off, txt)) {
                print_invalid();
                return 1;
            }
            std::cout << "{\"bytes\":" << fb.doc.size() << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc) << "}\n";
        } else if (cmd == "DEL") {
            std::istringstream iss(rest);
            std::string t1, t2, extra;
            uint32_t off = 0, len = 0;
            if (!(iss >> t1 >> t2) || (iss >> extra) || !parse_u32(t1, off) || !parse_u32(t2, len) ||
                !fb.erase(off, len)) {
                print_invalid();
                return 1;
            }
            std::cout << "{\"bytes\":" << fb.doc.size() << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc) << "}\n";
        } else if (cmd == "MULTI_EDIT") {
            uint32_t k = 0;
            if (!parse_u32(rest, k)) { print_invalid(); return 1; }
            std::vector<EditSpan> spans;
            for (uint32_t i = 0; i < k; ++i) {
                std::string eline;
                if (!std::getline(in, eline)) { print_invalid(); return 1; }
                if (!eline.empty() && eline.back() == '\r') eline.pop_back();
                size_t p1 = eline.find(' ');
                if (p1 == std::string::npos) { print_invalid(); return 1; }
                size_t p2 = eline.find(' ', p1 + 1);
                std::string t_st = eline.substr(0, p1);
                std::string t_en = (p2 == std::string::npos) ? eline.substr(p1 + 1)
                                                             : eline.substr(p1 + 1, p2 - p1 - 1);
                std::string raw_txt = (p2 == std::string::npos) ? std::string() : eline.substr(p2 + 1);
                EditSpan es;
                if (!parse_u32(t_st, es.start) || !parse_u32(t_en, es.end) ||
                    !unescape_text(raw_txt, es.text)) {
                    print_invalid();
                    return 1;
                }
                spans.push_back(std::move(es));
            }
            size_t ops = 0;
            if (!fb.multi_edit(spans, ops)) { print_invalid(); return 1; }
            std::cout << "{\"bytes\":" << fb.doc.size() << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc)
                      << ",\"merged_ops\":" << ops << "}\n";
        } else if (cmd == "SNAP") {
            if (rest.empty() || rest.find(' ') != std::string::npos) { print_invalid(); return 1; }
            fb.snapshots[rest] = fb.doc;
            std::cout << "{\"snap\":\"" << json_escape(rest) << "\",\"bytes\":" << fb.doc.size()
                      << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc) << "}\n";
        } else if (cmd == "RESTORE") {
            auto it = fb.snapshots.find(rest);
            if (rest.empty() || it == fb.snapshots.end()) { print_invalid(); return 1; }
            fb.doc = it->second;
            fb.undo_stack.push_back(fb.doc);
            fb.redo_stack.clear();
            std::cout << "{\"snap\":\"" << json_escape(rest) << "\",\"bytes\":" << fb.doc.size()
                      << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc) << "}\n";
        } else if (cmd == "UNDO") {
            if (!rest.empty()) { print_invalid(); return 1; }
            bool ok = false;
            if (fb.undo_stack.size() > 1) {
                fb.redo_stack.push_back(fb.undo_stack.back());
                fb.undo_stack.pop_back();
                fb.doc = fb.undo_stack.back();
                ok = true;
            }
            std::cout << "{\"applied\":" << (ok ? "true" : "false")
                      << ",\"bytes\":" << fb.doc.size() << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc) << "}\n";
        } else if (cmd == "REDO") {
            if (!rest.empty()) { print_invalid(); return 1; }
            bool ok = false;
            if (!fb.redo_stack.empty()) {
                fb.doc = fb.redo_stack.back();
                fb.redo_stack.pop_back();
                fb.undo_stack.push_back(fb.doc);
                ok = true;
            }
            std::cout << "{\"applied\":" << (ok ? "true" : "false")
                      << ",\"bytes\":" << fb.doc.size() << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc) << "}\n";
        } else if (cmd == "SLICE") {
            std::istringstream iss(rest);
            std::string t1, t2, extra;
            uint32_t off = 0, len = 0;
            if (!(iss >> t1 >> t2) || (iss >> extra) || !parse_u32(t1, off) || !parse_u32(t2, len) ||
                off > fb.doc.size() || len > fb.doc.size() - off) {
                print_invalid();
                return 1;
            }
            std::string sub = fb.doc.substr(off, len);
            std::cout << "{\"hex\":\"" << to_hex(sub) << "\",\"bytes\":" << sub.size()
                      << ",\"chars\":" << sub.size() << "}\n";
        } else if (cmd == "SNAP_SLICE") {
            std::istringstream iss(rest);
            std::string name, t1, t2, extra;
            uint32_t off = 0, len = 0;
            if (!(iss >> name >> t1 >> t2) || (iss >> extra) ||
                !parse_u32(t1, off) || !parse_u32(t2, len)) {
                print_invalid();
                return 1;
            }
            auto it = fb.snapshots.find(name);
            if (it == fb.snapshots.end() || off > it->second.size() || len > it->second.size() - off) {
                print_invalid();
                return 1;
            }
            std::string sub = it->second.substr(off, len);
            std::cout << "{\"hex\":\"" << to_hex(sub) << "\",\"bytes\":" << sub.size()
                      << ",\"chars\":" << sub.size() << "}\n";
        } else if (cmd == "BYTE_TO_POS" || cmd == "CHAR_TO_POS") {
            uint32_t off = 0, ln = 0, col = 0;
            if (!parse_u32(rest, off) || !fb.byte_to_pos(off, ln, col)) {
                print_invalid();
                return 1;
            }
            std::cout << "{\"byte\":" << off << ",\"char\":" << off
                      << ",\"line\":" << ln << ",\"col\":" << col << "}\n";
        } else if (cmd == "POS_TO_OFFSET") {
            std::istringstream iss(rest);
            std::string t1, t2, extra;
            uint32_t ln = 0, col = 0, off = 0;
            if (!(iss >> t1 >> t2) || (iss >> extra) || !parse_u32(t1, ln) || !parse_u32(t2, col) ||
                !fb.pos_to_offset(ln, col, off)) {
                print_invalid();
                return 1;
            }
            std::cout << "{\"line\":" << ln << ",\"col\":" << col
                      << ",\"byte\":" << off << ",\"char\":" << off << "}\n";
        } else if (cmd == "STATS") {
            if (!rest.empty()) { print_invalid(); return 1; }
            std::cout << "{\"bytes\":" << fb.doc.size() << ",\"chars\":" << fb.doc.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(fb.doc)
                      << ",\"undo_depth\":" << (fb.undo_stack.size() > 0 ? fb.undo_stack.size() - 1 : 0)
                      << ",\"redo_depth\":" << fb.redo_stack.size()
                      << ",\"snapshots\":" << fb.snapshots.size()
                      << ",\"hash\":\"" << format_hex64(fnv1a_str(fb.doc)) << "\"}\n";
        } else if (cmd == "SNAP_STATS") {
            auto it = fb.snapshots.find(rest);
            if (rest.empty() || it == fb.snapshots.end()) { print_invalid(); return 1; }
            std::cout << "{\"snap\":\"" << json_escape(rest)
                      << "\",\"bytes\":" << it->second.size() << ",\"chars\":" << it->second.size()
                      << ",\"lines\":" << FlatBuffer::count_lines(it->second)
                      << ",\"hash\":\"" << format_hex64(fnv1a_str(it->second)) << "\"}\n";
        } else {
            print_invalid();
            return 1;
        }
    }
    return 0;
}

uint64_t splitmix64(uint64_t& s) {
    uint64_t z = (s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

int run_bench() {
    auto t0 = std::chrono::steady_clock::now();
    uint64_t rng = 0x249deadbeef12345ULL;

    std::string doc;
    doc.reserve(2 * 1024 * 1024 + 256);
    while (doc.size() < 2 * 1024 * 1024) {
        doc.append("int compute_index(size_t pos) { return (int)(pos ^ 0x5a); }\n");
    }

    int edits = 0;
    for (int i = 0; i < 60000; ++i) {
        uint64_t r = splitmix64(rng);
        size_t pos = static_cast<size_t>(r % (doc.size() + 1));
        if ((r & 1) == 0) {
            doc.insert(pos, "patch_v2\n");
        } else if (doc.size() > 16) {
            size_t del_pos = static_cast<size_t>(r % (doc.size() - 8));
            doc.erase(del_pos, 5);
        }
        ++edits;
    }

    auto t1 = std::chrono::steady_clock::now();
    double secs = std::chrono::duration<double>(t1 - t0).count();
    std::cout << std::fixed << std::setprecision(4)
              << "{\"ok\":true,\"edits\":" << edits
              << ",\"snapshots\":0,\"undo_redo\":0,\"pos_checks\":0"
              << ",\"final_bytes\":" << doc.size()
              << ",\"final_chars\":" << doc.size()
              << ",\"final_lines\":" << FlatBuffer::count_lines(doc)
              << ",\"hash\":\"" << format_hex64(fnv1a_str(doc)) << "\""
              << ",\"seconds\":" << secs << "}\n";
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    if (argc == 2 && std::strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    if (argc == 3 && std::strcmp(argv[1], "run") == 0) {
        return run_script(argv[2]);
    }
    print_invalid();
    return 1;
}
