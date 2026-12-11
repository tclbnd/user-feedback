#pragma once

#include "dl_common.hpp"

#include <cctype>
#include <fstream>
#include <iterator>
#include <stdexcept>
#include <string>
#include <vector>

namespace dl {

struct ParseError : std::runtime_error {
    explicit ParseError(const std::string& m) : std::runtime_error(m) {}
};

// A syntactic term: variable (uppercase identifier or "_"), signed int
// constant or double-quoted string constant.
struct Term {
    int kind = 0; // 0 variable, 1 integer, 2 string
    std::string name;
    int64_t iv = 0;
    std::string sv;

    bool anon() const { return kind == 0 && name == "_"; }
};

struct Lit {
    bool neg = false;       // NOT relation(...)
    bool cmp = false;       // comparison constraint
    std::string pred;       // relation predicate (relational literals)
    std::vector<Term> args; // relation arguments
    std::string op;         // == != < <= > >=
    Term l, r;              // comparison operands
    int line = 0;
};

struct Rule {
    std::string head;
    std::vector<Term> hargs;
    std::vector<Lit> body;
    int line = 0;
};

struct Fact {
    std::string pred;
    std::vector<Term> args;
    int line = 0;
};

struct Query {
    std::string pred;
    int line = 0;
};

struct Program {
    std::vector<Fact> facts;
    std::vector<Rule> rules;
    std::vector<Query> queries;
    int statementCount = 0;
};

enum TokType {
    T_EOF, T_NL, T_IDENT, T_VAR, T_INT, T_STR,
    T_ARROW, T_OP, T_COMMA, T_LPAREN, T_RPAREN, T_DOT
};

struct Tok {
    TokType type = T_EOF;
    std::string s;
    int64_t iv = 0;
    int line = 1;
};

class Lexer {
public:
    Lexer(const std::string& src) : s_(src) {}

    std::vector<Tok> tokenize() {
        std::vector<Tok> out;
        while (pos_ < s_.size()) {
            char c = s_[pos_];
            if (c == '\n') {
                Tok t; t.type = T_NL; t.line = line_;
                out.push_back(t);
                ++pos_; ++line_;
                continue;
            }
            if (c == '\r' || c == ' ' || c == '\t') { ++pos_; continue; }
            if (c == '#') {
                while (pos_ < s_.size() && s_[pos_] != '\n') ++pos_;
                continue;
            }
            if (c == '"') { out.push_back(lexString()); continue; }
            if (c == '-' && pos_ + 1 < s_.size() &&
                std::isdigit(static_cast<unsigned char>(s_[pos_ + 1]))) {
                out.push_back(lexInt());
                continue;
            }
            if (std::isdigit(static_cast<unsigned char>(c))) {
                out.push_back(lexInt());
                continue;
            }
            if (std::isalpha(static_cast<unsigned char>(c)) || c == '_') {
                out.push_back(lexIdent());
                continue;
            }
            Tok t; t.line = line_;
            switch (c) {
                case ':':
                    if (pos_ + 1 < s_.size() && s_[pos_ + 1] == '-') {
                        t.type = T_ARROW; pos_ += 2;
                    } else {
                        throw ParseError("bad token ':'");
                    }
                    break;
                case '=':
                    if (pos_ + 1 < s_.size() && s_[pos_ + 1] == '=') {
                        t.type = T_OP; t.s = "=="; pos_ += 2;
                    } else {
                        throw ParseError("expected '=='");
                    }
                    break;
                case '!':
                    if (pos_ + 1 < s_.size() && s_[pos_ + 1] == '=') {
                        t.type = T_OP; t.s = "!="; pos_ += 2;
                    } else {
                        throw ParseError("expected '!='");
                    }
                    break;
                case '<':
                    t.type = T_OP;
                    if (pos_ + 1 < s_.size() && s_[pos_ + 1] == '=') {
                        t.s = "<="; pos_ += 2;
                    } else { t.s = "<"; ++pos_; }
                    break;
                case '>':
                    t.type = T_OP;
                    if (pos_ + 1 < s_.size() && s_[pos_ + 1] == '=') {
                        t.s = ">="; pos_ += 2;
                    } else { t.s = ">"; ++pos_; }
                    break;
                case ',': t.type = T_COMMA; ++pos_; break;
                case '(': t.type = T_LPAREN; ++pos_; break;
                case ')': t.type = T_RPAREN; ++pos_; break;
                case '.': t.type = T_DOT; ++pos_; break;
                default:
                    throw ParseError(std::string("unexpected character '") + c + "'");
            }
            out.push_back(t);
        }
        Tok eof; eof.type = T_EOF; eof.line = line_;
        out.push_back(eof);
        return out;
    }

private:
    bool parseInt64(const std::string& text, int64_t& out) {
        size_t i = 0;
        bool neg = false;
        if (!text.empty() && text[0] == '-') { neg = true; i = 1; }
        if (i >= text.size()) return false;
        uint64_t v = 0;
        uint64_t lim = neg ? 0x8000000000000000ULL
                           : 0x7FFFFFFFFFFFFFFFULL;
        for (; i < text.size(); ++i) {
            if (!std::isdigit(static_cast<unsigned char>(text[i]))) return false;
            uint64_t d = static_cast<uint64_t>(text[i] - '0');
            if (v > (lim - d) / 10) return false;
            v = v * 10 + d;
        }
        if (neg) {
            if (v == 0x8000000000000000ULL) out = INT64_MIN;
            else out = -static_cast<int64_t>(v);
        } else {
            out = static_cast<int64_t>(v);
        }
        return true;
    }

    Tok lexInt() {
        size_t start = pos_;
        if (s_[pos_] == '-') ++pos_;
        while (pos_ < s_.size() &&
               std::isdigit(static_cast<unsigned char>(s_[pos_]))) ++pos_;
        std::string text = s_.substr(start, pos_ - start);
        Tok t; t.type = T_INT; t.line = line_;
        if (!parseInt64(text, t.iv)) throw ParseError("integer out of range");
        t.s = text;
        return t;
    }

    Tok lexString() {
        // s_[pos_] == '"'
        ++pos_;
        std::string val;
        while (pos_ < s_.size() && s_[pos_] != '"') {
            if (s_[pos_] == '\n') throw ParseError("unterminated string");
            val.push_back(s_[pos_++]);
        }
        if (pos_ >= s_.size()) throw ParseError("unterminated string");
        ++pos_; // closing quote
        Tok t; t.type = T_STR; t.s = val; t.line = line_;
        return t;
    }

    Tok lexIdent() {
        size_t start = pos_;
        while (pos_ < s_.size()) {
            char c = s_[pos_];
            if (std::isalnum(static_cast<unsigned char>(c)) || c == '_') ++pos_;
            else break;
        }
        std::string text = s_.substr(start, pos_ - start);
        Tok t; t.line = line_; t.s = text;
        if (text.size() >= 1 &&
            std::islower(static_cast<unsigned char>(text[0]))) {
            t.type = T_IDENT;
        } else {
            t.type = T_VAR;
        }
        return t;
    }

    std::string s_;
    size_t pos_ = 0;
    int line_ = 1;
};

class Parser {
public:
    explicit Parser(std::vector<Tok> toks) : toks_(std::move(toks)) {}

    Program parse() {
        Program prog;
        skipNl();
        while (peek().type != T_EOF) {
            const Tok& t = peek();
            if (t.type != T_VAR ||
                (t.s != "FACT" && t.s != "RULE" && t.s != "QUERY")) {
                throw ParseError("expected FACT/RULE/QUERY");
            }
            std::string kw = next().s;
            if (kw == "FACT") parseFact(prog);
            else if (kw == "RULE") parseRule(prog);
            else parseQuery(prog);
            ++prog.statementCount;
            if (peek().type == T_DOT) next();
            skipNl();
        }
        return prog;
    }

private:
    const Tok& peek() const { return toks_[idx_]; }
    Tok next() { return toks_[idx_++]; }

    void skipNl() {
        while (peek().type == T_NL) next();
    }

    Term parseTerm() {
        const Tok& t = peek();
        if (t.type == T_INT) {
            next();
            Term x; x.kind = 1; x.iv = t.iv; return x;
        }
        if (t.type == T_STR) {
            next();
            Term x; x.kind = 2; x.sv = t.s; return x;
        }
        if (t.type == T_VAR) {
            next();
            Term x; x.kind = 0; x.name = t.s; return x;
        }
        throw ParseError("expected term");
    }

    std::vector<Term> parseArgs() {
        if (next().type != T_LPAREN) throw ParseError("expected '('");
        std::vector<Term> args;
        if (peek().type == T_RPAREN) {
            throw ParseError("predicate arity must be >= 1");
        }
        args.push_back(parseTerm());
        while (peek().type == T_COMMA) {
            next();
            args.push_back(parseTerm());
        }
        if (next().type != T_RPAREN) throw ParseError("expected ')'");
        return args;
    }

    void parseFact(Program& prog) {
        const Tok& name = peek();
        if (name.type != T_IDENT) throw ParseError("bad fact predicate");
        next();
        Fact f;
        f.pred = name.s;
        f.line = name.line;
        f.args = parseArgs();
        for (const Term& a : f.args) {
            if (a.kind == 0) throw ParseError("fact arguments must be constants");
        }
        if (peek().type != T_DOT) throw ParseError("expected '.' after fact");
        prog.facts.push_back(std::move(f));
    }

    Lit parseLit() {
        Lit L;
        L.line = peek().line;
        const Tok& t = peek();
        if (t.type == T_VAR && t.s == "NOT") {
            next();
            L.neg = true;
            const Tok& p = peek();
            if (p.type != T_IDENT) throw ParseError("expected predicate after NOT");
            next();
            L.pred = p.s;
            L.args = parseArgs();
            return L;
        }
        if (t.type == T_IDENT) {
            next();
            L.pred = t.s;
            L.args = parseArgs();
            return L;
        }
        // Comparison constraint.
        L.cmp = true;
        L.l = parseTerm();
        const Tok op = next();
        if (op.type != T_OP) throw ParseError("expected comparison operator");
        L.op = op.s;
        L.r = parseTerm();
        return L;
    }

    void parseRule(Program& prog) {
        const Tok& name = peek();
        if (name.type != T_IDENT) throw ParseError("bad rule head predicate");
        next();
        Rule r;
        r.head = name.s;
        r.line = name.line;
        r.hargs = parseArgs();
        if (next().type != T_ARROW) throw ParseError("expected ':-'");
        r.body.push_back(parseLit());
        while (peek().type == T_COMMA) {
            next();
            r.body.push_back(parseLit());
        }
        if (peek().type != T_DOT) throw ParseError("expected '.' after rule");
        prog.rules.push_back(std::move(r));
    }

    void parseQuery(Program& prog) {
        const Tok& name = peek();
        if (name.type != T_IDENT) throw ParseError("bad query predicate");
        next();
        Query q;
        q.pred = name.s;
        q.line = name.line;
        prog.queries.push_back(std::move(q));
    }

    std::vector<Tok> toks_;
    size_t idx_ = 0;
};

inline bool readFileText(const std::string& path, std::string& out) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    out.assign((std::istreambuf_iterator<char>(f)),
               std::istreambuf_iterator<char>());
    return true;
}

inline Program parseProgramText(const std::string& text) {
    std::string src = text;
    if (src.size() >= 3 &&
        static_cast<unsigned char>(src[0]) == 0xEF &&
        static_cast<unsigned char>(src[1]) == 0xBB &&
        static_cast<unsigned char>(src[2]) == 0xBF) {
        src.erase(0, 3);
    }
    Lexer lex(src);
    Parser parser(lex.tokenize());
    return parser.parse();
}

} // namespace dl
