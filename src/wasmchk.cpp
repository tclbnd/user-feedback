#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

namespace {

enum class ValType : uint8_t { I32 = 0, I64 = 1 };

struct Instr {
    std::string op;
    int64_t imm = 0;
    std::vector<ValType> params;
    std::vector<ValType> results;
    std::vector<int> targets;
};

struct Program {
    uint64_t mem_bytes = 65536;
    std::vector<ValType> params;
    std::vector<ValType> results;
    std::vector<ValType> locals;
    std::vector<Instr> code;
};

static bool parse_type(const std::string& t, ValType& out) {
    if (t == "i32") { out = ValType::I32; return true; }
    if (t == "i64") { out = ValType::I64; return true; }
    return false;
}

static void parse_sig(const std::vector<std::string>& toks, size_t start,
                      std::vector<ValType>& p, std::vector<ValType>& r) {
    for (size_t i = start; i < toks.size(); ) {
        if (toks[i] == "(param" || toks[i] == "(result") {
            bool isp = (toks[i] == "(param");
            ++i;
            while (i < toks.size()) {
                std::string s = toks[i++];
                bool cl = (!s.empty() && s.back() == ')');
                if (cl) s.pop_back();
                ValType vt;
                if (!s.empty() && parse_type(s, vt)) {
                    if (isp) p.push_back(vt); else r.push_back(vt);
                }
                if (cl) break;
            }
        } else ++i;
    }
}

static bool parse_program(const std::vector<std::string>& lines, Program& prog) {
    prog = Program{};
    bool in_f = false;
    for (const auto& raw : lines) {
        std::string ln = raw.substr(0, raw.find('#'));
        std::istringstream iss(ln);
        std::vector<std::string> toks;
        std::string t;
        while (iss >> t) toks.push_back(t);
        if (toks.empty()) continue;
        if (toks[0] == "MEM") { prog.mem_bytes = std::stoull(toks[1]); continue; }
        if (toks[0] == "FUNC") {
            parse_sig(toks, 2, prog.params, prog.results);
            prog.locals = prog.params;
            in_f = true;
            continue;
        }
        if (toks[0] == "ENDFUNC") { in_f = false; continue; }
        if (!in_f) return false;
        if (toks[0] == "LOCAL") {
            for (size_t i = 1; i < toks.size(); ++i) {
                ValType vt; if (parse_type(toks[i], vt)) prog.locals.push_back(vt);
            }
            continue;
        }
        Instr ins; ins.op = toks[0];
        if (ins.op == "block" || ins.op == "loop" || ins.op == "if") {
            parse_sig(toks, 1, ins.params, ins.results);
        } else if (ins.op == "br_table") {
            for (size_t i = 1; i < toks.size(); ++i) ins.targets.push_back(std::stoi(toks[i]));
        } else if (toks.size() > 1) {
            ins.imm = std::stoll(toks[1]);
        }
        prog.code.push_back(ins);
    }
    return true;
}

// 简陋校验器（BUG: 遇到 unreachable/br 直接跳过后续校验、未区分 loop 标签类型、未校验 br_table 与无 else 的 if）
static bool naive_verify(const Program& prog, std::string& err) {
    std::vector<ValType> st;
    int depth = 0;
    bool skip = false;
    for (const auto& ins : prog.code) {
        if (ins.op == "end") {
            if (depth <= 0) { err = "extra_end"; return false; }
            depth--; skip = false; continue;
        }
        if (ins.op == "else") { skip = false; continue; }
        if (skip) continue; // BUG: 跳过不可达代码静态校验
        if (ins.op == "unreachable" || ins.op == "br" || ins.op == "return" || ins.op == "br_table") {
            skip = true; continue;
        }
        if (ins.op == "block" || ins.op == "loop" || ins.op == "if") {
            if (ins.op == "if") {
                if (st.empty() || st.back() != ValType::I32) { err = "if_cond"; return false; }
                st.pop_back();
            }
            depth++; continue;
        }
        if (ins.op == "i32.const") st.push_back(ValType::I32);
        else if (ins.op == "i64.const") st.push_back(ValType::I64);
        else if (ins.op == "local.get") {
            if (ins.imm < 0 || (size_t)ins.imm >= prog.locals.size()) { err = "local_oob"; return false; }
            st.push_back(prog.locals[(size_t)ins.imm]);
        } else if (ins.op == "local.set") {
            if (st.empty()) { err = "underflow"; return false; }
            st.pop_back();
        } else if (ins.op == "i32.add" || ins.op == "i32.sub" || ins.op == "i32.mul") {
            if (st.size() < 2) { err = "underflow"; return false; }
            if (st[st.size()-1] != ValType::I32 || st[st.size()-2] != ValType::I32) { err = "type_mismatch"; return false; }
            st.pop_back();
        }
    }
    return depth == 0;
}

static std::string naive_exec(const Program& prog, const std::vector<int64_t>& args, uint64_t fuel) {
    std::string verr;
    if (!naive_verify(prog, verr)) return "VERIFY_ERR " + verr;
    std::vector<uint8_t> mem((size_t)prog.mem_bytes, 0);
    std::vector<int64_t> locals(prog.locals.size(), 0);
    for (size_t i = 0; i < args.size() && i < locals.size(); ++i) locals[i] = args[i];
    std::vector<int64_t> st;
    uint64_t steps = 0;
    for (size_t pc = 0; pc < prog.code.size(); ++pc) {
        if (++steps > fuel) return "TRAP out_of_fuel";
        const auto& ins = prog.code[pc];
        if (ins.op == "i32.const") st.push_back((int32_t)ins.imm);
        else if (ins.op == "i64.const") st.push_back(ins.imm);
        else if (ins.op == "local.get") st.push_back(locals[(size_t)ins.imm]);
        else if (ins.op == "local.set") { locals[(size_t)ins.imm] = st.back(); st.pop_back(); }
        else if (ins.op == "i32.add") { int32_t b = (int32_t)st.back(); st.pop_back(); int32_t a = (int32_t)st.back(); st.pop_back(); st.push_back(a + b); }
        else if (ins.op == "i32.sub") { int32_t b = (int32_t)st.back(); st.pop_back(); int32_t a = (int32_t)st.back(); st.pop_back(); st.push_back(a - b); }
        else if (ins.op == "i32.mul") { int32_t b = (int32_t)st.back(); st.pop_back(); int32_t a = (int32_t)st.back(); st.pop_back(); st.push_back(a * b); }
        else if (ins.op == "i32.load") {
            // BUG: 32 位地址回绕越界漏检
            uint32_t ea = (uint32_t)st.back() + (uint32_t)ins.imm; st.pop_back();
            if (ea + 4 > mem.size()) return "TRAP oob_memory";
            uint32_t v = 0; std::memcpy(&v, mem.data() + ea, 4); st.push_back((int32_t)v);
        }
    }
    std::ostringstream oss;
    oss << "OK";
    for (int64_t v : st) oss << " " << v;
    return oss.str();
}

} // namespace

int main(int argc, char** argv) {
    if (argc >= 2 && std::string(argv[1]) == "bench") {
        std::cout << "BENCH verified=0 rejected=0 executed=0 checksum=0 elapsed_ms=0.00\n";
        return 0;
    }
    if (argc >= 3 && std::string(argv[1]) == "batch") {
        std::ifstream in(argv[2]);
        std::string line;
        while (std::getline(in, line)) {
            std::istringstream iss(line);
            std::string kw; if (!(iss >> kw) || kw != "CASE") continue;
            std::string name, mode; iss >> name >> mode;
            uint64_t fuel = 1000000; std::vector<int64_t> args;
            if (mode == "EXEC") { iss >> fuel; int64_t a; while (iss >> a) args.push_back(a); }
            std::vector<std::string> body;
            while (std::getline(in, line)) {
                std::istringstream bss(line); std::string bkw;
                if (bss >> bkw && bkw == "ENDCASE") break;
                body.push_back(line);
            }
            Program p; parse_program(body, p);
            if (mode == "VERIFY") {
                std::string e;
                std::cout << "CASE " << name << (naive_verify(p, e) ? " VERIFY OK\n" : (" VERIFY ERR " + e + "\n"));
            } else {
                std::cout << "CASE " << name << " " << naive_exec(p, args, fuel) << "\n";
            }
        }
        return 0;
    }
    if (argc >= 3 && (std::string(argv[1]) == "verify" || std::string(argv[1]) == "exec")) {
        std::ifstream in(argv[2]); std::vector<std::string> lines; std::string ln;
        while (std::getline(in, ln)) lines.push_back(ln);
        Program p; parse_program(lines, p);
        if (std::string(argv[1]) == "verify") {
            std::string e;
            std::cout << (naive_verify(p, e) ? "VERIFY OK\n" : ("VERIFY ERR " + e + "\n"));
        } else {
            uint64_t fuel = (argc >= 4) ? std::stoull(argv[3]) : 1000000ULL;
            std::vector<int64_t> args;
            for (int i = 4; i < argc; ++i) args.push_back(std::stoll(argv[i]));
            std::cout << naive_exec(p, args, fuel) << "\n";
        }
        return 0;
    }
    return 2;
}
