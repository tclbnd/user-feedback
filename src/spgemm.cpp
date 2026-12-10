#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <limits>
#include <map>
#include <numeric>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

struct Matrix {
    int rows;
    int cols;
    std::vector<std::size_t> ptr{0};
    std::vector<int> col;
    std::vector<double> val;

    Matrix(int rows, int cols) : rows(rows), cols(cols) {}
};

static_assert(std::numeric_limits<double>::is_iec559 && sizeof(double) == sizeof(uint64_t),
              "binary64 support is required");

uint64_t bits(double value) {
    uint64_t word;
    std::memcpy(&word, &value, sizeof(word));
    return word;
}

class Tokens {
public:
    explicit Tokens(const char* path) : input(path) {
        if (!input) throw std::runtime_error("cannot open operation file");
    }

    bool next(std::string& token) {
        while (input >> token) {
            const auto mark = token.find('#');
            if (mark == std::string::npos) return true;
            token.resize(mark);
            input.ignore(std::numeric_limits<std::streamsize>::max(), '\n');
            if (!token.empty()) return true;
        }
        if (input.bad()) throw std::runtime_error("cannot read operation file");
        return false;
    }

    std::string get(const char* field) {
        std::string token;
        if (!next(token)) throw std::runtime_error(std::string("missing ") + field);
        return token;
    }

    template<class Int>
    Int integer(const char* field) {
        const auto token = get(field);
        Int value{};
        const auto end = token.data() + token.size();
        const auto parsed = std::from_chars(token.data(), end, value);
        if (parsed.ec != std::errc{} || parsed.ptr != end || value < 0)
            throw std::runtime_error(std::string("invalid ") + field);
        return value;
    }

    std::string name() {
        const auto token = get("matrix name");
        if (token.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
                != std::string::npos)
            throw std::runtime_error("invalid matrix name");
        return token;
    }

    double number() {
        const auto token = get("value");
        char* end = nullptr;
        const double value = std::strtod(token.c_str(), &end);
        if (end == token.c_str() || end != token.c_str() + token.size() || !std::isfinite(value))
            throw std::runtime_error("invalid value");
        return value;
    }

private:
    std::ifstream input;
};

Matrix read_matrix(Tokens& tokens) {
    const int rows = tokens.integer<int>("rows");
    const int cols = tokens.integer<int>("columns");
    const auto nnz = tokens.integer<std::size_t>("nnz");
    Matrix out(rows, cols);
    out.ptr.resize(static_cast<std::size_t>(rows) + 1);
    for (std::size_t i = 0; i < out.ptr.size(); ++i) {
        const auto p = tokens.integer<std::size_t>("row pointer");
        if (p > nnz || (i == 0 ? p != 0 : p < out.ptr[i - 1]))
            throw std::runtime_error("invalid row pointer");
        out.ptr[i] = p;
    }
    if (out.ptr.back() != nnz) throw std::runtime_error("row pointer does not end at nnz");
    out.col.reserve(nnz);
    out.val.reserve(nnz);
    for (std::size_t i = 0; i < nnz; ++i) {
        const int col = tokens.integer<int>("column index");
        if (col >= cols) throw std::runtime_error("column index out of range");
        out.col.push_back(col);
    }
    for (std::size_t i = 0; i < nnz; ++i) out.val.push_back(tokens.number());
    return out;
}

void check_product(const Matrix& a, const Matrix& b) {
    if (a.cols != b.rows) throw std::runtime_error("incompatible matrix dimensions");
}

template<class Work>
void run_workers(int workers, const Work& work) {
    if (workers <= 1) {
        work(0);
        return;
    }
    std::vector<std::thread> pool;
    std::vector<std::exception_ptr> errors(workers);
    pool.reserve(workers - 1);
    auto invoke = [&](int worker) {
        try {
            work(worker);
        } catch (...) {
            errors[worker] = std::current_exception();
        }
    };
    try {
        for (int worker = 1; worker < workers; ++worker) pool.emplace_back(invoke, worker);
    } catch (...) {
        for (auto& thread : pool) thread.join();
        throw;
    }
    invoke(0);
    for (auto& thread : pool) thread.join();
    for (const auto& error : errors) if (error) std::rethrow_exception(error);
}

// Kernel implementation.

// Exact-enough accumulation: a product of two binary64 words is split into
// its rounded high part and its exact error with fma.  The correction terms
// are then folded into a second double, giving roughly twice the working
// precision.  This keeps a weak contribution alive next to huge neighbours
// and keeps a genuine cancellation exactly at zero.
inline void add_product(double& hi, double& lo, double a, double b) {
    const double product = a * b;
    const double error = std::fma(a, b, -product);
    const double sum = hi + product;
    const double tail = std::fabs(hi) >= std::fabs(product) ? (hi - sum) + product
                                                           : (product - sum) + hi;
    hi = sum;
    lo += error + tail;
}

inline void add_value(double& hi, double& lo, double value) {
    const double sum = hi + value;
    const double tail = std::fabs(hi) >= std::fabs(value) ? (hi - sum) + value
                                                          : (value - sum) + hi;
    hi = sum;
    lo += tail;
}

struct RowWorkspace {
    std::vector<double> high;
    std::vector<double> low;
    std::vector<int> seen;
    std::vector<int> touched;
    std::vector<std::pair<int, double>> entries;
    int generation = 0;

    explicit RowWorkspace(int cols)
        : high(static_cast<std::size_t>(cols)), low(static_cast<std::size_t>(cols)),
          seen(static_cast<std::size_t>(cols), -1) {}
};

// Accumulate one output row into workspace.entries, dropping results that
// round to zero.  Columns are unique but not yet ordered.
void evaluate_row(const Matrix& a, const Matrix& b, int row, RowWorkspace& work) {
    const int generation = ++work.generation;
    work.touched.clear();
    work.entries.clear();
    for (auto p = a.ptr[row]; p < a.ptr[row + 1]; ++p) {
        const int k = a.col[p];
        const double left = a.val[p];
        for (auto q = b.ptr[k]; q < b.ptr[k + 1]; ++q) {
            const int col = b.col[q];
            if (work.seen[col] != generation) {
                work.seen[col] = generation;
                work.high[col] = 0;
                work.low[col] = 0;
                work.touched.push_back(col);
            }
            add_product(work.high[col], work.low[col], left, b.val[q]);
        }
    }
    for (const int col : work.touched) {
        const double total = work.high[col] + work.low[col];
        if (total != 0) work.entries.emplace_back(col, total);
    }
}

Matrix multiply(const Matrix& a, const Matrix& b, int threads) {
    check_product(a, b);
    Matrix out(a.rows, b.cols);
    const int workers = std::max(1, std::min(threads, std::max(1, a.rows)));
    std::vector<RowWorkspace> workspaces;
    workspaces.reserve(static_cast<std::size_t>(workers));
    for (int worker = 0; worker < workers; ++worker)
        workspaces.emplace_back(b.cols);

    // First pass: count the canonical (nonzero, deduplicated) entries per row
    // so the output can be filled directly instead of through per-row vectors.
    std::vector<std::size_t> counts(static_cast<std::size_t>(a.rows));
    run_workers(workers, [&](int worker) {
        auto& work = workspaces[worker];
        const auto begin = static_cast<int>(static_cast<int64_t>(a.rows) * worker / workers);
        const auto end = static_cast<int>(static_cast<int64_t>(a.rows) * (worker + 1) / workers);
        for (int row = begin; row < end; ++row) {
            evaluate_row(a, b, row, work);
            counts[row] = work.entries.size();
        }
    });
    out.ptr.assign(static_cast<std::size_t>(a.rows) + 1, 0);
    for (int row = 0; row < a.rows; ++row) out.ptr[row + 1] = out.ptr[row] + counts[row];
    out.col.resize(out.ptr.back());
    out.val.resize(out.ptr.back());

    // Second pass: recompute the row and write it in ascending column order.
    run_workers(workers, [&](int worker) {
        auto& work = workspaces[worker];
        const auto begin = static_cast<int>(static_cast<int64_t>(a.rows) * worker / workers);
        const auto end = static_cast<int>(static_cast<int64_t>(a.rows) * (worker + 1) / workers);
        for (int row = begin; row < end; ++row) {
            evaluate_row(a, b, row, work);
            auto& entries = work.entries;
            std::sort(entries.begin(), entries.end(),
                      [](const auto& x, const auto& y) { return x.first < y.first; });
            auto at = out.ptr[row];
            for (const auto& entry : entries) {
                out.col[at] = entry.first;
                out.val[at] = entry.second;
                ++at;
            }
        }
    });
    return out;
}

Matrix transpose(const Matrix& a) {
    Matrix out(a.cols, a.rows);
    out.ptr.resize(static_cast<std::size_t>(out.rows) + 1);
    for (const int col : a.col) ++out.ptr[col + 1];
    std::partial_sum(out.ptr.begin(), out.ptr.end(), out.ptr.begin());
    auto next = out.ptr;
    out.col.resize(a.col.size());
    out.val.resize(a.val.size());
    for (int row = 0; row < a.rows; ++row) {
        for (auto p = a.ptr[row]; p < a.ptr[row + 1]; ++p) {
            const auto to = next[a.col[p]]++;
            out.col[to] = row;
            out.val[to] = a.val[p];
        }
    }
    // Each output row collects one entry per input coordinate, in whatever
    // order that coordinate appeared inside its source row.  Sort the row by
    // column, merge equal columns with compensated addition and drop results
    // that round to zero, then compact in place.  Keep the original offsets
    // because the compacted pointers overwrite them as we go.
    const std::vector<std::size_t> offsets = out.ptr;
    std::vector<std::pair<int, double>> row_entries;
    std::size_t written = 0;
    for (int row = 0; row < out.rows; ++row) {
        row_entries.clear();
        for (auto p = offsets[row]; p < offsets[row + 1]; ++p)
            row_entries.emplace_back(out.col[p], out.val[p]);
        std::sort(row_entries.begin(), row_entries.end(),
                  [](const auto& x, const auto& y) { return x.first < y.first; });
        auto p = row_entries.begin();
        const auto end = row_entries.end();
        while (p != end) {
            const int col = p->first;
            double high = 0;
            double low = 0;
            while (p != end && p->first == col) {
                add_value(high, low, p->second);
                ++p;
            }
            const double total = high + low;
            if (total != 0) {
                out.col[written] = col;
                out.val[written] = total;
                ++written;
            }
        }
        out.ptr[row + 1] = written;
    }
    out.col.resize(written);
    out.val.resize(written);
    return out;
}

bool right_first(const Matrix& a, const Matrix& b, const Matrix& d) {
    const auto m = static_cast<unsigned __int128>(a.rows);
    const auto k = static_cast<unsigned __int128>(a.cols);
    const auto l = static_cast<unsigned __int128>(b.cols);
    const auto n = static_cast<unsigned __int128>(d.cols);
    const auto left_cost = m * k * l + m * l * n;
    const auto right_cost = k * l * n + m * k * n;
    if (left_cost != right_cost) return right_cost < left_cost;
    const auto left_middle = m * l;
    const auto right_middle = k * n;
    return right_middle < left_middle;
}

// Command line and benchmark.

template<class T>
void emit_array(const std::vector<T>& values) {
    std::cout << '[';
    const char* comma = "";
    for (const T value : values) {
        std::cout << comma << value;
        comma = ",";
    }
    std::cout << ']';
}

void emit(const std::string& op, const std::string& name, const Matrix& a, const char* order) {
    std::cout << "{\"op\":\"" << op << "\",\"name\":\"" << name << "\",\"rows\":" << a.rows
              << ",\"cols\":" << a.cols << ",\"nnz\":" << a.col.size() << ",\"row_ptr\":";
    emit_array(a.ptr);
    std::cout << ",\"col_idx\":";
    emit_array(a.col);
    std::cout << ",\"values\":";
    emit_array(a.val);
    if (order) std::cout << ",\"order\":\"" << order << '"';
    std::cout << "}\n";
}

void run(const char* path) {
    Tokens tokens(path);
    std::map<std::string, Matrix> matrices;
    auto matrix = [&]() -> const Matrix& {
        const auto name = tokens.name();
        const auto it = matrices.find(name);
        if (it == matrices.end()) throw std::runtime_error("unknown matrix " + name);
        return it->second;
    };
    std::string op;
    while (tokens.next(op)) {
        if (op != "CSR" && op != "TRANSPOSE" && op != "MUL" && op != "CHAIN_MUL")
            throw std::runtime_error("unknown operation");
        const auto dest = tokens.name();
        if (op == "CSR") {
            matrices.insert_or_assign(dest, read_matrix(tokens));
            continue;
        }

        const Matrix& a = matrix();
        const char* order = nullptr;
        Matrix result = [&] {
            if (op == "TRANSPOSE") return transpose(a);
            const Matrix& b = matrix();
            const Matrix* d = op == "CHAIN_MUL" ? &matrix() : nullptr;
            const int threads = tokens.integer<int>("worker count");
            if (threads < 1 || threads > 64) throw std::runtime_error("invalid worker count");
            if (!d) return multiply(a, b, threads);
            check_product(a, b);
            check_product(b, *d);
            const bool right = right_first(a, b, *d);
            order = right ? "right" : "left";
            if (right) return multiply(a, multiply(b, *d, threads), threads);
            return multiply(multiply(a, b, threads), *d, threads);
        }();
        for (const double value : result.val) {
            if (!std::isfinite(value)) throw std::runtime_error("result outside finite binary64 range");
        }
        emit(op, dest, result, order);
        matrices.insert_or_assign(dest, std::move(result));
    }
}

constexpr int bench_size = 20000;
constexpr int group_width = 200;

double bench_coefficient(int key, int ordinal, int scale) {
    const int code = (key * 31 + ordinal * 19 + 7) % 14;
    return static_cast<double>(code < 7 ? code - 7 : code - 6) / scale;
}

int bench_degree(bool left, int row) {
    const int rank = (row * (left ? 7919 : 1223) + (left ? 37 : 83)) % bench_size + 1;
    return left ? 48 + std::min(1024, 54000 / rank) : 17 + std::min(1024, 10500 / rank);
}

Matrix bench_input(bool left) {
    Matrix out(bench_size, bench_size);
    std::size_t entries = 0;
    for (int row = 0; row < bench_size; ++row) {
        entries += !left && row < 3 ? 8 - (row == 1) : bench_degree(left, row);
        if (left && row % 97 == 0) entries += 3;
    }
    out.ptr.reserve(bench_size + 1);
    out.col.reserve(entries);
    out.val.reserve(entries);
    for (int row = 0; row < bench_size; ++row) {
        if (!left && row < 3) {
            for (int j = row == 1 ? 1 : 0; j < 8; ++j) {
                out.col.push_back(19000 + (j * 11) % 19);
                out.val.push_back(bench_coefficient(0, j, 16));
            }
        } else {
            const int degree = bench_degree(left, row);
            if (left && row % 97 == 0) {
                const int repeated[] = {0, 1, 2};
                const double values[] = {1e16, 0.125, -1e16};
                out.col.insert(out.col.end(), std::begin(repeated), std::end(repeated));
                out.val.insert(out.val.end(), std::begin(values), std::end(values));
            }
            for (int j = 0; j < degree; ++j) {
                int col;
                if (left) {
                    const int group = row / group_width + j / group_width;
                    col = 3 + ((group * group_width + (j * 37 + row * 13) % group_width)
                               % (bench_size - 3));
                } else {
                    const int group = (row - 3) / group_width;
                    const int tile = (group * group_width + (j / 96) * 103) % (bench_size - 96);
                    col = tile + (j * 35 + row * 11) % 96;
                }
                out.col.push_back(col);
                out.val.push_back(bench_coefficient(row, j, left ? 8 : 16));
            }
        }
        out.ptr.push_back(out.col.size());
    }
    return out;
}

uint64_t digest(const Matrix& matrix) {
    uint64_t hash = 14695981039346656037ULL;
    auto fold = [&](uint64_t word) { hash = (hash ^ word) * 1099511628211ULL; };
    fold(matrix.rows);
    fold(matrix.cols);
    for (const auto p : matrix.ptr) fold(p);
    for (const int col : matrix.col) fold(col);
    for (const double value : matrix.val) fold(bits(value));
    return hash;
}

struct Audit {
    bool canonical = true;
    double error = 0;
    uint64_t products = 0;
};

Audit audit_bench(const Matrix& a, const Matrix& b, const Matrix& c) {
    Audit audit;
    if (c.rows != a.rows || c.cols != b.cols ||
            c.ptr.size() != static_cast<std::size_t>(a.rows) + 1 ||
            c.ptr.front() != 0 || c.ptr.back() != c.col.size() || c.col.size() != c.val.size()) {
        audit.canonical = false;
        return audit;
    }
    std::vector<int64_t> sums(b.cols);
    std::vector<int> seen(b.cols, -1);
    std::vector<int> touched;
    for (int row = 0; row < a.rows; ++row) {
        touched.clear();
        for (auto p = a.ptr[row]; p < a.ptr[row + 1]; ++p) {
            const int k = a.col[p];
            const auto left = static_cast<int64_t>(a.val[p] * 8);
            audit.products += b.ptr[k + 1] - b.ptr[k];
            for (auto q = b.ptr[k]; q < b.ptr[k + 1]; ++q) {
                const int col = b.col[q];
                if (seen[col] != row) {
                    touched.push_back(col);
                    seen[col] = row;
                    sums[col] = 0;
                }
                sums[col] += left * static_cast<int64_t>(b.val[q] * 16);
            }
        }
        if (c.ptr[row + 1] < c.ptr[row] || c.ptr[row + 1] > c.col.size()) {
            audit.canonical = false;
            return audit;
        }
        int previous = -1;
        for (auto p = c.ptr[row]; p < c.ptr[row + 1]; ++p) {
            const int col = c.col[p];
            if (col < 0 || col >= c.cols || !std::isfinite(c.val[p])) {
                audit.canonical = false;
                return audit;
            }
            const bool predicted = seen[col] == row && sums[col] != 0;
            const double exact = predicted ? static_cast<double>(sums[col]) / 128 : 0;
            audit.error = std::max(audit.error, std::abs(exact - c.val[p]));
            audit.canonical &= col > previous && c.val[p] != 0 && predicted;
            previous = col;
            if (predicted) sums[col] = 0;
        }
        for (const int col : touched) {
            if (sums[col] != 0) {
                audit.canonical = false;
                audit.error = std::max(audit.error, std::abs(static_cast<double>(sums[col]) / 128));
                sums[col] = 0;
            }
        }
    }
    return audit;
}

int bench() {
    const Matrix a = bench_input(true);
    const Matrix b = bench_input(false);
    const auto start = std::chrono::steady_clock::now();
    const Matrix c = multiply(a, b, 4);
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    const Audit audit = audit_bench(a, b, c);
    const bool ok = audit.canonical && audit.error <= 1e-12;
    std::cout << std::boolalpha << "{\"ok\":" << ok
              << ",\"rows\":" << a.rows << ",\"inner\":" << a.cols << ",\"cols\":" << b.cols
              << ",\"threads\":4,\"a_nnz\":" << a.col.size() << ",\"b_nnz\":" << b.col.size()
              << ",\"products\":" << audit.products << ",\"nnz\":" << c.col.size()
              << ",\"max_abs_error\":" << audit.error << ",\"seconds\":" << seconds
              << ",\"digest\":\"" << std::hex << std::setw(16) << std::setfill('0') << digest(c) << "\"}\n";
    return ok ? 0 : 1;
}

} // namespace

int main(int argc, char** argv) {
    std::ios::sync_with_stdio(false);
    std::cout << std::setprecision(std::numeric_limits<double>::max_digits10);
    try {
        if (argc == 3 && std::string(argv[1]) == "run") {
            run(argv[2]);
            return 0;
        }
        if (argc == 2 && std::string(argv[1]) == "bench") return bench();
        std::cerr << "usage: spgemm run <ops.txt> | spgemm bench\n";
    } catch (const std::exception& error) {
        std::cerr << "spgemm: " << error.what() << '\n';
    }
    return 2;
}
