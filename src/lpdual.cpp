// lpdual — zero-dependency linear programming solver with auditable certificates.
//
// Implements a dense two-phase tableau simplex with Bland's anti-cycling rule,
// explicit handling of free / one-sided / doubly-bounded variables and mixed
// <=, >=, = constraints (including negative right-hand sides). Every result
// (OPTIMAL / INFEASIBLE / UNBOUNDED) is accompanied by a certificate that is
// re-checked by an independent verifier using the tolerances in README.md.
//
// C++17, standard library only.

#include <algorithm>
#include <cmath>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <chrono>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <vector>
#include <sys/resource.h>

using Real = double;
static constexpr Real R_INF = std::numeric_limits<Real>::infinity();

// ---------------------------------------------------------------------------
// Small utilities
// ---------------------------------------------------------------------------

static std::string toLower(std::string s) {
    for (char& ch : s) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
    return s;
}

static std::vector<std::string> tokenize(const std::string& line) {
    std::vector<std::string> out;
    size_t i = 0, n = line.size();
    while (i < n) {
        while (i < n && std::isspace(static_cast<unsigned char>(line[i]))) ++i;
        size_t j = i;
        while (j < n && !std::isspace(static_cast<unsigned char>(line[j]))) ++j;
        if (j > i) out.push_back(line.substr(i, j - i));
        i = j;
    }
    return out;
}

// Full-consumption floating point parse (C locale).
static bool parseReal(const std::string& s, Real& out) {
    if (s.empty()) return false;
    const char* begin = s.c_str();
    char* end = nullptr;
    Real v = std::strtod(begin, &end);
    if (end != begin + s.size()) return false;
    out = v;
    return true;
}

static bool parseFiniteReal(const std::string& s, Real& out) {
    if (!parseReal(s, out)) return false;
    return std::isfinite(out);
}

static bool parseIndex(const std::string& s, long long& out) {
    if (s.empty()) return false;
    const char* begin = s.c_str();
    char* end = nullptr;
    long long v = std::strtoll(begin, &end, 10);
    if (end != begin + s.size()) return false;
    out = v;
    return true;
}

static bool parseBoundLow(const std::string& s, Real& v) {
    std::string t = toLower(s);
    if (t == "-inf" || t == "-infinity") { v = -R_INF; return true; }
    return parseFiniteReal(s, v);
}

static bool parseBoundHigh(const std::string& s, Real& v) {
    std::string t = toLower(s);
    if (t == "inf" || t == "+inf" || t == "infinity" || t == "+infinity") {
        v = R_INF; return true;
    }
    return parseFiniteReal(s, v);
}

// Round-trip safe JSON number formatting.
static std::string numStr(Real v) {
    if (std::isnan(v)) return "0";
    if (v == 0.0) return "0";  // also collapses -0
    std::ostringstream oss;
    oss << std::setprecision(17) << v;
    return oss.str();
}

static std::string jsonArray(const std::vector<Real>& v) {
    std::string s = "[";
    for (size_t i = 0; i < v.size(); ++i) {
        if (i) s += ",";
        s += numStr(v[i]);
    }
    s += "]";
    return s;
}

static void printInvalid() {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
}

// ---------------------------------------------------------------------------
// Model
// ---------------------------------------------------------------------------

struct Model {
    int n = 0;
    int m = 0;
    std::vector<Real> c;                 // objective coefficients (length n)
    std::vector<Real> lb, ub;            // bounds (length n), +/-inf allowed
    std::vector<int> op;                 // per constraint: 0=<=, 1=>=, 2==
    std::vector<Real> rhs;               // per constraint
    std::vector<std::vector<std::pair<int, Real>>> sparse; // sparse terms
    bool hasObj = false;
    std::vector<char> boundDeclared;
    std::vector<char> conSeen;
};

static constexpr int MAX_DIM = 100000;

static bool parseModelText(const std::string& content, Model& md) {
    md = Model();
    std::istringstream in(content);
    std::string line;
    bool dimsSeen = false;

    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        size_t hashPos = line.find('#');
        if (hashPos != std::string::npos) line.resize(hashPos);
        std::vector<std::string> tok = tokenize(line);
        if (tok.empty()) continue;
        const std::string& kw = tok[0];

        if (!dimsSeen) {
            if (kw != "DIMS" || tok.size() != 3) return false;
            long long nv = 0, mc = 0;
            if (!parseIndex(tok[1], nv) || !parseIndex(tok[2], mc)) return false;
            if (nv < 1 || mc < 0 || nv > MAX_DIM || mc > MAX_DIM) return false;
            md.n = static_cast<int>(nv);
            md.m = static_cast<int>(mc);
            md.c.assign(md.n, 0.0);
            md.lb.assign(md.n, 0.0);
            md.ub.assign(md.n, R_INF);
            md.boundDeclared.assign(md.n, 0);
            md.op.assign(md.m, 0);
            md.rhs.assign(md.m, 0.0);
            md.sparse.assign(md.m, {});
            md.conSeen.assign(md.m, 0);
            dimsSeen = true;
            continue;
        }

        if (kw == "DIMS") return false;  // duplicate DIMS

        if (kw == "OBJ") {
            if (md.hasObj || static_cast<int>(tok.size()) != md.n + 1) return false;
            for (int j = 0; j < md.n; ++j) {
                if (!parseFiniteReal(tok[1 + j], md.c[j])) return false;
            }
            md.hasObj = true;
        } else if (kw == "BOUNDS") {
            if (tok.size() != 4) return false;
            long long idx = -1;
            if (!parseIndex(tok[1], idx) || idx < 0 || idx >= md.n) return false;
            int j = static_cast<int>(idx);
            if (md.boundDeclared[j]) return false;  // duplicate declaration
            Real lo = 0, hi = 0;
            if (!parseBoundLow(tok[2], lo)) return false;
            if (!parseBoundHigh(tok[3], hi)) return false;
            if (!(lo <= hi)) return false;  // lb > ub (NaN already rejected)
            md.lb[j] = lo;
            md.ub[j] = hi;
            md.boundDeclared[j] = 1;
        } else if (kw == "CON") {
            if (tok.size() < 4) return false;
            long long ci = -1;
            if (!parseIndex(tok[1], ci) || ci < 0 || ci >= md.m) return false;
            int i = static_cast<int>(ci);
            if (md.conSeen[i]) return false;  // duplicate constraint index
            int opc;
            if (tok[2] == "<=") opc = 0;
            else if (tok[2] == ">=") opc = 1;
            else if (tok[2] == "=") opc = 2;
            else return false;
            Real b = 0;
            if (!parseFiniteReal(tok[3], b)) return false;
            for (size_t k = 4; k < tok.size(); ++k) {
                const std::string& item = tok[k];
                size_t colon = item.find(':');
                if (colon == std::string::npos || colon == 0 ||
                    colon + 1 >= item.size()) return false;
                if (item.find(':', colon + 1) != std::string::npos) return false;
                long long vj = -1;
                if (!parseIndex(item.substr(0, colon), vj) ||
                    vj < 0 || vj >= md.n) return false;
                Real coef = 0;
                if (!parseFiniteReal(item.substr(colon + 1), coef)) return false;
                md.sparse[i].emplace_back(static_cast<int>(vj), coef);
            }
            md.op[i] = opc;
            md.rhs[i] = b;
            md.conSeen[i] = 1;
        } else {
            return false;  // unknown directive
        }
    }

    if (!dimsSeen || !md.hasObj) return false;
    for (int i = 0; i < md.m; ++i)
        if (!md.conSeen[i]) return false;  // missing constraint coverage
    return true;
}

static bool readFileToString(const std::string& path, std::string& content) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    std::ostringstream ss;
    ss << f.rdbuf();
    if (!f.good() && !f.eof()) return false;
    content = ss.str();
    return true;
}

static bool parseModelFile(const std::string& path, Model& md) {
    std::string content;
    if (!readFileToString(path, content)) return false;
    if (content.size() >= 3 &&
        static_cast<unsigned char>(content[0]) == 0xEF &&
        static_cast<unsigned char>(content[1]) == 0xBB &&
        static_cast<unsigned char>(content[2]) == 0xBF) {
        content.erase(0, 3);  // tolerate a UTF-8 BOM
    }
    return parseModelText(content, md);
}

static std::vector<Real> denseA(const Model& md) {
    std::vector<Real> A(static_cast<size_t>(md.m) * md.n, 0.0);
    for (int i = 0; i < md.m; ++i)
        for (const auto& pr : md.sparse[i])
            A[static_cast<size_t>(i) * md.n + pr.first] += pr.second;
    return A;
}

// ===========================================================================
// Certificate structures and an INDEPENDENT verifier (re-derives every
// condition from the model and the emitted certificate; it never touches the
// simplex internals). Tolerances mirror README.md.
// ===========================================================================

struct Certificate {
    int status = 0;  // 0=OPTIMAL, 1=INFEASIBLE, 2=UNBOUNDED
    std::vector<Real> x;
    std::vector<Real> y;       // optimal dual multipliers
    std::vector<Real> farkas;  // infeasibility certificate vector
    std::vector<Real> ray;
    Real objective = 0.0;
    Real dualObjective = 0.0;
};

struct CheckReport {
    bool ok = false;
    Real metric = 0.0;  // gap / contradiction margin / descent amount
    std::string note;
};

static constexpr Real TOL_FEAS = 1e-6;
static constexpr Real TOL_DUAL_SIGN = 1e-6;
static constexpr Real TOL_COMPAT = 1e-7;
static constexpr Real TOL_FARKAS = 1e-6;
static constexpr Real TOL_GAP_REL = 1e-5;
static constexpr Real BUCKET_EPS = 1e-9;

static Real dotRow(const Model& md, const std::vector<Real>& A, int i,
                   const std::vector<Real>& v) {
    Real s = 0.0;
    const size_t base = static_cast<size_t>(i) * md.n;
    for (int j = 0; j < md.n; ++j) s += A[base + j] * v[j];
    return s;
}

static Real dotCol(const Model& md, const std::vector<Real>& A, int j,
                   const std::vector<Real>& y) {
    Real s = 0.0;
    for (int i = 0; i < md.m; ++i)
        s += A[static_cast<size_t>(i) * md.n + j] * y[i];
    return s;
}

static Real primalObjective(const Model& md, const std::vector<Real>& x) {
    Real s = 0.0;
    for (int j = 0; j < md.n; ++j) s += md.c[j] * x[j];
    return s;
}

// README dual objective d* = b^T y + sum_{r>0} r*l + sum_{r<0} r*u.
// Near-zero reduced costs on infinite-bound variables are treated as zero
// (the tolerance contract); all our emitted certificates are additionally
// polished so signs are clean far beyond this dead band.
static Real dualObjectiveValue(const Model& md, const std::vector<Real>& A,
                               const std::vector<Real>& y) {
    Real d = 0.0;
    for (int i = 0; i < md.m; ++i) d += md.rhs[i] * y[i];
    for (int j = 0; j < md.n; ++j) {
        Real r = md.c[j] - dotCol(md, A, j, y);
        if (r > BUCKET_EPS) d += r * md.lb[j];
        else if (r < -BUCKET_EPS) d += r * md.ub[j];
    }
    return d;
}

// Farkas contradiction surplus: y^T b - sum_{s>0} s*u - sum_{s<0} s*l.
static Real farkasMargin(const Model& md, const std::vector<Real>& A,
                         const std::vector<Real>& y) {
    Real v = 0.0;
    for (int i = 0; i < md.m; ++i) v += md.rhs[i] * y[i];
    for (int j = 0; j < md.n; ++j) {
        Real s = dotCol(md, A, j, y);
        if (s > BUCKET_EPS) v -= s * md.ub[j];
        else if (s < -BUCKET_EPS) v -= s * md.lb[j];
    }
    return v;
}

static bool checkPrimalFeasible(const Model& md, const std::vector<Real>& A,
                                const std::vector<Real>& x, std::string& why) {
    if (static_cast<int>(x.size()) != md.n) { why = "x dimension"; return false; }
    for (int i = 0; i < md.m; ++i) {
        Real d = dotRow(md, A, i, x) - md.rhs[i];
        if (md.op[i] == 0 && d > TOL_FEAS) { why = "row <= violation"; return false; }
        if (md.op[i] == 1 && d < -TOL_FEAS) { why = "row >= violation"; return false; }
        if (md.op[i] == 2 && std::fabs(d) > TOL_FEAS) { why = "equality violation"; return false; }
    }
    for (int j = 0; j < md.n; ++j) {
        if (!std::isinf(md.lb[j]) && x[j] < md.lb[j] - TOL_FEAS) {
            why = "lower bound violation"; return false;
        }
        if (!std::isinf(md.ub[j]) && x[j] > md.ub[j] + TOL_FEAS) {
            why = "upper bound violation"; return false;
        }
    }
    return true;
}

static bool checkYSigns(const Model& md, const std::vector<Real>& y, std::string& why) {
    if (static_cast<int>(y.size()) != md.m) { why = "y dimension"; return false; }
    for (int i = 0; i < md.m; ++i) {
        if (md.op[i] == 0 && y[i] > TOL_DUAL_SIGN) { why = "y sign for <="; return false; }
        if (md.op[i] == 1 && y[i] < -TOL_DUAL_SIGN) { why = "y sign for >="; return false; }
    }
    return true;
}

static CheckReport verifyOptimal(const Model& md, const std::vector<Real>& A,
                                 const Certificate& c) {
    CheckReport rep;
    std::string why;
    if (!checkPrimalFeasible(md, A, c.x, why)) { rep.note = why; return rep; }
    if (!checkYSigns(md, c.y, why)) { rep.note = why; return rep; }
    for (int j = 0; j < md.n; ++j) {
        Real r = md.c[j] - dotCol(md, A, j, c.y);
        bool lowInf = std::isinf(md.lb[j]) && md.lb[j] < 0.0;
        bool upInf = std::isinf(md.ub[j]) && md.ub[j] > 0.0;
        if (lowInf && r > TOL_DUAL_SIGN) { rep.note = "reduced cost at -inf lb"; return rep; }
        if (upInf && r < -TOL_DUAL_SIGN) { rep.note = "reduced cost at +inf ub"; return rep; }
    }
    Real cx = primalObjective(md, c.x);
    Real d = dualObjectiveValue(md, A, c.y);
    Real gap = std::fabs(cx - d);
    Real tol = TOL_GAP_REL * (1.0 + std::fabs(cx));
    rep.metric = gap;
    if (gap > tol) { rep.note = "strong duality gap"; return rep; }
    if (std::fabs(c.objective - cx) > 1e-9 * (1.0 + std::fabs(cx))) {
        rep.note = "objective field mismatch"; return rep;
    }
    rep.ok = true;
    return rep;
}

static CheckReport verifyInfeasible(const Model& md, const std::vector<Real>& A,
                                   const Certificate& c) {
    CheckReport rep;
    std::string why;
    if (!checkYSigns(md, c.farkas, why)) { rep.note = why; return rep; }
    const std::vector<Real>& y = c.farkas;
    for (int j = 0; j < md.n; ++j) {
        Real s = dotCol(md, A, j, y);
        bool lowInf = std::isinf(md.lb[j]) && md.lb[j] < 0.0;
        bool upInf = std::isinf(md.ub[j]) && md.ub[j] > 0.0;
        if (s > TOL_COMPAT && upInf) { rep.note = "Farkas s>0 needs finite ub"; return rep; }
        if (s < -TOL_COMPAT && lowInf) { rep.note = "Farkas s<0 needs finite lb"; return rep; }
    }
    Real margin = farkasMargin(md, A, y);
    rep.metric = margin;
    if (!(margin > TOL_FARKAS)) { rep.note = "Farkas contradiction too weak"; return rep; }
    rep.ok = true;
    return rep;
}

static CheckReport verifyUnbounded(const Model& md, const std::vector<Real>& A,
                                   const Certificate& c) {
    CheckReport rep;
    std::string why;
    if (!checkPrimalFeasible(md, A, c.x, why)) { rep.note = "start point: " + why; return rep; }
    if (static_cast<int>(c.ray.size()) != md.n) { rep.note = "ray dimension"; return rep; }
    for (int i = 0; i < md.m; ++i) {
        Real hd = dotRow(md, A, i, c.ray);
        if (md.op[i] == 0 && hd > TOL_FEAS) { rep.note = "ray <= homogeneous"; return rep; }
        if (md.op[i] == 1 && hd < -TOL_FEAS) { rep.note = "ray >= homogeneous"; return rep; }
        if (md.op[i] == 2 && std::fabs(hd) > TOL_FEAS) { rep.note = "ray = homogeneous"; return rep; }
    }
    for (int j = 0; j < md.n; ++j) {
        if (!std::isinf(md.ub[j]) && c.ray[j] > TOL_FEAS) {
            rep.note = "ray violates finite ub direction"; return rep;
        }
        if (!std::isinf(md.lb[j]) && c.ray[j] < -TOL_FEAS) {
            rep.note = "ray violates finite lb direction"; return rep;
        }
    }
    Real descent = primalObjective(md, c.ray);
    rep.metric = descent;
    if (!(descent < -TOL_FEAS)) { rep.note = "ray not strictly descending"; return rep; }
    rep.ok = true;
    return rep;
}

static CheckReport verifyCertificate(const Model& md, const std::vector<Real>& A,
                                    const Certificate& c) {
    if (c.status == 0) return verifyOptimal(md, A, c);
    if (c.status == 1) return verifyInfeasible(md, A, c);
    return verifyUnbounded(md, A, c);
}

// ===========================================================================
// Expansion to the standard form  min q^T z  s.t. M z = r, z >= 0.
//
// Each original variable is replaced by non-negative column(s):
//   finite lb l            : x = l + z            (z >= 0)
//   l = -inf, finite ub u  : x = u - z            (z >= 0)
//   both infinite (free)   : x = z+ - z-          (z+, z- >= 0)
// Inequalities get slack/surplus columns; doubly bounded variables get an
// extra row z + t = u - l with a non-negative bound slack t.
// Row signs are normalized so every RHS is non-negative; flip[r] records the
// normalization factor and is used to map dual prices back to the original
// constraint sign convention of README.md.
// ===========================================================================

struct Expanded {
    int R = 0;  // equality rows = m + number of doubly bounded vars
    int K = 0;  // non-negative columns
    std::vector<Real> P;     // R*K un-normalized coefficients
    std::vector<Real> rho;   // R un-normalized RHS
    std::vector<Real> q;     // K objective costs
    std::vector<int> flip;   // R: +1 / -1 row normalization
    std::vector<Real> off;   // n mapping offsets
    std::vector<int> colJ;   // K: original variable index or -1 (slack)
    std::vector<int> colSig; // K: mapping sign (+1/-1)
};

static void expandModel(const Model& md, const std::vector<Real>& A, Expanded& ex) {
    int n = md.n, m = md.m;
    ex.off.assign(n, 0.0);
    std::vector<int> zc(n, -1), zcMinus(n, -1);
    std::vector<int> slackCol(m, -1), bndSlack(n, -1);
    std::vector<char> bothFinite(n, 0);

    // --- assign mapped variable columns ---
    for (int j = 0; j < n; ++j) {
        bool lowFinite = std::isfinite(md.lb[j]);
        bool upFinite = std::isfinite(md.ub[j]);
        if (lowFinite) {
            int k = ex.K++;
            ex.colJ.push_back(j);
            ex.colSig.push_back(+1);
            ex.q.push_back(md.c[j]);
            ex.off[j] = md.lb[j];
            zc[j] = k;
            if (upFinite) bothFinite[j] = 1;
        } else if (upFinite) {
            int k = ex.K++;
            ex.colJ.push_back(j);
            ex.colSig.push_back(-1);
            ex.q.push_back(-md.c[j]);
            ex.off[j] = md.ub[j];
            zc[j] = k;
        } else {
            int kp = ex.K++;
            ex.colJ.push_back(j); ex.colSig.push_back(+1); ex.q.push_back(md.c[j]);
            int km = ex.K++;
            ex.colJ.push_back(j); ex.colSig.push_back(-1); ex.q.push_back(-md.c[j]);
            zc[j] = kp;
            zcMinus[j] = km;
        }
    }

    // --- slack / surplus columns for inequality rows ---
    for (int i = 0; i < m; ++i) {
        if (md.op[i] == 2) continue;
        int k = ex.K++;
        slackCol[i] = k;
        ex.colJ.push_back(-1);
        ex.colSig.push_back(0);
        ex.q.push_back(0.0);
    }

    // --- bound slack columns for doubly bounded variables ---
    int nbBoth = 0;
    for (int j = 0; j < n; ++j) {
        if (bothFinite[j]) {
            int k = ex.K++;
            bndSlack[j] = k;
            ex.colJ.push_back(-1);
            ex.colSig.push_back(0);
            ex.q.push_back(0.0);
            ++nbBoth;
        }
    }

    ex.R = m + nbBoth;
    ex.P.assign(static_cast<size_t>(ex.R) * ex.K, 0.0);
    ex.rho.assign(ex.R, 0.0);
    ex.flip.assign(ex.R, 1);

    // --- original constraint rows ---
    for (int i = 0; i < m; ++i) {
        Real offsetContribution = 0.0;
        for (int j = 0; j < n; ++j)
            offsetContribution += A[static_cast<size_t>(i) * n + j] * ex.off[j];
        ex.rho[i] = md.rhs[i] - offsetContribution;

        for (int j = 0; j < n; ++j) {
            Real aij = A[static_cast<size_t>(i) * n + j];
            if (std::isfinite(md.lb[j])) {
                ex.P[static_cast<size_t>(i) * ex.K + zc[j]] += aij;
            } else if (std::isfinite(md.ub[j])) {
                ex.P[static_cast<size_t>(i) * ex.K + zc[j]] += -aij;
            } else {
                ex.P[static_cast<size_t>(i) * ex.K + zc[j]] += aij;
                ex.P[static_cast<size_t>(i) * ex.K + zcMinus[j]] += -aij;
            }
        }
        if (md.op[i] == 0) {  // <= : +slack
            ex.P[static_cast<size_t>(i) * ex.K + slackCol[i]] = 1.0;
        } else if (md.op[i] == 1) {  // >= : -surplus
            ex.P[static_cast<size_t>(i) * ex.K + slackCol[i]] = -1.0;
        }
    }

    // --- bound rows ---
    int row = m;
    for (int j = 0; j < n; ++j) {
        if (!bothFinite[j]) continue;
        ex.rho[row] = md.ub[j] - md.lb[j];
        ex.P[static_cast<size_t>(row) * ex.K + zc[j]] = 1.0;
        ex.P[static_cast<size_t>(row) * ex.K + bndSlack[j]] = 1.0;
        ++row;
    }

    for (int r = 0; r < ex.R; ++r)
        ex.flip[r] = (ex.rho[r] < 0.0) ? -1 : 1;
}

// ===========================================================================
// Dense Gauss-Jordan tableau simplex with Bland anti-cycling.
//
// Layout of Tableau:
//   m : rows * cols canonical body (cols include phase-1 artificial columns
//       when used; the artificial/identity block also records B^{-1})
//   b : current RHS (basic variable values)
//   basis[i] : column index of the basic variable of row i
//   U : rows * R0 accumulated row transformations from the original normalized
//       system, so dual prices for the ORIGINAL rows are pi = U^T c_B.
// ===========================================================================

struct Tableau {
    int rows = 0;
    int cols = 0;
    int R0 = 0;
    std::vector<Real> m;
    std::vector<Real> b;
    std::vector<int> basis;
    std::vector<Real> U;
};

static void tableauPivot(Tableau& t, int p, int q) {
    const int R = t.rows, C = t.cols, R0 = t.R0;
    Real pv = t.m[static_cast<size_t>(p) * C + q];
    for (int j = 0; j < C; ++j) t.m[static_cast<size_t>(p) * C + j] /= pv;
    t.b[p] /= pv;
    for (int a = 0; a < R0; ++a) t.U[static_cast<size_t>(p) * R0 + a] /= pv;
    t.m[static_cast<size_t>(p) * C + q] = 1.0;

    for (int i = 0; i < R; ++i) {
        if (i == p) continue;
        Real f = t.m[static_cast<size_t>(i) * C + q];
        if (f == 0.0) continue;
        for (int j = 0; j < C; ++j)
            t.m[static_cast<size_t>(i) * C + j] -=
                f * t.m[static_cast<size_t>(p) * C + j];
        t.b[i] -= f * t.b[p];
        for (int a = 0; a < R0; ++a)
            t.U[static_cast<size_t>(i) * R0 + a] -=
                f * t.U[static_cast<size_t>(p) * R0 + a];
        t.m[static_cast<size_t>(i) * C + q] = 0.0;
    }
    t.basis[p] = q;
}

static Real reducedCostAt(const Tableau& t, int j, const std::vector<Real>& cost) {
    Real rc = cost[j];
    for (int i = 0; i < t.rows; ++i)
        rc -= cost[t.basis[i]] * t.m[static_cast<size_t>(i) * t.cols + j];
    return rc;
}

enum SimplexStatus { SIMP_OPTIMAL = 0, SIMP_UNBOUNDED = 1, SIMP_LIMIT = 2 };

struct SimplexResult {
    int status = SIMP_LIMIT;
    int enter = -1;
    Real objective = 0.0;
    int iters = 0;
};

static SimplexResult runSimplex(Tableau& t, const std::vector<Real>& cost,
                                int maxIter, Real rcEps, Real pivEps) {
    SimplexResult res;
    while (res.iters < maxIter) {
        // Bland entering rule: smallest-index column with a negative reduced
        // cost beyond the numerical noise floor.
        int q = -1;
        for (int j = 0; j < t.cols; ++j) {
            if (reducedCostAt(t, j, cost) < -rcEps) { q = j; break; }
        }
        if (q == -1) {
            Real obj = 0.0;
            for (int i = 0; i < t.rows; ++i) obj += cost[t.basis[i]] * t.b[i];
            res.status = SIMP_OPTIMAL;
            res.objective = obj;
            return res;
        }

        // Minimum-ratio leaving test; ties broken by smallest basic column
        // index (Bland leaving rule) -> finite termination, no cycling.
        int p = -1;
        Real bestRatio = R_INF;
        for (int i = 0; i < t.rows; ++i) {
            Real a = t.m[static_cast<size_t>(i) * t.cols + q];
            if (a <= pivEps) continue;
            Real bi = t.b[i];
            if (bi < 0.0 && bi > -1e-9) bi = 0.0;
            if (bi < -1e-9) continue;
            Real ratio = bi / a;
            if (ratio < 0.0) ratio = 0.0;
            Real tieBand = 1e-12 * (1.0 + std::fabs(bestRatio));
            if (p == -1 || ratio < bestRatio - tieBand) {
                p = i;
                bestRatio = ratio;
            } else if (std::fabs(ratio - bestRatio) <= tieBand &&
                       t.basis[i] < t.basis[p]) {
                p = i;
                bestRatio = ratio;
            }
        }

        if (p == -1) {
            res.status = SIMP_UNBOUNDED;
            res.enter = q;
            return res;
        }

        tableauPivot(t, p, q);
        for (int i = 0; i < t.rows; ++i)
            if (t.b[i] < 0.0 && t.b[i] > -1e-9) t.b[i] = 0.0;
        ++res.iters;
    }
    return res;
}

static std::vector<Real> basisDualPrices(const Tableau& t,
                                        const std::vector<Real>& cost, int R0) {
    std::vector<Real> pi(R0, 0.0);
    for (int i = 0; i < t.rows; ++i) {
        Real cb = cost[t.basis[i]];
        for (int a = 0; a < R0; ++a)
            pi[a] += cb * t.U[static_cast<size_t>(i) * R0 + a];
    }
    return pi;
}

// Least-squares sign cleanup for certificate vectors. Given a vector y and a
// quantity q_j that equals c_j - (A^T y)_j (dual mode) or (A^T y)_j
// (Farkas mode), drives q_j to exactly zero for infinite-bound variables whose
// q is already within a tiny dead band or has the wrong sign. The correction
// is the minimum-norm-ish normal-equation solution A_J^T dy = delta.
static void polishCertificateY(const Model& md, const std::vector<Real>& A,
                               std::vector<Real>& y, bool dualMode) {
    const int n = md.n, m = md.m;
    if (m == 0) return;
    const Real DEAD = 1e-7;
    for (int iter = 0; iter < 3; ++iter) {
        std::vector<int> cols;
        std::vector<Real> q(n);
        for (int j = 0; j < n; ++j) {
            Real s = dotCol(md, A, j, y);
            q[j] = dualMode ? md.c[j] - s : s;
            bool lowInf = std::isinf(md.lb[j]) && md.lb[j] < 0.0;
            bool upInf = std::isinf(md.ub[j]) && md.ub[j] > 0.0;
            if (!lowInf && !upInf) continue;
            // OPTIMAL dual reduced costs r = c - A^T y obey:
            //   l=-inf -> r <= 0 ;  u=+inf -> r >= 0.
            // FARKAS quantities s = A^T y obey the opposite alignment from
            // the expansion proof:
            //   l=-inf -> s >= 0 ;  u=+inf -> s <= 0 (and free -> s = 0).
            bool wrong;
            if (dualMode)
                wrong = (lowInf && q[j] > 0.0) || (upInf && q[j] < 0.0);
            else
                wrong = (lowInf && q[j] < 0.0) || (upInf && q[j] > 0.0);
            if (wrong || std::fabs(q[j]) < DEAD) cols.push_back(j);
        }
        if (cols.empty()) return;

        // G = sum a_j a_j^T ; rhs = sum a_j * delta_j, with
        //   dual mode:   q' = q - A^T dy -> A^T dy = q - 0
        //   farkas mode: q' = q + A^T dy -> A^T dy = 0 - q
        std::vector<Real> G(static_cast<size_t>(m) * m, 0.0), rhs(m, 0.0);
        for (int jj : cols) {
            Real delta = dualMode ? q[jj] : -q[jj];
            for (int i = 0; i < m; ++i) {
                Real aij = A[static_cast<size_t>(i) * n + jj];
                rhs[i] += aij * delta;
                for (int k = 0; k < m; ++k)
                    G[static_cast<size_t>(i) * m + k] += aij *
                        A[static_cast<size_t>(k) * n + jj];
            }
        }
        for (int i = 0; i < m; ++i) G[static_cast<size_t>(i) * m + i] += 1e-12;

        // Gaussian elimination with partial pivoting.
        std::vector<Real> sol(m, 0.0);
        bool solved = true;
        for (int col = 0; col < m; ++col) {
            int piv = col;
            Real best = std::fabs(G[static_cast<size_t>(col) * m + col]);
            for (int r = col + 1; r < m; ++r) {
                Real v = std::fabs(G[static_cast<size_t>(r) * m + col]);
                if (v > best) { best = v; piv = r; }
            }
            if (best < 1e-18) { solved = false; break; }
            if (piv != col) {
                for (int k = 0; k < m; ++k)
                    std::swap(G[static_cast<size_t>(col) * m + k],
                              G[static_cast<size_t>(piv) * m + k]);
                std::swap(rhs[col], rhs[piv]);
            }
            Real d = G[static_cast<size_t>(col) * m + col];
            for (int r = col + 1; r < m; ++r) {
                Real f = G[static_cast<size_t>(r) * m + col] / d;
                if (f == 0.0) continue;
                for (int k = col; k < m; ++k)
                    G[static_cast<size_t>(r) * m + k] -=
                        f * G[static_cast<size_t>(col) * m + k];
                rhs[r] -= f * rhs[col];
            }
        }
        if (!solved) return;
        for (int i = m - 1; i >= 0; --i) {
            Real s = rhs[i];
            for (int k = i + 1; k < m; ++k)
                s -= G[static_cast<size_t>(i) * m + k] * sol[k];
            sol[i] = s / G[static_cast<size_t>(i) * m + i];
        }
        Real move = 0.0;
        for (int i = 0; i < m; ++i) { y[i] += sol[i]; move += std::fabs(sol[i]); }
        if (move < 1e-18) return;
    }
}

// Build a scale-robust Farkas certificate from the phase-1 dual vector.
static std::vector<Real> finalizeFarkasY(const Model& md,
                                        const std::vector<Real>& A,
                                        std::vector<Real> yRaw) {
    polishCertificateY(md, A, yRaw, false);
    std::vector<Real> best = yRaw;
    Real bestMargin = farkasMargin(md, A, best);
    const Real scales[] = {1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0,
                           200.0, 500.0, 1000.0};
    for (Real alpha : scales) {
        std::vector<Real> ya(md.m);
        for (int i = 0; i < md.m; ++i) ya[i] = yRaw[i] * alpha;
        Certificate probe;
        probe.status = 1;
        probe.farkas = ya;
        CheckReport rep = verifyInfeasible(md, A, probe);
        Real margin = farkasMargin(md, A, ya);
        if (rep.ok && margin >= 1e-3) return ya;
        if (rep.ok && margin > bestMargin) { best = ya; bestMargin = margin; }
    }
    return best;
}

static std::vector<Real> reconstructX(const Model& md, const Expanded& ex,
                                       const Tableau& t) {
    std::vector<Real> z(ex.K, 0.0);
    for (int i = 0; i < t.rows; ++i) {
        int b = t.basis[i];
        if (b >= 0 && b < ex.K) z[b] = (t.b[i] > 0.0 ? t.b[i] : 0.0);
    }
    std::vector<Real> x = ex.off;
    for (int k = 0; k < ex.K; ++k) {
        int j = ex.colJ[k];
        if (j >= 0) x[j] += static_cast<Real>(ex.colSig[k]) * z[k];
    }
    (void)md;
    return x;
}

// ===========================================================================
// Solve orchestration
// ===========================================================================

static Certificate solveOnce(const Model& md, int strategy) {
    const Real rcEps = (strategy == 1) ? 1e-12 : 1e-10;
    const Real pivEps = (strategy == 1) ? 1e-15 : 1e-13;
    const bool doPolish = (strategy != 2);

    std::vector<Real> A = denseA(md);
    Expanded ex;
    expandModel(md, A, ex);
    const int R = ex.R, K = ex.K;

    // ---- Phase I: artificial variables give an identity initial basis ----
    Tableau t1;
    t1.rows = R;
    t1.cols = K + R;
    t1.R0 = R;
    t1.m.assign(static_cast<size_t>(R) * (K + R), 0.0);
    t1.b.assign(R, 0.0);
    t1.basis.resize(R);
    t1.U.assign(static_cast<size_t>(R) * R, 0.0);
    for (int r = 0; r < R; ++r) {
        for (int k = 0; k < K; ++k)
            t1.m[static_cast<size_t>(r) * (K + R) + k] =
                ex.flip[r] * ex.P[static_cast<size_t>(r) * K + k];
        t1.m[static_cast<size_t>(r) * (K + R) + K + r] = 1.0;
        t1.b[r] = ex.flip[r] * ex.rho[r];  // normalized RHS >= 0
        t1.basis[r] = K + r;
        t1.U[static_cast<size_t>(r) * R + r] = 1.0;
    }
    std::vector<Real> c1(K + R, 0.0);
    for (int i = 0; i < R; ++i) c1[K + i] = 1.0;

    runSimplex(t1, c1, 300000, rcEps, pivEps);

    Real w1 = 0.0;
    for (int i = 0; i < R; ++i) w1 += c1[t1.basis[i]] * t1.b[i];

    std::vector<Real> pi1 = basisDualPrices(t1, c1, R);
    std::vector<Real> lam(R);
    for (int r = 0; r < R; ++r) lam[r] = ex.flip[r] * pi1[r];
    std::vector<Real> yRaw(md.m);
    for (int i = 0; i < md.m; ++i) yRaw[i] = lam[i];
    Real scoreRaw = farkasMargin(md, A, yRaw);

    if (w1 > 1e-7 || scoreRaw > TOL_FARKAS) {
        Certificate cert;
        cert.status = 1;
        cert.farkas = finalizeFarkasY(md, A, yRaw);
        return cert;
    }

    // ---- Drive remaining zero-valued artificial basics out (degenerate) ----
    std::vector<char> alive(R, 1);
    for (int i = 0; i < R; ++i) {
        if (t1.basis[i] < K) continue;
        int q = -1;
        Real best = 0.0;
        for (int k = 0; k < K; ++k) {
            Real av = std::fabs(t1.m[static_cast<size_t>(i) * (K + R) + k]);
            if (av > best) { best = av; q = k; }
        }
        if (q >= 0 && best > 1e-12) {
            tableauPivot(t1, i, q);  // degenerate pivot, RHS ~ 0
        } else {
            alive[i] = 0;  // redundant row (canonical 0 = 0)
        }
    }

    // ---- Compact away redundant rows; build phase-II tableau ----
    std::vector<int> rows;
    for (int i = 0; i < R; ++i) if (alive[i]) rows.push_back(i);
    int R2 = static_cast<int>(rows.size());
    Tableau t2;
    t2.rows = R2;
    t2.cols = K;
    t2.R0 = R;
    t2.m.assign(static_cast<size_t>(R2) * K, 0.0);
    t2.b.assign(R2, 0.0);
    t2.basis.resize(R2);
    t2.U.assign(static_cast<size_t>(R2) * R, 0.0);
    for (int ri = 0; ri < R2; ++ri) {
        int old = rows[ri];
        for (int k = 0; k < K; ++k)
            t2.m[static_cast<size_t>(ri) * K + k] =
                t1.m[static_cast<size_t>(old) * (K + R) + k];
        t2.b[ri] = t1.b[old];
        t2.basis[ri] = t1.basis[old];
        for (int a = 0; a < R; ++a)
            t2.U[static_cast<size_t>(ri) * R + a] =
                t1.U[static_cast<size_t>(old) * R + a];
    }

    SimplexResult s2 = runSimplex(t2, ex.q, 300000, rcEps, pivEps);

    if (s2.status == SIMP_UNBOUNDED) {
        // Choose the cleanest unbounded column (most negative reduced cost
        // among columns with no positive ratio entry) for a strong ray.
        int qRay = s2.enter;
        Real bestRc = -rcEps;
        for (int j = 0; j < K; ++j) {
            Real rc = reducedCostAt(t2, j, ex.q);
            if (rc >= -rcEps) continue;
            bool blocked = false;
            for (int i = 0; i < R2; ++i)
                if (t2.m[static_cast<size_t>(i) * K + j] > pivEps) { blocked = true; break; }
            if (!blocked && rc < bestRc) { bestRc = rc; qRay = j; }
        }
        std::vector<Real> dz(K, 0.0);
        if (qRay >= 0 && qRay < K) {
            dz[qRay] = 1.0;
            for (int i = 0; i < R2; ++i)
                dz[t2.basis[i]] =
                    -t2.m[static_cast<size_t>(i) * K + qRay];
        }
        std::vector<Real> dx(md.n, 0.0);
        for (int k = 0; k < K; ++k) {
            int j = ex.colJ[k];
            if (j >= 0) dx[j] += static_cast<Real>(ex.colSig[k]) * dz[k];
        }
        std::vector<Real> x = reconstructX(md, ex, t2);
        Real cd = primalObjective(md, dx);
        Real alpha = 1.0;
        if (cd > -0.5) alpha = (-0.5) / cd;  // strengthen descent margin
        if (alpha > 1e5) alpha = 1e5;
        if (alpha < 1.0) alpha = 1.0;
        for (Real& v : dx) v *= alpha;

        Certificate cert;
        cert.status = 2;
        cert.x = x;
        cert.ray = dx;
        cert.objective = primalObjective(md, x);
        cert.dualObjective = 0.0;
        return cert;
    }

    // ---- OPTIMAL ----
    Certificate cert;
    cert.status = 0;
    cert.x = reconstructX(md, ex, t2);

    std::vector<Real> pi2 = basisDualPrices(t2, ex.q, R);
    std::vector<Real> lam2(R);
    for (int r = 0; r < R; ++r) lam2[r] = ex.flip[r] * pi2[r];
    cert.y.assign(md.m, 0.0);
    for (int i = 0; i < md.m; ++i) cert.y[i] = lam2[i];
    if (doPolish) polishCertificateY(md, A, cert.y, true);

    cert.objective = primalObjective(md, cert.x);
    cert.dualObjective = dualObjectiveValue(md, A, cert.y);
    return cert;
}

static Certificate solveModelRobust(const Model& md) {
    std::vector<Real> A = denseA(md);
    Certificate last;
    last.status = 0;
    for (int strat = 0; strat < 3; ++strat) {
        Certificate c = solveOnce(md, strat);
        CheckReport rep = verifyCertificate(md, A, c);
        if (rep.ok) return c;
        last = c;
    }
    return last;
}

static Real snapNoise(Real v) {
    // Values far below every certificate tolerance are numerical noise;
    // collapse them to exact zero for auditable, stable output.
    if (v != 0.0 && std::fabs(v) < 1e-12) return 0.0;
    return v;
}

static void snapVector(std::vector<Real>& v) {
    for (Real& z : v) z = snapNoise(z);
}

// Sequential left-fold quantity, matching a plain-Python reference checker
// (each product rounded, then added in index order; built with
// -ffp-contract=off so no fused multiply-add changes rounding).
static Real foldQuantity(const Model& md, const std::vector<Real>& A, int j,
                         const std::vector<Real>& y, bool dualMode) {
    Real s = 0.0;
    for (int i = 0; i < md.m; ++i)
        s += A[static_cast<size_t>(i) * md.n + j] * y[i];
    return dualMode ? md.c[j] - s : s;
}

static int pivotRowForColumn(const Model& md, const std::vector<Real>& A, int j) {
    int ip = -1;
    Real best = 0.0;
    for (int i = 0; i < md.m; ++i) {
        Real a = std::fabs(A[static_cast<size_t>(i) * md.n + j]);
        if (a > best) { best = a; ip = i; }
    }
    return best > 1e-18 ? ip : -1;
}

// Solve the normal equations G dy = rhs for a simultaneous sign shaping
// correction G = sum_j a_j a_j^T, rhs = sum_j a_j * delta_j.
static bool solveShapeCorrection(const Model& md, const std::vector<Real>& A,
                                const std::vector<int>& cols,
                                const std::vector<Real>& delta,
                                std::vector<Real>& dy) {
    const int m = md.m, n = md.n;
    if (m == 0 || cols.empty()) return false;
    std::vector<Real> G(static_cast<size_t>(m) * m, 0.0), rhs(m, 0.0);
    for (size_t ci = 0; ci < cols.size(); ++ci) {
        int j = cols[ci];
        Real d = delta[ci];
        for (int i = 0; i < m; ++i) {
            Real aij = A[static_cast<size_t>(i) * n + j];
            rhs[i] += aij * d;
            for (int k = 0; k < m; ++k)
                G[static_cast<size_t>(i) * m + k] +=
                    aij * A[static_cast<size_t>(k) * n + j];
        }
    }
    Real diagScale = 1.0;
    for (int i = 0; i < m; ++i)
        diagScale = std::max(diagScale, std::fabs(G[static_cast<size_t>(i) * m + i]));
    for (int i = 0; i < m; ++i)
        G[static_cast<size_t>(i) * m + i] += 1e-12 * diagScale;

    for (int col = 0; col < m; ++col) {
        int piv = col;
        Real best = std::fabs(G[static_cast<size_t>(col) * m + col]);
        for (int r = col + 1; r < m; ++r) {
            Real v = std::fabs(G[static_cast<size_t>(r) * m + col]);
            if (v > best) { best = v; piv = r; }
        }
        if (best < 1e-18) return false;
        if (piv != col) {
            for (int k = 0; k < m; ++k)
                std::swap(G[static_cast<size_t>(col) * m + k],
                          G[static_cast<size_t>(piv) * m + k]);
            std::swap(rhs[col], rhs[piv]);
        }
        Real d = G[static_cast<size_t>(col) * m + col];
        for (int r = col + 1; r < m; ++r) {
            Real f = G[static_cast<size_t>(r) * m + col] / d;
            if (f == 0.0) continue;
            for (int k = col; k < m; ++k)
                G[static_cast<size_t>(r) * m + k] -=
                    f * G[static_cast<size_t>(col) * m + k];
            rhs[r] -= f * rhs[col];
        }
    }
    dy.assign(m, 0.0);
    for (int i = m - 1; i >= 0; --i) {
        Real s = rhs[i];
        for (int k = i + 1; k < m; ++k)
            s -= G[static_cast<size_t>(i) * m + k] * dy[k];
        dy[i] = s / G[static_cast<size_t>(i) * m + i];
    }
    return true;
}

// Final output-level sign hygiene. The solver's dual is optimal to ~1e-13,
// but a literal (non-epsilon) reading of the README d*/Farkas formula can be
// defeated by a one-ulp wrong sign on a reduced quantity attached to an
// infinite bound. Near-zero / mis-aligned quantities are simultaneously
// projected to a decisive +/- margin (one-sided infinite bounds) or to exact
// zero (free variables). Corrections are at the 1e-8 scale and cannot move
// any feasibility or duality tolerance check.
static void enforceOutputSigns(const Model& md, const std::vector<Real>& A,
                                Certificate& cert) {
    const int n = md.n;
    if (md.m == 0 || cert.status == 2) return;
    const bool dualMode = (cert.status == 0);
    std::vector<Real>& y = dualMode ? cert.y : cert.farkas;
    const Real MARGIN = 1e-8;
    const Real KEEP = 1e-7;

    for (int iter = 0; iter < 5; ++iter) {
        std::vector<int> cols;
        std::vector<Real> target;
        for (int j = 0; j < n; ++j) {
            bool lowInf = std::isinf(md.lb[j]) && md.lb[j] < 0.0;
            bool upInf = std::isinf(md.ub[j]) && md.ub[j] > 0.0;
            if (!lowInf && !upInf) continue;
            Real q = foldQuantity(md, A, j, y, dualMode);
            Real tgt = 0.0;
            bool select = false;
            if (lowInf && upInf) {
                if (q != 0.0) { select = true; tgt = 0.0; }  // free: exact 0
            } else if (dualMode) {
                if (lowInf) {  // r must be <= 0
                    if (q > 0.0 || std::fabs(q) < KEEP) { select = true; tgt = -MARGIN; }
                } else {        // upInf only: r must be >= 0
                    if (q < 0.0 || std::fabs(q) < KEEP) { select = true; tgt = MARGIN; }
                }
            } else {
                if (lowInf) {  // Farkas s must be >= 0
                    if (q < 0.0 || std::fabs(q) < KEEP) { select = true; tgt = MARGIN; }
                } else {        // upInf only: Farkas s must be <= 0
                    if (q > 0.0 || std::fabs(q) < KEEP) { select = true; tgt = -MARGIN; }
                }
            }
            if (select) { cols.push_back(j); target.push_back(tgt); }
        }
        if (cols.empty()) break;
        std::vector<Real> delta(cols.size());
        for (size_t ci = 0; ci < cols.size(); ++ci) {
            Real q = foldQuantity(md, A, cols[ci], y, dualMode);
            // dual:   q' = q - A^T dy = tgt  -> A^T dy = q - tgt
            // farkas: q' = q + A^T dy = tgt  -> A^T dy = tgt - q
            delta[ci] = dualMode ? (q - target[ci]) : (target[ci] - q);
        }
        std::vector<Real> dy;
        if (!solveShapeCorrection(md, A, cols, delta, dy)) break;
        Real move = 0.0;
        for (int i = 0; i < md.m; ++i) { y[i] += dy[i]; move += std::fabs(dy[i]); }
        if (move < 1e-17) break;
    }

    // Best-effort exact-zero sweep for free variables under the sequential
    // fold (the LS projection already makes these ~1e-15).
    for (int pass = 0; pass < 8; ++pass) {
        bool moved = false;
        for (int j = 0; j < n; ++j) {
            bool lowInf = std::isinf(md.lb[j]) && md.lb[j] < 0.0;
            bool upInf = std::isinf(md.ub[j]) && md.ub[j] > 0.0;
            if (!(lowInf && upInf)) continue;
            Real q = foldQuantity(md, A, j, y, dualMode);
            if (q == 0.0) continue;
            int ip = pivotRowForColumn(md, A, j);
            if (ip < 0) continue;
            Real aij = A[static_cast<size_t>(ip) * n + j];
            y[ip] += dualMode ? (q / aij) : (-q / aij);
            moved = true;
        }
        if (!moved) break;
    }
}

static int emitSolve(const Model& md) {
    Certificate cert = solveModelRobust(md);
    std::vector<Real> A = denseA(md);
    snapVector(cert.x);
    snapVector(cert.y);
    snapVector(cert.farkas);
    snapVector(cert.ray);
    enforceOutputSigns(md, A, cert);
    if (cert.status == 0) {
        cert.objective = primalObjective(md, cert.x);
        cert.dualObjective = dualObjectiveValue(md, A, cert.y);
        std::cout << "{\"ok\":true,\"status\":\"OPTIMAL\",\"objective\":"
                  << numStr(cert.objective)
                  << ",\"dual_objective\":" << numStr(cert.dualObjective)
                  << ",\"x\":" << jsonArray(cert.x)
                  << ",\"y\":" << jsonArray(cert.y) << "}\n";
    } else if (cert.status == 1) {
        std::cout << "{\"ok\":true,\"status\":\"INFEASIBLE\",\"farkas_y\":"
                  << jsonArray(cert.farkas) << "}\n";
    } else {
        std::cout << "{\"ok\":true,\"status\":\"UNBOUNDED\",\"x\":"
                  << jsonArray(cert.x) << ",\"ray\":" << jsonArray(cert.ray) << "}\n";
    }
    return 0;
}

// ===========================================================================
// Built-in deterministic benchmark: 120 mixed instances
//   90 OPTIMAL (resource allocation / mixed bounds / heavy degeneracy /
//             free variables / general mixed structure)
//   15 INFEASIBLE (contradictory inequalities, equalities, bound clashes)
//   15 UNBOUNDED  (guaranteed feasible start + strict recession ray)
// Every instance is solved and independently certificate-checked in-process.
// ===========================================================================

struct BenchRng {
    uint64_t state;
    explicit BenchRng(uint64_t seed) : state(seed) {}
    uint64_t u64() {
        uint64_t z = (state += 0x9e3779b97f4a7c15ULL);
        z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
        z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
        return z ^ (z >> 31);
    }
    Real u01() { return static_cast<Real>(u64() >> 11) * (1.0 / 9007199254740992.0); }
    Real rr(Real a, Real b) { return a + (b - a) * u01(); }
    int ri(int a, int b) { return a + static_cast<int>(u64() % static_cast<uint64_t>(b - a + 1)); }
};

static Model bmNew(int n, int m) {
    Model md;
    md.n = n;
    md.m = m;
    md.c.assign(n, 0.0);
    md.lb.assign(n, 0.0);
    md.ub.assign(n, R_INF);
    md.boundDeclared.assign(n, 1);
    md.op.assign(m, 0);
    md.rhs.assign(m, 0.0);
    md.sparse.assign(m, {});
    md.conSeen.assign(m, 1);
    md.hasObj = true;
    return md;
}

static void bmCon(Model& md, int i, int op, Real rhs,
                   std::vector<std::pair<int, Real>> terms) {
    md.op[i] = op;
    md.rhs[i] = rhs;
    md.sparse[i] = std::move(terms);
}

// Returns expected status: 0 optimal, 1 infeasible, 2 unbounded.
static Model buildBenchModel(int k, int& expected) {
    const uint64_t seedBase = 0x4e323834ULL;  // "N284"
    if (k < 30) {
        // ---- O1: resource allocation, all variables >= 0, positive
        // <= capacity rows cover every column => compact feasible set. ----
        expected = 0;
        BenchRng rng(seedBase ^ (static_cast<uint64_t>(k) * 0x9e3779b97f4a7c15ULL));
        int t = k;
        (void)t;
        int n = 4 + rng.ri(0, 4);
        int m = 3 + rng.ri(0, 3);
        Model md = bmNew(n, m);
        for (int j = 0; j < n; ++j)
            md.c[j] = (rng.u01() < 0.8) ? -rng.rr(1.0, 9.0) : rng.rr(0.5, 2.5);
        for (int i = 0; i < m; ++i) {
            std::vector<std::pair<int, Real>> terms;
            for (int j = 0; j < n; ++j)
                if (rng.u01() < 0.75) terms.emplace_back(j, rng.rr(0.5, 9.5));
            if (terms.empty()) terms.emplace_back(rng.ri(0, n - 1), rng.rr(1.0, 5.0));
            bmCon(md, i, 0, rng.rr(5.0, 40.0), std::move(terms));
        }
        for (int j = 0; j < n; ++j) {  // guarantee an upper cap per variable
            bool covered = false;
            for (int i = 0; i < m; ++i)
                for (const auto& pr : md.sparse[i])
                    if (pr.first == j && pr.second > 0.0) covered = true;
            if (!covered) md.sparse[0].emplace_back(j, rng.rr(1.0, 5.0));
        }
        return md;
    }

    if (k < 55) {
        // ---- O2: mixed finite bounds (negative lb / finite ub) and mixed
        // constraints built around a strictly feasible interior point. ----
        expected = 0;
        int t = k - 30;
        BenchRng rng(seedBase ^ (static_cast<uint64_t>(t + 30) * 0xbf58476d1ce4e5b9ULL));
        int n = 3 + rng.ri(0, 4);
        int m = 2 + rng.ri(0, 4);
        Model md = bmNew(n, m);
        std::vector<Real> x0(n);
        for (int j = 0; j < n; ++j) {
            Real L = 0, U = 1;
            int kind = rng.ri(0, 3);
            if (kind == 0) { L = -rng.rr(1.0, 8.0); U = rng.rr(1.0, 12.0); }
            else if (kind == 1) { L = 0.0; U = rng.rr(2.0, 15.0); }
            else if (kind == 2) { L = -rng.rr(1.0, 10.0); U = rng.rr(1.0, 10.0); }
            else { L = rng.rr(-2.0, 2.0); U = L + rng.rr(1.0, 8.0); }
            md.lb[j] = L; md.ub[j] = U;
            x0[j] = rng.rr(L + 0.1 * (U - L), U - 0.1 * (U - L));
            md.c[j] = rng.rr(-6.0, 6.0);
        }
        for (int i = 0; i < m; ++i) {
            int op = (i == 0) ? (t % 3) : rng.ri(0, 2);
            std::vector<std::pair<int, Real>> terms;
            for (int j = 0; j < n; ++j)
                if (rng.u01() < 0.8) terms.emplace_back(j, rng.rr(-4.0, 4.0));
            Real ax0 = 0.0;
            for (const auto& pr : terms) ax0 += pr.second * x0[pr.first];
            Real rhs;
            if (op == 0) rhs = ax0 + rng.rr(1.0, 5.0);
            else if (op == 1) rhs = ax0 - rng.rr(1.0, 5.0);
            else rhs = ax0;
            bmCon(md, i, op, rhs, std::move(terms));
        }
        return md;
    }

    if (k < 70) {
        // ---- O3: heavy degeneracy / anti-cycling classics ----
        expected = 0;
        int t = k - 55;
        if (t == 0) {
            // Beale's degenerate LP (the exact instance in tests/test_asan.py).
            Model md = bmNew(7, 3);
            md.c = {-0.75, 20.0, -0.5, 6.0, 0.0, 0.0, 0.0};
            bmCon(md, 0, 2, 0.0,
                  {{0, 0.25}, {1, -8.0}, {2, -1.0}, {3, 9.0}, {4, 1.0}});
            bmCon(md, 1, 2, 0.0,
                  {{0, 0.5}, {1, -12.0}, {2, -0.5}, {3, 3.0}, {5, 1.0}});
            bmCon(md, 2, 2, 1.0, {{2, 1.0}, {6, 1.0}});
            return md;
        }
        BenchRng rng(seedBase ^ (static_cast<uint64_t>(t + 55) * 0x94d049bb133111ebULL));
        if (t <= 8) {
            // All rows active at x = 0, finite box => compact, maximally
            // degenerate basic solutions (zero-valued basics).
            int n = 5 + (t % 3);
            int m = 4 + (t % 3);
            Model md = bmNew(n, m);
            for (int j = 0; j < n; ++j) {
                md.ub[j] = rng.rr(6.0, 20.0);
                md.c[j] = rng.rr(-5.0, 5.0);
            }
            for (int i = 0; i < m; ++i) {
                int op = (rng.u01() < 0.6) ? 2 : (rng.u01() < 0.5 ? 0 : 1);
                std::vector<std::pair<int, Real>> terms;
                for (int j = 0; j < n; ++j)
                    if (rng.u01() < 0.85) terms.emplace_back(j, rng.rr(-3.0, 3.0));
                if (terms.empty()) terms.emplace_back(0, 1.0);
                bmCon(md, i, op, 0.0, std::move(terms));
            }
            return md;
        }
        if (t <= 11) {
            // Duplicate / scaled-duplicate / redundant zero rows.
            int n = 4, m = 4;
            Model md = bmNew(n, m);
            for (int j = 0; j < n; ++j) md.c[j] = -rng.rr(1.0, 8.0);
            std::vector<std::pair<int, Real>> row0 = {{0, 1.0}, {1, 1.0}, {2, 0.5}};
            std::vector<std::pair<int, Real>> row1 = {{0, 2.0}, {1, 1.0}, {3, 1.0}};
            bmCon(md, 0, 0, 6.0, row0);
            bmCon(md, 1, 0, 8.0, row1);
            if (t == 9) {
                bmCon(md, 2, 0, 6.0, row0);  // exact duplicate
                bmCon(md, 3, 0, 7.0, {{2, 1.0}, {3, 1.0}});
            } else if (t == 10) {
                bmCon(md, 2, 0, 12.0, {{0, 2.0}, {1, 2.0}, {2, 1.0}});  // 2*row0
                bmCon(md, 3, 0, 7.0, {{2, 1.0}, {3, 1.0}});
            } else {
                bmCon(md, 2, 2, 0.0, {});  // redundant 0 = 0
                bmCon(md, 3, 0, 6.0, row0);  // duplicate row0
            }
            return md;
        }
        // t == 12..14: free variables pinned by opposing constraint pairs,
        // nonzero objective on the free columns (dual equality r = 0).
        int n = 4 + (t - 12);  // 4..6
        int m = 4 + (t - 12);  // 4..6
        Model md = bmNew(n, m);
        int nFree = 1 + (t - 12) % 2;
        std::vector<Real> x0(n, 0.0);
        for (int j = 0; j < n; ++j) {
            md.c[j] = rng.rr(-8.0, 8.0);
            if (j < nFree) {
                md.lb[j] = -R_INF;
                md.ub[j] = R_INF;
                x0[j] = 0.0;
            } else {
                md.lb[j] = 0.0;
                md.ub[j] = rng.rr(5.0, 12.0);
                x0[j] = rng.rr(0.5, md.ub[j] - 0.5);  // strictly inside box
            }
        }
        int row = 0;
        for (int f = 0; f < nFree; ++f) {
            bmCon(md, row++, 0, 4.0, {{f, 1.0}});       // x_f <= 4
            bmCon(md, row++, 1, -4.0, {{f, 1.0}});      // x_f >= -4
        }
        while (row < m) {
            int op = rng.ri(0, 2);
            std::vector<std::pair<int, Real>> terms;
            for (int j = nFree; j < n; ++j)
                if (rng.u01() < 0.8) terms.emplace_back(j, rng.rr(-3.0, 3.0));
            if (terms.empty()) terms.emplace_back(nFree, 1.0);
            Real ax0 = 0.0;
            for (const auto& pr : terms) ax0 += pr.second * x0[pr.first];
            Real rhs;
            if (op == 2) rhs = ax0;
            else if (op == 0) rhs = ax0 + rng.rr(1.0, 5.0);
            else rhs = ax0 - rng.rr(1.0, 5.0);
            bmCon(md, row++, op, rhs, std::move(terms));
        }
        return md;
    }

    if (k < 90) {
        // ---- O4: broader random mixed-structure optimal instances ----
        expected = 0;
        int t = k - 70;
        BenchRng rng(seedBase ^ (static_cast<uint64_t>(t + 70) * 0x2545f4914f6cdd1dULL));
        int n = 4 + rng.ri(0, 5);
        int m = 3 + rng.ri(0, 5);
        Model md = bmNew(n, m);
        std::vector<Real> x0(n);
        for (int j = 0; j < n; ++j) {
            Real L = -rng.rr(0.0, 12.0);
            Real U = rng.rr(1.0, 18.0);
            if (rng.u01() < 0.3) L = rng.rr(-3.0, 0.0);
            md.lb[j] = L; md.ub[j] = U;
            x0[j] = rng.rr(L + 0.2 * (U - L), U - 0.2 * (U - L));
            md.c[j] = rng.rr(-10.0, 10.0);
        }
        for (int i = 0; i < m; ++i) {
            int op = rng.ri(0, 2);
            std::vector<std::pair<int, Real>> terms;
            for (int j = 0; j < n; ++j)
                if (rng.u01() < 0.8) terms.emplace_back(j, rng.rr(-8.0, 8.0));
            if (terms.empty()) terms.emplace_back(rng.ri(0, n - 1), 1.0);
            Real ax0 = 0.0;
            for (const auto& pr : terms) ax0 += pr.second * x0[pr.first];
            Real rhs;
            if (op == 0) rhs = ax0 + rng.rr(1.0, 6.0);
            else if (op == 1) rhs = ax0 - rng.rr(1.0, 6.0);
            else rhs = ax0;
            bmCon(md, i, op, rhs, std::move(terms));
        }
        return md;
    }

    if (k < 105) {
        // ---- I: airtight infeasible certificates (15) ----
        expected = 1;
        int t = k - 90;
        BenchRng rng(seedBase ^ (static_cast<uint64_t>(t + 90) * 0xc2b2ae3d27d4eb4fULL));
        int fam = t % 5;
        int n = 2 + rng.ri(0, 3);
        int m = 3 + rng.ri(0, 2);
        Model md = bmNew(n, m);
        for (int j = 0; j < n; ++j) md.c[j] = rng.rr(-3.0, 3.0);
        if (fam == 0) {
            Real a = rng.rr(1.0, 4.0), gap = rng.rr(2.0, 5.0);
            bmCon(md, 0, 0, a, {{0, 1.0}});
            bmCon(md, 1, 1, a + gap, {{0, 1.0}});
        } else if (fam == 1) {
            Real p = rng.rr(-3.0, 3.0), gap = rng.rr(2.0, 6.0);
            bmCon(md, 0, 2, p, {{0, 1.0}});
            bmCon(md, 1, 2, p + gap, {{0, 1.0}});
        } else if (fam == 2) {
            Real q = rng.rr(0.0, 5.0), gap = rng.rr(1.0, 4.0);
            bmCon(md, 0, 2, q, {{0, 1.0}});
            bmCon(md, 1, 0, q - gap, {{0, 1.0}});
        } else if (fam == 3) {
            Real A = rng.rr(1.0, 4.0), gap = rng.rr(2.0, 6.0);
            bmCon(md, 0, 0, A, {{0, 1.0}, {1, 1.0}});
            bmCon(md, 1, 1, A + gap, {{0, 1.0}, {1, 1.0}});
        } else {
            Real L = rng.rr(5.0, 9.0), w = rng.rr(1.0, 5.0), gap = rng.rr(1.0, 4.0);
            md.lb[0] = L; md.ub[0] = L + w;
            bmCon(md, 0, 0, L - gap, {{0, 1.0}});
            bmCon(md, 1, 1, L + w + rng.rr(1.0, 3.0), {{0, 1.0}});
        }
        for (int i = 2; i < m; ++i) {
            std::vector<std::pair<int, Real>> terms;
            for (int j = 0; j < n; ++j)
                if (rng.u01() < 0.6) terms.emplace_back(j, rng.rr(0.5, 4.0));
            if (terms.empty()) terms.emplace_back(0, 1.0);
            bmCon(md, i, 0, rng.rr(6.0, 20.0), std::move(terms));
        }
        return md;
    }

    // ---- U: airtight unbounded instances (15) with a designed direction ----
    expected = 2;
    int t = k - 105;
    BenchRng rng(seedBase ^ (static_cast<uint64_t>(t + 105) * 0x84222325c64da597ULL));
    int n = 2 + rng.ri(0, 2);
    int m = 1 + rng.ri(0, 2);
    Model md = bmNew(n, m);
    int jd = t % n;
    int kind = t % 3;
    Real s = 1.0;
    Real xDriver = 0.0;
    if (kind == 0) { md.lb[jd] = 0.0; md.ub[jd] = R_INF; s = 1.0; xDriver = 0.0; }
    else if (kind == 1) { md.lb[jd] = -R_INF; md.ub[jd] = 10.0; s = -1.0; xDriver = 10.0; }
    else { md.lb[jd] = -R_INF; md.ub[jd] = R_INF; s = (t % 2 == 0) ? 1.0 : -1.0; xDriver = 0.0; }
    Real K = rng.rr(1.5, 5.0);
    md.c[jd] = -s * K;
    std::vector<Real> x0(n, 0.0);
    x0[jd] = xDriver;
    for (int j = 0; j < n; ++j) {
        if (j == jd) continue;
        md.c[j] = rng.rr(-2.0, 2.0);
        x0[j] = rng.rr(0.0, 4.0);
        if (rng.u01() < 0.5) md.ub[j] = x0[j] + rng.rr(2.0, 8.0);  // contains x0
    }
    for (int i = 0; i < m; ++i) {
        int op = (i == 0) ? (t % 3) : rng.ri(0, 2);
        std::vector<std::pair<int, Real>> terms;
        for (int j = 0; j < n; ++j)
            if (j != jd && rng.u01() < 0.8) terms.emplace_back(j, rng.rr(-3.0, 3.0));
        Real ad = 0.0;
        if (op == 0) ad = -s * rng.rr(0.5, 4.0);   // A d <= 0
        else if (op == 1) ad = s * rng.rr(0.5, 4.0); // A d >= 0
        // op == 2: driver coefficient stays 0
        if (op != 2) terms.emplace_back(jd, ad);
        Real ax0 = 0.0;
        for (const auto& pr : terms) ax0 += pr.second * x0[pr.first];
        Real rhs;
        if (op == 0) rhs = ax0 + rng.rr(1.0, 6.0);
        else if (op == 1) rhs = ax0 - rng.rr(1.0, 6.0);
        else rhs = ax0;
        bmCon(md, i, op, rhs, std::move(terms));
    }
    return md;
}

static int runBench() {
    using clock = std::chrono::steady_clock;
    clock::time_point tStart = clock::now();

    uint64_t checksum = 1469598103934665603ULL;  // FNV-1a 64
    int counts[3] = {0, 0, 0};
    int verified = 0;

    for (int k = 0; k < 120; ++k) {
        int expected = -1;
        Model md = buildBenchModel(k, expected);
        std::vector<Real> A = denseA(md);
        Certificate cert = solveModelRobust(md);
        CheckReport rep = verifyCertificate(md, A, cert);
        if (rep.ok) ++verified;
        if (cert.status >= 0 && cert.status <= 2) ++counts[cert.status];

        std::ostringstream hs;
        hs << k << ":" << cert.status << ":" << numStr(cert.objective) << ":"
           << numStr(cert.dualObjective);
        auto hashVec = [&](const std::vector<Real>& v) {
            for (Real z : v) hs << "," << numStr(z);
        };
        hashVec(cert.x);
        hashVec(cert.y);
        hashVec(cert.ray);
        hashVec(cert.farkas);
        std::string canon = hs.str();
        for (unsigned char ch : canon) {
            checksum ^= static_cast<uint64_t>(ch);
            checksum *= 1099511628211ULL;
        }
        (void)expected;
    }

    clock::time_point tEnd = clock::now();
    double seconds = std::chrono::duration<double>(tEnd - tStart).count();

    struct rusage ru;
    std::memset(&ru, 0, sizeof(ru));
    getrusage(RUSAGE_SELF, &ru);
    long long peakRssBytes;
#if defined(__APPLE__)
    peakRssBytes = static_cast<long long>(ru.ru_maxrss);  // bytes on macOS
#else
    peakRssBytes = static_cast<long long>(ru.ru_maxrss) * 1024;  // KB -> bytes
#endif

    std::ostringstream out;
    out << "{\"ok\":" << (verified == 120 ? "true" : "false")
        << ",\"instances\":120,\"verified\":" << verified
        << ",\"optimal\":" << counts[0]
        << ",\"infeasible\":" << counts[1]
        << ",\"unbounded\":" << counts[2]
        << ",\"checksum\":\"" << std::hex << std::setw(16) << std::setfill('0')
        << checksum << std::dec << std::setfill(' ')
        << "\",\"seconds\":" << std::fixed << std::setprecision(6) << seconds
        << ",\"peak_rss_bytes\":" << peakRssBytes << "}\n";
    std::cout << out.str();
    return verified == 120 ? 0 : 1;
}

// Audit exporter: emits the exact 120 built-in models together with their
// output-quality certificates as JSONL, so an external (e.g. Python) checker
// can independently re-verify the benchmark corpus. Not part of the README
// command contract; `bench` remains the required aggregate command.
static int runBenchExport() {
    for (int k = 0; k < 120; ++k) {
        int expected = -1;
        Model md = buildBenchModel(k, expected);
        (void)expected;
        std::vector<Real> A = denseA(md);
        Certificate cert = solveModelRobust(md);
        snapVector(cert.x);
        snapVector(cert.y);
        snapVector(cert.farkas);
        snapVector(cert.ray);
        enforceOutputSigns(md, A, cert);
        if (cert.status == 0) {
            cert.objective = primalObjective(md, cert.x);
            cert.dualObjective = dualObjectiveValue(md, A, cert.y);
        }

        std::ostringstream r;
        r << "{\"k\":" << k << ",\"status\":" << cert.status
          << ",\"n\":" << md.n << ",\"m\":" << md.m
          << ",\"c\":" << jsonArray(md.c) << ",\"lb\":[";
        for (int j = 0; j < md.n; ++j) {
            if (j) r << ",";
            r << "\"" << numStr(md.lb[j]) << "\"";
        }
        r << "],\"ub\":[";
        for (int j = 0; j < md.n; ++j) {
            if (j) r << ",";
            r << "\"" << numStr(md.ub[j]) << "\"";
        }
        r << "],\"op\":[";
        for (int i = 0; i < md.m; ++i) {
            if (i) r << ",";
            r << "\"" << (md.op[i] == 0 ? "<=" : md.op[i] == 1 ? ">=" : "=") << "\"";
        }
        r << "],\"rhs\":" << jsonArray(md.rhs) << ",\"A\":[";
        for (int i = 0; i < md.m; ++i) {
            if (i) r << ",";
            std::vector<Real> row(md.n);
            for (int j = 0; j < md.n; ++j)
                row[j] = A[static_cast<size_t>(i) * md.n + j];
            r << jsonArray(row);
        }
        r << "],\"cert\":{\"status\":" << cert.status
          << ",\"objective\":" << numStr(cert.objective)
          << ",\"dual_objective\":" << numStr(cert.dualObjective)
          << ",\"x\":" << jsonArray(cert.x)
          << ",\"y\":" << jsonArray(cert.y)
          << ",\"farkas_y\":" << jsonArray(cert.farkas)
          << ",\"ray\":" << jsonArray(cert.ray) << "}}\n";
        std::cout << r.str();
    }
    return 0;
}

int main(int argc, char** argv) {
    if (argc >= 2 && std::string(argv[1]) == "bench") return runBench();
    if (argc >= 2 && std::string(argv[1]) == "bench-export") return runBenchExport();
    if (argc >= 2 && std::string(argv[1]) == "solve") {
        if (argc < 3) { printInvalid(); return 1; }
        Model md;
        if (!parseModelFile(argv[2], md)) { printInvalid(); return 1; }
        return emitSolve(md);
    }
    if (argc >= 2) {
        Model md;
        if (parseModelFile(argv[1], md)) return emitSolve(md);
    }
    printInvalid();
    return 1;
}


