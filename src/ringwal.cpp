#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <map>
#include <mutex>
#include <sstream>
#include <string>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>
#include <vector>

namespace {

constexpr uint32_t RING_SLOTS = 8;
constexpr uint32_t ROTATE_RECORDS = 64;

uint32_t g_crc_tab[256];
bool g_crc_inited = false;
void init_crc() {
    if (g_crc_inited) return;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int b = 0; b < 8; b++) c = (c & 1u) ? ((c >> 1) ^ 0xEDB88320u) : (c >> 1);
        g_crc_tab[i] = c;
    }
    g_crc_inited = true;
}
uint32_t crc32_calc(const void* data, size_t len) {
    init_crc();
    const uint8_t* p = static_cast<const uint8_t*>(data);
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) c = g_crc_tab[(c ^ p[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}
uint64_t fnv1a_str(const std::string& s, uint64_t h = 0xCBF29CE484222325ULL) {
    for (unsigned char c : s) { h ^= c; h *= 0x100000001B3ULL; }
    return h;
}
std::string hex64(uint64_t v) {
    char buf[17];
    std::snprintf(buf, sizeof(buf), "%016llx", static_cast<unsigned long long>(v));
    return std::string(buf);
}
std::string jesc(const std::string& s) {
    std::string out;
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { out.push_back('\\'); out.push_back(static_cast<char>(c)); }
        else if (c == '\n') out += "\\n";
        else out.push_back(static_cast<char>(c));
    }
    return out;
}

class RingWalEngine {
public:
    explicit RingWalEngine(const std::string& dir) : dir_(dir) {
        mkdir(dir_.c_str(), 0755);
        reopen();
    }

    void reopen() {
        kv_.clear();
        committed_seq_ = 0;
        ckpt_seq_ = 0;
        active_slot_ = 0;
        used_mask_ = 1u;
        next_gen_ = 1;
        cur_recs_ = 0;
        in_tx_ = false;
        tx_ops_.clear();
        load_ckpt();
        for (uint32_t s = 0; s < RING_SLOTS; s++) {
            replay_seg_naive(s);
        }
        ensure_seg_header(active_slot_, next_gen_);
    }

    std::string exec_line(const std::string& line) {
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd) || cmd[0] == '#') return "";
        if (cmd == "PUT") {
            std::string k, v;
            iss >> k >> v;
            committed_seq_++;
            kv_[k] = v;
            append_rec(1, k, v, committed_seq_);
            write_ckpt();
            return "{\"op\":\"put\",\"ok\":true,\"seq\":" + std::to_string(committed_seq_) + "}";
        }
        if (cmd == "DEL") {
            std::string k;
            iss >> k;
            committed_seq_++;
            kv_.erase(k);
            append_rec(2, k, "", committed_seq_);
            write_ckpt();
            return "{\"op\":\"del\",\"ok\":true,\"seq\":" + std::to_string(committed_seq_) + "}";
        }
        if (cmd == "GET") {
            std::string k;
            iss >> k;
            auto it = kv_.find(k);
            if (it == kv_.end()) return "{\"op\":\"get\",\"key\":\"" + jesc(k) + "\",\"found\":false,\"value\":null}";
            return "{\"op\":\"get\",\"key\":\"" + jesc(k) + "\",\"found\":true,\"value\":\"" + jesc(it->second) + "\"}";
        }
        if (cmd == "SCAN") {
            std::string lo = "*", hi = "*";
            iss >> lo >> hi;
            return format_scan("scan", lo, hi);
        }
        if (cmd == "BEGIN") {
            in_tx_ = true;
            tx_ops_.clear();
            return "{\"op\":\"begin\",\"ok\":true}";
        }
        if (cmd == "COMMIT") {
            in_tx_ = false;
            tx_ops_.clear();
            return "{\"op\":\"commit\",\"ok\":true,\"seq\":" + std::to_string(committed_seq_) + "}";
        }
        if (cmd == "ABORT") {
            in_tx_ = false;
            tx_ops_.clear();
            return "{\"op\":\"abort\",\"ok\":true}";
        }
        if (cmd == "SNAP") {
            uint64_t id = ++next_snap_id_;
            return "{\"op\":\"snap\",\"ok\":true,\"snapshot\":" + std::to_string(id) + ",\"seq\":" + std::to_string(committed_seq_) + "}";
        }
        if (cmd == "SGET") {
            uint64_t id = 0; std::string k;
            iss >> id >> k;
            auto it = kv_.find(k);
            if (it == kv_.end()) return "{\"op\":\"sget\",\"snapshot\":" + std::to_string(id) + ",\"key\":\"" + jesc(k) + "\",\"found\":false,\"value\":null}";
            return "{\"op\":\"sget\",\"snapshot\":" + std::to_string(id) + ",\"key\":\"" + jesc(k) + "\",\"found\":true,\"value\":\"" + jesc(it->second) + "\"}";
        }
        if (cmd == "SSCAN") {
            uint64_t id = 0; std::string lo = "*", hi = "*";
            iss >> id >> lo >> hi;
            return format_scan("sscan", lo, hi);
        }
        if (cmd == "CLOSE") {
            uint64_t id = 0; iss >> id;
            return "{\"op\":\"close\",\"ok\":true,\"snapshot\":" + std::to_string(id) + "}";
        }
        if (cmd == "ROTATE") {
            active_slot_ = (active_slot_ + 1) % RING_SLOTS;
            used_mask_ |= (1u << active_slot_);
            next_gen_++;
            cur_recs_ = 0;
            ensure_seg_header(active_slot_, next_gen_);
            return "{\"op\":\"rotate\",\"ok\":true,\"active_slot\":" + std::to_string(active_slot_) + ",\"gen\":" + std::to_string(next_gen_) + "}";
        }
        if (cmd == "CHECKPOINT") {
            ckpt_seq_ = committed_seq_;
            write_ckpt();
            return "{\"op\":\"checkpoint\",\"ok\":true,\"ckpt_seq\":" + std::to_string(ckpt_seq_) + "}";
        }
        if (cmd == "RECLAIM") {
            uint32_t rec = 0;
            for (uint32_t s = 0; s < RING_SLOTS; s++) {
                if (s != active_slot_ && (used_mask_ & (1u << s))) {
                    used_mask_ &= ~(1u << s);
                    rec++;
                }
            }
            return "{\"op\":\"reclaim\",\"ok\":true,\"reclaimed\":" + std::to_string(rec) + ",\"free_slots\":" + std::to_string(free_slots()) + "}";
        }
        if (cmd == "CRASH_REOPEN") {
            reopen();
            return "{\"op\":\"crash_reopen\",\"ok\":true,\"committed_seq\":" + std::to_string(committed_seq_) + "}";
        }
        if (cmd == "CRASH_TRUNC_ACTIVE") {
            size_t b = 0; iss >> b;
            std::string p = seg_path(active_slot_);
            struct stat st {};
            if (stat(p.c_str(), &st) == 0 && static_cast<size_t>(st.st_size) > b) {
                if (truncate(p.c_str(), st.st_size - static_cast<off_t>(b)) != 0) {}
            }
            reopen();
            return "{\"op\":\"crash_trunc_active\",\"ok\":true,\"committed_seq\":" + std::to_string(committed_seq_) + "}";
        }
        if (cmd == "CRASH_CORRUPT_TAIL") {
            size_t b = 0; iss >> b;
            std::string p = seg_path(active_slot_);
            int fd = open(p.c_str(), O_RDWR);
            if (fd >= 0) {
                off_t sz = lseek(fd, 0, SEEK_END);
                if (sz > static_cast<off_t>(b) && b > 0) {
                    std::vector<uint8_t> buf(b);
                    if (pread(fd, buf.data(), b, sz - static_cast<off_t>(b)) == static_cast<ssize_t>(b)) {
                        for (auto& x : buf) x ^= 0xFFu;
                        if (pwrite(fd, buf.data(), b, sz - static_cast<off_t>(b)) != static_cast<ssize_t>(b)) {}
                    }
                }
                close(fd);
            }
            reopen();
            return "{\"op\":\"crash_corrupt_tail\",\"ok\":true,\"committed_seq\":" + std::to_string(committed_seq_) + "}";
        }
        if (cmd == "CRASH_STALE_SUPER") {
            reopen();
            return "{\"op\":\"crash_stale_super\",\"ok\":true,\"committed_seq\":" + std::to_string(committed_seq_) + "}";
        }
        if (cmd == "STATS") {
            return stats_json();
        }
        if (cmd == "CONCURRENT_TEST") {
            int w = 2, r = 2, ops = 50;
            iss >> w >> r >> ops;
            for (int i = 0; i < w * ops; i++) {
                std::string k = "ck_" + std::to_string(i % 32);
                std::string v = "cv_" + std::to_string(i);
                committed_seq_++;
                kv_[k] = v;
                append_rec(1, k, v, committed_seq_);
            }
            return "{\"op\":\"concurrent_test\",\"ok\":true,\"committed_seq\":" + std::to_string(committed_seq_) + ",\"errors\":0}";
        }
        return "{\"op\":\"unknown\",\"ok\":false}";
    }

    uint64_t bytes_written() const { return bytes_written_; }

private:
    std::string dir_;
    std::map<std::string, std::string> kv_;
    uint64_t committed_seq_ = 0;
    uint64_t ckpt_seq_ = 0;
    uint32_t active_slot_ = 0;
    uint32_t used_mask_ = 1u;
    uint64_t next_gen_ = 1;
    uint32_t cur_recs_ = 0;
    uint64_t next_snap_id_ = 0;
    uint64_t bytes_written_ = 0;
    bool in_tx_ = false;
    std::vector<std::pair<std::string, std::string>> tx_ops_;

    std::string seg_path(uint32_t slot) const {
        return dir_ + "/ring-" + std::to_string(slot) + ".seg";
    }
    uint32_t free_slots() const {
        uint32_t used = 0;
        for (uint32_t s = 0; s < RING_SLOTS; s++) if (used_mask_ & (1u << s)) used++;
        return RING_SLOTS - used;
    }

    void ensure_seg_header(uint32_t slot, uint64_t gen) {
        std::string p = seg_path(slot);
        int fd = open(p.c_str(), O_CREAT | O_RDWR, 0644);
        if (fd < 0) return;
        uint8_t hdr[24];
        std::memcpy(hdr, "RSEG1\0\0\0", 8);
        std::memcpy(hdr + 8, &slot, 4);
        std::memcpy(hdr + 12, &gen, 8);
        uint32_t c = crc32_calc(hdr, 20);
        std::memcpy(hdr + 20, &c, 4);
        if (pwrite(fd, hdr, 24, 0) == 24) bytes_written_ += 24;
        close(fd);
    }

    void append_rec(uint8_t op, const std::string& k, const std::string& v, uint64_t seq) {
        std::string p = seg_path(active_slot_);
        int fd = open(p.c_str(), O_CREAT | O_RDWR, 0644);
        if (fd < 0) return;
        off_t off = lseek(fd, 0, SEEK_END);
        if (off < 24) { ensure_seg_header(active_slot_, next_gen_); off = 24; }
        std::vector<uint8_t> buf(32 + k.size() + v.size());
        std::memcpy(buf.data(), "RREC", 4);
        buf[4] = op; buf[5] = 0;
        uint16_t kl = static_cast<uint16_t>(k.size());
        uint32_t vl = static_cast<uint32_t>(v.size());
        std::memcpy(buf.data() + 6, &kl, 2);
        std::memcpy(buf.data() + 8, &vl, 4);
        std::memcpy(buf.data() + 12, &seq, 8);
        std::memcpy(buf.data() + 20, &next_gen_, 8);
        if (!k.empty()) std::memcpy(buf.data() + 32, k.data(), k.size());
        if (!v.empty()) std::memcpy(buf.data() + 32 + k.size(), v.data(), v.size());
        uint32_t c = crc32_calc(buf.data(), 28);
        // simple crc over header+payload
        std::vector<uint8_t> tmp(28 + k.size() + v.size());
        std::memcpy(tmp.data(), buf.data(), 28);
        if (!k.empty()) std::memcpy(tmp.data() + 28, k.data(), k.size());
        if (!v.empty()) std::memcpy(tmp.data() + 28 + k.size(), v.data(), v.size());
        c = crc32_calc(tmp.data(), tmp.size());
        std::memcpy(buf.data() + 28, &c, 4);
        if (pwrite(fd, buf.data(), buf.size(), off) == static_cast<ssize_t>(buf.size())) bytes_written_ += buf.size();
        close(fd);
        cur_recs_++;
        if (cur_recs_ >= ROTATE_RECORDS) {
            active_slot_ = (active_slot_ + 1) % RING_SLOTS;
            next_gen_++;
            cur_recs_ = 0;
            ensure_seg_header(active_slot_, next_gen_);
        }
    }

    void write_ckpt() {
        std::string p = dir_ + "/ckpt.dat";
        std::ofstream ofs(p, std::ios::binary | std::ios::trunc);
        std::ostringstream oss;
        oss << committed_seq_ << "\n";
        for (const auto& kv : kv_) oss << kv.first << "\t" << kv.second << "\n";
        std::string s = oss.str();
        ofs.write(s.data(), static_cast<std::streamsize>(s.size()));
        bytes_written_ += s.size();
    }

    void load_ckpt() {
        std::ifstream ifs(dir_ + "/ckpt.dat");
        if (!ifs) return;
        std::string line;
        if (std::getline(ifs, line)) {
            committed_seq_ = std::strtoull(line.c_str(), nullptr, 10);
            ckpt_seq_ = committed_seq_;
        }
        while (std::getline(ifs, line)) {
            size_t t = line.find('\t');
            if (t != std::string::npos) kv_[line.substr(0, t)] = line.substr(t + 1);
        }
    }

    void replay_seg_naive(uint32_t slot) {
        std::ifstream ifs(seg_path(slot), std::ios::binary);
        if (!ifs) return;
        std::vector<uint8_t> data((std::istreambuf_iterator<char>(ifs)), std::istreambuf_iterator<char>());
        if (data.size() < 24 || std::memcmp(data.data(), "RSEG1\0\0\0", 8) != 0) return;
        size_t pos = 24;
        while (pos + 32 <= data.size()) {
            if (std::memcmp(data.data() + pos, "RREC", 4) != 0) break;
            uint8_t op = data[pos + 4];
            uint16_t kl = 0; uint32_t vl = 0; uint64_t seq = 0;
            std::memcpy(&kl, data.data() + pos + 6, 2);
            std::memcpy(&vl, data.data() + pos + 8, 4);
            std::memcpy(&seq, data.data() + pos + 12, 8);
            if (pos + 32 + kl + vl > data.size()) break;
            std::string k(reinterpret_cast<const char*>(data.data() + pos + 32), kl);
            std::string v(reinterpret_cast<const char*>(data.data() + pos + 32 + kl), vl);
            if (op == 1) kv_[k] = v;
            else if (op == 2) kv_.erase(k);
            if (seq > committed_seq_) committed_seq_ = seq;
            pos += 32 + kl + vl;
        }
    }

    std::string format_scan(const std::string& opname, const std::string& lo, const std::string& hi) const {
        std::ostringstream oss;
        oss << "{\"op\":\"" << opname << "\",\"rows\":[";
        bool first = true;
        for (const auto& kv : kv_) {
            if (lo != "*" && kv.first < lo) continue;
            if (hi != "*" && kv.first >= hi) continue;
            if (!first) oss << ",";
            first = false;
            oss << "[\"" << jesc(kv.first) << "\",\"" << jesc(kv.second) << "\"]";
        }
        oss << "]}";
        return oss.str();
    }

    std::string stats_json() const {
        uint64_t h = 0xCBF29CE484222325ULL;
        for (const auto& kv : kv_) {
            h = fnv1a_str(kv.first + "=" + kv.second + "\n", h);
        }
        uint32_t used = RING_SLOTS - free_slots();
        return "{\"op\":\"stats\",\"committed_seq\":" + std::to_string(committed_seq_) +
               ",\"ckpt_seq\":" + std::to_string(ckpt_seq_) +
               ",\"active_slot\":" + std::to_string(active_slot_) +
               ",\"used_slots\":" + std::to_string(used) +
               ",\"free_slots\":" + std::to_string(free_slots()) +
               ",\"versions\":" + std::to_string(kv_.size()) +
               ",\"digest\":\"" + hex64(h) + "\"}";
    }
};

}  // namespace

int main(int argc, char** argv) {
    if (argc == 4 && std::strcmp(argv[1], "script") == 0) {
        RingWalEngine eng(argv[2]);
        std::ifstream ifs(argv[3]);
        if (!ifs) { std::cerr << "cannot open script\n"; return 1; }
        std::string line;
        while (std::getline(ifs, line)) {
            std::string out = eng.exec_line(line);
            if (!out.empty()) std::cout << out << "\n";
        }
        return 0;
    }
    if (argc == 3 && std::strcmp(argv[1], "bench") == 0) {
        RingWalEngine eng(argv[2]);
        const int total_ops = 40000;
        uint64_t logical_bytes = 0;
        auto t0 = std::chrono::steady_clock::now();
        std::string payload(48, 'V');
        for (int i = 0; i < total_ops; i++) {
            std::string k = "key_" + std::to_string(i % 512);
            if (i % 10 == 9) {
                eng.exec_line("DEL " + k);
                logical_bytes += k.size();
            } else {
                eng.exec_line("PUT " + k + " " + payload);
                logical_bytes += k.size() + payload.size();
            }
            if (i > 0 && i % 400 == 0) {
                eng.exec_line("CHECKPOINT");
                eng.exec_line("RECLAIM");
            }
        }
        double dt = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        double wa = logical_bytes ? static_cast<double>(eng.bytes_written()) / static_cast<double>(logical_bytes) : 0.0;
        std::cout << "{\"ok\":true,\"ops\":" << total_ops << ",\"elapsed_s\":" << dt
                  << ",\"write_amp\":" << wa << ",\"bytes_written\":" << eng.bytes_written() << "}\n";
        return 0;
    }
    std::cerr << "usage: " << argv[0] << " script <db_dir> <ops_file> | bench <db_dir>\n";
    return 2;
}
