// pagedkv: 分页 KV 缓存连续批处理推理调度仿真器（C++17，无第三方依赖）
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace {

constexpr int DIM = 8;
constexpr uint64_t FNV_OFF = 1469598103934665603ull;
constexpr uint64_t FNV_PRIME = 1099511628211ull;
constexpr uint64_t HOT_TOKEN = 60000ull;

uint64_t mix64(uint64_t x) {
  x += 0x9E3779B97F4A7C15ull;
  x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ull;
  x = (x ^ (x >> 27)) * 0x94D049BB133111EBull;
  return x ^ (x >> 31);
}

double unit(uint64_t a, uint64_t b, uint64_t c) {
  uint64_t h = mix64(a * 2654435761ull + b);
  h = mix64(h ^ (c * 0x9E3779B97F4A7C15ull + 0x165667B19E3779F9ull));
  return static_cast<double>(h >> 11) / 9007199254740992.0;
}

double amplitude(uint64_t tok) { return tok >= HOT_TOKEN ? 20.0 : 2.5; }

// 单 token 的确定性投影：K/Q 带同一幅度基线，V 为零均值特征。
void project(uint64_t tok, uint64_t pos, double *k, double *v, double *q) {
  const double a = amplitude(tok);
  for (int i = 0; i < DIM; ++i) {
    k[i] = a + 0.1 * (2.0 * unit(tok, pos, static_cast<uint64_t>(i) + 1) - 1.0);
    v[i] = 2.0 * unit(tok, pos, static_cast<uint64_t>(i) + 65) - 1.0;
    q[i] = a + 0.1 * (2.0 * unit(tok, pos, static_cast<uint64_t>(i) + 129) - 1.0);
  }
}

uint64_t fold_token(uint64_t h, uint64_t tok) {
  for (int b = 0; b < 8; ++b) {
    h = (h ^ ((tok >> (8 * b)) & 0xFFull)) * FNV_PRIME;
  }
  return h;
}

std::string hex16(uint64_t v) {
  char buf[24];
  std::snprintf(buf, sizeof buf, "%016llx", static_cast<unsigned long long>(v));
  return std::string(buf);
}

std::string num(double v) {
  if (!std::isfinite(v)) v = 1e300;
  char buf[40];
  std::snprintf(buf, sizeof buf, "%.17g", v);
  return std::string(buf);
}

enum State { WAITING, RUNNING, SWAPPED, DONE, ABORTED, OOMED };
enum Stage { PREFILL, DECODE };

const char *state_name(int s) {
  static const char *names[] = {"WAITING", "RUNNING", "SWAPPED", "DONE", "ABORTED", "OOM"};
  return names[s];
}

bool settled(int s) { return s == DONE || s == ABORTED || s == OOMED; }

struct Block {
  int refs = 0;
  int filled = 0;
  bool cached = false;
  uint64_t chain = 0;
  uint64_t stamp = 0;
  std::vector<uint64_t> tok;
  std::vector<double> kv;  // 每槽位 [K(DIM) V(DIM)]
};

struct Req {
  int id = 0;
  int priority = 0;
  int max_new = 0;
  size_t prompt_len = 0;
  size_t pos = 0;
  int gen = 0;
  int state = WAITING;
  int stage = PREFILL;
  uint64_t run_seq = 0;
  size_t chunk_base = 0;
  int preempted = 0;
  int prefix_blocks = 0;
  int cow = 0;
  int swapped_in = 0;
  double max_err = 0.0;
  uint64_t digest = FNV_OFF;
  std::vector<uint64_t> seq;
  std::vector<uint64_t> out_tok;
  std::vector<int> table;
  std::vector<double> ref_kv;   // 非分页线性参考缓存，用于逐步对齐校验
  std::vector<uint64_t> swap_tok;
  std::vector<double> swap_kv;  // 主机侧换出缓冲
};

struct Engine {
  int cap = 8;
  int total = 64;
  uint64_t clk = 0;
  uint64_t runclk = 0;
  std::vector<Block> blk;
  std::vector<int> freelist;
  std::map<uint64_t, int> lru;              // 空闲可淘汰的前缀块：stamp -> block
  std::unordered_map<uint64_t, int> cache;  // 链式哈希 -> 完整前缀块
  std::deque<Req> reqs;
  std::unordered_map<int, size_t> index;
  std::vector<size_t> order;
  long long total_tokens = 0;
  long long prefix_hits = 0;
  long long preemptions = 0;
  long long swap_ins = 0;
  long long cow_copies = 0;
  double max_err = 0.0;
  int step_index = 0;
  std::vector<double> oscratch;

  void init(int blocks, int block_size) {
    cap = block_size;
    total = blocks;
    blk.assign(static_cast<size_t>(blocks), Block());
    for (auto &b : blk) {
      b.tok.assign(static_cast<size_t>(cap), 0);
      b.kv.assign(static_cast<size_t>(cap) * 2 * DIM, 0.0);
    }
    freelist.clear();
    for (int i = blocks - 1; i >= 0; --i) freelist.push_back(i);
    lru.clear();
    cache.clear();
    reqs.clear();
    index.clear();
    order.clear();
    clk = runclk = 0;
    total_tokens = prefix_hits = preemptions = swap_ins = cow_copies = 0;
    max_err = 0.0;
    step_index = 0;
  }

  int avail() const { return static_cast<int>(freelist.size() + lru.size()); }

  int blocks_for(size_t tokens) const {
    return static_cast<int>((tokens + static_cast<size_t>(cap) - 1) / static_cast<size_t>(cap));
  }

  int alloc() {
    int id = -1;
    if (!freelist.empty()) {
      id = freelist.back();
      freelist.pop_back();
    } else {
      return -1;
    }
    Block &b = blk[id];
    b.refs = 1;
    b.filled = 0;
    b.cached = false;
    b.chain = 0;
    b.stamp = 0;
    return id;
  }

  void release(int id) {
    Block &b = blk[id];
    if (--b.refs > 0) return;
    b.refs = 0;
    if (b.cached) {
      b.stamp = ++clk;
      lru[b.stamp] = id;
    } else {
      b.filled = 0;
      freelist.push_back(id);
    }
  }

  void acquire(int id) {
    Block &b = blk[id];
    if (b.refs == 0) lru.erase(b.stamp);
    ++b.refs;
  }

  void register_full(int id) {
    Block &b = blk[id];
    if (b.cached || b.filled != cap) return;
    if (cache.find(b.chain) != cache.end()) return;
    cache[b.chain] = id;
    b.cached = true;
  }

  uint64_t chain_upto(const Req &r, size_t n) const {
    uint64_t h = FNV_OFF;
    for (size_t i = 0; i < n; ++i) h = fold_token(h, r.seq[i]);
    return h;
  }

  void release_req(Req &r) {
    for (int id : r.table) release(id);
    r.table.clear();
    r.swap_tok.clear();
    r.swap_kv.clear();
    r.swap_tok.shrink_to_fit();
    r.swap_kv.shrink_to_fit();
  }

  int alloc_pressured(Req &r) {
    (void)r;
    return alloc();
  }

  int writable_tail(Req &r) { return r.table.back(); }

  bool materialize(Req &r) {
    size_t idx = r.pos;
    uint64_t tok = r.seq[idx];
    size_t bi = idx / static_cast<size_t>(cap);
    size_t slot = idx % static_cast<size_t>(cap);
    int id;
    if (bi == r.table.size()) {
      id = alloc_pressured(r);
      if (id < 0) return false;
      r.table.push_back(id);
    } else {
      id = writable_tail(r);
      if (id < 0) return false;
    }
    double k[DIM], v[DIM], q[DIM];
    project(tok, idx, k, v, q);
    Block &b = blk[id];
    b.tok[slot] = tok;
    std::memcpy(&b.kv[slot * 2 * DIM], k, sizeof k);
    std::memcpy(&b.kv[slot * 2 * DIM + DIM], v, sizeof v);
    b.filled = static_cast<int>(slot) + 1;
    if (r.ref_kv.size() == idx * 2 * DIM) {
      r.ref_kv.insert(r.ref_kv.end(), k, k + DIM);
      r.ref_kv.insert(r.ref_kv.end(), v, v + DIM);
    }
    r.pos = idx + 1;
    if (b.filled == cap) {
      b.chain = chain_upto(r, r.pos);
      register_full(id);
    }
    return true;
  }

  // 分页归约：逐块累加本轮已物化的历史。
  void paged_attention(Req &r, size_t idx, double *out) {
    double k[DIM], v[DIM], q[DIM];
    project(r.seq[idx], idx, k, v, q);
    const double inv = 1.0 / std::sqrt(static_cast<double>(DIM));
    double l = 0.0, acc[DIM] = {0};
    size_t nb = idx / static_cast<size_t>(cap) + 1;
    for (size_t b = r.chunk_base; b < nb; ++b) {
      Block &bb = blk[r.table[b]];
      size_t start = b * static_cast<size_t>(cap);
      size_t end = std::min(idx + 1, start + static_cast<size_t>(cap));
      for (size_t j = start; j < end; ++j) {
        const double *kp = &bb.kv[(j - start) * 2 * DIM];
        double d = 0.0;
        for (int i = 0; i < DIM; ++i) d += q[i] * kp[i];
        double p = std::exp(d * inv);
        l += p;
        const double *vp = &bb.kv[(j - start) * 2 * DIM + DIM];
        for (int i = 0; i < DIM; ++i) acc[i] += p * vp[i];
      }
    }
    for (int i = 0; i < DIM; ++i) out[i] = acc[i] / l;
  }

  // 离线单条参考路径：线性缓存上的规范两趟归约。
  void linear_attention(Req &r, size_t idx, double *out) {
    double k[DIM], v[DIM], q[DIM];
    project(r.seq[idx], idx, k, v, q);
    const double inv = 1.0 / std::sqrt(static_cast<double>(DIM));
    if (oscratch.size() < idx + 1) oscratch.resize(idx + 1);
    double m = -INFINITY;
    for (size_t j = 0; j <= idx; ++j) {
      const double *kp = &r.ref_kv[j * 2 * DIM];
      double d = 0.0;
      for (int i = 0; i < DIM; ++i) d += q[i] * kp[i];
      oscratch[j] = d * inv;
      if (oscratch[j] > m) m = oscratch[j];
    }
    double l = 0.0, acc[DIM] = {0};
    for (size_t j = 0; j <= idx; ++j) {
      double p = std::exp(oscratch[j] - m);
      l += p;
      const double *vp = &r.ref_kv[j * 2 * DIM + DIM];
      for (int i = 0; i < DIM; ++i) acc[i] += p * vp[i];
    }
    for (int i = 0; i < DIM; ++i) out[i] = acc[i] / l;
  }

  uint64_t sample(const double *out) {
    double s = 0.0;
    for (int i = 0; i < DIM; ++i) s += out[i] * static_cast<double>(i + 1);
    if (!std::isfinite(s)) s = 0.0;
    int64_t code = std::llround(s * 256.0);
    return 1024ull + mix64(static_cast<uint64_t>(code)) % 3072ull;
  }

  void emit_token(Req &r, size_t idx) {
    double po[DIM], lo[DIM];
    paged_attention(r, idx, po);
    linear_attention(r, idx, lo);
    for (int i = 0; i < DIM; ++i) {
      double d = std::fabs(po[i] - lo[i]);
      if (!(d == d) || !std::isfinite(d)) d = 1e300;
      if (d > r.max_err) r.max_err = d;
    }
    if (r.max_err > max_err) max_err = r.max_err;
    uint64_t t = sample(po);
    r.seq.push_back(t);
    r.out_tok.push_back(t);
    r.digest = fold_token(r.digest, t);
    ++r.gen;
  }

  void finish(Req &r) {
    r.state = DONE;
    release_req(r);
  }

  void fail_oom(Req &r) {
    r.state = OOMED;
    release_req(r);
  }

  long long prefill(Req &r, long long budget) {
    long long used = 0;
    r.chunk_base = r.pos / static_cast<size_t>(cap);
    while (used < budget && r.pos < r.prompt_len) {
      size_t left = r.prompt_len - r.pos;
      if (r.pos % static_cast<size_t>(cap) == 0 && left >= static_cast<size_t>(cap)) {
        auto it = cache.find(chain_upto(r, r.pos + static_cast<size_t>(cap)));
        if (it != cache.end() && r.table.size() == r.pos / static_cast<size_t>(cap)) {
          acquire(it->second);
          r.table.push_back(it->second);
          size_t start = r.pos;
          r.pos += static_cast<size_t>(cap);
          if (r.ref_kv.size() == start * 2 * DIM) {
            for (size_t i = 0; i < static_cast<size_t>(cap); ++i) {
              double k[DIM], v[DIM], q[DIM];
              project(r.seq[start + i], start + i, k, v, q);
              r.ref_kv.insert(r.ref_kv.end(), k, k + DIM);
              r.ref_kv.insert(r.ref_kv.end(), v, v + DIM);
            }
          }
          used += cap;
          ++r.prefix_blocks;
          ++prefix_hits;
          continue;
        }
      }
      if (!materialize(r)) {
        fail_oom(r);
        return used;
      }
      ++used;
    }
    if (r.pos == r.prompt_len) {
      if (r.max_new <= 0) {
        finish(r);
      } else {
        emit_token(r, r.pos - 1);
        r.chunk_base = 0;
        r.stage = DECODE;
      }
    }
    return used;
  }

  long long decode(Req &r) {
    if (!materialize(r)) {
      fail_oom(r);
      return 0;
    }
    if (r.gen >= r.max_new) {
      finish(r);
      return 1;
    }
    emit_token(r, r.pos - 1);
    return 1;
  }

  long long step(long long budget) {
    long long used = 0;
    for (size_t i : order) {
      Req &r = reqs[i];
      if (r.state == WAITING && avail() >= 1) {
        r.state = RUNNING;
        r.stage = PREFILL;
        r.run_seq = ++runclk;
      }
    }
    for (size_t i : order) {
      if (used >= budget) break;
      Req &r = reqs[i];
      if (r.state == RUNNING && r.stage == DECODE) used += decode(r);
    }
    for (size_t i : order) {
      if (used >= budget) break;
      Req &r = reqs[i];
      if (r.state == RUNNING && r.stage == PREFILL) used += prefill(r, budget - used);
    }
    total_tokens += used;
    ++step_index;
    return used;
  }

  int pending() const {
    int n = 0;
    for (const Req &r : reqs) {
      if (!settled(r.state)) ++n;
    }
    return n;
  }

  // 返回执行的步数，stalled 记录无法推进的请求数。
  long long run_all(long long budget, int *stalled) {
    long long steps = 0;
    int idle = 0;
    while (pending() > 0 && steps < 500000) {
      long long used = step(budget);
      ++steps;
      if (used == 0) {
        if (++idle >= 2) break;
      } else {
        idle = 0;
      }
    }
    *stalled = pending();
    return steps;
  }

  int leaked() const {
    int n = 0;
    for (const Block &b : blk) {
      if (b.refs > 0) ++n;
    }
    return n;
  }

  int held_refs() const {
    int n = 0;
    for (const Block &b : blk) n += b.refs;
    return n;
  }

  int in_use() const {
    int n = 0;
    for (const Block &b : blk) {
      if (b.refs > 0) ++n;
    }
    return n;
  }

  void reorder() {
    order.clear();
    for (size_t i = 0; i < reqs.size(); ++i) order.push_back(i);
    std::sort(order.begin(), order.end(),
              [this](size_t a, size_t b) { return reqs[a].id < reqs[b].id; });
  }

  Req *find(int id) {
    auto it = index.find(id);
    if (it == index.end()) return nullptr;
    return &reqs[it->second];
  }

  Req *add(int id) {
    reqs.push_back(Req());
    index[id] = reqs.size() - 1;
    reqs.back().id = id;
    reorder();
    return &reqs.back();
  }
};

std::string token_list(const std::vector<uint64_t> &v) {
  std::string s = "[";
  for (size_t i = 0; i < v.size(); ++i) {
    if (i) s += ",";
    s += std::to_string(v[i]);
  }
  s += "]";
  return s;
}

std::string req_json(Engine &e, Req &r) {
  std::string s = "{\"req\":" + std::to_string(r.id);
  s += ",\"state\":\"" + std::string(state_name(r.state)) + "\"";
  s += ",\"priority\":" + std::to_string(r.priority);
  s += ",\"prompt_len\":" + std::to_string(r.prompt_len);
  s += ",\"pos\":" + std::to_string(r.pos);
  s += ",\"generated\":" + token_list(r.out_tok);
  s += ",\"out_digest\":\"" + hex16(r.digest) + "\"";
  s += ",\"max_abs_err\":" + num(r.max_err);
  s += ",\"preempted\":" + std::to_string(r.preempted);
  s += ",\"swap_ins\":" + std::to_string(r.swapped_in);
  s += ",\"prefix_blocks\":" + std::to_string(r.prefix_blocks);
  s += ",\"cow_copies\":" + std::to_string(r.cow);
  s += ",\"blocks\":" + std::to_string(r.table.size());
  s += ",\"needed_blocks\":" + std::to_string(e.blocks_for(r.prompt_len + static_cast<size_t>(r.max_new)));
  s += "}";
  return s;
}

void print_summary(Engine &e) {
  std::string s = "{\"op\":\"summary\",\"ok\":true,\"total_blocks\":" + std::to_string(e.total);
  s += ",\"block_size\":" + std::to_string(e.cap);
  s += ",\"dim\":" + std::to_string(DIM);
  s += ",\"steps\":" + std::to_string(e.step_index);
  s += ",\"total_tokens\":" + std::to_string(e.total_tokens);
  s += ",\"prefix_hits\":" + std::to_string(e.prefix_hits);
  s += ",\"preemptions\":" + std::to_string(e.preemptions);
  s += ",\"swap_ins\":" + std::to_string(e.swap_ins);
  s += ",\"cow_copies\":" + std::to_string(e.cow_copies);
  s += ",\"max_abs_err\":" + num(e.max_err);
  s += ",\"leaked_blocks\":" + std::to_string(e.leaked());
  s += ",\"free_blocks\":" + std::to_string(e.avail());
  s += ",\"requests\":[";
  for (size_t n = 0; n < e.order.size(); ++n) {
    if (n) s += ",";
    s += req_json(e, e.reqs[e.order[n]]);
  }
  s += "]}";
  std::printf("%s\n", s.c_str());
}

std::vector<std::string> split_words(const std::string &line) {
  std::vector<std::string> out;
  std::istringstream is(line);
  std::string w;
  while (is >> w) out.push_back(w);
  return out;
}

int run_script(const char *path) {
  std::ifstream in(path);
  if (!in) {
    std::fprintf(stderr, "cannot open scenario %s\n", path);
    return 2;
  }
  Engine e;
  e.init(64, 8);
  std::string line;
  while (std::getline(in, line)) {
    std::vector<std::string> w = split_words(line);
    if (w.empty() || w[0][0] == '#') continue;
    const std::string &op = w[0];
    if (op == "INIT") {
      if (w.size() < 4) return 2;
      int blocks = std::atoi(w[1].c_str());
      int bs = std::atoi(w[2].c_str());
      int dim = std::atoi(w[3].c_str());
      if (dim != DIM || blocks <= 0 || bs <= 0) {
        std::fprintf(stderr, "INIT requires dim %d and positive sizes\n", DIM);
        return 2;
      }
      e.init(blocks, bs);
    } else if (op == "SUBMIT") {
      if (w.size() < 5) return 2;
      int id = std::atoi(w[1].c_str());
      Req *r = e.add(id);
      r->priority = std::atoi(w[2].c_str());
      r->max_new = std::atoi(w[3].c_str());
      for (size_t i = 4; i < w.size(); ++i) r->seq.push_back(std::strtoull(w[i].c_str(), nullptr, 10));
      r->prompt_len = r->seq.size();
      int need = e.blocks_for(r->prompt_len + static_cast<size_t>(r->max_new));
      bool ok = need <= e.total && r->prompt_len > 0;
      if (!ok) r->state = OOMED;
      std::printf("{\"op\":\"submit\",\"req\":%d,\"ok\":%s,\"state\":\"%s\",\"needed_blocks\":%d}\n",
                  id, ok ? "true" : "false", state_name(r->state), need);
    } else if (op == "FORK") {
      if (w.size() < 5) return 2;
      int src = std::atoi(w[1].c_str());
      int nid = std::atoi(w[2].c_str());
      Req *s = e.find(src);
      bool ok = s != nullptr && s->state == RUNNING && s->pos > 0;
      if (!ok) {
        std::printf("{\"op\":\"fork\",\"src\":%d,\"req\":%d,\"ok\":false,\"shared_blocks\":0}\n", src, nid);
        continue;
      }
      std::vector<uint64_t> prefix(s->seq.begin(), s->seq.begin() + static_cast<long>(s->pos));
      std::vector<double> prefix_kv(s->ref_kv.begin(), s->ref_kv.begin() + static_cast<long>(s->pos * 2 * DIM));
      std::vector<int> table = s->table;
      int priority = std::atoi(w[3].c_str());
      int mn = std::atoi(w[4].c_str());
      std::vector<uint64_t> extra;
      for (size_t i = 5; i < w.size(); ++i) extra.push_back(std::strtoull(w[i].c_str(), nullptr, 10));
      Req *r = e.add(nid);
      r->priority = priority;
      r->max_new = mn;
      r->seq = prefix;
      for (uint64_t t : extra) r->seq.push_back(t);
      r->prompt_len = r->seq.size();
      r->pos = prefix.size();
      r->ref_kv = prefix_kv;
      r->table = table;
      for (int id : r->table) e.acquire(id);
      r->state = RUNNING;
      r->stage = PREFILL;
      r->run_seq = ++e.runclk;
      std::printf("{\"op\":\"fork\",\"src\":%d,\"req\":%d,\"ok\":true,\"shared_blocks\":%zu}\n", src, nid,
                  r->table.size());
    } else if (op == "STEP") {
      long long budget = w.size() > 1 ? std::atoll(w[1].c_str()) : 1;
      long long used = e.step(budget);
      int running = 0, waiting = 0, swapped = 0, done = 0;
      for (const Req &r : e.reqs) {
        if (r.state == RUNNING) ++running;
        else if (r.state == WAITING) ++waiting;
        else if (r.state == SWAPPED) ++swapped;
        else ++done;
      }
      std::printf("{\"op\":\"step\",\"index\":%d,\"tokens\":%lld,\"running\":%d,\"waiting\":%d,"
                  "\"swapped\":%d,\"settled\":%d,\"preemptions\":%lld,\"swap_ins\":%lld,\"free_blocks\":%d}\n",
                  e.step_index, used, running, waiting, swapped, done, e.preemptions, e.swap_ins, e.avail());
    } else if (op == "RUN_ALL") {
      long long budget = w.size() > 1 ? std::atoll(w[1].c_str()) : 1;
      int stalled = 0;
      long long steps = e.run_all(budget, &stalled);
      std::printf("{\"op\":\"run_all\",\"steps\":%lld,\"total_tokens\":%lld,\"stalled\":%d,"
                  "\"preemptions\":%lld,\"swap_ins\":%lld}\n",
                  steps, e.total_tokens, stalled, e.preemptions, e.swap_ins);
    } else if (op == "ABORT") {
      int id = std::atoi(w[1].c_str());
      Req *r = e.find(id);
      int freed = 0;
      bool ok = false;
      if (r != nullptr && !settled(r->state)) {
        freed = static_cast<int>(r->table.size());
        r->state = ABORTED;
        ok = true;
      }
      std::printf("{\"op\":\"abort\",\"req\":%d,\"ok\":%s,\"freed_blocks\":%d,\"free_blocks\":%d}\n", id,
                  ok ? "true" : "false", freed, e.avail());
    } else if (op == "INSPECT") {
      int id = std::atoi(w[1].c_str());
      Req *r = e.find(id);
      if (r == nullptr) {
        std::printf("{\"op\":\"inspect\",\"req\":%d,\"ok\":false}\n", id);
      } else {
        std::string s = "{\"op\":\"inspect\",\"ok\":true,";
        std::string body = req_json(e, *r);
        s += body.substr(1);
        std::printf("%s\n", s.c_str());
      }
    } else if (op == "POOL_STATS") {
      std::printf("{\"op\":\"pool_stats\",\"total\":%d,\"in_use\":%d,\"cached_idle\":%zu,\"free\":%zu,"
                  "\"held_refs\":%d,\"leaked_blocks\":%d,\"cached_entries\":%zu}\n",
                  e.total, e.in_use(), e.lru.size(), e.freelist.size(), e.held_refs(), e.leaked(),
                  e.cache.size());
    } else {
      std::fprintf(stderr, "unknown command %s\n", op.c_str());
      return 2;
    }
  }
  print_summary(e);
  return 0;
}

int run_bench() {
  Engine e;
  e.init(512, 8);
  const int groups = 64, per_group = 4, sys_len = 96;
  long long expect = 0;
  for (int g = 0; g < groups; ++g) {
    std::vector<uint64_t> sys(static_cast<size_t>(sys_len));
    for (int i = 0; i < sys_len; ++i) {
      sys[static_cast<size_t>(i)] =
          2048ull + mix64(static_cast<uint64_t>(g) * 7919ull + static_cast<uint64_t>(i)) % 4096ull;
    }
    for (int k = 0; k < per_group; ++k) {
      int id = g * per_group + k + 1;
      Req *r = e.add(id);
      r->priority = id % 3;
      r->max_new = 28 + id % 25;
      r->seq = sys;
      int ulen = 12 + (id * 37) % 40;
      for (int j = 0; j < ulen; ++j) {
        uint64_t t = 8192ull + mix64(static_cast<uint64_t>(id) * 104729ull + static_cast<uint64_t>(j)) % 4096ull;
        if (id % 5 == 0 && j >= ulen - 3) {
          t = HOT_TOKEN + mix64(static_cast<uint64_t>(id) * 31ull + static_cast<uint64_t>(j)) % 512ull;
        }
        r->seq.push_back(t);
      }
      r->prompt_len = r->seq.size();
      expect += static_cast<long long>(r->prompt_len) + r->max_new;
    }
  }
  int stalled = 0;
  int total_reqs = groups * per_group;
  auto t0 = std::chrono::steady_clock::now();
  // 推进过程中分三轮派生分支，制造部分块共享与写时复制压力。
  const int waves[3] = {6, 18, 40};
  for (int wave = 0; wave < 3; ++wave) {
    for (int s = 0; s < waves[wave]; ++s) e.step(512);
    std::vector<int> branch_src;
    for (size_t i : e.order) {
      Req &r = e.reqs[i];
      if (r.state == RUNNING && r.pos > 0 && r.id < 10000 && r.id % 4 == 1) branch_src.push_back(r.id);
    }
    for (int sid : branch_src) {
      int nid = 10000 * (wave + 1) + sid;
      if (e.find(nid) != nullptr) continue;
      Req *s = e.find(sid);
      if (s == nullptr || s->state != RUNNING || s->pos == 0) continue;
      std::vector<uint64_t> prefix(s->seq.begin(), s->seq.begin() + static_cast<long>(s->pos));
      std::vector<double> prefix_kv(s->ref_kv.begin(),
                                    s->ref_kv.begin() + static_cast<long>(s->pos * 2 * DIM));
      std::vector<int> table = s->table;
      Req *r = e.add(nid);
      r->priority = 2;
      r->max_new = 16 + wave * 4;
      r->seq = prefix;
      r->seq.push_back(HOT_TOKEN + static_cast<uint64_t>(nid) % 128ull);
      r->seq.push_back(2048ull + mix64(static_cast<uint64_t>(nid)) % 4096ull);
      r->prompt_len = r->seq.size();
      r->pos = prefix.size();
      r->ref_kv = prefix_kv;
      r->table = table;
      for (int id : r->table) e.acquire(id);
      r->state = RUNNING;
      r->stage = PREFILL;
      r->run_seq = ++e.runclk;
      expect += 2 + r->max_new;
      ++total_reqs;
    }
  }
  e.run_all(512, &stalled);
  double seconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  int done = 0;
  for (const Req &r : e.reqs) {
    if (r.state == DONE) ++done;
  }
  uint64_t digest = FNV_OFF;
  for (size_t i : e.order) digest = fold_token(digest, e.reqs[i].digest);
  bool ok = stalled == 0 && done == total_reqs && e.leaked() == 0 &&
            e.total_tokens == expect && e.max_err <= 1e-12 && e.prefix_hits > 0 && e.preemptions > 0 && e.cow_copies > 0;
  std::printf("{\"ok\":%s,\"requests\":%d,\"done\":%d,\"total_tokens\":%lld,\"prefix_hits\":%lld,"
              "\"preemptions\":%lld,\"swap_ins\":%lld,\"cow_copies\":%lld,\"max_abs_err\":%s,"
              "\"leaked_blocks\":%d,\"stalled\":%d,\"steps\":%d,\"digest\":\"%s\",\"seconds\":%.6f}\n",
              ok ? "true" : "false", total_reqs, done, e.total_tokens, e.prefix_hits,
              e.preemptions, e.swap_ins, e.cow_copies, num(e.max_err).c_str(), e.leaked(), stalled,
              e.step_index, hex16(digest).c_str(), seconds);
  return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char **argv) {
  if (argc >= 3 && std::string(argv[1]) == "run") return run_script(argv[2]);
  if (argc >= 2 && std::string(argv[1]) == "bench") return run_bench();
  std::fprintf(stderr, "usage: pagedkv run <scenario.txt> | pagedkv bench\n");
  return 2;
}
