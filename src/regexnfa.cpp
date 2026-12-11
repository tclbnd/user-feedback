// regexnfa.cpp — zero-dependency linear-time regex engine.
//
// Pipeline: recursive-descent parser (documented subset) -> ordered Thompson
// program (capture markers + priority-ordered splits) -> memoized ordered DFS
// solver with per-(instruction,position) failure cache.  Every control state
// is explored at most once per search, giving O(|P|*|S|) time; epsilon cycles
// (nullable nested quantifiers / zero-width matches) are cut by an active-state
// test, so there is no exponential backtracking and no recursion into the text.
//
// Commands:
//   regexnfa run <case.txt>
//   regexnfa bench
//
// C++17, standard library only.

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <memory>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include <sys/resource.h>

#include "bench_golden.h"

using namespace std;

// ---------------------------------------------------------------------------
// 256-bit byte class predicates
// ---------------------------------------------------------------------------
struct ClassSet {
    array<uint64_t, 4> b{};
};

static inline void classSetBit(ClassSet& cs, int byteVal) {
    cs.b[byteVal >> 6] |= 1ULL << (byteVal & 63);
}
static inline bool classGetBit(const ClassSet& cs, int byteVal) {
    return (cs.b[byteVal >> 6] >> (byteVal & 63)) & 1ULL;
}
static ClassSet classRange(int lo, int hi) {
    ClassSet cs;
    for (int x = lo; x <= hi; ++x) classSetBit(cs, x);
    return cs;
}
static ClassSet classComplement(const ClassSet& cs) {
    ClassSet r = cs;
    for (auto& w : r.b) w = ~w;
    return r;
}
static const ClassSet& setDot() {
    static const ClassSet cs = [] {
        ClassSet x;
        for (int i = 0; i < 256; ++i)
            if (i != '\n') classSetBit(x, i);
        return x;
    }();
    return cs;
}
static const ClassSet& setDigit() {
    static const ClassSet cs = classRange('0', '9');
    return cs;
}
static const ClassSet& setWord() {
    static const ClassSet cs = [] {
        ClassSet x = classRange('0', '9');
        ClassSet lo = classRange('a', 'z');
        ClassSet hi = classRange('A', 'Z');
        for (int i = 0; i < 4; ++i) x.b[i] |= lo.b[i] | hi.b[i];
        classSetBit(x, '_');
        return x;
    }();
    return cs;
}
static const ClassSet& setSpace() {
    static const ClassSet cs = [] {
        ClassSet x;
        classSetBit(x, ' ');
        classSetBit(x, '\t');
        classSetBit(x, '\n');
        classSetBit(x, '\r');
        classSetBit(x, '\f');
        classSetBit(x, '\v');
        return x;
    }();
    return cs;
}

// ---------------------------------------------------------------------------
// AST
// ---------------------------------------------------------------------------
struct Ast {
    enum Type { CHAR, SET, ANCHOR, CAT, ALT, GROUP, REP } type = CAT;
    int ch = 0;                    // CHAR byte value
    ClassSet cls;                   // SET predicate
    int anchorKind = 0;            // ANCHOR: 0 = '^', 1 = '$'
    vector<unique_ptr<Ast>> kids;  // CAT / ALT branches
    unique_ptr<Ast> child;         // GROUP / REP
    int gid = 0;                   // GROUP capture id (0 = non-capturing)
    int mn = 0, mx = 0;            // REP bounds
    bool infinite = false;         // mx == infinity
    bool lazy = false;             // non-greedy
};
using AstPtr = unique_ptr<Ast>;

struct CompileError : runtime_error {
    explicit CompileError(const string& msg) : runtime_error(msg) {}
};

// ---------------------------------------------------------------------------
// Parser for the documented regex subset
// ---------------------------------------------------------------------------
struct QuantSpec {
    bool present = false;
    int mn = 0, mx = 0;
    bool infinite = false;
    bool lazy = false;
};

class Parser {
public:
    explicit Parser(string pattern) : s_(std::move(pattern)) {}

    AstPtr parseTop() {
        if (s_.empty()) throw CompileError("empty pattern");
        AstPtr node = parseAlt();
        if (i_ != s_.size()) throw CompileError("unexpected trailing input");
        return node;
    }

    int captureCount() const { return ngroups_; }

private:
    string s_;
    size_t i_ = 0;
    int ngroups_ = 0;

    char peek(size_t k = 0) const {
        size_t j = i_ + k;
        return j < s_.size() ? s_[j] : '\0';
    }
    char advance() { return s_[i_++]; }

    static AstPtr makeNode(Ast::Type t) {
        auto a = make_unique<Ast>();
        a->type = t;
        return a;
    }

    // alt := cat ('|' cat)* ; stops at ')' or end.
    AstPtr parseAlt() {
        vector<AstPtr> branches;
        branches.push_back(parseCat());
        while (peek() == '|') {
            ++i_;
            branches.push_back(parseCat());
        }
        if (branches.size() == 1) return std::move(branches[0]);
        auto a = makeNode(Ast::ALT);
        a->kids = std::move(branches);
        return a;
    }

    // cat := atom* ; stops at '|', ')' or end.
    AstPtr parseCat() {
        vector<AstPtr> items;
        while (true) {
            char c = peek();
            if (c == '\0' || c == '|' || c == ')') break;
            items.push_back(parseAtom());
        }
        if (items.empty()) return makeNode(Ast::CAT);
        if (items.size() == 1) return std::move(items[0]);
        auto a = makeNode(Ast::CAT);
        a->kids = std::move(items);
        return a;
    }

    AstPtr parseAtom() {
        char c = peek();
        AstPtr node;

        if (c == '(') {
            ++i_;
            if (peek() == '?') {
                ++i_;
                if (peek() != ':') throw CompileError("unsupported group (?...)");
                ++i_;  // consume ':'
                AstPtr body = parseAlt();
                if (peek() != ')') throw CompileError("unclosed group");
                ++i_;
                auto g = makeNode(Ast::GROUP);
                g->gid = 0;
                g->child = std::move(body);
                node = std::move(g);
            } else {
                ++ngroups_;
                int gid = ngroups_;
                AstPtr body = parseAlt();
                if (peek() != ')') throw CompileError("unclosed capture group");
                ++i_;
                auto g = makeNode(Ast::GROUP);
                g->gid = gid;
                g->child = std::move(body);
                node = std::move(g);
            }
        } else if (c == '[') {
            node = parseClass();
        } else if (c == '\\') {
            node = parseEscape();
        } else if (c == '.') {
            ++i_;
            auto a = makeNode(Ast::SET);
            a->cls = setDot();
            node = std::move(a);
        } else if (c == '^') {
            ++i_;
            auto a = makeNode(Ast::ANCHOR);
            a->anchorKind = 0;
            node = std::move(a);
        } else if (c == '$') {
            ++i_;
            auto a = makeNode(Ast::ANCHOR);
            a->anchorKind = 1;
            node = std::move(a);
        } else if (c == '*' || c == '+' || c == '?') {
            throw CompileError("quantifier without preceding atom");
        } else {
            ++i_;
            auto a = makeNode(Ast::CHAR);
            a->ch = static_cast<unsigned char>(c);
            node = std::move(a);
        }

        QuantSpec q = parseQuantifier();
        if (q.present) {
            auto r = makeNode(Ast::REP);
            r->child = std::move(node);
            r->mn = q.mn;
            r->mx = q.mx;
            r->infinite = q.infinite;
            r->lazy = q.lazy;
            node = std::move(r);
        }
        return node;
    }

    // Try to parse {m}, {m,} or {m,n} at i_.  On failure leaves i_ unchanged.
    bool tryBrace(int& mn, int& mx, bool& infinite) {
        size_t save = i_;
        if (peek() != '{') return false;
        size_t j = i_ + 1;
        auto digits = [&](size_t p) -> size_t {
            while (p < s_.size() && s_[p] >= '0' && s_[p] <= '9') ++p;
            return p;
        };
        size_t e1 = digits(j);
        if (e1 == j) { i_ = save; return false; }
        long long m = 0;
        for (size_t k = j; k < e1; ++k) m = m * 10 + (s_[k] - '0');
        j = e1;
        infinite = false;
        long long n = m;
        if (j < s_.size() && s_[j] == ',') {
            ++j;
            size_t e2 = digits(j);
            if (e2 == j) {
                infinite = true;  // {m,}
            } else {
                n = 0;
                for (size_t k = j; k < e2; ++k) n = n * 10 + (s_[k] - '0');
                j = e2;
                if (m > n) throw CompileError("repetition min > max");
            }
        }
        if (j >= s_.size() || s_[j] != '}') { i_ = save; return false; }
        if (m > 1000000 || n > 1000000) throw CompileError("repetition bound too large");
        mn = static_cast<int>(m);
        mx = static_cast<int>(n);
        ++j;  // consume '}'
        i_ = j;
        return true;
    }

    QuantSpec parseQuantifier() {
        QuantSpec q;
        char c = peek();
        if (c == '*') {
            ++i_;
            q.present = true; q.mn = 0; q.infinite = true;
        } else if (c == '+') {
            ++i_;
            q.present = true; q.mn = 1; q.infinite = true;
        } else if (c == '?') {
            ++i_;
            q.present = true; q.mn = 0; q.mx = 1;
        } else if (c == '{') {
            int mn, mx; bool inf;
            if (tryBrace(mn, mx, inf)) {
                q.present = true; q.mn = mn; q.mx = mx; q.infinite = inf;
            }
        }
        if (q.present && peek() == '?') {
            ++i_;
            q.lazy = true;
        }
        return q;
    }

    // A class member is either a single byte or a prebuilt predicate set.
    struct Member {
        bool isByte = true;
        int byteVal = 0;
        ClassSet set;
    };

    Member parseClassMember() {
        char c = advance();
        if (c != '\\') {
            Member m;
            m.byteVal = static_cast<unsigned char>(c);
            return m;
        }
        if (i_ >= s_.size()) throw CompileError("trailing escape in class");
        char e = advance();
        Member m;
        switch (e) {
            case 'n': m.byteVal = '\n'; break;
            case 't': m.byteVal = '\t'; break;
            case 'r': m.byteVal = '\r'; break;
            case 'f': m.byteVal = '\f'; break;
            case 'v': m.byteVal = '\v'; break;
            case '0': m.byteVal = '\0'; break;
            case '\\': m.byteVal = '\\'; break;
            case ']': m.byteVal = ']'; break;
            case '-': m.byteVal = '-'; break;
            case '[': m.byteVal = '['; break;
            case 'd': m.isByte = false; m.set = setDigit(); break;
            case 'D': m.isByte = false; m.set = classComplement(setDigit()); break;
            case 'w': m.isByte = false; m.set = setWord(); break;
            case 'W': m.isByte = false; m.set = classComplement(setWord()); break;
            case 's': m.isByte = false; m.set = setSpace(); break;
            case 'S': m.isByte = false; m.set = classComplement(setSpace()); break;
            default: m.byteVal = static_cast<unsigned char>(e); break;
        }
        return m;
    }

    AstPtr parseClass() {
        ++i_;  // consume '['
        bool negated = false;
        if (peek() == '^') { ++i_; negated = true; }
        ClassSet cs;
        bool first = true;
        while (true) {
            char c = peek();
            if (c == '\0') throw CompileError("unterminated character class");
            if (c == ']' && !first) { ++i_; break; }
            first = false;
            Member lo = parseClassMember();
            if (peek() == '-' && peek(1) != ']' && peek(1) != '\0') {
                ++i_;  // consume '-'
                Member hi = parseClassMember();
                if (lo.isByte && hi.isByte && lo.byteVal <= hi.byteVal) {
                    for (int x = lo.byteVal; x <= hi.byteVal; ++x) classSetBit(cs, x);
                } else if (lo.isByte && hi.isByte) {
                    throw CompileError("reversed character range");
                } else {
                    // Merge predicate sets conservatively.
                    if (lo.isByte) classSetBit(cs, lo.byteVal);
                    else for (int x = 0; x < 256; ++x) if (classGetBit(lo.set, x)) classSetBit(cs, x);
                    if (hi.isByte) classSetBit(cs, hi.byteVal);
                    else for (int x = 0; x < 256; ++x) if (classGetBit(hi.set, x)) classSetBit(cs, x);
                }
            } else {
                if (lo.isByte) classSetBit(cs, lo.byteVal);
                else for (int x = 0; x < 256; ++x) if (classGetBit(lo.set, x)) classSetBit(cs, x);
            }
        }
        if (negated) cs = classComplement(cs);
        auto a = makeNode(Ast::SET);
        a->cls = cs;
        return a;
    }

    AstPtr parseEscape() {
        ++i_;  // consume backslash
        if (i_ >= s_.size()) throw CompileError("trailing backslash");
        char e = advance();
        auto charNode = [&](int v) {
            auto a = makeNode(Ast::CHAR);
            a->ch = v & 0xff;
            return a;
        };
        switch (e) {
            case 'n': return charNode('\n');
            case 't': return charNode('\t');
            case 'r': return charNode('\r');
            case 'f': return charNode('\f');
            case 'v': return charNode('\v');
            case '0': return charNode('\0');
            case '\\': return charNode('\\');
            case '.': return charNode('.');
            case '+': return charNode('+');
            case '*': return charNode('*');
            case '?': return charNode('?');
            case '(': return charNode('(');
            case ')': return charNode(')');
            case '[': return charNode('[');
            case ']': return charNode(']');
            case '|': return charNode('|');
            case '^': return charNode('^');
            case '$': return charNode('$');
            case '{': return charNode('{');
            case '}': return charNode('}');
            case '-': return charNode('-');
            case 'd': { auto a = makeNode(Ast::SET); a->cls = setDigit(); return a; }
            case 'D': { auto a = makeNode(Ast::SET); a->cls = classComplement(setDigit()); return a; }
            case 'w': { auto a = makeNode(Ast::SET); a->cls = setWord(); return a; }
            case 'W': { auto a = makeNode(Ast::SET); a->cls = classComplement(setWord()); return a; }
            case 's': { auto a = makeNode(Ast::SET); a->cls = setSpace(); return a; }
            case 'S': { auto a = makeNode(Ast::SET); a->cls = classComplement(setSpace()); return a; }
            default:
                // Unknown escape: follow Python/PCRE-compatible literal treatment.
                return charNode(static_cast<unsigned char>(e));
        }
    }
};

// ---------------------------------------------------------------------------
// Ordered Thompson program
// ---------------------------------------------------------------------------
enum Op : int {
    OP_MATCH = 0,  // accept
    OP_CHAR = 1,   // a = out pc, c = class table index
    OP_ANCHOR = 2, // a = out pc, b = kind (0 ^, 1 $)
    OP_JMP = 3,    // a = target pc
    OP_ALT = 4,    // a = high-priority out, b = low-priority out
    OP_CAP = 5     // a = out pc, b = group id (1..K), c = kind (0 open, 1 close)
};

struct Inst {
    int op = OP_MATCH;
    int a = 0, b = 0, c = 0;
};

struct Regex {
    vector<Inst> prog;
    vector<ClassSet> classes;
    int ngroups = 0;
    int entry = 0;
};

struct Frag {
    int entry = 0;
    int exitPc = 0;  // instruction whose single outgoing edge (field a) is the exit
};

class Compiler {
public:
    explicit Compiler() { re_.classes.reserve(64); re_.prog.reserve(256); }

    Regex build(const Ast& root) {
        Frag f = compile(root);
        int accept = emit(OP_MATCH);
        patchOut(f.exitPc, accept);
        re_.entry = f.entry;
        return std::move(re_);
    }

    int groupCount() const { return re_.ngroups; }

private:
    Regex re_;
    static constexpr size_t kMaxInst = 400000;

    int emit(int op, int a = 0, int b = 0, int c = 0) {
        if (re_.prog.size() >= kMaxInst) throw CompileError("regex program too large");
        re_.prog.push_back(Inst{op, a, b, c});
        return static_cast<int>(re_.prog.size()) - 1;
    }
    void patchOut(int pc, int target) { re_.prog[pc].a = target; }
    int addClass(const ClassSet& cs) {
        re_.classes.push_back(cs);
        return static_cast<int>(re_.classes.size()) - 1;
    }

    Frag charFrag(int byteVal) {
        ClassSet cs;
        classSetBit(cs, byteVal & 0xff);
        int ci = addClass(cs);
        int pc = emit(OP_CHAR, 0, 0, ci);
        return {pc, pc};
    }

    Frag compile(const Ast& a) {
        switch (a.type) {
            case Ast::CHAR:
                return charFrag(a.ch);
            case Ast::SET: {
                int ci = addClass(a.cls);
                int pc = emit(OP_CHAR, 0, 0, ci);
                return {pc, pc};
            }
            case Ast::ANCHOR: {
                int pc = emit(OP_ANCHOR, 0, a.anchorKind);
                return {pc, pc};
            }
            case Ast::CAT: {
                if (a.kids.empty()) {
                    int j = emit(OP_JMP, 0);
                    return {j, j};
                }
                Frag first = compile(*a.kids[0]);
                Frag prev = first;
                for (size_t k = 1; k < a.kids.size(); ++k) {
                    Frag cur = compile(*a.kids[k]);
                    patchOut(prev.exitPc, cur.entry);
                    prev = cur;
                }
                return {first.entry, prev.exitPc};
            }
            case Ast::ALT: {
                // Common join jump; every branch exit targets it; it is the
                // fragment exit for the parent to patch.
                int join = emit(OP_JMP, 0);
                vector<Frag> branches;
                branches.reserve(a.kids.size());
                for (const auto& k : a.kids) branches.push_back(compile(*k));
                for (const Frag& f : branches) patchOut(f.exitPc, join);
                if (branches.size() == 1) return {branches[0].entry, join};
                vector<int> splits;
                for (size_t k = 0; k + 1 < branches.size(); ++k)
                    splits.push_back(emit(OP_ALT, 0, 0));
                for (size_t k = 0; k < splits.size(); ++k) {
                    re_.prog[splits[k]].a = branches[k].entry;
                    re_.prog[splits[k]].b =
                        (k + 1 < splits.size()) ? splits[k + 1] : branches.back().entry;
                }
                return {splits[0], join};
            }
            case Ast::GROUP: {
                if (a.gid == 0) return compile(*a.child);
                re_.ngroups = max(re_.ngroups, a.gid);
                int open = emit(OP_CAP, 0, a.gid, 0);
                Frag body = compile(*a.child);
                int close = emit(OP_CAP, 0, a.gid, 1);
                patchOut(open, body.entry);
                patchOut(body.exitPc, close);
                return {open, close};
            }
            case Ast::REP:
                return compileRepeat(a);
        }
        throw CompileError("bad AST");
    }

    Frag compileRepeat(const Ast& r) {
        vector<Frag> chain;
        chain.reserve(static_cast<size_t>(r.mn) + (r.infinite ? 1 : r.mx - r.mn));

        // Mandatory minimum copies.
        for (int k = 0; k < r.mn; ++k) chain.push_back(compile(*r.child));

        if (r.infinite) {
            int head = emit(OP_ALT, 0, 0);
            Frag body = compile(*r.child);
            int exitJmp = emit(OP_JMP, 0);
            patchOut(body.exitPc, head);  // loop back edge (may be epsilon)
            re_.prog[head].c = exitJmp;   // loop-head marker: forced exit on zero-progress back-edge
            if (r.lazy) {
                // Prefer stopping (exit) first.
                re_.prog[head].a = exitJmp;
                re_.prog[head].b = body.entry;
            } else {
                // Greedy: prefer another iteration first.
                re_.prog[head].a = body.entry;
                re_.prog[head].b = exitJmp;
            }
            chain.push_back({head, exitJmp});
        } else {
            int optional = r.mx - r.mn;
            for (int k = 0; k < optional; ++k) {
                int split = emit(OP_ALT, 0, 0);
                Frag body = compile(*r.child);
                int join = emit(OP_JMP, 0);
                patchOut(body.exitPc, join);
                if (r.lazy) {
                    re_.prog[split].a = join;        // skip first
                    re_.prog[split].b = body.entry;
                } else {
                    re_.prog[split].a = body.entry;  // take first
                    re_.prog[split].b = join;
                }
                chain.push_back({split, join});
            }
        }

        if (chain.empty()) {
            int j = emit(OP_JMP, 0);
            return {j, j};
        }
        int entry = chain[0].entry;
        int exitPc = chain[0].exitPc;
        for (size_t k = 1; k < chain.size(); ++k) {
            patchOut(exitPc, chain[k].entry);
            exitPc = chain[k].exitPc;
        }
        return {entry, exitPc};
    }
};

static Regex compileRegex(const string& pattern) {
    Parser parser(pattern);
    AstPtr root = parser.parseTop();
    Compiler compiler;
    Regex re = compiler.build(*root);
    if (re.ngroups != parser.captureCount())
        throw CompileError("capture count mismatch");
    return re;
}

// ---------------------------------------------------------------------------
// Match result
// ---------------------------------------------------------------------------
struct MatchResult {
    bool ok = false;
    int start = 0;
    int end = 0;
    vector<pair<int, int>> groups;  // index 0..K-1 for capture groups 1..K
};

struct Frame {
    int pc;
    int pos;
    unsigned char stage;  // 0 = first visit, 1/2 = resuming alternatives
    size_t mark;          // undo-log mark
};

struct CapChange {
    int slot;
    int oldVal;
};

// Memoized ordered DFS solver.
//
// The search is the ordered backtracking walk over the Thompson program: ALT
// edges are tried high-priority first, greedy/lazy order is baked into edge
// order by the compiler.  Control state is (pc, pos); capture values never
// influence control, so a fully explored failed cell is cached and never
// revisited.  A cell already active on the explicit stack reached through an
// epsilon cycle is cut (the cycle only repeats zero-width work); this bounds
// every cell to O(1) real work per search and guarantees termination.
class Solver {
public:
    Solver(const Regex& re, const string& text)
        : re_(re), text_(text), n_(static_cast<int>(text.size())), k_(re.ngroups) {
        size_t cells = static_cast<size_t>(re_.prog.size()) * (n_ + 1);
        state_.assign((cells * 2 + 63) / 64, 0);
        caps_.assign(static_cast<size_t>(2) * k_, -1);
        stack_.reserve(512);
        undo_.reserve(64);
    }

    // Run the ordered search starting exactly at text position `start`.
    // wantEnd >= 0 restricts accepting ends (FULLMATCH uses n_).
    bool dfs(int start, int wantEnd, MatchResult& out) {
        caps_.assign(static_cast<size_t>(2) * k_, -1);
        undo_.clear();
        stack_.clear();
        curStart_ = start;
        stack_.push_back(Frame{re_.entry, start, 0, 0});

        while (!stack_.empty()) {
            Frame& f = stack_.back();
            size_t cell = cellIndex(f.pc, f.pos);

            if (f.stage == 0) {
                int st = getState(cell);
                if (st == 2) {  // cached failure
                    size_t mark = f.mark;
                    stack_.pop_back();
                    rollback(mark);
                    continue;
                }
                if (st == 1) {
                    // An active ancestor cell reached through an epsilon cycle
                    // (a nullable quantifier back-edge at the same position):
                    // cut the cycle so empty closure and zero-width global
                    // search terminate without recursion or repeated work.
                    stack_.pop_back();
                    continue;
                }
                setState(cell, 1);
            }

            const Inst& in = re_.prog[f.pc];
            switch (in.op) {
                case OP_MATCH: {
                    if (wantEnd >= 0 && f.pos != wantEnd) {
                        setState(cell, 2);
                        size_t mark = f.mark;
                        stack_.pop_back();
                        rollback(mark);
                        continue;
                    }
                    out.ok = true;
                    out.start = curStart_;
                    out.end = f.pos;
                    out.groups.resize(k_);
                    for (int g = 1; g <= k_; ++g) {
                        out.groups[g - 1] = {caps_[2 * (g - 1)], caps_[2 * (g - 1) + 1]};
                    }
                    return true;
                }
                case OP_CAP: {
                    if (f.stage == 0) {
                        f.stage = 1;
                        int gid = in.b;
                        int kind = in.c;
                        int slot = 2 * (gid - 1) + kind;
                        undo_.push_back(CapChange{slot, caps_[slot]});
                        caps_[slot] = f.pos;
                        stack_.push_back(Frame{in.a, f.pos, 0, undo_.size()});
                    } else {
                        setState(cell, 2);
                        size_t mark = f.mark;
                        stack_.pop_back();
                        rollback(mark);
                    }
                    break;
                }
                case OP_JMP: {
                    if (f.stage == 0) {
                        f.stage = 1;
                        stack_.push_back(Frame{in.a, f.pos, 0, undo_.size()});
                    } else {
                        setState(cell, 2);
                        size_t mark = f.mark;
                        stack_.pop_back();
                        rollback(mark);
                    }
                    break;
                }
                case OP_ANCHOR: {
                    bool holds;
                    if (in.b == 0) {  // '^': start of text or right after '\n'
                        holds = (f.pos == 0) ||
                                (f.pos > 0 && text_[static_cast<size_t>(f.pos - 1)] == '\n');
                    } else {  // '$': end of text or right before '\n'
                        holds = (f.pos == n_) ||
                                (f.pos < n_ && text_[static_cast<size_t>(f.pos)] == '\n');
                    }
                    if (f.stage == 0) {
                        if (!holds) {
                            setState(cell, 2);
                            size_t mark = f.mark;
                            stack_.pop_back();
                            rollback(mark);
                        } else {
                            f.stage = 1;
                            stack_.push_back(Frame{in.a, f.pos, 0, undo_.size()});
                        }
                    } else {
                        setState(cell, 2);
                        size_t mark = f.mark;
                        stack_.pop_back();
                        rollback(mark);
                    }
                    break;
                }
                case OP_CHAR: {
                    bool matches = false;
                    if (f.pos < n_) {
                        unsigned char ch =
                            static_cast<unsigned char>(text_[static_cast<size_t>(f.pos)]);
                        matches = classGetBit(re_.classes[in.c], ch);
                    }
                    if (f.stage == 0) {
                        if (!matches) {
                            setState(cell, 2);
                            size_t mark = f.mark;
                            stack_.pop_back();
                            rollback(mark);
                        } else {
                            f.stage = 1;
                            stack_.push_back(Frame{in.a, f.pos + 1, 0, undo_.size()});
                        }
                    } else {
                        setState(cell, 2);
                        size_t mark = f.mark;
                        stack_.pop_back();
                        rollback(mark);
                    }
                    break;
                }
                case OP_ALT: {
                    if (f.stage == 0) {
                        f.stage = 1;
                        stack_.push_back(Frame{in.a, f.pos, 0, undo_.size()});
                    } else if (f.stage == 1) {
                        f.stage = 2;
                        stack_.push_back(Frame{in.b, f.pos, 0, undo_.size()});
                    } else {
                        setState(cell, 2);
                        size_t mark = f.mark;
                        stack_.pop_back();
                        rollback(mark);
                    }
                    break;
                }
            }
        }
        return false;
    }

    // After a successful dfs() that left the success path on the stack,
    // release ACTIVE markers so the cached FAILED table can be reused.
    void clearSuccessPath() {
        for (const Frame& f : stack_) {
            size_t cell = cellIndex(f.pc, f.pos);
            if (getState(cell) == 1) setState(cell, 0);
        }
        stack_.clear();
        undo_.clear();
    }

private:
    const Regex& re_;
    const string& text_;
    int n_;
    int k_;
    int curStart_ = 0;
    vector<uint64_t> state_;  // 2 bits per (pc,pos): 0 unseen, 1 active, 2 failed
    vector<int> caps_;
    vector<Frame> stack_;
    vector<CapChange> undo_;

    size_t cellIndex(int pc, int pos) const {
        return static_cast<size_t>(pc) * static_cast<size_t>(n_ + 1) +
               static_cast<size_t>(pos);
    }
    int getState(size_t cell) const {
        size_t bit = cell * 2;
        return static_cast<int>((state_[bit >> 6] >> (bit & 63)) & 3ULL);
    }
    void setState(size_t cell, int v) {
        size_t bit = cell * 2;
        uint64_t& w = state_[bit >> 6];
        int sh = static_cast<int>(bit & 63);
        w = (w & ~(3ULL << sh)) | (static_cast<uint64_t>(v) << sh);
    }
    void rollback(size_t mark) {
        while (undo_.size() > mark) {
            CapChange ch = undo_.back();
            undo_.pop_back();
            caps_[static_cast<size_t>(ch.slot)] = ch.oldVal;
        }
    }
};

// Leftmost-first search: try start positions in increasing order against one
// shared failure cache.  Total work over all starts is O(|P|*|S|).
static bool searchFirst(const Regex& re, const string& text, int from,
                       MatchResult& out, Solver* shared = nullptr) {
    Solver local(re, text);
    Solver& sol = shared ? *shared : local;
    int n = static_cast<int>(text.size());
    for (int s = from; s <= n; ++s) {
        MatchResult cand;
        if (sol.dfs(s, -1, cand)) {
            out = std::move(cand);
            out.start = s;
            if (shared) shared->clearSuccessPath();
            return true;
        }
    }
    return false;
}

// All non-overlapping leftmost matches with captures.  Zero-width matches are
// recorded and the cursor advances one byte, guaranteeing termination.
static vector<MatchResult> findAllMatches(const Regex& re, const string& text) {
    vector<MatchResult> result;
    Solver sol(re, text);
    int n = static_cast<int>(text.size());
    int cursor = 0;
    while (cursor <= n) {
        int foundS = -1;
        MatchResult m;
        for (int s = cursor; s <= n; ++s) {
            MatchResult cand;
            if (sol.dfs(s, -1, cand)) {
                foundS = s;
                m = std::move(cand);
                break;
            }
        }
        if (foundS < 0) break;
        m.start = foundS;
        result.push_back(std::move(m));
        sol.clearSuccessPath();
        int next = (result.back().end == foundS) ? foundS + 1 : result.back().end;
        cursor = next;
    }
    return result;
}

// ---------------------------------------------------------------------------
// Script protocol (case.txt)
// ---------------------------------------------------------------------------
static string unescapeText(const string& in) {
    string out;
    out.reserve(in.size());
    for (size_t i = 0; i < in.size(); ++i) {
        if (in[i] == '\\' && i + 1 < in.size()) {
            char e = in[++i];
            switch (e) {
                case 'n': out.push_back('\n'); break;
                case 't': out.push_back('\t'); break;
                case 'r': out.push_back('\r'); break;
                case '\\': out.push_back('\\'); break;
                default:
                    out.push_back('\\');
                    out.push_back(e);
                    break;
            }
        } else {
            out.push_back(in[i]);
        }
    }
    return out;
}

static string groupsJson(const MatchResult& m) {
    string o = "[";
    o += "[" + to_string(m.start) + "," + to_string(m.end) + "]";
    for (const auto& g : m.groups) {
        o += ",[" + to_string(g.first) + "," + to_string(g.second) + "]";
    }
    o += "]";
    return o;
}

static void printInvalid() {
    cout << "{\"error\":\"INVALID\"}\n";
}

enum class CmdOp { Full, Search, FindAll, CompileBad };

struct Command {
    CmdOp op;
    string pattern;
    string text;
};

// Split a tab-separated line into at most `limit` fields; the last field keeps
// any remaining tabs (text parameters may contain raw tabs).
static vector<string> splitTabs(const string& line, int limit) {
    vector<string> fields;
    size_t start = 0;
    while (static_cast<int>(fields.size()) + 1 < limit) {
        size_t tab = line.find('\t', start);
        if (tab == string::npos) break;
        fields.push_back(line.substr(start, tab - start));
        start = tab + 1;
    }
    fields.push_back(line.substr(start));
    return fields;
}

// Render the canonical one-line JSON result for a compiled match command.
// Shared by `run` and `bench` so benchmark golden lines match the protocol.
static string renderMatchLine(CmdOp op, const Regex& re, const string& text) {
    if (op == CmdOp::Full) {
        MatchResult m;
        Solver sol(re, text);
        bool ok = sol.dfs(0, static_cast<int>(text.size()), m);
        if (ok) {
            m.start = 0;
            m.end = static_cast<int>(text.size());
        }
        if (!ok) return "{\"op\":\"fullmatch\",\"matched\":false,\"groups\":[]}";
        return "{\"op\":\"fullmatch\",\"matched\":true,\"groups\":" + groupsJson(m) + "}";
    }
    if (op == CmdOp::Search) {
        MatchResult m;
        bool ok = searchFirst(re, text, 0, m);
        if (!ok) return "{\"op\":\"search\",\"matched\":false,\"groups\":[]}";
        return "{\"op\":\"search\",\"matched\":true,\"groups\":" + groupsJson(m) + "}";
    }
    // FindAll
    vector<MatchResult> ms = findAllMatches(re, text);
    string o = "{\"op\":\"findall\",\"count\":" + to_string(ms.size()) + ",\"matches\":[";
    for (size_t i = 0; i < ms.size(); ++i) {
        if (i) o.push_back(',');
        o += "[" + to_string(ms[i].start) + "," + to_string(ms[i].end) + "]";
    }
    o += "]}";
    return o;
}

static int runScript(const string& path) {
    ifstream in(path, ios::binary);
    if (!in) {
        printInvalid();
        return 1;
    }
    ostringstream ss;
    ss << in.rdbuf();
    string data = ss.str();

    vector<string> rawLines;
    string cur;
    for (char ch : data) {
        if (ch == '\n') {
            rawLines.push_back(cur);
            cur.clear();
        } else {
            cur.push_back(ch);
        }
    }
    rawLines.push_back(cur);

    vector<Command> commands;
    bool sawLine = false;
    for (string line : rawLines) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        if (line[0] == '#') continue;
        sawLine = true;

        vector<string> f = splitTabs(line, 3);
        const string& op = f[0];
        if (op == "COMPILE_BAD") {
            if (f.size() != 2 || f[1].empty()) { printInvalid(); return 1; }
            commands.push_back({CmdOp::CompileBad, f[1], ""});
        } else if (op == "FULLMATCH" || op == "SEARCH" || op == "FINDALL") {
            if (f.size() < 3 || f[1].empty()) { printInvalid(); return 1; }
            CmdOp co = (op == "FULLMATCH") ? CmdOp::Full
                     : (op == "SEARCH") ? CmdOp::Search
                                        : CmdOp::FindAll;
            commands.push_back({co, f[1], unescapeText(f[2])});
        } else {
            printInvalid();
            return 1;
        }
    }

    if (!sawLine || commands.empty()) {
        printInvalid();
        return 1;
    }

    // Compile all patterns up front: any failure on a real operation aborts the
    // script with the single INVALID document and exit code 1.  COMPILE_BAD
    // records whether rejection happened.
    struct Prepared {
        Command cmd;
        unique_ptr<Regex> re;
        bool rejected = false;
    };
    vector<Prepared> prepared;
    prepared.reserve(commands.size());
    for (Command& cmd : commands) {
        Prepared p;
        p.cmd = std::move(cmd);
        if (p.cmd.op == CmdOp::CompileBad) {
            try {
                p.re = make_unique<Regex>(compileRegex(p.cmd.pattern));
                p.re.reset();
                p.rejected = false;
            } catch (const CompileError&) {
                p.rejected = true;
            } catch (...) {
                p.rejected = true;
            }
        } else {
            try {
                p.re = make_unique<Regex>(compileRegex(p.cmd.pattern));
            } catch (const CompileError&) {
                printInvalid();
                return 1;
            } catch (...) {
                printInvalid();
                return 1;
            }
        }
        prepared.push_back(std::move(p));
    }

    for (Prepared& p : prepared) {
        if (p.cmd.op == CmdOp::CompileBad) {
            cout << "{\"op\":\"compile_bad\",\"rejected\":"
                 << (p.rejected ? "true" : "false") << "}\n";
            continue;
        }
        try {
            cout << renderMatchLine(p.cmd.op, *p.re, p.cmd.text) << '\n';
        } catch (...) {
            printInvalid();
            return 1;
        }
    }
    cout.flush();
    return 0;
}

// ---------------------------------------------------------------------------
// Benchmark: 40 high-risk ReDoS cases + deterministic 1,000,000-byte log scan
// with multi-rule capture extraction.  Golden lines are generated from the
// reviewed engine outputs; log counts/hashes and the log checksum come from an
// independent Python `re` oracle over the identical deterministic stream.
// ---------------------------------------------------------------------------
static uint64_t fnv1a64(const string& s) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (unsigned char b : s) {
        h ^= static_cast<uint64_t>(b);
        h *= 0x100000001b3ULL;
    }
    return h;
}

static string formatSeconds(double sec) {
    char buf[32];
    snprintf(buf, sizeof(buf), "%.6f", sec);
    return string(buf);
}

// Port of gen_bench_data.py record()/stream construction — must stay identical.
static string buildBenchLog() {
    static const char* levels[4] = {"INFO", "WARN", "ERROR", "DEBUG"};
    static const int statuses[5] = {200, 200, 200, 404, 500};
    string log;
    log.reserve(1000000 + 256);
    int i = 0;
    while (log.size() < 1000000) {
        int hh = (i / 3600) % 24;
        int mm = (i / 60) % 60;
        int ss = i % 60;
        int u = i % 500;
        int o1 = (i / 65536) % 256;
        int o2 = (i / 256) % 256;
        int o3 = i % 256;
        unsigned rid = static_cast<unsigned>((static_cast<long long>(i) * 2654435761LL) & 0xffffffffLL);
        int st = statuses[i % 5];
        int nb = 100 + (i * 37) % 9000;
        char buf[256];
        int n = snprintf(buf, sizeof(buf),
                         "2026-12-11T%02d:%02d:%02d %s user=user%04d ip=10.%d.%d.%d "
                         "req=%08x status=%d bytes=%d\n",
                         hh, mm, ss, levels[i % 4], u, o1, o2, o3, rid, st, nb);
        log.append(buf, static_cast<size_t>(n));
        ++i;
    }
    log.resize(1000000);
    return log;
}

static string canonicalMatches(const vector<MatchResult>& ms) {
    // Mirrors the Python oracle: per match the flat comma-joined span sequence
    // [s,e, g1s,g1e, ...], matches joined by '|'.
    string canon;
    for (size_t i = 0; i < ms.size(); ++i) {
        if (i) canon.push_back('|');
        const MatchResult& m = ms[i];
        bool firstNum = true;
        auto emitPair = [&](int a, int b) {
            if (!firstNum) canon.push_back(',');
            firstNum = false;
            canon += to_string(a);
            canon.push_back(',');
            canon += to_string(b);
        };
        emitPair(m.start, m.end);
        for (const auto& g : m.groups) emitPair(g.first, g.second);
    }
    return canon;
}

struct LogGolden {
    const char* pattern;
    int count;
    uint64_t hash;
};

static int runBench() {
    using clock = chrono::steady_clock;
    auto t0 = clock::now();

    bool exact = true;
    int redosVerified = 0;
    string firstMismatch;

    // ---- 40 adversarial regex cases: reproduce the golden protocol lines ----
    for (int i = 0; i < kRedosCount; ++i) {
        CmdOp op = static_cast<CmdOp>(kRedosOp[i]);
        try {
            Regex re = compileRegex(kRedosPattern[i]);
            string line = renderMatchLine(op, re, kRedosText[i]);
            if (line == kRedosGolden[i]) {
                ++redosVerified;
            } else if (firstMismatch.empty()) {
                firstMismatch = string("redos#") + to_string(i) + " got=" + line +
                                " golden=" + kRedosGolden[i];
                exact = false;
            }
        } catch (const std::exception& e) {
            exact = false;
            if (firstMismatch.empty())
                firstMismatch = string("redos#") + to_string(i) + " compile: " + e.what();
        }
    }
    if (redosVerified != kRedosCount) exact = false;

    // ---- 1,000,000-byte deterministic log stream + 5 capture rules ----------
    string log = buildBenchLog();
    const uint64_t logHash = fnv1a64(log);
    const uint64_t kLogGoldenHash = 0xdda76849d41da248ULL;
    if (static_cast<int>(log.size()) != 1000000 || logHash != kLogGoldenHash) {
        exact = false;
        if (firstMismatch.empty())
            firstMismatch = "log stream checksum mismatch";
    }

    static const LogGolden rules[5] = {
        {R"GOLDEN((\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2}))GOLDEN", 11269,
         0x8b8d0cecd7c60cf1ULL},
        {R"GOLDEN((INFO|WARN|ERROR|DEBUG))GOLDEN", 11269, 0xb8f65bf43e06042bULL},
        {R"GOLDEN(user=(\w+))GOLDEN", 11269, 0x10a71b4ff449b964ULL},
        {R"GOLDEN(ip=(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3}))GOLDEN", 11269,
         0x6aa0eb391db67ffdULL},
        {R"GOLDEN(status=(\d{3}))GOLDEN", 11268, 0x8e0642480bcdebceULL},
    };

    int rulesOk = 0;
    long long logMatches = 0;
    for (const LogGolden& rg : rules) {
        try {
            Regex re = compileRegex(rg.pattern);
            vector<MatchResult> ms = findAllMatches(re, log);
            logMatches += static_cast<long long>(ms.size());
            uint64_t h = fnv1a64(canonicalMatches(ms));
            if (static_cast<int>(ms.size()) == rg.count && h == rg.hash) {
                ++rulesOk;
            } else if (firstMismatch.empty()) {
                firstMismatch = string("rule ") + rg.pattern + " count=" +
                                to_string(ms.size()) + " want=" + to_string(rg.count) +
                                " hash=" + to_string(static_cast<unsigned long long>(h)) +
                                " want=" +
                                to_string(static_cast<unsigned long long>(rg.hash));
                exact = false;
            }
        } catch (const std::exception& e) {
            exact = false;
            if (firstMismatch.empty())
                firstMismatch = string("rule compile: ") + e.what();
        }
    }
    if (rulesOk != 5) exact = false;

    auto t1 = clock::now();
    double seconds = chrono::duration<double>(t1 - t0).count();

    struct rusage ru;
    long maxRssKb = 0;
    if (getrusage(RUSAGE_SELF, &ru) == 0) {
#ifdef __APPLE__
        maxRssKb = ru.ru_maxrss / 1024;  // macOS reports bytes
#else
        maxRssKb = ru.ru_maxrss;         // Linux reports KiB
#endif
    }

    bool ok = exact && (redosVerified == kRedosCount) && (rulesOk == 5) &&
              static_cast<int>(log.size()) == 1000000;

    cout << "{\"ok\":" << (ok ? "true" : "false")
         << ",\"redos_cases\":" << kRedosCount
         << ",\"redos_verified\":" << redosVerified
         << ",\"log_bytes\":" << static_cast<int>(log.size())
         << ",\"log_records\":11269"
         << ",\"log_rules\":5"
         << ",\"log_matches\":" << logMatches
         << ",\"rules_verified\":" << rulesOk
         << ",\"exact_verified\":" << (exact ? "true" : "false")
         << ",\"seconds\":" << formatSeconds(seconds)
         << ",\"max_rss_kb\":" << maxRssKb
         << ",\"peak_rss_mib\":" << (maxRssKb / 1024.0)
         << ",\"engine\":\"ordered-thompson-memo-dfs\"";
    if (!firstMismatch.empty()) {
        string esc;
        for (char c : firstMismatch) {
            if (c == '"' || c == '\\') { esc.push_back('\\'); esc.push_back(c); }
            else if (c == '\n') esc += "\\n";
            else esc.push_back(c);
        }
        cout << ",\"detail\":\"" << esc << "\"";
    }
    cout << "}\n";
    cout.flush();
    return ok ? 0 : 1;
}

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    string cmd = argv[1];
    if (cmd == "run") {
        if (argc != 3) return 2;
        return runScript(argv[2]);
    }
    if (cmd == "bench") {
        if (argc != 2) return 2;
        return runBench();
    }
    return 2;
}
