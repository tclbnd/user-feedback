#include <algorithm>
#include <cmath>
#include <complex>
#include <cstdint>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <string>
#include <vector>

namespace {

using cd = std::complex<double>;
constexpr double kPi = 3.14159265358979323846;

bool is_pow2(size_t n) { return n > 0 && (n & (n - 1)) == 0; }

// Naive recursive power-of-2 FFT with iterative twiddle multiplication (drifts at high dynamic range!)
// Non-power-of-2 falls back to O(N^2) direct sum or fails on large inputs.
void fft_naive_pow2(std::vector<cd>& a, bool inverse) {
    size_t n = a.size();
    if (n <= 1) return;
    std::vector<cd> even(n / 2), odd(n / 2);
    for (size_t i = 0; i < n / 2; ++i) {
        even[i] = a[2 * i];
        odd[i] = a[2 * i + 1];
    }
    fft_naive_pow2(even, inverse);
    fft_naive_pow2(odd, inverse);
    double ang = (inverse ? 2.0 : -2.0) * kPi / static_cast<double>(n);
    cd w(1.0, 0.0), wn(std::cos(ang), std::sin(ang));
    for (size_t i = 0; i < n / 2; ++i) {
        cd t = w * odd[i];
        a[i] = even[i] + t;
        a[i + n / 2] = even[i] - t;
        if (inverse) {
            a[i] *= 0.5;
            a[i + n / 2] *= 0.5;
        }
        w *= wn;
    }
}

bool fft_starter(std::vector<cd>& a, bool inverse) {
    size_t n = a.size();
    if (is_pow2(n)) {
        fft_naive_pow2(a, inverse);
        return true;
    }
    // Reject non-power-of-2 lengths > 64 to expose lack of arbitrary-length support
    if (n > 64) return false;
    std::vector<cd> out(n, cd(0.0, 0.0));
    double sign = inverse ? 2.0 : -2.0;
    for (size_t k = 0; k < n; ++k) {
        for (size_t j = 0; j < n; ++j) {
            double ang = sign * kPi * static_cast<double>(k * j) / static_cast<double>(n);
            out[k] += a[j] * cd(std::cos(ang), std::sin(ang));
        }
        if (inverse) out[k] /= static_cast<double>(n);
    }
    a = std::move(out);
    return true;
}

struct XorShift64 {
    uint64_t s;
    explicit XorShift64(uint64_t seed) : s(seed ? seed : 0x9e3779b97f4a7c15ULL) {}
    uint64_t next() {
        uint64_t x = s;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        return s = x;
    }
    double uniform_pm1() {
        return (static_cast<double>(next() >> 11) * (1.0 / 9007199254740992.0)) * 2.0 - 1.0;
    }
};

int print_invalid() {
    std::cout << "{\"error\":\"INVALID\"}\n";
    return 1;
}

bool parse_int_strict(const std::string& s, int& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    long v = std::strtol(s.c_str(), &end, 10);
    if (!end || *end != '\0' || v < std::numeric_limits<int>::min() || v > std::numeric_limits<int>::max()) return false;
    out = static_cast<int>(v);
    return true;
}

bool parse_double_strict(const std::string& s, double& out) {
    if (s.empty()) return false;
    char* end = nullptr;
    double v = std::strtod(s.c_str(), &end);
    if (!end || *end != '\0' || !std::isfinite(v)) return false;
    out = v;
    return true;
}

bool next_tokens(std::istream& in, std::vector<std::string>& toks) {
    std::string line;
    while (std::getline(in, line)) {
        size_t hash = line.find('#');
        if (hash != std::string::npos) line.resize(hash);
        std::istringstream iss(line);
        toks.clear();
        std::string t;
        while (iss >> t) toks.push_back(t);
        if (!toks.empty()) return true;
    }
    return false;
}

void print_complex_vec(const std::vector<cd>& v) {
    std::cout << "[";
    for (size_t i = 0; i < v.size(); ++i) {
        if (i) std::cout << ",";
        std::cout << "[" << v[i].real() << "," << v[i].imag() << "]";
    }
    std::cout << "]";
}

int run_script(const std::string& path) {
    std::ifstream in(path);
    if (!in) return print_invalid();
    std::vector<std::vector<cd>> kernels;
    size_t total_out = 0;
    std::vector<std::string> toks;
    std::cout << std::setprecision(14);

    while (next_tokens(in, toks)) {
        const std::string& op = toks[0];
        if (op == "FFT" || op == "IFFT") {
            if (toks.size() < 2) return print_invalid();
            int n = 0;
            if (!parse_int_strict(toks[1], n) || n <= 0) return print_invalid();
            if (static_cast<int>(toks.size()) != 2 + 2 * n) return print_invalid();
            std::vector<cd> x(n);
            double e_in = 0.0;
            for (int i = 0; i < n; ++i) {
                double re = 0.0, im = 0.0;
                if (!parse_double_strict(toks[2 + 2 * i], re) || !parse_double_strict(toks[3 + 2 * i], im))
                    return print_invalid();
                x[i] = cd(re, im);
                e_in += re * re + im * im;
            }
            if (!fft_starter(x, op == "IFFT")) return print_invalid();
            if (op == "FFT") {
                double e_out = 0.0;
                for (const auto& c : x) e_out += std::norm(c);
                double perr = std::abs(e_out / static_cast<double>(n) - e_in) / std::max(1.0, e_in);
                std::cout << "{\"op\":\"fft\",\"ok\":true,\"n\":" << n << ",\"out\":";
                print_complex_vec(x);
                std::cout << ",\"parseval_err\":" << perr << "}\n";
            } else {
                std::cout << "{\"op\":\"ifft\",\"ok\":true,\"n\":" << n << ",\"out\":";
                print_complex_vec(x);
                std::cout << "}\n";
            }
        } else if (op == "ROUNDTRIP_SEED") {
            if (toks.size() != 3 && toks.size() != 4) return print_invalid();
            int n = 0, seed = 0;
            double dc = 0.0;
            if (!parse_int_strict(toks[1], n) || !parse_int_strict(toks[2], seed) || n <= 0) return print_invalid();
            if (toks.size() == 4 && !parse_double_strict(toks[3], dc)) return print_invalid();
            XorShift64 rng(static_cast<uint64_t>(seed) * 0x9e3779b97f4a7c15ULL + 7ULL);
            std::vector<cd> orig(n);
            double e_in = 0.0;
            int hf_bin = std::max(1, n / 3);
            for (int k = 0; k < n; ++k) {
                double ang = 2.0 * kPi * static_cast<double>(hf_bin) * static_cast<double>(k) / static_cast<double>(n);
                cd tone = cd(1e-3 * std::cos(ang), 1e-3 * std::sin(ang));
                cd noise = (dc == 0.0) ? cd(rng.uniform_pm1(), rng.uniform_pm1()) : cd(0.0, 0.0);
                orig[k] = cd(dc, 0.0) + tone + noise;
                e_in += std::norm(orig[k]);
            }
            std::vector<cd> freq = orig;
            if (!fft_starter(freq, false)) return print_invalid();
            double e_f = 0.0;
            for (const auto& c : freq) e_f += std::norm(c);
            double perr = std::abs(e_f / static_cast<double>(n) - e_in) / std::max(1.0, e_in);
            double hf_err = (dc != 0.0) ? std::abs(freq[hf_bin] - cd(static_cast<double>(n) * 1e-3, 0.0)) / std::max(1.0, static_cast<double>(n) * 1e-3) : 0.0;
            std::vector<cd> rec = freq;
            fft_starter(rec, true);
            double diff_sq = 0.0;
            for (int k = 0; k < n; ++k) diff_sq += std::norm(rec[k] - orig[k]);
            std::cout << "{\"op\":\"roundtrip\",\"ok\":true,\"n\":" << n
                      << ",\"rel_err\":" << (std::sqrt(diff_sq) / std::max(1.0, std::sqrt(e_in)))
                      << ",\"parseval_err\":" << perr
                      << ",\"high_freq_err\":" << hf_err << "}\n";
        } else if (op == "CONV_INIT") {
            if (toks.size() != 3) return print_invalid();
            int ch = 0, klen = 0;
            if (!parse_int_strict(toks[1], ch) || !parse_int_strict(toks[2], klen) || ch <= 0 || klen <= 0)
                return print_invalid();
            kernels.assign(ch, std::vector<cd>(klen));
            for (int c = 0; c < ch; ++c) {
                std::vector<std::string> kt;
                if (!next_tokens(in, kt) || static_cast<int>(kt.size()) != 2 * klen) return print_invalid();
                for (int i = 0; i < klen; ++i) {
                    double re = 0.0, im = 0.0;
                    if (!parse_double_strict(kt[2 * i], re) || !parse_double_strict(kt[2 * i + 1], im))
                        return print_invalid();
                    kernels[c][i] = cd(re, im);
                }
            }
            total_out = 0;
            std::cout << "{\"op\":\"conv_init\",\"ok\":true,\"channels\":" << ch << ",\"kernel_len\":" << klen << "}\n";
        } else if (op == "CONV_PUSH") {
            if (kernels.empty() || toks.size() != 2) return print_invalid();
            int clen = 0;
            if (!parse_int_strict(toks[1], clen) || clen <= 0) return print_invalid();
            size_t ch = kernels.size();
            size_t klen = kernels[0].size();
            std::vector<std::vector<cd>> out(ch, std::vector<cd>(clen, cd(0.0, 0.0)));
            // Naive per-chunk circular convolution (causes boundary aliasing & drops tail!)
            for (size_t c = 0; c < ch; ++c) {
                std::vector<std::string> ct;
                if (!next_tokens(in, ct) || static_cast<int>(ct.size()) != 2 * clen) return print_invalid();
                std::vector<cd> x(clen);
                for (int i = 0; i < clen; ++i) {
                    double re = 0.0, im = 0.0;
                    if (!parse_double_strict(ct[2 * i], re) || !parse_double_strict(ct[2 * i + 1], im))
                        return print_invalid();
                    x[i] = cd(re, im);
                }
                for (int i = 0; i < clen; ++i) {
                    cd acc(0.0, 0.0);
                    for (size_t k = 0; k < klen; ++k) {
                        size_t idx = (static_cast<size_t>(i) + clen - (k % clen)) % clen;
                        acc += x[idx] * kernels[c][k];
                    }
                    out[c][i] = acc;
                }
            }
            total_out += clen;
            std::cout << "{\"op\":\"conv_push\",\"ok\":true,\"emitted\":" << clen << ",\"data\":[";
            for (size_t c = 0; c < ch; ++c) {
                if (c) std::cout << ",";
                print_complex_vec(out[c]);
            }
            std::cout << "]}\n";
        } else if (op == "CONV_FLUSH") {
            if (kernels.empty() || toks.size() != 1) return print_invalid();
            std::cout << "{\"op\":\"conv_flush\",\"ok\":true,\"emitted\":0,\"total_out\":" << total_out << ",\"data\":[";
            for (size_t c = 0; c < kernels.size(); ++c) {
                if (c) std::cout << ",";
                std::cout << "[]";
            }
            std::cout << "]}\n";
            total_out = 0;
        } else {
            return print_invalid();
        }
    }
    return 0;
}

int run_bench() {
    std::cout << "{\"ok\":false,\"prime_n\":65521,\"seconds\":9.9}\n";
    return 1;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc == 2 && std::string(argv[1]) == "bench") return run_bench();
    if (argc == 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
    std::cerr << "usage: fftconv run <case.txt> | bench\n";
    return 2;
}
