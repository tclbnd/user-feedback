#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/resource.h>
#include <unordered_map>
#include <utility>
#include <vector>

using Corpus = std::vector<std::string>;
using Position = std::pair<int, int>;
using Hits = std::pair<uint64_t, uint64_t>;

namespace {

class Index {
public:
    explicit Index(const Corpus& docs) {
        for (const auto& doc : docs) docs_.emplace_back(doc.c_str());
        for (int id = 0; id < static_cast<int>(docs_.size()); ++id) {
            if (id != 0) {
                text_.push_back('\x1f');
                owner_.push_back(-1);
            }
            text_ += docs_[id];
            owner_.insert(owner_.end(), docs_[id].size(), id);
        }

        for (std::size_t i = 0; i < text_.size(); ++i) order_.push_back(i);
        const std::string_view all(text_);
        std::sort(order_.begin(), order_.end(), [all](std::size_t a, std::size_t b) {
            return all.substr(a) < all.substr(b);
        });
        heights_.resize(order_.size());
        for (std::size_t i = 0; i < order_.size(); ++i) {
            const auto current = all.substr(order_[i]);
            if (i != 0) {
                const auto previous = all.substr(order_[i - 1]);
                const auto ends = std::mismatch(current.begin(), current.end(), previous.begin(), previous.end());
                heights_[i] = static_cast<std::size_t>(ends.first - current.begin());
            }
            distinct_ += static_cast<uint32_t>(current.size() - heights_[i]);
        }
    }

    Hits count(std::string_view pattern) const {
        Hits hits{};
        if (pattern.empty()) return hits;
        for (const auto& doc : docs_) {
            auto offset = doc.find(pattern);
            if (offset != std::string::npos) ++hits.second;
            while (offset != std::string::npos) {
                ++hits.first;
                offset = doc.find(pattern, offset + 1);
            }
        }
        return hits;
    }

    std::vector<Position> locate(std::string_view pattern, uint64_t limit) const {
        std::vector<Position> result;
        if (pattern.empty()) return result;
        for (int id = 0; id < static_cast<int>(docs_.size()) && result.size() < limit; ++id) {
            const auto& doc = docs_[id];
            for (auto offset = doc.find(pattern); offset != std::string::npos && result.size() < limit;
                 offset = doc.find(pattern, offset + 1)) {
                result.emplace_back(id, static_cast<int>(offset));
            }
        }
        return result;
    }

    std::string_view common(uint64_t k) const {
        if (k > docs_.size()) return {};
        std::string_view best;
        if (k == 1) {
            for (const auto& doc : docs_) {
                if (doc.size() > best.size() || (doc.size() == best.size() && doc < best)) best = doc;
            }
            return best;
        }
        std::vector<int> seen(docs_.size(), -1);
        for (int left = 0; left < static_cast<int>(order_.size()); ++left) {
            const int first_doc = owner_[order_[left]];
            if (first_doc < 0) continue;
            seen[first_doc] = left;
            uint64_t colors = 1;
            std::size_t length = text_.size() - order_[left];
            for (std::size_t right = left + 1; right < order_.size(); ++right) {
                length = std::min(length, heights_[right]);
                if (length == 0 || length < best.size()) break;
                const int doc = owner_[order_[right]];
                if (doc >= 0 && seen[doc] != left) {
                    seen[doc] = left;
                    if (++colors == k) {
                        const auto sample = std::string_view(text_).substr(order_[left], length);
                        if (length > best.size() || sample < best) best = sample;
                        break;
                    }
                }
            }
        }
        return best;
    }

    uint64_t unique() const { return distinct_; }

private:
    Corpus docs_;
    std::string text_;
    std::vector<int> owner_;
    std::vector<std::size_t> order_, heights_;
    uint32_t distinct_ = 0;
};

enum class Kind { count, locate, common, unique };

struct Query {
    Kind kind;
    std::string pattern;
    uint64_t number = 0;
};

int hex_digit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    throw std::runtime_error("invalid byte string");
}

std::string decode(std::string_view hex) {
    if (hex == "-") return {};
    if (hex.empty() || hex.size() % 2 != 0) throw std::runtime_error("invalid byte string");
    std::string bytes(hex.size() / 2, '\0');
    for (std::size_t i = 0; i < bytes.size(); ++i) {
        bytes[i] = static_cast<char>(16 * hex_digit(hex[2 * i]) + hex_digit(hex[2 * i + 1]));
    }
    return bytes;
}

std::string encode(std::string_view bytes) {
    constexpr char digits[] = "0123456789abcdef";
    std::string hex;
    hex.reserve(bytes.size() * 2);
    for (unsigned char byte : bytes) {
        hex.push_back(digits[byte >> 4]);
        hex.push_back(digits[byte & 15]);
    }
    return hex;
}

uint64_t decimal(std::string_view token) {
    uint64_t value = 0;
    const auto result = std::from_chars(token.data(), token.data() + token.size(), value);
    if (result.ec != std::errc{} || result.ptr != token.data() + token.size()) {
        throw std::runtime_error("invalid unsigned integer");
    }
    return value;
}

void run_file(const char* path) {
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot open operation file");
    Corpus docs;
    std::vector<Query> queries;
    std::string line;
    while (std::getline(input, line)) {
        std::istringstream fields(line);
        std::string command, arg, number, extra;
        if (!(fields >> command) || command.front() == '#') continue;
        if (command == "DOC" && queries.empty() && fields >> arg) {
            docs.push_back(decode(arg));
        } else if (command == "COUNT" && fields >> arg) {
            queries.push_back({Kind::count, decode(arg)});
        } else if (command == "LOCATE" && fields >> arg >> number) {
            queries.push_back({Kind::locate, decode(arg), decimal(number)});
        } else if (command == "LCS_K" && fields >> number) {
            const auto k = decimal(number);
            if (k == 0) throw std::runtime_error("LCS_K requires positive k");
            queries.push_back({Kind::common, {}, k});
        } else if (command == "UNIQUE_SUBSTRINGS") {
            queries.push_back({Kind::unique, {}});
        } else {
            throw std::runtime_error("invalid operation");
        }
        if (fields >> extra) throw std::runtime_error("unexpected argument");
    }
    if (input.bad()) throw std::runtime_error("cannot read operation file");

    const Index index(docs);
    for (const auto& query : queries) {
        switch (query.kind) {
        case Kind::count: {
            const auto [occurrences, documents] = index.count(query.pattern);
            std::cout << "{\"op\":\"COUNT\",\"occurrences\":" << occurrences
                      << ",\"documents\":" << documents << "}\n";
            break;
        }
        case Kind::locate: {
            const auto hits = index.locate(query.pattern, query.number);
            std::cout << "{\"op\":\"LOCATE\",\"positions\":[";
            bool first = true;
            for (const auto& [doc, offset] : hits) {
                if (!first) std::cout << ',';
                first = false;
                std::cout << '[' << doc << ',' << offset << ']';
            }
            std::cout << "]}\n";
            break;
        }
        case Kind::common: {
            const auto sample = index.common(query.number);
            std::cout << "{\"op\":\"LCS_K\",\"length\":" << sample.size()
                      << ",\"sample\":\"" << encode(sample) << "\"}\n";
            break;
        }
        case Kind::unique:
            std::cout << "{\"op\":\"UNIQUE_SUBSTRINGS\",\"count\":" << index.unique() << "}\n";
            break;
        }
    }
}

constexpr char cycle_data[] = {'\0', static_cast<char>(255), '|', '\n', static_cast<char>(128)};
constexpr std::string_view cycle(cycle_data, sizeof(cycle_data));

Corpus bench_documents() {
    std::string thue(29000, 'b');
    for (unsigned i = 1; i < thue.size(); ++i) {
        thue[i] = static_cast<char>('b' + (thue[i / 2] - 'b' + i % 2) % 2);
    }
    std::string previous = "d", fib = "de";
    while (fib.size() < 19000) {
        std::string next = fib + previous;
        previous = std::move(fib);
        fib = std::move(next);
    }
    fib.resize(19000);
    std::string binary;
    binary.reserve(13000);
    for (int i = 0; i < 2600; ++i) binary.append(cycle);
    return {std::string(500000, 'a'), thue, thue.substr(0, 21000),
            fib, fib.substr(0, 8000), binary, binary.substr(0, 10000)};
}

std::string periodic_pattern(std::size_t phase, std::size_t length) {
    std::string pattern;
    pattern.reserve(length);
    for (std::size_t j = 0; j < length; ++j) pattern.push_back(cycle[(phase + j) % cycle.size()]);
    return pattern;
}

std::string bench_pattern(const Corpus& docs, unsigned group) {
    const unsigned sample = group / 6 % 29;
    switch (group % 6) {
    case 0: return std::string(1 + group * 73 % 997, 'a');
    case 1: return periodic_pattern(sample % cycle.size(), 1 + group * 17 % 51);
    case 2: return docs[1].substr(sample * 13, 14 + sample % 7);
    case 3: return docs[3].substr(sample * 11, 14 + sample % 7);
    case 4: {
        const std::array<std::string_view, 4> absent = {"ab", "cd", {"e\0", 2}, {"\xff" "a", 2}};
        return std::string(absent[sample % absent.size()]);
    }
    default:
        if (sample == 0) return std::string(499989, 'a');
        return periodic_pattern((sample + 1) % cycle.size(), 1 + sample);
    }
}

struct MatchAnswer {
    Hits hits{};
    std::vector<Position> first;
};

// The benchmark oracle can exploit the known constant and periodic documents.
// It scans the finite Thue–Morse and Fibonacci patterns directly.
MatchAnswer bench_matches(const Corpus& docs, std::string_view pattern) {
    constexpr std::size_t limit = 12;
    MatchAnswer answer;
    if (pattern.front() == 'a') {
        if (pattern.find_first_not_of('a') == std::string_view::npos) {
            const auto count = docs[0].size() - pattern.size() + 1;
            answer.hits = {count, 1};
            for (std::size_t i = 0; i < std::min(limit, count); ++i) {
                answer.first.emplace_back(0, static_cast<int>(i));
            }
        }
        return answer;
    }
    const auto phase = cycle.find(pattern.front());
    if (phase != std::string_view::npos) {
        if (pattern != periodic_pattern(phase, pattern.size())) return answer;
        for (int d = 5; d <= 6; ++d) {
            const auto count = (docs[d].size() - pattern.size() - phase) / cycle.size() + 1;
            answer.hits.first += count;
            ++answer.hits.second;
            for (std::size_t i = 0; i < count && answer.first.size() < limit; ++i) {
                answer.first.emplace_back(d, static_cast<int>(phase + i * cycle.size()));
            }
        }
        return answer;
    }

    const int first = pattern.front() == 'b' || pattern.front() == 'c' ? 1 : 3;
    for (int d = first; d <= first + 1; ++d) {
        if (docs[d].find(pattern) != std::string::npos) ++answer.hits.second;
        for (std::size_t offset = docs[d].find(pattern); offset != std::string::npos;
             offset = docs[d].find(pattern, offset + 1)) {
            ++answer.hits.first;
            if (answer.first.size() < limit) answer.first.emplace_back(d, static_cast<int>(offset));
        }
    }
    return answer;
}

class Digest {
public:
    void byte(unsigned char c) {
        value_ = (value_ ^ c) * UINT64_C(1099511628211);
    }

    void number(uint64_t value) {
        for (int i = 0; i < 8; ++i) {
            byte(static_cast<unsigned char>(value));
            value >>= 8;
        }
    }

    uint64_t value() const { return value_; }

private:
    uint64_t value_ = UINT64_C(14695981039346656037);
};

uint64_t peak_rss_bytes() {
    rusage stats{};
    if (getrusage(RUSAGE_SELF, &stats) != 0) throw std::runtime_error("cannot read resource usage");
    uint64_t rss = stats.ru_maxrss;
#ifndef __APPLE__
    rss *= 1024;
#endif
    return rss;
}

int benchmark() {
    const auto docs = bench_documents();
    const auto start = std::chrono::steady_clock::now();
    const Index index(docs);
    constexpr unsigned groups = 5000;
    // Disjoint alphabets and nested document pairs give
    // 500000 + 315643224 + 88180975 + 64990 distinct nonempty strings.
    constexpr uint64_t distinct = 404389189;
    unsigned matches = 0;
    Digest digest;
    std::unordered_map<std::string, MatchAnswer> cached;
    for (unsigned group = 0; group < groups; ++group) {
        const auto pattern = bench_pattern(docs, group);
        const MatchAnswer* expected;
        MatchAnswer long_pattern;
        if (pattern.size() > 1000) {
            long_pattern = bench_matches(docs, pattern);
            expected = &long_pattern;
        } else {
            auto [it, inserted] = cached.try_emplace(pattern);
            if (inserted) it->second = bench_matches(docs, pattern);
            expected = &it->second;
        }

        const auto [occurrences, documents] = index.count(pattern);
        matches += Hits{occurrences, documents} == expected->hits;
        digest.number(occurrences);
        digest.number(documents);

        const auto limit = group % 13;
        const auto hits = index.locate(pattern, limit);
        const auto returned = std::min<std::size_t>(limit, expected->first.size());
        matches += hits.size() == returned &&
                   std::equal(hits.begin(), hits.end(), expected->first.begin());
        digest.number(hits.size());
        for (const auto& [doc, offset] : hits) {
            digest.number(doc);
            digest.number(offset);
        }

        const unsigned k = group % 257 == 0 ? 1 : 2 + group % 7;
        const auto sample = index.common(k);
        std::string_view wanted;
        if (k == 1) wanted = docs[0];
        if (k == 2) wanted = docs[2];
        matches += sample == wanted;
        digest.number(sample.size());
        for (unsigned char byte : sample) digest.byte(byte);

        const auto unique = index.unique();
        matches += unique == distinct;
        digest.number(unique);
    }

    constexpr unsigned queries = 4 * groups;
    const double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - start).count();
    const uint64_t rss = peak_rss_bytes();
    std::cout << "{\"bytes\":600000,\"documents\":" << docs.size() << ",\"queries\":" << queries
              << ",\"matches\":" << matches << ",\"mismatches\":" << queries - matches
              << ",\"digest\":\"" << std::hex << std::setw(16) << std::setfill('0') << digest.value()
              << "\",\"seconds\":" << std::setprecision(6) << seconds
              << ",\"peak_rss_bytes\":" << std::dec << rss << "}\n";
    return matches == queries && seconds <= 0.65 && rss <= (80ULL << 20) ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
    try {
        if (argc == 3 && std::string_view(argv[1]) == "run") {
            run_file(argv[2]);
            return 0;
        }
        if (argc == 2 && std::string_view(argv[1]) == "bench") return benchmark();
        throw std::runtime_error("usage: saislcp run <ops.txt> | saislcp bench");
    } catch (const std::exception& error) {
        std::cerr << "saislcp: " << error.what() << '\n';
        return 2;
    }
}
