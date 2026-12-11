// ebpfver: zero-dependency static safety verifier for a small eBPF-like ISA.
//
// Pipeline: parse text -> validate structure (fallthrough, jump targets) ->
// reject reachable cycles via DFS on the CFG -> forward abstract interpretation
// over the resulting DAG.  Because the CFG is acyclic, a reverse-postorder
// sweep visits every reachable instruction once and joins the incoming states
// at merge points: diamond-shaped branch nests stay linear instead of
// enumerating exponentially many paths, while each edge still carries the
// range refinement of its own path condition.
//
// Abstract state:
//   * each register is either NOT_INIT, a pointer class, or a scalar;
//   * pointer classes: PTR_TO_PKT / PTR_TO_PKT_END / PTR_TO_STACK, each with an
//     interval of byte offsets; R2 and R10 are read-only (RO_REG on write);
//   * scalars carry signed interval, unsigned interval and known-bit tnum;
//   * the stack is tracked per byte as (maybe) written or not, and an exact
//     8-byte aligned slot additionally keeps scalar/pointer provenance so a
//     spill/reload round-trips precisely;
//   * pkt_range is the verified safe length of the packet (raised only on
//     pkt_ptr <= pkt_end branches).

#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <string_view>
#include <vector>

namespace {

constexpr int kNumRegs = 11;
constexpr int kStackSize = 512;

// ---------------------------------------------------------------------------
// Instruction representation
// ---------------------------------------------------------------------------

enum Op : uint8_t {
    OP_MOV_IMM, OP_MOV_REG,
    OP_ADD_IMM, OP_ADD_REG, OP_SUB_IMM, OP_SUB_REG,
    OP_MUL_IMM, OP_MUL_REG, OP_DIV_IMM, OP_DIV_REG,
    OP_MOD_IMM, OP_MOD_REG, OP_AND_IMM, OP_AND_REG,
    OP_OR_IMM, OP_OR_REG, OP_XOR_IMM, OP_XOR_REG,
    OP_LSH_IMM, OP_LSH_REG, OP_RSH_IMM, OP_RSH_REG,
    OP_ARSH_IMM, OP_ARSH_REG,
    OP_LDX, OP_STX, OP_JMP, OP_JCC_IMM, OP_JCC_REG, OP_EXIT,
    OP_INVALID
};

enum Cond : uint8_t {
    C_EQ, C_NE, C_LT, C_LE, C_GT, C_GE,
    C_SLT, C_SLE, C_SGT, C_SGE, C_INVALID
};

struct Insn {
    Op op = OP_INVALID;
    Cond cond = C_INVALID;
    uint8_t dst = 0;      // destination / lhs register
    uint8_t src = 0;      // rhs register (register forms)
    uint8_t base = 0;     // memory base register
    uint8_t width = 0;    // memory access width
    int64_t off = 0;      // memory offset or branch target
    uint64_t imm = 0;     // 64-bit immediate, bit pattern
};

// ---------------------------------------------------------------------------
// Numeric helpers: 64-bit scalar intervals + known-bit (tnum) abstraction.
// ---------------------------------------------------------------------------

__extension__ typedef __int128 i128;
__extension__ typedef unsigned __int128 u128;

constexpr int64_t kSMin = INT64_MIN;
constexpr int64_t kSMax = INT64_MAX;
constexpr uint64_t kUMax = UINT64_MAX;

static inline bool fitsI64(i128 v) {
    return v >= static_cast<i128>(kSMin) && v <= static_cast<i128>(kSMax);
}
static inline bool fitsU64(u128 v) {
    return v <= static_cast<u128>(kUMax);
}

struct Scalar {
    int64_t slo = kSMin, shi = kSMax;   // signed interval
    uint64_t ulo = 0, uhi = kUMax;      // unsigned interval
    uint64_t tv = 0, tm = kUMax;        // tnum: value bits / unknown bits
};

static inline Scalar scalarFull() { return Scalar{}; }
static inline Scalar scalarImm(uint64_t v) {
    Scalar s;
    s.slo = s.shi = static_cast<int64_t>(v);
    s.ulo = s.uhi = v;
    s.tv = v;
    s.tm = 0;
    return s;
}
static inline bool scalarEmpty(const Scalar &s) {
    return s.slo > s.shi || s.ulo > s.uhi;
}

// Intersect the ranges with the tnum constraint, then reconcile signed and
// unsigned views (each conversion is a sound over-approximation).
static void scalarCanon(Scalar &s) {
    if (scalarEmpty(s)) return;
    uint64_t all = s.tv | s.tm;
    if (s.uhi > all) s.uhi = all;
    if (s.ulo < s.tv) s.ulo = s.tv;
    if (s.ulo > s.uhi) return;
    // unsigned -> signed
    int64_t a, b;
    if (s.uhi <= static_cast<uint64_t>(kSMax)) {
        a = static_cast<int64_t>(s.ulo);
        b = static_cast<int64_t>(s.uhi);
    } else if (s.ulo > static_cast<uint64_t>(kSMax)) {
        a = static_cast<int64_t>(s.ulo);
        b = static_cast<int64_t>(s.uhi);
    } else {
        a = kSMin;
        b = kSMax;
    }
    if (a > s.slo) s.slo = a;
    if (b < s.shi) s.shi = b;
    // signed -> unsigned
    uint64_t ua, ub;
    if (s.slo >= 0) {
        ua = static_cast<uint64_t>(s.slo);
        ub = static_cast<uint64_t>(s.shi);
    } else if (s.shi < 0) {
        ua = static_cast<uint64_t>(s.slo);
        ub = static_cast<uint64_t>(s.shi);
    } else {
        ua = 0;
        ub = kUMax;
    }
    if (ua > s.ulo) s.ulo = ua;
    if (ub < s.uhi) s.uhi = ub;
}

static inline Scalar scalarIntersect(Scalar a, const Scalar &b) {
    if (a.slo < b.slo) a.slo = b.slo;
    if (a.shi > b.shi) a.shi = b.shi;
    if (a.ulo < b.ulo) a.ulo = b.ulo;
    if (a.uhi > b.uhi) a.uhi = b.uhi;
    // Known bits: keep bits known in both, plus known zeros in both.
    uint64_t ones = a.tv & b.tv;
    uint64_t zeros = (~(a.tv | a.tm)) & (~(b.tv | b.tm));
    a.tv = ones;
    a.tm = ~(ones | zeros);
    scalarCanon(a);
    return a;
}

// ------------------------------- tnum ops --------------------------------

static inline Scalar tAdd(const Scalar &a, const Scalar &b) {
    uint64_t sm = a.tm + b.tm;
    uint64_t sv = a.tv + b.tv;
    uint64_t sigma = sm + sv;
    uint64_t chi = sigma ^ sv;
    uint64_t mu = chi | a.tm | b.tm;
    Scalar r;
    r.tv = sv & ~mu;
    r.tm = mu;
    return r;
}
static inline Scalar tSub(const Scalar &a, const Scalar &b) {
    uint64_t sm = a.tm + b.tm;
    uint64_t sv = a.tv - b.tv;
    uint64_t sigma = sm + sv;
    uint64_t chi = sigma ^ sv;
    uint64_t mu = chi | a.tm | b.tm;
    Scalar r;
    r.tv = sv & ~mu;
    r.tm = mu;
    return r;
}
static inline Scalar tAnd(const Scalar &a, const Scalar &b) {
    uint64_t ones = a.tv & b.tv;
    uint64_t z_a = ~(a.tv | a.tm);
    uint64_t z_b = ~(b.tv | b.tm);
    uint64_t zeros = z_a | z_b;
    Scalar r;
    r.tv = ones;
    r.tm = ~(ones | zeros);
    return r;
}
static inline Scalar tOr(const Scalar &a, const Scalar &b) {
    uint64_t ones = a.tv | b.tv;
    uint64_t z_a = ~(a.tv | a.tm);
    uint64_t z_b = ~(b.tv | b.tm);
    uint64_t zeros = z_a & z_b;
    Scalar r;
    r.tv = ones;
    r.tm = ~(ones | zeros);
    return r;
}
static inline Scalar tXor(const Scalar &a, const Scalar &b) {
    uint64_t z_a = ~(a.tv | a.tm);
    uint64_t z_b = ~(b.tv | b.tm);
    uint64_t ones = (a.tv & z_b) | (b.tv & z_a);
    uint64_t zeros = (a.tv & b.tv) | (z_a & z_b);
    Scalar r;
    r.tv = ones;
    r.tm = ~(ones | zeros);
    return r;
}
static inline Scalar tLsh(const Scalar &a, unsigned sh) {
    Scalar r;
    r.tv = a.tv << sh;
    r.tm = a.tm << sh;
    return r;
}
static inline Scalar tRsh(const Scalar &a, unsigned sh) {
    Scalar r;
    r.tv = a.tv >> sh;
    r.tm = a.tm >> sh;
    return r;
}

// --------------------------- scalar arithmetic ---------------------------

static Scalar sAdd(const Scalar &a, const Scalar &b) {
    Scalar r = tAdd(a, b);
    i128 lo = static_cast<i128>(a.slo) + b.slo;
    i128 hi = static_cast<i128>(a.shi) + b.shi;
    if (!fitsI64(lo) || !fitsI64(hi)) return scalarFull();
    r.slo = static_cast<int64_t>(lo);
    r.shi = static_cast<int64_t>(hi);
    u128 ulo = static_cast<u128>(a.ulo) + b.ulo;
    u128 uhi = static_cast<u128>(a.uhi) + b.uhi;
    if (!fitsU64(ulo) || !fitsU64(uhi)) return scalarFull();
    r.ulo = static_cast<uint64_t>(ulo);
    r.uhi = static_cast<uint64_t>(uhi);
    scalarCanon(r);
    return r;
}

static Scalar sSub(const Scalar &a, const Scalar &b) {
    Scalar r = tSub(a, b);
    i128 lo = static_cast<i128>(a.slo) - b.shi;
    i128 hi = static_cast<i128>(a.shi) - b.slo;
    if (!fitsI64(lo) || !fitsI64(hi)) return scalarFull();
    r.slo = static_cast<int64_t>(lo);
    r.shi = static_cast<int64_t>(hi);
    if (a.ulo >= b.uhi) {
        // No unsigned wrap possible anywhere in the interval product.
        r.ulo = a.ulo - b.uhi;
        r.uhi = a.uhi - b.ulo;
    } else {
        // Underflow wraps modulo 2^64: the result set is unbounded above.
        r.ulo = 0;
        r.uhi = kUMax;
    }
    r.tv = 0;
    r.tm = kUMax;
    scalarCanon(r);
    return r;
}

static Scalar sMul(const Scalar &a, const Scalar &b) {
    Scalar r;
    i128 p1 = static_cast<i128>(a.slo) * b.slo;
    i128 p2 = static_cast<i128>(a.slo) * b.shi;
    i128 p3 = static_cast<i128>(a.shi) * b.slo;
    i128 p4 = static_cast<i128>(a.shi) * b.shi;
    i128 lo = std::min(std::min(p1, p2), std::min(p3, p4));
    i128 hi = std::max(std::max(p1, p2), std::max(p3, p4));
    if (!fitsI64(lo) || !fitsI64(hi)) return scalarFull();
    r.slo = static_cast<int64_t>(lo);
    r.shi = static_cast<int64_t>(hi);
    // If both operands are non-negative, the unsigned product bounds it.
    if (a.slo >= 0 && b.slo >= 0) {
        u128 ulo = static_cast<u128>(a.ulo) * b.ulo;
        u128 uhi = static_cast<u128>(a.uhi) * b.uhi;
        if (!fitsU64(ulo) || !fitsU64(uhi)) return scalarFull();
        r.ulo = static_cast<uint64_t>(ulo);
        r.uhi = static_cast<uint64_t>(uhi);
        r.tv = 0;
        r.tm = kUMax;
        scalarCanon(r);
        return r;
    }
    r.ulo = 0;
    r.uhi = kUMax;
    r.tv = 0;
    r.tm = kUMax;
    scalarCanon(r);
    return r;
}

static Scalar sAnd(const Scalar &a, const Scalar &b) {
    Scalar r = tAnd(a, b);
    uint64_t hi = std::min(a.uhi, b.uhi);
    r.ulo = 0;
    r.uhi = hi;
    r.slo = kSMin;
    r.shi = kSMax;
    scalarCanon(r);
    return r;
}
static Scalar sOr(const Scalar &a, const Scalar &b) {
    Scalar r = tOr(a, b);
    r.ulo = 0;
    r.uhi = kUMax;
    r.slo = kSMin;
    r.shi = kSMax;
    scalarCanon(r);
    return r;
}
static Scalar sXor(const Scalar &a, const Scalar &b) {
    Scalar r = tXor(a, b);
    r.ulo = 0;
    r.uhi = kUMax;
    r.slo = kSMin;
    r.shi = kSMax;
    scalarCanon(r);
    return r;
}

// DIV / MOD are unsigned per the ISA contract; the caller guarantees the
// divisor interval excludes zero.
static Scalar sUDiv(const Scalar &a, const Scalar &b) {
    Scalar r;
    uint64_t lo = a.ulo / b.uhi;
    uint64_t hi = a.uhi / b.ulo;
    r.ulo = lo;
    r.uhi = hi;
    r.slo = kSMin;
    r.shi = kSMax;
    r.tv = 0;
    r.tm = kUMax;
    scalarCanon(r);
    return r;
}
static Scalar sUMod(const Scalar &a, const Scalar &b) {
    Scalar r;
    uint64_t hi = b.uhi - 1;
    if (a.uhi < hi) hi = a.uhi;
    if (a.uhi < b.ulo) hi = a.uhi;
    r.ulo = 0;
    r.uhi = hi;
    r.slo = kSMin;
    r.shi = kSMax;
    r.tv = 0;
    r.tm = kUMax;
    scalarCanon(r);
    return r;
}

// Shift helper: shift amount range is [slo, shi] (inclusive, < 64).
static Scalar sLsh(const Scalar &a, unsigned sh) {
    Scalar r = tLsh(a, sh);
    u128 ulo = static_cast<u128>(a.ulo) << sh;
    u128 uhi = static_cast<u128>(a.uhi) << sh;
    if (!fitsU64(ulo) || !fitsU64(uhi)) {
        r.ulo = 0;
        r.uhi = kUMax;
    } else {
        r.ulo = static_cast<uint64_t>(ulo);
        r.uhi = static_cast<uint64_t>(uhi);
    }
    r.slo = kSMin;
    r.shi = kSMax;
    scalarCanon(r);
    return r;
}
static Scalar sRsh(const Scalar &a, unsigned sh) {
    Scalar r = tRsh(a, sh);
    r.ulo = a.ulo >> sh;
    r.uhi = a.uhi >> sh;
    r.slo = kSMin;
    r.shi = kSMax;
    scalarCanon(r);
    return r;
}

// ------------------------- branch range refinement -----------------------

enum CmpClass { CMP_UNSIGNED, CMP_SIGNED };

// Restricts a and b so that the comparison "a CLASS b" holds (truth) or its
// negation holds (!truth).  CLS selects unsigned vs signed ordering.  Any
// contradiction is expressed as an empty interval (ulo > uhi / slo > shi).
static void refineOrder(Scalar &a, Scalar &b, bool a_less_eq, bool truth,
                        CmpClass cls) {
    // Normalise to "lhs OP rhs" with OP in {<=, >=}.
    if (cls == CMP_UNSIGNED) {
        if (!a_less_eq) std::swap(a, b);  // b <= a  ->  a >= b
        if (truth) {                      // lhs <= rhs
            if (a.uhi > b.uhi) a.uhi = b.uhi;
            if (b.ulo < a.ulo) b.ulo = a.ulo;
        } else {                          // lhs > rhs
            if (b.ulo != kUMax) {
                uint64_t nl = b.ulo + 1;
                if (nl > a.ulo) a.ulo = nl;
            } else {
                a.ulo = 1;
                a.uhi = 0;
                return;
            }
            if (a.uhi >= 1) {
                uint64_t nh = a.uhi - 1;
                if (nh < b.uhi) b.uhi = nh;
            } else {
                a.ulo = 1;
                a.uhi = 0;
                return;
            }
        }
    } else {
        if (!a_less_eq) std::swap(a, b);
        if (truth) {
            if (a.shi > b.shi) a.shi = b.shi;
            if (b.slo < a.slo) b.slo = a.slo;
        } else {
            if (b.slo != kSMax) {
                int64_t nl = b.slo + 1;
                if (nl > a.slo) a.slo = nl;
            } else {
                a.slo = 1;
                a.shi = 0;
                return;
            }
            if (a.shi > kSMin) {
                int64_t nh = a.shi - 1;
                if (nh < b.shi) b.shi = nh;
            } else {
                a.slo = 1;
                a.shi = 0;
                return;
            }
        }
    }
    scalarCanon(a);
    scalarCanon(b);
}

static void refineLess(Scalar &a, Scalar &b, bool want_less, CmpClass cls) {
    // want_less: a < b (strict)
    (void)want_less;
    if (cls == CMP_UNSIGNED) {
        if (b.uhi == 0) {
            a.ulo = 1;
            a.uhi = 0;
            return;
        }
        if (a.uhi > b.uhi - 1) a.uhi = b.uhi - 1;
        if (a.ulo != kUMax) {
            uint64_t nb = a.ulo + 1;
            if (nb > b.ulo) b.ulo = nb;
        }
        scalarCanon(a);
        scalarCanon(b);
    } else {
        if (b.shi == kSMin) {
            a.slo = 1;
            a.shi = 0;
            return;
        }
        if (a.shi > b.shi - 1) a.shi = b.shi - 1;
        if (a.slo != kSMax) {
            int64_t nb = a.slo + 1;
            if (nb > b.slo) b.slo = nb;
        }
        scalarCanon(a);
        scalarCanon(b);
    }
}

// Adds a != c / a == c refinements for one scalar against an exact constant.
static void refineEqConst(Scalar &a, uint64_t c, bool equal) {
    if (equal) {
        Scalar k = scalarImm(c);
        a = scalarIntersect(a, k);
        return;
    }
    if (a.ulo == a.uhi) {
        if (a.ulo == c) { a.ulo = 1; a.uhi = 0; }
        return;
    }
    if (a.ulo == c) a.ulo = c + 1;
    if (a.uhi == c) a.uhi = c - 1;
    scalarCanon(a);
}

// ---------------------------------------------------------------------------
// Lexer / parser
// ---------------------------------------------------------------------------

static bool parseReg(std::string_view t, uint8_t &out) {
    if (t.size() < 2 || t.size() > 3) return false;
    if (t[0] != 'R' && t[0] != 'r') return false;
    int v = 0;
    for (size_t i = 1; i < t.size(); ++i) {
        if (t[i] < '0' || t[i] > '9') return false;
        v = v * 10 + (t[i] - '0');
        if (v > 99) return false;
    }
    if (t.size() == 3 && t[1] == '0') return false;  // reject R01
    if (v < 0 || v >= kNumRegs) return false;
    out = static_cast<uint8_t>(v);
    return true;
}

static bool parseImm(std::string_view t, uint64_t &v) {
    if (t.empty()) return false;
    size_t i = 0;
    bool neg = false;
    if (t[i] == '+' || t[i] == '-') {
        neg = (t[i] == '-');
        ++i;
    }
    if (i >= t.size()) return false;
    bool hex = false;
    if (i + 1 < t.size() && t[i] == '0' && (t[i + 1] == 'x' || t[i + 1] == 'X')) {
        hex = true;
        i += 2;
        if (i >= t.size()) return false;
    }
    uint64_t val = 0;
    bool overflow = false;
    for (; i < t.size(); ++i) {
        char c = t[i];
        unsigned d;
        if (c >= '0' && c <= '9') {
            d = static_cast<unsigned>(c - '0');
        } else if (hex && c >= 'a' && c <= 'f') {
            d = static_cast<unsigned>(c - 'a' + 10);
        } else if (hex && c >= 'A' && c <= 'F') {
            d = static_cast<unsigned>(c - 'A' + 10);
        } else {
            return false;
        }
        unsigned base = hex ? 16u : 10u;
        if (val > (UINT64_MAX - d) / base) {
            overflow = true;
            break;
        }
        val = val * base + d;
    }
    if (overflow) {
        // A literal that does not fit in 64 bits is a syntax error.
        return false;
    }
    // Fold the sign back into the 64-bit bit pattern (two's complement).
    v = neg ? (~val + 1) : val;
    return true;
}

static bool parseInt64(std::string_view t, int64_t &v) {
    uint64_t raw;
    if (!parseImm(t, raw)) return false;
    // Interpret the bit pattern as signed; range is unrestricted 64-bit.
    v = static_cast<int64_t>(raw);
    return true;
}

static bool parseWidth(std::string_view t, uint8_t &w) {
    if (t == "1") { w = 1; return true; }
    if (t == "2") { w = 2; return true; }
    if (t == "4") { w = 4; return true; }
    if (t == "8") { w = 8; return true; }
    return false;
}

static bool parseCond(std::string_view t, Cond &c) {
    if (t == "EQ") { c = C_EQ; return true; }
    if (t == "NE") { c = C_NE; return true; }
    if (t == "LT") { c = C_LT; return true; }
    if (t == "LE") { c = C_LE; return true; }
    if (t == "GT") { c = C_GT; return true; }
    if (t == "GE") { c = C_GE; return true; }
    if (t == "SLT") { c = C_SLT; return true; }
    if (t == "SLE") { c = C_SLE; return true; }
    if (t == "SGT") { c = C_SGT; return true; }
    if (t == "SGE") { c = C_SGE; return true; }
    return false;
}

struct ParseResult {
    bool ok = false;
    std::vector<Insn> insns;
};

struct LineTokens {
    std::string_view tok[6];
    int count = 0;
};

static inline bool isSpace(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\v' || c == '\f'; }

// Splits one line on whitespace, dropping everything after '#'.
static LineTokens splitLine(const char *p, size_t len) {
    LineTokens lt;
    size_t i = 0;
    while (i < len) {
        while (i < len && isSpace(p[i])) ++i;
        if (i >= len) break;
        if (p[i] == '#') break;
        size_t start = i;
        while (i < len && !isSpace(p[i])) ++i;
        if (lt.count < 6) lt.tok[lt.count] = std::string_view(p + start, i - start);
        ++lt.count;
    }
    return lt;
}

static inline bool svIs(std::string_view s, const char *lit) { return s == lit; }

static bool parseProgram(std::istream &in, ParseResult &pr) {
    std::string line;
    while (std::getline(in, line)) {
        LineTokens lt = splitLine(line.data(), line.size());
        if (lt.count == 0) continue;
        if (lt.count > 5) return false;
        const std::string_view *tok = lt.tok;
        const int nt = lt.count;
        Insn in2;
        const std::string_view op = tok[0];
        auto endsImm = [&]() {
            size_t n = op.size();
            return n > 4 && op.substr(n - 4) == "_IMM";
        };
        if (svIs(op, "MOV_IMM") || svIs(op, "MOV_REG")) {
            if (nt != 3) return false;
            uint8_t d;
            if (!parseReg(tok[1], d)) return false;
            if (svIs(op, "MOV_IMM")) {
                uint64_t v;
                if (!parseImm(tok[2], v)) return false;
                in2.op = OP_MOV_IMM;
                in2.dst = d;
                in2.imm = v;
            } else {
                uint8_t s;
                if (!parseReg(tok[2], s)) return false;
                in2.op = OP_MOV_REG;
                in2.dst = d;
                in2.src = s;
            }
        } else if (svIs(op, "EXIT")) {
            if (nt != 1) return false;
            in2.op = OP_EXIT;
        } else if (svIs(op, "JMP")) {
            if (nt != 2) return false;
            int64_t tgt;
            if (!parseInt64(tok[1], tgt)) return false;
            in2.op = OP_JMP;
            in2.off = tgt;
        } else if (svIs(op, "JCC_IMM") || svIs(op, "JCC_REG")) {
            if (nt != 5) return false;
            Cond c;
            uint8_t lhs;
            int64_t tgt;
            if (!parseCond(tok[1], c) || !parseReg(tok[2], lhs) || !parseInt64(tok[4], tgt))
                return false;
            in2.cond = c;
            in2.dst = lhs;
            in2.off = tgt;
            if (svIs(op, "JCC_IMM")) {
                uint64_t v;
                if (!parseImm(tok[3], v)) return false;
                in2.op = OP_JCC_IMM;
                in2.imm = v;
            } else {
                uint8_t rhs;
                if (!parseReg(tok[3], rhs)) return false;
                in2.op = OP_JCC_REG;
                in2.src = rhs;
            }
        } else if (svIs(op, "LDX") || svIs(op, "STX")) {
            if (nt != 5) return false;
            uint8_t w, x, y;
            int64_t off;
            if (!parseWidth(tok[1], w)) return false;
            in2.width = w;
            if (svIs(op, "LDX")) {
                // LDX <width> <dst> <base> <off>
                if (!parseReg(tok[2], x) || !parseReg(tok[3], y) ||
                    !parseInt64(tok[4], off))
                    return false;
                in2.op = OP_LDX;
                in2.dst = x;
                in2.base = y;
                in2.off = off;
            } else {
                // STX <width> <base> <off> <src>
                if (!parseReg(tok[2], x) || !parseInt64(tok[3], off) ||
                    !parseReg(tok[4], y))
                    return false;
                in2.op = OP_STX;
                in2.base = x;
                in2.off = off;
                in2.dst = y;
            }
        } else {
            uint8_t d, s;
            uint64_t v;
            Op immOp = OP_INVALID, regOp = OP_INVALID;
            if (svIs(op, "ADD_IMM") || svIs(op, "ADD_REG")) { immOp = OP_ADD_IMM; regOp = OP_ADD_REG; }
            else if (svIs(op, "SUB_IMM") || svIs(op, "SUB_REG")) { immOp = OP_SUB_IMM; regOp = OP_SUB_REG; }
            else if (svIs(op, "MUL_IMM") || svIs(op, "MUL_REG")) { immOp = OP_MUL_IMM; regOp = OP_MUL_REG; }
            else if (svIs(op, "DIV_IMM") || svIs(op, "DIV_REG")) { immOp = OP_DIV_IMM; regOp = OP_DIV_REG; }
            else if (svIs(op, "MOD_IMM") || svIs(op, "MOD_REG")) { immOp = OP_MOD_IMM; regOp = OP_MOD_REG; }
            else if (svIs(op, "AND_IMM") || svIs(op, "AND_REG")) { immOp = OP_AND_IMM; regOp = OP_AND_REG; }
            else if (svIs(op, "OR_IMM") || svIs(op, "OR_REG")) { immOp = OP_OR_IMM; regOp = OP_OR_REG; }
            else if (svIs(op, "XOR_IMM") || svIs(op, "XOR_REG")) { immOp = OP_XOR_IMM; regOp = OP_XOR_REG; }
            else if (svIs(op, "LSH_IMM") || svIs(op, "LSH_REG")) { immOp = OP_LSH_IMM; regOp = OP_LSH_REG; }
            else if (svIs(op, "RSH_IMM") || svIs(op, "RSH_REG")) { immOp = OP_RSH_IMM; regOp = OP_RSH_REG; }
            else if (svIs(op, "ARSH_IMM") || svIs(op, "ARSH_REG")) { immOp = OP_ARSH_IMM; regOp = OP_ARSH_REG; }
            else return false;
            if (nt != 3) return false;
            if (!parseReg(tok[1], d)) return false;
            if (endsImm()) {
                if (!parseImm(tok[2], v)) return false;
                in2.op = immOp;
                in2.dst = d;
                in2.imm = v;
            } else {
                if (!parseReg(tok[2], s)) return false;
                in2.op = regOp;
                in2.dst = d;
                in2.src = s;
            }
        }
        pr.insns.push_back(in2);
        if (pr.insns.size() > 4000000u) return false;
    }
    pr.ok = !pr.insns.empty();
    return pr.ok;
}

// ---------------------------------------------------------------------------
// Abstract state: registers, stack bytes and packet-safe length
// ---------------------------------------------------------------------------

enum RegKind : uint8_t {
    K_UNINIT = 0, K_SCALAR = 1, K_PKT = 2, K_END = 3, K_STACK = 4, K_UNKNOWN = 5
};

struct RegVal {
    uint8_t kind = K_UNINIT;
    int64_t lo = 0, hi = 0;  // pointer offset interval (valid for pointer kinds)
    Scalar s;                // scalar value (valid for K_SCALAR)
};

struct SlotVal {
    int16_t key = -1;        // byte address / 8 in [0,64)
    uint8_t kind = K_UNINIT;
    int64_t lo = 0, hi = 0;
    Scalar s;
};

constexpr int kMaxSlots = 16;
constexpr int64_t kOffLim = static_cast<int64_t>(1) << 40;

struct State {
    RegVal r[kNumRegs];
    uint64_t initBits[8];    // one bit per stack byte
    uint64_t ptrMask;        // one bit per 8-byte slot: pointer stored
    SlotVal slot[kMaxSlots];
    int slotCount = 0;
    int32_t pktRange = 0;
};

static inline bool isPtrKind(uint8_t k) {
    return k == K_PKT || k == K_END || k == K_STACK || k == K_UNKNOWN;
}

static inline bool getBit(const uint64_t *bits, int b) {
    return (bits[b >> 6] >> (b & 63)) & 1u;
}
static inline void setBit(uint64_t *bits, int b) {
    bits[b >> 6] |= (static_cast<uint64_t>(1) << (b & 63));
}

// --- stack slot bookkeeping ------------------------------------------------

static SlotVal *findSlot(State &st, int key) {
    for (int i = 0; i < st.slotCount; ++i)
        if (st.slot[i].key == key) return &st.slot[i];
    return nullptr;
}
static const SlotVal *findSlot(const State &st, int key) {
    for (int i = 0; i < st.slotCount; ++i)
        if (st.slot[i].key == key) return &st.slot[i];
    return nullptr;
}
static SlotVal *ensureSlot(State &st, int key) {
    SlotVal *s = findSlot(st, key);
    if (s) return s;
    if (st.slotCount >= kMaxSlots) return nullptr;
    s = &st.slot[st.slotCount++];
    s->key = static_cast<int16_t>(key);
    return s;
}

// Invalidate exact-slot provenance overlapping bytes [a, b).  The per-slot
// pointer-taint bit is only cleared when the write fully covers that slot;
// partial overwrites of a slot that held pointer bytes keep the taint so a
// later 8-byte scalar reload cannot launder a pointer.
static void invalidateSlots(State &st, int a, int b, bool keepFull) {
    for (int i = 0; i < st.slotCount;) {
        int ka = st.slot[i].key * 8;
        int kb = ka + 8;
        bool overlap = !(kb <= a || ka >= b);
        bool full = (a <= ka && b >= kb);
        if (overlap && !(keepFull && full)) {
            st.slot[i] = st.slot[st.slotCount - 1];
            --st.slotCount;
            continue;
        }
        ++i;
    }
    int sa = a / 8, sb = (b - 1) / 8;
    for (int k = sa; k <= sb; ++k) {
        bool full = (a <= k * 8 && b >= k * 8 + 8);
        if (full) st.ptrMask &= ~(static_cast<uint64_t>(1) << k);
    }
}

// --- join (used at CFG merge points) ---------------------------------------

static Scalar scalarHull(const Scalar &a, const Scalar &b) {
    Scalar r;
    r.slo = std::min(a.slo, b.slo);
    r.shi = std::max(a.shi, b.shi);
    r.ulo = std::min(a.ulo, b.ulo);
    r.uhi = std::max(a.uhi, b.uhi);
    uint64_t ones = a.tv & b.tv;
    uint64_t zeros = (~(a.tv | a.tm)) & (~(b.tv | b.tm));
    r.tv = ones;
    r.tm = ~(ones | zeros);
    scalarCanon(r);
    return r;
}

static RegVal joinReg(const RegVal &a, const RegVal &b) {
    RegVal r;
    if (a.kind == b.kind) {
        r.kind = a.kind;
        if (a.kind == K_SCALAR) {
            r.s = scalarHull(a.s, b.s);
        } else if (isPtrKind(a.kind)) {
            r.lo = std::min(a.lo, b.lo);
            r.hi = std::max(a.hi, b.hi);
        }
        return r;
    }
    if (a.kind == K_UNINIT || b.kind == K_UNINIT) {
        r.kind = K_UNINIT;  // not definitely initialised on all paths
        return r;
    }
    if (isPtrKind(a.kind) && isPtrKind(b.kind)) {
        // Distinct pointer classes (e.g. packet vs stack) merge to an
        // unusable pointer: no dereference can be justified afterwards.
        r.kind = K_UNKNOWN;
        r.lo = -kOffLim;
        r.hi = kOffLim;
        return r;
    }
    if (isPtrKind(a.kind) || isPtrKind(b.kind)) {
        r.kind = K_UNKNOWN;  // mixed pointer / scalar: assume worst
        r.lo = -kOffLim;
        r.hi = kOffLim;
        return r;
    }
    r.kind = K_UNINIT;
    return r;
}

static State joinState(const State &a, const State &b) {
    State r;
    for (int i = 0; i < kNumRegs; ++i) r.r[i] = joinReg(a.r[i], b.r[i]);
    for (int i = 0; i < 8; ++i) r.initBits[i] = a.initBits[i] & b.initBits[i];
    r.ptrMask = a.ptrMask | b.ptrMask;
    r.pktRange = std::min(a.pktRange, b.pktRange);
    // Keep exact spill values only when identical on both paths.
    for (int i = 0; i < a.slotCount; ++i) {
        const SlotVal *bv = findSlot(b, a.slot[i].key);
        if (!bv) continue;
        bool same = bv->kind == a.slot[i].kind;
        if (same && a.slot[i].kind == K_SCALAR) {
            same = bv->s.slo == a.slot[i].s.slo && bv->s.shi == a.slot[i].s.shi &&
                   bv->s.ulo == a.slot[i].s.ulo && bv->s.uhi == a.slot[i].s.uhi &&
                   bv->s.tv == a.slot[i].s.tv && bv->s.tm == a.slot[i].s.tm;
        } else if (same && isPtrKind(a.slot[i].kind)) {
            same = bv->lo == a.slot[i].lo && bv->hi == a.slot[i].hi;
        }
        if (!same) continue;
        if (r.slotCount >= kMaxSlots) break;
        r.slot[r.slotCount++] = a.slot[i];
    }
    return r;
}

// ---------------------------------------------------------------------------
// Verification errors
// ---------------------------------------------------------------------------

struct Verr {
    const char *code = nullptr;
    size_t pc = 0;
};

static inline bool fail(Verr &e, const char *code, size_t pc) {
    e.code = code;
    e.pc = pc;
    return false;
}

// ---------------------------------------------------------------------------
// Execution of a single instruction over an abstract state
// ---------------------------------------------------------------------------

static inline bool writableReg(uint8_t r) { return r != 2 && r != 10; }

static inline RegVal regScalar(const Scalar &s) {
    RegVal v;
    v.kind = K_SCALAR;
    v.s = s;
    return v;
}

static Scalar scalarRangeWidth(unsigned w) {
    Scalar s;
    if (w >= 8) return s;
    uint64_t hi = (static_cast<uint64_t>(1) << (8 * w)) - 1;
    s.ulo = 0;
    s.uhi = hi;
    s.slo = 0;
    s.shi = static_cast<int64_t>(hi);
    s.tv = 0;
    s.tm = hi;
    return s;
}

static bool arithmeticShift(int64_t v, unsigned sh, int64_t &out) {
    if (sh == 0) {
        out = v;
        return true;
    }
    if (v >= 0) {
        out = static_cast<int64_t>(static_cast<uint64_t>(v) >> sh);
    } else {
        out = ~static_cast<int64_t>(static_cast<uint64_t>(~v) >> sh);
    }
    return true;
}

static Scalar sArshSigned(const Scalar &a, unsigned shmin, unsigned shmax) {
    Scalar r;
    int64_t lo, hi;
    arithmeticShift(a.slo, shmax, lo);
    arithmeticShift(a.shi, shmin, hi);
    r.slo = lo;
    r.shi = hi;
    r.tv = 0;
    r.tm = kUMax;
    r.ulo = 0;
    r.uhi = kUMax;
    scalarCanon(r);
    return r;
}

static void refineLE(Scalar &a, Scalar &b, bool truth, CmpClass cls) {
    refineOrder(a, b, true, truth, cls);
}

static void applyScalarCond(Scalar &a, Scalar &b, Cond c, bool truth) {
    switch (c) {
        case C_EQ:
        case C_NE: {
            bool eq = (c == C_EQ) ? truth : !truth;
            bool aConst = (a.ulo == a.uhi);
            bool bConst = (b.ulo == b.uhi);
            if (eq) {
                if (aConst && bConst) {
                    if (a.ulo != b.ulo) {
                        a.ulo = 1;
                        a.uhi = 0;
                    }
                } else if (bConst) {
                    refineEqConst(a, b.ulo, true);
                } else if (aConst) {
                    refineEqConst(b, a.ulo, true);
                } else {
                    Scalar common = scalarIntersect(a, b);
                    a = common;
                    b = common;
                }
            } else {
                if (aConst && bConst) {
                    if (a.ulo == b.ulo) {
                        a.ulo = 1;
                        a.uhi = 0;
                    }
                } else if (bConst) {
                    refineEqConst(a, b.ulo, false);
                } else if (aConst) {
                    refineEqConst(b, a.ulo, false);
                }
            }
            return;
        }
        case C_LT:
            if (truth) refineLess(a, b, true, CMP_UNSIGNED);
            else refineLE(b, a, true, CMP_UNSIGNED);
            return;
        case C_LE:
            if (truth) refineLE(a, b, true, CMP_UNSIGNED);
            else refineLess(b, a, true, CMP_UNSIGNED);
            return;
        case C_GT:
            if (truth) refineLess(b, a, true, CMP_UNSIGNED);
            else refineLE(a, b, true, CMP_UNSIGNED);
            return;
        case C_GE:
            if (truth) refineLE(b, a, true, CMP_UNSIGNED);
            else refineLess(a, b, true, CMP_UNSIGNED);
            return;
        case C_SLT:
            if (truth) refineLess(a, b, true, CMP_SIGNED);
            else refineLE(b, a, true, CMP_SIGNED);
            return;
        case C_SLE:
            if (truth) refineLE(a, b, true, CMP_SIGNED);
            else refineLess(b, a, true, CMP_SIGNED);
            return;
        case C_SGT:
            if (truth) refineLess(b, a, true, CMP_SIGNED);
            else refineLE(a, b, true, CMP_SIGNED);
            return;
        case C_SGE:
            if (truth) refineLE(b, a, true, CMP_SIGNED);
            else refineLess(a, b, true, CMP_SIGNED);
            return;
        default:
            return;
    }
}

// ---------------------------------------------------------------------------
// CFG / structure
// ---------------------------------------------------------------------------

struct Graph {
    size_t n = 0;
    std::vector<Insn> insn;
};

static bool targetValid(const Insn &in, size_t n, size_t &tgt) {
    if ((in.op == OP_JMP || in.op == OP_JCC_IMM || in.op == OP_JCC_REG)) {
        if (in.off < 0) return false;
        uint64_t t = static_cast<uint64_t>(in.off);
        if (t >= static_cast<uint64_t>(n)) return false;
        tgt = static_cast<size_t>(t);
    }
    return true;
}

// Conditional-jump predicate, shared by the CFG walkers below.
static bool isCondJump(Op op) { return op == OP_JCC_IMM || op == OP_JCC_REG; }

// Computes the successor state of a conditional jump for the taken / not-taken
// edge, refining scalar ranges (signed + unsigned + tnum) and raising
// pkt_range on packet-pointer <= packet-end edges.  Returns false when the
// edge is infeasible (its path condition is contradictory).
static bool refineBranchState(const Graph &g, size_t pc, const State &in,
                              bool taken, State &out) {
    out = in;
    const Insn &ins = g.insn[pc];
    RegVal &a = out.r[ins.dst];
    RegVal &b = out.r[ins.src];

    if (a.kind == K_SCALAR) {
        Scalar as = a.s;
        if (ins.op == OP_JCC_IMM) {
            Scalar cs = scalarImm(ins.imm);
            applyScalarCond(as, cs, ins.cond, taken);
            a.s = as;
            if (scalarEmpty(as)) return false;
        } else if (ins.op == OP_JCC_REG && b.kind == K_SCALAR) {
            Scalar cs = b.s;
            applyScalarCond(as, cs, ins.cond, taken);
            a.s = as;
            b.s = cs;
            if (scalarEmpty(as) || scalarEmpty(cs)) return false;
        }
    }

    // Packet-tail guard: on the edge where pkt_ptr <= pkt_end holds, the
    // verified safe byte count grows to at least the pointer offset.  Both
    // operand orders are recognised (ptr <= end as well as end >= ptr).
    if (ins.op == OP_JCC_REG) {
        // Which ordering does the chosen edge assert?  (CMP_NONE = neither.)
        enum Order { CMP_NONE, CMP_LE, CMP_GE } ord = CMP_NONE;
        switch (ins.cond) {
            case C_LE: ord = taken ? CMP_LE : CMP_GE; break;
            case C_LT: ord = taken ? CMP_LE : CMP_GE; break;
            case C_GE: ord = taken ? CMP_GE : CMP_LE; break;
            case C_GT: ord = taken ? CMP_GE : CMP_LE; break;
            case C_EQ: ord = taken ? CMP_LE : CMP_NONE; break;  // equal implies <=
            default: break;
        }
        int64_t cand = -1;
        if (ord == CMP_LE) {
            if (a.kind == K_PKT && b.kind == K_END && a.lo >= 0) cand = a.lo;
        } else if (ord == CMP_GE) {
            if (b.kind == K_PKT && a.kind == K_END && b.lo >= 0) cand = b.lo;
        } else if (ins.cond == C_EQ && taken) {
            // Equality asserts ptr <= end in whichever operand order it is
            // written; both directions carry the same safe-length fact.
            if (a.kind == K_PKT && b.kind == K_END && a.lo >= 0) cand = a.lo;
            if (b.kind == K_PKT && a.kind == K_END && b.lo >= 0) cand = b.lo;
        }
        if (cand > out.pktRange) {
            out.pktRange = (cand > INT32_MAX) ? INT32_MAX : static_cast<int32_t>(cand);
        }
    }
    return true;
}

// ---------------------------------------------------------------------------
// Error codes and memory-access helpers
// ---------------------------------------------------------------------------

static const char *kLoop = "LOOP_DETECTED";
static const char *kBadJump = "BAD_JUMP";
static const char *kFallthrough = "FALLTHROUGH";
static const char *kUninitReg = "UNINIT_REG";
static const char *kRoReg = "RO_REG";
static const char *kUninitStack = "UNINIT_STACK";
static const char *kStackOob = "STACK_OOB";
static const char *kPktOob = "PKT_OOB";
static const char *kInvalidMem = "INVALID_MEM_ACCESS";
static const char *kInvalidArith = "INVALID_PTR_ARITH";
static const char *kDivZero = "DIV_ZERO";
static const char *kShiftOob = "SHIFT_OOB";
static const char *kPtrLeak = "PTR_LEAK";
static const char *kUninitExit = "UNINIT_EXIT";

// Returns true if interval [lo,hi] has no wrap (for pointer offset arithmetic).
static bool addOffset(int64_t lo, int64_t hi, int64_t d, int64_t &nlo, int64_t &nhi) {
    i128 l = static_cast<i128>(lo) + d;
    i128 h = static_cast<i128>(hi) + d;
    if (!fitsI64(l) || !fitsI64(h)) return false;
    nlo = static_cast<int64_t>(l);
    nhi = static_cast<int64_t>(h);
    if (nlo > nhi) return false;
    return true;
}

// An access [lo, hi] to a stack frame is fully inside [-512, 0) only if both
// endpoints are inside; helper kept close to its use site for clarity.
static inline bool stackSpanInside(int64_t lo, int64_t last) {
    return lo >= -kStackSize && last < 0;
}

// ---------------------------------------------------------------------------
// Main verifier
// ---------------------------------------------------------------------------

class Verifier {
  public:
    explicit Verifier(const Graph &g) : g_(g) {}

    bool run(Verr &err, uint64_t &visited, uint64_t &pruned, int32_t &maxRange) {
        if (!structure(err)) return false;
        if (!detectCycles(err)) return false;
        return interpret(err, visited, pruned, maxRange);
    }

  private:
    const Graph &g_;
    std::vector<uint8_t> color_;

    // ---- structural validation -------------------------------------------

    struct Succ {
        int count = 0;
        size_t pc[2]{};
    };

    bool structure(Verr &err) {
        size_t n = g_.n;
        for (size_t pc = 0; pc < n; ++pc) {
            const Insn &in = g_.insn[pc];
            if (in.op == OP_JMP || in.op == OP_JCC_IMM || in.op == OP_JCC_REG) {
                size_t tgt;
                if (!targetValid(in, n, tgt)) return fail(err, kBadJump, pc);
            }
            if (in.op == OP_EXIT) continue;
            if (in.op == OP_JMP) continue;
            // Everything else falls through to pc+1.
            if (pc + 1 >= n) return fail(err, kFallthrough, pc);
        }
        return true;
    }

    // Successors in a stable order: taken target first, then fallthrough.
    Succ successorsOf(size_t pc) const {
        Succ s;
        const Insn &in = g_.insn[pc];
        switch (in.op) {
            case OP_EXIT:
                break;
            case OP_JMP:
                s.pc[s.count++] = static_cast<size_t>(in.off);
                break;
            case OP_JCC_IMM:
            case OP_JCC_REG:
                s.pc[s.count++] = static_cast<size_t>(in.off);
                s.pc[s.count++] = pc + 1;
                break;
            default:
                s.pc[s.count++] = pc + 1;
                break;
        }
        return s;
    }

    // ---- cycle detection (iterative DFS, reachable nodes only) -----------
    bool detectCycles(Verr &err) {
        size_t n = g_.n;
        color_.assign(n, 0);
        struct Frame { size_t pc; uint8_t phase; };
        std::vector<Frame> stk;
        stk.reserve(64);
        color_[0] = 1;
        stk.push_back({0, 0});
        while (!stk.empty()) {
            Frame &f = stk.back();
            const Insn &in = g_.insn[f.pc];
            if (f.phase == 0) {
                f.phase = 1;
                if (in.op == OP_EXIT) {
                    color_[f.pc] = 2;
                    stk.pop_back();
                    continue;
                }
            }
            // Successor iterator: phase 1 -> first candidate, then advance.
            bool haveSucc = false;
            size_t succ = 0;
            bool isJump = (in.op == OP_JMP);
            bool isCond = isCondJump(in.op);
            if (f.phase == 1) {
                if (isJump) {
                    succ = static_cast<size_t>(in.off);
                    haveSucc = true;
                    f.phase = 2;
                } else if (isCond) {
                    succ = static_cast<size_t>(in.off);
                    haveSucc = true;
                    f.phase = 2;
                } else {
                    succ = f.pc + 1;
                    haveSucc = true;
                    f.phase = 3;
                }
            } else if (f.phase == 2 && isCond) {
                succ = f.pc + 1;
                haveSucc = true;
                f.phase = 3;
            }
            size_t cur = f.pc;
            if (!haveSucc) {
                color_[cur] = 2;
                stk.pop_back();
                continue;
            }
            if (color_[succ] == 1) return fail(err, kLoop, cur);
            if (color_[succ] == 0) {
                color_[succ] = 1;
                stk.push_back({succ, 0});
            }
        }
        return true;
    }

    // ---- abstract interpretation -----------------------------------------
    //
    // The CFG has been proven acyclic, so a reverse-postorder topological sweep
    // executes every reachable instruction exactly once.  Incoming abstract
    // states are joined at merge points; diamond-shaped guards therefore cost
    // O(1) state per join point instead of enumerating exponential paths.

    void computeTopo(std::vector<size_t> &order) {
        size_t n = g_.n;
        std::vector<uint8_t> seen(n, 0);
        order.clear();
        order.reserve(n);
        struct Frame { size_t pc; uint8_t next; };
        std::vector<Frame> stk;
        stk.reserve(64);
        seen[0] = 1;
        stk.push_back({0, 0});
        while (!stk.empty()) {
            Frame &f = stk.back();
            Succ s = successorsOf(f.pc);
            if (f.next < s.count) {
                size_t nx = s.pc[f.next++];
                if (!seen[nx]) {
                    seen[nx] = 1;
                    stk.push_back({nx, 0});
                }
            } else {
                order.push_back(f.pc);
                stk.pop_back();
            }
        }
        std::reverse(order.begin(), order.end());
    }

    bool interpret(Verr &err, uint64_t &visited, uint64_t &pruned, int32_t &maxRange) {
        size_t n = g_.n;
        visited = 0;
        pruned = 0;
        maxRange = 0;

        std::vector<size_t> order;
        computeTopo(order);

        std::vector<int32_t> stateOf(n, -1);
        std::vector<State> pool;
        pool.reserve(64);
        std::vector<int32_t> freeList;

        auto allocState = [&](const State &st) -> int32_t {
            if (!freeList.empty()) {
                int32_t id = freeList.back();
                freeList.pop_back();
                pool[id] = st;
                return id;
            }
            pool.push_back(st);
            return static_cast<int32_t>(pool.size() - 1);
        };

        State init;
        installEntry(init);
        stateOf[0] = allocState(init);

        for (size_t idx = 0; idx < order.size(); ++idx) {
            size_t pc = order[idx];
            int32_t sid = stateOf[pc];
            if (sid < 0) continue;  // unreachable through feasible edges
            stateOf[pc] = -1;
            const State &st = pool[sid];
            if (st.pktRange > maxRange) maxRange = st.pktRange;
            ++visited;

            ExecRes res;
            if (!exec(pc, st, res, err)) return false;
            pruned += static_cast<uint64_t>(res.prunedEdges);
            for (int k = 0; k < res.count; ++k) {
                size_t tgt = res.target[k];
                const State &nx = res.next[k];
                if (nx.pktRange > maxRange) maxRange = nx.pktRange;
                int32_t tid = stateOf[tgt];
                if (tid < 0) {
                    stateOf[tgt] = allocState(nx);
                } else {
                    pool[tid] = joinState(pool[tid], nx);
                }
            }
            freeList.push_back(sid);
        }
        return true;
    }

    void installEntry(State &st) {
        st.r[1].kind = K_PKT;
        st.r[1].lo = st.r[1].hi = 0;
        st.r[2].kind = K_END;
        st.r[2].lo = st.r[2].hi = 0;
        st.r[10].kind = K_STACK;
        st.r[10].lo = st.r[10].hi = 0;
        for (int i = 0; i < 8; ++i) st.initBits[i] = 0;
        st.ptrMask = 0;
        st.slotCount = 0;
        st.pktRange = 0;
    }

    // ---- instruction semantics -------------------------------------------

    static constexpr int kMaxSucc = 2;
    struct ExecRes {
        int count = 0;
        int prunedEdges = 0;
        size_t target[kMaxSucc]{};
        State next[kMaxSucc];
    };

    static bool doubleScalar(const Insn &in, const State &st, Scalar &a, Scalar &b,
                             Verr &err, size_t pc) {
        const RegVal &ra = st.r[in.dst];
        if (ra.kind == K_UNINIT) return fail(err, kUninitReg, pc);
        if (ra.kind != K_SCALAR) return fail(err, kInvalidArith, pc);
        a = ra.s;
        if (in.op == OP_JCC_IMM || in.op == OP_ADD_IMM || in.op == OP_SUB_IMM ||
            in.op == OP_MUL_IMM || in.op == OP_DIV_IMM || in.op == OP_MOD_IMM ||
            in.op == OP_AND_IMM || in.op == OP_OR_IMM || in.op == OP_XOR_IMM ||
            in.op == OP_LSH_IMM || in.op == OP_RSH_IMM || in.op == OP_ARSH_IMM) {
            b = scalarImm(in.imm);
        } else {
            const RegVal &rb = st.r[in.src];
            if (rb.kind == K_UNINIT) return fail(err, kUninitReg, pc);
            if (rb.kind != K_SCALAR) return fail(err, kInvalidArith, pc);
            b = rb.s;
        }
        return true;
    }

    // Checks a memory access base register; yields the pointer class and
    // offset interval.
    static bool memBase(const State &st, const Insn &in, uint8_t baseReg,
                        const char *&oobCode, uint8_t &kind, int64_t &lo,
                        int64_t &hi, Verr &err, size_t pc) {
        const RegVal &b = st.r[baseReg];
        if (b.kind == K_UNINIT) return fail(err, kUninitReg, pc);
        if (b.kind == K_SCALAR) return fail(err, kInvalidMem, pc);
        if (b.kind == K_UNKNOWN) return fail(err, kInvalidMem, pc);
        kind = b.kind;
        if (!addOffset(b.lo, b.hi, in.off, lo, hi)) return fail(err, kInvalidMem, pc);
        oobCode = (b.kind == K_STACK) ? kStackOob : kPktOob;
        return true;
    }

    bool exec(size_t pc, const State &st, ExecRes &res, Verr &err) {
        const Insn &in = g_.insn[pc];
        switch (in.op) {
            case OP_MOV_IMM: {
                if (!writableReg(in.dst)) return fail(err, kRoReg, pc);
                res.next[0] = st;
                res.next[0].r[in.dst] = regScalar(scalarImm(in.imm));
                emit(res, pc + 1);
                return true;
            }
            case OP_MOV_REG: {
                if (!writableReg(in.dst)) return fail(err, kRoReg, pc);
                if (st.r[in.src].kind == K_UNINIT) return fail(err, kUninitReg, pc);
                res.next[0] = st;
                res.next[0].r[in.dst] = st.r[in.src];
                emit(res, pc + 1);
                return true;
            }
            case OP_EXIT: {
                const RegVal &r0 = st.r[0];
                if (r0.kind == K_UNINIT) return fail(err, kUninitExit, pc);
                if (isPtrKind(r0.kind)) return fail(err, kPtrLeak, pc);
                return true;
            }
            case OP_JMP:
                res.next[0] = st;
                emit(res, static_cast<size_t>(in.off));
                return true;
            case OP_JCC_IMM:
            case OP_JCC_REG: {
                const RegVal &ra = st.r[in.dst];
                if (ra.kind == K_UNINIT) return fail(err, kUninitReg, pc);
                if (in.op == OP_JCC_REG && st.r[in.src].kind == K_UNINIT)
                    return fail(err, kUninitReg, pc);
                State t, f;
                bool tOK = refineBranchState(g_, pc, st, true, t);
                bool fOK = refineBranchState(g_, pc, st, false, f);
                if (tOK) {
                    res.next[res.count] = t;
                    res.target[res.count] = static_cast<size_t>(in.off);
                    ++res.count;
                } else {
                    ++res.prunedEdges;
                }
                if (fOK) {
                    res.next[res.count] = f;
                    res.target[res.count] = pc + 1;
                    ++res.count;
                } else {
                    ++res.prunedEdges;
                }
                return true;
            }
            case OP_ADD_IMM:
            case OP_ADD_REG:
                return execAdd(pc, st, res, in, err);
            case OP_SUB_IMM:
            case OP_SUB_REG:
                return execSub(pc, st, res, in, err);
            case OP_MUL_IMM:
            case OP_MUL_REG:
            case OP_DIV_IMM:
            case OP_DIV_REG:
            case OP_MOD_IMM:
            case OP_MOD_REG:
            case OP_AND_IMM:
            case OP_AND_REG:
            case OP_OR_IMM:
            case OP_OR_REG:
            case OP_XOR_IMM:
            case OP_XOR_REG:
            case OP_LSH_IMM:
            case OP_LSH_REG:
            case OP_RSH_IMM:
            case OP_RSH_REG:
            case OP_ARSH_IMM:
            case OP_ARSH_REG:
                return execScalarAlu(pc, st, res, in, err);
            case OP_LDX:
                return execLdx(pc, st, res, in, err);
            case OP_STX:
                return execStx(pc, st, res, in, err);
            default:
                return fail(err, "INVALID", pc);
        }
    }

    static void emit(ExecRes &res, size_t target) {
        res.target[res.count] = target;  // next[res.count] was filled by caller
        ++res.count;
    }

    // PTR +/- SCALAR and scalar arithmetic.
    bool execAdd(size_t pc, const State &st, ExecRes &res, const Insn &in, Verr &err) {
        if (!writableReg(in.dst)) return fail(err, kRoReg, pc);
        const RegVal &a = st.r[in.dst];
        if (a.kind == K_UNINIT) return fail(err, kUninitReg, pc);
        RegVal b;
        if (in.op == OP_ADD_IMM) {
            b = regScalar(scalarImm(in.imm));
        } else {
            b = st.r[in.src];
            if (b.kind == K_UNINIT) return fail(err, kUninitReg, pc);
        }
        RegVal out;
        if (a.kind == K_SCALAR && b.kind == K_SCALAR) {
            out = regScalar(sAdd(a.s, b.s));
        } else if (a.kind == K_SCALAR && isPtrKind(b.kind)) {
            // scalar + pointer is commutative; result pointer
            if (!ptrAdd(b, a, out)) return fail(err, kInvalidArith, pc);
        } else if (isPtrKind(a.kind) && b.kind == K_SCALAR) {
            if (!ptrAdd(a, b, out)) return fail(err, kInvalidArith, pc);
        } else {
            return fail(err, kInvalidArith, pc);
        }
        res.next[0] = st;
        res.next[0].r[in.dst] = out;
        emit(res, pc + 1);
        return true;
    }

    bool execSub(size_t pc, const State &st, ExecRes &res, const Insn &in, Verr &err) {
        if (!writableReg(in.dst)) return fail(err, kRoReg, pc);
        const RegVal &a = st.r[in.dst];
        if (a.kind == K_UNINIT) return fail(err, kUninitReg, pc);
        RegVal b;
        if (in.op == OP_SUB_IMM) {
            b = regScalar(scalarImm(in.imm));
        } else {
            b = st.r[in.src];
            if (b.kind == K_UNINIT) return fail(err, kUninitReg, pc);
        }
        RegVal out;
        if (a.kind == K_SCALAR && b.kind == K_SCALAR) {
            out = regScalar(sSub(a.s, b.s));
        } else if (isPtrKind(a.kind) && b.kind == K_SCALAR) {
            // PTR - SCALAR: negate the scalar interval, taking care that the
            // signed negation of INT64_MIN is not representable.
            if (b.s.slo == INT64_MIN) return fail(err, kInvalidArith, pc);
            RegVal nb = regScalar(b.s);
            nb.s.slo = -b.s.shi;
            nb.s.shi = -b.s.slo;
            if (!ptrAdd(a, nb, out)) return fail(err, kInvalidArith, pc);
        } else {
            return fail(err, kInvalidArith, pc);
        }
        res.next[0] = st;
        res.next[0].r[in.dst] = out;
        emit(res, pc + 1);
        return true;
    }

    // pointer + scalar interval, with overflow detection.  A wrap of the
    // 64-bit offset is illegal pointer arithmetic; large-but-representable
    // offsets are kept as-is and judged by the memory bounds checks.
    static bool ptrAdd(const RegVal &p, const RegVal &s, RegVal &out) {
        if (p.kind == K_UNKNOWN) return false;
        i128 l = static_cast<i128>(p.lo) + s.s.slo;
        i128 h = static_cast<i128>(p.hi) + s.s.shi;
        if (!fitsI64(l) || !fitsI64(h)) return false;
        if (l > h) return false;
        out.kind = p.kind;
        out.lo = static_cast<int64_t>(l);
        out.hi = static_cast<int64_t>(h);
        return true;
    }

    bool execScalarAlu(size_t pc, const State &st, ExecRes &res, const Insn &in,
                       Verr &err) {
        if (!writableReg(in.dst)) return fail(err, kRoReg, pc);
        Scalar a, b;
        if (!doubleScalar(in, st, a, b, err, pc)) return false;
        Scalar out;
        bool imm = (in.op == OP_MUL_IMM || in.op == OP_DIV_IMM || in.op == OP_MOD_IMM ||
                    in.op == OP_AND_IMM || in.op == OP_OR_IMM || in.op == OP_XOR_IMM ||
                    in.op == OP_LSH_IMM || in.op == OP_RSH_IMM || in.op == OP_ARSH_IMM);

        switch (in.op) {
            case OP_MUL_IMM:
            case OP_MUL_REG:
                out = sMul(a, b);
                break;
            case OP_DIV_IMM:
            case OP_DIV_REG:
            case OP_MOD_IMM:
            case OP_MOD_REG: {
                if (b.ulo == 0) return fail(err, kDivZero, pc);
                if (in.op == OP_DIV_IMM || in.op == OP_DIV_REG)
                    out = sUDiv(a, b);
                else
                    out = sUMod(a, b);
                break;
            }
            case OP_AND_IMM:
            case OP_AND_REG:
                out = sAnd(a, b);
                if (imm) {
                    // constant mask: bound the unsigned result precisely
                    uint64_t m = in.imm;
                    if (m == 0) out = scalarImm(0);
                }
                break;
            case OP_OR_IMM:
            case OP_OR_REG:
                out = sOr(a, b);
                break;
            case OP_XOR_IMM:
            case OP_XOR_REG:
                out = sXor(a, b);
                break;
            case OP_LSH_IMM:
            case OP_LSH_REG:
            case OP_RSH_IMM:
            case OP_RSH_REG:
            case OP_ARSH_IMM:
            case OP_ARSH_REG: {
                uint64_t shlo, shhi;
                if (imm) {
                    shlo = shhi = in.imm;
                } else {
                    shlo = b.ulo;
                    shhi = b.uhi;
                }
                if (shhi > 63) return fail(err, kShiftOob, pc);
                unsigned lo = static_cast<unsigned>(shlo);
                unsigned hi = static_cast<unsigned>(shhi);
                switch (in.op) {
                    case OP_LSH_IMM:
                    case OP_LSH_REG:
                        out = scalarHull(sLsh(a, lo), sLsh(a, hi));
                        break;
                    case OP_RSH_IMM:
                    case OP_RSH_REG:
                        out = scalarHull(sRsh(a, lo), sRsh(a, hi));
                        break;
                    default:
                        out = sArshSigned(a, lo, hi);
                        break;
                }
                break;
            }
            default:
                return fail(err, "INVALID", pc);
        }
        res.next[0] = st;
        res.next[0].r[in.dst] = regScalar(out);
        emit(res, pc + 1);
        return true;
    }

    // ---- memory ------------------------------------------------------------

    static bool legalWidth(uint8_t w) { return w == 1 || w == 2 || w == 4 || w == 8; }

    // Returns the greatest pointer offset the interval can take, or INT64_MAX
    // when the upper bound overflows.  `width` is the access width.
    static int64_t accessLastByte(int64_t hi, unsigned width) {
        if (hi > INT64_MAX - static_cast<int64_t>(width)) return INT64_MAX;
        return hi + static_cast<int64_t>(width) - 1;
    }

    bool execLdx(size_t pc, const State &st, ExecRes &res, const Insn &in, Verr &err) {
        if (!legalWidth(in.width)) return fail(err, kInvalidMem, pc);
        if (!writableReg(in.dst)) return fail(err, kRoReg, pc);
        const char *oob = nullptr;
        uint8_t kind = 0;
        int64_t lo, hi;
        if (!memBase(st, in, in.base, oob, kind, lo, hi, err, pc)) return false;
        const int64_t last = accessLastByte(hi, in.width);

        RegVal out;
        if (kind == K_STACK) {
            if (!stackSpanInside(lo, last)) return fail(err, kStackOob, pc);
            // byte range [lo, last] in [-512, -1]
            int a = static_cast<int>(lo + kStackSize);
            int b = static_cast<int>(last + kStackSize);
            for (int i = a; i <= b; ++i)
                if (!getBit(st.initBits, i)) return fail(err, kUninitStack, pc);
            bool aligned = (lo == hi) && (lo % 8 == 0) && in.width == 8 &&
                           (lo + 8 <= 0) && (lo >= -kStackSize);
            bool ptrBytes = false;
            int sa = a / 8, sb = b / 8;
            for (int k = sa; k <= sb; ++k)
                if (st.ptrMask & (static_cast<uint64_t>(1) << k)) ptrBytes = true;
            if (ptrBytes) {
                if (!aligned) return fail(err, kInvalidMem, pc);
                const SlotVal *sl = findSlot(st, (a / 8));
                if (!sl || !isPtrKind(sl->kind)) return fail(err, kInvalidMem, pc);
                out.kind = sl->kind;
                out.lo = sl->lo;
                out.hi = sl->hi;
            } else if (aligned) {
                const SlotVal *sl = findSlot(st, (a / 8));
                if (sl && sl->kind == K_SCALAR) {
                    out = regScalar(sl->s);
                } else {
                    out = regScalar(scalarRangeWidth(in.width));
                }
            } else {
                out = regScalar(scalarRangeWidth(in.width));
            }
        } else if (kind == K_PKT) {
            if (lo < 0 || last >= st.pktRange) return fail(err, kPktOob, pc);
            out = regScalar(scalarRangeWidth(in.width));
        } else {
            return fail(err, kInvalidMem, pc);
        }
        res.next[0] = st;
        res.next[0].r[in.dst] = out;
        emit(res, pc + 1);
        return true;
    }

    bool execStx(size_t pc, const State &st, ExecRes &res, const Insn &in, Verr &err) {
        if (!legalWidth(in.width)) return fail(err, kInvalidMem, pc);
        const char *oob = nullptr;
        uint8_t kind = 0;
        int64_t lo, hi;
        if (!memBase(st, in, in.base, oob, kind, lo, hi, err, pc)) return false;
        const int64_t last = accessLastByte(hi, in.width);
        const RegVal &src = st.r[in.dst];  // STX stores base=in.base, src=in.dst
        if (src.kind == K_UNINIT) return fail(err, kUninitReg, pc);

        if (kind == K_STACK) {
            if (!stackSpanInside(lo, last)) return fail(err, kStackOob, pc);
            State ns = st;
            int a = static_cast<int>(lo + kStackSize);
            int b = static_cast<int>(last + kStackSize);
            bool exactSlot = (lo == hi) && (lo % 8 == 0) && in.width == 8 && lo + 8 <= 0 &&
                             lo >= -kStackSize;
            invalidateSlots(ns, a, b, exactSlot);
            // A store with a *dynamic* offset lands on exactly one address in
            // [lo, last], so only that single-byte case may set definite
            // initialisation bits; otherwise the bytes stay "maybe written"
            // and later reads of them are still rejected as UNINIT_STACK.
            if (lo == hi) {
                for (int i = a; i <= b; ++i) setBit(ns.initBits, i);
            }
            if (exactSlot) {
                int key = a / 8;
                if (isPtrKind(src.kind) && src.kind != K_UNKNOWN) {
                    ns.ptrMask |= (static_cast<uint64_t>(1) << key);
                    SlotVal *sl = ensureSlot(ns, key);
                    if (sl) {
                        sl->kind = src.kind;
                        sl->lo = src.lo;
                        sl->hi = src.hi;
                        sl->s = Scalar{};
                    }
                } else if (src.kind == K_SCALAR) {
                    ns.ptrMask &= ~(static_cast<uint64_t>(1) << key);
                    SlotVal *sl = ensureSlot(ns, key);
                    if (sl) {
                        sl->kind = K_SCALAR;
                        sl->lo = sl->hi = 0;
                        sl->s = src.s;
                    }
                } else {
                    ns.ptrMask |= (static_cast<uint64_t>(1) << key);
                    SlotVal *sl = ensureSlot(ns, key);
                    if (sl) {
                        sl->kind = K_UNKNOWN;
                        sl->lo = -kOffLim;
                        sl->hi = kOffLim;
                        sl->s = Scalar{};
                    }
                }
            } else if (src.kind == K_SCALAR) {
                // Partial write leaves the bytes scalar-tainted.
            } else if (isPtrKind(src.kind)) {
                // A pointer stored at a dynamic offset could land anywhere in
                // [a, b]; mark every touched slot as pointer-tainted so that no
                // later scalar reload of those bytes can launder it.
                int sa = a / 8, sb = b / 8;
                for (int k = sa; k <= sb; ++k)
                    ns.ptrMask |= (static_cast<uint64_t>(1) << k);
            }
            res.next[0] = ns;
            emit(res, pc + 1);
            return true;
        }
        if (kind == K_PKT) {
            if (src.kind != K_SCALAR) return fail(err, kInvalidMem, pc);
            if (lo < 0 || last >= st.pktRange) return fail(err, kPktOob, pc);
            res.next[0] = st;
            emit(res, pc + 1);
            return true;
        }
        return fail(err, kInvalidMem, pc);
    }
};

// ---------------------------------------------------------------------------
// CLI plumbing
// ---------------------------------------------------------------------------

static void printOk(size_t insns, uint64_t visited, uint64_t pruned, int32_t range) {
    std::cout << "{\"ok\":true,\"insns\":" << insns
              << ",\"states_visited\":" << visited
              << ",\"states_pruned\":" << pruned
              << ",\"max_pkt_range\":" << range << "}\n";
}

static bool verifyText(const std::string &text, bool &valid, Verr &err,
                       uint64_t &visited, uint64_t &pruned, int32_t &range,
                       size_t &ninsns) {
    std::istringstream in(text);
    ParseResult pr;
    valid = parseProgram(in, pr);
    if (!valid) return false;
    Graph g;
    g.n = pr.insns.size();
    g.insn = std::move(pr.insns);
    ninsns = g.n;
    // State budget: generous but bounded to keep memory in check.
    Verifier v(g);
    return v.run(err, visited, pruned, range);
}

static int cmdCheck(const char *path) {
    std::ifstream f(path);
    if (!f) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    std::ostringstream ss;
    ss << f.rdbuf();
    std::string text = ss.str();
    bool valid = false;
    Verr err;
    uint64_t visited = 0, pruned = 0;
    int32_t range = 0;
    size_t n = 0;
    bool ok = verifyText(text, valid, err, visited, pruned, range, n);
    if (!valid) {
        std::cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    if (!ok) {
        std::cout << "{\"ok\":false,\"error\":\"" << (err.code ? err.code : "INVALID")
                  << "\",\"pc\":" << err.pc << "}\n";
        return 0;
    }
    printOk(n, visited, pruned, range);
    return 0;
}

// ---------------------------------------------------------------------------
// Benchmark program generation
// ---------------------------------------------------------------------------

namespace benchgen {

struct Builder {
    std::vector<std::string> lines;
    void add(const std::string &s) { lines.push_back(s); }
    size_t size() const { return lines.size(); }
};

// Simple xorshift PRNG so the generator has no <random> dependency.
struct Rng {
    uint64_t s;
    explicit Rng(uint64_t seed) : s(seed ? seed : 0x9e3779b97f4a7c15ull) {}
    uint64_t next() {
        uint64_t x = s;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        s = x;
        return x;
    }
    uint32_t bounded(uint32_t n) { return static_cast<uint32_t>(next() % n); }
};

static std::string i64s(int64_t v) { return std::to_string(v); }

// One guarded packet-load diamond ending in a joint "continue" label.
// Returns the pc of the continue label.
//
//   MOV_REG R3 R1
//   ADD_IMM R3 (off+w)
//   JCC_REG GT R3 R2 skip          ; guard: cursor <= end
//   LDX w R4 R1 off                ; safe load
//   AND_IMM R4 mask
//   ADD_IMM R4 1
//   MOV_REG R5 R4
//   MOV_IMM R0 7
//   JCC_IMM NE R5 0 cont
// skip:
//   MOV_IMM R0 3
// cont:
static size_t emitDiamond(Builder &b, int off, int width, uint64_t mask) {
    b.add("MOV_REG R3 R1");
    b.add("ADD_IMM R3 " + i64s(off + width));
    size_t guardPc = b.size();
    b.add("JCC_REG GT R3 R2 0");
    b.add("LDX " + i64s(width) + " R4 R1 " + i64s(off));
    b.add("AND_IMM R4 " + i64s(static_cast<int64_t>(mask)));
    b.add("ADD_IMM R4 1");
    b.add("MOV_REG R5 R4");
    b.add("MOV_IMM R5 7");
    size_t innerPc = b.size();
    b.add("JCC_IMM NE R5 0 0");
    size_t skipPc = b.size();
    b.add("MOV_IMM R5 3");
    size_t contPc = b.size();
    b.lines[guardPc] = "JCC_REG GT R3 R2 " + i64s(static_cast<int64_t>(skipPc));
    b.lines[innerPc] = "JCC_IMM NE R5 0 " + i64s(static_cast<int64_t>(contPc));
    return contPc;
}

// A diamond that spills a scalar to the stack and reloads it.  Exercises the
// exact 8-byte aligned slot provenance.
//
//   MOV_IMM R8 <val>
//   STX 8 R10 -16 R8
//   LDX 8 R9 R10 -16
//   JCC_IMM EQ R9 <val> cont
//   MOV_IMM R0 1
//   JMP cont2
// cont:
//   MOV_IMM R0 2
// cont2:
static size_t emitSpillDiamond(Builder &b, int64_t val) {
    b.add("MOV_IMM R8 " + i64s(val));
    b.add("STX 8 R10 -16 R8");
    b.add("LDX 8 R9 R10 -16");
    size_t j = b.size();
    b.add("JCC_IMM EQ R9 " + i64s(val) + " 0");
    b.add("MOV_IMM R9 1");
    size_t jmp = b.size();
    b.add("JMP 0");
    size_t cont = b.size();
    b.lines[j] = "JCC_IMM EQ R9 " + i64s(val) + " " + i64s(static_cast<int64_t>(cont));
    b.add("MOV_IMM R9 2");
    size_t done = b.size();
    b.lines[jmp] = "JMP " + i64s(static_cast<int64_t>(done));
    return done;
}

// Nested diamond chain: each level guards on a fresh cursor and performs a
// load.  The nest is formed with two distinct continuation paths so the CFG
// is genuinely diamond-shaped rather than linear.
//
//   MOV_REG R6 R1
//   ADD_IMM R6 (depth*delta)
//   JCC_REG LE R6 R2 L1     ; cursor <= end -> path A
//   MOV_IMM R7 1
//   JMP L2
// L1:
//   MOV_IMM R7 2
// L2:
//   JCC_IMM EQ R7 1 ELSE
//   ... loads ...
//   JMP DONE
// ELSE:
//   ... loads ...
// DONE:
// Combinator diamond: a shared merge point fed by two sub-diamonds.  Branch
// conditions combine a packet-tail comparison with a scalar mask test, giving
// the join points non-trivial incoming states.
//
//   MOV_REG R6 R1
//   ADD_IMM R6 32
//   JCC_REG LE R6 R2 L1     ; cursor <= end -> path A
//   MOV_IMM R7 1
//   JMP L2
// L1:
//   MOV_IMM R7 2
// L2:
//   JCC_IMM EQ R7 1 ELSE
//   ... diamond A ...
//   JMP DONE
// ELSE:
//   ... spill diamond ...
// DONE:
static void emitCombinatorDiamond(Builder &b, uint64_t mask) {
    b.add("MOV_REG R6 R1");
    b.add("ADD_IMM R6 32");
    size_t j1 = b.size();
    b.add("JCC_REG LE R6 R2 0");
    b.add("MOV_IMM R7 1");
    size_t jmpA = b.size();
    b.add("JMP 0");
    size_t l1 = b.size();
    b.lines[j1] = "JCC_REG LE R6 R2 " + i64s(static_cast<int64_t>(l1));
    b.add("MOV_IMM R7 2");
    size_t l2 = b.size();
    b.lines[jmpA] = "JMP " + i64s(static_cast<int64_t>(l2));
    size_t j2 = b.size();
    b.add("JCC_IMM EQ R7 1 0");
    emitDiamond(b, 0, 4, mask);
    size_t jmpB = b.size();
    b.add("JMP 0");
    size_t elseL = b.size();
    b.lines[j2] = "JCC_IMM EQ R7 1 " + i64s(static_cast<int64_t>(elseL));
    emitSpillDiamond(b, 0x1234);
    size_t doneL = b.size();
    b.lines[jmpB] = "JMP " + i64s(static_cast<int64_t>(doneL));
}

static std::string join(const Builder &b, const char *sep) {
    std::string out;
    size_t total = 0;
    for (const auto &l : b.lines) total += l.size() + 1;
    out.reserve(total);
    for (size_t i = 0; i < b.lines.size(); ++i) {
        if (i) out += sep;
        out += b.lines[i];
    }
    return out;
}

// Plant a deep violation of the requested kind into a valid program text.
// Returns false if the kind could not be planted.
enum Violation : int {
    V_LOOP = 0,
    V_BADJUMP,
    V_FALLTHROUGH,
    V_UNINIT_REG,
    V_RO_REG,
    V_UNINIT_STACK,
    V_STACK_OOB,
    V_PKT_OOB,
    V_INVALID_MEM,
    V_INVALID_ARITH,
    V_DIV_ZERO,
    V_SHIFT_OOB,
    V_PTR_LEAK,
    V_UNINIT_EXIT,
    V_COUNT
};

}  // namespace benchgen

namespace benchgen {

// Plant a deep violation of the requested kind into an otherwise valid program
// body.  Insertion happens after the full guard preamble, so the bug lives
// behind every layer of guards.
//
// Return: 0 = nothing planted, 1 = planted (normal epilogue appended by the
// caller), 2 = planted with a plain `EXIT` epilogue, 3 = fallthrough layout.
static int plantViolation(Builder &b, int v, Rng &rng) {
    switch (v) {
        case V_LOOP:
            b.add("MOV_IMM R9 0");
            b.add("JMP " + i64s(static_cast<int64_t>(b.size())));  // self-loop
            return 1;
        case V_BADJUMP:
            b.add("JMP 999999999");
            return 1;
        case V_UNINIT_REG:
            // R4 is only defined on the guarded arm of every diamond, so it is
            // NOT_INIT at every merge point.
            b.add("MOV_IMM R0 1");
            b.add("ADD_REG R0 R4");
            return 1;
        case V_RO_REG:
            b.add("MOV_IMM R10 4");  // frame pointer is read-only
            return 1;
        case V_UNINIT_STACK:
            b.add("LDX 8 R0 R10 -64");  // slot never written
            return 1;
        case V_STACK_OOB:
            b.add("MOV_IMM R0 5");
            b.add("STX 8 R10 -520 R0");  // below frame start
            return 1;
        case V_PKT_OOB:
            // The guard preamble only proves 512 bytes; reading past it is
            // still rejected even though the offset is a plain constant.
            b.add("LDX 8 R0 R1 4090");
            return 1;
        case V_INVALID_MEM:
            b.add("MOV_IMM R8 100");
            b.add("LDX 4 R0 R8 0");  // scalar used as a memory base
            return 1;
        case V_INVALID_ARITH:
            b.add("MOV_REG R9 R1");
            b.add("ADD_REG R9 R10");  // packet pointer + stack pointer
            return 1;
        case V_DIV_ZERO:
            // Divisor is a masked packet field: interval analysis proves it can
            // be exactly 0, a naive scanner sees only an AND.
            b.add("LDX 4 R8 R1 0");
            b.add("AND_IMM R8 0");
            b.add("MOV_IMM R0 7");
            b.add("DIV_REG R0 R8");
            return 1;
        case V_SHIFT_OOB:
            b.add("LDX 4 R8 R1 0");
            b.add("AND_IMM R8 0x7f");  // [0,127]: can exceed 63
            b.add("MOV_IMM R0 1");
            b.add("LSH_REG R0 R8");
            return 1;
        case V_PTR_LEAK:
            b.add("MOV_IMM R0 1");
            b.add("MOV_REG R0 R1");  // return a packet pointer
            return 2;
        case V_UNINIT_EXIT: {
            // Only one arm of the diamond defines R0; the merge carries an
            // uninitialised R0 into the terminating EXIT.  The caller omits
            // the usual prologue R0 definition for this program.
            b.add("LDX 4 R7 R1 0");
            size_t j = b.size();
            b.add("JCC_IMM EQ R7 0x1234 0");
            b.add("MOV_IMM R0 1");
            size_t overPc = b.size();
            b.add("JMP 0");
            size_t elsePc = b.size();
            b.lines[j] = "JCC_IMM EQ R7 0x1234 " + i64s(static_cast<int64_t>(elsePc));
            b.add("MOV_REG R9 R10");
            size_t mergePc = b.size();
            b.lines[overPc] = "JMP " + i64s(static_cast<int64_t>(mergePc));
            return 2;
        }
        case V_FALLTHROUGH:
            return 3;
        default:
            (void)rng;
            return 0;
    }
}

static const char *expectedError(int v) {
    switch (v) {
        case V_LOOP: return "LOOP_DETECTED";
        case V_BADJUMP: return "BAD_JUMP";
        case V_FALLTHROUGH: return "FALLTHROUGH";
        case V_UNINIT_REG: return "UNINIT_REG";
        case V_RO_REG: return "RO_REG";
        case V_UNINIT_STACK: return "UNINIT_STACK";
        case V_STACK_OOB: return "STACK_OOB";
        case V_PKT_OOB: return "PKT_OOB";
        case V_INVALID_MEM: return "INVALID_MEM_ACCESS";
        case V_INVALID_ARITH: return "INVALID_PTR_ARITH";
        case V_DIV_ZERO: return "DIV_ZERO";
        case V_SHIFT_OOB: return "SHIFT_OOB";
        case V_PTR_LEAK: return "PTR_LEAK";
        case V_UNINIT_EXIT: return "UNINIT_EXIT";
        default: return nullptr;
    }
}

struct Program {
    std::string text;
    bool expectValid = true;
    int violation = -1;
    size_t insns = 0;
};

// Builds a large diamond-heavy program.  A 40-deep guard preamble narrows
// pkt_range to 512 so that every subsequent guarded load is provably safe.
// When no violation is requested the program is valid and must be accepted.
static Program buildProgram(uint64_t seed, int violation, size_t minInsns) {
    Builder b;
    Rng rng(seed);
    if (violation != V_UNINIT_EXIT) b.add("MOV_IMM R0 0");

    const size_t guardLayers = 40;
    std::vector<size_t> guardPcs;
    guardPcs.reserve(guardLayers);
    for (size_t i = 0; i < guardLayers; ++i) {
        int k = static_cast<int>((i + 1) * 8);
        if (k > 512) k = 512;
        b.add("MOV_REG R6 R1");
        b.add("ADD_IMM R6 " + i64s(k));
        guardPcs.push_back(b.size());
        b.add("JCC_REG GT R6 R2 0");
    }

    // Fill with diamonds until the instruction budget is met.
    while (b.size() < minInsns) {
        uint64_t mask = 1 + rng.bounded(255);
        switch (rng.bounded(3)) {
            case 0: {
                int width = 1 << rng.bounded(3);
                int off = static_cast<int>(rng.bounded(static_cast<uint32_t>(512 - width + 1)));
                emitDiamond(b, off, width, mask);
                break;
            }
            case 1:
                emitSpillDiamond(b, 0x100 + static_cast<int64_t>(rng.bounded(1000)));
                break;
            default:
                emitCombinatorDiamond(b, mask);
                break;
        }
    }

    int planted = 0;
    if (violation >= 0 && violation != V_FALLTHROUGH) {
        // Place the violation on a branch gated by a packet byte, behind the
        // full guard preamble and all preceding diamonds, so shallow scanners
        // that only inspect the prologue cannot see it.
        b.add("LDX 4 R7 R1 0");  // packet-derived discriminator
        size_t condPc = b.size();
        b.add("JCC_IMM EQ R7 0x5a 0");
        planted = plantViolation(b, violation, rng);
        size_t armEnd = b.size();
        b.add("JMP 0");
        size_t okPc = b.size();
        b.lines[condPc] = "JCC_IMM EQ R7 0x5a " + i64s(static_cast<int64_t>(okPc));
        b.add("MOV_REG R9 R7");  // benign arm
        size_t mergePc = b.size();
        b.lines[armEnd] = "JMP " + i64s(static_cast<int64_t>(mergePc));
    } else if (violation == V_FALLTHROUGH) {
        planted = 3;
    }

    size_t failPc;
    if (planted == 3) {
        // FALLTHROUGH: the final instruction of the program is not a terminator.
        size_t jmp = b.size();
        b.add("JMP 0");
        failPc = b.size();
        b.add("MOV_IMM R0 0");
        b.add("EXIT");
        size_t lastPc = b.size();
        b.lines[jmp] = "JMP " + i64s(static_cast<int64_t>(lastPc));
        b.add("MOV_IMM R0 9");  // falls off the end
    } else {
        // Epilogue: normal valid programs return 9, guard failures return 0.
        if (planted == 2) {
            b.add("EXIT");  // R0 may be uninitialised here by design
        } else {
            b.add("MOV_IMM R0 9");
            b.add("EXIT");
        }
        failPc = b.size();
        b.add("MOV_IMM R0 0");
        b.add("EXIT");
    }
    for (size_t at : guardPcs)
        b.lines[at] = "JCC_REG GT R6 R2 " + i64s(static_cast<int64_t>(failPc));

    Program p;
    p.text = join(b, "\n") + "\n";
    p.insns = b.size();
    p.expectValid = (violation < 0);
    p.violation = violation;
    return p;
}

}  // namespace benchgen

// Runs the 40-program benchmark: 25 valid, 15 malicious (one per violation
// class except V_COUNT).  Returns process exit code.
static int cmdBench() {
    using Clock = std::chrono::steady_clock;
    const bool debugBench = std::getenv("EBPFVER_DEBUG") != nullptr;
    auto t0 = Clock::now();

    const int kPrograms = 40;
    const int kValid = 25;
    const size_t kMinInsnsPerProgram = 1600;

    std::vector<benchgen::Program> progs;
    progs.reserve(kPrograms);

    for (int i = 0; i < kValid; ++i) {
        uint64_t seed = 0x9e3779b97f4a7c15ull * static_cast<uint64_t>(i + 1);
        progs.push_back(benchgen::buildProgram(seed, -1, kMinInsnsPerProgram));
        if (progs.back().insns < kMinInsnsPerProgram) return 1;
    }
    for (int i = 0; i < kPrograms - kValid; ++i) {
        int v = i % static_cast<int>(benchgen::V_COUNT);
        uint64_t seed = 0xd1b54a32d192ed03ull * static_cast<uint64_t>(i + 7);
        progs.push_back(benchgen::buildProgram(seed, v, kMinInsnsPerProgram));
        if (progs.back().insns < kMinInsnsPerProgram) return 1;
    }

    size_t totalInsns = 0;
    int accepted = 0;
    int rejected = 0;
    int mismatches = 0;
    int idx = 0;
    for (auto &p : progs) {
        totalInsns += p.insns;
        bool valid = false;
        Verr err;
        uint64_t visited = 0, pruned = 0;
        int32_t range = 0;
        size_t n = 0;
        bool ok = verifyText(p.text, valid, err, visited, pruned, range, n);
        bool correct = valid && ok == p.expectValid;
        if (correct && !p.expectValid) {
            const char *want = benchgen::expectedError(p.violation);
            correct = (want != nullptr) && err.code != nullptr && std::strcmp(want, err.code) == 0;
        }
        if (!correct) ++mismatches;
        if (debugBench) {
            std::cerr << "prog " << idx << " viol=" << p.violation
                      << " expectValid=" << (p.expectValid ? 1 : 0) << " ok=" << ok
                      << " valid=" << valid
                      << " err=" << (err.code ? err.code : "-") << " pc=" << err.pc
                      << " n=" << n << " visited=" << visited
                      << (correct ? "" : " MISMATCH") << "\n";
        }
        ++idx;
        if (!valid) {
            // Generated programs must always parse.
            std::cout << "{\"ok\":false,\"programs\":" << kPrograms
                      << ",\"accepted\":" << accepted << ",\"rejected\":" << rejected
                      << ",\"seconds\":0.0}\n";
            return 1;
        }
        if (ok) ++accepted; else ++rejected;
    }
    auto t1 = Clock::now();
    double secs = std::chrono::duration<double>(t1 - t0).count();

    bool success = (totalInsns >= 60000) && (accepted == kValid) &&
                   (rejected == kPrograms - kValid) && (mismatches == 0);
    std::cout << "{\"ok\":" << (success ? "true" : "false")
              << ",\"programs\":" << kPrograms
              << ",\"accepted\":" << accepted
              << ",\"rejected\":" << rejected
              << ",\"seconds\":" << secs << "}\n";
    return success ? 0 : 1;
}

}  // namespace

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "check") {
        if (argc != 3) return 2;
        return cmdCheck(argv[2]);
    }
    if (cmd == "bench") {
        if (argc != 2) return 2;
        return cmdBench();
    }
    return 2;
}

