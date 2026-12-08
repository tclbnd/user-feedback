#include "workload.hpp"

#include <charconv>
#include <cstdlib>
#include <iostream>

using namespace ledger;

static std::string json(std::string_view value) {
    std::string out = "\"";
    for (unsigned char c : value) {
        if (c == '"' || c == '\\') {
            out += '\\';
            out += static_cast<char>(c);
        } else if (c < 32) {
            constexpr char hex[] = "0123456789abcdef";
            out += "\\u00";
            out += hex[c >> 4];
            out += hex[c & 15];
        } else {
            out += static_cast<char>(c);
        }
    }
    return out + '"';
}

static uint64_t token(std::string_view text) {
    uint64_t result = 0;
    auto parsed = std::from_chars(text.data(), text.data() + text.size(), result);
    if (parsed.ec != std::errc{} || parsed.ptr != text.data() + text.size() || result == 0)
        throw std::invalid_argument("invalid snapshot token");
    return result;
}

static std::vector<std::string> words(const std::string &line) {
    std::istringstream input(line);
    std::vector<std::string> args;
    while (input >> std::ws && input.peek() != EOF) {
        std::string arg;
        if (!(input >> std::quoted(arg))) throw std::invalid_argument("unclosed quote");
        args.push_back(std::move(arg));
    }
    return args;
}

static void script(Store &db, std::istream &input) {
    std::optional<Batch> batch;
    std::string line;
    while (std::getline(input, line)) {
        const auto head = line.find_first_not_of(" \t\r");
        if (head == std::string::npos || line[head] == '#') continue;
        auto a = words(line);
        if (a.empty()) continue;
        const auto &op = a.front();
        size_t n = a.size() - 1;
        std::string result = "{\"op\":" + json(op);
        if ((op == "PUT" && n == 2) || (op == "DEL" && n == 1)) {
            Value value;
            if (op == "PUT") value = a[2];
            if (batch) {
                batch->emplace_back(a[1], std::move(value));
                continue;
            }
            result += ",\"seq\":" + std::to_string(db.commit({{a[1], std::move(value)}}));
        } else if (op == "BEGIN" && n == 0 && !batch) {
            batch.emplace();
        } else if (op == "ABORT" && n == 0 && batch) {
            batch.reset();
        } else if (op == "COMMIT" && n == 0 && batch) {
            result += ",\"seq\":" + std::to_string(db.commit(std::move(*batch)));
            batch.reset();
        } else if ((op == "GET" && n == 1) || (op == "SGET" && n == 2)) {
            auto value = db.get(a.back(), op == "SGET" ? token(a[1]) : 0);
            result += ",\"key\":" + json(a.back()) + ",\"value\":" +
                      (value ? json(*value) : "null");
        } else if ((op == "SCAN" && (n == 0 || n == 2)) ||
                   (op == "SSCAN" && (n == 1 || n == 3))) {
            bool pinned = op == "SSCAN";
            std::optional<std::string_view> lo, hi;
            if (n >= 2) {
                lo = a[n - 1];
                hi = a[n];
            }
            auto rows = db.scan(lo, hi, pinned ? token(a[1]) : 0);
            result += ",\"rows\":[";
            bool first = true;
            for (const auto &[k, v] : rows) {
                if (!first) result += ',';
                result += "[" + json(k) + "," + json(v) + "]";
                first = false;
            }
            result += ']';
        } else if (op == "SNAP" && n == 0) {
            result += ",\"snapshot\":" + std::to_string(db.snapshot());
        } else if (op == "CLOSE" && n == 1) {
            db.close(token(a[1]));
        } else if (op == "CHECKPOINT" && n == 0) {
            db.checkpoint();
        } else if (op == "COMPACT" && n == 0) {
            db.compact();
        } else if (op == "STATS" && n == 0) {
            result += ",\"versions\":" + std::to_string(db.versions());
        } else {
            throw std::invalid_argument("invalid command or transaction state: " + op);
        }
        std::cout << result << "}\n";
    }
    if (input.bad()) throw std::runtime_error("could not read commands");
}

int main(int argc, char **argv) {
    try {
        if (argc < 3) throw std::invalid_argument("usage: btreelog run DB [SCRIPT] | bench DB | stress DB | lifetime DB | overlap DB | interrupt DB staged|published");
        std::string_view command = argv[1];
        fs::path dir = argv[2];
        if (command == "run" && (argc == 3 || argc == 4)) {
            Store db(dir);
            if (argc == 3) script(db, std::cin);
            else {
                std::ifstream input(argv[3]);
                if (!input) throw std::runtime_error("open commands");
                script(db, input);
            }
        } else if (command == "bench" && argc == 3) {
            bench(dir);
        } else if (command == "stress" && argc == 3) {
            stress(dir);
        } else if (command == "lifetime" && argc == 3) {
            read_lifetime(dir);
        } else if (command == "overlap" && argc == 3) {
            overlap(dir);
        } else if (command == "interrupt" && argc == 4) {
            std::string_view point = argv[3];
            if (point != "staged" && point != "published") throw std::invalid_argument("unknown stop point");
            Store db(dir);
            db.compact([point](std::string_view phase) {
                if (phase == point) std::_Exit(86);
            });
        } else {
            throw std::invalid_argument("invalid command or arguments");
        }
        return 0;
    } catch (const std::exception &e) {
        std::cerr << "btreelog: " << e.what() << '\n';
        return 1;
    }
}
