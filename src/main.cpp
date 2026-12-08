#include "store.hpp"

#include <chrono>
#include <future>
#include <iostream>
#include <memory>

static std::string json(std::string_view in) {
    std::string out = "\"";
    constexpr char hex[] = "0123456789abcdef";
    for (unsigned char c : in) {
        if (c == '"' || c == '\\') { out += '\\'; out += static_cast<char>(c); }
        else if (c < 32) {
            out += "\\u00";
            out += hex[c >> 4];
            out += hex[c & 15];
        } else out += static_cast<char>(c);
    }
    return out + '"';
}

static std::string arg(std::istream& in) {
    std::string token;
    if (!(in >> std::quoted(token))) throw std::runtime_error("ERR_SCRIPT");
    return token;
}

static u64 integer(const std::string& token) {
    if (token.empty() || token.find_first_not_of("0123456789") != std::string::npos)
        throw std::runtime_error("ERR_SCRIPT");
    return std::stoull(token);
}

static void end(std::istream& in) {
    std::string extra;
    if (in >> extra) throw std::runtime_error("ERR_SCRIPT");
}

static void result(const std::string& op, const std::string& status = "OK", const std::string& fields = {}) {
    std::cout << "{\"op\":" << json(op) << ",\"status\":" << json(status) << fields << "}\n";
}

class Task {
    std::promise<void> resume_;
    std::future<bool> job_;
public:
    bool running() const { return job_.valid(); }
    void start(Store& db) {
        if (running()) throw std::runtime_error("ERR_COMPACT_BUSY");
        resume_ = std::promise<void>();
        std::promise<void> ready;
        auto started = ready.get_future();
        job_ = std::async(std::launch::async, [&, ready = std::move(ready)]() mutable {
            bool announced = false;
            auto announce = [&] { if (!announced) { announced = true; ready.set_value(); } };
            auto gate = [&] { announce(); resume_.get_future().wait(); };
            try { auto changed = db.compact(true, gate); announce(); return changed; }
            catch (...) { announce(); throw; }
        });
        started.wait();
    }
    bool finish() {
        if (!running()) throw std::runtime_error("ERR_COMPACT_IDLE");
        resume_.set_value();
        return job_.get();
    }
    ~Task() { if (running()) { resume_.set_value(); job_.wait(); } }
};

static Mutation change(const std::string& op, std::istream& in) {
    if (op != "PUT" && op != "DEL") throw std::runtime_error("ERR_SCRIPT");
    auto key = arg(in);
    auto val = op == "PUT" ? arg(in) : "";
    end(in);
    return {op == "DEL", std::move(key), std::move(val)};
}

static void damage(const fs::path& root, std::string name, u64 n, bool truncate) {
    if (name == "ACTIVE") {
        std::ifstream manifest(root / "MANIFEST");
        std::string tag;
        u64 id;
        if (!(manifest >> tag >> id) || tag != "SEGLOG1") throw std::runtime_error("ERR_MANIFEST");
        name = segment_name(id);
    }
    if (name.size() < 14 || name.compare(0, 4, "seg-") != 0 ||
        name.compare(name.size() - 4, 4, ".log") != 0 ||
        name.find_first_not_of("0123456789", 4) != name.size() - 4)
        throw std::runtime_error("ERR_SEGMENT");
    File file(root / name, O_RDWR);
    auto size = file.size();
    if (truncate && n <= size) file.trim(size - n);
    else if (!truncate && n < size) {
        char byte;
        file.read(n, &byte, 1);
        byte ^= 1;
        if (::pwrite(file.fd, &byte, 1, static_cast<off_t>(n)) != 1) throw std::runtime_error("write");
    } else throw std::runtime_error("ERR_OFFSET");
    file.sync();
}

static void run(const fs::path& root, const fs::path& script) {
    std::ifstream input(script);
    if (!input) throw std::runtime_error("ERR_SCRIPT");
    auto db = std::make_unique<Store>(root);
    Task task;
    bool batch = false;
    std::vector<Mutation> pending;
    for (std::string line, op; std::getline(input, line);) {
        std::istringstream in(line);
        if (!(in >> op) || op.front() == '#') continue;
        if (!db && op != "REOPEN") throw std::runtime_error("ERR_CLOSED");
        if (op == "PUT" || op == "DEL") {
            auto mutation = change(op, in);
            if (batch) pending.push_back(std::move(mutation));
            else result(op, db->write({std::move(mutation)}, false));
            continue;
        }
        if (batch && op != "COMMIT") throw std::runtime_error("ERR_SCRIPT");
        if (op == "GET" || op == "SNAP_GET") {
            u64 id = op == "SNAP_GET" ? integer(arg(in)) : 0;
            auto key = arg(in);
            end(in);
            auto [ok, value] = db->get(key, id);
            if (op == "SNAP_GET" && !id) ok = false;
            result(op, ok ? "OK" : "ERR_SNAP", ",\"key\":" + json(key) +
                   ",\"found\":" + (ok && value ? "true" : "false") +
                   ",\"value\":" + (ok && value ? json(*value) : "null"));
            continue;
        }
        if (op == "SNAP_CLOSE") {
            auto id = integer(arg(in));
            end(in);
            result(op, db->snap_close(id) ? "OK" : "ERR_SNAP");
            continue;
        }
        if (op == "CRASH_TRUNCATE" || op == "CRASH_CORRUPT") {
            if (task.running()) throw std::runtime_error("ERR_COMPACT_BUSY");
            auto file = arg(in);
            auto n = integer(arg(in));
            end(in);
            db.reset();
            damage(root, file, n, op == "CRASH_TRUNCATE");
            result(op);
            continue;
        }
        if (op == "COMPACT_CRASH") {
            auto phase = arg(in);
            end(in);
            if (task.running()) throw std::runtime_error("ERR_COMPACT_BUSY");
            auto cut = phase == "PARTIAL" ? Cut::Partial : phase == "STAGED" ? Cut::Staged :
                       phase == "PUBLISHED" ? Cut::Published : Cut::None;
            if (cut == Cut::None) throw std::runtime_error("ERR_SCRIPT");
            std::cout.flush();
            db->compact(true, {}, cut);
            result(op, "ERR_NO_WORK");
            continue;
        }
        end(in);
        if (op == "BATCH") batch = true;
        else if (op == "COMMIT" && batch) {
            result(op, db->write(pending, true));
            pending.clear();
            batch = false;
        } else if (op == "SNAP_OPEN") {
            auto id = db->snap_open();
            result(op, id ? "OK" : "ERR_SNAP_LIMIT", ",\"snap_id\":" + std::to_string(id));
        } else if (op == "COMPACT_BEGIN") { task.start(*db); result(op); }
        else if (op == "COMPACT" || op == "COMPACT_END") {
            if (op == "COMPACT" && task.running()) throw std::runtime_error("ERR_COMPACT_BUSY");
            bool changed = op == "COMPACT" ? db->compact(true) : task.finish();
            result(op, "OK", changed ? ",\"reclaimed\":true" : ",\"reclaimed\":false");
        } else if (op == "REOPEN") {
            if (task.running()) throw std::runtime_error("ERR_COMPACT_BUSY");
            if (db) db->sync();
            db.reset();
            db = std::make_unique<Store>(root);
            result(op);
        } else if (op == "ROTATE") { db->rotate(); result(op); }
        else if (op == "SYNC") { db->sync(); result(op); }
        else if (op == "STATS") {
            auto s = db->stats();
            result(op, "OK", ",\"logical_bytes\":" + std::to_string(s.logical) +
                   ",\"written_bytes\":" + std::to_string(s.written) + ",\"live_bytes\":" + std::to_string(s.live) +
                   ",\"disk_bytes\":" + std::to_string(s.disk) + ",\"segments\":" + std::to_string(s.segments));
        } else throw std::runtime_error("ERR_SCRIPT");
    }
    if (batch || task.running()) throw std::runtime_error("ERR_SCRIPT");
    if (db) db->sync();
}

static void bench(const fs::path& root, u64 ops) {
    using Clock = std::chrono::steady_clock;
    constexpr size_t Keys = 2048, Step = 192, Group = 24;
    auto start = Clock::now();
    Store db(root);
    std::vector<std::string> keys;
    for (size_t k = 0; k < Keys; ++k) keys.push_back("k" + std::to_string(k));
    std::vector<u64> current(Keys), frozen;
    auto value = [](u64 id) { auto s = std::to_string(id) + ":"; return s.append(992 - s.size(), 'v'); };
    auto matches = [&](size_t k, u64 id, u64 snap = 0) {
        auto [ok, val] = db.get(keys[k], snap);
        return ok && (id && id % 23 ? val == value(id) : !val);
    };
    bool consistent = true;
    u64 sid = 0, compacted = 0;
    for (u64 i = 1; i <= ops;) {
        auto count = std::min<u64>((i - 1) % Group == 0 ? 1 : Group - 1, ops - i + 1);
        std::vector<Mutation> group;
        group.reserve(count);
        for (u64 j = 0; j < count; ++j, ++i) {
            auto k = (i - 1) % Keys;
            current[k] = i;
            group.push_back({i % 23 == 0, keys[k], i % 23 ? value(i) : ""});
        }
        if (db.write(group, count > 1) != "OK") throw std::runtime_error("ERR_BENCH_WRITE");
        if ((i - 1) % Step == 0 || i > ops) {
            auto k = (i - 2) % Keys;
            if (!sid || (i - 1) / Step % 8 == 0) {
                if (sid) db.snap_close(sid);
                sid = db.snap_open();
                frozen = current;
            }
            compacted += db.compact();
            consistent &= matches(k, current[k]) && matches(k, frozen[k], sid);
        }
    }
    db.snap_close(sid);
    compacted += db.compact();
    db.sync();
    for (size_t k = 0; k < Keys; ++k) consistent &= matches(k, current[k]);
    auto s = db.stats();
    double seconds = std::chrono::duration<double>(Clock::now() - start).count();
    std::cout << std::setprecision(9) << "{\"ops\":" << ops << ",\"seconds\":" << seconds
              << ",\"write_amp\":" << double(s.written) / s.logical << ",\"live_bytes\":" << s.live
              << ",\"disk_bytes\":" << s.disk << ",\"written_bytes\":" << s.written
              << ",\"logical_bytes\":" << s.logical << ",\"compactions\":" << compacted
              << ",\"consistent\":" << (consistent ? "true" : "false") << "}\n";
}

int main(int argc, char** argv) {
    try {
        std::string mode = argc > 1 ? argv[1] : "";
        if (mode == "run" && argc == 4) run(argv[2], argv[3]);
        else if (mode == "bench" && (argc == 3 || (argc == 5 && std::string(argv[3]) == "--ops"))) {
            auto ops = argc == 5 ? integer(argv[4]) : 40000;
            if (!ops || ops > 10000000) throw std::runtime_error("ERR_OPS");
            bench(argv[2], ops);
        } else throw std::runtime_error("usage: seglog run DIR SCRIPT | seglog bench DIR [--ops N]");
        return 0;
    } catch (const std::exception& e) {
        result("ERROR", e.what());
        return 1;
    }
}
