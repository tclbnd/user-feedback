#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <limits>
#include <queue>
#include <sstream>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {

enum class Op { ADD, SUB, MUL, SDIV, SREM, AND, OR, XOR, EQ, NE, LT, LE, GT, GE };
enum class Kind { CONST, COPY, PHI, BIN, STORE, JMP, BR, RET };

struct Val {
    bool is_reg = false;
    std::string reg;   // register name without the leading '%'
    int64_t c = 0;
};

struct PhiEnt {
    std::string label;
    Val val;
};

struct Instr {
    Kind kind = Kind::CONST;
    std::string dst;   // register name without the leading '%'
    Op op = Op::ADD;
    Val a;
    Val b;
    std::vector<PhiEnt> phi;
    std::string t1;    // jump target / true target
    std::string t2;    // false target
};

struct Block {
    std::string label;
    std::vector<Instr> insts;
};

struct Func {
    std::string name;
    std::vector<std::string> params;  // without '%'
    std::vector<Block> blocks;
    std::unordered_map<std::string, int> label_idx;

    int num_insts() const {
        int n = 0;
        for (const auto& b : blocks) n += static_cast<int>(b.insts.size());
        return n;
    }
};

static bool is_bin_op(const std::string& s, Op& op) {
    if (s == "add") { op = Op::ADD; return true; }
    if (s == "sub") { op = Op::SUB; return true; }
    if (s == "mul") { op = Op::MUL; return true; }
    if (s == "sdiv") { op = Op::SDIV; return true; }
    if (s == "srem") { op = Op::SREM; return true; }
    if (s == "and") { op = Op::AND; return true; }
    if (s == "or") { op = Op::OR; return true; }
    if (s == "xor") { op = Op::XOR; return true; }
    if (s == "eq") { op = Op::EQ; return true; }
    if (s == "ne") { op = Op::NE; return true; }
    if (s == "lt") { op = Op::LT; return true; }
    if (s == "le") { op = Op::LE; return true; }
    if (s == "gt") { op = Op::GT; return true; }
    if (s == "ge") { op = Op::GE; return true; }
    return false;
}

static std::string trim(const std::string& s) {
    size_t i = 0, j = s.size();
    while (i < j && (s[i] == ' ' || s[i] == '\t' || s[i] == '\r')) ++i;
    while (j > i && (s[j - 1] == ' ' || s[j - 1] == '\t' || s[j - 1] == '\r')) --j;
    return s.substr(i, j - i);
}

static bool parse_i64(const std::string& s, int64_t& out) {
    if (s.empty()) return false;
    size_t i = 0;
    if (s[0] == '+' || s[0] == '-') ++i;
    if (i >= s.size()) return false;
    for (size_t k = i; k < s.size(); ++k) {
        if (s[k] < '0' || s[k] > '9') return false;
    }
    errno = 0;
    char* end = nullptr;
    long long v = std::strtoll(s.c_str(), &end, 10);
    if (errno == ERANGE || end == s.c_str() || *end != '\0') return false;
    out = static_cast<int64_t>(v);
    return true;
}

static bool valid_label(const std::string& s) {
    if (s.empty()) return false;
    if (s[0] == '%') return false;
    if (s.find(':') != std::string::npos) return false;
    return true;
}

static bool parse_operand(const std::string& tok, Val& v) {
    if (tok.empty()) return false;
    if (tok[0] == '%') {
        if (tok.size() == 1) return false;
        v.is_reg = true;
        v.reg = tok.substr(1);
        v.c = 0;
        return true;
    }
    int64_t x = 0;
    if (!parse_i64(tok, x)) return false;
    v.is_reg = false;
    v.reg.clear();
    v.c = x;
    return true;
}

static std::vector<std::string> split_ws(const std::string& s) {
    std::vector<std::string> out;
    std::istringstream ss(s);
    std::string t;
    while (ss >> t) out.push_back(t);
    return out;
}

static bool parse_instr(const std::string& line, Instr& ins) {
    std::vector<std::string> tk = split_ws(line);
    if (tk.empty()) return false;

    if (tk[0].size() > 1 && tk[0][0] == '%' && tk.size() >= 2 && tk[1] == "=") {
        if (tk.size() < 3) return false;
        ins.dst = tk[0].substr(1);
        if (ins.dst.empty()) return false;
        const std::string opname = tk[2];
        if (opname == "const") {
            if (tk.size() != 4) return false;
            if (!parse_operand(tk[3], ins.a) || ins.a.is_reg) return false;
            ins.kind = Kind::CONST;
            return true;
        }
        if (opname == "copy") {
            if (tk.size() != 4) return false;
            if (!parse_operand(tk[3], ins.a)) return false;
            ins.kind = Kind::COPY;
            return true;
        }
        if (opname == "phi") {
            if (tk.size() < 4) return false;
            ins.kind = Kind::PHI;
            std::unordered_set<std::string> labels;
            for (size_t k = 3; k < tk.size(); ++k) {
                size_t pos = tk[k].find(':');
                if (pos == std::string::npos) return false;
                std::string lab = tk[k].substr(0, pos);
                std::string vt = tk[k].substr(pos + 1);
                if (!valid_label(lab) || vt.empty()) return false;
                if (!labels.insert(lab).second) return false;
                PhiEnt e;
                e.label = lab;
                if (!parse_operand(vt, e.val)) return false;
                ins.phi.push_back(e);
            }
            return true;
        }
        Op op;
        if (is_bin_op(opname, op)) {
            if (tk.size() != 5) return false;
            if (!parse_operand(tk[3], ins.a)) return false;
            if (!parse_operand(tk[4], ins.b)) return false;
            ins.kind = Kind::BIN;
            ins.op = op;
            return true;
        }
        return false;
    }

    if (tk[0] == "store") {
        if (tk.size() != 3) return false;
        if (!parse_operand(tk[1], ins.a)) return false;
        if (!parse_operand(tk[2], ins.b)) return false;
        ins.kind = Kind::STORE;
        return true;
    }
    if (tk[0] == "jmp") {
        if (tk.size() != 2 || !valid_label(tk[1])) return false;
        ins.kind = Kind::JMP;
        ins.t1 = tk[1];
        return true;
    }
    if (tk[0] == "br") {
        if (tk.size() != 4) return false;
        if (!parse_operand(tk[1], ins.a)) return false;
        if (!valid_label(tk[2]) || !valid_label(tk[3])) return false;
        ins.kind = Kind::BR;
        ins.t1 = tk[2];
        ins.t2 = tk[3];
        return true;
    }
    if (tk[0] == "ret") {
        if (tk.size() != 2) return false;
        if (!parse_operand(tk[1], ins.a)) return false;
        ins.kind = Kind::RET;
        return true;
    }
    return false;
}

static bool parse_func_text(const std::string& text, Func& f) {
    std::istringstream in(text);
    std::string raw;
    bool saw_func = false;
    int cur_block = -1;
    std::unordered_set<std::string> block_labels;
    std::vector<std::string> lines;
    while (std::getline(in, raw)) {
        std::string s = trim(raw);
        if (s.empty() || s[0] == '#') continue;
        lines.push_back(s);
    }
    if (lines.empty()) return false;

    for (size_t li = 0; li < lines.size(); ++li) {
        const std::string& s = lines[li];
        if (!saw_func || s.rfind("FUNC ", 0) == 0 || (s.size() >= 4 && s.compare(0, 4, "FUNC") == 0 && (s.size() == 4 || s[4] == ' '))) {
            if (saw_func) return false;  // FUNC only once, and must be first
            std::vector<std::string> tk = split_ws(s);
            if (tk.size() < 2 || tk[0] != "FUNC") return false;
            f.name = tk[1];
            std::unordered_set<std::string> pset;
            for (size_t k = 2; k < tk.size(); ++k) {
                if (tk[k].size() < 2 || tk[k][0] != '%') return false;
                std::string p = tk[k].substr(1);
                if (!pset.insert(p).second) return false;
                f.params.push_back(p);
            }
            saw_func = true;
            continue;
        }
        if (s.rfind("BLOCK ", 0) == 0) {
            std::vector<std::string> tk = split_ws(s);
            if (tk.size() != 2 || tk[0] != "BLOCK") return false;
            std::string lab = tk[1];
            if (lab.empty() || lab.back() != ':') return false;
            lab.pop_back();
            if (!valid_label(lab)) return false;
            if (!block_labels.insert(lab).second) return false;
            Block b;
            b.label = lab;
            f.blocks.push_back(std::move(b));
            cur_block = static_cast<int>(f.blocks.size()) - 1;
            continue;
        }
        if (cur_block < 0) return false;
        Instr ins;
        if (!parse_instr(s, ins)) return false;
        f.blocks[static_cast<size_t>(cur_block)].insts.push_back(std::move(ins));
    }
    if (!saw_func || f.blocks.empty()) return false;

    for (size_t i = 0; i < f.blocks.size(); ++i) {
        f.label_idx[f.blocks[i].label] = static_cast<int>(i);
    }
    return true;
}

static const char* op_name(Op op) {
    switch (op) {
        case Op::ADD: return "add";
        case Op::SUB: return "sub";
        case Op::MUL: return "mul";
        case Op::SDIV: return "sdiv";
        case Op::SREM: return "srem";
        case Op::AND: return "and";
        case Op::OR: return "or";
        case Op::XOR: return "xor";
        case Op::EQ: return "eq";
        case Op::NE: return "ne";
        case Op::LT: return "lt";
        case Op::LE: return "le";
        case Op::GT: return "gt";
        case Op::GE: return "ge";
    }
    return "add";
}

static bool is_terminal(const Instr& in) {
    return in.kind == Kind::JMP || in.kind == Kind::BR || in.kind == Kind::RET;
}

static bool has_dst(const Instr& in) {
    return in.kind == Kind::CONST || in.kind == Kind::COPY ||
           in.kind == Kind::PHI || in.kind == Kind::BIN;
}

// Full static validation: SSA defs, uses, phi placement, terminators, targets.
static bool validate(const Func& f) {
    std::unordered_set<std::string> defs;
    for (const auto& p : f.params) {
        if (!defs.insert(p).second) return false;
    }
    for (size_t bi = 0; bi < f.blocks.size(); ++bi) {
        const Block& b = f.blocks[bi];
        bool seen_non_phi = false;
        for (size_t ii = 0; ii < b.insts.size(); ++ii) {
            const Instr& in = b.insts[ii];
            if (in.kind == Kind::PHI) {
                if (seen_non_phi) return false;  // phi must precede other instructions
                for (const auto& e : in.phi) {
                    if (f.label_idx.find(e.label) == f.label_idx.end()) return false;
                }
            } else {
                seen_non_phi = true;
            }
            if (is_terminal(in)) {
                if (ii + 1 != b.insts.size()) return false;  // middle terminator
            }
            if (has_dst(in)) {
                if (in.dst.empty()) return false;
                if (!defs.insert(in.dst).second) return false;  // duplicate def
            }
            if (in.kind == Kind::JMP) {
                if (f.label_idx.find(in.t1) == f.label_idx.end()) return false;
            } else if (in.kind == Kind::BR) {
                if (f.label_idx.find(in.t1) == f.label_idx.end()) return false;
                if (f.label_idx.find(in.t2) == f.label_idx.end()) return false;
            }
        }
        if (b.insts.empty() || !is_terminal(b.insts.back())) return false;
    }
    // Uses must be defined (SSA presence check) and, for value operands, must
    // dominate the point of use (phi operands must be defined in the matching
    // predecessor).  This is the strict SSA well-formedness contract; malformed
    // input such as use-before-def or self-referential phis is rejected rather
    // than silently mis-executed.
    std::unordered_map<std::string, std::pair<int, int>> defloc;  // reg -> (block, instr)
    for (const auto& p : f.params) defloc[p] = {0, -1};  // params defined at entry
    for (size_t bi = 0; bi < f.blocks.size(); ++bi) {
        for (size_t ii = 0; ii < f.blocks[bi].insts.size(); ++ii) {
            const Instr& in = f.blocks[bi].insts[ii];
            if (has_dst(in)) defloc[in.dst] = {static_cast<int>(bi), static_cast<int>(ii)};
        }
    }
    std::vector<std::vector<int>> preds(f.blocks.size());
    for (size_t bi = 0; bi < f.blocks.size(); ++bi) {
        const Instr& term = f.blocks[bi].insts.back();
        if (term.kind == Kind::JMP) {
            preds[static_cast<size_t>(f.label_idx.at(term.t1))].push_back(static_cast<int>(bi));
        } else if (term.kind == Kind::BR) {
            preds[static_cast<size_t>(f.label_idx.at(term.t1))].push_back(static_cast<int>(bi));
            preds[static_cast<size_t>(f.label_idx.at(term.t2))].push_back(static_cast<int>(bi));
        }
    }
    // A phi must name exactly the predecessors of its block (no missing entry,
    // no foreign entry): otherwise the merge is ill-formed.  The entry block
    // has no predecessors and therefore may not carry phis.
    for (size_t bi = 0; bi < f.blocks.size(); ++bi) {
        std::unordered_set<std::string> expected;
        for (int p : preds[bi]) expected.insert(f.blocks[static_cast<size_t>(p)].label);
        for (const auto& in : f.blocks[bi].insts) {
            if (in.kind != Kind::PHI) break;
            std::unordered_set<std::string> got;
            for (const auto& e : in.phi) got.insert(e.label);
            if (got != expected) return false;
        }
    }
    std::vector<std::vector<int>> doms(f.blocks.size());
    std::vector<bool> reach(f.blocks.size(), false);
    {
        // Iterative dominator sets to fixpoint (small inputs; O(n^2) is fine).
        size_t n = f.blocks.size();
        reach.assign(n, false);
        reach[0] = true;
        std::vector<int> order{0};
        for (size_t oi = 0; oi < order.size(); ++oi) {
            int bi = order[oi];
            const Instr& term = f.blocks[static_cast<size_t>(bi)].insts.back();
            std::vector<int> succ;
            if (term.kind == Kind::JMP) succ.push_back(f.label_idx.at(term.t1));
            else if (term.kind == Kind::BR) {
                succ.push_back(f.label_idx.at(term.t1));
                succ.push_back(f.label_idx.at(term.t2));
            }
            for (int s : succ) if (!reach[static_cast<size_t>(s)]) { reach[static_cast<size_t>(s)] = true; order.push_back(s); }
        }
        for (size_t i = 0; i < n; ++i) {
            if (!reach[i]) { doms[i].clear(); continue; }
            doms[i].assign(n, 0);
            for (int x = 0; x < static_cast<int>(n); ++x) doms[i][static_cast<size_t>(x)] = x;
        }
        if (reach[0]) {
            doms[0].assign(n, 0);
            doms[0][0] = 1;
        }
        for (size_t i = 0; i < n; ++i) if (reach[i] && i != 0) {
            for (int x = 0; x < static_cast<int>(n); ++x) doms[i][static_cast<size_t>(x)] = 1;
        }
        bool dom_changed = true;
        while (dom_changed) {
            dom_changed = false;
            for (int bi : order) {
                if (bi == 0) continue;
                std::vector<int> nd(n, 1);
                bool first = true;
                for (int p : preds[static_cast<size_t>(bi)]) {
                    if (!reach[static_cast<size_t>(p)]) continue;
                    if (first) { nd = doms[static_cast<size_t>(p)]; first = false; }
                    else for (int x = 0; x < static_cast<int>(n); ++x)
                        nd[static_cast<size_t>(x)] &= doms[static_cast<size_t>(p)][static_cast<size_t>(x)];
                }
                if (first) continue;  // no reachable predecessor (unreachable)
                nd[static_cast<size_t>(bi)] = 1;
                if (nd != doms[static_cast<size_t>(bi)]) {
                    doms[static_cast<size_t>(bi)] = nd;
                    dom_changed = true;
                }
            }
        }
    }
    auto dominates = [&](int def_bi, int def_ii, int use_bi, int use_ii) -> bool {
        if (def_ii < 0) {
            // Parameter: defined at function entry; only dominates use sites
            // that are reachable from the entry (all blocks in a well-formed
            // CFG).  Entry dominates every reachable block.
            return true;
        }
        if (def_bi == use_bi) return def_ii < use_ii;
        return doms[static_cast<size_t>(use_bi)].size() >
                   static_cast<size_t>(def_bi) &&
               doms[static_cast<size_t>(use_bi)][static_cast<size_t>(def_bi)] != 0;
    };
    for (size_t bi = 0; bi < f.blocks.size(); ++bi) {
        const Block& b = f.blocks[bi];
        for (size_t ii = 0; ii < b.insts.size(); ++ii) {
            const Instr& in = b.insts[ii];
            auto use_ok = [&](const Val& v, bool is_phi, const std::string& phi_label) -> bool {
                if (!v.is_reg) return true;
                auto it = defloc.find(v.reg);
                if (it == defloc.end()) return false;  // undefined register
                if (is_phi) {
                    // The value must be defined inside the named predecessor
                    // block or in a block dominating that predecessor.
                    int pidx = f.label_idx.at(phi_label);
                    if (!reach[static_cast<size_t>(pidx)]) return true;
                    return it->second.first == pidx ||
                           !reach[static_cast<size_t>(it->second.first)] ||
                           dominates(it->second.first, 0, pidx, 0);
                }
                // Non-phi use in an unreachable block: dominance is moot.
                if (!reach[static_cast<size_t>(bi)]) return true;
                return dominates(it->second.first, it->second.second, static_cast<int>(bi), static_cast<int>(ii));
            };
            switch (in.kind) {
                case Kind::CONST: break;
                case Kind::COPY:
                case Kind::BIN:
                    if (!use_ok(in.a, false, "") || !use_ok(in.b, false, "")) return false;
                    break;
                case Kind::PHI:
                    for (const auto& e : in.phi) if (!use_ok(e.val, true, e.label)) return false;
                    break;
                case Kind::STORE:
                    if (!use_ok(in.a, false, "") || !use_ok(in.b, false, "")) return false;
                    break;
                case Kind::BR:
                case Kind::RET:
                    if (!use_ok(in.a, false, "")) return false;
                    break;
                case Kind::JMP: break;
            }
        }
    }
    return true;
}

// Wrapping 64-bit arithmetic (two's complement, no UB).
static int64_t eval_bin(Op op, int64_t x, int64_t y) {
    uint64_t ux = static_cast<uint64_t>(x);
    uint64_t uy = static_cast<uint64_t>(y);
    switch (op) {
        case Op::ADD: return static_cast<int64_t>(ux + uy);
        case Op::SUB: return static_cast<int64_t>(ux - uy);
        case Op::MUL: return static_cast<int64_t>(ux * uy);
        case Op::SDIV:
            if (y == 0) throw -1;  // trap marker
            if (x == std::numeric_limits<int64_t>::min() && y == -1)
                return std::numeric_limits<int64_t>::min();
            return x / y;
        case Op::SREM:
            if (y == 0) throw -1;
            if (x == std::numeric_limits<int64_t>::min() && y == -1) return 0;
            return x % y;
        case Op::AND: return static_cast<int64_t>(ux & uy);
        case Op::OR: return static_cast<int64_t>(ux | uy);
        case Op::XOR: return static_cast<int64_t>(ux ^ uy);
        case Op::EQ: return x == y ? 1 : 0;
        case Op::NE: return x != y ? 1 : 0;
        case Op::LT: return x < y ? 1 : 0;
        case Op::LE: return x <= y ? 1 : 0;
        case Op::GT: return x > y ? 1 : 0;
        case Op::GE: return x >= y ? 1 : 0;
    }
    return 0;
}

static uint64_t hash_store(uint64_t h, int64_t addr, int64_t val) {
    // FNV-1a style deterministic mix over the (addr,val) pair.
    uint64_t a = static_cast<uint64_t>(addr);
    uint64_t v = static_cast<uint64_t>(val);
    h ^= 0xcbf29ce484222325ULL;
    h *= 0x100000001b3ULL;
    h ^= a;
    h *= 0x100000001b3ULL;
    h ^= v;
    h *= 0x100000001b3ULL;
    return h;
}

struct RunResult {
    bool ok = false;
    bool trap = false;
    int64_t ret = 0;
    uint64_t steps = 0;
    int64_t stores = 0;
    uint64_t store_hash = 0xcbf29ce484222325ULL;
};

static int64_t operand_value(const Val& v,
                             const std::unordered_map<std::string, int64_t>& regs) {
    if (!v.is_reg) return v.c;
    auto it = regs.find(v.reg);
    if (it == regs.end()) throw -1;
    return it->second;
}

static RunResult interpret(const Func& f, const std::vector<int64_t>& args,
                           uint64_t max_steps) {
    RunResult rr;
    std::unordered_map<std::string, int64_t> regs;
    regs.reserve(static_cast<size_t>(f.num_insts()) / 2 + 16);
    for (size_t i = 0; i < f.params.size(); ++i) {
        if (i < args.size()) regs[f.params[i]] = args[i];
    }
    const Block* cur = &f.blocks[0];
    std::string prev_label;
    const std::string* prev_ptr = nullptr;

    try {
        while (true) {
            const Block& b = *cur;
            std::unordered_map<std::string, int64_t> phi_vals;
            for (const auto& in : b.insts) {
                ++rr.steps;
                if (rr.steps > max_steps) { rr.trap = true; return rr; }
                switch (in.kind) {
                    case Kind::CONST:
                        regs[in.dst] = in.a.c;
                        break;
                    case Kind::COPY:
                        regs[in.dst] = operand_value(in.a, regs);
                        break;
                    case Kind::PHI: {
                        const Val* pick = nullptr;
                        if (prev_ptr) {
                            for (const auto& e : in.phi) {
                                if (e.label == *prev_ptr) { pick = &e.val; break; }
                            }
                        }
                        regs[in.dst] = pick ? operand_value(*pick, regs) : 0;
                        break;
                    }
                    case Kind::BIN: {
                        int64_t a = operand_value(in.a, regs);
                        int64_t bb = operand_value(in.b, regs);
                        regs[in.dst] = eval_bin(in.op, a, bb);
                        break;
                    }
                    case Kind::STORE: {
                        int64_t a = operand_value(in.a, regs);
                        int64_t v = operand_value(in.b, regs);
                        ++rr.stores;
                        rr.store_hash = hash_store(rr.store_hash, a, v);
                        break;
                    }
                    case Kind::JMP:
                        prev_label = b.label;
                        prev_ptr = &prev_label;
                        cur = &f.blocks[static_cast<size_t>(f.label_idx.at(in.t1))];
                        goto next_block;
                    case Kind::BR: {
                        int64_t c = operand_value(in.a, regs);
                        prev_label = b.label;
                        prev_ptr = &prev_label;
                        const std::string& t = (c != 0) ? in.t1 : in.t2;
                        cur = &f.blocks[static_cast<size_t>(f.label_idx.at(t))];
                        goto next_block;
                    }
                    case Kind::RET:
                        rr.ret = operand_value(in.a, regs);
                        rr.ok = true;
                        return rr;
                }
            }
            rr.trap = true;  // no terminator reached (should not happen post-validation)
            return rr;
        next_block:;
        }
    } catch (int) {
        rr.trap = true;
        return rr;
    }
}

// ===========================================================================
// SCCP data structures.
// Lattice: 0 = UNDEF (top), 1 = CONST, 2 = OVERDEF (bottom / not a constant).
// ===========================================================================
enum : int { L_UNKNOWN = 0, L_CONST = 1, L_OVER = 2 };

struct LatVal {
    int tag = L_UNKNOWN;
    int64_t c = 0;
};

struct OptResult {
    Func out;
    int insts_before = 0;
    int insts_after = 0;
    int folded_consts = 0;
    int removed_blocks = 0;
    int removed_insts = 0;
};

struct Ctx {
    const Func* f;
    std::vector<std::vector<int>> preds;  // per block
    std::vector<bool> reachable;          // block reachable in CFG
    std::vector<std::vector<char>> edge_live;  // per block -> per successor index live
    // register -> lattice value
    std::unordered_map<std::string, LatVal> lat;
    // register -> defining instruction locator (block index, instr index)
    struct DefLoc { int bi; int ii; };
    std::unordered_map<std::string, DefLoc> defloc;
};

// Determine successor block indices for a block's terminator.
static void successors(const Func& f, const Block& b, std::vector<int>& out) {
    out.clear();
    const Instr& t = b.insts.back();
    if (t.kind == Kind::JMP) {
        out.push_back(f.label_idx.at(t.t1));
    } else if (t.kind == Kind::BR) {
        out.push_back(f.label_idx.at(t.t1));
        out.push_back(f.label_idx.at(t.t2));
    }
}

static void build_preds(Ctx& ctx) {
    const Func& f = *ctx.f;
    size_t nb = f.blocks.size();
    ctx.preds.assign(nb, {});
    std::vector<int> succ;
    for (size_t bi = 0; bi < nb; ++bi) {
        successors(f, f.blocks[bi], succ);
        for (int s : succ) ctx.preds[static_cast<size_t>(s)].push_back(static_cast<int>(bi));
    }
}

// Meet two lattice values.
static LatVal meet(const LatVal& a, const LatVal& b) {
    if (a.tag == L_UNKNOWN) return b;
    if (b.tag == L_UNKNOWN) return a;
    if (a.tag == L_OVER || b.tag == L_OVER) { LatVal r; r.tag = L_OVER; return r; }
    if (a.c == b.c) return a;
    LatVal r; r.tag = L_OVER; return r;
}

static LatVal lat_of_val(const Ctx& ctx, const Val& v) {
    if (!v.is_reg) { LatVal r; r.tag = L_CONST; r.c = v.c; return r; }
    auto it = ctx.lat.find(v.reg);
    if (it == ctx.lat.end()) { LatVal r; return r; }
    return it->second;
}

static void set_reg(Ctx& ctx, const std::string& reg, const LatVal& v, bool& changed) {
    auto it = ctx.lat.find(reg);
    if (it == ctx.lat.end()) {
        if (v.tag != L_UNKNOWN) { ctx.lat[reg] = v; changed = true; }
        return;
    }
    if (it->second.tag != v.tag || (v.tag == L_CONST && it->second.c != v.c)) {
        it->second = v;
        changed = true;
    }
}

// Fold a binary op when operands are lattice values. Returns lattice value.
static LatVal fold_bin(const LatVal& a, const LatVal& b, Op op,
                       const Val& av, const Val& bv) {
    LatVal r;
    bool a_const = (a.tag == L_CONST);
    bool b_const = (b.tag == L_CONST);
    bool a_over = (a.tag == L_OVER);
    bool b_over = (b.tag == L_OVER);
    // Identity / absorbing algebra valid for arbitrary (possibly unknown) x.
    auto is_same = [&](void) -> bool {
        if (av.is_reg && bv.is_reg) return av.reg == bv.reg;
        if (!av.is_reg && !bv.is_reg) return av.c == bv.c;
        return false;
    };
    switch (op) {
        case Op::MUL:
            if ((b_const && b.c == 0) || (a_const && a.c == 0)) { r.tag = L_CONST; r.c = 0; return r; }
            if (b_const && b.c == 1) return a;
            if (a_const && a.c == 1) return b;
            break;
        case Op::AND:
            if ((b_const && b.c == 0) || (a_const && a.c == 0)) { r.tag = L_CONST; r.c = 0; return r; }
            if (b_const && b.c == -1) return a;
            if (a_const && a.c == -1) return b;
            if (is_same()) return a;
            break;
        case Op::OR:
            if ((b_const && b.c == -1) || (a_const && a.c == -1)) { r.tag = L_CONST; r.c = -1; return r; }
            if (b_const && b.c == 0) return a;
            if (a_const && a.c == 0) return b;
            if (is_same()) return a;
            break;
        case Op::XOR:
            if (is_same()) { r.tag = L_CONST; r.c = 0; return r; }
            if (b_const && b.c == 0) return a;
            if (a_const && a.c == 0) return b;
            break;
        case Op::SUB:
            if (is_same()) { r.tag = L_CONST; r.c = 0; return r; }
            if (b_const && b.c == 0) return a;
            break;
        case Op::ADD:
            if (b_const && b.c == 0) return a;
            if (a_const && a.c == 0) return b;
            break;
        case Op::EQ:
            if (is_same()) { r.tag = L_CONST; r.c = 1; return r; }
            break;
        case Op::NE:
            if (is_same()) { r.tag = L_CONST; r.c = 0; return r; }
            break;
        case Op::LE:
            if (is_same()) { r.tag = L_CONST; r.c = 1; return r; }
            break;
        case Op::GE:
            if (is_same()) { r.tag = L_CONST; r.c = 1; return r; }
            break;
        case Op::LT:
            if (is_same()) { r.tag = L_CONST; r.c = 0; return r; }
            break;
        case Op::GT:
            if (is_same()) { r.tag = L_CONST; r.c = 0; return r; }
            break;
        case Op::SDIV:
        case Op::SREM:
            break;
    }
    if (a_const && b_const) {
        if ((op == Op::SDIV || op == Op::SREM) && b.c == 0) { r.tag = L_OVER; return r; }
        r.tag = L_CONST;
        r.c = eval_bin(op, a.c, b.c);
        return r;
    }
    // Any operand overdefined -> result overdefined for non-identity ops, but
    // identity forms above may already have returned.  If the op is unknown in
    // the lattice we conservatively mark overdefined.
    if (a_over || b_over) { r.tag = L_OVER; return r; }
    return r;  // unknown
}

// A block is "executable" iff it is reachable only through live edges from
// already-executable predecessors (the entry block is always executable).
// Compute executable blocks and per-edge liveness from the current lattice.
static void compute_executable(Ctx& ctx) {
    const Func& f = *ctx.f;
    size_t nb = f.blocks.size();
    ctx.reachable.assign(nb, false);
    ctx.edge_live.assign(nb, {});
    if (nb == 0) return;
    ctx.reachable[0] = true;
    std::vector<int> succ;
    std::vector<int> order;
    order.push_back(0);
    for (size_t oi = 0; oi < order.size(); ++oi) {
        int bi = order[oi];
        successors(f, f.blocks[static_cast<size_t>(bi)], succ);
        ctx.edge_live[static_cast<size_t>(bi)].assign(succ.size(), 0);
        const Instr& term = f.blocks[static_cast<size_t>(bi)].insts.back();
        if (term.kind == Kind::JMP) {
            ctx.edge_live[static_cast<size_t>(bi)][0] = 1;
        } else if (term.kind == Kind::BR) {
            LatVal cv = lat_of_val(ctx, term.a);
            if (cv.tag == L_CONST) {
                int live = cv.c != 0 ? 0 : 1;
                ctx.edge_live[static_cast<size_t>(bi)][static_cast<size_t>(live)] = 1;
            } else {
                ctx.edge_live[static_cast<size_t>(bi)][0] = 1;
                ctx.edge_live[static_cast<size_t>(bi)][1] = 1;
            }
        }
        for (size_t k = 0; k < succ.size(); ++k) {
            if (ctx.edge_live[static_cast<size_t>(bi)][k]) {
                size_t s = static_cast<size_t>(succ[k]);
                if (!ctx.reachable[s]) {
                    ctx.reachable[s] = true;
                    order.push_back(static_cast<int>(s));
                }
            }
        }
    }
}

// Is predecessor `pidx` connected to block `bi` through a live edge?
static bool pred_edge_live(const Ctx& ctx, int pidx, size_t bi) {
    std::vector<int> psucc;
    successors(*ctx.f, ctx.f->blocks[static_cast<size_t>(pidx)], psucc);
    const auto& el = ctx.edge_live[static_cast<size_t>(pidx)];
    for (size_t k = 0; k < psucc.size(); ++k) {
        if (static_cast<size_t>(psucc[k]) == bi && k < el.size() && el[k]) return true;
    }
    return false;
}

// Evaluate phi of a block against current lattice/reachability.
static LatVal eval_phi(const Ctx& ctx, int bi, const Instr& in, bool& any) {
    const Func& f = *ctx.f;
    LatVal acc;
    any = false;
    for (const auto& e : in.phi) {
        int pidx = f.label_idx.at(e.label);
        if (!ctx.reachable[static_cast<size_t>(pidx)]) continue;
        if (!pred_edge_live(ctx, pidx, static_cast<size_t>(bi))) continue;
        LatVal v = lat_of_val(ctx, e.val);
        acc = any ? meet(acc, v) : v;
        any = true;
    }
    if (!any) { acc.tag = L_UNKNOWN; acc.c = 0; }
    return acc;
}

// Execute one SCCP fixpoint iteration; returns true if the lattice changed.
static bool sccp_pass(Ctx& ctx) {
    const Func& f = *ctx.f;
    bool changed = false;
    size_t nb = f.blocks.size();
    // Recompute reachability from scratch each pass so newly-constant branches
    // immediately prune paths.  This also refreshes edge_live.
    std::vector<bool> old_reach = ctx.reachable;
    compute_executable(ctx);
    if (old_reach != ctx.reachable) changed = true;

    // Update all register lattice values for executable blocks.
    for (size_t bi = 0; bi < nb; ++bi) {
        if (!ctx.reachable[bi]) continue;
        const Block& b = f.blocks[bi];
        for (const auto& in : b.insts) {
            if (in.kind != Kind::PHI) break;
            bool any = false;
            LatVal r = eval_phi(ctx, static_cast<int>(bi), in, any);
            set_reg(ctx, in.dst, r, changed);
        }
        for (const auto& in : b.insts) {
            if (in.kind == Kind::PHI) continue;
            if (in.kind == Kind::CONST) {
                LatVal r; r.tag = L_CONST; r.c = in.a.c;
                set_reg(ctx, in.dst, r, changed);
            } else if (in.kind == Kind::COPY) {
                set_reg(ctx, in.dst, lat_of_val(ctx, in.a), changed);
            } else if (in.kind == Kind::BIN) {
                LatVal a = lat_of_val(ctx, in.a);
                LatVal bb = lat_of_val(ctx, in.b);
                LatVal r = fold_bin(a, bb, in.op, in.a, in.b);
                if (in.op == Op::SDIV || in.op == Op::SREM) {
                    if (!(bb.tag == L_CONST && bb.c != 0)) r.tag = L_OVER;
                }
                set_reg(ctx, in.dst, r, changed);
            }
        }
    }
    return changed;
}

// True when a division/remainder instruction could trap (divisor is not a
// provably non-zero constant) and therefore must not be silently deleted.
static bool div_needs_keep(const Instr& in) {
    if (in.kind != Kind::BIN || (in.op != Op::SDIV && in.op != Op::SREM)) return false;
    if (in.b.is_reg) return true;
    return in.b.c == 0;  // a zero divisor always traps
}

// Rewrite a single instruction using the final lattice and CFG-edge info.
// Preconditions: block reachable; `live_edges` is the set of live predecessor
// labels of this block.
static bool rewrite_instr(const Ctx& ctx, Instr& in,
                          const std::unordered_set<std::string>& live_preds,
                          bool& dropped) {
    dropped = false;
    auto subst = [&](Val& v) {
        if (v.is_reg) {
            auto it = ctx.lat.find(v.reg);
            if (it != ctx.lat.end() && it->second.tag == L_CONST) {
                v.is_reg = false;
                v.c = it->second.c;
                v.reg.clear();
            }
        }
    };

    if (in.kind == Kind::PHI) {
        std::vector<PhiEnt> keep;
        for (auto& e : in.phi) {
            if (live_preds.count(e.label)) keep.push_back(e);
        }
        in.phi.swap(keep);
        if (in.phi.empty()) { dropped = true; return false; }
        if (in.phi.size() == 1) {
            in.kind = Kind::COPY;
            in.a = in.phi[0].val;
            in.phi.clear();
            subst(in.a);
            return true;
        }
        for (auto& e : in.phi) subst(e.val);
        return true;
    }

    if (in.kind == Kind::COPY) {
        subst(in.a);
        return true;
    }
    if (in.kind == Kind::CONST) return true;
    if (in.kind == Kind::STORE) {
        subst(in.a);
        subst(in.b);
        return true;
    }
    if (in.kind == Kind::RET) {
        subst(in.a);
        return true;
    }
    if (in.kind == Kind::JMP) return true;
    if (in.kind == Kind::BR) {
        subst(in.a);
        if (!in.a.is_reg) {
            in.kind = Kind::JMP;
            std::string target = (in.a.c != 0) ? in.t1 : in.t2;
            in.t1 = target;
            in.t2.clear();
            in.a = Val{};
        }
        return true;
    }

    // BIN
    subst(in.a);
    subst(in.b);

    // If the lattice says the result is constant, emit CONST.
    LatVal la; if (in.a.is_reg) { auto it = ctx.lat.find(in.a.reg); if (it != ctx.lat.end()) la = it->second; }
    else { la.tag = L_CONST; la.c = in.a.c; }
    LatVal lb; if (in.b.is_reg) { auto it = ctx.lat.find(in.b.reg); if (it != ctx.lat.end()) lb = it->second; }
    else { lb.tag = L_CONST; lb.c = in.b.c; }

    bool trap_prone = (in.op == Op::SDIV || in.op == Op::SREM);

    if (!trap_prone) {
        // Structural identity folds independent of the lattice, so that they
        // also apply when operands are runtime-unknown registers.
        bool same = (in.a.is_reg && in.b.is_reg && in.a.reg == in.b.reg) ||
                    (!in.a.is_reg && !in.b.is_reg && in.a.c == in.b.c);
        bool aIs0 = !in.a.is_reg && in.a.c == 0;
        bool bIs0 = !in.b.is_reg && in.b.c == 0;
        bool aIs1 = !in.a.is_reg && in.a.c == 1;
        bool bIs1 = !in.b.is_reg && in.b.c == 1;
        bool aIsM1 = !in.a.is_reg && in.a.c == -1;
        bool bIsM1 = !in.b.is_reg && in.b.c == -1;
        const Val* copy_from = nullptr;
        bool to_const = false;
        int64_t const_val = 0;
        switch (in.op) {
            case Op::ADD:
                if (bIs0) copy_from = &in.a; else if (aIs0) copy_from = &in.b;
                break;
            case Op::SUB:
                if (same) { to_const = true; const_val = 0; }
                else if (bIs0) copy_from = &in.a;
                break;
            case Op::MUL:
                if (aIs0 || bIs0) { to_const = true; const_val = 0; }
                else if (bIs1) copy_from = &in.a;
                else if (aIs1) copy_from = &in.b;
                break;
            case Op::AND:
                if (aIs0 || bIs0) { to_const = true; const_val = 0; }
                else if (bIsM1) copy_from = &in.a;
                else if (aIsM1) copy_from = &in.b;
                else if (same) copy_from = &in.a;
                break;
            case Op::OR:
                if (aIsM1 || bIsM1) { to_const = true; const_val = -1; }
                else if (bIs0) copy_from = &in.a;
                else if (aIs0) copy_from = &in.b;
                else if (same) copy_from = &in.a;
                break;
            case Op::XOR:
                if (same) { to_const = true; const_val = 0; }
                else if (bIs0) copy_from = &in.a;
                else if (aIs0) copy_from = &in.b;
                break;
            case Op::EQ:
                if (same) { to_const = true; const_val = 1; }
                break;
            case Op::NE:
                if (same) { to_const = true; const_val = 0; }
                break;
            case Op::LT:
            case Op::GT:
                if (same) { to_const = true; const_val = 0; }
                break;
            case Op::LE:
            case Op::GE:
                if (same) { to_const = true; const_val = 1; }
                break;
            default: break;
        }
        if (to_const) {
            in.kind = Kind::CONST;
            in.a = Val{}; in.a.c = const_val;
            in.b = Val{};
            return true;
        }
        if (copy_from) {
            in.kind = Kind::COPY;
            in.a = *copy_from;
            in.b = Val{};
            return true;
        }
    } else if (lb.tag == L_CONST && lb.c == 0) {
        return true;  // division by zero stays; will trap
    }

    // Constant-fold when both operands are known constants.
    if (!in.a.is_reg && !in.b.is_reg) {
        if (trap_prone && in.b.c == 0) {
            return true;  // keep the trapping instruction
        }
        in.kind = Kind::CONST;
        in.a = Val{}; in.a.c = eval_bin(in.op, in.a.c, in.b.c);
        in.b = Val{};
        return true;
    }
    return true;
}

static OptResult optimize_func(const Func& in, bool collect_stats) {
    OptResult res;
    res.insts_before = in.num_insts();

    Ctx ctx;
    ctx.f = &in;
    build_preds(ctx);
    ctx.reachable.assign(in.blocks.size(), false);
    // Iterate to fixpoint.  Because reachability can shrink while values become
    // more precise, recompute values wholesale each pass; it converges quickly
    // but we cap the pass count defensively.
    size_t cap = in.blocks.size() + 16;
    for (size_t it = 0; it < cap; ++it) {
        if (!sccp_pass(ctx)) break;
    }

    // Recompute final reachability/edge info (sccp_pass already leaves it).
    const Func& f = in;
    size_t nb = f.blocks.size();

    // Build live predecessor labels per block based on final edges.
    std::vector<std::vector<std::string>> live_pred_labels(nb);
    std::vector<int> succ;
    for (size_t bi = 0; bi < nb; ++bi) {
        if (!ctx.reachable[bi]) continue;
        successors(f, f.blocks[bi], succ);
        for (size_t k = 0; k < succ.size(); ++k) {
            if (ctx.edge_live[bi][k]) {
                size_t s = static_cast<size_t>(succ[k]);
                live_pred_labels[s].push_back(f.blocks[bi].label);
            }
        }
    }

    // Rewrite reachable blocks.  Phis are removed from a value list and re-decided
    // after DCE so that no dangling single-pred phi names a removed predecessor.
    std::vector<Block> work;
    work.reserve(nb);
    std::unordered_map<std::string, std::pair<int, int>> defloc;  // reg -> (block, instr)
    for (size_t bi = 0; bi < nb; ++bi) {
        if (!ctx.reachable[bi]) continue;
        Block b;
        b.label = f.blocks[bi].label;
        std::unordered_set<std::string> lps(live_pred_labels[bi].begin(), live_pred_labels[bi].end());
        for (auto in : f.blocks[bi].insts) {
            bool dropped = false;
            if (in.kind == Kind::PHI) {
                // Prune phi entries from dead predecessors only; simplification
                // of a single-entry phi into a copy happens after DCE.
                std::vector<PhiEnt> keep;
                for (auto& e : in.phi) if (lps.count(e.label)) keep.push_back(e);
                in.phi.swap(keep);
                if (in.phi.empty()) continue;
                for (auto& e : in.phi) {
                    if (e.val.is_reg) {
                        auto it = ctx.lat.find(e.val.reg);
                        if (it != ctx.lat.end() && it->second.tag == L_CONST) {
                            e.val.is_reg = false; e.val.c = it->second.c; e.val.reg.clear();
                        }
                    }
                }
                b.insts.push_back(std::move(in));
            } else {
                rewrite_instr(ctx, in, lps, dropped);
                if (dropped) continue;
                b.insts.push_back(std::move(in));
            }
        }
        int out_bi = static_cast<int>(work.size());
        int ii = 0;
        for (auto& in : b.insts) {
            if (has_dst(in)) defloc[in.dst] = {out_bi, ii};
            ++ii;
        }
        work.push_back(std::move(b));
    }

    // ---- DCE: backward liveness from return/store/trap/branch roots. ----
    std::unordered_set<std::string> live_regs;
    // We'll collect roots then process.
    std::vector<std::string> pending;

    auto add_use = [&](const Val& v) {
        if (v.is_reg) pending.push_back(v.reg);
    };

    for (auto& b : work) {
        for (auto& in : b.insts) {
            if (in.kind == Kind::RET) add_use(in.a);
            else if (in.kind == Kind::BR) add_use(in.a);
            else if (in.kind == Kind::STORE) { add_use(in.a); add_use(in.b); }
            else if (in.kind == Kind::BIN && div_needs_keep(in)) {
                // Potentially trapping division: operands must stay defined even
                // if the result is dead, so it acts as a root for its operands.
                add_use(in.a); add_use(in.b);
            }
        }
    }

    while (!pending.empty()) {
        std::string reg = pending.back();
        pending.pop_back();
        if (!live_regs.insert(reg).second) continue;
        auto it = defloc.find(reg);
        if (it == defloc.end()) continue;
        const Instr& din = work[static_cast<size_t>(it->second.first)].insts[static_cast<size_t>(it->second.second)];
        switch (din.kind) {
            case Kind::CONST: break;
            case Kind::COPY: add_use(din.a); break;
            case Kind::BIN: add_use(din.a); add_use(din.b); break;
            case Kind::PHI:
                // All phi operands are potentially live: which one is selected
                // depends on the runtime predecessor edge.
                for (auto& e : din.phi) add_use(e.val);
                break;
            default: break;
        }
    }

    // Emit final blocks with DCE applied.  A phi whose dst is not live may be
    // dropped; a phi already pruned to a single entry becomes a copy.
    Func out;
    out.name = f.name;
    out.params = f.params;
    for (auto& b : work) {
        Block nb2;
        nb2.label = b.label;
        for (auto& in : b.insts) {
            if (in.kind == Kind::PHI) {
                if (live_regs.count(in.dst) == 0) continue;  // dead phi
                if (in.phi.empty()) continue;                // no live predecessor
                if (in.phi.size() == 1) {
                    Instr cp;
                    cp.kind = Kind::COPY;
                    cp.dst = in.dst;
                    cp.a = in.phi[0].val;
                    nb2.insts.push_back(std::move(cp));
                } else {
                    nb2.insts.push_back(std::move(in));
                }
                continue;
            }
            bool keep;
            if (is_terminal(in)) keep = true;
            else if (in.kind == Kind::STORE) keep = true;
            else if (in.kind == Kind::BIN && div_needs_keep(in)) {
                keep = true;  // potentially trapping division: must be preserved
            } else keep = live_regs.count(in.dst) > 0;
            if (keep) nb2.insts.push_back(std::move(in));
        }
        out.blocks.push_back(std::move(nb2));
    }
    for (size_t i = 0; i < out.blocks.size(); ++i) out.label_idx[out.blocks[i].label] = static_cast<int>(i);

    res.out = std::move(out);
    res.insts_after = res.out.num_insts();
    res.removed_blocks = static_cast<int>(in.blocks.size()) - static_cast<int>(res.out.blocks.size());
    res.removed_insts = res.insts_before - res.insts_after;
    if (collect_stats) {
        int folded = 0;
        for (auto& b : res.out.blocks)
            for (auto& in : b.insts)
                if (in.kind == Kind::CONST) ++folded;
        res.folded_consts = folded;
    }
    return res;
}

static std::string fmt_val(const Val& v) {
    if (v.is_reg) return "%" + v.reg;
    return std::to_string(v.c);
}

static std::string print_func(const Func& f) {
    std::string s;
    s += "FUNC " + f.name;
    for (const auto& p : f.params) s += " %" + p;
    s += "\n";
    for (const auto& b : f.blocks) {
        s += "BLOCK " + b.label + ":\n";
        for (const auto& in : b.insts) {
            switch (in.kind) {
                case Kind::CONST:
                    s += "  %" + in.dst + " = const " + std::to_string(in.a.c) + "\n";
                    break;
                case Kind::COPY:
                    s += "  %" + in.dst + " = copy " + fmt_val(in.a) + "\n";
                    break;
                case Kind::PHI: {
                    s += "  %" + in.dst + " = phi";
                    for (const auto& e : in.phi) s += " " + e.label + ":" + fmt_val(e.val);
                    s += "\n";
                    break;
                }
                case Kind::BIN:
                    s += "  %" + in.dst + " = " + op_name(in.op) + " " +
                         fmt_val(in.a) + " " + fmt_val(in.b) + "\n";
                    break;
                case Kind::STORE:
                    s += "  store " + fmt_val(in.a) + " " + fmt_val(in.b) + "\n";
                    break;
                case Kind::JMP:
                    s += "  jmp " + in.t1 + "\n";
                    break;
                case Kind::BR:
                    s += "  br " + fmt_val(in.a) + " " + in.t1 + " " + in.t2 + "\n";
                    break;
                case Kind::RET:
                    s += "  ret " + fmt_val(in.a) + "\n";
                    break;
            }
        }
        s += "\n";
    }
    return s;
}

static bool read_file(const std::string& path, std::string& text) {
    std::ifstream in(path, std::ios::binary);
    if (!in) return false;
    std::ostringstream ss;
    ss << in.rdbuf();
    text = ss.str();
    return static_cast<bool>(in) || in.eof();
}

static bool load_func(const std::string& path, Func& f) {
    std::string text;
    if (!read_file(path, text)) return false;
    if (!parse_func_text(text, f)) return false;
    if (!validate(f)) return false;
    return true;
}

static void print_invalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
}

// ----------------------------- bench generator -----------------------------
static uint64_t g_bench_seed = 0x9e3779b97f4a7c15ULL;
static uint64_t xr(uint64_t& s) {
    s ^= s << 13; s ^= s >> 7; s ^= s << 17; return s;
}

static std::string gen_bench_func(int idx) {
    std::ostringstream o;
    uint64_t s = g_bench_seed + static_cast<uint64_t>(idx) * 0x100000001b3ULL;
    o << "FUNC fb" << idx << " %x\n";

    // entry: constant-guarded branch so one arm is provably unreachable.
    o << "BLOCK entry" << idx << ":\n";
    o << "  %kc = const " << static_cast<int64_t>(idx * 3 + 1) << "\n";
    o << "  %cond = eq %kc " << static_cast<int64_t>(idx * 3 + 1) << "\n";
    o << "  %base = add %x 0\n";
    o << "  br %cond live" << idx << " dead" << idx << "\n";

    // dead block: lots of pure work + a store that must never execute.
    o << "BLOCK dead" << idx << ":\n";
    o << "  %dk = const -7\n";
    int deadn = 120 + static_cast<int>((xr(s) % 40));
    int64_t dv = 1;
    for (int j = 0; j < deadn; ++j) {
        int64_t c = static_cast<int64_t>((xr(s) % 200) - 100);
        switch (xr(s) % 4) {
            case 0: o << "  %dd" << j << " = add %dk " << c << "\n"; break;
            case 1: o << "  %dd" << j << " = xor %dk %dk\n"; break;
            case 2: o << "  %dd" << j << " = mul %dk 0\n"; break;
            default: o << "  %dd" << j << " = sub %dk " << c << "\n"; break;
        }
        dv = c;
    }
    o << "  store 999 " << dv << "\n";
    o << "  ret %dk\n";

    // junk block: reachable pure chain whose results are all dead.
    o << "BLOCK junk" << idx << ":\n";
    int junkn = 1000;
    o << "  %j0 = copy %base\n";
    for (int j = 1; j <= junkn; ++j) {
        int64_t c = static_cast<int64_t>(1 + (xr(s) % 97));
        switch (xr(s) % 8) {
            case 0: o << "  %j" << j << " = add %j" << (j - 1) << " " << c << "\n"; break;
            case 1: o << "  %j" << j << " = mul %j" << (j - 1) << " 1\n"; break;
            case 2: o << "  %j" << j << " = and %j" << (j - 1) << " -1\n"; break;
            case 3: o << "  %j" << j << " = or %j" << (j - 1) << " 0\n"; break;
            case 4: o << "  %j" << j << " = xor %j" << (j - 1) << " %j" << (j - 1) << "\n"; break;
            case 5: o << "  %j" << j << " = sdiv %j" << (j - 1) << " " << c << "\n"; break;
            case 6: o << "  %j" << j << " = mul %j" << (j - 1) << " 0\n"; break;
            default: o << "  %j" << j << " = sub %j" << (j - 1) << " " << c << "\n"; break;
        }
    }
    o << "  jmp live" << idx << "\n";

    // live block: a small genuine loop with a phi merge, then the real result.
    o << "BLOCK live" << idx << ":\n";
    o << "  %lim = and %base 3\n";
    o << "  jmp head" << idx << "\n";
    o << "BLOCK head" << idx << ":\n";
    o << "  %iv = phi live" << idx << ":0 loop" << idx << ":%nv\n";
    o << "  %sum = phi live" << idx << ":0 loop" << idx << ":%ns\n";
    o << "  %go = lt %iv %lim\n";
    o << "  br %go body" << idx << " done" << idx << "\n";
    o << "BLOCK body" << idx << ":\n";
    o << "  %inc = add %iv 1\n";
    o << "  %term = mul %inc " << static_cast<int64_t>(idx + 2) << "\n";
    o << "  %acc = add %sum %term\n";
    o << "  jmp loop" << idx << "\n";
    o << "BLOCK loop" << idx << ":\n";
    o << "  %nv = copy %inc\n";
    o << "  %ns = copy %acc\n";
    o << "  jmp head" << idx << "\n";
    o << "BLOCK done" << idx << ":\n";
    o << "  %fin = add %sum %base\n";
    o << "  %fin2 = mul %fin 0\n";
    o << "  %fin3 = add %fin %fin2\n";
    o << "  store 1 %fin3\n";
    o << "  ret %fin3\n";
    return o.str();
}

static size_t peak_rss_bytes() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#if defined(__APPLE__)
    return static_cast<size_t>(ru.ru_maxrss);
#else
    return static_cast<size_t>(ru.ru_maxrss) * 1024u;
#endif
}

static int run_bench() {
    auto t0 = std::chrono::steady_clock::now();
    const int NFUNCS = 60;
    int64_t insts_before = 0, insts_after = 0;
    int equiv = 0;
    bool ok = true;
    uint64_t checksum = 0;
    int64_t argset[3][1] = {{0}, {5}, {1234567}};

    for (int i = 0; i < NFUNCS; ++i) {
        Func f;
        std::string text = gen_bench_func(i);
        if (!parse_func_text(text, f) || !validate(f)) { ok = false; break; }
        insts_before += f.num_insts();
        OptResult r = optimize_func(f, false);
        insts_after += r.out.num_insts();
        Func& g = r.out;
        if (!validate(g)) { ok = false; break; }
        for (int a = 0; a < 3; ++a) {
            std::vector<int64_t> args = {argset[a][0]};
            RunResult r1 = interpret(f, args, 2000000);
            RunResult r2 = interpret(g, args, 2000000);
            bool same = (r1.ok == r2.ok) && (r1.trap == r2.trap) &&
                        (r1.ret == r2.ret) && (r1.stores == r2.stores) &&
                        (r1.store_hash == r2.store_hash);
            if (!same) { ok = false; break; }
            ++equiv;
            checksum ^= static_cast<uint64_t>(r1.ret) +
                        (r1.store_hash << 1) + static_cast<uint64_t>(r1.steps);
            checksum = checksum * 0x100000001b3ULL + 0x9e3779b97f4a7c15ULL;
        }
        if (!ok) break;
    }

    auto t1 = std::chrono::steady_clock::now();
    double secs = std::chrono::duration<double>(t1 - t0).count();
    double ratio = insts_before > 0
        ? static_cast<double>(insts_before - insts_after) / static_cast<double>(insts_before)
        : 0.0;
    size_t rss = peak_rss_bytes();
    std::ostringstream o;
    o << std::fixed;
    o.precision(6);
    o << "{\"ok\":" << (ok ? "true" : "false")
      << ",\"functions\":" << NFUNCS
      << ",\"insts_before\":" << insts_before
      << ",\"insts_after\":" << insts_after
      << ",\"reduction_ratio\":" << ratio
      << ",\"equiv_checks\":" << equiv
      << ",\"checksum\":" << checksum
      << ",\"seconds\":" << secs
      << ",\"peak_rss_bytes\":" << rss << "}\n";
    std::cout << o.str();
    return ok ? 0 : 1;
}

static int cmd_opt(const std::string& inpath, const std::string& outpath) {
    Func f;
    if (!load_func(inpath, f)) { print_invalid(); return 1; }
    OptResult r = optimize_func(f, true);
    // Guarantee the optimized IR re-validates by construction; double-check.
    if (!validate(r.out)) { print_invalid(); return 1; }
    std::ofstream out(outpath, std::ios::binary | std::ios::trunc);
    if (!out) { print_invalid(); return 1; }
    out << print_func(r.out);
    out.close();
    std::ostringstream o;
    o << "{\"op\":\"opt\",\"ok\":true"
      << ",\"blocks_before\":" << f.blocks.size()
      << ",\"blocks_after\":" << r.out.blocks.size()
      << ",\"insts_before\":" << r.insts_before
      << ",\"insts_after\":" << r.insts_after
      << ",\"folded_consts\":" << r.folded_consts
      << ",\"removed_blocks\":" << r.removed_blocks
      << ",\"removed_insts\":" << r.removed_insts << "}\n";
    std::cout << o.str();
    return 0;
}

static int cmd_run(const std::string& inpath, const std::vector<std::string>& argstrs) {
    Func f;
    if (!load_func(inpath, f)) { print_invalid(); return 1; }
    if (argstrs.size() != f.params.size()) { print_invalid(); return 1; }
    std::vector<int64_t> args;
    for (const auto& a : argstrs) {
        int64_t v;
        if (!parse_i64(a, v)) { print_invalid(); return 1; }
        args.push_back(v);
    }
    RunResult rr = interpret(f, args, 2000000ULL);
    if (rr.trap || !rr.ok) {
        std::cout << "{\"ok\":false,\"error\":\"TRAP\"}\n";
        return 1;
    }
    char hex[17];
    std::snprintf(hex, sizeof(hex), "%016llx",
                  static_cast<unsigned long long>(rr.store_hash));
    std::ostringstream o;
    o << "{\"op\":\"run\",\"ok\":true,\"return\":" << rr.ret
      << ",\"steps\":" << rr.steps
      << ",\"stores\":" << rr.stores
      << ",\"store_hash\":\"" << hex << "\"}\n";
    std::cout << o.str();
    return 0;
}

static int usage() {
    print_invalid();
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    if (argc < 2) return usage();
    std::string cmd = argv[1];
    if (cmd == "opt") {
        if (argc != 4) return usage();
        return cmd_opt(argv[2], argv[3]);
    }
    if (cmd == "run") {
        if (argc < 3) return usage();
        std::vector<std::string> args;
        for (int i = 3; i < argc; ++i) args.push_back(argv[i]);
        return cmd_run(argv[2], args);
    }
    if (cmd == "bench") {
        return run_bench();
    }
    return usage();
}

