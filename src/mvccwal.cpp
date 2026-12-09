#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

namespace fs = std::filesystem;

static std::string json_escape(const std::string &s) {
    std::string out;
    out.reserve(s.size() + 4);
    for (unsigned char c : s) {
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else out.push_back((char)c);
    }
    return out;
}

static uint64_t fnv1a_dump(const std::map<std::string, std::string> &kv) {
    uint64_t h = 0xcbf29ce484222325ULL;
    auto upd = [&](const std::string &s) {
        for (unsigned char c : s) { h ^= c; h *= 0x100000001b3ULL; }
        h ^= 0; h *= 0x100000001b3ULL;
    };
    for (const auto &p : kv) {
        upd(p.first);
        upd(p.second);
    }
    return h;
}

class NaiveMvccDb {
public:
    std::string dir;
    std::mutex mu;
    std::map<std::string, std::string> store;
    struct Tx {
        std::map<std::string, std::pair<bool, std::string>> writes;
    };
    std::unordered_map<uint64_t, Tx> active_tx;
    std::unordered_map<uint64_t, std::map<std::string, std::string>> snaps;
    uint64_t wal_bytes = 0;

    explicit NaiveMvccDb(const std::string &d) : dir(d) {
        fs::create_directories(dir);
        recover();
    }

    void recover() {
        store.clear();
        active_tx.clear();
        snaps.clear();
        std::ifstream ck(dir + "/meta.a");
        if (ck.is_open()) {
            std::string line;
            while (std::getline(ck, line)) {
                auto sp = line.find('\t');
                if (sp != std::string::npos) {
                    store[line.substr(0, sp)] = line.substr(sp + 1);
                }
            }
        }
        std::ifstream wal(dir + "/wal.log");
        if (wal.is_open()) {
            std::string op, k, v;
            while (wal >> op) {
                if (op == "PUT") {
                    wal >> k >> v;
                    store[k] = v;
                } else if (op == "DEL") {
                    wal >> k;
                    store.erase(k);
                }
            }
        }
    }

    void append_wal_line(const std::string &line) {
        std::ofstream wal(dir + "/wal.log", std::ios::app);
        wal << line << "\n";
        wal.flush();
        wal_bytes += line.size() + 1;
    }

    void begin(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        active_tx[tx] = Tx{};
    }

    void put(uint64_t tx, const std::string &k, const std::string &v) {
        std::lock_guard<std::mutex> lk(mu);
        active_tx[tx].writes[k] = {true, v};
        append_wal_line("PUT " + k + " " + v);
    }

    void del(uint64_t tx, const std::string &k) {
        std::lock_guard<std::mutex> lk(mu);
        active_tx[tx].writes[k] = {false, ""};
        append_wal_line("DEL " + k);
    }

    bool commit(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        auto it = active_tx.find(tx);
        if (it == active_tx.end()) return false;
        for (const auto &w : it->second.writes) {
            if (w.second.first) store[w.first] = w.second.second;
            else store.erase(w.first);
        }
        active_tx.erase(it);
        return true;
    }

    void abort(uint64_t tx) {
        std::lock_guard<std::mutex> lk(mu);
        active_tx.erase(tx);
    }

    bool get(uint64_t tx, const std::string &k, std::string &out) {
        std::lock_guard<std::mutex> lk(mu);
        if (tx > 0 && active_tx.count(tx)) {
            auto &w = active_tx[tx].writes;
            if (w.count(k)) {
                if (!w[k].first) return false;
                out = w[k].second;
                return true;
            }
        }
        auto it = store.find(k);
        if (it == store.end()) return false;
        out = it->second;
        return true;
    }

    std::vector<std::pair<std::string, std::string>> scan(uint64_t tx, const std::string &lo, const std::string &hi) {
        std::lock_guard<std::mutex> lk(mu);
        std::map<std::string, std::string> view = store;
        if (tx > 0 && active_tx.count(tx)) {
            for (const auto &w : active_tx[tx].writes) {
                if (w.second.first) view[w.first] = w.second.second;
                else view.erase(w.first);
            }
        }
        std::vector<std::pair<std::string, std::string>> rows;
        for (const auto &p : view) {
            if (lo != "*" && p.first < lo) continue;
            if (hi != "*" && p.first >= hi) continue;
            rows.push_back(p);
        }
        return rows;
    }

    void snap_open(uint64_t sid) {
        std::lock_guard<std::mutex> lk(mu);
        snaps[sid] = store;
    }

    void snap_close(uint64_t sid) {
        std::lock_guard<std::mutex> lk(mu);
        snaps.erase(sid);
    }

    bool snap_get(uint64_t sid, const std::string &k, std::string &out) {
        std::lock_guard<std::mutex> lk(mu);
        auto sit = snaps.find(sid);
        if (sit == snaps.end()) return false;
        auto it = sit->second.find(k);
        if (it == sit->second.end()) return false;
        out = it->second;
        return true;
    }

    std::vector<std::pair<std::string, std::string>> snap_scan(uint64_t sid, const std::string &lo, const std::string &hi) {
        std::lock_guard<std::mutex> lk(mu);
        std::vector<std::pair<std::string, std::string>> rows;
        auto sit = snaps.find(sid);
        if (sit == snaps.end()) return rows;
        for (const auto &p : sit->second) {
            if (lo != "*" && p.first < lo) continue;
            if (hi != "*" && p.first >= hi) continue;
            rows.push_back(p);
        }
        return rows;
    }

    void ckpt() {
        std::lock_guard<std::mutex> lk(mu);
        std::ofstream ck(dir + "/meta.a", std::ios::trunc);
        for (const auto &p : store) ck << p.first << "\t" << p.second << "\n";
        ck.flush();
        std::ofstream wal(dir + "/wal.log", std::ios::trunc);
        wal.flush();
    }
};

static void print_rows(const char *op, const char *id_name, uint64_t id,
                       const std::vector<std::pair<std::string, std::string>> &rows) {
    printf("{\"op\":\"%s\",\"%s\":%llu,\"rows\":[", op, id_name, (unsigned long long)id);
    for (size_t i = 0; i < rows.size(); i++) {
        if (i) printf(",");
        printf("[\"%s\",\"%s\"]", json_escape(rows[i].first).c_str(), json_escape(rows[i].second).c_str());
    }
    printf("]}\n");
}

static int run_script(const std::string &db_dir, const std::string &ops_file) {
    NaiveMvccDb db(db_dir);
    std::ifstream in(ops_file);
    if (!in.is_open()) return 1;
    std::string line;
    bool last_was_dump = false;
    while (std::getline(in, line)) {
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd) || cmd[0] == '#') continue;
        last_was_dump = false;
        if (cmd == "BEGIN") {
            uint64_t tx; iss >> tx; db.begin(tx);
        } else if (cmd == "PUT") {
            uint64_t tx; std::string k, v; iss >> tx >> k >> v; db.put(tx, k, v);
        } else if (cmd == "DEL") {
            uint64_t tx; std::string k; iss >> tx >> k; db.del(tx, k);
        } else if (cmd == "COMMIT") {
            uint64_t tx; iss >> tx;
            bool ok = db.commit(tx);
            printf("{\"op\":\"commit\",\"tx\":%llu,\"ok\":%s,\"conflict\":false}\n",
                   (unsigned long long)tx, ok ? "true" : "false");
        } else if (cmd == "ABORT") {
            uint64_t tx; iss >> tx; db.abort(tx);
        } else if (cmd == "GET") {
            uint64_t tx; std::string k, v; iss >> tx >> k;
            bool f = db.get(tx, k, v);
            printf("{\"op\":\"get\",\"tx\":%llu,\"key\":\"%s\",\"found\":%s,\"val\":\"%s\"}\n",
                   (unsigned long long)tx, json_escape(k).c_str(), f ? "true" : "false",
                   f ? json_escape(v).c_str() : "");
        } else if (cmd == "SCAN") {
            uint64_t tx; std::string lo, hi; iss >> tx >> lo >> hi;
            print_rows("scan", "tx", tx, db.scan(tx, lo, hi));
        } else if (cmd == "SNAP_OPEN") {
            uint64_t sid; iss >> sid; db.snap_open(sid);
        } else if (cmd == "SNAP_CLOSE") {
            uint64_t sid; iss >> sid; db.snap_close(sid);
        } else if (cmd == "SNAP_GET") {
            uint64_t sid; std::string k, v; iss >> sid >> k;
            bool f = db.snap_get(sid, k, v);
            printf("{\"op\":\"snap_get\",\"sid\":%llu,\"key\":\"%s\",\"found\":%s,\"val\":\"%s\"}\n",
                   (unsigned long long)sid, json_escape(k).c_str(), f ? "true" : "false",
                   f ? json_escape(v).c_str() : "");
        } else if (cmd == "SNAP_SCAN") {
            uint64_t sid; std::string lo, hi; iss >> sid >> lo >> hi;
            print_rows("snap_scan", "sid", sid, db.snap_scan(sid, lo, hi));
        } else if (cmd == "CKPT") {
            db.ckpt();
        } else if (cmd == "GC") {
            printf("{\"op\":\"gc\",\"reclaimed\":0,\"versions\":%zu}\n", db.store.size());
        } else if (cmd == "CRASH_REOPEN" || cmd == "DOUBLE_CRASH_REOPEN") {
            db.recover();
        } else if (cmd == "CRASH_TRUNC_WAL") {
            uint64_t nb = 0; iss >> nb;
            std::string wp = db_dir + "/wal.log";
            if (fs::exists(wp)) {
                auto sz = fs::file_size(wp);
                fs::resize_file(wp, sz > nb ? sz - nb : 0);
            }
            db.recover();
        } else if (cmd == "CRASH_CORRUPT_WAL_TAIL") {
            std::string wp = db_dir + "/wal.log";
            std::fstream wf(wp, std::ios::in | std::ios::out | std::ios::binary);
            if (wf.is_open()) {
                wf.seekp(0, std::ios::end);
                auto sz = wf.tellp();
                if (sz > 4) { wf.seekp(sz - (std::streamoff)4); wf.write("\xff\xff\xff\xff", 4); }
            }
            db.recover();
        } else if (cmd == "CRASH_TORN_META") {
            std::ofstream mf(db_dir + "/meta.a", std::ios::trunc);
            mf << "CORRUPT_HALF";
            mf.flush();
            db.recover();
        } else if (cmd == "DUMP") {
            uint64_t dig = fnv1a_dump(db.store);
            printf("{\"op\":\"dump\",\"ok\":true,\"count\":%zu,\"versions\":%zu,\"digest\":\"%016llx\"}\n",
                   db.store.size(), db.store.size(), (unsigned long long)dig);
            last_was_dump = true;
        }
    }
    if (!last_was_dump) {
        uint64_t dig = fnv1a_dump(db.store);
        printf("{\"op\":\"dump\",\"ok\":true,\"count\":%zu,\"versions\":%zu,\"digest\":\"%016llx\"}\n",
               db.store.size(), db.store.size(), (unsigned long long)dig);
    }
    return 0;
}

static int run_bench(const std::string &db_dir) {
    fs::remove_all(db_dir);
    auto t0 = std::chrono::steady_clock::now();
    NaiveMvccDb db(db_dir);
    uint64_t logical = 0;
    const int total_ops = 40000;
    for (int i = 0; i < total_ops; i++) {
        std::string k = "k_" + std::to_string(i % 2000);
        std::string v = "val_" + std::to_string(i) + "_payload_data";
        uint64_t tx = (uint64_t)(i + 1);
        db.begin(tx);
        db.put(tx, k, v);
        db.commit(tx);
        logical += k.size() + v.size();
        if (i > 0 && i % 10000 == 0) db.ckpt();
    }
    auto t1 = std::chrono::steady_clock::now();
    double sec = std::chrono::duration<double>(t1 - t0).count();
    double wamp = logical ? (double)db.wal_bytes / (double)logical : 0.0;
    uint64_t dig = fnv1a_dump(db.store);
    printf("{\"ok\":true,\"ops\":%d,\"seconds\":%.6f,\"wal_bytes\":%llu,\"logical_bytes\":%llu,\"write_amp\":%.3f,\"count\":%zu,\"digest\":\"%016llx\"}\n",
           total_ops, sec, (unsigned long long)db.wal_bytes, (unsigned long long)logical,
           wamp, db.store.size(), (unsigned long long)dig);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 4 && strcmp(argv[1], "script") == 0) {
        return run_script(argv[2], argv[3]);
    }
    if (argc == 3 && strcmp(argv[1], "bench") == 0) {
        return run_bench(argv[2]);
    }
    fprintf(stderr, "usage: mvccwal <script db ops | bench db>\n");
    return 2;
}
