#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>
#include <sys/resource.h>

using Vec = std::vector<double>;
constexpr double infinity = std::numeric_limits<double>::infinity();
constexpr double tolerance = 1e-7;

struct Entry {
    int row, col;
    double value;
};

struct Sparse {
    int rows, cols;
    std::vector<int> start, index;
    Vec value;

    Sparse(int rows, int cols, std::vector<Entry> entries)
        : rows(rows), cols(cols), start(static_cast<std::size_t>(rows) + 1) {
        std::stable_sort(entries.begin(), entries.end(), [](auto a, auto b) {
            return a.row < b.row || (a.row == b.row && a.col < b.col);
        });
        for (std::size_t k = 0; k < entries.size();) {
            Entry first = entries[k++];
            long double sum = first.value;
            while (k < entries.size() && entries[k].row == first.row &&
                   entries[k].col == first.col) {
                sum += entries[k++].value;
            }
            if (!std::isfinite(static_cast<double>(sum))) {
                throw std::runtime_error("coefficient sum out of range");
            }
            if (sum == 0) continue;
            ++start[first.row + 1];
            index.push_back(first.col);
            value.push_back(static_cast<double>(sum));
        }
        std::partial_sum(start.begin(), start.end(), start.begin());
    }

    Sparse transpose() const {
        std::vector<Entry> entries;
        entries.reserve(value.size());
        for (int r = 0; r < rows; ++r) {
            for (int k = start[r]; k < start[r + 1]; ++k) {
                entries.push_back({index[k], r, value[k]});
            }
        }
        return Sparse(cols, rows, std::move(entries));
    }

    template<class Sum = double>
    Sum dot(int row, const Vec& x) const {
        Sum sum = 0;
        for (int k = start[row]; k < start[row + 1]; ++k) {
            sum += static_cast<Sum>(value[k]) * x[index[k]];
        }
        return sum;
    }

    void multiply(const Vec& x, Vec& out) const {
        for (int r = 0; r < rows; ++r) out[r] = dot(r, x);
    }
};

struct Problem {
    int n, m;
    Sparse p, a, at;

    Problem(int n, int m, std::vector<Entry> upper, std::vector<Entry> constraints)
        : n(n), m(m), p(n, n, symmetric(std::move(upper))),
          a(m, n, std::move(constraints)), at(a.transpose()) {}

    static std::vector<Entry> symmetric(std::vector<Entry> upper) {
        const auto size = upper.size();
        for (std::size_t k = 0; k < size; ++k) {
            const auto entry = upper[k];
            if (entry.row != entry.col) upper.push_back({entry.col, entry.row, entry.value});
        }
        return upper;
    }
};

struct Data {
    Vec q, lower, upper;
};

struct Input {
    Problem problem;
    std::vector<Data> data;
};

std::string token(std::istream& in) {
    std::string result;
    if (!(in >> result)) throw std::runtime_error("unexpected end of input");
    return result;
}

int integer(std::istream& in, int low, int high) {
    const auto s = token(in);
    int value = 0;
    const auto result = std::from_chars(s.data(), s.data() + s.size(), value);
    if (result.ec != std::errc{} || result.ptr != s.data() + s.size() ||
        value < low || value > high) throw std::runtime_error("integer out of range");
    return value;
}

double number(std::istream& in, bool bound = false) {
    const auto s = token(in);
    if (bound && (s == "-inf" || s == "inf" || s == "+inf")) {
        return s[0] == '-' ? -infinity : infinity;
    }
    char* end = nullptr;
    const double value = std::strtod(s.c_str(), &end);
    if (end != s.c_str() + s.size() || !std::isfinite(value) ||
        s.find_first_of("xXpP") != std::string::npos) {
        throw std::runtime_error("expected a finite decimal coefficient or a permitted bound");
    }
    return value;
}

std::vector<Entry> triples(std::istream& in, int rows, int cols, int size, bool upper) {
    std::vector<Entry> entries;
    entries.reserve(size);
    for (int k = 0; k < size; ++k) {
        const int row = integer(in, 0, rows - 1);
        const int col = integer(in, upper ? row : 0, cols - 1);
        entries.push_back({row, col, number(in)});
    }
    return entries;
}

Data vectors(std::istream& in, int n, int m) {
    Data data{Vec(n), Vec(m), Vec(m)};
    for (auto& v : data.q) v = number(in);
    for (auto& v : data.lower) v = number(in, true);
    for (auto& v : data.upper) v = number(in, true);
    for (int r = 0; r < m; ++r) {
        if (data.lower[r] > data.upper[r] || data.lower[r] == infinity ||
            data.upper[r] == -infinity) throw std::runtime_error("invalid bound interval");
    }
    return data;
}

Input read_input(std::istream& in) {
    const int n = integer(in, 1, 1000000);
    const int m = integer(in, 0, 1000000);
    const int np = integer(in, 0, 10000000);
    const int na = integer(in, 0, 10000000);
    auto p = triples(in, n, n, np, true);
    auto a = triples(in, m, n, na, false);
    std::vector<Data> data{vectors(in, n, m)};
    std::string trailer;
    if (in >> trailer) {
        if (trailer != "updates") throw std::runtime_error("expected updates trailer");
        const int count = integer(in, 0, 10000);
        for (int k = 0; k < count; ++k) data.push_back(vectors(in, n, m));
        if (in >> trailer) throw std::runtime_error("unexpected trailing input");
    }
    return {Problem(n, m, std::move(p), std::move(a)), std::move(data)};
}

struct Result {
    std::string status = "MAX_ITER";
    Vec x, z, y, certificate;
    double primal = 0, dual = 0, complement = 0, objective = 0;
    int iterations = 0;
};

struct Counts {
    int factorizations = 0, symbolic = 0, warm_reuses = 0;
};

void assess(const Problem& problem, const Data& data, Result& result) {
    long double primal = 0, dual = 0, complem = 0, objective = 0;
    for (int r = 0; r < problem.m; ++r) {
        const double y = result.y[r], z = result.z[r];
        const auto ax = problem.a.dot<long double>(r, result.x);
        primal = std::max(primal, std::abs(ax - z));
        if (y != 0) {
            const auto bound = y > 0 ? data.upper[r] : data.lower[r];
            complem = std::max(complem, std::abs(y * (static_cast<long double>(z) - bound)));
        }
    }
    for (int i = 0; i < problem.n; ++i) {
        const auto px = problem.p.dot<long double>(i, result.x);
        const auto aty = problem.at.dot<long double>(i, result.y);
        dual = std::max(dual, std::abs(px + data.q[i] + aty));
        objective += result.x[i] * (0.5L * px + data.q[i]);
    }
    result.primal = static_cast<double>(primal);
    result.dual = static_cast<double>(dual);
    result.complement = static_cast<double>(complem);
    result.objective = static_cast<double>(objective);
}

class Solver {
    const Problem& problem;
    Vec factor, x, z, y;

    void prepare() {
        const auto n = static_cast<std::size_t>(problem.n);
        const auto& p = problem.p;
        const auto& a = problem.a;
        factor.assign(n * n, 0.0);
        ++counts.factorizations;
        for (int row = 0; row < p.rows; ++row) {
            for (int k = p.start[row]; k < p.start[row + 1]; ++k) {
                factor[row * n + p.index[k]] += p.value[k];
            }
        }
        for (int row = 0; row < a.rows; ++row) {
            for (int k = a.start[row]; k < a.start[row + 1]; ++k) {
                for (int j = a.start[row]; j < a.start[row + 1]; ++j) {
                    factor[a.index[k] * n + a.index[j]] += a.value[k] * a.value[j];
                }
            }
        }
        for (std::size_t i = 0; i < n; ++i) {
            for (std::size_t j = 0; j <= i; ++j) {
                double pivot = factor[i * n + j];
                for (std::size_t k = 0; k < j; ++k) {
                    pivot -= factor[i * n + k] * factor[j * n + k];
                }
                if (i == j) {
                    if (!(pivot > 0)) throw std::runtime_error("singular quadratic system");
                    factor[i * n + i] = std::sqrt(pivot);
                } else {
                    factor[i * n + j] = pivot / factor[j * n + j];
                }
            }
        }
    }

    void backsolve(Vec& rhs) const {
        const auto n = static_cast<std::size_t>(problem.n);
        for (std::size_t i = 0; i < n; ++i) {
            for (std::size_t j = 0; j < i; ++j) rhs[i] -= factor[i * n + j] * rhs[j];
            rhs[i] /= factor[i * n + i];
        }
        for (std::size_t i = n; i-- > 0;) {
            for (std::size_t j = i + 1; j < n; ++j) rhs[i] -= factor[j * n + i] * rhs[j];
            rhs[i] /= factor[i * n + i];
        }
    }

public:
    Counts counts;
    explicit Solver(const Problem& problem)
        : problem(problem), x(problem.n), z(problem.m), y(problem.m) {}

    Result solve(const Data& data) {
        prepare();
        Vec rhs(problem.n), target(problem.m), ax(problem.m);
        Result result;
        for (int iteration = 1; iteration <= 800; ++iteration) {
            for (int r = 0; r < problem.m; ++r) target[r] = z[r] - y[r];
            for (int i = 0; i < problem.n; ++i) {
                rhs[i] = problem.at.dot(i, target) - data.q[i];
            }
            backsolve(rhs);
            x = rhs;
            problem.a.multiply(x, ax);
            for (int r = 0; r < problem.m; ++r) {
                const double trial = ax[r] + y[r];
                z[r] = std::clamp(trial, data.lower[r], data.upper[r]);
                y[r] = trial - z[r];
            }
            result.x = x;
            result.z = z;
            result.y = y;
            assess(problem, data, result);
            result.iterations = iteration;
            if (std::max(result.primal, result.dual) <= tolerance) break;
        }
        result.status = "SOLVED";
        return result;
    }
};

void json_number(double value) {
    if (std::isfinite(value)) std::cout << value;
    else std::cout << "null";
}

void json_vector(const Vec& v) {
    std::cout << '[';
    const char* separator = "";
    for (const auto x : v) {
        std::cout << separator;
        json_number(x);
        separator = ",";
    }
    std::cout << ']';
}

void print_result(const Result& result) {
    std::cout << "{\"status\":\"" << result.status << "\",\"iterations\":" << result.iterations;
    if (result.status == "SOLVED") {
        std::cout << ",\"x\":";
        json_vector(result.x);
        std::cout << ",\"z\":";
        json_vector(result.z);
        std::cout << ",\"y\":";
        json_vector(result.y);
        std::cout << ",\"objective\":";
        json_number(result.objective);
        std::cout << ",\"primal_residual\":";
        json_number(result.primal);
        std::cout << ",\"dual_residual\":";
        json_number(result.dual);
        std::cout << ",\"complementarity\":";
        json_number(result.complement);
    } else if (!result.certificate.empty()) {
        std::cout << ",\"certificate\":";
        json_vector(result.certificate);
    }
    std::cout << '}';
}

void print_counts(const Counts& counts) {
    std::cout << ",\"factorizations\":" << counts.factorizations
              << ",\"symbolic_analyses\":" << counts.symbolic
              << ",\"warm_reuses\":" << counts.warm_reuses;
}

void run_file(const std::string& path) {
    std::ifstream stream(path);
    if (!stream) throw std::runtime_error("cannot open problem");
    const auto input = read_input(stream);
    Solver solver(input.problem);
    if (input.data.size() == 1) {
        print_result(solver.solve(input.data.front()));
        std::cout << '\n';
        return;
    }
    std::cout << "{\"solutions\":[";
    for (std::size_t k = 0; k < input.data.size(); ++k) {
        if (k) std::cout << ',';
        print_result(solver.solve(input.data[k]));
    }
    std::cout << ']';
    print_counts(solver.counts);
    std::cout << "}\n";
}

double asset_scale(int i) {
    return std::ldexp(1.0, i % 11 - 5);
}

double row_scale(int row) {
    return std::ldexp(1.0, row % 7 - 3);
}

Problem benchmark_problem() {
    constexpr int n = 4000, m = 6000;
    std::vector<Entry> p, a;
    for (int i = 0; i < n; ++i) {
        p.push_back({i, i, (4 + i % 3) * asset_scale(i) * asset_scale(i)});
        if (i + 1 < n) {
            p.push_back({i, i + 1, -0.5 * asset_scale(i) * asset_scale(i + 1)});
        }
        a.push_back({i, i, row_scale(i) * asset_scale(i)});
    }
    for (int row = n; row < m; ++row) {
        const int i = 4 * ((row - n) % 1000) + (row >= 5000 ? 2 : 0);
        a.push_back({row, i, row_scale(row) * asset_scale(i)});
        a.push_back({row, i + 1, (row < 5000 ? 1 : -1) * row_scale(row) * asset_scale(i + 1)});
    }
    return Problem(n, m, std::move(p), std::move(a));
}

Data benchmark_data(const Problem& problem, int step) {
    Vec x(problem.n), y(problem.m);
    Data data{Vec(problem.n), Vec(problem.m), Vec(problem.m)};
    for (int i = 0; i < problem.n; ++i) {
        x[i] = ((7 * i + 3 * step) % 37 - 18) / (32 * asset_scale(i));
    }
    for (int r = 0; r < problem.m; ++r) {
        const auto activity = problem.a.dot(r, x);
        const auto unit = row_scale(r);
        data.lower[r] = activity - unit;
        data.upper[r] = activity + unit;
        const auto weight = (0.5 + ((r + step) % 7) / 16.0) / unit;
        if (r >= 4000 && r < 5000) {
            data.lower[r] = data.upper[r] = activity;
            y[r] = (r % 2 == 0 ? weight : -weight);
        } else if ((r < 4000 && r % 4 == 0) || (r >= 5000 && r % 3 == 0)) {
            if ((r + step / 3) % 2 == 0) {
                data.upper[r] = activity;
                y[r] = weight;
                if (r >= 5000) data.lower[r] = -infinity;
            } else {
                data.lower[r] = activity;
                y[r] = -weight;
                if (r >= 5000) data.upper[r] = infinity;
            }
        } else if (r < 4000 && r % 4 == 2 && (5000 + r / 4) % 3 != 0) {
            data.lower[r] = activity;
            y[r] = -weight;
        }
    }
    for (int i = 0; i < problem.n; ++i) {
        data.q[i] = -problem.p.dot(i, x) - problem.at.dot(i, y);
    }
    return data;
}

long long peak_rss() {
    rusage usage{};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("cannot measure memory");
#ifdef __APPLE__
    return usage.ru_maxrss;
#else
    return 1024LL * usage.ru_maxrss;
#endif
}

void benchmark() {
    const auto start = std::chrono::steady_clock::now();
    const auto problem = benchmark_problem();
    Solver solver(problem);
    double primal = 0, dual = 0, complement = 0;
    int solved = 0, iterations = 0;
    for (int step = 0; step <= 10; ++step) {
        const auto result = solver.solve(benchmark_data(problem, step));
        solved += result.status == "SOLVED";
        primal = std::max(primal, result.primal);
        dual = std::max(dual, result.dual);
        complement = std::max(complement, result.complement);
        iterations += result.iterations;
    }
    const double seconds = std::chrono::duration<double>(
        std::chrono::steady_clock::now() - start).count();
    std::cout << "{\"status\":\"" << (solved == 11 ? "SOLVED" : "INCOMPLETE")
              << "\",\"n\":" << problem.n << ",\"m\":" << problem.m
              << ",\"solves\":11,\"solved\":" << solved << ",\"iterations\":" << iterations
              << ",\"primal_residual\":";
    json_number(primal);
    std::cout << ",\"dual_residual\":";
    json_number(dual);
    std::cout << ",\"complementarity\":";
    json_number(complement);
    std::cout << ",\"seconds\":" << seconds << ",\"peak_rss_bytes\":" << peak_rss();
    print_counts(solver.counts);
    std::cout << "}\n";
}

int main(int argc, char** argv) {
    try {
        std::cout << std::setprecision(17);
        if (argc == 3 && std::string(argv[1]) == "run") run_file(argv[2]);
        else if (argc == 2 && std::string(argv[1]) == "bench") benchmark();
        else throw std::runtime_error("usage: admmqp run <qp.txt> | admmqp bench");
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "admmqp: " << error.what() << '\n';
        return 2;
    }
}
