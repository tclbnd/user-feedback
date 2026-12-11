// wasminterp — zero-dependency deterministic WebAssembly 1.0 subset
// binary decoder, stack-polymorphic static validator and fuel-metered
// sandbox interpreter. C++17, no third-party dependencies.

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cerrno>
#include <cstring>
#include <chrono>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <vector>
#include <stdexcept>
#include <limits>

using namespace std;

// ---------------------------------------------------------------------------
// Errors and JSON helpers
// ---------------------------------------------------------------------------

struct LoadError : runtime_error {
    explicit LoadError(const string& m) : runtime_error(m) {}
};

struct TrapEx {
    const char* code;
};

static string jsonEscape(const string& s) {
    string o;
    o.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"':  o += "\\\""; break;
            case '\\': o += "\\\\"; break;
            case '\n': o += "\\n";  break;
            case '\r': o += "\\r";  break;
            case '\t': o += "\\t";  break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    snprintf(buf, sizeof(buf), "\\u%04x", c);
                    o += buf;
                } else {
                    o.push_back(static_cast<char>(c));
                }
        }
    }
    return o;
}

static string hex2(uint8_t x) {
    static const char d[] = "0123456789abcdef";
    string s = "0x";
    s.push_back(d[x >> 4]);
    s.push_back(d[x & 15]);
    return s;
}

// ---------------------------------------------------------------------------
// Strict LEB128 reader (truncation / overflow / illegal encoding rejected)
// ---------------------------------------------------------------------------

struct Reader {
    const uint8_t* b;
    size_t n;
    size_t p = 0;

    Reader(const uint8_t* data, size_t len) : b(data), n(len) {}
    explicit Reader(const vector<uint8_t>& v) : b(v.data()), n(v.size()) {}

    bool eof() const { return p >= n; }
    size_t remaining() const { return n - p; }

    uint8_t u8() {
        if (p >= n) throw LoadError("truncated: unexpected end of bytes");
        return b[p++];
    }

    vector<uint8_t> take(size_t k) {
        if (k > remaining()) throw LoadError("truncated: cannot read declared bytes");
        vector<uint8_t> out(b + p, b + p + k);
        p += k;
        return out;
    }

    uint32_t u32leb() {
        uint64_t r = 0;
        unsigned sh = 0;
        for (int i = 0; i < 5; ++i) {
            uint8_t x = u8();
            if (i == 4 && (x & 0x70u))
                throw LoadError("illegal u32 LEB128: value overflow");
            r |= static_cast<uint64_t>(x & 0x7fu) << sh;
            if (!(x & 0x80u)) return static_cast<uint32_t>(r);
            sh += 7;
        }
        throw LoadError("truncated u32 LEB128");
    }

    int32_t s32leb() {
        uint64_t r = 0;
        unsigned sh = 0;
        for (int i = 0; i < 5; ++i) {
            uint8_t x = u8();
            r |= static_cast<uint64_t>(x & 0x7fu) << sh;
            if (!(x & 0x80u)) {
                uint8_t pay = x & 0x7fu;
                if (i == 4) {
                    // The 5th payload contributes value bits 28..34; only bits
                    // 28..31 belong to s32, so payload bits 4..6 must be a
                    // consistent sign extension of payload bit 3 (value bit 31).
                    uint8_t sign3 = static_cast<uint8_t>((pay >> 3) & 1u);
                    if ((pay & 0x70u) != (sign3 ? 0x70u : 0x00u))
                        throw LoadError("illegal s32 LEB128: sign overflow");
                } else if (pay & 0x40u) {
                    // Short form: the terminating payload's sign bit sits at
                    // value position sh+6; extend from sh+7 up to bit 31.
                    r |= (~uint64_t(0)) << (sh + 7);
                }
                int32_t v;
                memcpy(&v, &r, sizeof(v));
                return v;
            }
            sh += 7;
        }
        throw LoadError("truncated s32 LEB128");
    }

    int64_t s64leb() {
        uint64_t r = 0;
        unsigned sh = 0;
        for (int i = 0; i < 10; ++i) {
            uint8_t x = u8();
            r |= static_cast<uint64_t>(x & 0x7fu) << sh;
            if (!(x & 0x80u)) {
                uint8_t pay = x & 0x7fu;
                if (i == 9) {
                    // 10th payload: bit 0 is value bit 63; payload bits 1..6
                    // must sign-extend it.
                    uint8_t want = (pay & 0x01u) ? 0x7eu : 0x00u;
                    if ((pay & 0x7eu) != want)
                        throw LoadError("illegal s64 LEB128: sign overflow");
                } else if (pay & 0x40u) {
                    r |= (~uint64_t(0)) << (sh + 7);
                }
                int64_t v;
                memcpy(&v, &r, sizeof(v));
                return v;
            }
            sh += 7;
        }
        throw LoadError("truncated s64 LEB128");
    }
};

// LEB128 writers used by the built-in benchmark module builder.
static void wU32(vector<uint8_t>& out, uint32_t v) {
    while (true) {
        uint8_t b = static_cast<uint8_t>(v & 0x7fu);
        v >>= 7;
        if (v) out.push_back(static_cast<uint8_t>(b | 0x80u));
        else { out.push_back(b); return; }
    }
}

static void wS32(vector<uint8_t>& out, int32_t v) {
    int64_t x = v;
    for (;;) {
        uint8_t b = static_cast<uint8_t>(static_cast<uint64_t>(x) & 0x7fu);
        x >>= 7;
        if ((x == 0 && !(b & 0x40u)) || (x == -1 && (b & 0x40u))) {
            out.push_back(b);
            return;
        }
        out.push_back(static_cast<uint8_t>(b | 0x80u));
    }
}

static void wS64(vector<uint8_t>& out, int64_t v) {
    int64_t x = v;
    for (;;) {
        uint8_t b = static_cast<uint8_t>(static_cast<uint64_t>(x) & 0x7fu);
        x >>= 7;
        if ((x == 0 && !(b & 0x40u)) || (x == -1 && (b & 0x40u))) {
            out.push_back(b);
            return;
        }
        out.push_back(static_cast<uint8_t>(b | 0x80u));
    }
}

static bool validUtf8(const uint8_t* p, size_t n) {
    size_t i = 0;
    while (i < n) {
        unsigned c = p[i];
        size_t len;
        uint32_t cp;
        if (c < 0x80) { ++i; continue; }
        if ((c & 0xE0) == 0xC0) { len = 2; cp = c & 0x1F; }
        else if ((c & 0xF0) == 0xE0) { len = 3; cp = c & 0x0F; }
        else if ((c & 0xF8) == 0xF0) { len = 4; cp = c & 0x07; }
        else return false;
        if (i + len > n) return false;
        for (size_t k = 1; k < len; ++k)
            if ((p[i + k] & 0xC0) != 0x80) return false;
        if (len == 2 && cp < 0x20) return false;
        if (len == 3 && cp < 0x200) return false;
        if (len == 4 && cp < 0x10000) return false;
        if (cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF)) return false;
        i += len;
    }
    return true;
}

// ---------------------------------------------------------------------------
// Module model
// ---------------------------------------------------------------------------

enum ValType : uint8_t { VT_I32 = 0x7f, VT_I64 = 0x7e };

struct FuncType {
    vector<uint8_t> params;
    vector<uint8_t> results;
};

struct Limits {
    uint8_t flags = 0;
    uint32_t minPages = 0;
    uint32_t maxPages = 0;
};

struct MemoryDesc { Limits lim; };

struct ExportDesc {
    string name;
    uint8_t kind = 0; // 0 func, 2 memory
    uint32_t index = 0;
};

struct DataSeg {
    uint32_t memIndex = 0;
    int64_t offset = 0;
    vector<uint8_t> data;
};

struct Instr {
    uint8_t op = 0;
    uint8_t bt = 0x40;       // block type raw byte
    int64_t imm = 0;         // i32/i64 constant
    uint32_t idx = 0;        // local / call / branch depth / memory index
    uint32_t align = 0;
    uint32_t offset = 0;
    vector<uint32_t> targets; // br_table targets (default stored in idx)
    uint32_t pos = 0;         // byte offset inside body (diagnostics)
};

struct Func {
    uint32_t typeIdx = 0;
    vector<uint8_t> localTypes; // params followed by declared locals
    vector<Instr> code;
    vector<int32_t> match;   // matching opener/closer index; -2 = function end
    vector<int32_t> elseAt; // else instruction index for an IF, else -1
};

struct Module {
    vector<FuncType> types;
    vector<uint32_t> funcType;
    vector<MemoryDesc> memories;
    vector<ExportDesc> exports;
    vector<Func> funcs;
    vector<DataSeg> data;
};

// ---------------------------------------------------------------------------
// Binary module parser
// ---------------------------------------------------------------------------

static bool isPlainOp(uint8_t op) {
    if (op == 0x00 || op == 0x01 || op == 0x05 || op == 0x0B ||
        op == 0x0F || op == 0x1A || op == 0x1B)
        return true;
    if (op >= 0x45 && op <= 0x5A) return true; // i32/i64 comparisons
    if (op >= 0x6A && op <= 0x78) return true; // i32 arithmetic/bit (incl rot)
    if (op >= 0x7C && op <= 0x8A) return true; // i64 arithmetic/bit (incl rot)
    if (op == 0xA7 || op == 0xAC || op == 0xAD) return true; // conversions
    return false;
}

static void decodeBody(Reader& br, Func& fn) {
    while (!br.eof()) {
        uint32_t pos = static_cast<uint32_t>(br.p);
        uint8_t op = br.u8();
        Instr in;
        in.op = op;
        in.pos = pos;
        switch (op) {
            case 0x02: case 0x03: case 0x04: {
                uint8_t bt = br.u8();
                if (bt != 0x40 && bt != VT_I32 && bt != VT_I64)
                    throw LoadError("unsupported block type " + hex2(bt));
                in.bt = bt;
                break;
            }
            case 0x0C: case 0x0D:
                in.idx = br.u32leb();
                break;
            case 0x0E: {
                uint32_t cn = br.u32leb();
                for (uint32_t k = 0; k < cn; ++k) in.targets.push_back(br.u32leb());
                in.idx = br.u32leb(); // default label depth
                break;
            }
            case 0x10:
            case 0x20: case 0x21: case 0x22:
                in.idx = br.u32leb();
                break;
            case 0x28: case 0x29: case 0x2C: case 0x2D:
            case 0x36: case 0x37: case 0x3A:
                in.align = br.u32leb();
                in.offset = br.u32leb();
                break;
            case 0x3F: case 0x40: {
                uint32_t mi = br.u32leb();
                if (mi != 0) throw LoadError("unsupported non-zero memory index");
                in.idx = mi;
                break;
            }
            case 0x41:
                in.imm = br.s32leb();
                break;
            case 0x42:
                in.imm = br.s64leb();
                break;
            default:
                if (isPlainOp(op)) break;
                throw LoadError("unknown or unsupported opcode " + hex2(op) +
                                " at body offset " + to_string(pos));
        }
        fn.code.push_back(std::move(in));
    }
    if (fn.code.empty() || fn.code.back().op != 0x0B)
        throw LoadError("function body is missing its final end");

    // Precompute structured matching (also rejects illegal else / unclosed).
    vector<int> stk;
    fn.match.assign(fn.code.size(), -1);
    fn.elseAt.assign(fn.code.size(), -1);
    for (size_t i = 0; i < fn.code.size(); ++i) {
        uint8_t o = fn.code[i].op;
        if (o == 0x02 || o == 0x03 || o == 0x04) {
            stk.push_back(static_cast<int>(i));
        } else if (o == 0x05) {
            if (stk.empty() || fn.code[stk.back()].op != 0x04)
                throw LoadError("illegal else without matching if");
            if (fn.elseAt[stk.back()] != -1)
                throw LoadError("duplicate else in if");
            fn.elseAt[stk.back()] = static_cast<int>(i);
        } else if (o == 0x0B) {
            if (stk.empty()) {
                fn.match[i] = -2; // function-level end
            } else {
                int j = stk.back();
                stk.pop_back();
                fn.match[i] = j;
                fn.match[j] = static_cast<int>(i);
            }
        }
    }
    if (!stk.empty()) throw LoadError("unclosed block/loop/if structure");
}

static Module parseModule(const vector<uint8_t>& raw) {
    if (raw.size() < 8) throw LoadError("truncated module header");
    static const uint8_t MAGIC[4] = {0x00, 'a', 's', 'm'};
    if (memcmp(raw.data(), MAGIC, 4) != 0)
        throw LoadError("bad magic number (not a wasm module)");
    if (raw[4] != 1 || raw[5] != 0 || raw[6] != 0 || raw[7] != 0)
        throw LoadError("unsupported wasm version (expected 1)");

    Module m;
    Reader r(raw.data(), raw.size());
    r.p = 8;
    bool seen[13] = {false};

    while (!r.eof()) {
        uint8_t sid = r.u8();
        uint32_t slen = r.u32leb();
        if (static_cast<uint64_t>(r.p) + slen > r.n)
            throw LoadError("section " + to_string(sid) + " length exceeds file");
        size_t secPos = r.p;
        Reader sr(raw.data() + secPos, slen);

        switch (sid) {
            case 0: // custom section: opaque, skip
                break;

            case 1: { // Type
                uint32_t n = sr.u32leb();
                for (uint32_t i = 0; i < n; ++i) {
                    uint8_t form = sr.u8();
                    if (form != 0x60)
                        throw LoadError("invalid function type form " + hex2(form));
                    FuncType ft;
                    uint32_t np = sr.u32leb();
                    for (uint32_t k = 0; k < np; ++k) {
                        uint8_t t = sr.u8();
                        if (t != VT_I32 && t != VT_I64)
                            throw LoadError("unsupported parameter value type " + hex2(t));
                        ft.params.push_back(t);
                    }
                    uint32_t nr = sr.u32leb();
                    for (uint32_t k = 0; k < nr; ++k) {
                        uint8_t t = sr.u8();
                        if (t != VT_I32 && t != VT_I64)
                            throw LoadError("unsupported result value type " + hex2(t));
                        ft.results.push_back(t);
                    }
                    m.types.push_back(std::move(ft));
                }
                break;
            }

            case 3: { // Function
                uint32_t n = sr.u32leb();
                for (uint32_t i = 0; i < n; ++i) {
                    uint32_t ti = sr.u32leb();
                    if (ti >= m.types.size())
                        throw LoadError("function references undefined type index " + to_string(ti));
                    m.funcType.push_back(ti);
                }
                break;
            }

            case 5: { // Memory
                uint32_t n = sr.u32leb();
                if (n > 1) throw LoadError("multiple memories are unsupported");
                for (uint32_t i = 0; i < n; ++i) {
                    MemoryDesc md;
                    md.lim.flags = sr.u8();
                    if (md.lim.flags & ~0x01u)
                        throw LoadError("unsupported memory limits flags " +
                                        to_string(md.lim.flags));
                    md.lim.minPages = sr.u32leb();
                    if (md.lim.flags & 0x01u) {
                        md.lim.maxPages = sr.u32leb();
                        if (md.lim.minPages > md.lim.maxPages)
                            throw LoadError("memory min pages exceeds max pages");
                    }
                    if (md.lim.minPages > 65536u)
                        throw LoadError("memory min pages exceeds wasm limit");
                    m.memories.push_back(md);
                }
                break;
            }

            case 7: { // Export
                uint32_t n = sr.u32leb();
                for (uint32_t i = 0; i < n; ++i) {
                    uint32_t nl = sr.u32leb();
                    vector<uint8_t> nm = sr.take(nl);
                    if (!validUtf8(nm.data(), nm.size()))
                        throw LoadError("export name is not valid UTF-8");
                    uint8_t kind = sr.u8();
                    uint32_t idx = sr.u32leb();
                    if (kind == 0x00) {
                        if (idx >= m.funcType.size())
                            throw LoadError("export references undefined function " + to_string(idx));
                    } else if (kind == 0x02) {
                        if (idx >= m.memories.size())
                            throw LoadError("export references undefined memory " + to_string(idx));
                    } else {
                        throw LoadError("unsupported export kind " + to_string(kind));
                    }
                    ExportDesc ex;
                    ex.name.assign(reinterpret_cast<const char*>(nm.data()), nm.size());
                    ex.kind = kind;
                    ex.index = idx;
                    m.exports.push_back(std::move(ex));
                }
                break;
            }

            case 10: { // Code
                uint32_t n = sr.u32leb();
                if (n != m.funcType.size())
                    throw LoadError("code entry count does not match function section");
                for (uint32_t i = 0; i < n; ++i) {
                    uint32_t blen = sr.u32leb();
                    if (blen > sr.remaining())
                        throw LoadError("function body length exceeds code section");
                    Reader br(sr.b + sr.p, blen);
                    Func fn;
                    fn.typeIdx = m.funcType[i];
                    fn.localTypes = m.types[fn.typeIdx].params;
                    uint32_t ndecl = br.u32leb();
                    for (uint32_t d = 0; d < ndecl; ++d) {
                        uint32_t cnt = br.u32leb();
                        uint8_t t = br.u8();
                        if (t != VT_I32 && t != VT_I64)
                            throw LoadError("unsupported local type " + hex2(t));
                        if (static_cast<uint64_t>(fn.localTypes.size()) + cnt > 1000000u)
                            throw LoadError("too many locals in function");
                        fn.localTypes.insert(fn.localTypes.end(), cnt, t);
                    }
                    decodeBody(br, fn);
                    if (br.p != br.n)
                        throw LoadError("trailing bytes in function body");
                    sr.p += blen;
                    m.funcs.push_back(std::move(fn));
                }
                break;
            }

            case 11: { // Data
                uint32_t n = sr.u32leb();
                for (uint32_t i = 0; i < n; ++i) {
                    uint32_t flags = sr.u32leb();
                    uint32_t memIdx = 0;
                    if (flags == 2) memIdx = sr.u32leb();
                    if (flags != 0 && flags != 2)
                        throw LoadError("unsupported (passive) data segment");
                    uint8_t cop = sr.u8();
                    if (cop != 0x41) throw LoadError("data offset must be i32.const");
                    int64_t off = sr.s32leb();
                    if (sr.u8() != 0x0B) throw LoadError("malformed data offset expression");
                    uint32_t dl = sr.u32leb();
                    vector<uint8_t> d = sr.take(dl);
                    DataSeg seg;
                    seg.memIndex = memIdx;
                    seg.offset = off;
                    seg.data = std::move(d);
                    m.data.push_back(std::move(seg));
                }
                break;
            }

            default:
                throw LoadError("unsupported section id " + to_string(sid));
        }

        if (sid != 0 && sr.p != sr.n)
            throw LoadError("trailing bytes inside section " + to_string(sid));
        if (sid <= 12 && seen[sid])
            throw LoadError("duplicate section id " + to_string(sid));
        if (sid <= 12) seen[sid] = true;
        r.p = secPos + slen;
    }

    if (m.funcs.size() != m.funcType.size())
        throw LoadError("missing code section entries");
    return m;
}

// ---------------------------------------------------------------------------
// Static validator: structured control + polymorphic operand stack typing
// ---------------------------------------------------------------------------

struct VError : runtime_error {
    explicit VError(const string& m) : runtime_error(m) {}
};

static string typeName(uint8_t t) {
    if (t == VT_I32) return "i32";
    if (t == VT_I64) return "i64";
    return "polymorphic";
}

static vector<uint8_t> blockResults(uint8_t bt) {
    if (bt == 0x40) return {};
    return vector<uint8_t>{bt};
}

static void validateFunc(const Module& m, const Func& f) {
    const FuncType& ft = m.types[f.typeIdx];
    const uint8_t POLY = 0x00; // polymorphic slot marker (never a real valtype)
    const uint8_t K_FUNC = 0x46, K_IF = 0x04;

    struct VC {
        uint8_t kind;
        size_t base;
        vector<uint8_t> res;
        vector<uint8_t> label;
        bool unreach = false;
        bool elseSeen = false;
    };

    vector<uint8_t> ts;
    vector<VC> cs;
    cs.push_back(VC{K_FUNC, 0, ft.results, ft.results, false, false});
    bool closed = false;
    bool dead = false;
    bool hasMemory = !m.memories.empty();

    auto popRaw = [&]() -> uint8_t {
        VC& c = cs.back();
        if (ts.size() > c.base) {
            uint8_t t = ts.back();
            ts.pop_back();
            return t;
        }
        if (c.unreach || dead) return POLY;
        throw VError("operand stack underflow");
    };
    auto need = [&](uint8_t t) {
        uint8_t g = popRaw();
        if (g != POLY && g != t)
            throw VError(string("stack type mismatch: expected ") + typeName(t) +
                         " but found " + typeName(g));
    };
    auto pushT = [&](uint8_t t) { ts.push_back(t); };
    auto checkEnd = [&](VC& c) {
        for (int k = static_cast<int>(c.res.size()) - 1; k >= 0; --k)
            need(c.res[static_cast<size_t>(k)]);
        if (ts.size() > c.base) {
            if (c.unreach || dead) ts.resize(c.base);
            else throw VError("unexpected extra stack values at block end");
        }
    };
    auto targetFrame = [&](uint32_t depth) -> VC& {
        if (depth >= cs.size()) throw VError("branch depth out of range");
        VC& c = cs[cs.size() - 1 - depth];
        if (c.kind == K_FUNC) throw VError("branch targets the function frame");
        return c;
    };
    auto checkLabelPeek = [&](const vector<uint8_t>& label) {
        vector<uint8_t> got;
        for (int k = static_cast<int>(label.size()) - 1; k >= 0; --k)
            got.push_back(popRaw()); // top-first
        for (size_t j = 0; j < got.size(); ++j) {
            uint8_t expected = label[label.size() - 1 - j];
            if (got[j] != POLY && got[j] != expected)
                throw VError("branch label type mismatch");
        }
        for (auto it = got.rbegin(); it != got.rend(); ++it) ts.push_back(*it);
    };
    auto bin32 = [&]() { need(VT_I32); need(VT_I32); pushT(VT_I32); };
    auto bin64 = [&]() { need(VT_I64); need(VT_I64); pushT(VT_I64); };

    for (size_t i = 0; i < f.code.size(); ++i) {
        const Instr& in = f.code[i];
        uint8_t op = in.op;
        switch (op) {
            case 0x00: // unreachable: enter polymorphic state at current frame
                cs.back().unreach = true;
                ts.resize(cs.back().base);
                break;

            case 0x01: // nop
                break;

            case 0x02: case 0x03: { // block / loop
                vector<uint8_t> res = blockResults(in.bt);
                VC c;
                c.kind = op;
                c.base = ts.size();
                c.res = res;
                // In the documented MVP subset a loop's back-edge parameters
                // are empty; its result signature is used at the normal end.
                c.label = (op == 0x03) ? vector<uint8_t>() : res;
                cs.push_back(std::move(c));
                break;
            }

            case 0x04: { // if (condition i32 consumed)
                need(VT_I32);
                vector<uint8_t> res = blockResults(in.bt);
                VC c;
                c.kind = K_IF;
                c.base = ts.size();
                c.res = res;
                c.label = res;
                cs.push_back(std::move(c));
                break;
            }

            case 0x05: { // else
                VC& c = cs.back();
                if (c.kind != K_IF) throw VError("else without matching if");
                if (c.elseSeen) throw VError("duplicate else");
                checkEnd(c);
                ts.resize(c.base);
                c.elseSeen = true;
                c.unreach = false;
                break;
            }

            case 0x0B: { // end
                VC c = cs.back();
                checkEnd(c);
                cs.pop_back();
                if (c.kind == K_FUNC) {
                    if (i + 1 != f.code.size())
                        throw VError("instructions present after function end");
                    closed = true;
                } else {
                    for (uint8_t t : c.res) ts.push_back(t);
                }
                break;
            }

            case 0x0C: { // br
                VC& t = targetFrame(in.idx);
                for (int k = static_cast<int>(t.label.size()) - 1; k >= 0; --k)
                    need(t.label[static_cast<size_t>(k)]);
                cs.back().unreach = true;
                ts.resize(cs.back().base);
                break;
            }

            case 0x0D: { // br_if
                need(VT_I32);
                VC& t = targetFrame(in.idx);
                checkLabelPeek(t.label);
                break;
            }

            case 0x0E: { // br_table
                need(VT_I32);
                vector<uint32_t> ds = in.targets;
                ds.push_back(in.idx);
                if (ds.empty()) throw VError("br_table with no targets");
                VC& t0 = targetFrame(ds[0]);
                for (uint32_t d : ds) {
                    VC& t = targetFrame(d);
                    if (t.label != t0.label)
                        throw VError("br_table targets must share label types");
                }
                for (int k = static_cast<int>(t0.label.size()) - 1; k >= 0; --k)
                    need(t0.label[static_cast<size_t>(k)]);
                cs.back().unreach = true;
                ts.resize(cs.back().base);
                break;
            }

            case 0x0F: { // return
                for (int k = static_cast<int>(ft.results.size()) - 1; k >= 0; --k)
                    need(ft.results[static_cast<size_t>(k)]);
                dead = true;
                for (VC& c : cs) c.unreach = true;
                ts.clear();
                break;
            }

            case 0x10: { // call
                if (in.idx >= m.funcs.size())
                    throw VError("call to undefined function " + to_string(in.idx));
                const FuncType& ct = m.types[m.funcs[in.idx].typeIdx];
                for (int k = static_cast<int>(ct.params.size()) - 1; k >= 0; --k)
                    need(ct.params[static_cast<size_t>(k)]);
                for (uint8_t t : ct.results) pushT(t);
                break;
            }

            case 0x1A: // drop
                popRaw();
                break;

            case 0x1B: { // select: [v1:t v2:t cond:i32] -> t
                need(VT_I32);
                uint8_t b = popRaw();
                uint8_t a = popRaw();
                uint8_t r;
                if (a == POLY) r = b;
                else if (b == POLY) r = a;
                else if (a != b) throw VError("select operand type mismatch");
                else r = a;
                pushT(r);
                break;
            }

            case 0x20: // local.get
                if (in.idx >= f.localTypes.size())
                    throw VError("local.get index out of range " + to_string(in.idx));
                pushT(f.localTypes[in.idx]);
                break;
            case 0x21: // local.set
                if (in.idx >= f.localTypes.size())
                    throw VError("local.set index out of range " + to_string(in.idx));
                need(f.localTypes[in.idx]);
                break;
            case 0x22: // local.tee
                if (in.idx >= f.localTypes.size())
                    throw VError("local.tee index out of range " + to_string(in.idx));
                need(f.localTypes[in.idx]);
                pushT(f.localTypes[in.idx]);
                break;

            case 0x28: case 0x29: case 0x2C: case 0x2D: // loads
                if (!hasMemory) throw VError("memory instruction in module without memory");
                need(VT_I32); // effective address
                if (op == 0x29) pushT(VT_I64);
                else pushT(VT_I32); // i32.load / load8_s / load8_u
                break;

            case 0x36: case 0x3A: // i32.store / i32.store8: [addr:i32, val:i32]
                if (!hasMemory) throw VError("memory instruction in module without memory");
                need(VT_I32); // value (top)
                need(VT_I32); // address
                break;
            case 0x37: // i64.store: [addr:i32, val:i64]
                if (!hasMemory) throw VError("memory instruction in module without memory");
                need(VT_I64);
                need(VT_I32);
                break;

            case 0x3F: // memory.size
                if (!hasMemory) throw VError("memory.size without memory");
                pushT(VT_I32);
                break;
            case 0x40: // memory.grow
                if (!hasMemory) throw VError("memory.grow without memory");
                need(VT_I32);
                pushT(VT_I32);
                break;

            case 0x41: pushT(VT_I32); break;
            case 0x42: pushT(VT_I64); break;

            case 0x45: need(VT_I32); pushT(VT_I32); break;          // i32.eqz
            case 0x50: need(VT_I64); pushT(VT_I32); break;          // i64.eqz
            case 0x46: case 0x47: case 0x48: case 0x49:
            case 0x4A: case 0x4B: case 0x4C: case 0x4D:
            case 0x4E: case 0x4F:
                bin32(); break;
            case 0x51: case 0x52: case 0x53: case 0x54:
            case 0x55: case 0x56: case 0x57: case 0x58:
            case 0x59: case 0x5A:
                bin64(); break;

            case 0x6A: case 0x6B: case 0x6C: case 0x6D: case 0x6E:
            case 0x6F: case 0x70: case 0x71: case 0x72: case 0x73:
            case 0x74: case 0x75: case 0x76: case 0x77: case 0x78:
                bin32(); break;

            case 0x7C: case 0x7D: case 0x7E: case 0x7F: case 0x80:
            case 0x81: case 0x82: case 0x83: case 0x84: case 0x85:
            case 0x86: case 0x87: case 0x88: case 0x89: case 0x8A:
                bin64(); break;

            case 0xA7: need(VT_I64); pushT(VT_I32); break; // wrap_i64
            case 0xAC: case 0xAD: need(VT_I32); pushT(VT_I64); break;

            default:
                throw VError("validator: unhandled opcode " + hex2(op));
        }
    }
    if (!closed) throw VError("function body lacks a closing end");
}

static string validateModule(const Module& m) {
    try {
        for (const DataSeg& seg : m.data) {
            if (seg.memIndex >= m.memories.size())
                return "data segment references missing memory";
            uint64_t memBytes = uint64_t(m.memories[seg.memIndex].lim.minPages) * 65536ULL;
            uint64_t off = uint64_t(static_cast<uint32_t>(seg.offset));
            if (off + static_cast<uint64_t>(seg.data.size()) > memBytes)
                return "data segment extends beyond declared linear memory";
        }
        for (uint32_t i = 0; i < m.funcs.size(); ++i)
            validateFunc(m, m.funcs[i]);
        return "";
    } catch (const VError& e) {
        return e.what();
    } catch (const LoadError& e) {
        return e.what();
    }
}

// ---------------------------------------------------------------------------
// Deterministic sandbox execution engine
// ---------------------------------------------------------------------------

static constexpr uint32_t WASM_PAGE = 65536;
static constexpr uint32_t SANDBOX_MAX_PAGES = 2048; // 128 MiB hard ceiling
static constexpr uint32_t MAX_CALL_DEPTH = 256;

static inline uint32_t bits32(int32_t x) { uint32_t u; memcpy(&u, &x, 4); return u; }
static inline int32_t s32from(uint32_t u) { int32_t x; memcpy(&x, &u, 4); return x; }
static inline uint64_t bits64(int64_t x) { uint64_t u; memcpy(&u, &x, 8); return u; }
static inline int64_t s64from(uint64_t u) { int64_t x; memcpy(&x, &u, 8); return x; }

struct VM {
    const Module& m;
    uint64_t fuelLimit;
    uint64_t fuelUsed = 0;
    vector<uint64_t> S;                 // shared operand stack (bit patterns)
    vector<uint8_t> mem;                // linear memory (little-endian bytes)
    uint32_t memPages = 0;
    vector<uint64_t> rootResults;

    struct Ctrl {
        uint8_t kind;
        uint32_t start;
        uint32_t end;
        int32_t elsePc;
        size_t base;
    };
    struct Frame {
        uint32_t fi = 0;
        uint32_t pc = 0;
        vector<uint64_t> loc;
        vector<Ctrl> ct;
    };
    vector<Frame> F;

    VM(const Module& mod, uint64_t fuel) : m(mod), fuelLimit(fuel) { initMemory(); }

    void initMemory() {
        if (m.memories.empty()) return;
        uint32_t mn = m.memories[0].lim.minPages;
        if (mn > SANDBOX_MAX_PAGES) throw LoadError("memory reservation exceeds sandbox cap");
        size_t bytes = static_cast<size_t>(mn) * WASM_PAGE;
        try {
            mem.assign(bytes, 0);
        } catch (const bad_alloc&) {
            throw LoadError("linear memory allocation failed");
        }
        memPages = mn;
        for (const DataSeg& d : m.data) {
            uint64_t off = uint64_t(static_cast<uint32_t>(d.offset));
            if (off + static_cast<uint64_t>(d.data.size()) > mem.size())
                throw LoadError("data segment out of bounds at instantiation");
            memcpy(mem.data() + static_cast<size_t>(off), d.data.data(), d.data.size());
        }
    }

    uint64_t pop() {
        if (S.empty()) throw TrapEx{"STACK_UNDERFLOW"};
        uint64_t v = S.back();
        S.pop_back();
        return v;
    }
    void push(uint64_t v) { S.push_back(v); }

    uint64_t readMem(uint32_t addr, uint32_t off, unsigned width) {
        uint64_t a = uint64_t(addr) + uint64_t(off); // no overflow: u32+u32
        if (a + width > mem.size()) throw TrapEx{"MEM_OOB"};
        uint64_t v = 0;
        for (unsigned k = 0; k < width; ++k)
            v |= uint64_t(mem[static_cast<size_t>(a + k)]) << (8 * k);
        return v;
    }

    void writeMem(uint32_t addr, uint32_t off, uint64_t v, unsigned width) {
        uint64_t a = uint64_t(addr) + uint64_t(off);
        if (a + width > mem.size()) throw TrapEx{"MEM_OOB"};
        for (unsigned k = 0; k < width; ++k)
            mem[static_cast<size_t>(a + k)] =
                static_cast<uint8_t>((v >> (8 * k)) & 0xffu);
    }

    uint32_t growMem(uint32_t deltaPages) {
        uint32_t oldPages = memPages;
        uint64_t np = uint64_t(oldPages) + uint64_t(deltaPages);
        uint32_t cap = SANDBOX_MAX_PAGES;
        if (m.memories[0].lim.flags & 0x01u)
            cap = min(cap, m.memories[0].lim.maxPages);
        if (np > cap || np > 65536u) return 0xffffffffu; // wasm grow failure = -1
        size_t bytes = static_cast<size_t>(np) * WASM_PAGE;
        try {
            mem.resize(bytes, 0);
        } catch (const bad_alloc&) {
            return 0xffffffffu;
        }
        memPages = static_cast<uint32_t>(np);
        return oldPages;
    }

    void doBranch(Frame& fr, uint32_t depth) {
        if (depth >= fr.ct.size()) throw TrapEx{"BAD_BRANCH_DEPTH"};
        size_t ti = fr.ct.size() - 1 - depth;
        uint8_t kind = fr.ct[ti].kind;
        uint32_t start = fr.ct[ti].start;
        uint32_t end = fr.ct[ti].end;
        size_t base = fr.ct[ti].base;
        if (kind == 0x03) {
            // Loop back-edge: keep the loop frame, re-enter body at start+1.
            fr.ct.resize(ti + 1);
            S.resize(base);
            fr.pc = start + 1;
        } else {
            // Exit block/if: discard the target frame and all inner frames,
            // jump past the matching end; branch result values stay on S.
            fr.ct.resize(ti);
            fr.pc = end + 1;
        }
    }

    void doReturn(Frame& fr) {
        const Func& fn = m.funcs[fr.fi];
        const FuncType& ft = m.types[fn.typeIdx];
        size_t nr = ft.results.size();
        vector<uint64_t> res(nr);
        for (size_t i = 0; i < nr; ++i) res[nr - 1 - i] = pop();
        F.pop_back();
        if (F.empty()) {
            rootResults = std::move(res);
        } else {
            for (uint64_t v : res) S.push_back(v);
            F.back().pc++;
        }
    }

    void runExport(uint32_t fi, const vector<uint64_t>& args) {
        const Func& fn = m.funcs[fi];
        const FuncType& ft = m.types[fn.typeIdx];
        if (args.size() != ft.params.size()) throw LoadError("argument count mismatch");
        Frame fr;
        fr.fi = fi;
        fr.pc = 0;
        fr.loc.assign(fn.localTypes.size(), 0);
        for (size_t i = 0; i < args.size(); ++i) fr.loc[i] = args[i];
        F.push_back(std::move(fr));
        execute();
    }

    void execute() {
        while (!F.empty()) {
            if (fuelUsed >= fuelLimit) throw TrapEx{"OUT_OF_FUEL"};
            ++fuelUsed; // exactly one fuel unit per executed instruction

            Frame& fr = F.back();
            const Func& fn = m.funcs[fr.fi];
            const Instr& in = fn.code[fr.pc];

            switch (in.op) {
                case 0x00:
                    throw TrapEx{"UNREACHABLE"};

                case 0x01: // nop
                    ++fr.pc;
                    break;

                case 0x02: case 0x03: { // block / loop
                    Ctrl c;
                    c.kind = in.op;
                    c.start = fr.pc;
                    c.end = fn.match[fr.pc];
                    c.elsePc = fn.elseAt[fr.pc];
                    c.base = S.size();
                    fr.ct.push_back(std::move(c));
                    ++fr.pc;
                    break;
                }

                case 0x04: { // if
                    uint64_t cond = pop();
                    int32_t endPc = fn.match[fr.pc];
                    int32_t elsePc = fn.elseAt[fr.pc];
                    Ctrl c;
                    c.kind = 0x04;
                    c.start = fr.pc;
                    c.end = endPc;
                    c.elsePc = elsePc;
                    c.base = S.size();
                    fr.ct.push_back(std::move(c));
                    if (cond != 0) {
                        ++fr.pc; // enter then body
                    } else if (elsePc >= 0) {
                        // Enter the else body (instruction after the else marker);
                        // the ELSE opcode itself is only used by then-fallthrough.
                        fr.pc = static_cast<uint32_t>(elsePc) + 1;
                    } else {
                        // Land on the matching end so the END handler pops the
                        // control frame (jumping past it would leak the frame).
                        fr.pc = static_cast<uint32_t>(endPc);
                    }
                    break;
                }

                case 0x05: { // else: then path falls through here
                    Ctrl& c = fr.ct.back();
                    uint32_t next = static_cast<uint32_t>(c.end) + 1;
                    fr.ct.pop_back();
                    fr.pc = next;
                    break;
                }

                case 0x0B: { // end
                    if (fn.match[fr.pc] == -2) {
                        doReturn(fr); // function body end
                    } else {
                        fr.ct.pop_back();
                        ++fr.pc;
                    }
                    break;
                }

                case 0x0C: // br
                    doBranch(fr, in.idx);
                    break;

                case 0x0D: { // br_if
                    uint64_t cond = pop();
                    if (cond != 0) doBranch(fr, in.idx);
                    else ++fr.pc;
                    break;
                }

                case 0x0E: { // br_table
                    uint64_t sel = pop();
                    uint32_t d;
                    if (sel < in.targets.size())
                        d = in.targets[static_cast<size_t>(sel)];
                    else
                        d = in.idx;
                    doBranch(fr, d);
                    break;
                }

                case 0x0F: // return
                    doReturn(fr);
                    break;

                case 0x10: { // call
                    uint32_t ci = in.idx;
                    const Func& cf = m.funcs[ci];
                    const FuncType& ct = m.types[cf.typeIdx];
                    size_t np = ct.params.size();
                    vector<uint64_t> args(np);
                    for (size_t i = 0; i < np; ++i) args[np - 1 - i] = pop();
                    if (F.size() >= MAX_CALL_DEPTH)
                        throw TrapEx{"CALL_STACK_EXHAUSTED"};
                    Frame nf;
                    nf.fi = ci;
                    nf.pc = 0;
                    nf.loc.assign(cf.localTypes.size(), 0);
                    for (size_t i = 0; i < np; ++i) nf.loc[i] = args[i];
                    // Caller pc stays on the call instruction; doReturn advances
                    // it once when the callee frame pops.
                    F.push_back(std::move(nf));
                    break;
                }

                case 0x1A: // drop
                    pop();
                    ++fr.pc;
                    break;

                case 0x1B: { // select
                    uint64_t c = pop();
                    uint64_t b = pop();
                    uint64_t a = pop();
                    push((c != 0) ? b : a);
                    ++fr.pc;
                    break;
                }

                case 0x20: // local.get
                    push(fr.loc[in.idx]);
                    ++fr.pc;
                    break;
                case 0x21: // local.set
                    fr.loc[in.idx] = pop();
                    ++fr.pc;
                    break;
                case 0x22: { // local.tee
                    uint64_t v = pop();
                    fr.loc[in.idx] = v;
                    push(v);
                    ++fr.pc;
                    break;
                }

                case 0x28: { // i32.load
                    uint32_t a = static_cast<uint32_t>(pop());
                    push(readMem(a, in.offset, 4));
                    ++fr.pc;
                    break;
                }
                case 0x29: { // i64.load
                    uint32_t a = static_cast<uint32_t>(pop());
                    push(readMem(a, in.offset, 8));
                    ++fr.pc;
                    break;
                }
                case 0x2C: { // i32.load8_s
                    uint32_t a = static_cast<uint32_t>(pop());
                    uint64_t v = readMem(a, in.offset, 1);
                    int32_t s = static_cast<int8_t>(static_cast<uint8_t>(v));
                    push(uint64_t(bits32(s)));
                    ++fr.pc;
                    break;
                }
                case 0x2D: { // i32.load8_u
                    uint32_t a = static_cast<uint32_t>(pop());
                    push(readMem(a, in.offset, 1));
                    ++fr.pc;
                    break;
                }
                case 0x36: { // i32.store
                    uint64_t v = pop();
                    uint32_t a = static_cast<uint32_t>(pop());
                    writeMem(a, in.offset, v, 4);
                    ++fr.pc;
                    break;
                }
                case 0x37: { // i64.store
                    uint64_t v = pop();
                    uint32_t a = static_cast<uint32_t>(pop());
                    writeMem(a, in.offset, v, 8);
                    ++fr.pc;
                    break;
                }
                case 0x3A: { // i32.store8
                    uint64_t v = pop();
                    uint32_t a = static_cast<uint32_t>(pop());
                    writeMem(a, in.offset, v, 1);
                    ++fr.pc;
                    break;
                }
                case 0x3F: // memory.size
                    push(uint64_t(memPages));
                    ++fr.pc;
                    break;
                case 0x40: { // memory.grow
                    uint32_t d = static_cast<uint32_t>(pop());
                    push(uint64_t(growMem(d)));
                    ++fr.pc;
                    break;
                }

                case 0x41: // i32.const
                    push(uint64_t(bits32(static_cast<int32_t>(in.imm))));
                    ++fr.pc;
                    break;
                case 0x42: // i64.const
                    push(bits64(static_cast<int64_t>(in.imm)));
                    ++fr.pc;
                    break;

                default:
                    execNumeric(in);
                    ++fr.pc;
                    break;
            }
        }
    }

    void execNumeric(const Instr& in) {
        uint8_t op = in.op;
        // ---- i32 comparisons (0x45 eqz, 0x46..0x4F binary) ----
        if (op == 0x45) {
            uint32_t a = static_cast<uint32_t>(pop());
            push(a == 0 ? 1 : 0);
            return;
        }
        if (op >= 0x46 && op <= 0x4F) {
            uint32_t b = static_cast<uint32_t>(pop()); // right operand (top)
            uint32_t a = static_cast<uint32_t>(pop()); // left operand
            int32_t sa = s32from(a), sb = s32from(b);
            uint64_t r = 0;
            switch (op) {
                case 0x46: r = (a == b); break;                 // eq
                case 0x47: r = (a != b); break;                 // ne
                case 0x48: r = (sa < sb); break;                // lt_s
                case 0x49: r = (a < b); break;                  // lt_u
                case 0x4A: r = (sa > sb); break;                // gt_s
                case 0x4B: r = (a > b); break;                  // gt_u
                case 0x4C: r = (sa <= sb); break;               // le_s
                case 0x4D: r = (a <= b); break;                 // le_u
                case 0x4E: r = (sa >= sb); break;               // ge_s
                default:   r = (a >= b); break;                // 0x4F ge_u
            }
            push(r);
            return;
        }
        // ---- i64 comparisons (0x50 eqz, 0x51..0x5A binary) ----
        if (op == 0x50) {
            uint64_t a = pop();
            push(a == 0 ? 1 : 0);
            return;
        }
        if (op >= 0x51 && op <= 0x5A) {
            uint64_t b = pop();
            uint64_t a = pop();
            int64_t sa = s64from(a), sb = s64from(b);
            uint64_t r = 0;
            switch (op) {
                case 0x51: r = (a == b); break;
                case 0x52: r = (a != b); break;
                case 0x53: r = (sa < sb); break;
                case 0x54: r = (a < b); break;
                case 0x55: r = (sa > sb); break;
                case 0x56: r = (a > b); break;
                case 0x57: r = (sa <= sb); break;
                case 0x58: r = (a <= b); break;
                case 0x59: r = (sa >= sb); break;
                default:   r = (a >= b); break;
            }
            push(r);
            return;
        }
        // ---- i32 arithmetic / bitwise (0x6A..0x78) ----
        if (op >= 0x6A && op <= 0x78) {
            uint32_t b = static_cast<uint32_t>(pop());
            uint32_t a = static_cast<uint32_t>(pop());
            uint32_t r = 0;
            switch (op) {
                case 0x6A: r = a + b; break;                               // add (wrap)
                case 0x6B: r = a - b; break;                               // sub
                case 0x6C: r = static_cast<uint32_t>(uint64_t(a) * b); break; // mul
                case 0x6D: { // div_s
                    int32_t sa = s32from(a), sb = s32from(b);
                    if (sb == 0) throw TrapEx{"DIV_BY_ZERO"};
                    if (sa == numeric_limits<int32_t>::min() && sb == -1)
                        throw TrapEx{"INT_OVERFLOW"};
                    r = bits32(sa / sb);
                    break;
                }
                case 0x6E: { // div_u
                    if (b == 0) throw TrapEx{"DIV_BY_ZERO"};
                    r = a / b;
                    break;
                }
                case 0x6F: { // rem_s (INT_MIN % -1 == 0 per wasm)
                    int32_t sa = s32from(a), sb = s32from(b);
                    if (sb == 0) throw TrapEx{"DIV_BY_ZERO"};
                    if (sa == numeric_limits<int32_t>::min() && sb == -1) r = 0;
                    else r = bits32(sa % sb);
                    break;
                }
                case 0x70: // rem_u
                    if (b == 0) throw TrapEx{"DIV_BY_ZERO"};
                    r = a % b;
                    break;
                case 0x71: r = a & b; break;
                case 0x72: r = a | b; break;
                case 0x73: r = a ^ b; break;
                case 0x74: r = a << (b & 0x1fu); break;                   // shl
                case 0x75: { // shr_s (arithmetic)
                    unsigned c = b & 0x1fu;
                    if (c == 0) r = a;
                    else r = (a >> c) | ((a & 0x80000000u)
                                             ? (0xffffffffu << (32 - c)) : 0u);
                    break;
                }
                case 0x76: r = a >> (b & 0x1fu); break;                   // shr_u
                case 0x77: { // rotl
                    unsigned c = b & 0x1fu;
                    r = (c == 0) ? a : ((a << c) | (a >> (32 - c)));
                    break;
                }
                default: { // 0x78 rotr
                    unsigned c = b & 0x1fu;
                    r = (c == 0) ? a : ((a >> c) | (a << (32 - c)));
                    break;
                }
            }
            push(uint64_t(r));
            return;
        }
        // ---- i64 arithmetic / bitwise (0x7C..0x8A) ----
        if (op >= 0x7C && op <= 0x8A) {
            uint64_t b = pop();
            uint64_t a = pop();
            uint64_t r = 0;
            switch (op) {
                case 0x7C: r = a + b; break;
                case 0x7D: r = a - b; break;
                case 0x7E: r = a * b; break;
                case 0x7F: { // div_s
                    int64_t sa = s64from(a), sb = s64from(b);
                    if (sb == 0) throw TrapEx{"DIV_BY_ZERO"};
                    if (sa == numeric_limits<int64_t>::min() && sb == -1)
                        throw TrapEx{"INT_OVERFLOW"};
                    r = bits64(sa / sb);
                    break;
                }
                case 0x80:
                    if (b == 0) throw TrapEx{"DIV_BY_ZERO"};
                    r = a / b;
                    break;
                case 0x81: { // rem_s
                    int64_t sa = s64from(a), sb = s64from(b);
                    if (sb == 0) throw TrapEx{"DIV_BY_ZERO"};
                    if (sa == numeric_limits<int64_t>::min() && sb == -1) r = 0;
                    else r = bits64(sa % sb);
                    break;
                }
                case 0x82:
                    if (b == 0) throw TrapEx{"DIV_BY_ZERO"};
                    r = a % b;
                    break;
                case 0x83: r = a & b; break;
                case 0x84: r = a | b; break;
                case 0x85: r = a ^ b; break;
                case 0x86: r = a << (b & 0x3fu); break;
                case 0x87: { // shr_s
                    unsigned c = static_cast<unsigned>(b & 0x3fu);
                    if (c == 0) r = a;
                    else r = (a >> c) | ((a & 0x8000000000000000ULL)
                                             ? (0xffffffffffffffffULL << (64 - c)) : 0ULL);
                    break;
                }
                case 0x88: r = a >> (b & 0x3fu); break;
                case 0x89: { // rotl
                    unsigned c = static_cast<unsigned>(b & 0x3fu);
                    r = (c == 0) ? a : ((a << c) | (a >> (64 - c)));
                    break;
                }
                default: { // 0x8A rotr
                    unsigned c = static_cast<unsigned>(b & 0x3fu);
                    r = (c == 0) ? a : ((a >> c) | (a << (64 - c)));
                    break;
                }
            }
            push(r);
            return;
        }
        // ---- conversions ----
        if (op == 0xA7) { // i32.wrap_i64
            uint64_t a = pop();
            push(uint64_t(static_cast<uint32_t>(a)));
            return;
        }
        if (op == 0xAC) { // i64.extend_i32_s
            uint32_t a = static_cast<uint32_t>(pop());
            push(bits64(static_cast<int64_t>(s32from(a))));
            return;
        }
        if (op == 0xAD) { // i64.extend_i32_u
            uint32_t a = static_cast<uint32_t>(pop());
            push(uint64_t(a));
            return;
        }
        throw TrapEx{"BAD_OPCODE"};
    }
};

// ---------------------------------------------------------------------------
// Built-in binary benchmark modules (emitted through the real encoder)
// ---------------------------------------------------------------------------

struct WB {
    vector<uint8_t> b;
    vector<string> ctl;

    void op(uint8_t x) { b.push_back(x); }
    void nop() { op(0x01); }
    void u32(uint32_t v) { wU32(b, v); }
    void s32(int32_t v) { wS32(b, v); }
    void block(const string& n, uint8_t bt = 0x40) { op(0x02); b.push_back(bt); ctl.push_back(n); }
    void loop(const string& n, uint8_t bt = 0x40) { op(0x03); b.push_back(bt); ctl.push_back(n); }
    void iff(uint8_t bt = 0x40) { op(0x04); b.push_back(bt); ctl.push_back("<if>"); }
    void else_() { op(0x05); }
    void end() { op(0x0B); if (!ctl.empty()) ctl.pop_back(); }
    uint32_t depthOf(const string& n) const {
        for (size_t i = ctl.size(); i-- > 0;)
            if (ctl[i] == n) return static_cast<uint32_t>(ctl.size() - 1 - i);
        throw LoadError(string("bench builder: unknown label ") + n);
    }
    void br(const string& n) { op(0x0C); u32(depthOf(n)); }
    void brIf(const string& n) { op(0x0D); u32(depthOf(n)); }
    void ret() { op(0x0F); }
    void localGet(uint32_t i) { op(0x20); u32(i); }
    void localSet(uint32_t i) { op(0x21); u32(i); }
    void localTee(uint32_t i) { op(0x22); u32(i); }
    void i32Const(int32_t v) { op(0x41); s32(v); }
    void i64Const(int64_t v) { op(0x42); wS64(b, v); }
    void i32Load(uint32_t off = 0, uint32_t al = 2) { op(0x28); u32(al); u32(off); }
    void i32Load8U(uint32_t off = 0) { op(0x2D); u32(0); u32(off); }
    void i32Store(uint32_t off = 0, uint32_t al = 2) { op(0x36); u32(al); u32(off); }
    void i32Store8(uint32_t off = 0) { op(0x3A); u32(0); u32(off); }
    void call(uint32_t i) { op(0x10); u32(i); }
    void bin(uint8_t o) { op(o); }
};

struct ModSpec {
    vector<FuncType> types;
    vector<uint32_t> funcTypeIdx;
    vector<MemoryDesc> mems;
    vector<ExportDesc> exports;
    vector<vector<uint8_t>> bodies;
    vector<DataSeg> data;
};

static vector<uint8_t> makeBody(const vector<uint8_t>& declaredLocals, const WB& code) {
    vector<uint8_t> body;
    vector<pair<uint32_t, uint8_t>> groups;
    for (size_t i = 0; i < declaredLocals.size();) {
        uint8_t t = declaredLocals[i];
        size_t j = i + 1;
        while (j < declaredLocals.size() && declaredLocals[j] == t) ++j;
        groups.push_back({static_cast<uint32_t>(j - i), t});
        i = j;
    }
    wU32(body, static_cast<uint32_t>(groups.size()));
    for (const auto& g : groups) { wU32(body, g.first); body.push_back(g.second); }
    body.insert(body.end(), code.b.begin(), code.b.end());
    return body;
}

static void appendSection(vector<uint8_t>& out, uint8_t sid, const vector<uint8_t>& body) {
    out.push_back(sid);
    wU32(out, static_cast<uint32_t>(body.size()));
    out.insert(out.end(), body.begin(), body.end());
}

static vector<uint8_t> buildModule(const ModSpec& s) {
    vector<uint8_t> out;
    static const uint8_t hdr[8] = {0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00};
    out.insert(out.end(), hdr, hdr + 8);

    {
        vector<uint8_t> b;
        wU32(b, static_cast<uint32_t>(s.types.size()));
        for (const FuncType& t : s.types) {
            b.push_back(0x60);
            wU32(b, static_cast<uint32_t>(t.params.size()));
            for (uint8_t p : t.params) b.push_back(p);
            wU32(b, static_cast<uint32_t>(t.results.size()));
            for (uint8_t r : t.results) b.push_back(r);
        }
        appendSection(out, 1, b);
    }
    if (!s.funcTypeIdx.empty()) {
        vector<uint8_t> b;
        wU32(b, static_cast<uint32_t>(s.funcTypeIdx.size()));
        for (uint32_t t : s.funcTypeIdx) wU32(b, t);
        appendSection(out, 3, b);
    }
    if (!s.mems.empty()) {
        vector<uint8_t> b;
        wU32(b, static_cast<uint32_t>(s.mems.size()));
        for (const MemoryDesc& md : s.mems) {
            b.push_back(md.lim.flags);
            wU32(b, md.lim.minPages);
            if (md.lim.flags & 0x01u) wU32(b, md.lim.maxPages);
        }
        appendSection(out, 5, b);
    }
    if (!s.exports.empty()) {
        vector<uint8_t> b;
        wU32(b, static_cast<uint32_t>(s.exports.size()));
        for (const ExportDesc& e : s.exports) {
            wU32(b, static_cast<uint32_t>(e.name.size()));
            b.insert(b.end(), e.name.begin(), e.name.end());
            b.push_back(e.kind);
            wU32(b, e.index);
        }
        appendSection(out, 7, b);
    }
    {
        vector<uint8_t> b;
        wU32(b, static_cast<uint32_t>(s.bodies.size()));
        for (const vector<uint8_t>& body : s.bodies) {
            wU32(b, static_cast<uint32_t>(body.size()));
            b.insert(b.end(), body.begin(), body.end());
        }
        appendSection(out, 10, b);
    }
    if (!s.data.empty()) {
        vector<uint8_t> b;
        wU32(b, static_cast<uint32_t>(s.data.size()));
        for (const DataSeg& d : s.data) {
            wU32(b, d.memIndex == 0 ? 0u : 2u); // flags: active mem0 offset expr
            b.push_back(0x41);
            wS32(b, static_cast<int32_t>(d.offset));
            b.push_back(0x0B);
            wU32(b, static_cast<uint32_t>(d.data.size()));
            b.insert(b.end(), d.data.begin(), d.data.end());
        }
        appendSection(out, 11, b);
    }
    return out;
}

struct BenchCase {
    string name;
    vector<uint8_t> bytes;
    string exportName;
    uint64_t fuel = 0;
    vector<uint64_t> args;
    vector<int64_t> expect;
    bool expectTrap = false;
    const char* trap = nullptr;
    uint64_t expectFuel = 0;
};

static MemoryDesc onePageMemory() {
    MemoryDesc md;
    md.lim.flags = 0;
    md.lim.minPages = 1;
    return md;
}

// --- Benchmark 1: Eratosthenes sieve (loop-heavy, linear memory byte array)
static constexpr int SIEVE_N = 40000;

static BenchCase makeSieveCase() {
    BenchCase c;
    c.name = "sieve_primes";
    c.exportName = "sieve";
    c.fuel = 4000000;
    c.args.push_back(uint64_t(bits32(SIEVE_N)));

    WB w;
    // locals: 1=i, 2=p, 3=j, 4=count (param 0 = n)
    w.i32Const(0); w.localSet(1);
    w.block("fillOut");
    w.loop("fillL");
        w.localGet(1); w.localGet(0); w.bin(0x4B);       // i >u n
        w.brIf("fillOut");
        w.localGet(1); w.i32Const(1); w.i32Store8();      // sieve[i] = 1
        w.localGet(1); w.i32Const(1); w.bin(0x6A); w.localSet(1);
        w.br("fillL");
    w.end();
    w.end();
    w.i32Const(0); w.i32Const(0); w.i32Store8();         // sieve[0] = 0
    w.i32Const(1); w.i32Const(0); w.i32Store8();         // sieve[1] = 0

    w.i32Const(2); w.localSet(2);
    w.i32Const(0); w.localSet(4);
    w.block("pOut");
    w.loop("pL");
        w.localGet(2); w.localGet(2); w.bin(0x6C);       // p*p
        w.localGet(0); w.bin(0x4B);                       // p*p >u n
        w.brIf("pOut");
        w.localGet(2); w.i32Load8U();
        w.iff();
            w.localGet(2); w.localGet(2); w.bin(0x6C); w.localSet(3); // j=p*p
            w.block("mOut");
            w.loop("mL");
                w.localGet(3); w.localGet(0); w.bin(0x4B); // j >u n
                w.brIf("mOut");
                w.localGet(3); w.i32Const(0); w.i32Store8();
                w.localGet(3); w.localGet(2); w.bin(0x6A); w.localSet(3);
                w.br("mL");
            w.end();
            w.end();
        w.end();
        w.localGet(2); w.i32Const(1); w.bin(0x6A); w.localSet(2);
        w.br("pL");
    w.end();
    w.end();

    w.i32Const(2); w.localSet(1);
    w.block("cOut");
    w.loop("cL");
        w.localGet(1); w.localGet(0); w.bin(0x4B);       // i >u n
        w.brIf("cOut");
        w.localGet(1); w.i32Load8U();
        w.iff();
            w.localGet(4); w.i32Const(1); w.bin(0x6A); w.localSet(4);
        w.end();
        w.localGet(1); w.i32Const(1); w.bin(0x6A); w.localSet(1);
        w.br("cL");
    w.end();
    w.end();
    w.localGet(4);
    w.op(0x0B);

    FuncType t1; t1.params = {VT_I32}; t1.results = {VT_I32};
    ExportDesc ex; ex.name = "sieve"; ex.kind = 0; ex.index = 0;
    ModSpec s;
    s.types.push_back(t1);
    s.funcTypeIdx.push_back(0);
    s.mems.push_back(onePageMemory());
    s.exports.push_back(ex);
    s.bodies.push_back(makeBody({VT_I32, VT_I32, VT_I32, VT_I32}, w));
    c.bytes = buildModule(s);

    vector<uint8_t> sv(SIEVE_N + 1, 1);
    sv[0] = sv[1] = 0;
    int count = 0;
    for (int p = 2; p * p <= SIEVE_N; ++p)
        if (sv[p])
            for (int j = p * p; j <= SIEVE_N; j += p) sv[j] = 0;
    for (int i = 2; i <= SIEVE_N; ++i) if (sv[i]) ++count;
    c.expect.push_back(static_cast<int64_t>(count));
    return c;
}

// --- Benchmark 2: recursive memoized Fibonacci with repeated queries --------
static constexpr int FIB_N = 200;
static constexpr int FIB_R = 20000;

static BenchCase makeFibCase() {
    BenchCase c;
    c.name = "recursive_memo_fib";
    c.exportName = "memorun";
    c.fuel = 4000000;

    WB fib; // func 0: fib(n:i32)->i32 ; locals 1=cached, 2=result
    fib.localGet(0); fib.i32Const(2); fib.bin(0x48);      // n <s 2
    fib.iff();
        fib.localGet(0); fib.ret();
    fib.end();
    fib.localGet(0); fib.i32Const(4); fib.bin(0x6C); fib.i32Load();
    fib.localTee(1);
    fib.i32Const(-1); fib.bin(0x47);                      // cached != -1
    fib.iff();
        fib.localGet(1); fib.ret();
    fib.end();
    fib.localGet(0); fib.i32Const(1); fib.bin(0x6B); fib.call(0);
    fib.localGet(0); fib.i32Const(2); fib.bin(0x6B); fib.call(0);
    fib.bin(0x6A); fib.localSet(2);
    fib.localGet(0); fib.i32Const(4); fib.bin(0x6C);
    fib.localGet(2); fib.i32Store();
    fib.localGet(2);
    fib.op(0x0B);

    WB run; // func 1: memorun()->i32 ; no params: locals 0=i, 1=sum, 2=r
    run.i32Const(0); run.localSet(0);
    run.block("initOut");
    run.loop("initL");
        run.localGet(0); run.i32Const(FIB_N + 1); run.bin(0x4F); // i >=u N+1
        run.brIf("initOut");
        run.localGet(0); run.i32Const(4); run.bin(0x6C);
        run.i32Const(-1); run.i32Store();
        run.localGet(0); run.i32Const(1); run.bin(0x6A); run.localSet(0);
        run.br("initL");
    run.end();
    run.end();
    run.i32Const(0); run.localSet(1);
    run.i32Const(0); run.localSet(2);
    run.block("repOut");
    run.loop("repL");
        run.localGet(2); run.i32Const(FIB_R); run.bin(0x4F); // r >=u R
        run.brIf("repOut");
        run.localGet(1);
        run.i32Const(FIB_N); run.call(0);
        run.bin(0x6A); run.localSet(1);
        run.localGet(2); run.i32Const(1); run.bin(0x6A); run.localSet(2);
        run.br("repL");
    run.end();
    run.end();
    run.localGet(1);
    run.op(0x0B);

    FuncType tf; tf.params = {VT_I32}; tf.results = {VT_I32};
    FuncType tr; tr.results = {VT_I32};
    ExportDesc e1; e1.name = "memofib"; e1.kind = 0; e1.index = 0;
    ExportDesc e2; e2.name = "memorun"; e2.kind = 0; e2.index = 1;
    ModSpec s;
    s.types = {tf, tr};
    s.funcTypeIdx = {0, 1};
    s.mems.push_back(onePageMemory());
    s.exports = {e1, e2};
    s.bodies.push_back(makeBody({VT_I32, VT_I32}, fib));
    s.bodies.push_back(makeBody({VT_I32, VT_I32, VT_I32}, run));
    c.bytes = buildModule(s);

    uint32_t f[FIB_N + 1];
    f[0] = 0; f[1] = 1;
    for (int k = 2; k <= FIB_N; ++k) f[k] = f[k - 1] + f[k - 2];
    uint32_t expected = uint32_t(FIB_R) * f[FIB_N];
    c.expect.push_back(static_cast<int64_t>(s32from(expected)));
    return c;
}

// --- Benchmark 3: in-place top-down merge sort over 2048 i32 in memory -----
static constexpr int SORT_N = 2048;
static constexpr uint32_t AUX_BASE = 8192;

static BenchCase makeSortCase() {
    BenchCase c;
    c.name = "memory_merge_sort";
    c.exportName = "msort";
    c.fuel = 6000000;

    vector<int32_t> values(SORT_N);
    uint32_t x = 0x12345678u;
    vector<uint8_t> data;
    data.reserve(size_t(SORT_N) * 4);
    for (int i = 0; i < SORT_N; ++i) {
        x = x * 1103515245u + 12345u;
        uint32_t bits = x;
        values[i] = s32from(bits);
        for (int k = 0; k < 4; ++k) data.push_back(uint8_t((bits >> (8 * k)) & 0xffu));
    }

    // func 1: mergeSort(lo:i32, hi:i32) -> void ; local 2 = mid
    WB ms;
    ms.localGet(1); ms.localGet(0); ms.bin(0x6B);   // hi - lo
    ms.i32Const(1); ms.bin(0x4C);                   // <=s 1
    ms.iff(); ms.ret(); ms.end();
    ms.localGet(0); ms.localGet(1); ms.bin(0x6A);
    ms.i32Const(1); ms.bin(0x76);                   // >>u 1 (divide by 2)
    ms.localSet(2);
    ms.localGet(0); ms.localGet(2); ms.call(1);
    ms.localGet(2); ms.localGet(1); ms.call(1);
    ms.localGet(0); ms.localGet(2); ms.localGet(1); ms.call(2);
    ms.op(0x0B);

    // func 2: merge(lo, mid, hi) -> void ; locals 3=i,4=j,5=k
    WB mg;
    mg.localGet(0); mg.localSet(3);
    mg.localGet(1); mg.localSet(4);
    mg.localGet(0); mg.localSet(5);
    mg.block("mOut");
    mg.loop("mL");
        mg.localGet(3); mg.localGet(1); mg.bin(0x48);   // i <s mid
        mg.localGet(4); mg.localGet(2); mg.bin(0x48);   // j <s hi
        mg.bin(0x71);                                   // and
        mg.iff();
            mg.localGet(3); mg.i32Const(4); mg.bin(0x6C); mg.i32Load();
            mg.localGet(4); mg.i32Const(4); mg.bin(0x6C); mg.i32Load();
            mg.bin(0x4C);                               // A[i] <=s A[j]
            mg.iff();
                mg.localGet(5); mg.i32Const(4); mg.bin(0x6C);
                mg.i32Const(static_cast<int32_t>(AUX_BASE)); mg.bin(0x6A);
                mg.localGet(3); mg.i32Const(4); mg.bin(0x6C); mg.i32Load();
                mg.i32Store();
                mg.localGet(3); mg.i32Const(1); mg.bin(0x6A); mg.localSet(3);
            mg.else_();
                mg.localGet(5); mg.i32Const(4); mg.bin(0x6C);
                mg.i32Const(static_cast<int32_t>(AUX_BASE)); mg.bin(0x6A);
                mg.localGet(4); mg.i32Const(4); mg.bin(0x6C); mg.i32Load();
                mg.i32Store();
                mg.localGet(4); mg.i32Const(1); mg.bin(0x6A); mg.localSet(4);
            mg.end();
            mg.localGet(5); mg.i32Const(1); mg.bin(0x6A); mg.localSet(5);
            mg.br("mL");
        mg.end();
        mg.br("mOut");
    mg.end();
    mg.end();
    // tail [i,mid)
    mg.block("t1Out"); mg.loop("t1L");
        mg.localGet(3); mg.localGet(1); mg.bin(0x4F); mg.brIf("t1Out"); // i >=u mid
        mg.localGet(5); mg.i32Const(4); mg.bin(0x6C);
        mg.i32Const(static_cast<int32_t>(AUX_BASE)); mg.bin(0x6A);
        mg.localGet(3); mg.i32Const(4); mg.bin(0x6C); mg.i32Load();
        mg.i32Store();
        mg.localGet(3); mg.i32Const(1); mg.bin(0x6A); mg.localSet(3);
        mg.localGet(5); mg.i32Const(1); mg.bin(0x6A); mg.localSet(5);
        mg.br("t1L");
    mg.end(); mg.end();
    // tail [j,hi)
    mg.block("t2Out"); mg.loop("t2L");
        mg.localGet(4); mg.localGet(2); mg.bin(0x4F); mg.brIf("t2Out"); // j >=u hi
        mg.localGet(5); mg.i32Const(4); mg.bin(0x6C);
        mg.i32Const(static_cast<int32_t>(AUX_BASE)); mg.bin(0x6A);
        mg.localGet(4); mg.i32Const(4); mg.bin(0x6C); mg.i32Load();
        mg.i32Store();
        mg.localGet(4); mg.i32Const(1); mg.bin(0x6A); mg.localSet(4);
        mg.localGet(5); mg.i32Const(1); mg.bin(0x6A); mg.localSet(5);
        mg.br("t2L");
    mg.end(); mg.end();
    // copy aux[lo..hi) back into A
    mg.localGet(0); mg.localSet(5);
    mg.block("cOut"); mg.loop("cL");
        mg.localGet(5); mg.localGet(2); mg.bin(0x4F); mg.brIf("cOut"); // k >=u hi
        mg.localGet(5); mg.i32Const(4); mg.bin(0x6C);
        mg.localGet(5); mg.i32Const(4); mg.bin(0x6C);
        mg.i32Const(static_cast<int32_t>(AUX_BASE)); mg.bin(0x6A);
        mg.i32Load();
        mg.i32Store();
        mg.localGet(5); mg.i32Const(1); mg.bin(0x6A); mg.localSet(5);
        mg.br("cL");
    mg.end(); mg.end();
    mg.op(0x0B);

    // func 0: msort()->i32 ; locals 0=sum, 1=i
    WB swb;
    swb.i32Const(0); swb.i32Const(SORT_N); swb.call(1);
    swb.i32Const(0); swb.localSet(0);
    swb.i32Const(0); swb.localSet(1);
    swb.block("kOut"); swb.loop("kL");
        swb.localGet(1); swb.i32Const(SORT_N); swb.bin(0x4F); // i >=u N
        swb.brIf("kOut");
        swb.localGet(0);                                  // sum
        swb.localGet(1); swb.i32Const(1); swb.bin(0x6A);  // weight = i+1
        swb.localGet(1); swb.i32Const(4); swb.bin(0x6C);
        swb.i32Load();                                    // A[i]
        swb.bin(0x6C);                                    // A[i] * (i+1) (wrap)
        swb.bin(0x6A);                                    // sum += product (wrap)
        swb.localSet(0);
        swb.localGet(1); swb.i32Const(1); swb.bin(0x6A); swb.localSet(1);
        swb.br("kL");
    swb.end(); swb.end();
    swb.localGet(0);
    swb.op(0x0B);

    FuncType tSort; tSort.results = {VT_I32};
    FuncType tMS; tMS.params = {VT_I32, VT_I32};
    FuncType tMerge; tMerge.params = {VT_I32, VT_I32, VT_I32};
    ExportDesc ex; ex.name = "msort"; ex.kind = 0; ex.index = 0;
    ModSpec s;
    s.types = {tSort, tMS, tMerge};
    s.funcTypeIdx = {0, 1, 2};
    s.mems.push_back(onePageMemory());
    s.exports.push_back(ex);
    s.data.push_back(DataSeg{0, 0, std::move(data)});
    s.bodies.push_back(makeBody({VT_I32, VT_I32}, swb));
    s.bodies.push_back(makeBody({VT_I32}, ms));
    s.bodies.push_back(makeBody({VT_I32, VT_I32, VT_I32}, mg));
    c.bytes = buildModule(s);

    sort(values.begin(), values.end());
    uint32_t ck = 0;
    for (int i = 0; i < SORT_N; ++i) {
        uint32_t u = static_cast<uint32_t>(values[i]);
        uint32_t prod = static_cast<uint32_t>(static_cast<uint64_t>(u) *
                                             static_cast<uint32_t>(i + 1));
        ck += prod;
    }
    c.expect.push_back(static_cast<int64_t>(s32from(ck)));
    return c;
}

// --- Benchmark 4: malicious infinite loop, exact fuel truncation -------------
static constexpr uint64_t SPIN_FUEL = 2000000;

static BenchCase makeSpinCase() {
    BenchCase c;
    c.name = "dead_loop_fuel";
    c.exportName = "spin";
    c.fuel = SPIN_FUEL;
    c.expectTrap = true;
    c.trap = "OUT_OF_FUEL";
    c.expectFuel = SPIN_FUEL;

    WB w;
    w.loop("l");
    w.nop();
    w.br("l");
    w.end();
    w.op(0x0B);

    FuncType t;
    ExportDesc ex; ex.name = "spin"; ex.kind = 0; ex.index = 0;
    ModSpec s;
    s.types.push_back(t);
    s.funcTypeIdx.push_back(0);
    s.exports.push_back(ex);
    s.bodies.push_back(makeBody({}, w));
    c.bytes = buildModule(s);
    return c;
}

struct CaseOut {
    string name;
    bool ok = false;
    string trap;
    uint64_t used = 0;
    vector<int64_t> got;
    vector<int64_t> expected;
    string note;
};

static CaseOut runBenchCase(const BenchCase& c) {
    CaseOut o;
    o.name = c.name;
    o.expected = c.expect;
    Module m;
    try {
        m = parseModule(c.bytes);
    } catch (const LoadError& e) {
        o.note = string("parse: ") + e.what();
        return o;
    }
    string verr = validateModule(m);
    if (!verr.empty()) { o.note = "validate: " + verr; return o; }

    int fi = -1;
    for (const ExportDesc& e : m.exports)
        if (e.name == c.exportName && e.kind == 0) { fi = static_cast<int>(e.index); break; }
    if (fi < 0) { o.note = "export not found"; return o; }

    VM* vm = nullptr;
    try {
        vm = new VM(m, c.fuel);
        vm->runExport(static_cast<uint32_t>(fi), c.args);
        o.used = vm->fuelUsed;
        const FuncType& ft = m.types[m.funcs[fi].typeIdx];
        for (size_t i = 0; i < vm->rootResults.size(); ++i) {
            uint64_t bits = vm->rootResults[i];
            if (ft.results[i] == VT_I32) o.got.push_back(int64_t(s32from(static_cast<uint32_t>(bits))));
            else o.got.push_back(int64_t(s64from(bits)));
        }
        if (c.expectTrap) { o.note = "expected trap but module completed"; }
        else if (o.got != c.expect) { o.note = "result mismatch"; }
        else if (c.expectFuel != 0 && o.used != c.expectFuel) { o.note = "fuel count mismatch"; }
        else o.ok = true;
    } catch (const TrapEx& t) {
        o.trap = t.code;
        if (vm) o.used = vm->fuelUsed;
        if (c.expectTrap && o.trap == c.trap &&
            (c.expectFuel == 0 || o.used == c.expectFuel))
            o.ok = true;
        else
            o.note = string("unexpected trap ") + o.trap;
    } catch (const LoadError& e) {
        o.note = string("instantiate: ") + e.what();
    }
    delete vm;
    return o;
}

static int runBenchCli() {
    auto t0 = chrono::steady_clock::now();
    vector<BenchCase> cases;
    cases.push_back(makeSieveCase());
    cases.push_back(makeFibCase());
    cases.push_back(makeSortCase());
    cases.push_back(makeSpinCase());

    vector<CaseOut> outs;
    uint64_t totalInsns = 0;
    bool allOk = true;
    for (const BenchCase& c : cases) {
        CaseOut o = runBenchCase(c);
        totalInsns += o.used;
        if (!o.ok) allOk = false;
        outs.push_back(std::move(o));
    }
    auto t1 = chrono::steady_clock::now();
    double secs = chrono::duration<double>(t1 - t0).count();
    char secbuf[32];
    snprintf(secbuf, sizeof(secbuf), "%.6f", secs);

    string json = "{\"ok\":";
    json += allOk ? "true" : "false";
    json += ",\"exact_verified\":";
    json += allOk ? "true" : "false";
    json += ",\"instructions\":" + to_string(totalInsns);
    json += ",\"seconds\":" + string(secbuf);
    json += ",\"modules\":[";
    for (size_t i = 0; i < outs.size(); ++i) {
        const CaseOut& o = outs[i];
        if (i) json += ",";
        json += "{\"name\":\"" + jsonEscape(o.name) + "\",\"ok\":" +
                string(o.ok ? "true" : "false") +
                ",\"instructions\":" + to_string(o.used);
        if (!o.trap.empty()) json += ",\"trap\":\"" + string(o.trap) + "\"";
        json += ",\"result\":[";
        for (size_t j = 0; j < o.got.size(); ++j) {
            if (j) json += ",";
            json += to_string(o.got[j]);
        }
        json += "],\"expected\":[";
        for (size_t j = 0; j < o.expected.size(); ++j) {
            if (j) json += ",";
            json += to_string(o.expected[j]);
        }
        json += "]";
        if (!o.note.empty()) json += ",\"note\":\"" + jsonEscape(o.note) + "\"";
        json += "}";
    }
    json += "]}";
    cout << json << "\n";
    return allOk ? 0 : 1;
}

// ---------------------------------------------------------------------------
// CLI
// ---------------------------------------------------------------------------

static vector<uint8_t> readFileBytes(const string& path) {
    ifstream f(path, ios::binary);
    if (!f) throw LoadError("cannot open file: " + path);
    vector<uint8_t> d((istreambuf_iterator<char>(f)), istreambuf_iterator<char>());
    if (!f.good() && !f.eof()) throw LoadError("failed reading file: " + path);
    return d;
}

static bool parseU64Strict(const string& s, uint64_t& out) {
    if (s.empty()) return false;
    uint64_t v = 0;
    for (char c : s) {
        if (c < '0' || c > '9') return false;
        uint64_t d = static_cast<uint64_t>(c - '0');
        if (v > (numeric_limits<uint64_t>::max() - d) / 10u) return false;
        v = v * 10u + d;
    }
    out = v;
    return true;
}

static bool parseI32Strict(const string& s, int32_t& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    errno = 0;
    long long v = strtoll(s.c_str(), &end, 10);
    if (errno != 0 || end == s.c_str() || *end != '\0') return false;
    if (v < static_cast<long long>(numeric_limits<int32_t>::min()) ||
        v > static_cast<long long>(numeric_limits<int32_t>::max()))
        return false;
    out = static_cast<int32_t>(v);
    return true;
}

static bool parseI64Strict(const string& s, int64_t& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    errno = 0;
    long long v = strtoll(s.c_str(), &end, 10);
    if (errno != 0 || end == s.c_str() || *end != '\0') return false;
    out = static_cast<int64_t>(v);
    return true;
}

static int cmdValidate(int argc, char** argv) {
    if (argc != 3) {
        cout << "{\"error\":\"INVALID\"}\n";
        return 2;
    }
    vector<uint8_t> raw;
    try {
        raw = readFileBytes(argv[2]);
    } catch (const LoadError&) {
        cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    Module m;
    string err;
    try {
        m = parseModule(raw);
        err = validateModule(m);
    } catch (const LoadError& e) {
        err = e.what();
    }
    if (!err.empty()) {
        cout << "{\"valid\":false,\"error\":\"" << jsonEscape(err) << "\"}\n";
        return 0;
    }
    uint32_t pages = m.memories.empty() ? 0u : m.memories[0].lim.minPages;
    cout << "{\"valid\":true,\"funcs\":" << m.funcs.size()
         << ",\"exports\":" << m.exports.size()
         << ",\"mem_pages\":" << pages << "}\n";
    return 0;
}

static int cmdRun(int argc, char** argv) {
    if (argc < 5) {
        cout << "{\"error\":\"INVALID\"}\n";
        return 2;
    }
    string path = argv[2];
    string funcName = argv[3];
    uint64_t fuel = 0;
    if (!parseU64Strict(argv[4], fuel)) {
        cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }

    vector<uint8_t> raw;
    try {
        raw = readFileBytes(path);
    } catch (const LoadError&) {
        cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }

    Module m;
    string verr;
    try {
        m = parseModule(raw);
        verr = validateModule(m);
    } catch (const LoadError& e) {
        verr = e.what();
    }
    if (!verr.empty()) {
        cout << "{\"error\":\"INVALID\",\"reason\":\"" << jsonEscape(verr) << "\"}\n";
        return 1;
    }

    int fi = -1;
    for (const ExportDesc& e : m.exports) {
        if (e.name == funcName && e.kind == 0) { fi = static_cast<int>(e.index); break; }
    }
    if (fi < 0) {
        cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }

    const FuncType& ft = m.types[m.funcs[static_cast<size_t>(fi)].typeIdx];
    int narg = argc - 5;
    if (static_cast<size_t>(narg) != ft.params.size()) {
        cout << "{\"error\":\"INVALID\"}\n";
        return 1;
    }
    vector<uint64_t> args;
    for (int i = 0; i < narg; ++i) {
        const string a = argv[5 + i];
        if (ft.params[static_cast<size_t>(i)] == VT_I32) {
            int32_t v = 0;
            if (!parseI32Strict(a, v)) { cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            args.push_back(uint64_t(bits32(v)));
        } else {
            int64_t v = 0;
            if (!parseI64Strict(a, v)) { cout << "{\"error\":\"INVALID\"}\n"; return 1; }
            args.push_back(bits64(v));
        }
    }

    VM* vm = nullptr;
    try {
        vm = new VM(m, fuel);
        vm->runExport(static_cast<uint32_t>(fi), args);
        string results = "[";
        for (size_t i = 0; i < vm->rootResults.size(); ++i) {
            if (i) results += ",";
            uint64_t bits = vm->rootResults[i];
            if (ft.results[i] == VT_I32)
                results += to_string(s32from(static_cast<uint32_t>(bits)));
            else
                results += to_string(s64from(bits));
        }
        results += "]";
        uint32_t pages = m.memories.empty() ? 0u : m.memories[0].lim.minPages;
        cout << "{\"ok\":true,\"results\":" << results
             << ",\"fuel_used\":" << vm->fuelUsed
             << ",\"mem_pages\":" << pages << "}\n";
        delete vm;
        return 0;
    } catch (const TrapEx& t) {
        uint64_t used = vm ? vm->fuelUsed : 0;
        cout << "{\"ok\":false,\"trap\":\"" << t.code
             << "\",\"fuel_used\":" << used << "}\n";
        delete vm;
        return 0;
    } catch (const LoadError& e) {
        cout << "{\"error\":\"INVALID\",\"reason\":\"" << jsonEscape(e.what()) << "\"}\n";
        delete vm;
        return 1;
    }
}

int main(int argc, char** argv) {
    if (argc < 2) {
        cout << "{\"error\":\"INVALID\"}\n";
        return 2;
    }
    string cmd = argv[1];
    if (cmd == "bench") {
        if (argc != 2) { cout << "{\"error\":\"INVALID\"}\n"; return 2; }
        return runBenchCli();
    }
    if (cmd == "validate") return cmdValidate(argc, argv);
    if (cmd == "run") return cmdRun(argc, argv);
    cout << "{\"error\":\"INVALID\"}\n";
    return 2;
}