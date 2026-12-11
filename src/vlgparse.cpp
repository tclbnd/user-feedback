// vlgparse - zero-dependency synthesizable Verilog subset lint + cycle-accurate simulator.
#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <functional>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include <sys/resource.h>

using u64 = std::uint64_t;

struct VlgError : std::exception {
    std::string code;
    explicit VlgError(std::string c) : code(std::move(c)) {}
    const char* what() const noexcept override { return code.c_str(); }
};

[[noreturn]] static void fail(const char* code = "INVALID") { throw VlgError(code); }

// ---------------------------------------------------------------------------
// Lexer
// ---------------------------------------------------------------------------
enum class TK { Ident, Number, Symbol, End };

struct Token {
    TK kind = TK::End;
    std::string text;
    int line = 1;
};

static bool isIdentStart(int c) { return std::isalpha(static_cast<unsigned char>(c)) || c == '_'; }
static bool isIdentChar(int c) {
    return std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '$';
}

static std::vector<Token> lex(const std::string& src) {
    std::vector<Token> out;
    std::size_t i = 0, n = src.size();
    int line = 1;
    auto adv = [&](std::size_t k) {
        for (std::size_t t = 0; t < k; ++t) {
            if (src[i] == '\n') ++line;
            ++i;
        }
    };
    while (i < n) {
        char c = src[i];
        if (c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == '\f' || c == '\v') {
            adv(1);
            continue;
        }
        if (c == '/' && i + 1 < n && src[i + 1] == '/') {
            while (i < n && src[i] != '\n') adv(1);
            continue;
        }
        if (c == '/' && i + 1 < n && src[i + 1] == '*') {
            adv(2);
            bool closed = false;
            while (i < n) {
                if (src[i] == '*' && i + 1 < n && src[i + 1] == '/') { adv(2); closed = true; break; }
                adv(1);
            }
            if (!closed) fail();
            continue;
        }
        if (isIdentStart(static_cast<unsigned char>(c))) {
            std::size_t s = i;
            while (i < n && isIdentChar(static_cast<unsigned char>(src[i]))) adv(1);
            out.push_back(Token{TK::Ident, src.substr(s, i - s), line});
            continue;
        }
        if (std::isdigit(static_cast<unsigned char>(c))) {
            std::size_t s = i;
            while (i < n && (std::isdigit(static_cast<unsigned char>(src[i])) || src[i] == '_')) adv(1);
            if (i < n && src[i] == '\'') {
                adv(1);
                if (i >= n) fail();
                char base = src[i];
                if (base != 'b' && base != 'B' && base != 'h' && base != 'H' &&
                    base != 'd' && base != 'D') fail();
                adv(1);
                std::size_t ds = i;
                while (i < n && (std::isalnum(static_cast<unsigned char>(src[i])) || src[i] == '_')) adv(1);
                if (ds == i) fail();
            }
            out.push_back(Token{TK::Number, src.substr(s, i - s), line});
            continue;
        }
        if (i + 1 < n) {
            std::string two = src.substr(i, 2);
            if (two == "<<" || two == ">>" || two == "<=" || two == ">=" || two == "==" ||
                two == "!=" || two == "&&" || two == "||") {
                out.push_back(Token{TK::Symbol, two, line});
                adv(2);
                continue;
            }
        }
        static const std::string singles = "()[]{};,:@*+-<>=&^|~!?";
        if (singles.find(c) != std::string::npos) {
            out.push_back(Token{TK::Symbol, std::string(1, c), line});
            adv(1);
            continue;
        }
        fail();
    }
    out.push_back(Token{TK::End, "", line});
    return out;
}

// ---------------------------------------------------------------------------
// AST
// ---------------------------------------------------------------------------
enum class EK { Num, Ident, Index, Slice, Concat, Unary, Binary, Ternary };

struct Expr;
using ExprPtr = std::shared_ptr<Expr>;

struct Expr {
    EK k = EK::Num;
    u64 num = 0;
    std::string name;
    std::string op;
    int litWidth = 64;
    int width = 1;
    int hi = 0;
    int lo = 0;
    int sigId = -1;
    std::vector<ExprPtr> kids;
};

static ExprPtr mkExpr(EK k) {
    auto e = std::make_shared<Expr>();
    e->k = k;
    return e;
}

struct Target {
    std::string name;
    bool indexed = false;
    bool sliced = false;
    ExprPtr idx;
    ExprPtr hiE;
    ExprPtr loE;
    int sigId = -1;
    int sigWidth = 1;
    int hi = 0;
    int lo = 0;
    int width = 1;  // width of the assigned field (1 for index, slice span for slice)
};

enum class SK { Block, Assign, If, Case, Empty };

struct Stmt;
using StmtPtr = std::shared_ptr<Stmt>;

struct CaseItem {
    std::vector<ExprPtr> values;
    std::vector<u64> consts;
    bool isDefault = false;
    StmtPtr body;
};

struct Stmt {
    SK k = SK::Empty;
    std::vector<StmtPtr> stmts;
    Target tgt;
    bool nonblock = false;
    ExprPtr expr;
    ExprPtr cond;
    StmtPtr thenS;
    StmtPtr elseS;
    ExprPtr caseExpr;
    std::vector<CaseItem> items;
};

struct Sig {
    std::string name;
    int width = 1;
    bool input = false;
    bool output = false;
    bool reg = false;
    bool wire = false;
};

struct AssignUnit {
    Target tgt;
    ExprPtr expr;
};

struct AlwaysUnit {
    bool seq = false;
    bool asyncRst = false;
    std::string rst;
    int rstId = -1;
    StmtPtr body;
};

struct Module {
    std::string name;
    std::string clkName;
    std::vector<std::string> ports;
    std::map<std::string, Sig> sigs;
    std::map<std::string, u64> localparams;
    std::vector<AssignUnit> assigns;
    std::vector<AlwaysUnit> alwayses;
};

// ---------------------------------------------------------------------------
// Numeric helpers
// ---------------------------------------------------------------------------
static u64 maskWidth(int w) {
    if (w >= 64) return ~0ull;
    if (w <= 0) return 0;
    return (1ull << w) - 1ull;
}

static bool parseDecimalU64(const std::string& digits, u64& out) {
    u64 v = 0;
    bool any = false;
    for (char c : digits) {
        if (c == '_') continue;
        if (!std::isdigit(static_cast<unsigned char>(c))) return false;
        unsigned d = static_cast<unsigned>(c - '0');
        if (v > (~0ull - d) / 10ull) return false;
        v = v * 10ull + d;
        any = true;
    }
    if (!any) return false;
    out = v;
    return true;
}

static bool parseRadixU64(const std::string& digits, int base, u64& out) {
    u64 v = 0;
    bool any = false;
    for (char c : digits) {
        if (c == '_') continue;
        unsigned d;
        if (c >= '0' && c <= '9') d = static_cast<unsigned>(c - '0');
        else if (c >= 'a' && c <= 'f') d = static_cast<unsigned>(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') d = static_cast<unsigned>(c - 'A' + 10);
        else return false;
        if (d >= static_cast<unsigned>(base)) return false;
        if (v > (~0ull - d) / static_cast<u64>(base)) return false;
        v = v * static_cast<u64>(base) + d;
        any = true;
    }
    if (!any) return false;
    out = v;
    return true;
}

static bool parseLiteralText(const std::string& t, u64& value, int& width) {
    std::size_t q = t.find('\'');
    if (q == std::string::npos) {
        if (!parseDecimalU64(t, value)) return false;
        width = 64;
        return true;
    }
    std::string ws = t.substr(0, q);
    u64 w = 0;
    if (!parseDecimalU64(ws, w)) return false;
    if (w < 1 || w > 64) return false;
    if (q + 2 > t.size()) return false;
    char baseCh = t[q + 1];
    std::string ds = t.substr(q + 2);
    int base = 10;
    if (baseCh == 'b' || baseCh == 'B') base = 2;
    else if (baseCh == 'h' || baseCh == 'H') base = 16;
    else if (baseCh == 'd' || baseCh == 'D') base = 10;
    else if (baseCh == 'o' || baseCh == 'O') base = 8;
    else return false;
    u64 v = 0;
    if (!parseRadixU64(ds, base, v)) return false;
    width = static_cast<int>(w);
    value = v & maskWidth(width);
    return true;
}

// ---------------------------------------------------------------------------
// Expression / statement parser
// ---------------------------------------------------------------------------
struct RawDecl {
    std::string name;
    bool input = false;
    bool output = false;
    bool reg = false;
    bool wire = false;
    ExprPtr hi;
    ExprPtr lo;
};

struct RawLocal {
    std::string name;
    ExprPtr value;
};

class Parser {
public:
    Parser(const std::vector<Token>& toks, Module& mod) : t_(toks), m_(mod) {}

    void run() {
        parseModule();
    }

    const std::vector<RawDecl>& decls() const { return decls_; }
    const std::vector<RawLocal>& locals() const { return locals_; }

private:
    const std::vector<Token>& t_;
    Module& m_;
    std::size_t p_ = 0;
    std::vector<RawDecl> decls_;
    std::vector<RawLocal> locals_;
    std::set<std::string> headerPorts_;

    const Token& cur() const { return t_[p_]; }
    bool atEnd() const { return cur().kind == TK::End; }

    bool isSym(const char* s) const { return cur().kind == TK::Symbol && cur().text == s; }
    bool isKw(const char* s) const { return cur().kind == TK::Ident && cur().text == s; }
    bool acceptSym(const char* s) {
        if (isSym(s)) { ++p_; return true; }
        return false;
    }
    bool acceptKw(const char* s) {
        if (isKw(s)) { ++p_; return true; }
        return false;
    }
    void expectSym(const char* s) {
        if (!acceptSym(s)) fail();
    }
    void expectKw(const char* s) {
        if (!acceptKw(s)) fail();
    }
    std::string expectIdent() {
        if (cur().kind != TK::Ident) fail();
        std::string s = cur().text;
        if (isKeyword(s)) fail();
        ++p_;
        return s;
    }

    static bool isKeyword(const std::string& s) {
        static const std::set<std::string> kws = {
            "module", "endmodule", "input", "output", "wire", "reg", "assign",
            "always", "begin", "end", "if", "else", "case", "endcase", "default",
            "posedge", "negedge", "localparam", "or", "initial", "function", "task"};
        return kws.count(s) != 0;
    }

    ExprPtr parseExpr() { return parseTernary(); }

    ExprPtr parseTernary() {
        ExprPtr c = parseOr();
        if (acceptSym("?")) {
            ExprPtr a = parseExpr();
            expectSym(":");
            ExprPtr b = parseTernary();
            auto e = mkExpr(EK::Ternary);
            e->op = "?:";
            e->kids = {c, a, b};
            return e;
        }
        return c;
    }

    ExprPtr parseBinaryLevel(int level) {
        // levels: 0 ||, 1 &&, 2 |, 3 ^, 4 &, 5 ==/!=, 6 relational, 7 shift, 8 +-, 9 *
        static const std::vector<std::vector<std::string>> ops = {
            {"||"}, {"&&"}, {"|"}, {"^"}, {"&"}, {"==", "!="},
            {"<", "<=", ">", ">="}, {"<<", ">>"}, {"+", "-"}, {"*"}};
        if (level >= static_cast<int>(ops.size())) return parseUnary();
        ExprPtr lhs = parseBinaryLevel(level + 1);
        for (;;) {
            const std::string* found = nullptr;
            for (const std::string& op : ops[static_cast<std::size_t>(level)]) {
                if (cur().kind == TK::Symbol && cur().text == op) { found = &op; break; }
            }
            if (!found) break;
            std::string op = *found;
            ++p_;
            ExprPtr rhs = parseBinaryLevel(level + 1);
            auto e = mkExpr(EK::Binary);
            e->op = op;
            e->kids = {lhs, rhs};
            lhs = e;
        }
        return lhs;
    }

    ExprPtr parseOr() { return parseBinaryLevel(0); }

    ExprPtr parseUnary() {
        if (cur().kind == TK::Symbol) {
            const std::string& s = cur().text;
            if (s == "~" || s == "!" || s == "&" || s == "|" || s == "^") {
                std::string op = s;
                ++p_;
                ExprPtr kid = parseUnary();
                auto e = mkExpr(EK::Unary);
                e->op = op;
                e->kids = {kid};
                return e;
            }
        }
        return parsePrimary();
    }

    ExprPtr parsePrimary() {
        if (cur().kind == TK::Number) {
            u64 v = 0;
            int w = 1;
            if (!parseLiteralText(cur().text, v, w)) fail();
            ++p_;
            auto e = mkExpr(EK::Num);
            e->num = v;
            e->litWidth = w;
            return e;
        }
        if (cur().kind == TK::Ident) {
            if (isKeyword(cur().text)) fail();
            std::string name = cur().text;
            ++p_;
            if (acceptSym("[")) {
                auto base = mkExpr(EK::Ident);
                base->name = name;
                ExprPtr a = parseExpr();
                if (acceptSym(":")) {
                    ExprPtr b = parseExpr();
                    expectSym("]");
                    auto e = mkExpr(EK::Slice);
                    e->kids = {base, a, b};
                    return e;
                }
                expectSym("]");
                auto e = mkExpr(EK::Index);
                e->kids = {base, a};
                return e;
            }
            auto e = mkExpr(EK::Ident);
            e->name = name;
            return e;
        }
        if (acceptSym("(")) {
            ExprPtr e = parseExpr();
            expectSym(")");
            return e;
        }
        if (acceptSym("{")) {
            auto e = mkExpr(EK::Concat);
            if (isSym("}")) fail();
            e->kids.push_back(parseExpr());
            while (acceptSym(",")) e->kids.push_back(parseExpr());
            expectSym("}");
            return e;
        }
        fail();
    }

    Target parseTarget() {
        Target t;
        if (cur().kind != TK::Ident || isKeyword(cur().text)) fail();
        t.name = cur().text;
        ++p_;
        if (acceptSym("[")) {
            ExprPtr a = parseExpr();
            if (acceptSym(":")) {
                ExprPtr b = parseExpr();
                expectSym("]");
                t.sliced = true;
                t.hiE = a;
                t.loE = b;
            } else {
                expectSym("]");
                t.indexed = true;
                t.idx = a;
            }
        }
        return t;
    }

    StmtPtr parseStmt() {
        auto s = std::make_shared<Stmt>();
        if (acceptSym(";")) { s->k = SK::Empty; return s; }
        if (acceptKw("begin")) {
            s->k = SK::Block;
            while (!isKw("end")) {
                if (atEnd()) fail();
                s->stmts.push_back(parseStmt());
            }
            expectKw("end");
            return s;
        }
        if (acceptKw("if")) {
            s->k = SK::If;
            expectSym("(");
            s->cond = parseExpr();
            expectSym(")");
            s->thenS = parseStmt();
            if (acceptKw("else")) s->elseS = parseStmt();
            return s;
        }
        if (acceptKw("case")) {
            s->k = SK::Case;
            expectSym("(");
            s->caseExpr = parseExpr();
            expectSym(")");
            bool sawDefault = false;
            while (!isKw("endcase")) {
                if (atEnd()) fail();
                CaseItem it;
                if (acceptKw("default")) {
                    if (sawDefault) fail();
                    sawDefault = true;
                    it.isDefault = true;
                } else {
                    it.values.push_back(parseExpr());
                    while (acceptSym(",")) it.values.push_back(parseExpr());
                }
                expectSym(":");
                it.body = parseStmt();
                s->items.push_back(std::move(it));
            }
            expectKw("endcase");
            return s;
        }
        // assignment
        s->k = SK::Assign;
        s->tgt = parseTarget();
        if (acceptSym("<=")) {
            s->nonblock = true;
        } else if (acceptSym("=")) {
            s->nonblock = false;
        } else {
            fail();
        }
        s->expr = parseExpr();
        expectSym(";");
        return s;
    }

    void parseRange(ExprPtr& hi, ExprPtr& lo, bool& has) {
        has = false;
        if (!acceptSym("[")) return;
        has = true;
        hi = parseExpr();
        expectSym(":");
        lo = parseExpr();
        expectSym("]");
    }

    void parseDecl(bool input, bool output) {
        bool reg = false, wire = false;
        if (input) {
            if (isKw("wire")) fail();
            if (isKw("reg")) fail();
        } else if (output) {
            if (acceptKw("reg")) reg = true;
            else if (isKw("wire")) fail();
        } else {
            if (acceptKw("reg")) reg = true;
            else if (acceptKw("wire")) wire = true;
            else fail();
        }
        ExprPtr hi, lo;
        bool has = false;
        parseRange(hi, lo, has);
        for (;;) {
            RawDecl d;
            d.name = expectIdent();
            d.input = input;
            d.output = output;
            d.reg = reg;
            d.wire = wire;
            if (has) { d.hi = hi; d.lo = lo; }
            decls_.push_back(std::move(d));
            if (!acceptSym(",")) break;
        }
        expectSym(";");
    }

    void parseAlways() {
        expectSym("@");
        AlwaysUnit au;
        if (acceptSym("(")) {
            if (acceptSym("*")) {
                expectSym(")");
                au.seq = false;
            } else {
                au.seq = true;
                int count = 0;
                for (;;) {
                    if (!acceptKw("posedge")) fail();
                    std::string nm = expectIdent();
                    if (count == 0) {
                        m_.clkName = nm;
                    } else if (count == 1) {
                        au.asyncRst = true;
                        au.rst = nm;
                    } else {
                        fail();
                    }
                    ++count;
                    if (acceptKw("or") || acceptSym(",")) continue;
                    break;
                }
                expectSym(")");
            }
        } else if (acceptSym("*")) {
            au.seq = false;
        } else {
            fail();
        }
        au.body = parseStmt();
        m_.alwayses.push_back(std::move(au));
    }

    void parseModule() {
        expectKw("module");
        m_.name = expectIdent();
        expectSym("(");
        if (!isSym(")")) {
            for (;;) {
                std::string nm = expectIdent();
                if (headerPorts_.count(nm)) fail();
                headerPorts_.insert(nm);
                m_.ports.push_back(nm);
                if (!acceptSym(",")) break;
            }
        }
        expectSym(")");
        expectSym(";");
        while (!isKw("endmodule")) {
            if (atEnd()) fail();
            if (acceptKw("input")) {
                parseDecl(true, false);
            } else if (acceptKw("output")) {
                parseDecl(false, true);
            } else if (isKw("wire") || isKw("reg")) {
                parseDecl(false, false);
            } else if (acceptKw("localparam")) {
                RawLocal lp;
                lp.name = expectIdent();
                expectSym("=");
                lp.value = parseExpr();
                expectSym(";");
                locals_.push_back(std::move(lp));
            } else if (acceptKw("assign")) {
                AssignUnit a;
                a.tgt = parseTarget();
                expectSym("=");
                a.expr = parseExpr();
                expectSym(";");
                m_.assigns.push_back(std::move(a));
            } else if (acceptKw("always")) {
                parseAlways();
            } else {
                fail();
            }
        }
        expectKw("endmodule");
        if (!atEnd()) fail();
    }
};

// ---------------------------------------------------------------------------
// Constant evaluation and semantic analysis
// ---------------------------------------------------------------------------
struct ConstCtx {
    const std::map<std::string, u64>* locals = nullptr;
};

static u64 evalConstExpr(const ExprPtr& e, const ConstCtx& ctx, int& width);

static u64 constApplyBinary(const std::string& op, u64 a, u64 b, int width) {
    u64 m = maskWidth(width);
    if (op == "+") return (a + b) & m;
    if (op == "-") return (a - b) & m;
    if (op == "*") return (a * b) & m;
    if (op == "&") return a & b;
    if (op == "|") return a | b;
    if (op == "^") return a ^ b;
    if (op == "<<") return b >= 64 ? 0 : (a << b) & m;
    if (op == ">>") return b >= 64 ? 0 : (a >> b) & m;
    if (op == "<") return a < b ? 1 : 0;
    if (op == "<=") return a <= b ? 1 : 0;
    if (op == ">") return a > b ? 1 : 0;
    if (op == ">=") return a >= b ? 1 : 0;
    if (op == "==") return a == b ? 1 : 0;
    if (op == "!=") return a != b ? 1 : 0;
    if (op == "&&") return (a != 0 && b != 0) ? 1 : 0;
    if (op == "||") return (a != 0 || b != 0) ? 1 : 0;
    fail();
}

static int binaryWidth(const std::string& op, int w1, int w2) {
    if (op == "<" || op == "<=" || op == ">" || op == ">=" || op == "==" || op == "!=" ||
        op == "&&" || op == "||")
        return 1;
    if (op == "<<" || op == ">>") return w1;
    return std::max(w1, w2);
}

static u64 evalConstExpr(const ExprPtr& e, const ConstCtx& ctx, int& width) {
    switch (e->k) {
        case EK::Num:
            width = e->litWidth;
            return e->num & maskWidth(width);
        case EK::Ident: {
            if (ctx.locals) {
                auto it = ctx.locals->find(e->name);
                if (it != ctx.locals->end()) {
                    width = 64;
                    return it->second;
                }
            }
            fail();
        }
        case EK::Unary: {
            int w = 0;
            u64 v = evalConstExpr(e->kids[0], ctx, w);
            if (e->op == "~") { width = w; return (~v) & maskWidth(w); }
            if (e->op == "!") { width = 1; return v == 0 ? 1 : 0; }
            if (e->op == "&") { width = 1; return (v & maskWidth(w)) == maskWidth(w) ? 1 : 0; }
            if (e->op == "|") { width = 1; return v != 0 ? 1 : 0; }
            if (e->op == "^") {
                width = 1;
                u64 x = v & maskWidth(w);
                unsigned parity = 0;
                while (x) { parity ^= static_cast<unsigned>(x & 1u); x >>= 1; }
                return parity;
            }
            fail();
        }
        case EK::Binary: {
            int w1 = 0, w2 = 0;
            u64 a = evalConstExpr(e->kids[0], ctx, w1);
            u64 b = evalConstExpr(e->kids[1], ctx, w2);
            width = binaryWidth(e->op, w1, w2);
            return constApplyBinary(e->op, a, b, width) & maskWidth(width);
        }
        case EK::Ternary: {
            int wc = 0, wa = 0, wb = 0;
            u64 c = evalConstExpr(e->kids[0], ctx, wc);
            u64 a = evalConstExpr(e->kids[1], ctx, wa);
            u64 b = evalConstExpr(e->kids[2], ctx, wb);
            width = std::max(wa, wb);
            return (c != 0 ? a : b) & maskWidth(width);
        }
        case EK::Concat: {
            int total = 0;
            u64 v = 0;
            for (const ExprPtr& kid : e->kids) {
                int w = 0;
                u64 kv = evalConstExpr(kid, ctx, w);
                total += w;
                if (total > 64) fail();
                if (w >= 64) v = kv;
                else v = (v << w) | (kv & maskWidth(w));
            }
            width = total;
            return v;
        }
        case EK::Index:
        case EK::Slice:
            fail();
    }
    fail();
}

struct CombUnit {
    bool isAlways = false;
    AssignUnit assign;
    StmtPtr body;
    std::set<int> targets;
    std::set<int> reads;
    std::map<int, std::set<int>> deps;
};

struct SeqUnit {
    bool asyncRst = false;
    int rstId = -1;
    StmtPtr body;
};

struct Compiled {
    Module mod;
    std::vector<Sig> sigs;
    std::map<std::string, int> ids;
    std::vector<int> outputIds;  // sorted by name
    std::vector<CombUnit> combs;
    std::vector<SeqUnit> seqs;
    int clkId = -1;
    int inputs = 0, outputs = 0, regs = 0, wires = 0;
};

class Analyzer {
public:
    Analyzer(Module& m, const std::vector<RawDecl>& decls, const std::vector<RawLocal>& locals)
        : m_(m), decls_(decls), locals_(locals) {}

    void run(Compiled& out) {
        collectLocals();
        collectSignals();
        resolveAll();
        buildUnits(out);
        checkDrivers(out);
        checkCombLoops(out);
        checkLatches(out);
        out.mod = m_;
        out.inputs = inputs_;
        out.outputs = outputs_;
        out.regs = regs_;
        out.wires = wires_;
    }

private:
    Module& m_;
    const std::vector<RawDecl>& decls_;
    const std::vector<RawLocal>& locals_;
    std::map<std::string, int> ids_;
    std::vector<Sig> sigs_;
    std::map<std::string, int> declCount_;
    int inputs_ = 0, outputs_ = 0, regs_ = 0, wires_ = 0;

    void collectLocals() {
        ConstCtx ctx;
        ctx.locals = &m_.localparams;
        for (const RawLocal& lp : locals_) {
            if (m_.localparams.count(lp.name) || m_.sigs.count(lp.name)) fail();
            int w = 0;
            u64 v = evalConstExpr(lp.value, ctx, w);
            (void)w;
            m_.localparams[lp.name] = v;
        }
    }

    void collectSignals() {
        std::set<std::string> headerPorts;
        for (const std::string& p : m_.ports) headerPorts.insert(p);
        ConstCtx ctx;
        ctx.locals = &m_.localparams;
        for (const RawDecl& d : decls_) {
            if (m_.localparams.count(d.name)) fail();
            if (declCount_.count(d.name)) fail();
            declCount_[d.name] = 1;
            Sig s;
            s.name = d.name;
            s.input = d.input;
            s.output = d.output;
            s.reg = d.reg;
            s.wire = d.wire;
            if (d.input || d.output) {
                if (!headerPorts.count(d.name)) fail();
            }
            if (d.hi) {
                int w1 = 0, w2 = 0;
                u64 hi = evalConstExpr(d.hi, ctx, w1);
                u64 lo = evalConstExpr(d.lo, ctx, w2);
                (void)w1;
                (void)w2;
                if (lo != 0) fail();
                if (hi < lo || hi - lo + 1 > 64) fail();
                s.width = static_cast<int>(hi - lo + 1);
            } else {
                if (d.lo) fail();
                s.width = 1;
            }
            int id = static_cast<int>(sigs_.size());
            ids_[s.name] = id;
            if (s.input) ++inputs_;
            if (s.output) ++outputs_;
            if (s.reg) ++regs_;
            if (s.wire || (s.output && !s.reg)) ++wires_;
            sigs_.push_back(s);
        }
        for (const std::string& p : m_.ports) {
            if (!declCount_.count(p)) fail();
        }
    }

    // Records, for each target of a comb block, the signals its assigned value
    // depends on (transitively through earlier statements in the same block).
    // fullAssigned tracks targets written only as whole signals.
    void analyzeCombDeps(const StmtPtr& s, std::map<int, std::set<int>>& valueDeps,
                         std::map<int, bool>& fullAssigned) {
        if (!s) return;
        switch (s->k) {
            case SK::Empty: return;
            case SK::Assign: {
                std::set<int> exprReads;
                collectReads(s->expr, exprReads);
                if (s->tgt.indexed) collectReads(s->tgt.idx, exprReads);
                std::set<int> acc;
                for (int r : exprReads) {
                    auto it = valueDeps.find(r);
                    if (it != valueDeps.end())
                        acc.insert(it->second.begin(), it->second.end());
                    else
                        acc.insert(r);
                }
                bool full = !s->tgt.indexed && !s->tgt.sliced;
                if (!full && exprReads.count(s->tgt.sigId)) acc.insert(s->tgt.sigId);
                valueDeps[s->tgt.sigId] = acc;
                fullAssigned[s->tgt.sigId] = full;
                return;
            }
            case SK::Block:
                for (const StmtPtr& k : s->stmts) analyzeCombDeps(k, valueDeps, fullAssigned);
                return;
            case SK::If: {
                std::map<int, std::set<int>> dThen = valueDeps, dElse = valueDeps;
                std::map<int, bool> fThen = fullAssigned, fElse = fullAssigned;
                analyzeCombDeps(s->thenS, dThen, fThen);
                analyzeCombDeps(s->elseS, dElse, fElse);
                valueDeps = dThen;
                for (const auto& kv : dElse) {
                    auto it = valueDeps.find(kv.first);
                    if (it == valueDeps.end()) valueDeps[kv.first] = kv.second;
                    else it->second.insert(kv.second.begin(), kv.second.end());
                }
                for (const auto& kv : fThen) {
                    auto it = fElse.find(kv.first);
                    fullAssigned[kv.first] = kv.second && it != fElse.end() && it->second;
                }
                for (const auto& kv : fElse)
                    if (!fThen.count(kv.first)) fullAssigned[kv.first] = false;
                return;
            }
            case SK::Case: {
                std::map<int, bool> merged;
                bool first = true;
                std::map<int, std::set<int>> unionDeps = valueDeps;
                for (const CaseItem& it : s->items) {
                    std::map<int, std::set<int>> d = valueDeps;
                    std::map<int, bool> f = fullAssigned;
                    analyzeCombDeps(it.body, d, f);
                    for (const auto& kv : d) {
                        auto uit = unionDeps.find(kv.first);
                        if (uit == unionDeps.end()) unionDeps[kv.first] = kv.second;
                        else uit->second.insert(kv.second.begin(), kv.second.end());
                    }
                    if (first) { merged = f; first = false; }
                    else {
                        for (auto& kv : merged) {
                            auto fit = f.find(kv.first);
                            kv.second = kv.second && fit != f.end() && fit->second;
                        }
                    }
                }
                valueDeps = unionDeps;
                for (const auto& kv : merged) fullAssigned[kv.first] = kv.second;
                return;
            }
        }
    }

    void resolveExpr(const ExprPtr& e) {
        switch (e->k) {
            case EK::Num:
                e->width = e->litWidth;
                e->num &= maskWidth(e->width);
                return;
            case EK::Ident: {
                auto lit = m_.localparams.find(e->name);
                if (lit != m_.localparams.end()) {
                    e->k = EK::Num;
                    e->num = lit->second;
                    e->litWidth = 64;
                    e->width = 64;
                    return;
                }
                auto it = ids_.find(e->name);
                if (it == ids_.end()) fail();
                e->sigId = it->second;
                e->width = sigs_[static_cast<std::size_t>(e->sigId)].width;
                return;
            }
            case EK::Index: {
                resolveExpr(e->kids[0]);
                resolveExpr(e->kids[1]);
                ConstCtx ctx;
                ctx.locals = &m_.localparams;
                if (isConstExpr(e->kids[1])) {
                    int w = 0;
                    u64 i = evalConstExpr(e->kids[1], ctx, w);
                    (void)w;
                    if (i >= static_cast<u64>(e->kids[0]->width)) fail();
                }
                e->width = 1;
                return;
            }
            case EK::Slice: {
                resolveExpr(e->kids[0]);
                resolveExpr(e->kids[1]);
                resolveExpr(e->kids[2]);
                ConstCtx ctx;
                ctx.locals = &m_.localparams;
                if (!isConstExpr(e->kids[1]) || !isConstExpr(e->kids[2])) fail();
                int w1 = 0, w2 = 0;
                u64 hi = evalConstExpr(e->kids[1], ctx, w1);
                u64 lo = evalConstExpr(e->kids[2], ctx, w2);
                (void)w1;
                (void)w2;
                if (hi < lo || hi >= static_cast<u64>(e->kids[0]->width)) fail();
                e->hi = static_cast<int>(hi);
                e->lo = static_cast<int>(lo);
                e->width = static_cast<int>(hi - lo + 1);
                return;
            }
            case EK::Concat: {
                // A concatenation wider than 64 bits keeps its low 64 bits;
                // assignment to the destination then truncates further.
                int total = 0;
                for (const ExprPtr& kid : e->kids) {
                    resolveExpr(kid);
                    total += kid->width;
                    if (total < 0) fail();
                }
                e->width = total < 64 ? total : 64;
                return;
            }
            case EK::Unary:
                resolveExpr(e->kids[0]);
                e->width = (e->op == "~") ? e->kids[0]->width : 1;
                return;
            case EK::Binary:
                resolveExpr(e->kids[0]);
                resolveExpr(e->kids[1]);
                e->width = binaryWidth(e->op, e->kids[0]->width, e->kids[1]->width);
                return;
            case EK::Ternary:
                resolveExpr(e->kids[0]);
                resolveExpr(e->kids[1]);
                resolveExpr(e->kids[2]);
                e->width = std::max(e->kids[1]->width, e->kids[2]->width);
                return;
        }
        fail();
    }

    static bool isConstExpr(const ExprPtr& e) {
        switch (e->k) {
            case EK::Num: return true;
            case EK::Ident: return false;
            case EK::Unary: return isConstExpr(e->kids[0]);
            case EK::Binary: return isConstExpr(e->kids[0]) && isConstExpr(e->kids[1]);
            case EK::Ternary:
                return isConstExpr(e->kids[0]) && isConstExpr(e->kids[1]) && isConstExpr(e->kids[2]);
            case EK::Concat: {
                for (const ExprPtr& k : e->kids)
                    if (!isConstExpr(k)) return false;
                return true;
            }
            case EK::Index: return isConstExpr(e->kids[0]);
            case EK::Slice: return isConstExpr(e->kids[0]) && isConstExpr(e->kids[1]);
        }
        return false;
    }

    // Reads that escape a combinational block: a variable read before it was
    // definitely assigned on every path entering that read.
    void analyzeCombReads(const StmtPtr& s, std::set<int>& defined, std::set<int>& reads) {
        if (!s) return;
        switch (s->k) {
            case SK::Empty: return;
            case SK::Assign: {
                std::set<int> exprReads;
                collectReads(s->expr, exprReads);
                if (s->tgt.indexed) collectReads(s->tgt.idx, exprReads);
                for (int r : exprReads)
                    if (!defined.count(r)) reads.insert(r);
                defined.insert(s->tgt.sigId);
                return;
            }
            case SK::Block:
                for (const StmtPtr& k : s->stmts) analyzeCombReads(k, defined, reads);
                return;
            case SK::If: {
                std::set<int> condReads;
                collectReads(s->cond, condReads);
                for (int r : condReads)
                    if (!defined.count(r)) reads.insert(r);
                std::set<int> dThen = defined, dElse = defined;
                analyzeCombReads(s->thenS, dThen, reads);
                analyzeCombReads(s->elseS, dElse, reads);
                std::set<int> merged;
                for (int v : dThen)
                    if (dElse.count(v)) merged.insert(v);
                defined.swap(merged);
                return;
            }
            case SK::Case: {
                std::set<int> condReads;
                collectReads(s->caseExpr, condReads);
                for (const CaseItem& it : s->items)
                    for (const ExprPtr& v : it.values) collectReads(v, condReads);
                for (int r : condReads)
                    if (!defined.count(r)) reads.insert(r);
                bool hasDefault = false;
                std::set<int> merged;
                bool first = true;
                for (const CaseItem& it : s->items) {
                    if (it.isDefault) hasDefault = true;
                    std::set<int> d = defined;
                    analyzeCombReads(it.body, d, reads);
                    if (first) { merged = d; first = false; }
                    else {
                        std::set<int> next;
                        for (int v : merged)
                            if (d.count(v)) next.insert(v);
                        merged.swap(next);
                    }
                }
                if (!hasDefault) {
                    std::set<int> next;
                    for (int v : merged)
                        if (defined.count(v)) next.insert(v);
                    merged.swap(next);
                }
                if (first) merged = defined;
                defined.swap(merged);
                return;
            }
        }
    }

    void resolveExprFull(const ExprPtr& e) { resolveExpr(e); }

    void resolveTarget(Target& t, bool forAlways) {
        auto it = ids_.find(t.name);
        if (it == ids_.end()) fail();
        int id = it->second;
        Sig& s = sigs_[static_cast<std::size_t>(id)];
        if (s.input) fail();
        if (forAlways && !s.reg) fail();
        t.sigId = id;
        t.sigWidth = s.width;
        t.width = s.width;
        ConstCtx ctx;
        ctx.locals = &m_.localparams;
        if (t.indexed) {
            t.width = 1;
            resolveExprFull(t.idx);
            if (isConstExpr(t.idx)) {
                int w = 0;
                u64 i = evalConstExpr(t.idx, ctx, w);
                (void)w;
                if (i >= static_cast<u64>(s.width)) fail();
            }
        } else if (t.sliced) {
            resolveExprFull(t.hiE);
            resolveExprFull(t.loE);
            if (!isConstExpr(t.hiE) || !isConstExpr(t.loE)) fail();
            int w1 = 0, w2 = 0;
            u64 hi = evalConstExpr(t.hiE, ctx, w1);
            u64 lo = evalConstExpr(t.loE, ctx, w2);
            (void)w1;
            (void)w2;
            if (hi < lo || hi >= static_cast<u64>(s.width)) fail();
            t.hi = static_cast<int>(hi);
            t.lo = static_cast<int>(lo);
            t.width = t.hi - t.lo + 1;
        }
    }

    void collectReads(const ExprPtr& e, std::set<int>& reads) {
        if (e->k == EK::Ident) reads.insert(e->sigId);
        for (const ExprPtr& kid : e->kids) collectReads(kid, reads);
    }

    static void collectTargetsStmt(const StmtPtr& s, std::set<int>& ids) {
        if (!s) return;
        switch (s->k) {
            case SK::Assign:
                ids.insert(s->tgt.sigId);
                return;
            case SK::Block:
                for (const StmtPtr& k : s->stmts) collectTargetsStmt(k, ids);
                return;
            case SK::If:
                collectTargetsStmt(s->thenS, ids);
                collectTargetsStmt(s->elseS, ids);
                return;
            case SK::Case:
                for (const CaseItem& it : s->items) collectTargetsStmt(it.body, ids);
                return;
            case SK::Empty: return;
        }
    }

    void resolveStmt(const StmtPtr& s, bool seq) {
        if (!s) return;
        switch (s->k) {
            case SK::Empty: return;
            case SK::Assign:
                resolveTarget(s->tgt, true);
                resolveExprFull(s->expr);
                if (seq && !s->nonblock) fail();
                if (!seq && s->nonblock) fail();
                return;
            case SK::Block:
                for (const StmtPtr& k : s->stmts) resolveStmt(k, seq);
                return;
            case SK::If:
                resolveExprFull(s->cond);
                resolveStmt(s->thenS, seq);
                resolveStmt(s->elseS, seq);
                return;
            case SK::Case: {
                resolveExprFull(s->caseExpr);
                for (CaseItem& it : s->items) {
                    for (ExprPtr& v : it.values) {
                        resolveExprFull(v);
                        ConstCtx ctx;
                        ctx.locals = &m_.localparams;
                        if (!isConstExpr(v)) fail();
                        int w = 0;
                        it.consts.push_back(evalConstExpr(v, ctx, w));
                    }
                    resolveStmt(it.body, seq);
                }
                return;
            }
        }
    }

    void resolveAll() {
        for (AlwaysUnit& au : m_.alwayses)
            if (au.seq && m_.clkName.empty()) fail();
        for (AssignUnit& a : m_.assigns) {
            auto it = ids_.find(a.tgt.name);
            if (it == ids_.end()) fail();
            Sig& s = sigs_[static_cast<std::size_t>(it->second)];
            if (s.input) fail();
            if (!(s.wire || (s.output && !s.reg))) fail();
            resolveTarget(a.tgt, false);
            resolveExprFull(a.expr);
        }
        for (AlwaysUnit& au : m_.alwayses) {
            if (au.seq && !m_.clkName.empty()) {
                auto clk = ids_.find(m_.clkName);
                if (clk == ids_.end()) fail();
                if (!sigs_[static_cast<std::size_t>(clk->second)].input) fail();
            }
            if (au.asyncRst) {
                auto it = ids_.find(au.rst);
                if (it == ids_.end()) fail();
                if (!sigs_[static_cast<std::size_t>(it->second)].input) fail();
                au.rstId = it->second;
            }
            resolveStmt(au.body, au.seq);
        }
    }

    void buildUnits(Compiled& out) {
        out.sigs = sigs_;
        out.ids = ids_;
        for (const Sig& s : sigs_) {
            int id = ids_.at(s.name);
            if (s.output) out.outputIds.push_back(id);
        }
        std::sort(out.outputIds.begin(), out.outputIds.end(), [&](int a, int b) {
            return sigs_[static_cast<std::size_t>(a)].name <
                   sigs_[static_cast<std::size_t>(b)].name;
        });
        auto clkIt = ids_.find(m_.clkName);
        if (clkIt != ids_.end()) out.clkId = clkIt->second;

        for (AssignUnit& a : m_.assigns) {
            CombUnit u;
            u.isAlways = false;
            u.assign = a;
            u.targets.insert(a.tgt.sigId);
            collectReads(a.expr, u.reads);
            if (a.tgt.indexed) collectReads(a.tgt.idx, u.reads);
            out.combs.push_back(std::move(u));
        }
        for (AlwaysUnit& au : m_.alwayses) {
            if (!au.seq) {
                CombUnit u;
                u.isAlways = true;
                u.body = au.body;
                collectTargetsStmt(au.body, u.targets);
                std::set<int> defined;
                analyzeCombReads(au.body, defined, u.reads);
                std::map<int, std::set<int>> valueDeps;
                std::map<int, bool> fullAssigned;
                analyzeCombDeps(au.body, valueDeps, fullAssigned);
                for (int t : u.targets) {
                    auto it = valueDeps.find(t);
                    if (it != valueDeps.end()) u.deps[t] = it->second;
                }
                out.combs.push_back(std::move(u));
            } else {
                SeqUnit u;
                u.asyncRst = au.asyncRst;
                u.rstId = au.rstId;
                u.body = au.body;
                out.seqs.push_back(std::move(u));
            }
        }
    }

    void collectReadsStmt(const StmtPtr& s, std::set<int>& reads) {
        if (!s) return;
        switch (s->k) {
            case SK::Empty: return;
            case SK::Assign:
                collectReads(s->expr, reads);
                if (s->tgt.indexed) collectReads(s->tgt.idx, reads);
                return;
            case SK::Block:
                for (const StmtPtr& k : s->stmts) collectReadsStmt(k, reads);
                return;
            case SK::If:
                collectReads(s->cond, reads);
                collectReadsStmt(s->thenS, reads);
                collectReadsStmt(s->elseS, reads);
                return;
            case SK::Case:
                collectReads(s->caseExpr, reads);
                for (const CaseItem& it : s->items) {
                    for (const ExprPtr& v : it.values) collectReads(v, reads);
                    collectReadsStmt(it.body, reads);
                }
                return;
        }
    }

    void checkDrivers(Compiled& out) {
        std::map<int, int> driverCount;
        for (const CombUnit& u : out.combs)
            for (int t : u.targets) ++driverCount[t];
        for (const SeqUnit& u : out.seqs) {
            std::set<int> ids;
            collectTargetsStmt(u.body, ids);
            for (int t : ids) ++driverCount[t];
        }
        for (const auto& kv : driverCount) {
            if (kv.second > 1) fail("MULTI_DRIVER");
        }
    }

    void checkCombLoops(Compiled& out) {
        std::vector<std::vector<int>> adj(sigs_.size());
        for (const CombUnit& u : out.combs) {
            if (!u.isAlways) {
                for (int t : u.targets)
                    for (int r : u.reads) adj[static_cast<std::size_t>(r)].push_back(t);
                continue;
            }
            for (const auto& kv : u.deps) {
                int t = kv.first;
                for (int r : kv.second) {
                    if (r == t) continue;
                    adj[static_cast<std::size_t>(r)].push_back(t);
                }
            }
            for (int t : u.targets) {
                auto it = u.deps.find(t);
                if (it != u.deps.end() && it->second.count(t)) fail("COMB_LOOP");
            }
        }
        std::vector<int> color(sigs_.size(), 0);
        std::vector<int> stack;
        bool cyclic = false;
        std::function<void(int)> dfs = [&](int v) {
            color[static_cast<std::size_t>(v)] = 1;
            stack.push_back(v);
            for (int w : adj[static_cast<std::size_t>(v)]) {
                if (color[static_cast<std::size_t>(w)] == 1) {
                    cyclic = true;
                    return;
                }
                if (color[static_cast<std::size_t>(w)] == 0) {
                    dfs(w);
                    if (cyclic) return;
                }
            }
            color[static_cast<std::size_t>(v)] = 2;
            stack.pop_back();
        };
        for (std::size_t i = 0; i < sigs_.size(); ++i) {
            if (color[i] == 0) {
                dfs(static_cast<int>(i));
                if (cyclic) break;
            }
        }
        if (cyclic) fail("COMB_LOOP");
    }

    static void mustAssignStmt(const StmtPtr& s, std::set<std::string>& must) {
        if (!s) return;
        switch (s->k) {
            case SK::Empty: return;
            case SK::Assign: must.insert(s->tgt.name); return;
            case SK::Block:
                for (const StmtPtr& k : s->stmts) mustAssignStmt(k, must);
                return;
            case SK::If: {
                std::set<std::string> a, b;
                mustAssignStmt(s->thenS, a);
                if (!s->elseS) return;
                mustAssignStmt(s->elseS, b);
                for (const std::string& n : a)
                    if (b.count(n)) must.insert(n);
                return;
            }
            case SK::Case: {
                bool hasDefault = false;
                for (const CaseItem& it : s->items) {
                    if (it.isDefault) hasDefault = true;
                }
                if (!hasDefault || s->items.empty()) return;
                std::set<std::string> common;
                bool first = true;
                for (const CaseItem& it : s->items) {
                    std::set<std::string> cur;
                    mustAssignStmt(it.body, cur);
                    if (first) {
                        common = cur;
                        first = false;
                    } else {
                        std::set<std::string> next;
                        for (const std::string& n : common)
                            if (cur.count(n)) next.insert(n);
                        common.swap(next);
                    }
                }
                for (const std::string& n : common) must.insert(n);
                return;
            }
        }
    }

    void checkLatches(Compiled& out) {
        for (const CombUnit& u : out.combs) {
            if (!u.isAlways) continue;
            std::set<int> targets;
            collectTargetsStmt(u.body, targets);
            std::set<std::string> must;
            mustAssignStmt(u.body, must);
            for (int t : targets) {
                if (!must.count(sigs_[static_cast<std::size_t>(t)].name)) fail("INFERRED_LATCH");
            }
        }
    }
};

// ---------------------------------------------------------------------------
// Expression evaluation
// ---------------------------------------------------------------------------
static u64 evalExpr(const ExprPtr& e, const std::vector<u64>& vals) {
    switch (e->k) {
        case EK::Num:
            return e->num;
        case EK::Ident:
            return vals[static_cast<std::size_t>(e->sigId)];
        case EK::Index: {
            u64 base = evalExpr(e->kids[0], vals);
            u64 idx = evalExpr(e->kids[1], vals);
            int bw = e->kids[0]->width;
            if (idx >= static_cast<u64>(bw)) return 0;
            return (base >> idx) & 1ull;
        }
        case EK::Slice: {
            u64 base = evalExpr(e->kids[0], vals);
            int lo = e->lo;
            return (base >> lo) & maskWidth(e->width);
        }        case EK::Concat: {
            u64 v = 0;
            for (const ExprPtr& kid : e->kids) {
                u64 kv = evalExpr(kid, vals);
                int w = kid->width;
                if (w >= 64) v = kv;
                else v = (v << w) | (kv & maskWidth(w));
            }
            return v;
        }
        case EK::Unary: {
            u64 v = evalExpr(e->kids[0], vals);
            int w = e->kids[0]->width;
            if (e->op == "~") return (~v) & maskWidth(w);
            if (e->op == "!") return v == 0 ? 1 : 0;
            if (e->op == "&") return ((v & maskWidth(w)) == maskWidth(w)) ? 1 : 0;
            if (e->op == "|") return v != 0 ? 1 : 0;
            if (e->op == "^") {
                u64 x = v & maskWidth(w);
                unsigned par = 0;
                while (x) { par ^= static_cast<unsigned>(x & 1ull); x >>= 1; }
                return par;
            }
            fail();
        }
        case EK::Binary: {
            // Operands are evaluated at 64-bit unsigned precision; only the
            // final assignment (and `~`/concat) truncates. Comparisons and
            // logical operators yield a single bit.
            const ExprPtr& le = e->kids[0];
            const ExprPtr& re = e->kids[1];
            u64 a = evalExpr(le, vals);
            u64 b = evalExpr(re, vals);
            const std::string& op = e->op;
            if (op == "<") return a < b ? 1 : 0;
            if (op == "<=") return a <= b ? 1 : 0;
            if (op == ">") return a > b ? 1 : 0;
            if (op == ">=") return a >= b ? 1 : 0;
            if (op == "==") return a == b ? 1 : 0;
            if (op == "!=") return a != b ? 1 : 0;
            if (op == "&&") return (a != 0 && b != 0) ? 1 : 0;
            if (op == "||") return (a != 0 || b != 0) ? 1 : 0;
            if (op == "+") return a + b;
            if (op == "-") return a - b;
            if (op == "*") return a * b;
            if (op == "&") return a & b;
            if (op == "|") return a | b;
            if (op == "^") return a ^ b;
            if (op == "<<") return b >= 64 ? 0 : (a << b);
            if (op == ">>") return b >= 64 ? 0 : (a >> b);
            fail();
        }
        case EK::Ternary: {
            u64 c = evalExpr(e->kids[0], vals);
            return c != 0 ? evalExpr(e->kids[1], vals) : evalExpr(e->kids[2], vals);
        }
    }
    fail();
}

static void applyTargetValue(const Target& t, u64 v, std::vector<u64>& vals) {
    u64& dst = vals[static_cast<std::size_t>(t.sigId)];
    if (!t.indexed && !t.sliced) {
        dst = v & maskWidth(t.width);
        return;
    }
    if (t.indexed) {
        u64 idx = 0;
        if (t.idx->k == EK::Num) idx = t.idx->num;
        else idx = evalExpr(t.idx, vals);
        if (idx >= static_cast<u64>(t.sigWidth) || idx >= 64) return;
        u64 m = 1ull << idx;
        dst = (dst & ~m) | ((v & 1ull) << idx);
        return;
    }
    int lo = t.lo;
    u64 m = maskWidth(t.width);
    dst = (dst & ~(m << lo)) | ((v & m) << lo);
}

// ---------------------------------------------------------------------------
// Simulator
// ---------------------------------------------------------------------------
struct Simulator {
    const Compiled& c;
    std::vector<u64> vals;
    std::vector<u64> next;
    std::vector<int> combOrder;

    explicit Simulator(const Compiled& cc) : c(cc), vals(cc.sigs.size(), 0), next(cc.sigs.size(), 0) {
        buildCombOrder();
        evalComb();
    }

    void buildCombOrder() {
        std::size_t n = c.combs.size();
        std::vector<std::vector<int>> depend(n);
        std::vector<std::set<int>> writes(n);
        std::map<int, int> writer;
        for (std::size_t i = 0; i < n; ++i) {
            for (int t : c.combs[i].targets) writer[t] = static_cast<int>(i);
        }
        for (std::size_t i = 0; i < n; ++i) {
            for (int r : c.combs[i].reads) {
                auto it = writer.find(r);
                if (it != writer.end() && it->second != static_cast<int>(i))
                    depend[i].push_back(it->second);
            }
        }
        std::vector<int> indeg(n, 0);
        std::vector<std::vector<int>> radj(n);
        for (std::size_t i = 0; i < n; ++i) {
            for (int d : depend[i]) {
                radj[static_cast<std::size_t>(d)].push_back(static_cast<int>(i));
                ++indeg[i];
            }
        }
        std::vector<int> q;
        for (std::size_t i = 0; i < n; ++i)
            if (indeg[i] == 0) q.push_back(static_cast<int>(i));
        combOrder.clear();
        for (std::size_t h = 0; h < q.size(); ++h) {
            int v = q[h];
            combOrder.push_back(v);
            for (int w : radj[static_cast<std::size_t>(v)]) {
                if (--indeg[static_cast<std::size_t>(w)] == 0) q.push_back(w);
            }
        }
        if (combOrder.size() != n) fail("COMB_LOOP");
    }

    void evalComb() {
        for (int idx : combOrder) {
            const CombUnit& u = c.combs[static_cast<std::size_t>(idx)];
            if (!u.isAlways) {
                u64 v = evalExpr(u.assign.expr, vals);
                applyTargetValue(u.assign.tgt, v, vals);
            } else {
                execCombStmt(u.body);
            }
        }
    }

    void execCombStmt(const StmtPtr& s) {
        if (!s) return;
        switch (s->k) {
            case SK::Empty: return;
            case SK::Assign: {
                u64 v = evalExpr(s->expr, vals);
                applyTargetValue(s->tgt, v, vals);
                return;
            }
            case SK::Block:
                for (const StmtPtr& k : s->stmts) execCombStmt(k);
                return;
            case SK::If:
                if (evalExpr(s->cond, vals) != 0) execCombStmt(s->thenS);
                else execCombStmt(s->elseS);
                return;
            case SK::Case: {
                u64 v = evalExpr(s->caseExpr, vals);
                for (const CaseItem& it : s->items) {
                    if (it.isDefault) continue;
                    for (std::size_t i = 0; i < it.consts.size(); ++i) {
                        if (v == it.consts[i]) { execCombStmt(it.body); return; }
                    }
                }
                for (const CaseItem& it : s->items) {
                    if (it.isDefault) { execCombStmt(it.body); return; }
                }
                return;
            }
        }
    }

    void execSeqStmt(const StmtPtr& s, std::vector<u64>& shadow) {
        if (!s) return;
        switch (s->k) {
            case SK::Empty: return;
            case SK::Assign: {
                u64 v = evalExpr(s->expr, vals);
                applyTargetValue(s->tgt, v, shadow);
                return;
            }
            case SK::Block:
                for (const StmtPtr& k : s->stmts) execSeqStmt(k, shadow);
                return;
            case SK::If:
                if (evalExpr(s->cond, vals) != 0) execSeqStmt(s->thenS, shadow);
                else execSeqStmt(s->elseS, shadow);
                return;
            case SK::Case: {
                u64 v = evalExpr(s->caseExpr, vals);
                for (const CaseItem& it : s->items) {
                    if (it.isDefault) continue;
                    for (std::size_t i = 0; i < it.consts.size(); ++i) {
                        if (v == it.consts[i]) { execSeqStmt(it.body, shadow); return; }
                    }
                }
                for (const CaseItem& it : s->items) {
                    if (it.isDefault) { execSeqStmt(it.body, shadow); return; }
                }
                return;
            }
        }
    }

    // Execute all sequential blocks for one rising clock edge. All nonblocking
    // RHS expressions observe the pre-edge values; updates commit atomically.
    // Blocks sensitive to an active asynchronous reset take their reset path.
    void tickClock() {
        next = vals;
        for (const SeqUnit& u : c.seqs) execSeqStmt(u.body, next);
        vals.swap(next);
    }
};

// ---------------------------------------------------------------------------
// Front-end helpers and commands
// ---------------------------------------------------------------------------
static std::string readFile(const std::string& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) fail();
    std::ostringstream ss;
    ss << f.rdbuf();
    if (f.bad()) fail();
    return ss.str();
}

static void compileSource(const std::string& src, Compiled& out) {
    std::vector<Token> toks = lex(src);
    Module mod;
    Parser parser(toks, mod);
    parser.run();
    Analyzer az(mod, parser.decls(), parser.locals());
    az.run(out);
}

static std::string jsonEscape(const std::string& s) {
    std::string o;
    for (char c : s) {
        if (c == '"' || c == '\\') { o.push_back('\\'); o.push_back(c); }
        else if (static_cast<unsigned char>(c) < 0x20) o.push_back(' ');
        else o.push_back(c);
    }
    return o;
}

static std::string hex16(u64 v) {
    char buf[32];
    std::snprintf(buf, sizeof(buf), "%016llx", static_cast<unsigned long long>(v));
    return std::string(buf);
}

static u64 foldChecksum(u64& h, u64 v) {
    h ^= v + 0x9e3779b97f4a7c15ull + (h << 6) + (h >> 2);
    h *= 0xff51afd7ed558ccdull;
    h ^= h >> 33;
    return h;
}

// Stimulus parsing ---------------------------------------------------------
struct Stim {
    std::vector<std::string> cols;
    std::vector<std::vector<u64>> rows;
};

static std::vector<std::string> splitWs(const std::string& s) {
    std::vector<std::string> out;
    std::size_t i = 0;
    while (i < s.size()) {
        while (i < s.size() && std::isspace(static_cast<unsigned char>(s[i]))) ++i;
        std::size_t j = i;
        while (j < s.size() && !std::isspace(static_cast<unsigned char>(s[j]))) ++j;
        if (j > i) out.push_back(s.substr(i, j - i));
        i = j;
    }
    return out;
}

static bool parseStimValue(const std::string& s, u64& v) {
    if (s.empty()) return false;
    std::string t = s;
    for (char& c : t) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    if (t.size() > 2 && t[0] == '0' && t[1] == 'x') {
        if (t.size() == 2) return false;
        return parseRadixU64(t.substr(2), 16, v);
    }
    return parseDecimalU64(t, v);
}

static Stim parseStim(const std::string& path) {
    std::string text = readFile(path);
    std::istringstream in(text);
    std::string line;
    Stim st;
    bool havePorts = false;
    while (std::getline(in, line)) {
        std::size_t hash = line.find('#');
        if (hash != std::string::npos) line = line.substr(0, hash);
        std::vector<std::string> parts = splitWs(line);
        if (parts.empty()) continue;
        if (!havePorts) {
            if (parts[0] != "PORTS") fail();
            if (parts.size() < 2) fail();
            std::set<std::string> seen;
            for (std::size_t i = 1; i < parts.size(); ++i) {
                if (!seen.insert(parts[i]).second) fail();
                st.cols.push_back(parts[i]);
            }
            havePorts = true;
            continue;
        }
        if (parts[0] == "PORTS") fail();
        if (parts.size() != st.cols.size()) fail();
        std::vector<u64> row;
        for (const std::string& p : parts) {
            u64 v = 0;
            if (!parseStimValue(p, v)) fail();
            row.push_back(v);
        }
        st.rows.push_back(std::move(row));
    }
    if (!havePorts) fail();
    return st;
}

static int cmdLint(const std::string& path) {
    Compiled c;
    compileSource(readFile(path), c);
    std::cout << "{\"op\":\"lint\",\"ok\":true,\"module\":\"" << jsonEscape(c.mod.name)
              << "\",\"inputs\":" << c.inputs << ",\"outputs\":" << c.outputs
              << ",\"regs\":" << c.regs << ",\"wires\":" << c.wires << "}\n";
    return 0;
}

static int cmdSim(const std::string& modPath, const std::string& stimPath) {
    Compiled c;
    compileSource(readFile(modPath), c);
    Stim st = parseStim(stimPath);

    std::vector<int> colIds;
    std::set<int> usedCols;
    for (const std::string& name : st.cols) {
        auto it = c.ids.find(name);
        if (it == c.ids.end()) fail();
        int id = it->second;
        const Sig& s = c.sigs[static_cast<std::size_t>(id)];
        if (!s.input || s.name == c.mod.clkName) fail();
        if (!usedCols.insert(id).second) fail();
        colIds.push_back(id);
    }

    Simulator sim(c);
    std::vector<std::vector<u64>> trace;
    trace.reserve(st.rows.size());
    u64 checksum = 0;
    for (const std::vector<u64>& row : st.rows) {
        for (std::size_t i = 0; i < colIds.size(); ++i) {
            int id = colIds[i];
            sim.vals[static_cast<std::size_t>(id)] =
                row[i] & maskWidth(c.sigs[static_cast<std::size_t>(id)].width);
        }
        if (c.clkId >= 0) sim.vals[static_cast<std::size_t>(c.clkId)] = 0;
        sim.tickClock();
        sim.evalComb();
        std::vector<u64> outs;
        outs.reserve(c.outputIds.size());
        for (int id : c.outputIds) {
            u64 v = sim.vals[static_cast<std::size_t>(id)];
            outs.push_back(v);
            foldChecksum(checksum, v);
        }
        trace.push_back(std::move(outs));
    }

    std::ostringstream os;
    os << "{\"op\":\"sim\",\"ok\":true,\"cycles\":" << trace.size() << ",\"outputs\":[";
    for (std::size_t i = 0; i < c.outputIds.size(); ++i) {
        if (i) os << ',';
        os << '"' << jsonEscape(c.sigs[static_cast<std::size_t>(c.outputIds[i])].name) << '"';
    }
    os << "],\"trace\":[";
    for (std::size_t t = 0; t < trace.size(); ++t) {
        if (t) os << ',';
        os << '[';
        for (std::size_t i = 0; i < trace[t].size(); ++i) {
            if (i) os << ',';
            os << trace[t][i];
        }
        os << ']';
    }
    os << "],\"final\":{";
    std::vector<u64> last;
    if (!trace.empty()) last = trace.back();
    else {
        for (int id : c.outputIds)
            last.push_back(sim.vals[static_cast<std::size_t>(id)]);
    }
    for (std::size_t i = 0; i < c.outputIds.size(); ++i) {
        if (i) os << ',';
        os << '"' << jsonEscape(c.sigs[static_cast<std::size_t>(c.outputIds[i])].name)
           << "\":" << last[i];
    }
    os << "},\"checksum\":\"" << hex16(checksum) << "\"}\n";
    std::cout << os.str();
    return 0;
}

// ---------------------------------------------------------------------------
// Benchmark
// ---------------------------------------------------------------------------
static u64 peakRssBytes() {
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#if defined(__APPLE__)
    return static_cast<u64>(ru.ru_maxrss);
#else
    return static_cast<u64>(ru.ru_maxrss) * 1024ull;
#endif
}

static const char* kBenchSource = R"VLG(
module bench_top(clk, rst, a, b, op, en, crc_in, go, stop, y, crc, state, done);
  input clk;
  input rst;
  input [31:0] a, b;
  input [2:0] op;
  input en;
  input crc_in;
  input go, stop;
  output reg [31:0] y;
  output [15:0] crc;
  output reg [1:0] state;
  output done;
  reg [31:0] ra, rb;
  reg [2:0] rop;
  reg ren;
  reg [31:0] alu_q;
  reg [15:0] lfsr;
  reg [1:0] nstate;
  always @(posedge clk or posedge rst) begin
    if (rst) begin
      ra <= 32'd0;
      rb <= 32'd0;
      rop <= 3'd0;
      ren <= 1'b0;
    end else begin
      ra <= a;
      rb <= b;
      rop <= op;
      ren <= en;
    end
  end
  always @(*) begin
    case (rop)
      3'd0: alu_q = ra + rb;
      3'd1: alu_q = ra - rb;
      3'd2: alu_q = ra & rb;
      3'd3: alu_q = (~ra) | (~rb);
      3'd4: alu_q = ra ^ rb;
      3'd5: alu_q = ra << rb[4:0];
      3'd6: alu_q = ra >> rb[4:0];
      default: alu_q = 32'd0;
    endcase
  end
  always @(posedge clk or posedge rst) begin
    if (rst) y <= 32'd0;
    else if (ren) y <= alu_q;
  end
  always @(posedge clk or posedge rst) begin
    if (rst) lfsr <= 16'hACE1;
    else if (crc_in) begin
      lfsr <= {lfsr[15] ^ lfsr[13] ^ lfsr[12] ^ lfsr[10], lfsr[15:1]};
    end  end
  assign crc = lfsr ^ 16'hFFFF;
  always @(*) begin
    nstate = state;
    case (state)
      2'd0: if (go) nstate = 2'd1;
      2'd1: if (stop) nstate = 2'd2;
      2'd2: nstate = 2'd3;
      default: nstate = 2'd0;
    endcase
  end
  always @(posedge clk or posedge rst) begin
    if (rst) state <= 2'd0;
    else state <= nstate;
  end
  assign done = (state == 2'd2);
endmodule
)VLG";

struct BenchInputs {
    u64 a = 0, b = 0, op = 0, en = 0, crcIn = 0, go = 0, stop = 0, rst = 0;
};

struct BenchModel {
    // Registers.
    u64 ra = 0, rb = 0, rop = 0, ren = 0;
    u64 y = 0, lfsr = 0, state = 0;
    // Settled combinational values from the previous cycle (the simulator
    // executes clocked blocks before re-settling combinational logic).
    u64 aluQ = 0, ns = 0;

    static u64 aluOf(u64 a, u64 b, u64 op) {
        u64 sh = b & 0x1full;
        switch (op) {
            case 0: return (a + b) & 0xffffffffull;
            case 1: return (a - b) & 0xffffffffull;
            case 2: return a & b;
            case 3: return ((~a) | (~b)) & 0xffffffffull;
            case 4: return a ^ b;
            case 5: return (a << sh) & 0xffffffffull;
            case 6: return (a >> sh) & 0xffffffffull;
            default: return 0;
        }
    }
    static u64 nextStateOf(u64 st, u64 inGo, u64 inStop) {
        if (st == 0) return inGo ? 1 : 0;
        if (st == 1) return inStop ? 2 : 1;
        if (st == 2) return 3;
        return 0;
    }

    // One cycle: apply inputs, clock edge on old settled values, then settle
    // combinational logic from the updated registers and current inputs.
    // Outputs are ordered by ascending name: crc, done, state, y.
    void step(const BenchInputs& in, std::vector<u64>& outs) {
        if (in.rst) {
            ra = 0;
            rb = 0;
            rop = 0;
            ren = 0;
            y = 0;
            lfsr = 0xace1ull;
            state = 0;
        } else {
            u64 oAlu = aluQ;
            u64 oNs = ns;
            if (ren) y = oAlu;
            if (in.crcIn & 1ull) {
                u64 bit = ((lfsr >> 15) ^ (lfsr >> 13) ^ (lfsr >> 12) ^ (lfsr >> 10)) & 1ull;
                lfsr = ((lfsr >> 1) & 0x7fffull) | (bit << 15);
            }
            ra = in.a & 0xffffffffull;
            rb = in.b & 0xffffffffull;
            rop = in.op & 7ull;
            ren = in.en & 1ull;
            state = oNs;
        }
        aluQ = aluOf(ra, rb, rop);
        ns = nextStateOf(state, in.go, in.stop);        outs[0] = (lfsr ^ 0xffffull) & 0xffffull;
        outs[1] = (state == 2) ? 1 : 0;
        outs[2] = state;
        outs[3] = y;
    }
};

static bool expectLintError(const std::string& src, const char* code) {
    try {
        Compiled c;
        compileSource(src, c);
        return false;
    } catch (const VlgError& e) {
        return e.code == code;
    } catch (...) {
        return false;
    }
}

static int cmdBench() {
    auto t0 = std::chrono::steady_clock::now();

    Compiled c;
    compileSource(std::string(kBenchSource), c);

    const int cycles = 20000;
    Simulator sim(c);
    BenchModel model;
    std::vector<u64> expected(4, 0);
    u64 checksum = 0;
    u64 mismatches = 0;

    std::vector<int> colIds(8, -1);
    const char* names[8] = {"a", "b", "op", "en", "crc_in", "go", "stop", "rst"};
    for (int i = 0; i < 8; ++i) {
        auto it = c.ids.find(names[i]);
        if (it == c.ids.end()) fail();
        colIds[static_cast<std::size_t>(i)] = it->second;
    }
    auto setIn = [&](const char* name, u64 v) {
        auto it = c.ids.find(name);
        if (it != c.ids.end())
            sim.vals[static_cast<std::size_t>(it->second)] =
                v & maskWidth(c.sigs[static_cast<std::size_t>(it->second)].width);
    };

    u64 rng = 0x243f6a8885a308d3ull;
    auto next = [&]() {
        rng ^= rng << 13;
        rng ^= rng >> 7;
        rng ^= rng << 17;
        return rng;
    };

    for (int cyc = 0; cyc < cycles; ++cyc) {        BenchInputs in;
        in.a = next() & 0xffffffffull;
        in.b = next() & 0xffffffffull;
        in.op = next() & 7ull;
        in.en = next() & 1ull;
        in.crcIn = (next() & 3ull) != 0 ? 1ull : 0ull;
        in.go = (next() % 17ull) == 0 ? 1ull : 0ull;
        in.stop = (next() % 13ull) == 0 ? 1ull : 0ull;
        in.rst = (cyc < 3 || (next() % 6001ull) == 0) ? 1ull : 0ull;

        setIn("a", in.a);
        setIn("b", in.b);
        setIn("op", in.op);
        setIn("en", in.en);
        setIn("crc_in", in.crcIn);
        setIn("go", in.go);
        setIn("stop", in.stop);
        setIn("rst", in.rst);
        if (c.clkId >= 0) sim.vals[static_cast<std::size_t>(c.clkId)] = 0;

        sim.tickClock();
        sim.evalComb();
        model.step(in, expected);

        for (std::size_t i = 0; i < c.outputIds.size(); ++i) {
            u64 got = sim.vals[static_cast<std::size_t>(c.outputIds[i])];
            if (got != expected[i]) ++mismatches;
            foldChecksum(checksum, got);
        }
    }

    int rulesCaught = 0;
    const std::pair<const char*, const char*> violations[6] = {
        {"module m(a, b, y); input a; input b; output y; wire x; assign x = a & b; assign y = x | a; assign x = ~a; endmodule", "MULTI_DRIVER"},
        {"module m(clk, rst, a, y); input clk; input rst; input a; output reg y; reg q; always @(posedge clk or posedge rst) begin if (rst) q <= 0; else q <= a; end always @(posedge clk) begin y <= q; end always @(posedge clk) begin y <= ~q; end endmodule", "MULTI_DRIVER"},
        {"module m(a, b, y); input a; input b; output y; wire u; wire v; assign u = v & a; assign v = u | b; assign y = u; endmodule", "COMB_LOOP"},
        {"module m(a, y); input a; output reg y; reg x; always @(*) begin x = ~x; y = x; end endmodule", "COMB_LOOP"},
        {"module m(a, b, c, y); input a; input b; input c; output reg y; always @(*) begin if (a) y = b; end endmodule", "INFERRED_LATCH"},
        {"module m(a, b, c, y); input a; input b; input c; output reg y; always @(*) begin case (a) 1'd0: y = b; 1'd1: y = c; endcase end endmodule", "INFERRED_LATCH"},
    };
    for (const auto& v : violations) {
        std::string src = v.first;
        if (expectLintError(src, v.second)) ++rulesCaught;
    }

    auto t1 = std::chrono::steady_clock::now();
    double seconds = std::chrono::duration<double>(t1 - t0).count();
    u64 rss = peakRssBytes();

    // Guard against a module/model drift: the same stimulus must reproduce the
    // well-known golden checksum observed from the independent reference model.
    const u64 golden = 0x55b246e960c5a33bull;
    bool modelConsistent = (checksum == golden);
    bool ok = (mismatches == 0 && rulesCaught == 6 && modelConsistent);

    std::cout << "{\"ok\":" << (ok ? "true" : "false")
              << ",\"cycles\":" << cycles << ",\"mismatches\":" << mismatches
              << ",\"rules_caught\":" << rulesCaught
              << ",\"checksum\":\"" << hex16(checksum) << "\",\"seconds\":" << seconds
              << ",\"peak_rss_bytes\":" << rss << "}\n";
    return ok ? 0 : 1;
}

int main(int argc, char** argv) {
    try {
        if (argc < 2) {
            std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
            return 1;
        }
        std::string cmd = argv[1];
        if (cmd == "lint") {
            if (argc != 3) fail();
            return cmdLint(argv[2]);
        }
        if (cmd == "sim") {
            if (argc != 4) fail();
            return cmdSim(argv[2], argv[3]);
        }
        if (cmd == "bench") {
            if (argc != 2) fail();
            return cmdBench();
        }
        fail();
    } catch (const VlgError& e) {
        std::cout << "{\"ok\":false,\"error\":\"" << jsonEscape(e.code) << "\"}\n";
        return 1;
    } catch (const std::exception&) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    } catch (...) {
        std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }
    return 1;
}
