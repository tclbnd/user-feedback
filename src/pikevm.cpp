#include <algorithm>
#include <array>
#include <bitset>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace {

using Bytes = std::bitset<256>;
using Offset = std::int64_t;
using Captures = std::vector<Offset>;

constexpr int unlimited = -1;
constexpr std::size_t max_instructions = 16384;

int hex_digit(unsigned char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

Bytes single(unsigned char value) {
    Bytes bytes;
    bytes.set(value);
    return bytes;
}

enum class Kind { Byte, Begin, End, Group, Sequence, Choice, Repeat };

struct Node {
    explicit Node(Kind kind) : kind(kind) {}
    Kind kind;
    Bytes bytes;
    int group = 0;
    int min = 0;
    int max = 0;
    bool greedy = true;
    std::vector<Node> children;
};

class Parser {
public:
    explicit Parser(std::string_view pattern) : pattern_(pattern) {
        if (pattern.size() > 16384) fail("pattern is too long");
    }

    Node parse() {
        Node result = expression(0);
        if (!at_end()) fail("unexpected closing parenthesis");
        return result;
    }

    int groups() const { return groups_; }

private:
    struct Element {
        Bytes bytes;
        int literal;
    };

    [[noreturn]] void fail(std::string_view why) const {
        throw std::runtime_error("pattern byte " + std::to_string(pos_) + ": " + std::string(why));
    }

    bool at_end() const { return pos_ == pattern_.size(); }

    bool take(char c) {
        if (at_end() || pattern_[pos_] != c) return false;
        ++pos_;
        return true;
    }

    static bool digit(unsigned char c) { return c >= '0' && c <= '9'; }

    int bound() {
        if (at_end() || !digit(pattern_[pos_])) fail("expected repeat count");
        int value = 0;
        while (!at_end() && digit(pattern_[pos_])) {
            value = value * 10 + (pattern_[pos_++] - '0');
            if (value > 1000) fail("repeat count exceeds 1000");
        }
        return value;
    }

    Node expression(int depth) {
        Node first = sequence(depth);
        if (!take('|')) return first;
        Node choice(Kind::Choice);
        choice.children.push_back(std::move(first));
        do {
            choice.children.push_back(sequence(depth));
        } while (take('|'));
        return choice;
    }

    Node sequence(int depth) {
        Node result(Kind::Sequence);
        while (!at_end() && pattern_[pos_] != ')' && pattern_[pos_] != '|') {
            result.children.push_back(term(depth));
        }
        if (result.children.size() == 1) return std::move(result.children.front());
        return result;
    }

    Node term(int depth) {
        Node child = atom(depth);
        Node repeat(Kind::Repeat);
        if (take('*')) {
            repeat.max = unlimited;
        } else if (take('+')) {
            repeat.min = 1;
            repeat.max = unlimited;
        } else if (take('?')) {
            repeat.max = 1;
        } else if (take('{')) {
            repeat.min = bound();
            repeat.max = repeat.min;
            if (take(',')) {
                repeat.max = (!at_end() && pattern_[pos_] == '}') ? unlimited : bound();
            }
            if (!take('}')) fail("unterminated repeat count");
            if (repeat.max != unlimited && repeat.max < repeat.min) fail("reversed repeat range");
        } else {
            return child;
        }
        if (child.kind == Kind::Begin || child.kind == Kind::End) fail("quantified anchor");
        repeat.greedy = !take('?');
        repeat.children.push_back(std::move(child));
        return repeat;
    }

    Node atom(int depth) {
        const unsigned char c = pattern_[pos_++];
        if (c == '(') {
            if (depth == 128) fail("groups are nested too deeply");
            Node group(Kind::Group);
            if (take('?')) {
                if (!take(':')) fail("expected noncapturing group");
            } else {
                group.group = ++groups_;
                if (groups_ > 64) fail("too many capturing groups");
            }
            group.children.push_back(expression(depth + 1));
            if (!take(')')) fail("unterminated group");
            return group;
        }
        if (c == '^') return Node(Kind::Begin);
        if (c == '$') return Node(Kind::End);
        Node byte(Kind::Byte);
        switch (c) {
            case '[': byte.bytes = character_class(); break;
            case '.':
                byte.bytes.set();
                byte.bytes.reset('\n');
                break;
            case '\\': byte.bytes = escape().bytes; break;
            case '*': case '+': case '?': case '{': case '}': case ']':
                fail("unexpected metacharacter");
            default: byte.bytes = single(c);
        }
        return byte;
    }

    static Element literal(unsigned char c) { return {single(c), c}; }

    Element escape() {
        if (at_end()) fail("unfinished escape");
        const unsigned char c = pattern_[pos_++];
        switch (c) {
            case 'n': return literal('\n');
            case 'r': return literal('\r');
            case 't': return literal('\t');
            case 'x': {
                if (pattern_.size() - pos_ < 2) fail("short hex escape");
                const int high = hex_digit(pattern_[pos_]);
                const int low = hex_digit(pattern_[pos_ + 1]);
                if (high < 0 || low < 0) fail("invalid hex escape");
                pos_ += 2;
                return literal(static_cast<unsigned char>(16 * high + low));
            }
            case 'd': case 'D': case 'w': case 'W': case 's': case 'S': {
                Bytes set;
                if (c == 's' || c == 'S') {
                    for (unsigned char value : std::string_view(" \t\r\n\f\v")) set.set(value);
                } else {
                    for (int value = '0'; value <= '9'; ++value) set.set(value);
                    if (c == 'w' || c == 'W') {
                        for (int value = 'a'; value <= 'z'; ++value) set.set(value);
                        for (int value = 'A'; value <= 'Z'; ++value) set.set(value);
                        set.set('_');
                    }
                }
                if (c >= 'A' && c <= 'Z') set.flip();
                return {set, -1};
            }
            default:
                if (digit(c) || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')) {
                    fail("unsupported escape");
                }
                return literal(c);
        }
    }

    Element class_element() {
        if (at_end()) fail("unterminated character class");
        if (take('\\')) return escape();
        return literal(static_cast<unsigned char>(pattern_[pos_++]));
    }

    Bytes character_class() {
        const bool negate = take('^');
        Bytes result;
        if (take(']')) fail("empty character class");
        do {
            const Element from = class_element();
            if (pattern_.size() - pos_ >= 2 && pattern_[pos_] == '-' && pattern_[pos_ + 1] != ']') {
                ++pos_;
                const Element to = class_element();
                if (from.literal < 0 || to.literal < from.literal) fail("invalid character range");
                for (int value = from.literal; value <= to.literal; ++value) result.set(value);
            } else {
                result |= from.bytes;
            }
        } while (!take(']'));
        if (negate) result.flip();
        return result;
    }

    std::string_view pattern_;
    std::size_t pos_ = 0;
    int groups_ = 0;
};

enum class Op { Byte, Begin, End, Save, Split, Accept };

struct Instruction {
    Op op;
    int next = -1;
    int other = -1;
    int slot = -1;
    Bytes bytes{};
};

class Program {
public:
    explicit Program(std::string_view pattern) {
        Parser parser(pattern);
        const Node tree = parser.parse();
        slots = 2 * (parser.groups() + 1);
        const int accept = emit({Op::Accept});
        const int end = emit({Op::Save, accept, -1, 1});
        start = emit({Op::Save, compile(tree, end), -1, 0});
    }

    std::vector<Instruction> code;
    int start = -1;
    int slots = 0;

private:
    int emit(Instruction inst) {
        if (code.size() >= max_instructions) throw std::runtime_error("expanded pattern is too large");
        code.push_back(inst);
        return static_cast<int>(code.size() - 1);
    }

    int repeat(const Node& node, int next) {
        const Node& body = node.children.front();
        int entry = next;
        if (node.max == unlimited) {
            entry = emit({Op::Split, -1, next});
            const int child = compile(body, entry);
            code[entry].next = child;
        } else {
            for (int i = node.max; i > node.min; --i) {
                entry = emit({Op::Split, compile(body, entry), next});
            }
        }
        for (int i = 0; i < node.min; ++i) entry = compile(body, entry);
        return entry;
    }

    int compile(const Node& node, int next) {
        switch (node.kind) {
            case Kind::Byte: return emit({Op::Byte, next, -1, -1, node.bytes});
            case Kind::Begin: return emit({Op::Begin, next});
            case Kind::End: return emit({Op::End, next});
            case Kind::Group: {
                if (node.group == 0) return compile(node.children.front(), next);
                const int end = emit({Op::Save, next, -1, node.group * 2 + 1});
                const int body = compile(node.children.front(), end);
                return emit({Op::Save, body, -1, node.group * 2});
            }
            case Kind::Sequence:
                for (auto i = node.children.rbegin(); i != node.children.rend(); ++i) {
                    next = compile(*i, next);
                }
                return next;
            case Kind::Choice: {
                auto i = node.children.rbegin();
                int entry = compile(*i++, next);
                for (; i != node.children.rend(); ++i) {
                    entry = emit({Op::Split, compile(*i, next), entry});
                }
                return entry;
            }
            case Kind::Repeat: return repeat(node, next);
        }
        throw std::logic_error("unrecognized pattern node");
    }
};

class Matcher {
public:
    explicit Matcher(std::string_view pattern) : program_(pattern) {}

    void feed(std::string_view fragment) {
        if (fragment.size() > static_cast<std::uint64_t>(std::numeric_limits<Offset>::max() - base_)) {
            throw std::runtime_error("input is too long");
        }
        if (result_.empty() && !fragment.empty()) search(fragment);
        base_ += static_cast<Offset>(fragment.size());
    }

    const Captures& finish() {
        if (result_.empty()) search({});
        return result_;
    }

private:
    bool visit(int pc, std::size_t i, std::string_view fragment, Captures& captures) const {
        const auto& inst = program_.code[pc];
        switch (inst.op) {
            case Op::Byte:
                return i < fragment.size() && inst.bytes[static_cast<unsigned char>(fragment[i])] &&
                       visit(inst.next, i + 1, fragment, captures);
            case Op::Begin:
                return base_ == 0 && i == 0 && visit(inst.next, i, fragment, captures);
            case Op::End:
                return i == fragment.size() && visit(inst.next, i, fragment, captures);
            case Op::Save: {
                Offset& slot = captures[inst.slot];
                const Offset previous = slot;
                if (slot < 0 || inst.slot % 2 == 1) slot = base_ + static_cast<Offset>(i);
                if (visit(inst.next, i, fragment, captures)) return true;
                slot = previous;
                return false;
            }
            case Op::Split:
                return visit(inst.next, i, fragment, captures) || visit(inst.other, i, fragment, captures);
            case Op::Accept: return true;
        }
        return false;
    }

    void search(std::string_view fragment) {
        Captures captures(program_.slots, -1);
        for (std::size_t i = 0; i <= fragment.size(); ++i) {
            if (visit(program_.start, i, fragment, captures)) {
                result_ = std::move(captures);
                return;
            }
        }
    }

    Program program_;
    Offset base_ = 0;
    Captures result_;
};

std::string from_hex(std::string_view input) {
    if (input.size() % 2 != 0) throw std::runtime_error("odd hex length");
    std::string bytes(input.size() / 2, '\0');
    for (std::size_t i = 0; i < bytes.size(); ++i) {
        const int high = hex_digit(input[2 * i]);
        const int low = hex_digit(input[2 * i + 1]);
        if (high < 0 || low < 0) throw std::runtime_error("invalid hex data");
        bytes[i] = static_cast<char>(16 * high + low);
    }
    return bytes;
}

void write_match(const Captures& match) {
    if (match.empty()) {
        std::cout << "null\n";
        return;
    }
    std::cout << '[';
    for (std::size_t i = 0; i < match.size(); i += 2) {
        if (i != 0) std::cout << ',';
        std::cout << '[' << match[i] << ',' << match[i + 1] << ']';
    }
    std::cout << "]\n";
}

void run_file(const char* filename) {
    std::ifstream input(filename, std::ios::binary);
    if (!input) throw std::runtime_error("cannot open case file");

    std::unique_ptr<Matcher> matcher;
    std::string line;
    std::size_t number = 0;
    while (std::getline(input, line)) {
        ++number;
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;

        try {
            if (line == "E" && matcher) {
                write_match(matcher->finish());
                matcher.reset();
            } else if ((line[0] == 'P' || line[0] == 'F') && (line.size() == 1 || line[1] == ' ')) {
                const auto argument = std::string_view(line).substr(std::min<std::size_t>(2, line.size()));
                if (line[0] == 'P' && !matcher) {
                    matcher = std::make_unique<Matcher>(from_hex(argument));
                } else if (line[0] == 'F' && matcher) {
                    matcher->feed(from_hex(argument));
                } else {
                    throw std::runtime_error("unexpected record");
                }
            } else {
                throw std::runtime_error("unexpected record");
            }
        } catch (const std::runtime_error& error) {
            throw std::runtime_error("line " + std::to_string(number) + ": " + error.what());
        }
    }
    if (input.bad()) throw std::runtime_error("cannot read case file");
    if (matcher) throw std::runtime_error("missing E record");
}

void require_match(Matcher& matcher, const Captures& expected) {
    if (matcher.finish() != expected) throw std::runtime_error("unexpected benchmark match");
}

void bench() {
    const auto start = std::chrono::steady_clock::now();

    std::string optional = "^";
    for (int i = 0; i < 30; ++i) optional += "a?";
    optional += std::string(30, 'a') + "$";
    Matcher ambiguous(optional);
    ambiguous.feed(std::string(30, 'a'));
    require_match(ambiguous, {0, 30});

    Matcher nested("(a+)+b");
    for (int i = 0; i < 64; ++i) nested.feed(std::string(1024, 'a'));
    nested.feed("!");
    require_match(nested, {});

    constexpr std::size_t bytes = 4 * 1024 * 1024;
    constexpr std::string_view end = "ticket=721|port=Az7\n";
    const auto base = static_cast<Offset>(bytes - end.size());
    constexpr std::string_view noise = "tickX|porX|AzX|stamX|hosX|";
    std::string block;
    while (block.size() < 8192) block += noise;

    Matcher ticket("(ticket)=([0-9]{2,4})\\|");
    Matcher port("([A-Za-z0-9=|]+)DONE$");
    Matcher exact("([A-Z][a-z])([0-9])\\n$");
    Matcher absent("(?:stamp|host)=[a-z]+!");
    std::array<Matcher*, 4> rules{&ticket, &port, &exact, &absent};
    const std::array<std::size_t, 7> sizes{4093, 17, 8191, 513, 131, 257, 37};
    std::size_t index = 0;
    std::size_t sent = 0;
    while (sent < static_cast<std::size_t>(base)) {
        const auto length = std::min(sizes[index++ % sizes.size()], static_cast<std::size_t>(base) - sent);
        for (auto* rule : rules) rule->feed(std::string_view(block).substr(0, length));
        sent += length;
    }
    for (std::string_view fragment : {"tic", "ket=7", "21|p", "ort=A", "z7", "\n"}) {
        for (auto* rule : rules) rule->feed(fragment);
    }
    require_match(ticket, {base, base + 11, base, base + 6, base + 7, base + 10});
    require_match(port, {});
    require_match(exact, {base + 16, base + 20, base + 16, base + 18, base + 18, base + 19});
    require_match(absent, {});

    const auto seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    std::cout << "{\"ok\":true,\"seconds\":" << std::setprecision(9) << seconds
              << ",\"pathological\":2,\"bytes\":" << bytes << ",\"rules\":" << rules.size()
              << ",\"matches\":2}\n";
}

} // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") {
            run_file(argv[2]);
        } else if (argc == 2 && std::string_view(argv[1]) == "bench") {
            bench();
        } else {
            std::cerr << "usage: pikevm run <case.txt> | pikevm bench\n";
            return 2;
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "pikevm: " << error.what() << '\n';
        return 2;
    }
}
