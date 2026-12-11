#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include <pthread.h>
#if defined(__APPLE__)
#include <mach/mach.h>
#include <sys/resource.h>
#else
#include <sys/resource.h>
#endif

namespace {

constexpr double INF = std::numeric_limits<double>::infinity();
constexpr double EPS = 1e-9;

enum class Dir { Row, RowRev, Col, ColRev };
enum class Wrap { NoWrap, Wrap, WrapRev };
enum class JC { Start, End, Center, Between, Around, Evenly };
enum class Align { Stretch, Start, End, Center, Baseline };
enum class Self { Auto, Stretch, Start, End, Center, Baseline };

inline bool isHorizontal(Dir d) { return d == Dir::Row || d == Dir::RowRev; }
inline bool isReversed(Dir d) { return d == Dir::RowRev || d == Dir::ColRev; }

struct Edges { double l = 0, t = 0, r = 0, b = 0; };

struct Margins {
    double l = 0, t = 0, r = 0, b = 0;
    bool al = false, at = false, ar = false, ab = false;
};

struct Style {
    Dir dir = Dir::Row;
    Wrap wrap = Wrap::NoWrap;
    JC jc = JC::Start;
    Align ai = Align::Stretch;
    JC ac = JC::Start;
    bool acStretch = true;
    Self as = Self::Auto;
    int order = 0;
    double grow = 0;
    double shrink = 1;
    bool basisAuto = true;
    double basis = 0;
    bool wAuto = true, hAuto = true;
    double w = 0, h = 0;
    double minw = 0, minh = 0;
    double maxw = INF, maxh = INF;
    Edges pad, border;
    Margins margin;
    double rgap = 0, cgap = 0;
    double cw = 0, ch = 0;
    bool blAuto = true;
    double bl = 0;
};

struct Node {
    std::string id;
    Style s;
    int parent = -1;
    int index = 0;
    int dom = 0;
    std::vector<int> children;
    std::vector<int> sorted;
    double x = 0, y = 0, w = 0, h = 0;
    double baseline = 0;
    bool overflowMain = false;
    bool overflowCross = false;
};

inline double clampSize(double v, double mn, double mx) {
    if (mn < 0) mn = 0;
    if (std::isnan(v)) v = 0;
    if (mn > mx) mx = mn;   // min wins over max on conflict
    if (v < mn) v = mn;
    if (v > mx) v = mx;
    return v;
}



struct CacheEntry {
    double w = 0;
    double h = 0;
    bool hasBl = false;
    double bl = 0;
};

std::vector<Node> g_nodes;
int g_root = -1;
double g_viewportW = 800.0;
double g_viewportH = 600.0;
std::vector<double> g_natWidth;
std::vector<char> g_natWidthValid;
std::vector<std::vector<CacheEntry>> g_hcache;
std::vector<char> g_hBusy;

// ---------------- parsing ----------------

bool parseReal(const std::string& tok, double& out, bool allowInf) {
    if (tok.empty()) return false;
    char* end = nullptr;
    errno = 0;
    double v = std::strtod(tok.c_str(), &end);
    if (end == tok.c_str() || *end != '\0' || errno == ERANGE) return false;
    if (std::isnan(v)) return false;
    if (std::isinf(v)) {
        if (!allowInf || v < 0) return false;
        out = INF;
        return true;
    }
    out = v;
    return true;
}

bool parseNonNeg(const std::string& tok, double& out, bool allowInf = false) {
    double v;
    if (!parseReal(tok, v, allowInf)) return false;
    if (v < 0) return false;
    out = v;
    return true;
}

bool splitEdges(const std::string& val, std::string parts[4]) {
    int n = 0;
    std::size_t start = 0;
    for (;;) {
        if (n >= 4) return false;
        std::size_t p = val.find(',', start);
        if (p == std::string::npos) {
            parts[n++] = val.substr(start);
            break;
        }
        parts[n++] = val.substr(start, p - start);
        start = p + 1;
    }
    return n == 4;
}

bool parseInt32(const std::string& tok, int& out) {
    if (tok.empty()) return false;
    char* end = nullptr;
    errno = 0;
    long long v = std::strtoll(tok.c_str(), &end, 10);
    if (end == tok.c_str() || *end != '\0' || errno == ERANGE) return false;
    if (v < -2147483647LL - 1 || v > 2147483647LL) return false;
    out = static_cast<int>(v);
    return true;
}

bool parseDir(const std::string& v, Dir& o) {
    if (v == "row") o = Dir::Row;
    else if (v == "row-reverse") o = Dir::RowRev;
    else if (v == "column") o = Dir::Col;
    else if (v == "column-reverse") o = Dir::ColRev;
    else return false;
    return true;
}

bool parseWrap(const std::string& v, Wrap& o) {
    if (v == "nowrap") o = Wrap::NoWrap;
    else if (v == "wrap") o = Wrap::Wrap;
    else if (v == "wrap-reverse") o = Wrap::WrapRev;
    else return false;
    return true;
}

bool parseJC(const std::string& v, JC& o) {
    if (v == "flex-start") o = JC::Start;
    else if (v == "flex-end") o = JC::End;
    else if (v == "center") o = JC::Center;
    else if (v == "space-between") o = JC::Between;
    else if (v == "space-around") o = JC::Around;
    else if (v == "space-evenly") o = JC::Evenly;
    else return false;
    return true;
}

bool parseAlign(const std::string& v, Align& o) {
    if (v == "stretch") o = Align::Stretch;
    else if (v == "flex-start") o = Align::Start;
    else if (v == "flex-end") o = Align::End;
    else if (v == "center") o = Align::Center;
    else if (v == "baseline") o = Align::Baseline;
    else return false;
    return true;
}

bool parseSelf(const std::string& v, Self& o) {
    if (v == "auto") o = Self::Auto;
    else if (v == "stretch") o = Self::Stretch;
    else if (v == "flex-start") o = Self::Start;
    else if (v == "flex-end") o = Self::End;
    else if (v == "center") o = Self::Center;
    else if (v == "baseline") o = Self::Baseline;
    else return false;
    return true;
}

bool applyProperty(Style& s, const std::string& key, const std::string& val) {
    if (key == "dir") return parseDir(val, s.dir);
    if (key == "wrap") return parseWrap(val, s.wrap);
    if (key == "jc") return parseJC(val, s.jc);
    if (key == "ai") return parseAlign(val, s.ai);
    if (key == "ac") {
        if (val == "stretch") { s.acStretch = true; s.ac = JC::Start; return true; }
        if (!parseJC(val, s.ac)) return false;
        s.acStretch = false;
        return true;
    }
    if (key == "as") return parseSelf(val, s.as);
    if (key == "order") return parseInt32(val, s.order);
    if (key == "grow") return parseNonNeg(val, s.grow);
    if (key == "shrink") return parseNonNeg(val, s.shrink);
    if (key == "basis") {
        if (val == "auto") { s.basisAuto = true; s.basis = 0; return true; }
        if (!parseNonNeg(val, s.basis)) return false;
        s.basisAuto = false;
        return true;
    }
    if (key == "w" || key == "h") {
        bool& autoFlag = (key == "w") ? s.wAuto : s.hAuto;
        double& d = (key == "w") ? s.w : s.h;
        if (val == "auto") { autoFlag = true; d = 0; return true; }
        if (!parseNonNeg(val, d)) return false;
        autoFlag = false;
        return true;
    }
    if (key == "minw") return parseNonNeg(val, s.minw);
    if (key == "minh") return parseNonNeg(val, s.minh);
    if (key == "maxw") return parseNonNeg(val, s.maxw, true);
    if (key == "maxh") return parseNonNeg(val, s.maxh, true);
    if (key == "pad" || key == "border") {
        std::string parts[4];
        if (!splitEdges(val, parts)) return false;
        Edges e;
        if (!parseNonNeg(parts[0], e.l) || !parseNonNeg(parts[1], e.t) ||
            !parseNonNeg(parts[2], e.r) || !parseNonNeg(parts[3], e.b)) return false;
        if (key == "pad") s.pad = e; else s.border = e;
        return true;
    }
    if (key == "margin") {
        std::string parts[4];
        if (!splitEdges(val, parts)) return false;
        Margins m;
        double v[4] = {0, 0, 0, 0};
        bool a[4] = {false, false, false, false};
        for (int i = 0; i < 4; ++i) {
            if (parts[i] == "auto") { a[i] = true; continue; }
            if (!parseReal(parts[i], v[i], false)) return false;
        }
        m.l = v[0]; m.t = v[1]; m.r = v[2]; m.b = v[3];
        m.al = a[0]; m.at = a[1]; m.ar = a[2]; m.ab = a[3];
        s.margin = m;
        return true;
    }
    if (key == "rgap") return parseNonNeg(val, s.rgap);
    if (key == "cgap") return parseNonNeg(val, s.cgap);
    if (key == "cw") return parseNonNeg(val, s.cw);
    if (key == "ch") return parseNonNeg(val, s.ch);
    if (key == "bl") {
        if (val == "auto") { s.blAuto = true; s.bl = 0; return true; }
        if (!parseReal(val, s.bl, false)) return false;
        s.blAuto = false;
        return true;
    }
    return false;
}

std::vector<std::string> tokenize(const std::string& line) {
    std::vector<std::string> out;
    std::size_t i = 0;
    while (i < line.size()) {
        while (i < line.size() &&
               (line[i] == ' ' || line[i] == '\t' || line[i] == '\r')) ++i;
        if (i >= line.size()) break;
        std::size_t j = i;
        while (j < line.size() && line[j] != ' ' && line[j] != '\t' && line[j] != '\r') ++j;
        out.push_back(line.substr(i, j - i));
        i = j;
    }
    return out;
}

bool parseScript(const std::string& text) {
    g_nodes.clear();
    g_root = -1;
    std::unordered_map<std::string, int> ids;
    double vw = 800, vh = 600;
    bool viewportSeen = false;
    bool sawNode = false;
    int rootCount = 0;

    std::size_t pos = 0;
    while (pos <= text.size()) {
        std::size_t e = text.find('\n', pos);
        std::string line =
            (e == std::string::npos) ? text.substr(pos) : text.substr(pos, e - pos);
        bool last = (e == std::string::npos);
        pos = last ? text.size() + 1 : e + 1;

        std::vector<std::string> tk = tokenize(line);
        if (tk.empty()) continue;
        if (tk[0][0] == '#') continue;

        if (tk[0] == "VIEWPORT") {
            if (sawNode || viewportSeen || tk.size() != 3) return false;
            if (!parseNonNeg(tk[1], vw) || !parseNonNeg(tk[2], vh)) return false;
            viewportSeen = true;
            continue;
        }
        if (tk[0] == "NODE") {
            sawNode = true;
            if (tk.size() < 3) return false;
            const std::string& id = tk[1];
            if (id.empty() || ids.count(id)) return false;
            int idx = static_cast<int>(g_nodes.size());
            Node n;
            n.id = id;
            n.index = idx;
            n.dom = idx;
            if (tk[2] == "-") {
                n.parent = -1;
                g_root = idx;
                ++rootCount;
            } else {
                auto it = ids.find(tk[2]);
                if (it == ids.end()) return false;
                n.parent = it->second;
            }
            for (std::size_t k = 3; k < tk.size(); ++k) {
                std::size_t eq = tk[k].find('=');
                if (eq == std::string::npos || eq == 0) return false;
                std::string key = tk[k].substr(0, eq);
                std::string val = tk[k].substr(eq + 1);
                if (val.empty()) return false;
                if (!applyProperty(n.s, key, val)) return false;
            }
            ids.emplace(id, idx);
            g_nodes.push_back(std::move(n));
            continue;
        }
        return false;
    }

    if (rootCount != 1 || g_nodes.empty()) return false;

    for (int i = 0; i < static_cast<int>(g_nodes.size()); ++i) {
        int p = g_nodes[i].parent;
        if (p >= 0) g_nodes[p].children.push_back(i);
    }
    for (auto& n : g_nodes) {
        n.sorted = n.children;
        std::stable_sort(n.sorted.begin(), n.sorted.end(), [](int a, int b) {
            if (g_nodes[a].s.order != g_nodes[b].s.order)
                return g_nodes[a].s.order < g_nodes[b].s.order;
            return g_nodes[a].dom < g_nodes[b].dom;
        });
    }

    // The viewport only supplies the root's automatic width at layout time.
    g_viewportW = vw;
    g_viewportH = vh;
    return true;
}

// ---------------- layout ----------------

struct FlexOut {
    double contentMain = 0;
    double contentCross = 0;
    double firstBaseline = 0;
    bool hasBaseline = false;
    bool mainOverflow = false;
};

inline double hExtras(const Node& n) {
    return n.s.pad.l + n.s.pad.r + n.s.border.l + n.s.border.r;
}
inline double vExtras(const Node& n) {
    return n.s.pad.t + n.s.pad.b + n.s.border.t + n.s.border.b;
}
inline double wExtras(const Node& n) { return hExtras(n); }

Align effAlignOf(const Node& child, Align parentAlign) {
    switch (child.s.as) {
        case Self::Auto: return parentAlign;
        case Self::Stretch: return Align::Stretch;
        case Self::Start: return Align::Start;
        case Self::End: return Align::End;
        case Self::Center: return Align::Center;
        case Self::Baseline: return Align::Baseline;
    }
    return parentAlign;
}

void distribute(JC jc, double leftover, int count, double& offset, double& extra) {
    offset = 0;
    extra = 0;
    if (count <= 0) return;
    switch (jc) {
        case JC::Start:
            break;
        case JC::End:
            offset = leftover;
            break;
        case JC::Center:
            offset = leftover / 2.0;
            break;
        case JC::Between:
            if (leftover > EPS && count > 1) extra = leftover / (count - 1);
            break;
        case JC::Around:
            if (leftover > EPS) {
                extra = leftover / count;
                offset = extra / 2.0;
            } else {
                offset = leftover / 2.0;
            }
            break;
        case JC::Evenly:
            if (leftover > EPS) {
                extra = leftover / (count + 1);
                offset = extra;
            } else {
                offset = leftover / 2.0;
            }
            break;
    }
}

double measureNaturalWidth(int u);
double naturalHeightAtWidth(int u, double borderWidth);
void layoutNode(int u, double w, double h, double ox, double oy, bool write);
FlexOut flexCompute(int u, double innerW, double innerH, bool crossDefinite,
                    bool mainDefinite, double ox, double oy, bool write);

double measureNaturalWidth(int u) {
    if (g_natWidthValid[u]) return g_natWidth[u];
    g_natWidthValid[u] = 1;
    Node& n = g_nodes[u];
    double val;
    if (!n.s.wAuto) {
        val = n.s.w;
    } else if (n.children.empty()) {
        val = n.s.cw + wExtras(n);
    } else {
        bool horiz = isHorizontal(n.s.dir);
        if (horiz) {
            val = wExtras(n);
            int cnt = 0;
            for (int c : n.sorted) {
                const Node& ch = g_nodes[c];
                double cw = ch.s.wAuto ? measureNaturalWidth(c)
                                       : clampSize(ch.s.w, ch.s.minw, ch.s.maxw);
                double ml = ch.s.margin.al ? 0.0 : ch.s.margin.l;
                double mr = ch.s.margin.ar ? 0.0 : ch.s.margin.r;
                val += cw + ml + mr;
                ++cnt;
            }
            if (cnt > 1) val += n.s.cgap * (cnt - 1);
        } else {
            val = wExtras(n);
            double best = 0;
            for (int c : n.sorted) {
                const Node& ch = g_nodes[c];
                double cw = ch.s.wAuto ? measureNaturalWidth(c)
                                       : clampSize(ch.s.w, ch.s.minw, ch.s.maxw);
                double ml = ch.s.margin.al ? 0.0 : ch.s.margin.l;
                double mr = ch.s.margin.ar ? 0.0 : ch.s.margin.r;
                best = std::max(best, cw + ml + mr);
            }
            val += best;
        }
    }
    val = clampSize(val, n.s.minw, n.s.maxw);
    g_natWidth[u] = val;
    return val;
}

double naturalHeightAtWidth(int u, double borderWidth) {
    Node& n = g_nodes[u];
    if (!n.s.hAuto) return clampSize(n.s.h, n.s.minh, n.s.maxh);
    if (n.children.empty()) return clampSize(n.s.ch + vExtras(n), n.s.minh, n.s.maxh);

    // Re-entrent measurement can only happen through inconsistent trees
    // (cycles), which the parser rejects; still guard with a depth marker.
    if (g_hBusy[u]) return std::max(0.0, borderWidth);
    g_hBusy[u] = 1;
    struct BusyGuard {
        int idx;
        ~BusyGuard() { g_hBusy[idx] = 0; }
    } guard{u};

    auto& cache = g_hcache[u];
    for (const CacheEntry& e : cache) {
        if (std::fabs(e.w - borderWidth) <= 1e-7 * (1.0 + std::fabs(borderWidth))) {
            if (e.hasBl) n.baseline = e.bl;
            return e.h;
        }
    }

    double innerW = std::max(0.0, borderWidth - wExtras(n));
    bool horiz = isHorizontal(n.s.dir);
    FlexOut out = horiz ? flexCompute(u, innerW, 0.0, false, true, 0.0, 0.0, false)
                        : flexCompute(u, innerW, 0.0, true, false, 0.0, 0.0, false);
    double content = horiz ? out.contentCross : out.contentMain;
    double val = clampSize(content + vExtras(n), n.s.minh, n.s.maxh);
    CacheEntry e;
    e.w = borderWidth;
    e.h = val;
    if (!n.s.blAuto) {
        e.hasBl = true;
        e.bl = n.s.bl;
    } else if (horiz && out.hasBaseline) {
        e.hasBl = true;
        e.bl = n.s.border.t + n.s.pad.t + out.firstBaseline;
    }
    if (e.hasBl) n.baseline = e.bl;
    cache.push_back(e);
    return val;
}

struct Item {
    int idx = 0;
    double base = 0;
    double hyp = 0;
    double minMain = 0;
    double maxMain = INF;
    double mainM = 0;    // fixed main-axis margins (0 when auto present)
    double crossM = 0;
    bool mAutoS = false, mAutoE = false;
    bool cAutoS = false, cAutoE = false;
    double grow = 0, shrink = 1;
    double size = 0;
    double crossSize = 0;
    double marginStartMain = 0, marginEndMain = 0;
    double marginStartCross = 0, marginEndCross = 0;
    double lineStart = 0;
    bool crossAuto = true;
    double minCross = 0, maxCross = INF;
    double borderW = 0, borderH = 0;
    bool stretchable = false;
    Align align = Align::Stretch;
    double itemBaseline = 0;
};

struct LineSpan {
    int begin = 0;
    int end = 0;
    double cross = 0;
    double ascent = 0;
    double avail = 0;
    bool hasBaseline = false;
};

double baselineOfChild(const Node& c, double mainSize, double crossSize) {
    if (!c.s.blAuto) return c.s.bl;
    if (c.children.empty()) return crossSize;
    if (isHorizontal(c.s.dir)) {
        naturalHeightAtWidth(c.index, mainSize);
        Node& ref = g_nodes[c.index];
        if (ref.baseline > 0 && ref.baseline <= crossSize + 1e-6) return ref.baseline;
    }
    return crossSize;
}

FlexOut flexCompute(int u, double innerW, double innerH, bool crossDefinite,
                    bool mainDefinite, double ox, double oy, bool write) {
    std::vector<Item> items;
    std::vector<std::vector<int>> lineLists;
    std::vector<LineSpan> lines;
    std::vector<unsigned char> frozenMask;

    Node& n = g_nodes[u];
    const Style& st = n.s;
    const bool horiz = isHorizontal(st.dir);
    const bool rev = isReversed(st.dir);
    const bool wrapRev = (st.wrap == Wrap::WrapRev);
    const int cnt = static_cast<int>(n.sorted.size());
    FlexOut res;
    if (cnt == 0) return res;

    const double baseX = write ? (ox + st.border.l + st.pad.l) : 0.0;
    const double baseY = write ? (oy + st.border.t + st.pad.t) : 0.0;
    const double availMain = mainDefinite ? (horiz ? innerW : innerH) : 0.0;
    const double mainGap = horiz ? st.cgap : st.rgap;
    const double crossGap = horiz ? st.rgap : st.cgap;

    items.resize(cnt);
    for (int i = 0; i < cnt; ++i) {
        int c = n.sorted[i];
        const Style& cs = g_nodes[c].s;
        Item& it = items[i];
        it = Item{};
        it.idx = c;
        it.grow = cs.grow;
        it.shrink = cs.shrink;

        bool crossAuto = horiz ? cs.hAuto : cs.wAuto;
        double crossFixed = horiz ? cs.h : cs.w;
        bool mainAuto = horiz ? cs.wAuto : cs.hAuto;
        double mainFixed = horiz ? cs.w : cs.h;
        it.crossAuto = crossAuto;

        if (horiz) {
            it.cAutoS = cs.margin.t;
            it.cAutoE = cs.margin.b;
            it.mAutoS = cs.margin.al;
            it.mAutoE = cs.margin.ar;
            it.marginStartCross = cs.margin.t;
            it.marginEndCross = cs.margin.b;
            it.marginStartMain = cs.margin.al ? 0.0 : cs.margin.l;
            it.marginEndMain = cs.margin.ar ? 0.0 : cs.margin.r;
        } else {
            it.cAutoS = cs.margin.l;
            it.cAutoE = cs.margin.r;
            it.mAutoS = cs.margin.at;
            it.mAutoE = cs.margin.ab;
            it.marginStartCross = cs.margin.l;
            it.marginEndCross = cs.margin.r;
            it.marginStartMain = cs.margin.at ? 0.0 : cs.margin.t;
            it.marginEndMain = cs.margin.ab ? 0.0 : cs.margin.b;
        }
        it.mainM = it.marginStartMain + it.marginEndMain;
        it.crossM = it.marginStartCross + it.marginEndCross;
        it.align = effAlignOf(g_nodes[c], st.ai);

        double base;
        if (!cs.basisAuto) {
            base = cs.basis;
        } else if (horiz) {
            base = mainAuto ? measureNaturalWidth(c) : clampSize(mainFixed, cs.minw, cs.maxw);
        } else {
            double cw;
            if (!crossAuto) {
                cw = clampSize(crossFixed, cs.minw, cs.maxw);
            } else if (crossDefinite && st.wrap == Wrap::NoWrap && !it.cAutoS && !it.cAutoE &&
                       it.align == Align::Stretch) {
                // Stretched inside a nowrap column: wrap the child's own
                // content at the definite stretched width.
                cw = std::max(0.0, innerW - it.crossM);
            } else {
                cw = measureNaturalWidth(c);
            }
            base = naturalHeightAtWidth(c, cw);
        }

        it.minMain = horiz ? cs.minw : cs.minh;
        it.maxMain = horiz ? cs.maxw : cs.maxh;
        if (it.maxMain < it.minMain) it.maxMain = it.minMain;
        it.minCross = horiz ? cs.minh : cs.minw;
        it.maxCross = horiz ? cs.maxh : cs.maxw;
        if (it.maxCross < it.minCross) it.maxCross = it.minCross;

        it.base = base;
        it.hyp = clampSize(base, it.minMain, it.maxMain);
        if (!crossAuto) it.crossSize = clampSize(crossFixed, it.minCross, it.maxCross);
        it.align = effAlignOf(g_nodes[c], st.ai);
    }

    // ---- line breaking ----
    lineLists.clear();
    if (st.wrap == Wrap::NoWrap || !mainDefinite) {
        std::vector<int> only;
        only.reserve(cnt);
        for (int i = 0; i < cnt; ++i) only.push_back(i);
        lineLists.push_back(std::move(only));
    } else {
        double used = 0.0;
        bool first = true;
        std::vector<int> cur;
        for (int i = 0; i < cnt; ++i) {
            const Item& it = items[i];
            double outer = it.hyp + it.mainM;
            if (!first && used + mainGap + outer > availMain + 1e-7) {
                lineLists.push_back(std::move(cur));
                cur.clear();
                used = 0.0;
                first = true;
            }
            if (!first) used += mainGap;
            used += outer;
            cur.push_back(i);
            first = false;
        }
        if (!cur.empty()) lineLists.push_back(std::move(cur));
    }

    const int nlines = static_cast<int>(lineLists.size());
    lines.assign(nlines, LineSpan{});
    frozenMask.assign(cnt, 0);
    double contentMainMax = 0.0;
    double contentCrossSum = 0.0;
    double firstLineAscent = 0.0;
    bool firstLineHasBaseline = false;
    bool overflow = false;

    for (int li = 0; li < nlines; ++li) {
        const std::vector<int>& lineItems = lineLists[li];
        const int lc = static_cast<int>(lineItems.size());
        double sumHyp = 0.0;
        for (int k = 0; k < lc; ++k) sumHyp += items[lineItems[k]].hyp + items[lineItems[k]].mainM;
        if (lc > 1) sumHyp += mainGap * (lc - 1);
        double freeSpace = mainDefinite ? availMain - sumHyp : 0.0;
        if (freeSpace < -1e-7) overflow = true;
        const double initialFree = freeSpace;

        for (int k = 0; k < lc; ++k) {
            int ii = lineItems[k];
            Item& it = items[ii];
            it.size = it.hyp;
            frozenMask[ii] = 0;
            if (freeSpace > 0) {
                // Grow: items with no grow factor, or whose base size already
                // exceeds their clamped hypothetical size, are frozen.
                if (it.grow <= EPS || it.base > it.hyp + EPS) frozenMask[ii] = 1;
            } else if (freeSpace < 0) {
                // Shrink: items with no shrink factor, or whose base size is
                // already below their clamped hypothetical size, are frozen.
                if (it.shrink <= EPS || it.base < it.hyp - EPS) frozenMask[ii] = 1;
            } else {
                frozenMask[ii] = 1;
            }
        }

        if (mainDefinite && std::fabs(freeSpace) > EPS) {
            std::vector<char> grewMask(lc, 0), shrankMask(lc, 0);
            for (int iter = 0; iter < lc * 4 + 8; ++iter) {
                double available = availMain;
                int unfrozen = 0;
                double factorSum = 0.0;
                for (int k = 0; k < lc; ++k) {
                    int ii = lineItems[k];
                    Item& it = items[ii];
                    available -= (frozenMask[ii] ? it.size : it.base) + it.mainM;
                    if (!frozenMask[ii]) {
                        ++unfrozen;
                        factorSum += (freeSpace > 0) ? it.grow : it.shrink * it.base;
                    }
                }
                // Subtract the gaps that separate this line's items.
                if (lc > 1) available -= mainGap * (lc - 1);
                if (unfrozen == 0) break;

                // If the unfrozen factors sum to less than one, scale the
                // remaining space down instead of handing it all out.
                double distributed = available;
                if (freeSpace > 0 && factorSum < 1.0)
                    distributed = std::min(available, initialFree * factorSum);

                double totalViolation = 0.0;
                for (int j = 0; j < lc; ++j) {
                    int ii = lineItems[j];
                    Item& it = items[ii];
                    if (frozenMask[ii]) continue;
                    double factor = (freeSpace > 0) ? it.grow : it.shrink * it.base;
                    double delta = factorSum > 0 ? distributed * (factor / factorSum) : 0.0;
                    double target = it.base + delta;
                    double clamped = clampSize(target, it.minMain, it.maxMain);
                    it.size = clamped;
                    grewMask[j] = (clamped > target + 1e-9) ? 1 : 0;
                    shrankMask[j] = (clamped < target - 1e-9) ? 1 : 0;
                    totalViolation += clamped - target;
                }

                if (std::fabs(totalViolation) <= 1e-9) {
                    for (int k = 0; k < lc; ++k) frozenMask[lineItems[k]] = 1;
                    break;
                }
                bool froze = false;
                for (int k = 0; k < lc; ++k) {
                    int ii = lineItems[k];
                    if (frozenMask[ii]) continue;
                    if (totalViolation > 0 && grewMask[k]) { frozenMask[ii] = 1; froze = true; }
                    if (totalViolation < 0 && shrankMask[k]) { frozenMask[ii] = 1; froze = true; }
                }
                if (!froze) break;
            }
            for (int k = 0; k < lc; ++k) {
                Item& it = items[lineItems[k]];
                it.size = clampSize(it.size, it.minMain, it.maxMain);
            }
        }

        // Cross sizes for auto items (depends on resolved main size).
        double content = 0.0;
        for (int k = 0; k < lc; ++k) {
            Item& it = items[lineItems[k]];
            if (it.crossAuto) {
                double cs = horiz ? naturalHeightAtWidth(it.idx, it.size)
                                  : measureNaturalWidth(it.idx);
                it.crossSize = clampSize(cs, it.minCross, it.maxCross);
            }
            content += it.size + it.mainM;
        }
        if (lc > 1) content += mainGap * (lc - 1);
        contentMainMax = std::max(contentMainMax, content);

        // Main-axis placement.
        double autoCount = 0.0;
        for (int k = 0; k < lc; ++k) {
            const Item& it = items[lineItems[k]];
            autoCount += (it.mAutoS ? 1.0 : 0.0) + (it.mAutoE ? 1.0 : 0.0);
        }
        double availPos = mainDefinite ? availMain : content;
        double leftover = availPos - content;
        double offset = 0.0, extra = 0.0, autoShare = 0.0;
        if (autoCount > 0 && leftover > EPS) {
            autoShare = leftover / autoCount;
        } else {
            distribute(st.jc, leftover, lc, offset, extra);
        }

        double pos = offset;
        for (int k = 0; k < lc; ++k) {
            Item& it = items[lineItems[k]];
            if (it.mAutoS) it.marginStartMain = autoShare;
            if (it.mAutoE) it.marginEndMain = autoShare;
            it.lineStart = pos;    // outer-box start along the main axis
            pos += it.marginStartMain + it.size + it.marginEndMain;
            if (k + 1 < lc) pos += mainGap + extra;
        }

        // Line cross size.
        double maxAscent = 0.0, maxDescent = 0.0, maxOuter = 0.0;
        bool baselineLine = false;
        for (int k = 0; k < lc; ++k) {
            Item& it = items[lineItems[k]];
            double outer = it.crossM + it.crossSize;
            if (horiz && it.align == Align::Baseline) {
                double bl = baselineOfChild(g_nodes[it.idx], it.size, it.crossSize);
                it.itemBaseline = bl;
                maxAscent = std::max(maxAscent, it.marginStartCross + bl);
                maxDescent = std::max(maxDescent, it.marginEndCross + it.crossSize - bl);
                baselineLine = true;
            } else {
                maxOuter = std::max(maxOuter, outer);
            }
        }
        double lineCross = maxOuter;
        if (baselineLine) lineCross = std::max(lineCross, maxAscent + maxDescent);
        if (crossDefinite) {
            double shell = horiz ? innerH : innerW;
            if (lineCross > shell) lineCross = shell;
        }
        lines[li].begin = lineItems.front();
        lines[li].end = lineItems.back();
        lines[li].hasBaseline = baselineLine;
        lines[li].ascent = maxAscent;
        lines[li].avail = availPos;
        lines[li].cross = lineCross;
        contentCrossSum += lineCross;
        if (li == 0) {
            firstLineHasBaseline = baselineLine;
            firstLineAscent = maxAscent;
        }
    }
    if (nlines > 1) contentCrossSum += crossGap * (nlines - 1);

    // Single-line containers with a definite cross size always fill it.
    double availCross = crossDefinite ? (horiz ? innerH : innerW) : contentCrossSum;
    if (nlines == 1 && crossDefinite && st.wrap == Wrap::NoWrap) {
        lines[0].cross = availCross;
        contentCrossSum = availCross;
    }

    // When the resolved content is larger than the container, cross-axis
    // alignment falls back to the overflow-safe default (safety alignment).
    bool crossOverflow = crossDefinite && contentCrossSum > availCross + 1e-7;
    JC acEff = st.ac;
    if (crossOverflow) switch (acEff) {
        case JC::Between: acEff = JC::Start; break;
        case JC::Around:
        case JC::Evenly: acEff = JC::Center; break;
        default: break;
    }

    // ---- align-content ----
    double crossLeft = availCross - contentCrossSum;
    double crossOffset = 0.0, crossExtra = 0.0;
    bool stretchLines = false;
    if (st.acStretch) {
        if (crossLeft > EPS && contentCrossSum > EPS) stretchLines = true;
    } else {
        distribute(acEff, crossLeft, nlines, crossOffset, crossExtra);
    }

    // ---- position ----
    double linePos = crossOffset;
    for (int li = 0; li < nlines; ++li) {
        LineSpan& ls = lines[li];
        double lineCross = ls.cross;
        if (stretchLines) lineCross = ls.cross + crossLeft / static_cast<double>(nlines);
        for (int k = ls.begin; k <= ls.end; ++k) {
            Item& it = items[k];
            double crossSize = it.crossSize;
            if (it.align == Align::Stretch && it.crossAuto && !it.cAutoS && !it.cAutoE) {
                crossSize = clampSize(lineCross - it.crossM, it.minCross, it.maxCross);
            }
            double outer = crossSize + it.crossM;
            double borderPos;
            if (it.cAutoS || it.cAutoE) {
                if (it.align == Align::Stretch && it.crossAuto) {
                    borderPos = it.marginStartCross;
                } else {
                    double rem = lineCross - outer;
                    double addS = 0.0;
                    if (rem > 0) {
                        if (it.cAutoS && it.cAutoE) addS = rem / 2.0;
                        else if (it.cAutoS) addS = rem;
                    }
                    borderPos = it.marginStartCross + addS;
                }
            } else if (it.align == Align::Baseline && horiz) {
                borderPos = ls.ascent - it.itemBaseline;
            } else {
                double rem = lineCross - outer;
                switch (it.align) {
                    case Align::Start:
                    case Align::Stretch:
                        borderPos = it.marginStartCross;
                        break;
                    case Align::End:
                        borderPos = it.marginStartCross + rem;
                        break;
                    case Align::Center:
                        borderPos = it.marginStartCross + rem / 2.0;
                        break;
                    default:
                        borderPos = it.marginStartCross;
                        break;
                }
            }

            double outerExtent = it.marginStartMain + it.size + it.marginEndMain;
            double borderMain;
            if (rev) borderMain = ls.avail - it.lineStart - outerExtent + it.marginStartMain;
            else borderMain = it.lineStart + it.marginStartMain;

            // Cross placement happens in the logical (non-mirrored) order and
            // wrap-reverse mirrors the whole outer box, which also flips the
            // start/end alignment direction.
            double outerCrossStart = linePos + (borderPos - it.marginStartCross);
            double borderCross;
            if (wrapRev) {
                double outerExtentCross = crossSize + it.crossM;
                double mirrored = availCross - outerCrossStart - outerExtentCross;
                borderCross = mirrored + it.marginStartCross;
            } else {
                borderCross = linePos + borderPos;
            }

            // Keep items inside the padding box (a stretched item may have
            // been clamped up to its min size).
            if (crossDefinite && !wrapRev) {
                if (borderCross < -1e-7) borderCross = 0.0;
                double limit = availCross - crossSize;
                if (borderCross > limit && crossSize <= availCross + 1e-7) borderCross = limit;
            }

            double x, y, w, h;
            if (horiz) {
                x = borderMain; y = borderCross; w = it.size; h = crossSize;
            } else {
                x = borderCross; y = borderMain; w = crossSize; h = it.size;
            }
            if (write) layoutNode(it.idx, w, h, baseX + x, baseY + y, true);
        }
        if (li + 1 < nlines) linePos += lineCross + crossGap + (stretchLines ? 0.0 : crossExtra);
    }

    res.contentMain = contentMainMax;
    res.contentCross = contentCrossSum;
    res.hasBaseline = firstLineHasBaseline;
    res.firstBaseline = firstLineAscent;
    res.mainOverflow = overflow;
    n.overflowMain = mainDefinite && contentMainMax > availMain + 1e-7;
    n.overflowCross = crossDefinite && contentCrossSum > availCross + 1e-7;
    return res;
}


void layoutNode(int u, double w, double h, double ox, double oy, bool write) {
    Node& n = g_nodes[u];
    const Style& st = n.s;
    if (write) {
        n.x = ox;
        n.y = oy;
        n.w = w;
        n.h = h;
    }
    double innerW = std::max(0.0, w - hExtras(n));
    double innerH = std::max(0.0, h - vExtras(n));
    n.baseline = n.s.blAuto ? 0.0 : n.s.bl;
    if (n.sorted.empty()) {
        n.overflowMain = n.overflowCross = false;
        if (n.s.blAuto) n.baseline = h;
        return;
    }
    // layoutNode always receives a resolved border box, so both axes are
    // definite for the flex algorithm at this point.
    FlexOut out = flexCompute(u, innerW, innerH, true, true, ox, oy, write);
    if (n.s.blAuto) {
        // Horizontal containers report the shared baseline of their first
        // line plus the top border/padding; others use their border-box height.
        if (isHorizontal(st.dir) && out.hasBaseline)
            n.baseline = st.border.t + st.pad.t + out.firstBaseline;
        else
            n.baseline = h;
    }
}

void layoutRoot() {
    Node& r = g_nodes[g_root];
    double w = r.s.wAuto ? g_viewportW : r.s.w;
    w = clampSize(w, r.s.minw, r.s.maxw);
    double h = r.s.hAuto ? naturalHeightAtWidth(g_root, w) : clampSize(r.s.h, r.s.minh, r.s.maxh);
    layoutNode(g_root, w, h, 0.0, 0.0, true);
}

void resetLayoutMemory() {
    int n = static_cast<int>(g_nodes.size());
    g_natWidth.assign(n, 0.0);
    g_natWidthValid.assign(n, 0);
    g_hcache.assign(n, {});
    g_hBusy.assign(n, 0);
}

// ---------------- output / cli ----------------

uint64_t mixHash(uint64_t h, uint64_t v) {
    h ^= v + 0x9e3779b97f4a7c15ULL + (h << 6) + (h >> 2);
    return h;
}

struct OutBuf {
    std::string s;
    void reserve(std::size_t n) { s.reserve(n); }
    void put(const char* p) { s.append(p); }
    void put(char c) { s.push_back(c); }
    void num(double v) {
        if (!std::isfinite(v)) v = 0.0;
        char buf[64];
        std::snprintf(buf, sizeof(buf), "%.4f", v);
        s.append(buf);
    }
    void integer(long long v) {
        char buf[32];
        std::snprintf(buf, sizeof(buf), "%lld", v);
        s.append(buf);
    }
    void str(const std::string& v) {
        s.push_back('"');
        for (char c : v) {
            unsigned char uc = static_cast<unsigned char>(c);
            if (c == '"' || c == '\\') { s.push_back('\\'); s.push_back(c); }
            else if (uc < 0x20) {
                char e[8];
                std::snprintf(e, sizeof(e), "\\u%04x", uc);
                s.append(e);
            } else s.push_back(c);
        }
        s.push_back('"');
    }
};

void failInvalid() {
    std::fputs("{\"ok\":false,\"error\":\"INVALID\"}\n", stdout);
}

std::string readFile(const char* path, bool& ok) {
    ok = false;
    FILE* f = std::fopen(path, "rb");
    if (!f) return {};
    std::string data;
    char buf[65536];
    std::size_t got;
    while ((got = std::fread(buf, 1, sizeof(buf), f)) > 0) data.append(buf, got);
    bool err = std::ferror(f) != 0;
    std::fclose(f);
    if (err) return {};
    ok = true;
    return data;
}

int runLayoutCommand(const char* path) {
    bool ok = false;
    std::string text = readFile(path, ok);
    if (!ok) { failInvalid(); return 1; }
    if (!parseScript(text)) { failInvalid(); return 1; }
    resetLayoutMemory();
    layoutRoot();

    std::vector<int> order(g_nodes.size());
    for (int i = 0; i < static_cast<int>(g_nodes.size()); ++i) order[i] = i;
    std::sort(order.begin(), order.end(), [](int a, int b) {
        return g_nodes[a].id < g_nodes[b].id;
    });

    uint64_t hash = 0xcbf29ce484222325ULL;
    OutBuf out;
    out.reserve(g_nodes.size() * 96 + 128);
    out.put("{\"ok\":true,\"node_count\":");
    out.integer(static_cast<long long>(g_nodes.size()));
    out.put(",\"checksum\":\"");
    std::string body;
    body.reserve(g_nodes.size() * 96 + 64);
    OutBuf nb;
    nb.reserve(g_nodes.size() * 96 + 64);
    for (std::size_t k = 0; k < order.size(); ++k) {
        const Node& nd = g_nodes[order[k]];
        if (k) nb.put(',');
        nb.put("{\"id\":");
        nb.str(nd.id);
        nb.put(",\"x\":"); nb.num(nd.x);
        nb.put(",\"y\":"); nb.num(nd.y);
        nb.put(",\"w\":"); nb.num(nd.w);
        nb.put(",\"h\":"); nb.num(nd.h);
        nb.put(",\"baseline\":"); nb.num(nd.baseline);
        nb.put('}');
        auto q = [](double v) -> long long {
            if (!std::isfinite(v)) return 0;
            return static_cast<long long>(std::llround(v * 10000.0));
        };
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.x)));
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.y)));
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.w)));
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.h)));
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.baseline)));
        uint64_t ih = 1469598103934665603ULL;
        for (char c : nd.id) { ih ^= static_cast<unsigned char>(c); ih *= 1099511628211ULL; }
        hash = mixHash(hash, ih);
    }
    char hexes[32];
    std::snprintf(hexes, sizeof(hexes), "%016llx", static_cast<unsigned long long>(hash));
    out.put(hexes);
    out.put("\",\"nodes\":[");
    out.s += nb.s;
    out.put("]}\n");
    std::fwrite(out.s.data(), 1, out.s.size(), stdout);
    std::fflush(stdout);
    return 0;
}

// ---------------- benchmark ----------------

uint64_t checksumAll() {
    uint64_t hash = 0xcbf29ce484222325ULL;
    auto q = [](double v) -> long long {
        if (!std::isfinite(v)) return 0;
        return static_cast<long long>(std::llround(v * 10000.0));
    };
    for (const Node& nd : g_nodes) {
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.x)));
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.y)));
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.w)));
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.h)));
        hash = mixHash(hash, static_cast<uint64_t>(q(nd.baseline)));
    }
    return hash;
}

struct Rng {
    uint64_t s;
    explicit Rng(uint64_t seed) : s(seed) {}
    uint32_t next() {
        s ^= s << 13;
        s ^= s >> 7;
        s ^= s << 17;
        return static_cast<uint32_t>(s >> 16);
    }
    double range(double a, double b) { return a + (b - a) * (next() % 100000) / 100000.0; }
    int irange(int a, int b) { return a + static_cast<int>(next() % static_cast<uint32_t>(b - a + 1)); }
};

bool finiteLayout() {
    for (const Node& n : g_nodes) {
        if (!std::isfinite(n.x) || !std::isfinite(n.y) || !std::isfinite(n.w) ||
            !std::isfinite(n.h) || !std::isfinite(n.baseline)) {
            return false;
        }
        if (n.w < -1e-6 || n.h < -1e-6) return false;
        if (n.w < n.s.minw - 1e-3 || n.h < n.s.minh - 1e-3) return false;
        if (n.w > n.s.maxw + 1e-3 || n.h > n.s.maxh + 1e-3) return false;
    }
    return true;
}

bool containmentCheck() {
    const double tol = 2e-3;
    for (const Node& p : g_nodes) {
        if (p.sorted.empty()) continue;
        double pl = p.x + p.s.border.l + p.s.pad.l;
        double pt = p.y + p.s.border.t + p.s.pad.t;
        double pr = p.x + p.w - p.s.border.r - p.s.pad.r;
        double pb = p.y + p.h - p.s.border.b - p.s.pad.b;
        double prevMainEnd = -INF;
        bool firstItem = true;
        for (int ci : p.sorted) {
            const Node& c = g_nodes[ci];
            // Only require containment when the parent is not overflowing.
            if (c.w > pr - pl + tol || c.h > pb - pt + tol) continue;
            if (p.overflowMain || p.overflowCross) continue;
            if (c.x < pl - tol - std::max(0.0, -c.s.margin.l)) return false;
            if (c.y < pt - tol - std::max(0.0, -c.s.margin.t)) return false;

            bool horiz = isHorizontal(p.s.dir);
            double start = horiz ? c.x : c.y;
            double extent = horiz ? c.w : c.h;
            double leadMargin = horiz ? c.s.margin.l : c.s.margin.t;
            double trailMargin = horiz ? c.s.margin.r : c.s.margin.b;
            bool marginsNonNeg = c.s.margin.l >= 0 && c.s.margin.r >= 0 &&
                                 c.s.margin.t >= 0 && c.s.margin.b >= 0 &&
                                 !c.s.margin.al && !c.s.margin.ar &&
                                 !c.s.margin.at && !c.s.margin.ab;
            bool rev = isReversed(p.s.dir);
            if (p.s.wrap == Wrap::NoWrap && marginsNonNeg) {
                if (!rev) {
                    if (!firstItem && start + tol < prevMainEnd) return false;
                    prevMainEnd = start + extent + trailMargin;
                } else {
                    double outerEnd = start + extent + trailMargin;
                    if (!firstItem && outerEnd - tol > prevMainEnd) return false;
                    prevMainEnd = start - leadMargin;
                }
                firstItem = false;
            }
        }
    }
    return true;
}

int makeNode(const char* id, int parent, const Style& st) {
    int idx = static_cast<int>(g_nodes.size());
    Node n;
    n.id = id;
    n.s = st;
    n.parent = parent;
    n.index = idx;
    n.dom = idx;
    g_nodes.push_back(std::move(n));
    if (parent >= 0) g_nodes[parent].children.push_back(idx);
    return idx;
}

void buildSortedOrders() {
    for (auto& n : g_nodes) {
        n.sorted = n.children;
        std::stable_sort(n.sorted.begin(), n.sorted.end(), [](int a, int b) {
            if (g_nodes[a].s.order != g_nodes[b].s.order)
                return g_nodes[a].s.order < g_nodes[b].s.order;
            return g_nodes[a].dom < g_nodes[b].dom;
        });
    }
}

bool runBench() {
    using Clock = std::chrono::steady_clock;
    const int kGroups = 4;
    const int kSections = 10;
    const int kLeaves = 300;

    auto start = Clock::now();
    g_nodes.clear();
    g_root = -1;

    {
        Style rs;
        rs.dir = Dir::Row;
        rs.wrap = Wrap::NoWrap;
        rs.jc = JC::Start;
        rs.ai = Align::Start;
        g_root = makeNode("root", -1, rs);
    }

    Rng rng(0x9e3779b97f4a7c15ULL);
    char idbuf[64];
    std::vector<int> groups;
    for (int g = 0; g < kGroups; ++g) {
        Style gs;
        gs.dir = (g % 2 == 0) ? Dir::Row : Dir::Col;
        gs.ai = Align::Stretch;
        gs.jc = JC::Start;
        gs.grow = 1.0;
        gs.shrink = 0.0;
        gs.basisAuto = false;
        gs.basis = 0.0;
        gs.pad.l = 2;
        gs.pad.t = 2;
        gs.pad.r = 2;
        gs.pad.b = 2;
        std::snprintf(idbuf, sizeof(idbuf), "g%d", g);
        groups.push_back(makeNode(idbuf, g_root, gs));
    }

    std::vector<int> sections;
    for (std::size_t g = 0; g < groups.size(); ++g) {
        for (int s = 0; s < kSections; ++s) {
            Style ss;
            ss.dir = static_cast<Dir>(rng.irange(0, 3));
            ss.wrap = (s % 4 == 0) ? Wrap::Wrap : static_cast<Wrap>(rng.irange(0, 2));
            ss.jc = static_cast<JC>(rng.irange(0, 5));
            ss.ai = (rng.irange(0, 4) == 0) ? Align::Baseline
                                            : static_cast<Align>(rng.irange(0, 4));
            ss.ac = static_cast<JC>(rng.irange(0, 5));
            ss.acStretch = (rng.irange(0, 1) == 0);
            ss.rgap = rng.range(0, 6);
            ss.cgap = rng.range(0, 6);
            ss.pad.l = rng.range(0, 3);
            ss.pad.t = rng.range(0, 3);
            ss.pad.r = rng.range(0, 3);
            ss.pad.b = rng.range(0, 3);
            ss.border.l = 1;
            ss.border.t = 1;
            ss.border.r = 1;
            ss.border.b = 1;
            // Some sections keep their natural size (nested auto height),
            // the rest split the remaining main-axis space by grow.
            if (s % 3 == 0) {
                ss.grow = 0.0;
                ss.shrink = 1.0;
                ss.basisAuto = true;
                ss.minw = rng.range(0, 20);
                ss.minh = rng.range(0, 10);
            } else {
                ss.grow = 1.0;
                ss.shrink = 0.0;
                ss.basisAuto = false;
                ss.basis = 0.0;
                ss.minw = 0;
                ss.minh = 0;
            }
            std::snprintf(idbuf, sizeof(idbuf), "s%zu_%d", g, s);
            sections.push_back(makeNode(idbuf, groups[g], ss));
        }
    }

    // Nested auto-size panels inside the first section of every group so the
    // bench exercises multi-level stretch / auto-height reflow.
    for (std::size_t g = 0; g < groups.size(); ++g) {
        int host = sections[g * kSections];
        for (int p = 0; p < 3; ++p) {
            Style ps;
            ps.dir = (p % 2 == 0) ? Dir::Row : Dir::Col;
            ps.wrap = (p == 2) ? Wrap::Wrap : Wrap::NoWrap;
            ps.ai = (p == 0) ? Align::Baseline : Align::Stretch;
            ps.jc = static_cast<JC>(rng.irange(0, 5));
            ps.rgap = rng.range(0, 4);
            ps.cgap = rng.range(0, 4);
            ps.basisAuto = true;
            ps.grow = (p == 1) ? 1.0 : 0.0;
            ps.pad.l = 1;
            ps.pad.r = 1;
            std::snprintf(idbuf, sizeof(idbuf), "panel%zu_%d", g, p);
            int pi = makeNode(idbuf, host, ps);
            for (int q = 0; q < 40; ++q) {
                Style qs;
                qs.cw = rng.range(8, 24);
                qs.ch = rng.range(8, 22);
                qs.basisAuto = true;
                qs.blAuto = false;
                qs.bl = rng.range(1, 12);
                qs.minw = 0;
                qs.maxw = rng.range(40, 90);
                std::snprintf(idbuf, sizeof(idbuf), "pn%zu_%d_%d", g, p, q);
                makeNode(idbuf, pi, qs);
            }
        }
    }

    // Leaves.
    for (std::size_t si = 0; si < sections.size(); ++si) {
        int sec = sections[si];
        for (int l = 0; l < kLeaves; ++l) {
            Style ls;
            ls.cw = rng.range(18, 46);
            ls.ch = rng.range(12, 34);
            ls.order = (rng.irange(0, 7) == 0) ? rng.irange(-6, 6) : 0;
            ls.grow = (rng.irange(0, 3) == 0) ? rng.range(0, 2) : 0.0;
            ls.shrink = (rng.irange(0, 3) == 0) ? rng.range(0, 2) : 1.0;
            ls.minw = rng.range(0, 10);
            ls.maxw = rng.range(60, 200);
            ls.minh = rng.range(0, 8);
            ls.maxh = rng.range(120, 260);
            if (rng.irange(0, 9) == 0) ls.maxw = 12;  // force min>max conflicts
            ls.basisAuto = true;
            ls.blAuto = (rng.irange(0, 2) != 0);
            ls.bl = rng.range(2, 20);
            if (rng.irange(0, 6) == 0) {
                ls.margin.l = 0;
                ls.margin.al = true;
            }
            if (rng.irange(0, 6) == 0) ls.margin.t = rng.range(1, 4);
            if (rng.irange(0, 6) == 0) ls.margin.b = rng.range(1, 4);
            std::snprintf(idbuf, sizeof(idbuf), "n%zu_%d", si, l);
            makeNode(idbuf, sec, ls);
        }
    }

    int total = static_cast<int>(g_nodes.size());

    if (total < 12000) return false;

    buildSortedOrders();

    bool allOk = true;
    uint64_t checksums[2] = {0, 0};
    const double widths[2] = {1280.0, 640.0};
    for (int pass = 0; pass < 2; ++pass) {
        g_viewportW = widths[pass];
        g_viewportH = 900.0;
        resetLayoutMemory();
        layoutRoot();
        if (!finiteLayout()) allOk = false;
        if (!containmentCheck()) allOk = false;
        checksums[pass] = checksumAll();
        // The two breakpoints must produce genuinely different geometry.
        if (pass == 1 && checksums[1] == checksums[0]) allOk = false;
        // Layout must be a pure function of the tree + viewport.
        resetLayoutMemory();
        layoutRoot();
        if (checksumAll() != checksums[pass]) allOk = false;
    }

    auto end = Clock::now();
    double seconds = std::chrono::duration<double>(end - start).count();

    // Peak RSS.
    uint64_t peak = 0;
#if defined(__APPLE__)
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0) peak = static_cast<uint64_t>(ru.ru_maxrss);
#else
    struct rusage ru;
    if (getrusage(RUSAGE_SELF, &ru) == 0) peak = static_cast<uint64_t>(ru.ru_maxrss) * 1024ULL;
#endif

    bool ok = allOk;
    char hexbuf[32];
    uint64_t combined = mixHash(checksums[0], checksums[1]);
    std::snprintf(hexbuf, sizeof(hexbuf), "%016llx",
                  static_cast<unsigned long long>(combined));
    char out[512];
    std::snprintf(out, sizeof(out),
                  "{\"ok\":%s,\"nodes\":%d,\"passes\":2,\"checksum\":\"%s\","
                  "\"seconds\":%.6f,\"peak_rss_bytes\":%llu}\n",
                  ok ? "true" : "false", static_cast<int>(g_nodes.size()), hexbuf,
                  seconds, static_cast<unsigned long long>(peak));
    std::fputs(out, stdout);
    std::fflush(stdout);
    return ok;
}

} // namespace

namespace {

struct CommandJob {
    int argc = 0;
    char** argv = nullptr;
    int rc = 1;
};

void* commandThread(void* arg) {
    CommandJob* job = static_cast<CommandJob*>(arg);
    if (job->argc >= 2 && std::strcmp(job->argv[1], "layout") == 0) {
        if (job->argc < 3) { failInvalid(); job->rc = 1; return nullptr; }
        job->rc = runLayoutCommand(job->argv[2]);
        return nullptr;
    }
    if (job->argc >= 2 && std::strcmp(job->argv[1], "bench") == 0) {
        job->rc = runBench() ? 0 : 1;
        return nullptr;
    }
    failInvalid();
    job->rc = 1;
    return nullptr;
}

} // namespace

int main(int argc, char** argv) {
    // The layout engine is recursive over the node tree; run it on a worker
    // with a generous stack so pathological nesting depths cannot overflow
    // the default thread stack.
    CommandJob job;
    job.argc = argc;
    job.argv = argv;
    pthread_attr_t attr;
    if (pthread_attr_init(&attr) != 0) {
        commandThread(&job);
        return job.rc;
    }
    pthread_attr_setstacksize(&attr, 256u * 1024u * 1024u);
    pthread_t tid;
    if (pthread_create(&tid, &attr, commandThread, &job) != 0) {
        pthread_attr_destroy(&attr);
        commandThread(&job);
        return job.rc;
    }
    pthread_join(tid, nullptr);
    pthread_attr_destroy(&attr);
    return job.rc;
}
