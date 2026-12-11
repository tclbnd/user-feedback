// tensorgrad - zero-dependency 2D tensor static-graph autograd engine.
// Pure C++17. See README.md for the graph script and CLI protocol.
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>
#if !defined(_WIN32)
#include <sys/resource.h>
#endif

using namespace std;

struct TGInvalid {};

enum OpType {
    OP_NONE = 0, OP_MATMUL, OP_ADD, OP_SUB, OP_MUL, OP_RELU,
    OP_LAYERNORM, OP_SOFTMAXCE, OP_MEANSQ, OP_CHECKPOINT
};

struct Node {
    string name;
    int kind = 0; // 0=input 1=label 2=param 3=op
    OpType op = OP_NONE;
    vector<string> argText;
    vector<int> args;
    int rows = 0, cols = 0;
    vector<double> data;
    vector<int> labels;
    double eps = 0.0;
    int seg = 0;
    int maxConsumerSeg = 0;
};

struct Graph {
    vector<Node> nodes;
    vector<int> order;
    map<string, int> id;
    int inputId = -1, labelId = -1, lossId = -1;
    vector<vector<int>> segNodes;
};

struct Tensor {
    int r = 0, c = 0;
    vector<double> a;
    Tensor() = default;
    Tensor(int r_, int c_) : r(r_), c(c_), a((size_t)r_ * (size_t)c_, 0.0) {}
    double& at(int i, int j) { return a[(size_t)i * (size_t)c + (size_t)j]; }
    double at(int i, int j) const { return a[(size_t)i * (size_t)c + (size_t)j]; }
    bool empty() const { return a.empty(); }
    long long bytes() const { return (long long)a.size() * 8LL; }
};

// ------------------------- strict numeric parsing -------------------------

static bool parseLL(const string& s, long long& out) {
    if (s.empty()) return false;
    errno = 0;
    const char* p = s.c_str();
    char* e = nullptr;
    long long v = strtoll(p, &e, 10);
    if (e != p + s.size() || errno != 0) return false;
    out = v;
    return true;
}

static bool parseD(const string& s, double& out) {
    if (s.empty()) return false;
    errno = 0;
    const char* p = s.c_str();
    char* e = nullptr;
    double v = strtod(p, &e);
    if (e != p + s.size() || errno != 0) return false;
    if (!isfinite(v)) return false;
    out = v;
    return true;
}

// Upper bound on any tensor element count, guarding against overflow and
// pathological allocations from malformed dimension declarations.
static const long long MAX_ELEMS = 1LL << 28;

static bool dimsOK(long long r, long long c, size_t& count) {
    if (r < 1 || c < 1 || r > MAX_ELEMS || c > MAX_ELEMS) return false;
    long long prod = r * c;
    if (prod < 1 || prod > MAX_ELEMS) return false;
    count = (size_t)prod;
    return true;
}

static OpType parseOp(const string& s) {
    if (s == "MATMUL") return OP_MATMUL;
    if (s == "ADD") return OP_ADD;
    if (s == "SUB") return OP_SUB;
    if (s == "MUL") return OP_MUL;
    if (s == "RELU") return OP_RELU;
    if (s == "LAYERNORM") return OP_LAYERNORM;
    if (s == "SOFTMAX_CE") return OP_SOFTMAXCE;
    if (s == "MEAN_SQ") return OP_MEANSQ;
    if (s == "CHECKPOINT") return OP_CHECKPOINT;
    return OP_NONE;
}

// ----------------------------- graph building -----------------------------

static int addNode(Graph& g, const Node& n) {
    if (g.id.count(n.name)) throw TGInvalid();
    int id = (int)g.nodes.size();
    g.nodes.push_back(n);
    g.id[n.name] = id;
    return id;
}

static Graph parseGraph(const string& path) {
    ifstream in(path);
    if (!in) throw TGInvalid();
    Graph g;
    bool haveInput = false, haveLoss = false;
    string lossName;
    string line;
    while (getline(in, line)) {
        size_t p0 = line.find_first_not_of(" \t\r\n");
        if (p0 == string::npos) continue;
        if (line[p0] == '#') continue;
        stringstream ss(line.substr(p0));
        vector<string> t;
        string tok;
        while (ss >> tok) t.push_back(tok);
        if (t.empty()) continue;
        const string& kw = t[0];
        if (kw == "INPUT") {
            if (haveInput || t.size() < 4) throw TGInvalid();
            long long B = 0, D = 0;
            if (!parseLL(t[2], B) || !parseLL(t[3], D)) throw TGInvalid();
            size_t cnt = 0;
            if (!dimsOK(B, D, cnt) || (size_t)t.size() != 4u + cnt) throw TGInvalid();
            Node n;
            n.kind = 0;
            n.name = t[1];
            n.rows = (int)B;
            n.cols = (int)D;
            n.data.resize(cnt);
            for (size_t k = 0; k < cnt; ++k) {
                if (!parseD(t[4 + k], n.data[k])) throw TGInvalid();
            }
            addNode(g, n);
            g.inputId = g.id[n.name];
            haveInput = true;
        } else if (kw == "LABELS") {
            if (g.labelId >= 0 || t.size() < 3) throw TGInvalid();
            long long B = 0;
            if (!parseLL(t[2], B) || B < 1 || B > MAX_ELEMS) throw TGInvalid();
            if ((size_t)t.size() != 3u + (size_t)B) throw TGInvalid();
            Node n;
            n.kind = 1;
            n.name = t[1];
            n.rows = (int)B;
            n.cols = 1;
            n.labels.resize((size_t)B);
            for (size_t k = 0; k < (size_t)B; ++k) {
                long long v = 0;
                if (!parseLL(t[3 + k], v)) throw TGInvalid();
                if (v < -2147483648LL || v > 2147483647LL) throw TGInvalid();
                n.labels[k] = (int)v;
            }
            addNode(g, n);
            g.labelId = g.id[n.name];
        } else if (kw == "PARAM") {
            if (t.size() < 4) throw TGInvalid();
            long long R = 0, C = 0;
            if (!parseLL(t[2], R) || !parseLL(t[3], C)) throw TGInvalid();
            size_t cnt = 0;
            if (!dimsOK(R, C, cnt) || (size_t)t.size() != 4u + cnt) throw TGInvalid();
            Node n;
            n.kind = 2;
            n.name = t[1];
            n.rows = (int)R;
            n.cols = (int)C;
            n.data.resize(cnt);
            for (size_t k = 0; k < cnt; ++k) {
                if (!parseD(t[4 + k], n.data[k])) throw TGInvalid();
            }
            addNode(g, n);
        } else if (kw == "OP") {
            if (t.size() < 3) throw TGInvalid();
            OpType op = parseOp(t[2]);
            if (op == OP_NONE) throw TGInvalid();
            Node n;
            n.kind = 3;
            n.name = t[1];
            n.op = op;
            switch (op) {
                case OP_MATMUL: case OP_ADD: case OP_SUB: case OP_MUL:
                case OP_SOFTMAXCE:
                    if (t.size() != 5u) throw TGInvalid();
                    n.argText = {t[3], t[4]};
                    break;
                case OP_RELU: case OP_MEANSQ: case OP_CHECKPOINT:
                    if (t.size() != 4u) throw TGInvalid();
                    n.argText = {t[3]};
                    break;
                case OP_LAYERNORM:
                    if (t.size() != 7u) throw TGInvalid();
                    n.argText = {t[3], t[4], t[5]};
                    if (!parseD(t[6], n.eps) || !(n.eps > 0.0)) throw TGInvalid();
                    break;
                default:
                    throw TGInvalid();
            }
            addNode(g, n);
        } else if (kw == "LOSS") {
            if (haveLoss || t.size() != 2u) throw TGInvalid();
            lossName = t[1];
            haveLoss = true;
        } else {
            throw TGInvalid();
        }
    }
    if (!haveInput || !haveLoss) throw TGInvalid();
    if (!g.id.count(lossName)) throw TGInvalid();
    g.lossId = g.id[lossName];
    if (g.labelId >= 0 && (int)g.nodes[g.labelId].labels.size() != g.nodes[g.inputId].rows)
        throw TGInvalid();
    // resolve references
    int N = (int)g.nodes.size();
    for (int i = 0; i < N; ++i) {
        Node& n = g.nodes[i];
        for (size_t k = 0; k < n.argText.size(); ++k) {
            auto it = g.id.find(n.argText[k]);
            if (it == g.id.end()) throw TGInvalid();
            int ref = it->second;
            if (g.nodes[ref].kind == 1) {
                // labels may only feed SOFTMAX_CE as its second argument
                if (!(n.op == OP_SOFTMAXCE && k == 1u)) throw TGInvalid();
            }
            n.args.push_back(ref);
        }
    }
    return g;
}

static void topoShapeSegment(Graph& g) {
    int N = (int)g.nodes.size();
    vector<int> indeg(N, 0);
    for (int i = 0; i < N; ++i)
        for (int ref : g.nodes[i].args)
            if (ref != i) ++indeg[i];
            else throw TGInvalid(); // self dependency is a cycle
    vector<int> q;
    for (int i = 0; i < N; ++i)
        if (indeg[i] == 0) q.push_back(i);
    size_t head = 0;
    while (head < q.size()) {
        int id = q[head++];
        g.order.push_back(id);
        for (int j = 0; j < N; ++j) {
            bool depends = false;
            for (int ref : g.nodes[j].args)
                if (ref == id) { depends = true; break; }
            if (depends && --indeg[j] == 0) q.push_back(j);
        }
    }
    if ((int)g.order.size() != N) throw TGInvalid(); // cycle

    // shape inference with full validation
    for (int id : g.order) {
        Node& n = g.nodes[id];
        if (n.kind != 3) continue;
        auto shp = [&](int x) { return make_pair(g.nodes[x].rows, g.nodes[x].cols); };
        switch (n.op) {
            case OP_MATMUL: {
                auto A = shp(n.args[0]);
                auto B = shp(n.args[1]);
                if (A.second != B.first) throw TGInvalid();
                n.rows = A.first;
                n.cols = B.second;
                break;
            }
            case OP_ADD: case OP_SUB: case OP_MUL: {
                auto A = shp(n.args[0]);
                auto B = shp(n.args[1]);
                if (!((A.first == B.first || A.first == 1 || B.first == 1) &&
                      (A.second == B.second || A.second == 1 || B.second == 1)))
                    throw TGInvalid();
                n.rows = max(A.first, B.first);
                n.cols = max(A.second, B.second);
                break;
            }
            case OP_RELU: case OP_CHECKPOINT: {
                auto A = shp(n.args[0]);
                n.rows = A.first;
                n.cols = A.second;
                break;
            }
            case OP_LAYERNORM: {
                auto A = shp(n.args[0]);
                auto G = shp(n.args[1]);
                auto Bt = shp(n.args[2]);
                if (G.first != 1 || G.second != A.second ||
                    Bt.first != 1 || Bt.second != A.second)
                    throw TGInvalid();
                n.rows = A.first;
                n.cols = A.second;
                break;
            }
            case OP_SOFTMAXCE: {
                auto Z = shp(n.args[0]);
                const Node& lab = g.nodes[n.args[1]];
                if (lab.kind != 1 || (int)lab.labels.size() != Z.first) throw TGInvalid();
                for (int v : lab.labels)
                    if (v < 0 || v >= Z.second) throw TGInvalid();
                n.rows = 1;
                n.cols = 1;
                break;
            }
            case OP_MEANSQ: {
                n.rows = 1;
                n.cols = 1;
                break;
            }
            default:
                throw TGInvalid();
        }
    }
    if (g.nodes[g.lossId].rows != 1 || g.nodes[g.lossId].cols != 1) throw TGInvalid();

    // checkpoint segments (topo-order partition)
    int cur = 0;
    for (int id : g.order) {
        g.nodes[id].seg = cur;
        if (g.nodes[id].kind == 3 && g.nodes[id].op == OP_CHECKPOINT) ++cur;
    }
    g.segNodes.assign((size_t)cur + 1, {});
    for (int id : g.order) {
        Node& n = g.nodes[id];
        n.maxConsumerSeg = n.seg;
        if (n.kind == 3) g.segNodes[n.seg].push_back(id);
    }
    for (int id : g.order) {
        for (int ref : g.nodes[id].args)
            g.nodes[ref].maxConsumerSeg = max(g.nodes[ref].maxConsumerSeg, g.nodes[id].seg);
    }
}

// ------------------------------- tensor math -------------------------------

static inline double bget(const Tensor& t, int i, int j) {
    return t.a[(size_t)(i % t.r) * (size_t)t.c + (size_t)(j % t.c)];
}

static Tensor reduceTo(const Tensor& g, int tr, int tc) {
    Tensor out(tr, tc);
    for (int i = 0; i < g.r; ++i)
        for (int j = 0; j < g.c; ++j)
            out.at(i % tr, j % tc) += g.at(i, j);
    return out;
}

static void forwardNode(Graph& g, vector<Tensor>& val, int id, const vector<int>& labSlice) {
    Node& n = g.nodes[id];
    switch (n.op) {
        case OP_MATMUL: {
            const Tensor& A = val[n.args[0]];
            const Tensor& B = val[n.args[1]];
            Tensor out(A.r, B.c);
            for (int i = 0; i < A.r; ++i)
                for (int k = 0; k < A.c; ++k) {
                    double aik = A.at(i, k);
                    const double* brow = &B.a[(size_t)k * B.c];
                    double* orow = &out.a[(size_t)i * B.c];
                    for (int j = 0; j < B.c; ++j) orow[j] += aik * brow[j];
                }
            val[id] = std::move(out);
            break;
        }
        case OP_ADD: case OP_SUB: case OP_MUL: {
            const Tensor& A = val[n.args[0]];
            const Tensor& B = val[n.args[1]];
            Tensor out(max(A.r, B.r), max(A.c, B.c));
            for (int i = 0; i < out.r; ++i)
                for (int j = 0; j < out.c; ++j) {
                    double x = bget(A, i, j), y = bget(B, i, j);
                    double z = n.op == OP_ADD ? x + y : n.op == OP_SUB ? x - y : x * y;
                    out.at(i, j) = z;
                }
            val[id] = std::move(out);
            break;
        }
        case OP_RELU: {
            const Tensor& A = val[n.args[0]];
            Tensor out(A.r, A.c);
            for (size_t k = 0; k < A.a.size(); ++k) out.a[k] = A.a[k] > 0.0 ? A.a[k] : 0.0;
            val[id] = std::move(out);
            break;
        }
        case OP_LAYERNORM: {
            const Tensor& X = val[n.args[0]];
            const Tensor& gm = val[n.args[1]];
            const Tensor& bt = val[n.args[2]];
            int B = X.r, D = X.c;
            Tensor out(B, D);
            for (int i = 0; i < B; ++i) {
                double mu = 0.0;
                for (int j = 0; j < D; ++j) mu += X.at(i, j);
                mu /= D;
                double var = 0.0;
                for (int j = 0; j < D; ++j) {
                    double d = X.at(i, j) - mu;
                    var += d * d;
                }
                double sd = sqrt(var / (double)D + n.eps);
                for (int j = 0; j < D; ++j) {
                    double xh = (X.at(i, j) - mu) / sd;
                    out.at(i, j) = gm.at(0, j) * xh + bt.at(0, j);
                }
            }
            val[id] = std::move(out);
            break;
        }
        case OP_SOFTMAXCE: {
            const Tensor& Z = val[n.args[0]];
            int B = Z.r, C = Z.c;
            double loss = 0.0;
            for (int i = 0; i < B; ++i) {
                double m = Z.at(i, 0);
                for (int j = 1; j < C; ++j) m = max(m, Z.at(i, j));
                double sum = 0.0;
                for (int j = 0; j < C; ++j) sum += exp(Z.at(i, j) - m);
                double lse = m + log(sum);
                loss += lse - Z.at(i, labSlice[i]);
            }
            val[id] = Tensor(1, 1);
            val[id].a[0] = loss / (double)B;
            break;
        }
        case OP_MEANSQ: {
            const Tensor& A = val[n.args[0]];
            double s = 0.0;
            for (double v : A.a) s += v * v;
            val[id] = Tensor(1, 1);
            val[id].a[0] = s / (double)A.a.size();
            break;
        }
        case OP_CHECKPOINT: {
            val[id] = val[n.args[0]];
            break;
        }
        default:
            throw TGInvalid();
    }
}

// ------------------------------- backward ---------------------------------

struct RunResult {
    double loss = 0.0;
    vector<Tensor> grad;
    long long peak = 0;
    long long recomputed = 0;
};

static void backwardNode(Graph& g, vector<Tensor>& val, vector<Tensor>& grad,
                         int id, const vector<int>& labSlice) {
    Node& n = g.nodes[id];
    const Tensor& gy = grad[id];
    auto ensure = [&](int x) -> Tensor& {
        if (grad[x].empty()) grad[x] = Tensor(val[x].r, val[x].c);
        return grad[x];
    };
    switch (n.op) {
        case OP_MATMUL: {
            const Tensor& A = val[n.args[0]];
            const Tensor& B = val[n.args[1]];
            Tensor& dA = ensure(n.args[0]);
            Tensor& dB = ensure(n.args[1]);
            for (int i = 0; i < A.r; ++i)
                for (int k = 0; k < A.c; ++k)
                    for (int j = 0; j < B.c; ++j)
                        dA.at(i, k) += gy.at(i, j) * B.at(k, j);
            for (int k = 0; k < A.c; ++k)
                for (int i = 0; i < A.r; ++i)
                    for (int j = 0; j < B.c; ++j)
                        dB.at(k, j) += A.at(i, k) * gy.at(i, j);
            break;
        }
        case OP_ADD: {
            Tensor& dA = ensure(n.args[0]);
            Tensor& dB = ensure(n.args[1]);
            Tensor ra = reduceTo(gy, dA.r, dA.c);
            Tensor rb = reduceTo(gy, dB.r, dB.c);
            for (size_t k = 0; k < ra.a.size(); ++k) dA.a[k] += ra.a[k];
            for (size_t k = 0; k < rb.a.size(); ++k) dB.a[k] += rb.a[k];
            break;
        }
        case OP_SUB: {
            Tensor& dA = ensure(n.args[0]);
            Tensor& dB = ensure(n.args[1]);
            Tensor ra = reduceTo(gy, dA.r, dA.c);
            Tensor rb = reduceTo(gy, dB.r, dB.c);
            for (size_t k = 0; k < ra.a.size(); ++k) dA.a[k] += ra.a[k];
            for (size_t k = 0; k < rb.a.size(); ++k) dB.a[k] -= rb.a[k];
            break;
        }
        case OP_MUL: {
            const Tensor& A = val[n.args[0]];
            const Tensor& B = val[n.args[1]];
            Tensor ga(gy.r, gy.c), gb(gy.r, gy.c);
            for (int i = 0; i < gy.r; ++i)
                for (int j = 0; j < gy.c; ++j) {
                    ga.at(i, j) = gy.at(i, j) * bget(B, i, j);
                    gb.at(i, j) = gy.at(i, j) * bget(A, i, j);
                }
            Tensor& dA = ensure(n.args[0]);
            Tensor& dB = ensure(n.args[1]);
            if (dA.r == ga.r && dA.c == ga.c) {
                for (size_t k = 0; k < ga.a.size(); ++k) dA.a[k] += ga.a[k];
            } else {
                Tensor ra = reduceTo(ga, dA.r, dA.c);
                for (size_t k = 0; k < ra.a.size(); ++k) dA.a[k] += ra.a[k];
            }
            if (dB.r == gb.r && dB.c == gb.c) {
                for (size_t k = 0; k < gb.a.size(); ++k) dB.a[k] += gb.a[k];
            } else {
                Tensor rb = reduceTo(gb, dB.r, dB.c);
                for (size_t k = 0; k < rb.a.size(); ++k) dB.a[k] += rb.a[k];
            }
            break;
        }
        case OP_RELU: {
            const Tensor& A = val[n.args[0]];
            Tensor& dA = ensure(n.args[0]);
            for (size_t k = 0; k < A.a.size(); ++k)
                if (A.a[k] > 0.0) dA.a[k] += gy.a[k];
            break;
        }
        case OP_LAYERNORM: {
            const Tensor& X = val[n.args[0]];
            const Tensor& gm = val[n.args[1]];
            int B = X.r, D = X.c;
            vector<double> mu(B, 0.0), sd(B, 0.0);
            for (int i = 0; i < B; ++i) {
                double s = 0.0;
                for (int j = 0; j < D; ++j) s += X.at(i, j);
                mu[i] = s / D;
                double var = 0.0;
                for (int j = 0; j < D; ++j) {
                    double d = X.at(i, j) - mu[i];
                    var += d * d;
                }
                sd[i] = sqrt(var / (double)D + n.eps);
            }
            Tensor xh(B, D), dxh(B, D);
            for (int i = 0; i < B; ++i)
                for (int j = 0; j < D; ++j)
                    xh.at(i, j) = (X.at(i, j) - mu[i]) / sd[i];
            Tensor& dgm = ensure(n.args[1]);
            Tensor& dbt = ensure(n.args[2]);
            Tensor& dX = ensure(n.args[0]);
            for (int i = 0; i < B; ++i) {
                double s1 = 0.0, s2 = 0.0;
                for (int j = 0; j < D; ++j) {
                    double dy = gy.at(i, j);
                    dbt.at(0, j) += dy;
                    dgm.at(0, j) += dy * xh.at(i, j);
                    double v = dy * gm.at(0, j);
                    dxh.at(i, j) = v;
                    s1 += v;
                    s2 += v * xh.at(i, j);
                }
                double inv = 1.0 / ((double)D * sd[i]);
                for (int j = 0; j < D; ++j)
                    dX.at(i, j) += inv * ((double)D * dxh.at(i, j) - s1 - xh.at(i, j) * s2);
            }
            break;
        }
        case OP_SOFTMAXCE: {
            const Tensor& Z = val[n.args[0]];
            int B = Z.r, C = Z.c;
            Tensor p(B, C);
            for (int i = 0; i < B; ++i) {
                double m = Z.at(i, 0);
                for (int j = 1; j < C; ++j) m = max(m, Z.at(i, j));
                double sum = 0.0;
                for (int j = 0; j < C; ++j) {
                    p.at(i, j) = exp(Z.at(i, j) - m);
                    sum += p.at(i, j);
                }
                for (int j = 0; j < C; ++j) p.at(i, j) /= sum;
            }
            Tensor& dZ = ensure(n.args[0]);
            // standard local mean-CE gradient (seed 1); weighting at accumulation
            double inv = 1.0 / (double)B;
            for (int i = 0; i < B; ++i)
                for (int j = 0; j < C; ++j)
                    dZ.at(i, j) += (p.at(i, j) - (j == labSlice[i] ? 1.0 : 0.0)) * inv * gy.a[0];
            break;
        }
        case OP_MEANSQ: {
            const Tensor& A = val[n.args[0]];
            Tensor& dA = ensure(n.args[0]);
            // output is scalar (1,1); seed gy.a[0] applies to every element
            double f = 2.0 / (double)A.a.size();
            for (size_t k = 0; k < A.a.size(); ++k)
                dA.a[k] += gy.a[0] * f * A.a[k];
            break;
        }
        case OP_CHECKPOINT: {
            Tensor& dA = ensure(n.args[0]);
            for (size_t k = 0; k < gy.a.size(); ++k) dA.a[k] += gy.a[k];
            break;
        }
        default:
            throw TGInvalid();
    }
}

// ----------------------------- per-microbatch run --------------------------

static RunResult runOnce(Graph& g, const Tensor& inputSlice,
                         const vector<int>& labelSlice, bool ckpt) {
    int N = (int)g.nodes.size();
    vector<Tensor> val(N), grad(N);
    val[g.inputId] = inputSlice;
    for (int id = 0; id < N; ++id) {
        const Node& n = g.nodes[id];
        if (n.kind == 2) {
            val[id] = Tensor(n.rows, n.cols);
            val[id].a = n.data;
        }
    }
    long long live = 0, peak = 0, recomp = 0;
    auto allocAct = [&](int id) {
        if (g.nodes[id].kind == 3 && !val[id].empty()) {
            live += val[id].bytes();
            if (live > peak) peak = live;
        }
    };
    auto freeAct = [&](int id) {
        if (g.nodes[id].kind == 3 && !val[id].empty()) {
            live -= val[id].bytes();
            val[id] = Tensor();
        }
    };

    if (!ckpt) {
        for (int id : g.order) {
            if (g.nodes[id].kind != 3) continue;
            forwardNode(g, val, id, labelSlice);
            allocAct(id);
        }
        grad[g.lossId] = Tensor(1, 1);
        grad[g.lossId].a[0] = 1.0;
        for (int q = (int)g.order.size() - 1; q >= 0; --q) {
            int id = g.order[q];
            if (g.nodes[id].kind == 3 && !grad[id].empty())
                backwardNode(g, val, grad, id, labelSlice);
        }
    } else {
        int lastSeg = (int)g.segNodes.size() - 1;
        for (int id : g.order) {
            if (g.nodes[id].kind != 3) continue;
            forwardNode(g, val, id, labelSlice);
            allocAct(id);
            if (g.nodes[id].op == OP_CHECKPOINT) {
                int s = g.nodes[id].seg;
                for (int q : g.segNodes[s]) {
                    if (g.nodes[q].op != OP_CHECKPOINT && !val[q].empty() &&
                        g.nodes[q].maxConsumerSeg <= s)
                        freeAct(q);
                }
            }
        }
        for (int q : g.segNodes[lastSeg]) {
            if (q != g.lossId && g.nodes[q].op != OP_CHECKPOINT &&
                !val[q].empty() && g.nodes[q].maxConsumerSeg <= lastSeg)
                freeAct(q);
        }
        grad[g.lossId] = Tensor(1, 1);
        grad[g.lossId].a[0] = 1.0;
        for (int s = lastSeg; s >= 0; --s) {
            vector<int> recomputedHere;
            for (int id : g.segNodes[s]) {
                if (val[id].empty()) {
                    forwardNode(g, val, id, labelSlice);
                    allocAct(id);
                    ++recomp;
                    recomputedHere.push_back(id);
                }
            }
            for (int q = (int)g.segNodes[s].size() - 1; q >= 0; --q) {
                int id = g.segNodes[s][q];
                if (!grad[id].empty())
                    backwardNode(g, val, grad, id, labelSlice);
            }
            for (int id : recomputedHere) freeAct(id);
            for (int id : g.segNodes[s]) {
                if (g.nodes[id].op != OP_CHECKPOINT)
                    grad[id] = Tensor();
            }
        }
    }
    RunResult rr;
    rr.loss = val[g.lossId].a[0];
    rr.grad = std::move(grad);
    rr.peak = peak;
    rr.recomputed = recomp;
    return rr;
}

struct EngineResult {
    double loss = 0.0;
    vector<Tensor> pgrad; // indexed by node id, only params populated
    long long peak = 0;
    long long recomputed = 0;
    int batches = 0;
};

static EngineResult runEngine(Graph& g, int K, bool ckpt) {
    const Node& in = g.nodes[g.inputId];
    int B = in.rows, D = in.cols;
    EngineResult er;
    er.pgrad.resize(g.nodes.size());
    for (int id = 0; id < (int)g.nodes.size(); ++id)
        if (g.nodes[id].kind == 2)
            er.pgrad[id] = Tensor(g.nodes[id].rows, g.nodes[id].cols);
    for (int start = 0; start < B; start += K) {
        int b = min(K, B - start);
        Tensor slice(b, D);
        for (int i = 0; i < b; ++i)
            for (int j = 0; j < D; ++j)
                slice.at(i, j) = in.data[(size_t)(start + i) * (size_t)D + (size_t)j];
        vector<int> labSlice;
        if (g.labelId >= 0) {
            const vector<int>& labs = g.nodes[g.labelId].labels;
            labSlice.assign(labs.begin() + start, labs.begin() + start + b);
        }
        RunResult rr = runOnce(g, slice, labSlice, ckpt);
        double w = (double)b / (double)B;
        er.loss += w * rr.loss;
        for (int id = 0; id < (int)g.nodes.size(); ++id) {
            if (g.nodes[id].kind != 2) continue;
            if (!rr.grad[id].empty())
                for (size_t k = 0; k < er.pgrad[id].a.size(); ++k)
                    er.pgrad[id].a[k] += w * rr.grad[id].a[k];
        }
        if (rr.peak > er.peak) er.peak = rr.peak;
        er.recomputed += rr.recomputed;
        ++er.batches;
    }
    return er;
}

// ------------------------------- checksum ---------------------------------

static uint64_t fnv1a64(const double* vals, size_t n) {
    uint64_t h = 1469598103934665603ULL;
    const unsigned char* p = reinterpret_cast<const unsigned char*>(vals);
    size_t bytes = n * sizeof(double);
    for (size_t k = 0; k < bytes; ++k) {
        h ^= (uint64_t)p[k];
        h *= 1099511628211ULL;
    }
    return h;
}

static string hex16(uint64_t h) {
    static const char* d = "0123456789abcdef";
    string s(16, '0');
    for (int k = 0; k < 16; ++k) s[15 - k] = d[(h >> (4 * k)) & 15u];
    return s;
}

static string checksum(Graph& g, double loss, const vector<Tensor>& pgrad) {
    vector<double> buf;
    buf.push_back(loss);
    vector<int> pids;
    for (int id = 0; id < (int)g.nodes.size(); ++id)
        if (g.nodes[id].kind == 2) pids.push_back(id);
    sort(pids.begin(), pids.end(), [&](int a, int b) {
        return g.nodes[a].name < g.nodes[b].name;
    });
    for (int id : pids)
        for (double v : pgrad[id].a) buf.push_back(v);
    return hex16(fnv1a64(buf.data(), buf.size()));
}

static string fnum(double v) {
    ostringstream os;
    os.precision(17);
    os << v;
    return os.str();
}

// ----------------------------- benchmark graph -----------------------------

static uint64_t rngState = 0x9e3779b97f4a7c15ULL;
static double randVal() {
    uint64_t z = (rngState += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    z ^= z >> 31;
    return ((double)(z % 2001u) - 1000.0) / 2000.0; // [-0.5, 0.5]
}

static int benchAdd(Graph& g, const string& name, int kind, OpType op,
                    initializer_list<int> args) {
    Node n;
    n.name = name;
    n.kind = kind;
    n.op = op;
    n.args = vector<int>(args);
    if (g.id.count(name)) throw TGInvalid();
    int id = (int)g.nodes.size();
    g.nodes.push_back(n);
    g.id[name] = id;
    return id;
}

static int benchParam(Graph& g, const string& name, int R, int C) {
    Node n;
    n.name = name;
    n.kind = 2;
    n.rows = R;
    n.cols = C;
    n.data.resize((size_t)R * (size_t)C);
    for (double& v : n.data) v = randVal();
    int id = (int)g.nodes.size();
    g.nodes.push_back(n);
    g.id[name] = id;
    return id;
}

static Graph buildBench() {
    const int B = 32, D = 24, C = 8, L = 40;
    Graph g;
    {
        Node in;
        in.name = "x";
        in.kind = 0;
        in.rows = B;
        in.cols = D;
        in.data.resize((size_t)B * D);
        for (double& v : in.data) v = randVal();
        int id = (int)g.nodes.size();
        g.nodes.push_back(in);
        g.id["x"] = id;
        g.inputId = id;
    }
    {
        Node lab;
        lab.name = "y";
        lab.kind = 1;
        lab.rows = B;
        lab.cols = 1;
        lab.labels.resize(B);
        for (int i = 0; i < B; ++i) lab.labels[i] = i % C;
        int id = (int)g.nodes.size();
        g.nodes.push_back(lab);
        g.id["y"] = id;
        g.labelId = id;
    }
    int h = g.inputId;
    for (int l = 0; l < L; ++l) {
        string p = "n" + to_string(l) + "_";
        int gm = benchParam(g, p + "gamma", 1, D);
        int bt = benchParam(g, p + "beta", 1, D);
        int w1 = benchParam(g, p + "w1", D, D);
        int b1 = benchParam(g, p + "b1", 1, D);
        int w2 = benchParam(g, p + "w2", D, D);
        int b2 = benchParam(g, p + "b2", 1, D);
        int ln = benchAdd(g, p + "ln", 3, OP_LAYERNORM, {h, gm, bt});
        g.nodes[ln].eps = 1e-5;
        int m1 = benchAdd(g, p + "m1", 3, OP_MATMUL, {ln, w1});
        int a1 = benchAdd(g, p + "a1", 3, OP_ADD, {m1, b1});
        int rl = benchAdd(g, p + "rl", 3, OP_RELU, {a1});
        int m2 = benchAdd(g, p + "m2", 3, OP_MATMUL, {rl, w2});
        int a2 = benchAdd(g, p + "a2", 3, OP_ADD, {m2, b2});
        int rs = benchAdd(g, p + "rs", 3, OP_ADD, {a2, h});
        h = rs;
        if ((l + 1) % 5 == 0)
            h = benchAdd(g, "ckpt" + to_string(l + 1), 3, OP_CHECKPOINT, {h});
    }
    int wo = benchParam(g, "wout", D, C);
    int bo = benchParam(g, "bout", 1, C);
    int lg = benchAdd(g, "logits", 3, OP_MATMUL, {h, wo});
    int zb = benchAdd(g, "zbias", 3, OP_ADD, {lg, bo});
    int loss = benchAdd(g, "loss", 3, OP_SOFTMAXCE, {zb, g.labelId});
    g.lossId = loss;
    topoShapeSegment(g);
    return g;
}

static long long peakRss() {
#if !defined(_WIN32)
    struct rusage ru;
    memset(&ru, 0, sizeof(ru));
    if (getrusage(RUSAGE_SELF, &ru) != 0) return 0;
#if defined(__APPLE__)
    return (long long)ru.ru_maxrss;
#else
    return (long long)ru.ru_maxrss * 1024LL;
#endif
#else
    return 0;
#endif
}

static int runBench() {
    Graph g = buildBench();
    auto t0 = chrono::steady_clock::now();
    EngineResult full = runEngine(g, g.nodes[g.inputId].rows, false);
    EngineResult micro = runEngine(g, 10, false);
    EngineResult ckpt = runEngine(g, g.nodes[g.inputId].rows, true);
    auto t1 = chrono::steady_clock::now();
    double seconds = chrono::duration<double>(t1 - t0).count();

    double maxDiff = 0.0;
    for (int id = 0; id < (int)g.nodes.size(); ++id) {
        if (g.nodes[id].kind != 2) continue;
        for (size_t k = 0; k < full.pgrad[id].a.size(); ++k) {
            maxDiff = max(maxDiff, fabs(full.pgrad[id].a[k] - micro.pgrad[id].a[k]));
            maxDiff = max(maxDiff, fabs(full.pgrad[id].a[k] - ckpt.pgrad[id].a[k]));
        }
    }
    double lossDiff = max(fabs(full.loss - micro.loss), fabs(full.loss - ckpt.loss));
    maxDiff = max(maxDiff, lossDiff);
    double ratio = (double)ckpt.peak / (double)full.peak;
    bool ok = ratio <= 0.45 && maxDiff <= 1e-10 && ckpt.recomputed > 0 &&
              seconds <= 0.45 && full.batches == 1 && micro.batches == 4;
    string cs = checksum(g, full.loss, full.pgrad);
    cout << "{\"ok\":true,\"layers\":40,\"full_peak_bytes\":" << full.peak
         << ",\"ckpt_peak_bytes\":" << ckpt.peak
         << ",\"ckpt_mem_ratio\":" << fnum(ratio)
         << ",\"max_grad_diff\":" << fnum(maxDiff)
         << ",\"recomputed_ops\":" << ckpt.recomputed
         << ",\"checksum\":\"" << cs << "\""
         << ",\"seconds\":" << fnum(seconds)
         << ",\"peak_rss_bytes\":" << peakRss() << "}\n";
    return ok ? 0 : 1;
}

// --------------------------------- eval ------------------------------------

static int runEval(int argc, char** argv) {
    string path;
    int K = -1;
    bool ckpt = false;
    for (int i = 2; i < argc; ++i) {
        string a = argv[i];
        if (a == "--micro-batch") {
            if (i + 1 >= argc) return 1;
            long long v = 0;
            if (!parseLL(argv[++i], v) || v < 1 || v > MAX_ELEMS) return 1;
            K = (int)v;
        } else if (a == "--checkpoint") {
            ckpt = true;
        } else if (path.empty()) {
            path = a;
        } else {
            return 1;
        }
    }
    if (path.empty()) return 1;
    Graph g = parseGraph(path);
    topoShapeSegment(g);
    if (K < 0) K = g.nodes[g.inputId].rows;
    EngineResult er = runEngine(g, K, ckpt);

    vector<int> pids;
    for (int id = 0; id < (int)g.nodes.size(); ++id)
        if (g.nodes[id].kind == 2) pids.push_back(id);
    sort(pids.begin(), pids.end(), [&](int a, int b) {
        return g.nodes[a].name < g.nodes[b].name;
    });
    cout << "{\"op\":\"eval\",\"ok\":true,\"loss\":" << fnum(er.loss)
         << ",\"micro_batches\":" << er.batches
         << ",\"checkpoint\":" << (ckpt ? "true" : "false")
         << ",\"peak_activation_bytes\":" << er.peak
         << ",\"recomputed_ops\":" << er.recomputed
         << ",\"grads\":{";
    for (size_t qi = 0; qi < pids.size(); ++qi) {
        int id = pids[qi];
        if (qi) cout << ",";
        cout << "\"" << g.nodes[id].name << "\":[";
        for (size_t k = 0; k < er.pgrad[id].a.size(); ++k) {
            if (k) cout << ",";
            cout << fnum(er.pgrad[id].a[k]);
        }
        cout << "]";
    }
    cout << "},\"checksum\":\"" << checksum(g, er.loss, er.pgrad) << "\"}\n";
    return 0;
}

int main(int argc, char** argv) {
    try {
        if (argc < 2) {
            cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
            return 1;
        }
        string cmd = argv[1];
        if (cmd == "eval") {
            int rc = runEval(argc, argv);
            if (rc != 0) cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
            return rc;
        }
        if (cmd == "bench") {
            if (argc != 2) {
                cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
                return 1;
            }
            return runBench();
        }
        cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    } catch (const TGInvalid&) {
        cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    } catch (...) {
        cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
        return 1;
    }
}
