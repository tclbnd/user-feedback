#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <queue>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

constexpr double W0 = 1024.0;
constexpr int64_t INF_TIME = (1LL << 60);

enum class OpKind { Run, Sleep, Lock, Unlock };
struct Op { OpKind kind; int64_t arg; };
struct Group { int gid = 0; int64_t quota_us = 0; int64_t period_us = 0; int64_t used_in_window = 0; int64_t window_idx = 0; };
enum class TaskState { Pending, Ready, Running, Sleeping, BlockedLock, Done };

struct Task {
    int idx = 0, tid = 0, gid = 0;
    double base_weight = 1024.0;
    int64_t slice_us = 1000, arrive_us = 0;
    std::vector<Op> ops;
    size_t pc = 0;
    int64_t rem_run_us = 0, slice_rem_us = 0;
    TaskState state = TaskState::Pending;
    double v = 0.0;
    int64_t wake_at_us = INF_TIME;
    int64_t run_us = 0, finish_us = -1, ready_since_us = -1, first_resp_us = -1, max_wakeup_lat_us = 0;
    std::vector<int64_t> wakeup_lats;
};

struct LockObj { int owner = -1; std::vector<int> waiters; };
struct Scenario { int n_cpus = 1; int64_t sim_until = INF_TIME; std::map<int, Group> groups; std::vector<Task> tasks; };

void parse_op_token(const std::string& tok, std::vector<Op>& out) {
    if (tok.rfind("REPEAT:", 0) == 0) {
        auto p1 = tok.find(':', 7);
        int cnt = std::stoi(tok.substr(7, p1 - 7));
        std::string body = tok.substr(p1 + 1);
        std::vector<Op> sub;
        size_t pos = 0;
        while (pos < body.size()) {
            auto plus = body.find('+', pos);
            std::string part = (plus == std::string::npos) ? body.substr(pos) : body.substr(pos, plus - pos);
            parse_op_token(part, sub);
            if (plus == std::string::npos) break;
            pos = plus + 1;
        }
        for (int i = 0; i < cnt; ++i) out.insert(out.end(), sub.begin(), sub.end());
        return;
    }
    auto c = tok.find(':');
    std::string k = tok.substr(0, c);
    int64_t v = std::stoll(tok.substr(c + 1));
    if (k == "RUN") out.push_back({OpKind::Run, v});
    else if (k == "SLEEP") out.push_back({OpKind::Sleep, v});
    else if (k == "LOCK") out.push_back({OpKind::Lock, v});
    else if (k == "UNLOCK") out.push_back({OpKind::Unlock, v});
}

bool load_scenario(const std::string& path, Scenario& sc) {
    std::ifstream in(path);
    if (!in) return false;
    sc.groups[0] = Group{0, 0, 0, 0, 0};
    std::string line;
    while (std::getline(in, line)) {
        auto h = line.find('#');
        if (h != std::string::npos) line.resize(h);
        std::istringstream iss(line);
        std::string cmd;
        if (!(iss >> cmd)) continue;
        if (cmd == "CPUS") iss >> sc.n_cpus;
        else if (cmd == "SIM_UNTIL") iss >> sc.sim_until;
        else if (cmd == "GROUP") { Group g; iss >> g.gid >> g.quota_us >> g.period_us; sc.groups[g.gid] = g; }
        else if (cmd == "TASK") {
            Task t; std::string seq;
            iss >> t.tid >> t.gid >> t.base_weight >> t.slice_us >> t.arrive_us >> seq;
            size_t pos = 0;
            while (pos < seq.size()) {
                auto comma = seq.find(',', pos);
                std::string tok = (comma == std::string::npos) ? seq.substr(pos) : seq.substr(pos, comma - pos);
                if (!tok.empty()) parse_op_token(tok, t.ops);
                if (comma == std::string::npos) break;
                pos = comma + 1;
            }
            t.idx = static_cast<int>(sc.tasks.size());
            t.slice_rem_us = t.slice_us;
            sc.tasks.push_back(std::move(t));
        }
    }
    return sc.n_cpus >= 1;
}

int64_t p95_of(std::vector<int64_t> v) {
    if (v.empty()) return 0;
    std::sort(v.begin(), v.end());
    size_t idx = (v.size() * 95 + 99) / 100;
    if (idx > 0) --idx;
    return v[std::min(idx, v.size() - 1)];
}

void run_naive(Scenario& sc, bool is_bench) {
    auto t0 = std::chrono::steady_clock::now();
    int64_t now = 0, ctx = 0, qviol = 0;
    std::vector<int> running;
    std::unordered_map<int, LockObj> locks;
    using Ev = std::pair<int64_t, int>;
    std::priority_queue<Ev, std::vector<Ev>, std::greater<Ev>> evq;
    for (auto& t : sc.tasks) evq.push({t.arrive_us, t.idx});

    auto advance_ops = [&](int idx) {
        Task& t = sc.tasks[idx];
        while (true) {
            if (t.rem_run_us > 0) { t.state = TaskState::Ready; t.ready_since_us = now; return; }
            if (t.pc >= t.ops.size()) { t.state = TaskState::Done; t.finish_us = now; return; }
            Op op = t.ops[t.pc++];
            if (op.kind == OpKind::Run) { t.rem_run_us = op.arg; t.state = TaskState::Ready; t.ready_since_us = now; return; }
            if (op.kind == OpKind::Sleep) { t.state = TaskState::Sleeping; t.wake_at_us = now + op.arg; evq.push({t.wake_at_us, idx}); return; }
            if (op.kind == OpKind::Lock) {
                LockObj& lk = locks[static_cast<int>(op.arg)];
                if (lk.owner < 0) { lk.owner = idx; continue; }
                lk.waiters.push_back(idx); t.state = TaskState::BlockedLock; return;
            }
            if (op.kind == OpKind::Unlock) {
                LockObj& lk = locks[static_cast<int>(op.arg)];
                if (lk.owner == idx) {
                    if (lk.waiters.empty()) lk.owner = -1;
                    else {
                        int nxt = lk.waiters.front(); lk.waiters.erase(lk.waiters.begin());
                        lk.owner = nxt;
                        sc.tasks[nxt].state = TaskState::Ready;
                        sc.tasks[nxt].ready_since_us = now;
                    }
                }
            }
        }
    };

    while (now < sc.sim_until) {
        while (!evq.empty() && evq.top().first <= now) {
            int id = evq.top().second; evq.pop();
            Task& t = sc.tasks[id];
            if (t.state == TaskState::Pending || t.state == TaskState::Sleeping) advance_ops(id);
        }
        // 只按最小 v 选任务，不看 slice 截止时间，不限流，不做睡眠钳位
        std::vector<int> cands;
        for (const auto& t : sc.tasks) if (t.state == TaskState::Ready || t.state == TaskState::Running) cands.push_back(t.idx);
        int k = std::min(sc.n_cpus, static_cast<int>(cands.size()));
        std::partial_sort(cands.begin(), cands.begin() + k, cands.end(), [&](int a, int b) {
            if (std::fabs(sc.tasks[a].v - sc.tasks[b].v) > 1e-9) return sc.tasks[a].v < sc.tasks[b].v;
            return sc.tasks[a].tid < sc.tasks[b].tid;
        });
        std::vector<int> next_run(cands.begin(), cands.begin() + k);
        for (int id : running) if (std::find(next_run.begin(), next_run.end(), id) == next_run.end() && sc.tasks[id].state == TaskState::Running) {
            sc.tasks[id].state = TaskState::Ready; sc.tasks[id].ready_since_us = now; ++ctx;
        }
        for (int id : next_run) if (sc.tasks[id].state != TaskState::Running) {
            Task& t = sc.tasks[id];
            int64_t lat = (t.ready_since_us >= 0) ? (now - t.ready_since_us) : 0;
            if (t.first_resp_us < 0) t.first_resp_us = lat;
            t.max_wakeup_lat_us = std::max(t.max_wakeup_lat_us, lat);
            t.wakeup_lats.push_back(lat);
            t.state = TaskState::Running; ++ctx;
        }
        running.swap(next_run);
        int64_t next_t = sc.sim_until;
        if (!evq.empty()) next_t = std::min(next_t, evq.top().first);
        if (running.empty()) { if (evq.empty() || next_t >= sc.sim_until) break; now = next_t; continue; }
        for (int id : running) {
            next_t = std::min(next_t, now + sc.tasks[id].rem_run_us);
            next_t = std::min(next_t, now + std::max<int64_t>(1, sc.tasks[id].slice_rem_us));
        }
        int64_t dt = std::max<int64_t>(1, next_t - now);
        now += dt;
        std::vector<int> done_step;
        for (int id : running) {
            Task& t = sc.tasks[id];
            t.v += static_cast<double>(dt) * W0 / t.base_weight;
            t.run_us += dt; t.rem_run_us -= dt; t.slice_rem_us -= dt;
            if (sc.groups.count(t.gid) && sc.groups[t.gid].quota_us > 0 && sc.groups[t.gid].period_us > 0) {
                Group& g = sc.groups[t.gid];
                int64_t widx = (now - 1) / g.period_us;
                if (widx != g.window_idx) { g.window_idx = widx; g.used_in_window = 0; }
                g.used_in_window += dt;
                if (g.used_in_window > g.quota_us) qviol += dt;
            }
            if (t.rem_run_us <= 0) done_step.push_back(id);
            else if (t.slice_rem_us <= 0) t.slice_rem_us = t.slice_us;
        }
        for (int id : done_step) {
            running.erase(std::remove(running.begin(), running.end(), id), running.end());
            sc.tasks[id].state = TaskState::Ready;
            advance_ops(id);
        }
    }
    int comp = 0;
    for (const auto& t : sc.tasks) if (t.state == TaskState::Done) ++comp;
    if (is_bench) {
        double sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        std::cout << "{\"ok\":false,\"seconds\":" << sec << ",\"total_tasks\":" << sc.tasks.size()
                  << ",\"completed\":" << comp << ",\"context_switches\":" << ctx
                  << ",\"quota_violations\":" << qviol << ",\"max_lag_sum_err\":1.0,\"interactive_p95_us\":99999,\"digest\":\"0000000000000000\"}\n";
        return;
    }
    std::cout << "{\"ok\":true,\"now_us\":" << now << ",\"completed\":" << comp << ",\"total_tasks\":" << sc.tasks.size()
              << ",\"context_switches\":" << ctx << ",\"quota_violations\":" << qviol << ",\"max_lag_sum_err\":0.0,\"digest\":\"0000000000000000\",\"tasks\":[";
    for (size_t i = 0; i < sc.tasks.size(); ++i) {
        const auto& t = sc.tasks[i];
        if (i) std::cout << ",";
        std::cout << "{\"tid\":" << t.tid << ",\"gid\":" << t.gid << ",\"run_us\":" << t.run_us
                  << ",\"finish_us\":" << t.finish_us << ",\"first_resp_us\":" << t.first_resp_us
                  << ",\"max_wakeup_lat_us\":" << t.max_wakeup_lat_us
                  << ",\"p95_wakeup_lat_us\":" << p95_of(t.wakeup_lats) << "}";
    }
    std::cout << "]}\n";
}

Scenario make_bench_scenario() {
    Scenario sc;
    sc.n_cpus = 4;
    sc.sim_until = 600000;
    sc.groups[0] = Group{0, 0, 0};
    sc.groups[1] = Group{1, 15000, 50000};
    sc.groups[2] = Group{2, 20000, 50000};
    int tid = 1;
    for (int i = 0; i < 60; ++i) {
        Task t; t.idx = static_cast<int>(sc.tasks.size()); t.tid = tid++;
        t.gid = (i % 5 == 0) ? 1 : 0; t.weight = 1024; t.slice_us = 20000;
        t.arrive_us = (i % 10) * 500;
        for (int r = 0; r < 12; ++r) { t.ops.push_back({OpKind::Run, 4000}); t.ops.push_back({OpKind::Sleep, 1000}); }
        sc.tasks.push_back(std::move(t));
    }
    for (int i = 0; i < 32; ++i) {
        Task t; t.idx = static_cast<int>(sc.tasks.size()); t.tid = tid++;
        t.gid = 0; t.weight = 2048; t.slice_us = 300; t.arrive_us = 2000 + i * 375;
        for (int r = 0; r < 45; ++r) { t.ops.push_back({OpKind::Run, 150}); t.ops.push_back({OpKind::Sleep, 12000}); }
        sc.tasks.push_back(std::move(t));
    }
    for (int i = 0; i < 40; ++i) {
        Task t; t.idx = static_cast<int>(sc.tasks.size()); t.tid = tid++;
        t.gid = (i % 2 == 0) ? 2 : 0; t.weight = 1024; t.slice_us = 4000; t.arrive_us = 1000 + i * 250;
        for (int r = 0; r < 40; ++r) { t.ops.push_back({OpKind::Run, 300}); t.ops.push_back({OpKind::Sleep, 4000}); }
        sc.tasks.push_back(std::move(t));
    }
    for (int i = 0; i < 60; ++i) {
        Task t; t.idx = static_cast<int>(sc.tasks.size()); t.tid = tid++;
        t.gid = 0; t.weight = (i % 2 == 0) ? 512 : 1536; t.slice_us = (i % 2 == 0) ? 12000 : 4000;
        t.arrive_us = 500 + (i % 15) * 300;
        int lid = i % 10;
        for (int r = 0; r < 25; ++r) {
            t.ops.push_back({OpKind::Lock, lid}); t.ops.push_back({OpKind::Run, 200});
            t.ops.push_back({OpKind::Unlock, lid}); t.ops.push_back({OpKind::Sleep, 3500});
        }
        sc.tasks.push_back(std::move(t));
    }
    return sc;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    std::string mode = argv[1];
    if (mode == "run" && argc >= 3) {
        Scenario sc;
        if (!load_scenario(argv[2], sc)) return 1;
        run_naive(sc, false);
        return 0;
    } else if (mode == "bench") {
        Scenario sc = make_bench_scenario();
        run_naive(sc, true);
        return 1;
    }
    return 2;
}
