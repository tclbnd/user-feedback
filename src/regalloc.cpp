#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <numeric>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#include <sys/resource.h>

namespace {
using Word = std::uint64_t;
using Mask = std::uint32_t;

int first_bit(Word value) {
    int bit = 0;
    for (int shift : {32, 16, 8, 4, 2, 1}) {
        const Word lower = (Word{1} << shift) - 1;
        if ((value & lower) == 0) {
            value >>= shift;
            bit += shift;
        }
    }
    return bit;
}

class Bits {
public:
    explicit Bits(int size) : words_((size + 63) / 64) {}

    void set(int n) { words_[n / 64] |= Word{1} << (n % 64); }
    void reset(int n) { words_[n / 64] &= ~(Word{1} << (n % 64)); }
    bool has(int n) const { return (words_[n / 64] >> (n % 64)) & 1; }
    bool operator==(const Bits& other) const { return words_ == other.words_; }

    void unite(const Bits& other) {
        for (std::size_t i = 0; i < words_.size(); ++i) words_[i] |= other.words_[i];
    }
    void subtract(const Bits& other) {
        for (std::size_t i = 0; i < words_.size(); ++i) words_[i] &= ~other.words_[i];
    }
    template<class Visitor>
    void each(Visitor visit) const {
        for (std::size_t i = 0; i < words_.size(); ++i) {
            for (Word bits = words_[i]; bits; bits &= bits - 1) {
                visit(static_cast<int>(i * 64) + first_bit(bits));
            }
        }
    }

private:
    std::vector<Word> words_;
};

enum class Op { Const, Mov, Add, Sub, Mul, Xor, And, Or, Shl, Shr, Ult,
                Print, Call, Jmp, Br, Ret, Load, Store };

constexpr std::array<std::string_view, 18> spellings = {
    "CONST", "MOV", "ADD", "SUB", "MUL", "XOR", "AND", "OR", "SHL", "SHR", "ULT",
    "PRINT", "CALL", "JMP", "BR", "RET", "LOAD", "STORE"
};

bool binary(Op op) { return op >= Op::Add && op <= Op::Ult; }
bool terminal(Op op) { return op == Op::Jmp || op == Op::Br || op == Op::Ret; }

struct Instruction {
    Op op;
    int dst = -1;
    int lhs = -1;
    int rhs = -1;
    int target = -1;
    int otherwise = -1;
    Word immediate = 0;

    template<class Visitor>
    void uses(Visitor visit) const {
        if (lhs >= 0) visit(lhs);
        if (rhs >= 0) visit(rhs);
    }

    template<class Visitor>
    void defs(Visitor visit) const {
        if (dst >= 0) visit(dst);
        if (op == Op::Call) {
            for (Word mask = immediate & ~Word{1}; mask; mask &= mask - 1) {
                visit(first_bit(mask));
            }
        }
    }
};

struct Block {
    std::string name;
    std::vector<Instruction> code;
    std::vector<int> successors;
};

struct Input {
    int index;
    Word value;
    bool stack = false;
};

struct Program {
    explicit Program(int count) : k(count) {
        for (int i = 0; i < k; ++i) add_register("R" + std::to_string(i), false);
    }

    int add_register(std::string name, bool temp) {
        const int id = static_cast<int>(names.size());
        ids.emplace(name, id);
        names.push_back(std::move(name));
        temporary.push_back(temp);
        return id;
    }

    int fresh_temp() {
        std::string name;
        do {
            name = "_spill_" + std::to_string(next_temp++);
        } while (ids.count(name));
        return add_register(std::move(name), true);
    }

    int k;
    int slots = 0;
    int next_temp = 0;
    std::vector<std::string> names;
    std::unordered_map<std::string, int> ids;
    std::vector<bool> temporary;
    std::vector<Input> inputs;
    std::vector<Block> blocks;
};

bool identifier(std::string_view s) {
    const auto letter = [](char c) {
        return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_';
    };
    return !s.empty() && letter(s.front()) &&
           std::all_of(s.begin() + 1, s.end(), [&](char c) {
               return letter(c) || (c >= '0' && c <= '9');
           });
}

Word number(std::string_view s, bool allow_negative = false) {
    const bool negative = allow_negative && !s.empty() && s.front() == '-';
    if (negative) s = s.substr(1);
    int base = 10;
    if (s.size() >= 2 && (s.substr(0, 2) == "0x" || s.substr(0, 2) == "0X")) {
        base = 16;
        s = s.substr(2);
    }
    Word result = 0;
    const auto end = s.data() + s.size();
    const auto converted = std::from_chars(s.data(), end, result, base);
    if (converted.ec != std::errc{} || converted.ptr != end ||
        (negative && result > (Word{1} << 63))) {
        throw std::runtime_error("invalid integer");
    }
    return negative ? Word{0} - result : result;
}

Program parse(std::istream& in, int k) {
    Program program(k);
    std::unordered_map<std::string, int> labels;
    std::vector<std::string> label_names;
    std::vector<int> label_blocks;
    std::set<int> inputs;
    const auto label = [&](const std::string& name) {
        if (!identifier(name)) throw std::runtime_error("invalid block name");
        const auto found = labels.find(name);
        if (found != labels.end()) return found->second;
        const int id = static_cast<int>(label_names.size());
        labels.emplace(name, id);
        label_names.push_back(name);
        label_blocks.push_back(-1);
        return id;
    };
    const auto reg = [&](const std::string& name) {
        const auto found = program.ids.find(name);
        if (found != program.ids.end()) return found->second;
        if (!identifier(name) || (name.front() >= 'A' && name.front() <= 'Z')) {
            throw std::runtime_error("invalid or unavailable register " + name);
        }
        return program.add_register(name, false);
    };

    std::string line;
    int lineno = 0;
    while (std::getline(in, line)) {
        ++lineno;
        const auto comment = line.find('#');
        if (comment != std::string::npos) line.resize(comment);
        std::istringstream tokens(line);
        std::string keyword;
        if (!(tokens >> keyword)) continue;
        std::vector<std::string> args;
        for (std::string arg; tokens >> arg;) args.push_back(std::move(arg));
        try {
            const auto arity = [&](std::size_t n) {
                if (args.size() != n) throw std::runtime_error("wrong operand count for " + keyword);
            };
            if (keyword == "INPUT") {
                arity(2);
                if (!program.blocks.empty()) throw std::runtime_error("INPUT must precede the entry");
                const int id = reg(args[0]);
                if (!inputs.insert(id).second) throw std::runtime_error("repeated INPUT");
                program.inputs.push_back({id, number(args[1], true)});
                continue;
            }
            if (keyword == "BLOCK") {
                arity(1);
                const int id = label(args[0]);
                if (label_blocks[id] >= 0) throw std::runtime_error("duplicate block");
                label_blocks[id] = static_cast<int>(program.blocks.size());
                program.blocks.push_back({args[0], {}, {}});
                continue;
            }
            if (program.blocks.empty()) throw std::runtime_error("instruction before first block");
            auto& code = program.blocks.back().code;
            if (!code.empty() && terminal(code.back().op)) {
                throw std::runtime_error("instruction after terminator");
            }
            const auto at = std::find(spellings.begin(), spellings.end(), keyword);
            if (at >= spellings.begin() + static_cast<int>(Op::Load)) {
                throw std::runtime_error("unknown source opcode " + keyword);
            }
            Instruction ins{static_cast<Op>(at - spellings.begin())};
            if (binary(ins.op)) {
                arity(3);
                ins.dst = reg(args[0]);
                ins.lhs = reg(args[1]);
                ins.rhs = reg(args[2]);
            } else {
                switch (ins.op) {
                case Op::Const:
                    arity(2);
                    ins.dst = reg(args[0]);
                    ins.immediate = number(args[1], true);
                    break;
                case Op::Mov:
                    arity(2);
                    ins.dst = reg(args[0]);
                    ins.lhs = reg(args[1]);
                    break;
                case Op::Call:
                    arity(1);
                    ins.dst = ins.lhs = 0;
                    ins.immediate = number(args[0]);
                    if (ins.immediate >> k) throw std::runtime_error("CALL mask exceeds register file");
                    break;
                case Op::Br:
                    arity(3);
                    ins.lhs = reg(args[0]);
                    ins.target = label(args[1]);
                    ins.otherwise = label(args[2]);
                    break;
                case Op::Jmp:
                    arity(1);
                    ins.target = label(args[0]);
                    break;
                case Op::Print:
                case Op::Ret:
                    arity(1);
                    ins.lhs = reg(args[0]);
                    break;
                default:
                    throw std::logic_error("unrecognized instruction");
                }
            }
            code.push_back(ins);
        } catch (const std::exception& error) {
            throw std::runtime_error("line " + std::to_string(lineno) + ": " + error.what());
        }
    }
    if (program.blocks.empty()) throw std::runtime_error("no entry block");
    for (auto& block : program.blocks) {
        if (block.code.empty() || !terminal(block.code.back().op)) {
            throw std::runtime_error("missing terminator in " + block.name);
        }
        auto& ins = block.code.back();
        for (int* target : {&ins.target, &ins.otherwise}) {
            if (*target < 0) continue;
            if (label_blocks[*target] < 0) {
                throw std::runtime_error("unknown target " + label_names[*target]);
            }
            *target = label_blocks[*target];
            if (block.successors.empty() || block.successors.front() != *target) {
                block.successors.push_back(*target);
            }
        }
    }
    return program;
}

struct Trace {
    std::vector<Word> output;
    Word result = 0;

    bool operator==(const Trace& other) const {
        return result == other.result && output == other.output;
    }
};

Word call_value(Word value) {
    value ^= value >> 27;
    value *= UINT64_C(0x9e3779b97f4a7c15);
    return value ^ (value >> 31);
}

Trace execute(const Program& program) {
    struct Cell {
        Word value = 0;
        bool known = false;
    };
    std::vector<Cell> regs(program.names.size()), stack(program.slots);
    for (const Input& input : program.inputs) {
        (input.stack ? stack : regs)[input.index] = {input.value, true};
    }
    const auto read = [&](int id) -> Word {
        if (!regs[id].known) throw std::runtime_error("undefined register " + program.names[id]);
        return regs[id].value;
    };
    Trace trace;
    int block = 0;
    int steps = 0;
    while (true) {
        for (const Instruction& ins : program.blocks[block].code) {
            if (++steps > 1000000) throw std::runtime_error("execution step limit");
            Word value = 0;
            switch (ins.op) {
            case Op::Const: value = ins.immediate; break;
            case Op::Mov: value = read(ins.lhs); break;
            case Op::Add: value = read(ins.lhs) + read(ins.rhs); break;
            case Op::Sub: value = read(ins.lhs) - read(ins.rhs); break;
            case Op::Mul: value = read(ins.lhs) * read(ins.rhs); break;
            case Op::Xor: value = read(ins.lhs) ^ read(ins.rhs); break;
            case Op::And: value = read(ins.lhs) & read(ins.rhs); break;
            case Op::Or: value = read(ins.lhs) | read(ins.rhs); break;
            case Op::Shl: value = read(ins.lhs) << (read(ins.rhs) & 63); break;
            case Op::Shr: value = read(ins.lhs) >> (read(ins.rhs) & 63); break;
            case Op::Ult: value = read(ins.lhs) < read(ins.rhs); break;
            case Op::Print: trace.output.push_back(read(ins.lhs)); break;
            case Op::Call:
                value = call_value(read(0));
                ins.defs([&](int id) { regs[id].known = false; });
                break;
            case Op::Jmp: block = ins.target; break;
            case Op::Br: block = read(ins.lhs) ? ins.target : ins.otherwise; break;
            case Op::Ret:
                trace.result = read(ins.lhs);
                return trace;
            case Op::Load:
                if (!stack[ins.immediate].known) throw std::runtime_error("uninitialized stack slot");
                value = stack[ins.immediate].value;
                break;
            case Op::Store: stack[ins.immediate] = {read(ins.lhs), true}; break;
            }
            if (ins.dst >= 0) regs[ins.dst] = {value, true};
        }
    }
}

struct Liveness {
    std::vector<Bits> in, out;
};

Liveness liveness(const Program& program) {
    const int size = static_cast<int>(program.names.size());
    const int count = static_cast<int>(program.blocks.size());
    Liveness live{std::vector<Bits>(count, Bits(size)), std::vector<Bits>(count, Bits(size))};
    std::vector<Bits> uses(count, Bits(size)), defs(count, Bits(size));
    for (int i = 0; i < count; ++i) {
        for (const auto& ins : program.blocks[i].code) {
            ins.uses([&](int n) { if (!defs[i].has(n)) uses[i].set(n); });
            ins.defs([&](int n) { defs[i].set(n); });
        }
    }

    bool changed = true;
    while (changed) {
        changed = false;
        for (int b = count - 1; b >= 0; --b) {
            Bits out(size);
            for (int successor : program.blocks[b].successors) out.unite(live.in[successor]);
            Bits in = out;
            in.subtract(defs[b]);
            in.unite(uses[b]);
            if (!(in == live.in[b]) || !(out == live.out[b])) {
                live.in[b] = std::move(in);
                live.out[b] = std::move(out);
                changed = true;
            }
        }
    }
    return live;
}

// Weight uses and definitions in natural loops more than cold ones. Keep irreducible
// control flow legal by using the same liveness regardless of the estimated depth.
std::vector<int> block_weights(const Program& program) {
    const int count = static_cast<int>(program.blocks.size());
    std::vector<std::vector<int>> predecessors(count);
    for (int b = 0; b < count; ++b) {
        for (int s : program.blocks[b].successors) predecessors[s].push_back(b);
    }
    std::vector<int> pending{0};
    Bits reachable(count);
    reachable.set(0);
    for (std::size_t head = 0; head < pending.size(); ++head) {
        for (int s : program.blocks[pending[head]].successors) {
            if (!reachable.has(s)) {
                reachable.set(s);
                pending.push_back(s);
            }
        }
    }

    std::vector<Bits> dominators(count, reachable);
    dominators[0] = Bits(count);
    dominators[0].set(0);
    bool changed;
    do {
        changed = false;
        for (std::size_t i = 1; i < pending.size(); ++i) {
            const int b = pending[i];
            Bits missing(count);
            for (int p : predecessors[b]) {
                if (!reachable.has(p)) continue;
                Bits absent = reachable;
                absent.subtract(dominators[p]);
                missing.unite(absent);
            }
            Bits next = reachable;
            next.subtract(missing);
            next.set(b);
            if (!(next == dominators[b])) {
                dominators[b] = std::move(next);
                changed = true;
            }
        }
    } while (changed);

    std::vector<int> weights(count, 1);
    std::vector<std::vector<int>> latches(count);
    for (int b : pending) {
        for (int s : program.blocks[b].successors) {
            if (dominators[b].has(s)) latches[s].push_back(b);
        }
    }
    for (int header = 0; header < count; ++header) {
        if (latches[header].empty()) continue;
        Bits loop(count);
        loop.set(header);
        auto work = std::move(latches[header]);
        while (!work.empty()) {
            const int b = work.back();
            work.pop_back();
            if (loop.has(b)) continue;
            loop.set(b);
            for (int p : predecessors[b]) {
                if (reachable.has(p)) work.push_back(p);
            }
        }
        loop.each([&](int b) { weights[b] = std::min(1000, weights[b] * 10); });
    }
    return weights;
}

enum class MoveState { Ready, Done };

struct Move {
    int dst;
    int src;
    MoveState state = MoveState::Ready;
};

struct Graph {
    explicit Graph(int count) : edges(count), membership(count, Bits(count)),
                                incident(count), cost(count), present(count) {}

    bool add_edge(int a, int b) {
        if (a == b || contains(a, b)) return false;
        edges[a].push_back(b);
        edges[b].push_back(a);
        membership[a].set(b);
        membership[b].set(a);
        return true;
    }

    bool contains(int a, int b) const { return membership[a].has(b); }

    void add_move(int dst, int src) {
        const int id = static_cast<int>(moves.size());
        incident[dst].push_back(id);
        incident[src].push_back(id);
        moves.push_back({dst, src});
    }

    std::vector<std::vector<int>> edges;
    std::vector<Bits> membership;
    std::vector<Move> moves;
    std::vector<std::vector<int>> incident;
    std::vector<double> cost;
    std::vector<bool> present;
};

Graph build_graph(const Program& program, const Liveness& live, const std::vector<int>& weights) {
    Graph graph(static_cast<int>(program.names.size()));
    for (int n = 0; n < program.k; ++n) graph.present[n] = true;
    for (std::size_t b = 0; b < program.blocks.size(); ++b) {
        Bits now = live.out[b];
        const auto& code = program.blocks[b].code;
        const auto charge = [&](int n) {
            graph.cost[n] += weights[b];
            graph.present[n] = true;
        };
        for (auto it = code.rbegin(); it != code.rend(); ++it) {
            const auto& ins = *it;
            const bool move = ins.op == Op::Mov;
            if (move && ins.dst != ins.lhs) graph.add_move(ins.dst, ins.lhs);
            // Every definition interferes with the values live across it. CALL in
            // particular invalidates each masked physical register, not only R0.
            ins.defs([&](int n) {
                charge(n);
                now.each([&](int other) {
                    if (!move || other != ins.lhs) graph.add_edge(n, other);
                });
                now.reset(n);
            });
            ins.uses([&](int n) {
                charge(n);
                now.set(n);
            });
        }
    }

    // Entry bindings are simultaneous, including pinned physical incoming values.
    std::vector<int> entry;
    for (const auto& input : program.inputs) {
        if (input.stack || !live.in.front().has(input.index)) continue;
        for (int earlier : entry) graph.add_edge(input.index, earlier);
        entry.push_back(input.index);
        graph.present[input.index] = true;
        graph.cost[input.index] += 1;
    }
    // Anything else live at the entry point coexists with the incoming bindings.
    live.in.front().each([&](int other) {
        for (int input : entry) graph.add_edge(input, other);
    });
    return graph;
}

class Coloring {
public:
    Coloring(Graph graph, const Program& program)
        : graph_(std::move(graph)), program_(program), size_(static_cast<int>(graph_.edges.size())),
          k_(program.k), degree_(size_), alias_(size_), removed_(size_) {
        std::iota(alias_.begin(), alias_.end(), 0);
        for (int i = 0; i < size_; ++i) degree_[i] = static_cast<int>(graph_.edges[i].size());
        for (std::size_t m = 0; m < graph_.moves.size(); ++m) ready_.insert(static_cast<int>(m));
        for (int n = k_; n < size_; ++n) place(n);
    }

    std::vector<int> run() {
        while (true) {
            if (!simplify_.empty()) {
                simplify(*simplify_.begin());
            } else if (!ready_.empty()) {
                coalesce(*ready_.begin());
            } else if (!freeze_.empty()) {
                freeze_moves(*freeze_.begin());
            } else if (!spill_.empty()) {
                const int n = spill_candidate();
                freeze_moves(n);
                simplify(n);
            } else {
                break;
            }
        }

        std::vector<int> colors(size_, -1);
        std::iota(colors.begin(), colors.begin() + k_, 0);
        const Mask all = static_cast<Mask>((Word{1} << k_) - 1);
        for (auto it = stack_.rbegin(); it != stack_.rend(); ++it) {
            const int n = *it;
            Mask available = all;
            for (int other : graph_.edges[n]) {
                const int color = colors[representative(other)];
                if (color >= 0) available &= ~(Mask{1} << color);
            }
            if (available) colors[n] = preferred_color(n, available, colors);
        }
        for (int n = k_; n < size_; ++n) {
            if (graph_.present[n]) colors[n] = colors[representative(n)];
        }
        return colors;
    }

private:
    bool precolored(int n) const { return n < k_; }
    bool high(int n) const { return precolored(n) || degree_[n] >= k_; }

    int representative(int n) {
        while (alias_[n] != n) {
            alias_[n] = alias_[alias_[n]];
            n = alias_[n];
        }
        return n;
    }

    void clear_node(int n) {
        simplify_.erase(n);
        freeze_.erase(n);
        spill_.erase(n);
    }

    void place(int n) {
        if (precolored(n) || removed_[n] || !graph_.present[n]) return;
        clear_node(n);
        if (high(n)) {
            spill_.insert(n);
        } else {
            const auto active = [&](int id) { return graph_.moves[id].state != MoveState::Done; };
            const auto& moves = graph_.incident[n];
            (std::any_of(moves.begin(), moves.end(), active) ? freeze_ : simplify_).insert(n);
        }
    }

    void decrement(int n) {
        if (!precolored(n) && degree_[n]-- == k_) place(n);
    }

    void simplify(int n) {
        clear_node(n);
        removed_[n] = true;
        stack_.push_back(n);
        for (int other : graph_.edges[n]) {
            if (!removed_[other]) decrement(other);
        }
    }

    void combine(int u, int v) {
        clear_node(v);
        removed_[v] = true;
        alias_[v] = u;
        graph_.cost[u] += graph_.cost[v];
        auto& moves = graph_.incident[u];
        const auto& other_moves = graph_.incident[v];
        moves.insert(moves.end(), other_moves.begin(), other_moves.end());
        for (int t : graph_.edges[v]) {
            if (removed_[t]) continue;
            if (graph_.add_edge(t, u)) {
                if (!precolored(t)) ++degree_[t];
                if (!precolored(u)) ++degree_[u];
            }
            decrement(t);
        }
        place(u);
    }

    // Conservative coalescing: George when one side is pinned to a physical
    // register, Briggs otherwise. Merging without these checks can push the
    // combined node to degree k and turn a colorable graph into spilling.
    bool coalescible(int u, int v) {
        if (precolored(u)) {
            for (int t : graph_.edges[v]) {
                if (removed_[t]) continue;
                const int tr = representative(t);
                if (tr == u || graph_.contains(tr, u)) continue;
                if (precolored(tr) || degree_[tr] >= k_) return false;
            }
            return true;
        }
        Bits seen(size_);
        int significant = 0;
        for (int endpoint : {u, v}) {
            for (int t : graph_.edges[endpoint]) {
                if (removed_[t]) continue;
                const int tr = representative(t);
                if (tr == u || tr == v || seen.has(tr)) continue;
                seen.set(tr);
                if (precolored(tr) || degree_[tr] >= k_) ++significant;
            }
        }
        return significant < k_;
    }

    void coalesce(int id) {
        ready_.erase(id);
        auto& move = graph_.moves[id];
        int u = representative(move.dst);
        int v = representative(move.src);
        if (precolored(v)) std::swap(u, v);
        move.state = MoveState::Done;
        if (u == v) {
            place(u);
        } else if (precolored(v) || graph_.contains(u, v) ||
                   program_.temporary[u] || program_.temporary[v] ||
                   !coalescible(u, v)) {
            place(u);
            place(v);
        } else {
            combine(u, v);
        }
    }

    void freeze_moves(int n) {
        for (int id : graph_.incident[n]) {
            auto& move = graph_.moves[id];
            if (move.state == MoveState::Done) continue;
            move.state = MoveState::Done;
            ready_.erase(id);
            const int dst = representative(move.dst);
            const int src = representative(move.src);
            place(n == dst ? src : dst);
        }
        place(n);
    }

    int spill_candidate() const {
        int best = *spill_.begin();
        for (int n : spill_) {
            if (program_.temporary[n] != program_.temporary[best]) {
                if (!program_.temporary[n]) best = n;
            } else if (graph_.cost[n] / degree_[n] < graph_.cost[best] / degree_[best]) {
                best = n;
            }
        }
        return best;
    }

    int preferred_color(int n, Mask available, const std::vector<int>& colors) {
        for (int id : graph_.incident[n]) {
            const auto& move = graph_.moves[id];
            const int dst = representative(move.dst);
            const int src = representative(move.src);
            const int other = colors[dst == n ? src : dst];
            if (other >= 0 && (available & (Mask{1} << other))) return other;
        }
        return first_bit(available);
    }

    Graph graph_;
    const Program& program_;
    int size_;
    int k_;
    std::vector<int> degree_, alias_, stack_;
    std::vector<bool> removed_;
    std::set<int> simplify_, freeze_, spill_, ready_;
};

void rewrite(Program& program, const std::vector<int>& spilled) {
    std::vector<int> slots(program.names.size(), -1);
    for (int id : spilled) slots[id] = program.slots++;
    const auto slot_of = [&](int id) {
        return id < 0 ? -1 : slots[id];
    };

    for (auto& input : program.inputs) {
        if (input.stack || slot_of(input.index) < 0) continue;
        input.index = slots[input.index];
        input.stack = true;
    }
    for (auto& block : program.blocks) {
        std::vector<Instruction> code;
        code.reserve(block.code.size());
        for (auto ins : block.code) {
            const int old_lhs = ins.lhs;
            const int old_rhs = ins.rhs;
            const auto reload = [&](int id) {
                if (slot_of(id) < 0) return id;
                const int temp = program.fresh_temp();
                Instruction load{Op::Load};
                load.dst = temp;
                load.immediate = static_cast<Word>(slots[id]);
                code.push_back(load);
                return temp;
            };
            ins.lhs = reload(old_lhs);
            ins.rhs = old_rhs == old_lhs ? ins.lhs : reload(old_rhs);
            const int destination_slot = slot_of(ins.dst);
            if (destination_slot >= 0) {
                if (ins.dst == old_lhs) {
                    ins.dst = ins.lhs;
                } else if (ins.dst == old_rhs) {
                    ins.dst = ins.rhs;
                } else {
                    ins.dst = program.fresh_temp();
                }
            }
            code.push_back(ins);
            if (destination_slot >= 0) {
                Instruction store{Op::Store};
                store.lhs = ins.dst;
                store.immediate = static_cast<Word>(destination_slot);
                code.push_back(store);
            }
        }
        block.code = std::move(code);
    }
}

struct Statistics {
    int instructions_before = 0;
    int instructions_after = 0;
    int moves_before = 0;
    int moves_removed = 0;
    int spills = 0;
    int spill_rounds = 0;
    int loads = 0;
    int stores = 0;

    void add(const Statistics& other) {
        instructions_before += other.instructions_before;
        instructions_after += other.instructions_after;
        moves_before += other.moves_before;
        moves_removed += other.moves_removed;
        spills += other.spills;
        spill_rounds += other.spill_rounds;
        loads += other.loads;
        stores += other.stores;
    }
};

struct Allocation {
    Program rewritten;
    Program physical;
    std::vector<int> colors;
    Statistics stats;
    bool conflict_free;
};

bool verify_colors(const Graph& graph, const Program& program, const std::vector<int>& colors) {
    for (std::size_t n = 0; n < colors.size(); ++n) {
        if (!graph.present[n]) continue;
        const int color = colors[n];
        if (color < 0 || color >= program.k ||
            (n < static_cast<std::size_t>(program.k) && color != static_cast<int>(n))) return false;
        for (int neighbor : graph.edges[n]) {
            if (colors[neighbor] == color) return false;
        }
    }
    return true;
}

Allocation allocate(Program program) {
    Statistics stats;
    for (const auto& block : program.blocks) {
        stats.instructions_before += static_cast<int>(block.code.size());
        for (const auto& ins : block.code) stats.moves_before += ins.op == Op::Mov;
    }
    const auto weights = block_weights(program);
    std::vector<int> colors;
    bool conflict_free = false;
    while (true) {
        const auto live = liveness(program);
        program.inputs.erase(std::remove_if(program.inputs.begin(), program.inputs.end(),
            [&](const Input& in) { return !in.stack && !live.in.front().has(in.index); }),
            program.inputs.end());
        const auto graph = build_graph(program, live, weights);
        colors = Coloring(graph, program).run();
        std::vector<int> spilled;
        bool blocked_temp = false;
        for (std::size_t n = program.k; n < colors.size(); ++n) {
            if (!graph.present[n] || colors[n] >= 0) continue;
            if (program.temporary[n]) {
                blocked_temp = true;
            } else {
                spilled.push_back(static_cast<int>(n));
            }
        }

        if (spilled.empty()) {
            if (blocked_temp) {
                // Only short spill temporaries remain uncolored: one instruction
                // and its pinned live values exceed the register file.
                throw std::runtime_error("register pressure exceeds the register file");
            }
            conflict_free = verify_colors(graph, program, colors);
            break;
        }
        rewrite(program, spilled);
        ++stats.spill_rounds;
    }

    Program physical(program.k);
    physical.slots = program.slots;
    for (auto input : program.inputs) {
        if (!input.stack) input.index = colors.at(input.index);
        physical.inputs.push_back(input);
    }
    for (const auto& block : program.blocks) {
        Block lowered{block.name, {}, block.successors};
        lowered.code.reserve(block.code.size());
        for (auto ins : block.code) {
            if (ins.dst >= 0) ins.dst = colors[ins.dst];
            if (ins.lhs >= 0) ins.lhs = colors[ins.lhs];
            if (ins.rhs >= 0) ins.rhs = colors[ins.rhs];
            if (ins.op == Op::Mov && ins.dst == ins.lhs) {
                ++stats.moves_removed;
                continue;
            }
            stats.loads += ins.op == Op::Load;
            stats.stores += ins.op == Op::Store;
            ++stats.instructions_after;
            lowered.code.push_back(ins);
        }
        physical.blocks.push_back(std::move(lowered));
    }
    stats.spills = physical.slots;
    return {std::move(program), std::move(physical), std::move(colors), stats, conflict_free};
}

std::string print_ir(const Program& program) {
    std::ostringstream out;
    const auto& name = program.names;
    for (const auto& input : program.inputs) {
        out << "INPUT " << (input.stack ? "S" + std::to_string(input.index) : name[input.index])
            << ' ' << input.value << '\n';
    }
    for (const auto& block : program.blocks) {
        out << "BLOCK " << block.name << '\n';
        for (const auto& ins : block.code) {
            out << spellings[static_cast<int>(ins.op)];
            if (ins.op != Op::Call) {
                for (int id : {ins.dst, ins.lhs, ins.rhs}) {
                    if (id >= 0) out << ' ' << name[id];
                }
            }
            if (ins.op == Op::Const || ins.op == Op::Call) out << ' ' << ins.immediate;
            if (ins.op == Op::Load || ins.op == Op::Store) out << " S" << ins.immediate;
            for (int target : {ins.target, ins.otherwise}) {
                if (target >= 0) out << ' ' << program.blocks[target].name;
            }
            out << '\n';
        }
    }
    return out.str();
}

void json_string(std::ostream& out, std::string_view value) {
    out << '"';
    for (char c : value) {
        if (c == '\n') out << "\\n";
        else if (c == '"' || c == '\\') out << '\\' << c;
        else out << c;
    }
    out << '"';
}

void json_trace(std::ostream& out, const Trace& trace) {
    out << "{\"outputs\":[";
    const char* separator = "";
    for (Word value : trace.output) {
        out << separator << value;
        separator = ",";
    }
    out << "],\"return\":" << trace.result << '}';
}

void json_stats(std::ostream& out, const Statistics& stats) {
    const double rate = stats.moves_before
        ? static_cast<double>(stats.moves_removed) / stats.moves_before : 1.0;
    out << "\"instructions_before\":" << stats.instructions_before
        << ",\"instructions_after\":" << stats.instructions_after
        << ",\"moves_before\":" << stats.moves_before
        << ",\"moves_removed\":" << stats.moves_removed
        << ",\"move_removal_rate\":" << rate
        << ",\"spills\":" << stats.spills
        << ",\"spill_rounds\":" << stats.spill_rounds
        << ",\"loads\":" << stats.loads
        << ",\"stores\":" << stats.stores;
}

int run_file(const char* filename, int k, bool emit) {
    std::ifstream source(filename);
    if (!source) throw std::runtime_error("cannot open input");
    auto program = parse(source, k);
    const auto original = execute(program);
    const auto result = allocate(std::move(program));
    Trace lowered;
    bool executed = true;
    try {
        lowered = execute(result.physical);
    } catch (const std::runtime_error& error) {
        executed = false;
        std::cerr << "allocated execution: " << error.what() << '\n';
    }
    const bool equivalent = executed && original == lowered;
    const bool ok = equivalent && result.conflict_free;
    std::cout << "{\"ok\":" << ok << ",\"k\":" << k << ",\"equivalent\":" << equivalent
              << ",\"conflict_free\":" << result.conflict_free << ',';
    json_stats(std::cout, result.stats);
    std::cout << ",\"original\":";
    json_trace(std::cout, original);
    std::cout << ",\"allocated\":";
    if (executed) json_trace(std::cout, lowered);
    else std::cout << "null";
    if (emit) {
        std::cout << ",\"rewritten_ir\":";
        json_string(std::cout, print_ir(result.rewritten));
        std::cout << ",\"allocated_ir\":";
        json_string(std::cout, print_ir(result.physical));
        std::cout << ",\"colors\":{";
        const char* separator = "";
        for (std::size_t n = 0; n < result.colors.size(); ++n) {
            if (result.colors[n] < 0) continue;
            std::cout << separator;
            json_string(std::cout, result.rewritten.names[n]);
            std::cout << ':' << result.colors[n];
            separator = ",";
        }
        std::cout << '}';
    }
    std::cout << "}\n";
    return ok ? 0 : 1;
}

Program benchmark_program(int seed, int k) {
    std::ostringstream out;
    const int pressure = 18 + seed % 7;
    const Word all = (Word{1} << k) - 1;
    const Word clobbers = seed % 13 == 0 ? all : (Word(seed * 29 + 6) & all) | 1;
    out << "INPUT R0 " << seed * 7 + 19
        << "\nBLOCK entry\nCONST one 1\nCONST outer " << 2 + seed % 3
        << "\nMOV sum R0\n";
    for (int i = 0; i < pressure; ++i) {
        out << "CONST key" << i << ' ' << 13 + (seed + 3) * (i + 5) << '\n';
    }
    out << "JMP outer_head\nBLOCK outer_head\nCONST middle " << 2 + (seed / 3) % 3
        << "\nJMP middle_head\nBLOCK middle_head\nCONST inner " << 2 + (seed / 9) % 3
        << "\nJMP inner_head\nBLOCK inner_head\nCONST tile " << 2 + (seed / 27) % 2
        << "\nJMP tile_head\nBLOCK tile_head\nAND flag tile one\nBR flag odd even"
        << "\nBLOCK odd\nADD arg sum outer\nJMP invoke\nBLOCK even\nXOR arg sum middle"
        << "\nJMP invoke\nBLOCK invoke\nMOV R0 arg\nCALL "
        << clobbers
        << "\nMOV call_result R0\nMOV previous call_result\n"
        << "ADD call_result call_result one\nXOR mixed previous call_result\n";
    for (int i = 0; i < pressure; ++i) {
        if (i < 10) out << "MOV cp" << i << "a key" << i << "\nMOV cp" << i << "b cp" << i << "a\n";
        out << "MOV acc" << i << ' ';
        if (i == 0) out << "mixed";
        else out << "mix" << i - 1;
        out << '\n' << ((i + seed) % 3 == 0 ? "ADD" : "XOR") << " val" << i << " acc" << i;
        if (i < 10) out << " cp" << i << 'b';
        else out << " key" << i;
        out << "\nSHL shifted" << i << " val" << i << " one"
            << "\nXOR mix" << i << " val" << i << " shifted" << i << '\n';
    }
    out << "MOV sum mix" << pressure - 1
        << "\nSUB tile tile one\nBR tile tile_head inner_latch"
        << "\nBLOCK inner_latch"
        << "\nSUB inner inner one\nBR inner inner_head middle_latch"
        << "\nBLOCK middle_latch\nSUB middle middle one\nBR middle middle_head outer_latch"
        << "\nBLOCK outer_latch\nPRINT sum\nSUB outer outer one\nBR outer outer_head finish"
        << "\nBLOCK finish\nMOV R0 sum\nRET R0\n";
    std::istringstream input(out.str());
    return parse(input, k);
}

Word peak_rss_bytes() {
    struct rusage usage {};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage failed");
#ifdef __APPLE__
    return static_cast<Word>(usage.ru_maxrss);
#else
    return static_cast<Word>(usage.ru_maxrss) * 1024;
#endif
}

int benchmark() {
    constexpr int count = 200;
    const auto begin = std::chrono::steady_clock::now();
    Statistics total;
    std::array<int, 5> by_k{};
    int equivalent = 0;
    int conflict_free = 0;
    for (int seed = 0; seed < count; ++seed) {
        const int k = 4 + seed % 5;
        auto program = benchmark_program(seed, k);
        const auto reference = execute(program);
        const auto result = allocate(std::move(program));
        try {
            equivalent += reference == execute(result.physical);
        } catch (const std::runtime_error&) {
            // The remaining functions still contribute their measurements.
        }
        conflict_free += result.conflict_free;
        total.add(result.stats);
        ++by_k[k - 4];
    }
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - begin).count();
    const auto rss = peak_rss_bytes();
    const bool ok = equivalent == count && conflict_free == count && seconds <= 0.65 &&
                    rss <= 64 * 1024 * 1024 && total.moves_removed * 5 >= total.moves_before * 3;
    std::cout << "{\"ok\":" << ok << ",\"functions\":" << count
              << ",\"equivalent_functions\":" << equivalent
              << ",\"conflict_free_functions\":" << conflict_free << ",\"by_k\":[";
    for (std::size_t i = 0; i < by_k.size(); ++i) {
        if (i) std::cout << ',';
        std::cout << by_k[i];
    }
    std::cout << "],";
    json_stats(std::cout, total);
    std::cout << ",\"seconds\":" << seconds << ",\"peak_rss_bytes\":" << rss << "}\n";
    return ok ? 0 : 1;
}
} // namespace

int main(int argc, char* argv[]) {
    std::cout << std::boolalpha << std::setprecision(10);
    try {
        if (argc == 2 && std::string_view(argv[1]) == "bench") return benchmark();
        if ((argc == 5 || argc == 6) && std::string_view(argv[1]) == "run" &&
            std::string_view(argv[3]) == "--k" && (argc == 5 || std::string_view(argv[5]) == "--emit")) {
            const Word k = number(argv[4]);
            if (k == 0 || k > 32) throw std::runtime_error("k must be in 1..32");
            return run_file(argv[2], static_cast<int>(k), argc == 6);
        }
        std::cerr << "usage: regalloc run <prog.ir> --k <num_regs> [--emit] | regalloc bench\n";
        return 2;
    } catch (const std::exception& error) {
        std::cerr << "regalloc: " << error.what() << '\n';
        return 2;
    }
}
