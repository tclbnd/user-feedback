#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <sys/resource.h>
#include <vector>

// Exact shortest line diff (Myers divide-and-conquer, linear space), unified
// patch generation/validation, and diff3-style three-way merge.
//
// Line model: split on '\n'.  A non-empty file ending in '\n' does not get an
// extra empty line; an empty file has zero lines.  Line bytes (including any
// trailing '\r') are otherwise preserved verbatim.

namespace {

using std::string;
using std::vector;

// ---------------------------------------------------------------- file I/O

static bool read_file_lines(const string& path, vector<string>& lines,
                            bool* final_newline = nullptr) {
    std::ifstream in(path, std::ios::binary);
    if (!in) return false;
    in.seekg(0, std::ios::end);
    std::streamoff sz = in.tellg();
    string data;
    if (sz > 0) {
        in.seekg(0);
        data.resize(static_cast<size_t>(sz));
        in.read(&data[0], sz);
        if (in.bad()) return false;
        data.resize(static_cast<size_t>(in.gcount()));
    }
    if (final_newline) *final_newline = !data.empty() && data.back() == '\n';
    lines.clear();
    size_t start = 0;
    for (size_t i = 0; i < data.size(); ++i) {
        if (data[i] == '\n') {
            lines.emplace_back(data.data() + start, i - start);
            start = i + 1;
        }
    }
    if (start < data.size()) lines.emplace_back(data.data() + start, data.size() - start);
    return true;
}

static bool write_file_lines(const string& path, const vector<string>& lines,
                             bool final_newline = true) {
    std::ofstream out(path, std::ios::binary | std::ios::trunc);
    if (!out) return false;
    for (size_t i = 0; i < lines.size(); ++i) {
        out.write(lines[i].data(), static_cast<std::streamsize>(lines[i].size()));
        if (i + 1 < lines.size() || final_newline) out.put('\n');
    }
    return static_cast<bool>(out);
}

static int fail_err(const char* code) {
    std::cout << "{\"error\":\"" << code << "\"}\n";
    return 1;
}

// ------------------------------------------------------------- exact diff

struct Change {
    int a0, a1;  // base range [a0, a1)
    int b0, b1;  // replacement range in the other file
};

class Differ {
public:
    Differ(const vector<string>& a, const vector<string>& b, bool a_nl = true, bool b_nl = true)
        : A_(a), B_(b), a_no_final_nl_(a.empty() ? false : !a_nl),
          b_no_final_nl_(b.empty() ? false : !b_nl), ha_(a.size()), hb_(b.size()) {
        const int na = static_cast<int>(a.size()), nb = static_cast<int>(b.size());
        for (int i = 0; i < na; ++i) {
            ha_[static_cast<size_t>(i)] = hash_line(a[static_cast<size_t>(i)],
                                                    i == na - 1 && a_no_final_nl_);
        }
        for (int j = 0; j < nb; ++j) {
            hb_[static_cast<size_t>(j)] = hash_line(b[static_cast<size_t>(j)],
                                                    j == nb - 1 && b_no_final_nl_);
        }
        rec(0, na, 0, nb);
        for (const Change& c : changes_) {
            deletions_ += c.a1 - c.a0;
            insertions_ += c.b1 - c.b0;
        }
    }

    const vector<Change>& changes() const { return changes_; }
    long long insertions() const { return insertions_; }
    long long deletions() const { return deletions_; }

private:
    const vector<string>& A_;
    const vector<string>& B_;
    bool a_no_final_nl_, b_no_final_nl_;
    vector<uint64_t> ha_, hb_;
    vector<Change> changes_;
    long long insertions_ = 0, deletions_ = 0;

    static uint64_t hash_line(const string& s, bool no_newline) {
        uint64_t h = 1469598103934665603ULL;
        for (unsigned char c : s) {
            h ^= c;
            h *= 1099511628211ULL;
        }
        if (no_newline) {
            h ^= 0x6a09e667f3bcc909ULL;
            h *= 1099511628211ULL;
        }
        return h;
    }

    inline bool eq(int i, int j) const {
        if (ha_[static_cast<size_t>(i)] != hb_[static_cast<size_t>(j)]) return false;
        bool an = a_no_final_nl_ && i == static_cast<int>(A_.size()) - 1;
        bool bn = b_no_final_nl_ && j == static_cast<int>(B_.size()) - 1;
        if (an != bn) return false;
        return A_[static_cast<size_t>(i)] == B_[static_cast<size_t>(j)];
    }

    void push_change(int a0, int a1, int b0, int b1) {
        if (a0 == a1 && b0 == b1) return;
        if (!changes_.empty()) {
            Change& last = changes_.back();
            if (last.a1 == a0 && last.b1 == b0) {
                last.a1 = a1;
                last.b1 = b1;
                return;
            }
        }
        changes_.push_back(Change{a0, a1, b0, b1});
    }

    // Small LCS table: exact and low-overhead for tiny sub-problems.
    void diff_small(int alo, int ahi, int blo, int bhi) {
        const int n = ahi - alo, m = bhi - blo;
        const size_t w = static_cast<size_t>(m + 1);
        vector<int> dp(static_cast<size_t>(n + 1) * w, 0);
        for (int i = n - 1; i >= 0; --i) {
            for (int j = m - 1; j >= 0; --j) {
                int best;
                if (eq(alo + i, blo + j)) {
                    best = 1 + dp[static_cast<size_t>(i + 1) * w + static_cast<size_t>(j + 1)];
                } else {
                    int down = dp[static_cast<size_t>(i + 1) * w + static_cast<size_t>(j)];
                    int right = dp[static_cast<size_t>(i) * w + static_cast<size_t>(j + 1)];
                    best = down > right ? down : right;
                }
                dp[static_cast<size_t>(i) * w + static_cast<size_t>(j)] = best;
            }
        }
        int i = 0, j = 0;
        int a_start = -1, b_start = -1, ac = 0, bc = 0;
        auto flush = [&]() {
            if (ac > 0 || bc > 0) push_change(alo + a_start, alo + a_start + ac,
                                              blo + b_start, blo + b_start + bc);
            ac = bc = 0;
            a_start = b_start = -1;
        };
        while (i < n && j < m) {
            if (eq(alo + i, blo + j) &&
                dp[static_cast<size_t>(i) * w + static_cast<size_t>(j)] ==
                    1 + dp[static_cast<size_t>(i + 1) * w + static_cast<size_t>(j + 1)]) {
                flush();
                ++i;
                ++j;
            } else {
                if (a_start < 0) {
                    a_start = i;
                    b_start = j;
                }
                int down = dp[static_cast<size_t>(i + 1) * w + static_cast<size_t>(j)];
                int right = dp[static_cast<size_t>(i) * w + static_cast<size_t>(j + 1)];
                if (down >= right) {
                    ++i;
                    ++ac;
                } else {
                    ++j;
                    ++bc;
                }
            }
        }
        if (i < n || j < m) {
            if (a_start < 0) {
                a_start = i;
                b_start = j;
            }
            ac += n - i;
            bc += m - j;
        }
        flush();
    }

    bool find_split(int alo, int ahi, int blo, int bhi, int& sx, int& sy) {
        const int n = ahi - alo, m = bhi - blo;
        const int maxd = (n + m + 1) / 2;
        const int off = maxd + 1;
        const int sz = 2 * maxd + 3;
        vector<int> vf(static_cast<size_t>(sz), -1), vb(static_cast<size_t>(sz), -1);
        vf[static_cast<size_t>(off + 1)] = 0;
        vb[static_cast<size_t>(off + 1)] = 0;
        const int delta = n - m;
        const bool odd = (delta & 1) != 0;

        for (int d = 0; d <= maxd; ++d) {
            for (int k = -d; k <= d; k += 2) {
                int idx = off + k;
                int x;
                if (k == -d || (k != d && vf[static_cast<size_t>(idx - 1)] <
                                               vf[static_cast<size_t>(idx + 1)])) {
                    x = vf[static_cast<size_t>(idx + 1)];
                } else {
                    x = vf[static_cast<size_t>(idx - 1)] + 1;
                }
                int y = x - k;
                while (x < n && y < m && eq(alo + x, blo + y)) {
                    ++x;
                    ++y;
                }
                vf[static_cast<size_t>(idx)] = x;
                if (odd) {
                    int kr = delta - k;
                    int ridx = off + kr;
                    if (kr >= -(d - 1) && kr <= (d - 1) && ridx >= 0 && ridx < sz &&
                        vb[static_cast<size_t>(ridx)] >= 0 && x + vb[static_cast<size_t>(ridx)] >= n) {
                        sx = alo + x;
                        sy = blo + y;
                        return true;
                    }
                }
            }
            for (int k = -d; k <= d; k += 2) {
                int idx = off + k;
                int x;
                if (k == -d || (k != d && vb[static_cast<size_t>(idx - 1)] <
                                               vb[static_cast<size_t>(idx + 1)])) {
                    x = vb[static_cast<size_t>(idx + 1)];
                } else {
                    x = vb[static_cast<size_t>(idx - 1)] + 1;
                }
                int y = x - k;
                while (x < n && y < m && eq(ahi - 1 - x, bhi - 1 - y)) {
                    ++x;
                    ++y;
                }
                vb[static_cast<size_t>(idx)] = x;
                if (!odd) {
                    int kf = delta - k;
                    int fidx = off + kf;
                    if (kf >= -d && kf <= d && fidx >= 0 && fidx < sz &&
                        vf[static_cast<size_t>(fidx)] >= 0 &&
                        x + vf[static_cast<size_t>(fidx)] >= n) {
                        int fx = vf[static_cast<size_t>(fidx)];
                        sx = alo + fx;
                        sy = blo + fx - kf;
                        return true;
                    }
                }
            }
        }
        return false;
    }

    void rec(int alo, int ahi, int blo, int bhi) {
        while (alo < ahi && blo < bhi && eq(alo, blo)) {
            ++alo;
            ++blo;
        }
        while (alo < ahi && blo < bhi && eq(ahi - 1, bhi - 1)) {
            --ahi;
            --bhi;
        }
        const int n = ahi - alo, m = bhi - blo;
        if (n == 0) {
            if (m > 0) push_change(alo, alo, blo, bhi);
            return;
        }
        if (m == 0) {
            push_change(alo, ahi, blo, blo);
            return;
        }
        if (n == 1) {
            int j = -1;
            for (int k = blo; k < bhi; ++k) {
                if (eq(alo, k)) {
                    j = k;
                    break;
                }
            }
            if (j < 0) {
                push_change(alo, ahi, blo, bhi);
            } else {
                if (blo < j) push_change(alo, alo, blo, j);
                if (j + 1 < bhi) push_change(alo + 1, alo + 1, j + 1, bhi);
            }
            return;
        }
        if (m == 1) {
            int i = -1;
            for (int k = alo; k < ahi; ++k) {
                if (eq(k, blo)) {
                    i = k;
                    break;
                }
            }
            if (i < 0) {
                push_change(alo, ahi, blo, bhi);
            } else {
                if (alo < i) push_change(alo, i, blo, blo);
                if (i + 1 < ahi) push_change(i + 1, ahi, blo + 1, blo + 1);
            }
            return;
        }
        if (static_cast<long long>(n) * static_cast<long long>(m) <= 200000) {
            diff_small(alo, ahi, blo, bhi);
            return;
        }
        int x = 0, y = 0;
        if (!find_split(alo, ahi, blo, bhi, x, y)) {
            // No usable split found (should not happen for well-formed input);
            // degrade to a single replacement rather than allocating a giant
            // LCS table.
            push_change(alo, ahi, blo, bhi);
            return;
        }
        if ((x == alo && y == blo) || (x == ahi && y == bhi)) {
            // Split made no progress: fall back to small-table only when the
            // sub-problem is genuinely small, else treat as one replacement.
            if (static_cast<long long>(n) * static_cast<long long>(m) <= 4000000) {
                diff_small(alo, ahi, blo, bhi);
            } else {
                push_change(alo, ahi, blo, bhi);
            }
            return;
        }
        rec(alo, x, blo, y);
        rec(x, ahi, y, bhi);
    }
};

// ------------------------------------------------------------- unified diff

struct HunkRange {
    int a0, a1, b0, b1;
    size_t first, last;  // change index range [first, last)
};

static vector<HunkRange> build_hunks(const vector<Change>& changes, int na, int nb, int ctx) {
    vector<HunkRange> hunks;
    size_t i = 0;
    while (i < changes.size()) {
        size_t j = i;
        while (j + 1 < changes.size() &&
               changes[j + 1].a0 - changes[j].a1 <= 2 * ctx &&
               changes[j + 1].b0 - changes[j].b1 <= 2 * ctx) {
            ++j;
        }
        int a0 = std::max(0, changes[i].a0 - ctx);
        int a1 = std::min(na, changes[j].a1 + ctx);
        int b0 = changes[i].b0 - (changes[i].a0 - a0);
        int b1 = changes[j].b1 + (a1 - changes[j].a1);
        if (b0 < 0) b0 = 0;
        if (b1 > nb) b1 = nb;
        hunks.push_back(HunkRange{a0, a1, b0, b1, i, j + 1});
        i = j + 1;
    }
    return hunks;
}

static void write_unified_patch(std::ostream& out, const vector<string>& a,
                                const vector<string>& b, const vector<Change>& changes,
                                int& hunk_count, bool a_nl = true, bool b_nl = true) {
    const int ctx = 3;
    vector<HunkRange> hunks = build_hunks(changes, static_cast<int>(a.size()),
                                          static_cast<int>(b.size()), ctx);
    hunk_count = static_cast<int>(hunks.size());
    if (hunks.empty()) return;
    const int na = static_cast<int>(a.size()), nb = static_cast<int>(b.size());
    out << "--- a\n+++ b\n";
    for (const HunkRange& h : hunks) {
        size_t first = h.first, last = h.last;
        int ac = h.a1 - h.a0, bc = h.b1 - h.b0;
        int a_disp = ac == 0 ? h.a0 : h.a0 + 1;
        int b_disp = bc == 0 ? h.b0 : h.b0 + 1;
        out << "@@ -" << a_disp << ',' << ac << " +" << b_disp << ',' << bc << " @@\n";
        int p = h.a0;
        auto emit = [&](char tag, const string& text, bool no_nl) {
            out << tag << text << '\n';
            if (no_nl) out << "\\ No newline at end of file\n";
        };
        for (size_t k = first; k < last; ++k) {
            const Change& c = changes[k];
            while (p < c.a0) {
                bool nn = !a_nl && p == na - 1;
                emit(' ', a[static_cast<size_t>(p)], nn);
                ++p;
            }
            for (int q = c.a0; q < c.a1; ++q) {
                emit('-', a[static_cast<size_t>(q)], !a_nl && q == na - 1);
            }
            for (int q = c.b0; q < c.b1; ++q) {
                emit('+', b[static_cast<size_t>(q)], !b_nl && q == nb - 1);
            }
            p = c.a1;
        }
        while (p < h.a1) {
            bool nn = !a_nl && p == na - 1;
            emit(' ', a[static_cast<size_t>(p)], nn);
            ++p;
        }
    }
}

static int cmd_diff(const string& fa, const string& fb, const string& fp) {
    vector<string> a, b;
    bool a_nl = true, b_nl = true;
    if (!read_file_lines(fa, a, &a_nl) || !read_file_lines(fb, b, &b_nl))
        return fail_err("INVALID");
    Differ d(a, b, a_nl, b_nl);
    std::ofstream out(fp, std::ios::binary | std::ios::trunc);
    if (!out) return fail_err("INVALID");
    int hunks = 0;
    write_unified_patch(out, a, b, d.changes(), hunks, a_nl, b_nl);
    out.flush();
    if (!out) return fail_err("INVALID");
    std::cout << "{\"op\":\"diff\",\"lines_a\":" << a.size()
              << ",\"lines_b\":" << b.size()
              << ",\"edit_distance\":" << (d.insertions() + d.deletions())
              << ",\"insertions\":" << d.insertions()
              << ",\"deletions\":" << d.deletions()
              << ",\"hunks\":" << hunks << "}\n";
    return 0;
}

// -------------------------------------------------------------- patch apply

enum class PatchStatus { OK, INVALID, REJECTED };

struct PatchRow {
    char tag;   // ' ', '-' or '+'
    string text;
    bool no_newline = false;  // last file line lacks a trailing '\n'
};

struct PatchHunk {
    int a_start, a_count, b_start, b_count;  // 1-based start, raw counts
    vector<PatchRow> rows;
    int old_len = 0, new_len = 0;
};

struct ParsedPatch {
    vector<PatchHunk> hunks;
};

static bool parse_nonneg(const string& s, size_t& pos, long long& value) {
    size_t start = pos;
    long long v = 0;
    while (pos < s.size() && s[pos] >= '0' && s[pos] <= '9') {
        v = v * 10 + (s[pos] - '0');
        if (v > 1000000000LL) return false;
        ++pos;
    }
    if (pos == start) return false;
    value = v;
    return true;
}

static bool parse_hunk_header(const string& s, int& a_start, int& a_count,
                              int& b_start, int& b_count) {
    size_t pos = 0;
    auto expect = [&](char c) {
        if (pos >= s.size() || s[pos] != c) return false;
        ++pos;
        return true;
    };
    if (!expect('@') || !expect('@')) return false;
    while (pos < s.size() && s[pos] == ' ') ++pos;
    if (!expect('-')) return false;
    long long start = 0, count = 1;
    if (!parse_nonneg(s, pos, start)) return false;
    if (pos < s.size() && s[pos] == ',') {
        ++pos;
        if (!parse_nonneg(s, pos, count)) return false;
    }
    while (pos < s.size() && s[pos] == ' ') ++pos;
    if (!expect('+')) return false;
    long long bstart = 0, bcount = 1;
    if (!parse_nonneg(s, pos, bstart)) return false;
    if (pos < s.size() && s[pos] == ',') {
        ++pos;
        if (!parse_nonneg(s, pos, bcount)) return false;
    }
    while (pos < s.size() && s[pos] == ' ') ++pos;
    if (!expect('@') || !expect('@')) return false;
    // Optional trailing section heading after the closing "@@" is ignored.
    a_start = static_cast<int>(start);
    a_count = static_cast<int>(count);
    b_start = static_cast<int>(bstart);
    b_count = static_cast<int>(bcount);
    return true;
}

static PatchStatus parse_patch(const vector<string>& plines, ParsedPatch& patch) {
    size_t i = 0;
    if (i < plines.size() && (plines[i].compare(0, 4, "--- ") == 0)) {
        ++i;
        if (i >= plines.size() || plines[i].compare(0, 4, "+++ ") != 0) return PatchStatus::INVALID;
        ++i;
    } else if (i < plines.size() && plines[i].compare(0, 4, "+++ ") == 0) {
        return PatchStatus::INVALID;
    }
    while (i < plines.size()) {
        if (plines[i].empty()) {  // tolerate a stray blank separator line
            ++i;
            continue;
        }
        if (plines[i].compare(0, 2, "@@") != 0) return PatchStatus::INVALID;
        PatchHunk h;
        if (!parse_hunk_header(plines[i], h.a_start, h.a_count, h.b_start, h.b_count)) {
            return PatchStatus::INVALID;
        }
        ++i;
        int used_old = 0, used_new = 0;
        auto add_row = [&](char tag, const string& text) {
            h.rows.push_back(PatchRow{tag, text, false});
        };
        while (used_old < h.a_count || used_new < h.b_count) {            if (i >= plines.size()) return PatchStatus::INVALID;
            const string& body = plines[i];
            if (body.empty()) return PatchStatus::INVALID;
            char tag = body[0];
            if (tag == ' ') {
                add_row(' ', body.substr(1));
                ++used_old;
                ++used_new;
            } else if (tag == '-') {
                add_row('-', body.substr(1));
                ++used_old;
            } else if (tag == '+') {
                add_row('+', body.substr(1));
                ++used_new;
            } else if (tag == '\\') {
                // "\ No newline at end of file": applies to the previous row.
                if (h.rows.empty()) return PatchStatus::INVALID;
                h.rows.back().no_newline = true;
                ++i;
                continue;
            } else {
                return PatchStatus::INVALID;
            }
            ++i;
        }
        if (used_old != h.a_count || used_new != h.b_count) return PatchStatus::INVALID;
        if (i < plines.size() && !plines[i].empty() && plines[i][0] == '\\') {
            if (h.rows.empty()) return PatchStatus::INVALID;
            h.rows.back().no_newline = true;
            ++i;
        }
        h.old_len = used_old;
        h.new_len = used_new;
        patch.hunks.push_back(std::move(h));
    }
    return PatchStatus::OK;
}

static bool hunk_matches_at(const vector<string>& src, const PatchHunk& h, int pos) {
    if (pos < 0 || pos + h.old_len > static_cast<int>(src.size())) return false;
    int p = pos;
    for (const PatchRow& row : h.rows) {
        if (row.tag == '+') continue;
        if (src[static_cast<size_t>(p)] != row.text) return false;
        ++p;
    }
    return true;
}

struct ApplyResult {
    PatchStatus status = PatchStatus::OK;
    vector<string> output;
    bool final_newline = true;
    int hunks_applied = 0;
    int max_offset = 0;
};

static ApplyResult apply_patch(const vector<string>& src, bool src_nl,
                               const ParsedPatch& patch) {
    const int window = 64;
    ApplyResult res;
    res.final_newline = src_nl;
    res.output.reserve(src.size() + 16);
    vector<string>& out = res.output;
    bool& out_nl = res.final_newline;
    auto append_src = [&](int idx) {
        out.push_back(src[static_cast<size_t>(idx)]);
        out_nl = idx + 1 < static_cast<int>(src.size()) || src_nl;
    };
    int cursor = 0;  // next unread source line
    for (const PatchHunk& h : patch.hunks) {
        int declared = h.a_count == 0 ? h.a_start : h.a_start - 1;
        if (declared < 0 || h.b_count < 0) {
            res.status = PatchStatus::REJECTED;
            res.output.clear();
            return res;
        }
        int n = static_cast<int>(src.size());
        // Nearest sole match inside the symmetric +/-64 offset window.
        int found = -1, best_dist = 0, ties = 0;
        if (h.old_len == 0) {
            // Pure insertion with no context to validate: the declared line is
            // the only anchor that carries meaning.
            if (declared < cursor || declared > n) {
                res.status = PatchStatus::REJECTED;
                res.output.clear();
                return res;
            }
            found = declared;
        } else {
            for (int p = std::max(cursor, declared - window);
                 p <= std::min(n - h.old_len, declared + window); ++p) {
                if (!hunk_matches_at(src, h, p)) continue;
                int dist = p > declared ? p - declared : declared - p;
                if (found < 0 || dist < best_dist) {
                    found = p;
                    best_dist = dist;
                    ties = 1;
                } else if (dist == best_dist) {
                    ++ties;
                }
            }
        }
        if (found < 0 || ties > 1 || found < cursor) {
            res.status = PatchStatus::REJECTED;
            res.output.clear();
            return res;
        }
        if (best_dist > res.max_offset) res.max_offset = best_dist;
        while (cursor < found) append_src(cursor++);
        for (const PatchRow& row : h.rows) {
            if (row.tag == ' ') {
                append_src(cursor++);
            } else if (row.tag == '-') {
                ++cursor;
            } else {
                out.push_back(row.text);
                out_nl = !row.no_newline;
            }
        }
        ++res.hunks_applied;
    }
    while (cursor < static_cast<int>(src.size())) append_src(cursor++);
    return res;
}

static int cmd_apply(const string& fa, const string& fp, const string& fout) {
    vector<string> src, plines;
    bool src_nl = true;
    if (!read_file_lines(fa, src, &src_nl) || !read_file_lines(fp, plines))
        return fail_err("INVALID");
    ParsedPatch patch;
    PatchStatus ps = parse_patch(plines, patch);
    if (ps == PatchStatus::INVALID) return fail_err("INVALID");

    ApplyResult res = apply_patch(src, src_nl, patch);
    if (res.status == PatchStatus::REJECTED) return fail_err("PATCH_REJECTED");
    if (!write_file_lines(fout, res.output, res.final_newline)) return fail_err("INVALID");
    std::cout << "{\"op\":\"apply\",\"ok\":true,\"hunks_applied\":" << res.hunks_applied
              << ",\"max_offset\":" << res.max_offset
              << ",\"out_lines\":" << res.output.size() << "}\n";
    return 0;
}

// ------------------------------------------------------------- diff3 merge

struct TaggedChange {
    int lo, hi;
    int side;  // 0 = ours, 1 = theirs
    vector<string> content;
};

static vector<string> splice(const vector<string>& base, int lo, int hi,
                             const vector<TaggedChange>& picks) {
    vector<string> text;
    int pos = lo;
    for (const TaggedChange& c : picks) {
        for (; pos < c.lo; ++pos) text.push_back(base[static_cast<size_t>(pos)]);
        text.insert(text.end(), c.content.begin(), c.content.end());
        pos = c.hi;
    }
    for (; pos < hi; ++pos) text.push_back(base[static_cast<size_t>(pos)]);
    return text;
}

static void merge3_into(const vector<string>& base, const vector<string>& ours,
                        const vector<string>& theirs, vector<string>& out,
                        int& conflicts, int& convergent) {
    conflicts = 0;
    convergent = 0;
    Differ dours(base, ours);
    Differ dtheirs(base, theirs);

    vector<TaggedChange> all;
    all.reserve(dours.changes().size() + dtheirs.changes().size());
    for (const Change& c : dours.changes()) {
        TaggedChange t{c.a0, c.a1, 0, {}};
        t.content.assign(ours.begin() + c.b0, ours.begin() + c.b1);
        all.push_back(std::move(t));
    }
    for (const Change& c : dtheirs.changes()) {
        TaggedChange t{c.a0, c.a1, 1, {}};
        t.content.assign(theirs.begin() + c.b0, theirs.begin() + c.b1);
        all.push_back(std::move(t));
    }
    std::stable_sort(all.begin(), all.end(), [](const TaggedChange& x, const TaggedChange& y) {
        if (x.lo != y.lo) return x.lo < y.lo;
        return x.side < y.side;
    });

    out.clear();
    out.reserve(base.size() + 32);
    int pos = 0;
    size_t i = 0;
    while (i < all.size()) {
        // Cluster: changes connected by overlap or adjacency (touching ranges
        // interact: insertion boundaries and neighbours are conflict-prone).
        // The cluster must start no earlier than the first pending change and
        // never before already-emitted base text.
        size_t j = i;
        int lo = all[i].lo > pos ? all[i].lo : pos;
        int hi = all[i].hi > lo ? all[i].hi : lo;
        while (j + 1 < all.size() && all[j + 1].lo <= hi) {
            ++j;
            if (all[j].hi > hi) hi = all[j].hi;
        }
        while (pos < lo) out.push_back(base[static_cast<size_t>(pos++)]);

        vector<TaggedChange> ours_picks, theirs_picks;
        for (size_t k = i; k <= j; ++k) {
            if (all[k].side == 0) ours_picks.push_back(all[k]);
            else theirs_picks.push_back(all[k]);
        }
        if (theirs_picks.empty() || ours_picks.empty()) {
            // Single-sided cluster: only one branch touched this region.
            const vector<TaggedChange>& picks =
                theirs_picks.empty() ? ours_picks : theirs_picks;
            vector<string> text = splice(base, lo, hi, picks);
            out.insert(out.end(), text.begin(), text.end());
        } else {
            vector<string> ov = splice(base, lo, hi, ours_picks);
            vector<string> tv = splice(base, lo, hi, theirs_picks);
            if (ov == tv) {
                out.insert(out.end(), ov.begin(), ov.end());
                ++convergent;
            } else {
                ++conflicts;
                out.push_back("<<<<<<< OURS");
                out.insert(out.end(), ov.begin(), ov.end());
                out.push_back("=======");
                out.insert(out.end(), tv.begin(), tv.end());
                out.push_back(">>>>>>> THEIRS");
            }
        }
        pos = hi;
        i = j + 1;
    }
    while (pos < static_cast<int>(base.size())) out.push_back(base[static_cast<size_t>(pos++)]);
}

static int cmd_merge3(const string& fb, const string& fo, const string& ft,
                      const string& fout) {
    vector<string> base, ours, theirs;
    if (!read_file_lines(fb, base) || !read_file_lines(fo, ours) ||
        !read_file_lines(ft, theirs)) {
        return fail_err("INVALID");
    }
    vector<string> out;
    int conflicts = 0, convergent = 0;
    merge3_into(base, ours, theirs, out, conflicts, convergent);
    if (!write_file_lines(fout, out)) return fail_err("INVALID");
    std::cout << "{\"op\":\"merge3\",\"clean\":" << (conflicts == 0 ? "true" : "false")
              << ",\"conflicts\":" << conflicts
              << ",\"convergent_merges\":" << convergent
              << ",\"out_lines\":" << out.size() << "}\n";
    return 0;
}

// -------------------------------------------------------------------- bench

static double now_seconds() {
    using clock = std::chrono::steady_clock;
    return std::chrono::duration<double>(clock::now().time_since_epoch()).count();
}

static uint64_t hash_lines(const vector<string>& v) {
    uint64_t h = 1469598103934665603ULL;
    for (const string& s : v) {
        for (unsigned char c : s) {
            h ^= c;
            h *= 1099511628211ULL;
        }
        h ^= 0x9e3779b97f4a7c15ULL;
        h *= 1099511628211ULL;
    }
    return h;
}

static int cmd_bench() {
    const int n = 80000;
    const int edits = 1000;
    const double t0 = now_seconds();

    vector<string> base(static_cast<size_t>(n));
    for (int i = 0; i < n; ++i) base[static_cast<size_t>(i)] = "config.line." + std::to_string(i);
    vector<string> ours = base, theirs = base;
    const int half = edits / 2;
    for (int e = 0; e < half; ++e) {
        int p1 = e * 160;  // ours-only modification
        ours[static_cast<size_t>(p1)] = "ours.mod." + std::to_string(e);
        theirs[static_cast<size_t>(p1 + 20)] = "theirs.mod." + std::to_string(e);
        int p2 = e * 160 + 80;  // identical change on both sides
        ours[static_cast<size_t>(p2)] = "shared.mod." + std::to_string(e);
        theirs[static_cast<size_t>(p2)] = "shared.mod." + std::to_string(e);
    }
    const int expected_distance = 2 * edits;
    const int expected_convergent = half;
    // Independent expectation for the merged result: ours, plus every
    // theirs-only modification.
    auto expected_merge = [&]() {
        vector<string> want = ours;
        for (int e = 0; e < half; ++e) {
            int p = e * 160 + 20;
            want[static_cast<size_t>(p)] = "theirs.mod." + std::to_string(e);
        }
        return want;
    }();

    // Exact diff + patch round trip through the real apply engine.
    Differ d(base, ours);
    std::ostringstream patch;
    int hunks = 0;
    write_unified_patch(patch, base, ours, d.changes(), hunks);
    bool ok = (d.insertions() + d.deletions()) == expected_distance;
    ok = ok && hunks > 0;

    // Parse the emitted patch text back and replay it onto base.
    vector<string> patch_lines;
    {
        string text = patch.str();
        size_t start = 0;
        for (size_t p = 0; p < text.size(); ++p) {
            if (text[p] == '\n') {
                patch_lines.emplace_back(text, start, p - start);
                start = p + 1;
            }
        }
        if (start < text.size()) patch_lines.emplace_back(text, start);
    }
    ParsedPatch pp;
    if (parse_patch(patch_lines, pp) != PatchStatus::OK) ok = false;
    if (ok) {
        ApplyResult ar = apply_patch(base, true, pp);
        ok = ar.status == PatchStatus::OK &&
             hash_lines(ar.output) == hash_lines(ours);
    }

    // Three-way merge of the two independently modified variants: every
    // input region here is either ours-only, theirs-only, or converged, so a
    // clean result with the expected convergent count is required.
    vector<string> merged;
    int conflicts = 0, convergent = 0;
    merge3_into(base, ours, theirs, merged, conflicts, convergent);
    ok = ok && conflicts == 0 && convergent == expected_convergent;
    ok = ok && hash_lines(merged) == hash_lines(expected_merge);
    double seconds = now_seconds() - t0;

    struct rusage ru {};
    getrusage(RUSAGE_SELF, &ru);
    long peak_kib = ru.ru_maxrss;
#if defined(__APPLE__)
    // macOS reports ru_maxrss in bytes; normalise to KiB.
    if (peak_kib > 0 && peak_kib > (1L << 20)) peak_kib /= 1024;
#endif
    double peak_mib = static_cast<double>(peak_kib) / 1024.0;

    bool pass = ok && seconds <= 0.50 && peak_mib <= 48.0;
    std::cout << "{\"ok\":" << (pass ? "true" : "false")
              << ",\"base_lines\":" << n
              << ",\"edit_distance\":" << (d.insertions() + d.deletions())
              << ",\"hunks\":" << hunks
              << ",\"roundtrip\":" << (ok ? "true" : "false")
              << ",\"merge_conflicts\":" << conflicts
              << ",\"convergent_merges\":" << convergent
              << ",\"seconds\":" << seconds
              << ",\"peak_mib\":" << peak_mib << "}\n";
    return pass ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string cmd = argv[1];
    if (cmd == "diff" && argc == 5) return cmd_diff(argv[2], argv[3], argv[4]);
    if (cmd == "apply" && argc == 5) return cmd_apply(argv[2], argv[3], argv[4]);
    if (cmd == "merge3" && argc == 6) return cmd_merge3(argv[2], argv[3], argv[4], argv[5]);
    if (cmd == "bench" && argc == 2) return cmd_bench();
    return 2;
}
