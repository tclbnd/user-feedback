#ifndef BTREELOG_WORKLOAD_HPP
#define BTREELOG_WORKLOAD_HPP

#include "store.hpp"

#include <atomic>
#include <chrono>
#include <future>
#include <iostream>
#include <thread>

namespace ledger {

inline void require(bool condition, const char *message) {
    if (!condition) throw std::runtime_error(message);
}

inline std::string numbered(size_t number) {
    std::string digits = std::to_string(number);
    return "item-" + std::string(6 - digits.size(), '0') + digits;
}

inline std::string listing(size_t number, int revision) {
    return numbered(number) + ":" + std::to_string(revision) + ":" +
           std::string(72, static_cast<char>('a' + number % 26));
}

inline void fresh(const fs::path &directory) {
    if (fs::exists(directory) && !fs::is_empty(directory))
        throw std::invalid_argument("workload requires an empty directory");
}

inline void bench(const fs::path &dir) {
    fresh(dir);
    constexpr size_t keys = 50000, changes = 60000, points = 70000, ranges = 700;
    using Clock = std::chrono::steady_clock;
    auto start = Clock::now();
    bool correct = true;
    uint64_t digest = UINT64_C(14695981039346656037);
    {
        Store db(dir);
        Batch batch;
        batch.reserve(250);
        uint64_t view = 0;
        for (size_t i = 0; i < changes; i++) {
            size_t k = i % keys;
            if (i >= keys && k % 5 == 0) batch.emplace_back(numbered(k), std::nullopt);
            else batch.emplace_back(numbered(k), listing(k, i >= keys ? 2 : 1));
            if (batch.size() == 250) {
                db.commit(std::move(batch));
                batch.clear();
                batch.reserve(250);
            }
            if ((i + 1) % 10000 == 0) db.checkpoint();
            if (i + 1 == keys) view = db.snapshot();
        }
        db.compact();
        if (db.get(numbered(0), view) != listing(0, 1)) correct = false;
        if (db.get(numbered(0))) correct = false;
        db.close(view);
        db.compact();
        for (size_t i = 0; i < points; i++) {
            size_t k = (i * 40213 + 43) % keys;
            Value want;
            if (k >= 10000 || k % 5 != 0) want = listing(k, k < 10000 ? 2 : 1);
            if (db.get(numbered(k)) != want) correct = false;
        }
        constexpr size_t range_workers = 12;
        std::atomic<bool> range_ok{true};
        std::promise<void> begin_ranges;
        auto start_ranges = begin_ranges.get_future().share();
        std::vector<std::thread> scans;
        for (size_t worker = 0; worker < range_workers; worker++) {
            scans.emplace_back([&, worker] {
                start_ranges.wait();
                try {
                    for (size_t i = worker; i < ranges; i += range_workers) {
                        size_t lo = 32000 + (i * 761) % 17000;
                        auto rows = db.scan(numbered(lo), numbered(lo + 24));
                        if (rows.size() != 24) range_ok = false;
                        for (size_t j = 0; j < rows.size() && j < 24; j++)
                            if (rows[j] != Rows::value_type(numbered(lo + j), listing(lo + j, 1))) range_ok = false;
                    }
                } catch (...) { range_ok = false; }
            });
        }
        begin_ranges.set_value();
        for (auto &worker : scans) worker.join();
        if (!range_ok) correct = false;
    }
    size_t live = 0;
    {
        Store db(dir);
        auto recovered = db.scan();
        live = recovered.size();
        size_t i = 0;
        for (size_t k = 0; k < keys; k++) {
            if (k < 10000 && k % 5 == 0) continue;
            if (i == live || recovered[i] != Rows::value_type(numbered(k), listing(k, k < 10000 ? 2 : 1))) {
                correct = false;
                break;
            }
            ++i;
        }
        if (i != live) correct = false;
        for (const auto &entry : recovered)
            for (unsigned char byte : entry.second)
                digest = (digest ^ byte) * UINT64_C(1099511628211);
    }
    double seconds = std::chrono::duration<double>(Clock::now() - start).count();
    std::cout << "{\"ok\":" << (correct ? "true" : "false") << ",\"changes\":" << changes << ",\"points\":" << points
              << ",\"ranges\":" << ranges << ",\"live\":" << live << ",\"digest\":" << digest
              << ",\"seconds\":" << seconds << "}\n";
}

inline void stress(const fs::path &dir) {
    fresh(dir);
    constexpr int writers = 3, rounds = 160, readers = 4;
    const Batch original{{"meter-a", "initial"}, {"meter-b", "initial"}, {"meter-c", "initial"}};
    {
        Store db(dir);
        db.commit(original);
        db.checkpoint();
        uint64_t held = db.snapshot();
        std::atomic<bool> okay{true};
        std::atomic<int> reads{0}, remaining{writers};
        std::promise<void> go;
        auto start = go.get_future().share();
        std::vector<std::thread> jobs;
        for (int writer = 0; writer < writers; writer++) {
            jobs.emplace_back([&, writer] {
                start.wait();
                try {
                    for (int i = 0; i < rounds; i++) {
                        auto label = std::to_string(writer) + "/" + std::to_string(i);
                        db.commit({{"meter-a", label}, {"meter-b", label}, {"meter-c", label}});
                        if (i % 23 == 0) std::this_thread::yield();
                    }
                } catch (...) { okay = false; }
                --remaining;
            });
        }
        for (int reader = 0; reader < readers; reader++) {
            jobs.emplace_back([&] {
                start.wait();
                try {
                    for (int i = 0; i < 160 || (remaining > 0 && i < 1200); i++) {
                        const std::string lo = "meter-a", hi = "meter-c";
                        auto now = db.scan(lo, hi);
                        auto pinned = db.scan(lo, hi, held);
                        if (now.size() != 2 || now[0].first != "meter-a" || now[1].first != "meter-b" ||
                            now[0].second != now[1].second || pinned != Rows{{"meter-a", "initial"}, {"meter-b", "initial"}})
                            okay = false;
                        ++reads;
                        std::this_thread::yield();
                    }
                } catch (...) { okay = false; }
            });
        }
        jobs.emplace_back([&] {
            start.wait();
            try {
                for (int i = 0; i < 18; i++) {
                    db.checkpoint();
                    db.compact();
                    std::this_thread::yield();
                }
            } catch (...) { okay = false; }
        });
        go.set_value();
        for (auto &job : jobs) job.join();
        require(okay && reads >= readers * 160, "concurrent range or snapshot diverged");
        require(db.get("meter-a", held) == "initial", "long snapshot changed");
        db.close(held);
        db.compact();
        require(db.versions() == 3, "obsolete versions retained");
    }
    Store db(dir);
    auto rows = db.scan();
    require(rows.size() == 3 && rows[0].second == rows[1].second && rows[1].second == rows[2].second &&
            rows[0].second.size() >= 3 && rows[0].second.substr(2) == "159", "reopen disagrees after concurrency");
    std::cout << "{\"ok\":true,\"writers\":" << writers << ",\"readers\":" << readers
              << ",\"commits\":" << writers * rounds << "}\n";
}

inline void read_lifetime(const fs::path &dir) {
    fresh(dir);
    Store db(dir);
    const std::string older(4096, 'a'), newer(4096, 'b');
    db.commit({{"booking", older}});
    db.checkpoint();
    auto snapshot = db.snapshot();
    std::promise<void> selected, resume;
    auto resume_read = resume.get_future();
    auto read = std::async(std::launch::async, [&] {
        return db.scan({}, {}, snapshot, [&] {
            selected.set_value();
            resume_read.wait();
        });
    });
    selected.get_future().wait();
    try {
        db.commit({{"booking", newer}});
        db.compact();
    } catch (...) {
        resume.set_value();
        throw;
    }
    resume.set_value();
    require(read.get() == Rows{{"booking", older}}, "in-flight range changed");
    require(db.get("booking", snapshot) == older && db.get("booking") == newer, "snapshot lifetime mismatch");
    db.close(snapshot);
    db.compact();
    require(db.versions() == 1, "superseded value retained");
    std::cout << "{\"ok\":true}\n";
}


inline void overlap(const fs::path &dir) {
    fresh(dir);
    {
        Store db(dir);
        db.commit({{"slot-a", "initial"}, {"slot-b", "initial"}});
        const auto old = db.snapshot();
        std::promise<void> captured, publish;
        auto can_publish = publish.get_future();
        auto background = std::async(std::launch::async, [&] {
            db.compact([&](std::string_view phase) {
                if (phase == "captured") {
                    captured.set_value();
                    can_publish.wait();
                }
            });
        });
        captured.get_future().wait();
        uint64_t later;
        try {
            db.commit({{"slot-a", std::nullopt}, {"slot-b", "next"}, {"slot-c", "new"}});
            later = db.snapshot();
        } catch (...) {
            publish.set_value();
            throw;
        }
        publish.set_value();
        background.get();
        require(db.scan({}, {}, old) == Rows{{"slot-a", "initial"}, {"slot-b", "initial"}},
                "capture view changed while publishing");
        require(db.scan({}, {}, later) == Rows{{"slot-b", "next"}, {"slot-c", "new"}},
                "post-capture view changed while publishing");
        db.close(old);
        db.close(later);
    }
    Store reopened(dir);
    require(reopened.scan() == Rows{{"slot-b", "next"}, {"slot-c", "new"}},
            "post-capture writes missing from recovery");
    std::cout << "{\"ok\":true}\n";
}

}  // namespace ledger
#endif
