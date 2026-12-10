#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <locale>
#include <memory>
#include <sstream>
#include <string>
#include <system_error>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {
constexpr uint32_t page_size = 65536;
constexpr uint32_t page_limit = 256;
constexpr uint32_t depth_limit = 256;

enum class Type { Any, I32, I64, F64 };
using Types = std::vector<Type>;

struct Value {
    Type type;
    uint64_t bits;
    bool operator==(const Value& other) const {
        return type == other.type && bits == other.bits;
    }
};
using Values = std::vector<Value>;

Value i32(uint32_t n) { return {Type::I32, n}; }

static_assert(sizeof(double) == sizeof(uint64_t) && std::numeric_limits<double>::is_iec559,
              "f64 requires IEEE binary64");

double floating(uint64_t bits) {
    double result;
    std::memcpy(&result, &bits, sizeof result);
    return result;
}

Value f64(double n) {
    if (std::isnan(n)) return {Type::F64, UINT64_C(0x7ff8000000000000)};
    uint64_t bits;
    std::memcpy(&bits, &n, sizeof bits);
    return {Type::F64, bits};
}

template<class S, class U>
S signed_integer(U value) {
    if (value <= static_cast<U>(std::numeric_limits<S>::max())) return static_cast<S>(value);
    return -1 - static_cast<S>(static_cast<U>(~value));
}

enum class Op {
    Const, Get, Set, Tee, Drop, Add, Sub, Mul, Div, Eq, Lt, Eqz,
    Load, Store, Size, Grow, Block, Loop, If, Else, End, EndFunction,
    Br, BrIf, BrTable, Return, Call, Nop, Unreachable
};

struct InputError { size_t line; const char* code; };
struct Trap { const char* code; };
struct Signature { Types in, out; };

struct Instruction {
    Op op;
    size_t line;
    Type type = Type::Any;
    uint64_t operand = 0;
    std::string callee;
    std::vector<uint32_t> depths;
    Signature signature;
    size_t end = 0;
    size_t alternate = 0;
    Instruction(Op operation, size_t location) : op(operation), line(location) {}
};

struct Function {
    std::string name;
    size_t line;
    Signature signature;
    Types locals;
    std::vector<Instruction> code;
};

struct Invocation {
    size_t line;
    std::string name;
    uint64_t budget;
    std::vector<std::string> args;
    size_t function = 0;
    Values values;
};

struct Module {
    uint32_t initial = 0, limit = 0, depth = 64;
    std::vector<uint32_t> watches;
    std::vector<Function> functions;
    std::unordered_map<std::string, size_t> names;
    std::vector<Invocation> calls;
};

using Words = std::vector<std::string>;

template<class T>
T decimal(const std::string& word, size_t line) {
    T n{};
    const char* end = word.data() + word.size();
    auto parsed = std::from_chars(word.data(), end, n);
    if (parsed.ec != std::errc{} || parsed.ptr != end) throw InputError{line, "literal"};
    return n;
}

Type read_type(const std::string& word, size_t line) {
    if (word == "i32") return Type::I32;
    if (word == "i64") return Type::I64;
    if (word == "f64") return Type::F64;
    throw InputError{line, "type_name"};
}

Types read_types(const Words& words, size_t first, size_t last, size_t line) {
    if (first == last) throw InputError{line, "syntax"};
    if (last == first + 1 && words[first] == "-") return {};
    Types types;
    for (; first < last; ++first) types.push_back(read_type(words[first], line));
    return types;
}

size_t delimiter(const Words& words, size_t first, const char* token) {
    return static_cast<size_t>(std::find(words.begin() + first, words.end(), token) - words.begin());
}

Signature read_signature(const Words& words, size_t first, size_t last, size_t line) {
    size_t arrow = delimiter(words, first, "->");
    if (arrow >= last) throw InputError{line, "syntax"};
    return {read_types(words, first, arrow, line), read_types(words, arrow + 1, last, line)};
}

Value literal(Type type, const std::string& word, size_t line) {
    if (type == Type::I32) return i32(static_cast<uint32_t>(decimal<int32_t>(word, line)));
    if (type == Type::I64) return {type, static_cast<uint64_t>(decimal<int64_t>(word, line))};
    std::istringstream input(word);
    input.imbue(std::locale::classic());
    double n = 0.0;
    if (!(input >> n) || !input.eof() || !std::isfinite(n)) throw InputError{line, "literal"};
    return f64(n);
}

void arity(const Words& words, size_t count, size_t line) {
    if (words.size() != count) throw InputError{line, "syntax"};
}

Instruction read_instruction(const Words& words, size_t line) {
    static const std::unordered_map<std::string, Op> plain{
        {"local.get", Op::Get}, {"local.set", Op::Set}, {"local.tee", Op::Tee},
        {"drop", Op::Drop}, {"memory.size", Op::Size}, {"memory.grow", Op::Grow},
        {"block", Op::Block}, {"loop", Op::Loop}, {"if", Op::If}, {"else", Op::Else},
        {"end", Op::End}, {"endfunc", Op::EndFunction}, {"br", Op::Br}, {"br_if", Op::BrIf},
        {"br_table", Op::BrTable}, {"return", Op::Return}, {"call", Op::Call},
        {"nop", Op::Nop}, {"unreachable", Op::Unreachable}
    };
    static const std::unordered_map<std::string, Op> typed{
        {"const", Op::Const}, {"add", Op::Add}, {"sub", Op::Sub}, {"mul", Op::Mul},
        {"div", Op::Div}, {"div_s", Op::Div}, {"eq", Op::Eq}, {"lt", Op::Lt},
        {"lt_s", Op::Lt}, {"eqz", Op::Eqz}, {"load", Op::Load}, {"store", Op::Store}
    };
    const std::string& name = words[0];
    auto simple = plain.find(name);
    if (simple != plain.end()) {
        Instruction ins(simple->second, line);
        switch (ins.op) {
        case Op::Block: case Op::Loop: case Op::If:
            if (words.size() != 1) ins.signature = read_signature(words, 1, words.size(), line);
            break;
        case Op::Get: case Op::Set: case Op::Tee: case Op::Br: case Op::BrIf:
            arity(words, 2, line);
            ins.operand = decimal<uint32_t>(words[1], line);
            break;
        case Op::BrTable:
            if (words.size() < 2) throw InputError{line, "syntax"};
            for (size_t i = 1; i < words.size(); ++i) ins.depths.push_back(decimal<uint32_t>(words[i], line));
            break;
        case Op::Call:
            arity(words, 2, line);
            ins.callee = words[1];
            break;
        default:
            arity(words, 1, line);
            break;
        }
        return ins;
    }
    size_t dot = name.find('.');
    if (dot == std::string::npos) throw InputError{line, "opcode"};
    std::string mnemonic = name.substr(dot + 1);
    auto operation = typed.find(mnemonic);
    if (operation == typed.end()) throw InputError{line, "opcode"};
    Instruction ins(operation->second, line);
    ins.type = read_type(name.substr(0, dot), line);
    const bool floating_op = ins.type == Type::F64;
    if ((ins.op == Op::Div && mnemonic != (floating_op ? "div" : "div_s")) ||
        (ins.op == Op::Lt && mnemonic != (floating_op ? "lt" : "lt_s")) ||
        (ins.op == Op::Eqz && floating_op)) throw InputError{line, "opcode"};
    if (ins.op == Op::Const) {
        arity(words, 2, line);
        ins.operand = literal(ins.type, words[1], line).bits;
    } else if (ins.op == Op::Load || ins.op == Op::Store) {
        arity(words, 2, line);
        ins.operand = decimal<uint32_t>(words[1], line);
    } else {
        arity(words, 1, line);
    }
    return ins;
}

Module parse(std::istream& input) {
    Module module;
    bool in_function = false, seen_memory = false, seen_depth = false;
    size_t line = 0;
    std::string text;
    while (std::getline(input, text)) {
        ++line;
        auto comment = text.find('#');
        if (comment != std::string::npos) text.resize(comment);
        std::istringstream row(text);
        row.imbue(std::locale::classic());
        Words words;
        for (std::string word; row >> word;) words.push_back(std::move(word));
        if (words.empty()) continue;
        if (in_function) {
            auto ins = read_instruction(words, line);
            in_function = ins.op != Op::EndFunction;
            module.functions.back().code.push_back(std::move(ins));
        } else if (words[0] == "func") {
            if (words.size() < 5) throw InputError{line, "syntax"};
            size_t locals = delimiter(words, 2, "locals");
            auto sig = read_signature(words, 2, locals, line);
            auto all_locals = sig.in;
            if (locals != words.size()) {
                auto extra = read_types(words, locals + 1, words.size(), line);
                all_locals.insert(all_locals.end(), extra.begin(), extra.end());
            }
            if (!module.names.emplace(words[1], module.functions.size()).second)
                throw InputError{line, "duplicate_function"};
            module.functions.push_back({words[1], line, std::move(sig), std::move(all_locals), {}});
            in_function = true;
        } else if (words[0] == "memory") {
            arity(words, 3, line);
            module.initial = decimal<uint32_t>(words[1], line);
            module.limit = decimal<uint32_t>(words[2], line);
            if (seen_memory || module.initial > module.limit || module.limit > page_limit)
                throw InputError{line, "memory_limits"};
            seen_memory = true;
        } else if (words[0] == "depth") {
            arity(words, 2, line);
            module.depth = decimal<uint32_t>(words[1], line);
            if (seen_depth || module.depth == 0 || module.depth > depth_limit)
                throw InputError{line, "depth_limit"};
            seen_depth = true;
        } else if (words[0] == "watch") {
            if (words.size() < 2) throw InputError{line, "syntax"};
            for (size_t i = 1; i < words.size(); ++i) module.watches.push_back(decimal<uint32_t>(words[i], line));
        } else if (words[0] == "run") {
            if (words.size() < 3) throw InputError{line, "syntax"};
            module.calls.push_back({line, words[1], decimal<uint64_t>(words[2], line),
                                    {words.begin() + 3, words.end()}, 0, {}});
        } else {
            throw InputError{line, "directive"};
        }
    }
    if (input.bad()) throw InputError{line, "read"};
    if (in_function || module.calls.empty()) throw InputError{line + 1, "incomplete_module"};
    return module;
}

size_t find_function(const Module& module, const std::string& name, size_t line) {
    auto position = module.names.find(name);
    if (position == module.names.end()) throw InputError{line, "function"};
    return position->second;
}

class Validator {
    struct Control {
        Op kind;
        size_t begin, height;
        const Signature* signature;
        bool dead = false, has_else = false;
    };

    const Module& module;
    Function& function;
    Types stack;
    std::vector<Control> controls;
    size_t line;

    Type pop(Type expected) {
        const Control& ctrl = controls.back();
        if (stack.size() == ctrl.height) {
            if (ctrl.dead) return Type::Any;
            throw InputError{line, "stack_underflow"};
        }
        Type actual = stack.back();
        stack.pop_back();
        if (expected != Type::Any && actual != expected) throw InputError{line, "stack_type"};
        return actual;
    }

    void take(const Types& types) {
        for (auto it = types.rbegin(); it != types.rend(); ++it) pop(*it);
    }

    void push(const Types& types) { stack.insert(stack.end(), types.begin(), types.end()); }

    void terminate() {
        stack.resize(controls.back().height);
        controls.back().dead = true;
    }

    const Types& label(size_t depth) const {
        if (depth >= controls.size()) throw InputError{line, "branch_depth"};
        const auto& ctrl = controls[controls.size() - 1 - depth];
        return ctrl.kind == Op::Loop ? ctrl.signature->in : ctrl.signature->out;
    }

    void check_exit(const Control& ctrl) {
        take(ctrl.signature->out);
        if (stack.size() != ctrl.height) throw InputError{line, "stack_height"};
    }

    void instruction(Instruction& ins, size_t pc) {
        line = ins.line;
        switch (ins.op) {
        case Op::Const: stack.push_back(ins.type); break;
        case Op::Get: case Op::Set: case Op::Tee: {
            if (ins.operand >= function.locals.size()) throw InputError{line, "local"};
            Type type = function.locals[ins.operand];
            if (ins.op != Op::Get) pop(type);
            if (ins.op != Op::Set) stack.push_back(type);
            break;
        }
        case Op::Drop: pop(Type::Any); break;
        case Op::Add: case Op::Sub: case Op::Mul: case Op::Div: case Op::Eq: case Op::Lt:
            pop(ins.type);
            pop(ins.type);
            stack.push_back(ins.op == Op::Eq || ins.op == Op::Lt ? Type::I32 : ins.type);
            break;
        case Op::Eqz: pop(ins.type); stack.push_back(Type::I32); break;
        case Op::Store: pop(ins.type); pop(Type::I32); break;
        case Op::Load: pop(Type::I32); stack.push_back(ins.type); break;
        case Op::Grow: pop(Type::I32); stack.push_back(Type::I32); break;
        case Op::Size: stack.push_back(Type::I32); break;
        case Op::If: case Op::Block: case Op::Loop:
            if (ins.op == Op::If) pop(Type::I32);
            take(ins.signature.in);
            controls.push_back({ins.op, pc, stack.size(), &ins.signature});
            push(ins.signature.in);
            break;
        case Op::Else: {
            auto& ctrl = controls.back();
            if (ctrl.kind != Op::If || ctrl.has_else) throw InputError{line, "unexpected_else"};
            check_exit(ctrl);
            function.code[ctrl.begin].alternate = pc;
            ctrl.has_else = true;
            ctrl.dead = false;
            push(ctrl.signature->in);
            break;
        }
        case Op::End: case Op::EndFunction: {
            bool final = ins.op == Op::EndFunction;
            if (final != (controls.size() == 1)) throw InputError{line, "unexpected_end"};
            auto ctrl = controls.back();
            if (ctrl.kind == Op::If && !ctrl.has_else && ctrl.signature->in != ctrl.signature->out)
                throw InputError{line, "implicit_else"};
            check_exit(ctrl);
            controls.pop_back();
            if (!final) {
                auto& opener = function.code[ctrl.begin];
                opener.end = pc;
                if (ctrl.has_else) function.code[opener.alternate].end = pc;
                push(ctrl.signature->out);
            }
            break;
        }
        case Op::Br: take(label(ins.operand)); terminate(); break;
        case Op::BrIf: {
            pop(Type::I32);
            const auto& types = label(ins.operand);
            take(types);
            push(types);
            break;
        }
        case Op::BrTable: {
            pop(Type::I32);
            const auto& types = label(ins.depths.back());
            for (uint32_t depth : ins.depths)
                if (label(depth) != types) throw InputError{line, "branch_signature"};
            take(types);
            terminate();
            break;
        }
        case Op::Return: take(function.signature.out); terminate(); break;
        case Op::Call: {
            ins.operand = find_function(module, ins.callee, line);
            const auto& sig = module.functions[ins.operand].signature;
            take(sig.in);
            push(sig.out);
            break;
        }
        case Op::Unreachable: terminate(); break;
        case Op::Nop: break;
        }
    }

public:
    Validator(const Module& owner, Function& target) : module(owner), function(target), line(target.line) {}
    void verify() {
        controls.push_back({Op::EndFunction, 0, 0, &function.signature});
        for (size_t pc = 0; pc < function.code.size(); ++pc) instruction(function.code[pc], pc);
    }
};

void verify(Module& module) {
    for (auto& function : module.functions) Validator(module, function).verify();
    for (auto& call : module.calls) {
        call.function = find_function(module, call.name, call.line);
        const auto& args = module.functions[call.function].signature.in;
        if (args.size() != call.args.size()) throw InputError{call.line, "arguments"};
        for (size_t i = 0; i < args.size(); ++i) call.values.push_back(literal(args[i], call.args[i], call.line));
    }
}

class Memory {
    using Page = std::array<uint8_t, page_size>;
    std::vector<std::unique_ptr<Page>> pages;
    uint32_t limit;
    size_t original_size = 0;
    std::vector<std::pair<size_t, std::unique_ptr<Page>>> undo;
    std::vector<bool> touched;

    uint32_t address(uint32_t base, uint64_t offset, uint32_t width) const {
        uint64_t start = static_cast<uint64_t>(base) + offset;
        if (start > UINT32_MAX) throw Trap{"memory_overflow"};
        if (start + width > pages.size() * static_cast<uint64_t>(page_size)) throw Trap{"memory_range"};
        if (start % width != 0) throw Trap{"memory_alignment"};
        return static_cast<uint32_t>(start);
    }

    Page& write_page(size_t index) {
        auto& page = pages[index];
        if (index < original_size && !touched[index]) {
            auto next = page ? std::make_unique<Page>(*page) : std::make_unique<Page>();
            undo.emplace_back(index, std::move(page));
            page = std::move(next);
            touched[index] = true;
        } else if (!page) {
            page = std::make_unique<Page>();
        }
        return *page;
    }

public:
    Memory(uint32_t initial, uint32_t maximum) : pages(initial), limit(maximum) {
        pages.reserve(limit);
        undo.reserve(limit);
        touched.reserve(limit);
    }

    void begin() {
        original_size = pages.size();
        touched.assign(original_size, false);
    }

    void end(bool committed) {
        if (!committed) {
            for (auto& entry : undo) pages[entry.first] = std::move(entry.second);
            pages.resize(original_size);
        }
        undo.clear();
    }

    uint32_t size() const { return static_cast<uint32_t>(pages.size()); }

    uint32_t grow(uint32_t delta) {
        uint32_t old = size();
        if (delta > limit - old) return UINT32_MAX;
        pages.resize(old + delta);
        return old;
    }

    uint64_t load(uint32_t base, uint64_t offset, uint32_t width) const {
        uint32_t start = address(base, offset, width);
        const auto& page = pages[start / page_size];
        uint64_t bits = 0;
        if (page) {
            for (uint32_t i = 0; i < width; ++i)
                bits |= static_cast<uint64_t>((*page)[start % page_size + i]) << (8 * i);
        }
        return bits;
    }

    void store(uint32_t base, uint64_t offset, uint32_t width, uint64_t bits) {
        uint32_t start = address(base, offset, width);
        auto& page = write_page(start / page_size);
        for (uint32_t i = 0; i < width; ++i)
            page[start % page_size + i] = static_cast<uint8_t>(bits >> (8 * i));
    }

    int observe(uint32_t address) const {
        size_t index = address / page_size;
        if (index >= pages.size()) return -1;
        return pages[index] ? (*pages[index])[address % page_size] : 0;
    }
};

template<class U, class S>
Value integer_math(Op op, Type type, U a, U b) {
    switch (op) {
    case Op::Add: return {type, static_cast<U>(a + b)};
    case Op::Sub: return {type, static_cast<U>(a - b)};
    case Op::Mul: return {type, static_cast<U>(a * b)};
    case Op::Eq: return i32(a == b);
    case Op::Lt: return i32(signed_integer<S>(a) < signed_integer<S>(b));
    default:
        S left = signed_integer<S>(a), right = signed_integer<S>(b);
        if (right == 0) throw Trap{"div_zero"};
        if (left == std::numeric_limits<S>::min() && right == -1) throw Trap{"div_overflow"};
        return {type, static_cast<U>(left / right)};
    }
}

Value binary(Op op, Type type, uint64_t lhs, uint64_t rhs) {
    if (type == Type::I32) return integer_math<uint32_t, int32_t>(op, type, lhs, rhs);
    if (type == Type::I64) return integer_math<uint64_t, int64_t>(op, type, lhs, rhs);
    const double a = floating(lhs), b = floating(rhs);
    switch (op) {
    case Op::Add: return f64(a + b);
    case Op::Sub: return f64(a - b);
    case Op::Mul: return f64(a * b);
    case Op::Eq: return i32(a == b);
    case Op::Lt: return i32(a < b);
    default: return f64(a / b);
    }
}

struct Result {
    uint64_t gas = 0;
    uint32_t pages = 0;
    Values values;
    std::vector<int> bytes;
    std::string trap;
};

class Machine {
    struct Label { size_t begin, height; };
    struct Frame {
        const Function* function;
        size_t base, pc = 0;
        Values locals;
        std::vector<Label> labels;
    };

    const Module& module;
    Memory memory;
    Values stack;
    std::vector<Frame> frames;

    Value pop() {
        auto value = stack.back();
        stack.pop_back();
        return value;
    }

    void keep(size_t height, size_t count) {
        size_t start = stack.size() - count;
        if (height != start)
            std::move(stack.begin() + start, stack.end(), stack.begin() + height);
        stack.resize(height + count);
    }

    void enter(size_t index) {
        if (frames.size() >= module.depth) throw Trap{"call_depth"};
        const auto& fn = module.functions[index];
        size_t base = stack.size() - fn.signature.in.size();
        Values locals(stack.begin() + base, stack.end());
        for (size_t i = locals.size(); i < fn.locals.size(); ++i) locals.push_back({fn.locals[i], 0});
        stack.resize(base);
        frames.push_back({&fn, base, 0, std::move(locals), {}});
    }

    void leave() {
        const auto& frame = frames.back();
        keep(frame.base, frame.function->signature.out.size());
        frames.pop_back();
    }

    void branch(Frame& frame, size_t depth) {
        if (depth == frame.labels.size()) {
            leave();
            return;
        }
        size_t index = frame.labels.size() - 1 - depth;
        const auto target = frame.labels[index];
        const auto& opener = frame.function->code[target.begin];
        if (opener.op == Op::Loop) {
            keep(target.height, opener.signature.in.size());
            frame.labels.resize(index + 1);
            frame.pc = target.begin + 1;
        } else {
            keep(target.height, opener.signature.out.size());
            frame.labels.resize(index);
            frame.pc = opener.end + 1;
        }
    }

    void dispatch(Frame& frame, const Instruction& ins) {
        switch (ins.op) {
        case Op::Const: stack.push_back({ins.type, ins.operand}); break;
        case Op::Get: stack.push_back(frame.locals[ins.operand]); break;
        case Op::Set: frame.locals[ins.operand] = pop(); break;
        case Op::Tee: frame.locals[ins.operand] = stack.back(); break;
        case Op::Drop: pop(); break;
        case Op::Add: case Op::Sub: case Op::Mul: case Op::Div: case Op::Eq: case Op::Lt: {
            auto rhs = pop().bits;
            auto lhs = pop().bits;
            stack.push_back(binary(ins.op, ins.type, lhs, rhs));
            break;
        }
        case Op::Eqz: stack.push_back(i32(pop().bits == 0)); break;
        case Op::Load: {
            auto base = pop().bits;
            auto bits = memory.load(static_cast<uint32_t>(base), ins.operand, ins.type == Type::I32 ? 4 : 8);
            stack.push_back({ins.type, bits});
            break;
        }
        case Op::Store: {
            auto bits = pop().bits;
            auto base = pop().bits;
            memory.store(static_cast<uint32_t>(base), ins.operand, ins.type == Type::I32 ? 4 : 8, bits);
            break;
        }
        case Op::Size: stack.push_back(i32(memory.size())); break;
        case Op::Grow: stack.push_back(i32(memory.grow(static_cast<uint32_t>(pop().bits)))); break;
        case Op::If: case Op::Block: case Op::Loop: {
            bool then_arm = ins.op != Op::If || pop().bits != 0;
            frame.labels.push_back({frame.pc - 1, stack.size() - ins.signature.in.size()});
            if (!then_arm) frame.pc = ins.alternate ? ins.alternate + 1 : ins.end;
            break;
        }
        case Op::Else: frame.pc = ins.end; break;
        case Op::End: frame.labels.pop_back(); break;
        case Op::Br: branch(frame, ins.operand); break;
        case Op::BrIf: if (pop().bits != 0) branch(frame, ins.operand); break;
        case Op::BrTable: {
            auto index = pop().bits;
            size_t selected = index < ins.depths.size() - 1 ? static_cast<size_t>(index) : ins.depths.size() - 1;
            branch(frame, ins.depths[selected]);
            break;
        }
        case Op::EndFunction: case Op::Return: leave(); break;
        case Op::Call: enter(ins.operand); break;
        case Op::Unreachable: throw Trap{"unreachable"};
        case Op::Nop: break;
        }
    }

public:
    explicit Machine(const Module& program)
        : module(program), memory(program.initial, program.limit) {}

    Result run(const Invocation& call) {
        Result result;
        stack = call.values;
        frames.clear();
        memory.begin();
        try {
            enter(call.function);
            while (!frames.empty()) {
                if (result.gas == call.budget) throw Trap{"out_of_gas"};
                auto& frame = frames.back();
                const auto& ins = frame.function->code[frame.pc++];
                ++result.gas;
                dispatch(frame, ins);
            }
            result.values = std::move(stack);
        } catch (const Trap& trap) {
            result.trap = trap.code;
        }
        memory.end(result.trap.empty());
        result.pages = memory.size();
        for (uint32_t addr : module.watches) result.bytes.push_back(memory.observe(addr));
        return result;
    }
};

const char* type_name(Type type) {
    switch (type) {
    case Type::I32: return "i32";
    case Type::I64: return "i64";
    default: return "f64";
    }
}

void print_value(const Value& value) {
    std::cout << "[\"" << type_name(value.type) << "\",\"";
    if (value.type == Type::I32)
        std::cout << signed_integer<int32_t>(static_cast<uint32_t>(value.bits));
    else if (value.type == Type::I64)
        std::cout << signed_integer<int64_t>(value.bits);
    else {
        auto number = floating(value.bits);
        if (std::isnan(number)) std::cout << "nan";
        else if (std::isinf(number)) std::cout << (std::signbit(number) ? "-inf" : "inf");
        else std::cout << std::setprecision(std::numeric_limits<double>::max_digits10) << number;
    }
    std::cout << "\"]";
}

void print_result(const Result& result) {
    bool ok = result.trap.empty();
    std::cout << "{\"status\":\"" << (ok ? "ok" : "trap") << "\",\"gas\":" << result.gas
              << ",\"pages\":" << result.pages;
    if (!ok) std::cout << ",\"code\":\"" << result.trap << '"';
    std::cout << ",\"values\":[";
    for (size_t i = 0; i < result.values.size(); ++i) {
        if (i != 0) std::cout << ',';
        print_value(result.values[i]);
    }
    std::cout << "],\"bytes\":[";
    for (size_t i = 0; i < result.bytes.size(); ++i) {
        if (i != 0) std::cout << ',';
        if (result.bytes[i] < 0) std::cout << "null";
        else std::cout << result.bytes[i];
    }
    std::cout << "]}\n";
}

Module load_module(std::istream& input) {
    auto module = parse(input);
    verify(module);
    return module;
}

struct BenchCase {
    std::string source;
    std::vector<Result> results;
    const char* rejection = nullptr;
};

Result answer(uint64_t gas, Values values = {}, uint32_t pages = 0, std::vector<int> bytes = {},
              std::string trap = {}) {
    return {gas, pages, std::move(values), std::move(bytes), std::move(trap)};
}

BenchCase bench_case(unsigned family, int variant) {
    const int n = variant + 3;
    const auto number = std::to_string(n);
    switch (family) {
    case 0: {
        const int outer = 14 + variant;
        const int inner = 1800 + 117 * variant;
        return {
            "func main - -> i32 locals i32 i32 i32\ni32.const " + std::to_string(outer) + R"(
local.set 0
loop
  i32.const )" + std::to_string(inner) + R"(
  local.set 1
  loop
    local.get 2
    i32.const 1
    i32.add
    local.set 2
    local.get 1
    i32.const 1
    i32.sub
    local.tee 1
    br_if 0
  end
  local.get 0
  i32.const 1
  i32.sub
  local.tee 0
  br_if 0
end
local.get 2
endfunc
run main 1000000
)", {answer(6 + outer * (9 * inner + 9), {i32(outer * inner)})}
        };
    }
    case 1:
        return {R"(func main i32 -> i32
block - -> i32
  block - -> i32
    i32.const )" + number + R"(
    local.get 0
    br_table 0 1
    i32.add
  end
  i32.const 10
  i32.add
end
endfunc
run main 100 )" + std::to_string(variant % 2 == 0 ? 0 : -n) + "\n",
                {variant % 2 == 0 ? answer(9, {i32(n + 10)}) : answer(6, {i32(n)})}};
    case 2:
        return {R"(func main i32 f64 -> f64
local.get 1
local.get 0
if f64 -> f64
  f64.const 2
  f64.mul
else
  f64.const 1
  f64.sub
end
endfunc
run main 40 )" + std::to_string(variant % 2) + " " + number + ".5\n",
                {variant % 2 ? answer(8, {f64(n * 2 + 1)}) : answer(7, {f64(n - 0.5)})}};
    case 3:
        return {"func main i64 -> i64\nlocal.get 0\nreturn\ni64.add\nendfunc\nrun main 2 " + number + "\n",
                {answer(2, {{Type::I64, static_cast<uint64_t>(n)}})}};
    case 4:
        return {"func main - -> -\nunreachable\nf64.const " + number +
                "\ni64.eqz\ndrop\nendfunc\nrun main 9\n", {}, "stack_type"};
    case 5:
        return {"func main - -> -\nblock\nbr " + number +
                "\nend\nendfunc\nrun main 4\n", {}, "branch_depth"};
    case 6:
        return {"func main - -> i32\nblock - -> i32\nloop\nunreachable\nbr_table 0 1\nend\n"
                "i32.const " + number + "\nend\nendfunc\nrun main 10\n", {}, "branch_signature"};
    case 7:
        return {"memory 1 1\nwatch 65532 65535 65536\nfunc main i32 -> i32\n"
                "i32.const 0\nlocal.get 0\ni32.store 65532\ni32.const 0\ni32.load 65532\nendfunc\n"
                "run main 6 " + number + "\n", {answer(6, {i32(n)}, 1, {n, 0, -1})}};
    case 8:
        return {"memory 1 2\nwatch 65535 65536\nfunc main - -> i32\ni32.const 0\ni32.load " +
                std::to_string(65536 + 4 * n) + "\nendfunc\nrun main 5\n",
                {answer(2, {}, 1, {0, -1}, "memory_range")}};
    case 9:
        return {"memory 1 1\nfunc main - -> i64\ni32.const " + std::to_string(8 * n + 1) +
                "\ni64.load 0\nendfunc\nrun main 5\n", {answer(2, {}, 1, {}, "memory_alignment")}};
    case 10:
        return {"memory 1 2\nwatch 65536 65539\nfunc main i32 -> i32 i32\n"
                "i32.const 1\nmemory.grow\ni32.const 65536\nlocal.get 0\ni32.store 0\n"
                "i32.const 1\nmemory.grow\nendfunc\nrun main 8 " + number + "\n",
                {answer(8, {i32(1), i32(UINT32_MAX)}, 2, {n, 0})}};
    case 11: {
        const bool overflow = variant % 2 == 1;
        return {"depth " + std::to_string(n + (overflow ? 0 : 1)) + R"(
func rec i32 -> i32
  local.get 0
  i32.eqz
  if - -> i32
    i32.const 0
  else
    local.get 0
    i32.const 1
    i32.sub
    call rec
    i32.const 1
    i32.add
  end
endfunc
run rec 250 )" + number + "\n",
                {overflow ? answer(7 * n, {}, 0, {}, "call_depth") : answer(11 * n + 7, {i32(n)})}};
    }
    case 12: {
        const std::string type = variant % 2 ? "i64" : "i32";
        const std::string minimum = variant % 2 ? "-9223372036854775808" : "-2147483648";
        bool overflow = variant % 3 != 0;
        return {"func div " + type + " " + type + " -> " + type + "\nlocal.get 0\nlocal.get 1\n" +
                type + ".div_s\nendfunc\nrun div 5 " + (overflow ? minimum + " -1" : number + " 0") + "\n",
                {answer(3, {}, 0, {}, overflow ? "div_overflow" : "div_zero")}};
    }
    case 13: {
        bool commit = variant % 2 == 0;
        return {R"(memory 1 1
watch 0
func write i32 -> -
  i32.const 0
  local.get 0
  i32.store 0
endfunc
func read - -> i32
  i32.const 0
  i32.load 0
endfunc
run write 5 99
run write )" + std::to_string(commit ? 4 : 3) + " " + number + "\nrun read 3\n",
                {answer(4, {}, 1, {99}),
                 commit ? answer(4, {}, 1, {n}) : answer(3, {}, 1, {99}, "out_of_gas"),
                 answer(3, {i32(commit ? n : 99)}, 1, {commit ? n : 99})}};
    }
    default:
        return {R"(memory 1 3
watch 0 65536
func inner i32 -> -
  i32.const 0
  local.get 0
  i32.store 0
  i32.const 2
  memory.grow
  drop
endfunc
func reject i32 -> -
  local.get 0
  call inner
  unreachable
endfunc
func size - -> i32
  memory.size
endfunc
run reject 12 )" + number + "\nrun size 2\n",
                {answer(10, {}, 1, {0, -1}, "unreachable"), answer(2, {i32(1)}, 1, {0, -1})}};
    }
}

bool matches(const Result& actual, const Result& expected) {
    return actual.gas == expected.gas && actual.pages == expected.pages &&
           actual.values == expected.values && actual.bytes == expected.bytes && actual.trap == expected.trap;
}

int bench() {
    const auto start = std::chrono::steady_clock::now();
    unsigned correct = 0, validated = 0, rejected = 0, invocations = 0, traps = 0;
    for (unsigned family = 0; family < 15; ++family) {
        for (int variant = 0; variant < 10; ++variant) {
            auto test = bench_case(family, variant);
            bool good = false;
            try {
                std::istringstream input(test.source);
                auto module = load_module(input);
                ++validated;
                Machine vm(module);
                good = test.rejection == nullptr && module.calls.size() == test.results.size();
                for (size_t i = 0; i < module.calls.size(); ++i) {
                    auto actual = vm.run(module.calls[i]);
                    ++invocations;
                    if (!actual.trap.empty()) ++traps;
                    if (i >= test.results.size() || !matches(actual, test.results[i])) good = false;
                }
            } catch (const InputError& error) {
                ++rejected;
                good = test.rejection && std::string(error.code) == test.rejection;
            }
            if (good) ++correct;
            else std::cerr << "bench mismatch: family=" << family << " variant=" << variant << '\n';
        }
    }
    double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    bool ok = correct == 150 && seconds <= 0.60;
    std::cout << "{\"ok\":" << (ok ? "true" : "false") << ",\"cases\":150,\"correct\":" << correct
              << ",\"validated\":" << validated << ",\"rejected\":" << rejected
              << ",\"invocations\":" << invocations << ",\"traps\":" << traps << ",\"seconds\":"
              << std::setprecision(6) << seconds << "}\n";
    return ok ? 0 : 1;
}
}  // namespace

int main(int argc, char** argv) {
    std::cout.imbue(std::locale::classic());
    if (argc == 2 && std::string(argv[1]) == "bench") return bench();
    if (argc != 3 || std::string(argv[1]) != "run") {
        std::cerr << "usage: wasmvm run <case.txt> | wasmvm bench\n";
        return 2;
    }
    try {
        std::ifstream input(argv[2]);
        if (!input) throw InputError{0, "open"};
        auto module = load_module(input);
        Machine vm(module);
        for (const auto& call : module.calls) print_result(vm.run(call));
    } catch (const InputError& error) {
        std::cout << "{\"status\":\"invalid\",\"line\":" << error.line << ",\"code\":\"" << error.code << "\"}\n";
        return 2;
    }
    return 0;
}
