#include "disk.hpp"
#include "lsm.hpp"

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <fcntl.h>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <sys/resource.h>
#include <thread>

namespace {
using lsm::Mutation;
using lsm::Store;
using Clock = std::chrono::steady_clock;

std::string token(std::istream& in) {
    std::string result;
    if (!(in >> std::quoted(result))) throw std::runtime_error("missing argument");
    return result;
}

void metrics(const Store& db, double seconds = 0, unsigned operations = 0) {
    const auto s = db.stats();
    const auto physical = s.wal_bytes + s.table_bytes + s.manifest_bytes;
    struct rusage usage {};
    if (getrusage(RUSAGE_SELF, &usage) != 0) throw std::runtime_error("getrusage");
    double mib = usage.ru_maxrss / 1024.0;
#ifdef __APPLE__
    mib /= 1024.0;
#endif
    std::cout << std::fixed << std::setprecision(6)
              << "{\"sequence\":" << s.sequence << ",\"l0_files\":" << s.l0_files
              << ",\"l1_files\":" << s.l1_files << ",\"compactions\":" << s.compactions
              << ",\"logical_bytes\":" << s.logical_bytes << ",\"wal_bytes\":" << s.wal_bytes
              << ",\"table_bytes\":" << s.table_bytes << ",\"manifest_bytes\":" << s.manifest_bytes
              << ",\"write_amp\":" << (s.logical_bytes ? double(physical) / s.logical_bytes : 0)
              << ",\"seconds\":" << seconds << ",\"ops\":" << operations
              << ",\"ops_per_s\":" << (seconds ? operations / seconds : 0)
              << ",\"peak_rss_mib\":" << mib << "}\n";
}

void script(Store& db, std::istream& input) {
    std::map<std::string, lsm::Snapshot> snapshots;
    std::vector<Mutation> batch;
    bool batching = false;
    unsigned number = 0;
    for (std::string line; std::getline(input, line);) {
        ++number;
        try {
            std::istringstream row(line);
            std::string command;
            if (!(row >> command) || command[0] == '#') continue;
            if (command == "put" || command == "del") {
                Mutation op{token(row), std::nullopt};
                if (command == "put") op.value = token(row);
                if (batching) batch.push_back(std::move(op));
                else db.commit({std::move(op)});
            } else if (command == "begin") {
                if (batching) throw std::runtime_error("batch already open");
                batching = true;
            } else if (command == "commit") {
                if (!batching) throw std::runtime_error("no open batch");
                db.commit(batch);
                batch.clear();
                batching = false;
            } else if (command == "get") {
                const auto key = token(row);
                row >> std::ws;
                const auto value = row.eof() ? db.get(key) : db.get(key, &snapshots.at(token(row)));
                std::cout << "get " << std::quoted(key) << ' ';
                if (value) std::cout << std::quoted(*value);
                else std::cout << "null";
                std::cout << '\n';
            } else if (command == "snap") {
                if (!snapshots.emplace(token(row), db.snapshot()).second) {
                    throw std::runtime_error("snapshot name already exists");
                }
            } else if (command == "release") {
                if (!snapshots.erase(token(row))) throw std::runtime_error("unknown snapshot");
            } else if (command == "flush") {
                db.flush();
            } else if (command == "wait") {
                db.wait();
            } else if (command == "stats") {
                metrics(db);
            } else {
                throw std::runtime_error("unknown command");
            }
            row >> std::ws;
            if (!row.eof()) throw std::runtime_error("unexpected argument");
        } catch (const std::exception& e) {
            throw std::runtime_error("line " + std::to_string(number) + ": " + e.what());
        }
    }
    if (batching || input.bad()) throw std::runtime_error("incomplete workload");
}

std::string key(unsigned range, unsigned offset) {
    return std::to_string(100000 + range) + "/" + std::to_string(100000 + offset);
}

void bench(Store& db) {
    constexpr unsigned ranges = 96;
    constexpr unsigned updates = 12;
    constexpr unsigned per_range = 64;
    constexpr unsigned value_size = 2048;
    const auto start = Clock::now();
    for (unsigned step = 0; step < ranges + updates; ++step) {
        const unsigned range = step < ranges ? step : (step - ranges) * 7 % ranges;
        std::vector<Mutation> batch;
        for (unsigned item = 0; item < per_range; ++item) {
            batch.push_back({key(range, item), std::string(value_size, char('a' + step % 26))});
        }
        db.commit(batch);
        db.flush();
        db.wait();
        if (db.get(batch.back().key) != batch.back().value) throw std::runtime_error("benchmark read mismatch");
    }
    for (unsigned range = 0; range < ranges; ++range) {
        unsigned step = range;
        for (unsigned i = 0; i < updates; ++i) {
            if (i * 7 % ranges == range) step = ranges + i;
        }
        if (db.get(key(range, 0)) != std::string(value_size, char('a' + step % 26))) {
            throw std::runtime_error("benchmark final read mismatch");
        }
    }
    metrics(db, std::chrono::duration<double>(Clock::now() - start).count(), (ranges + updates) * per_range);
}

void race(Store& db, unsigned rounds) {
    const std::string stable(8192, 's');
    db.commit({{"stable", stable}});
    db.flush();
    db.wait();
    const auto view = db.snapshot();
    std::atomic<bool> done{false};
    std::atomic<unsigned> ready{0}, reads{0}, misses{0};
    std::vector<std::thread> readers;
    std::vector<std::exception_ptr> read_errors(4), write_errors(2);
    for (unsigned i = 0; i < read_errors.size(); ++i) {
        readers.emplace_back([&, i] {
            ++ready;
            try {
                while (!done) {
                    if (db.get("stable") != stable) ++misses;
                    if (db.get("stable", &view) != stable) ++misses;
                    reads += 2;
                    std::this_thread::yield();
                }
            } catch (...) {
                read_errors[i] = std::current_exception();
            }
        });
    }
    while (ready != readers.size()) std::this_thread::yield();
    std::vector<std::thread> writers;
    for (unsigned i = 0; i < write_errors.size(); ++i) {
        writers.emplace_back([&, i] {
            try {
                const auto value = std::string(4096, char('a' + i));
                for (unsigned round = 0; round < rounds; ++round) {
                    db.commit({{key(i, 0), value}, {key(i, 1), value}});
                    db.flush();
                    db.wait();
                }
            } catch (...) {
                write_errors[i] = std::current_exception();
            }
        });
    }
    for (auto& thread : writers) thread.join();
    done = true;
    for (auto& thread : readers) thread.join();
    for (const auto& error : read_errors) if (error) std::rethrow_exception(error);
    for (const auto& error : write_errors) if (error) std::rethrow_exception(error);
    for (unsigned i = 0; i < write_errors.size(); ++i) {
        const auto value = std::string(4096, char('a' + i));
        if (db.get(key(i, 0)) != value || db.get(key(i, 1)) != value) {
            throw std::runtime_error("concurrent writes lost");
        }
    }
    std::cout << "{\"reads\":" << reads << ",\"misses\":" << misses
              << ",\"writes\":" << rounds * 4 << "}\n";
}

[[noreturn]] void interrupt(Store& db, const std::filesystem::path& path, const std::string& mode) {
    auto record = lsm::disk::encode_batch(db.stats().sequence + 1,
        {{"carry", "interrupted overwrite"}, {"interrupted", "partial batch"}});
    if (mode == "header") record.resize(7);
    else if (mode == "body") record.pop_back();
    else if (mode == "crc") record.back() ^= 1;
    else if (mode != "complete") throw std::runtime_error("unknown interruption mode");
    lsm::disk::File journal(path / "WAL", O_WRONLY | O_APPEND);
    journal.write(record);
    journal.sync();
    std::cout << "interrupted " << mode << " (" << record.size() << " bytes)\n" << std::flush;
    std::_Exit(86);
}

bool fresh(const Store& db) { return db.stats().sequence == 0; }
}  // namespace

int main(int argc, char** argv) {
    if (argc < 3 || argc > 4) {
        std::cerr << "usage: lsmctl run DIR [WORKLOAD|-] | bench DIR | race DIR [ROUNDS] | interrupt DIR MODE\n";
        return 2;
    }
    try {
        const std::string command(argv[1]);
        const std::filesystem::path path(argv[2]);
        Store db(path);
        if (command == "run") {
            if (argc == 3 || std::string(argv[3]) == "-") script(db, std::cin);
            else {
                std::ifstream input(argv[3]);
                if (!input) throw std::runtime_error("cannot open workload");
                script(db, input);
            }
        } else if (command == "bench" && argc == 3 && fresh(db)) {
            bench(db);
        } else if (command == "race" && fresh(db)) {
            const auto rounds = argc == 4 ? std::stoul(argv[3]) : 24;
            if (rounds == 0 || rounds > 1000) throw std::runtime_error("invalid rounds");
            race(db, static_cast<unsigned>(rounds));
        } else if (command == "interrupt" && argc == 4) {
            interrupt(db, path, argv[3]);
        } else {
            throw std::runtime_error("invalid command or nonempty workload directory");
        }
    } catch (const std::exception& e) {
        std::cerr << "lsmctl: " << e.what() << '\n';
        return 2;
    }
}
