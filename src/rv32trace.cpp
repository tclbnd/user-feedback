// rv32trace: 零外部依赖 RV32IM 安全沙箱仿真与动态执行取证内核 (C++17)
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>
#include <sys/resource.h>

namespace {

constexpr uint8_t PERM_R = 1;
constexpr uint8_t PERM_W = 2;
constexpr uint8_t PERM_X = 4;
constexpr uint64_t FNV_OFF = 14695981039346656037ULL;
constexpr uint64_t FNV_PRI = 1099511628211ULL;

struct Page {
  uint8_t perm = 0;
  std::array<uint8_t, 4096> data{};
};

struct Image {
  bool has_entry = false;
  bool has_steps = false;
  uint32_t entry = 0;
  uint64_t max_steps = 0;
  uint32_t regs[32] = {};
  std::map<uint32_t, Page> pages;
};

struct Machine {
  std::map<uint32_t, Page> pages;
  uint32_t regs[32] = {};
  uint32_t pc = 0;
  uint64_t max_steps = 0;
  uint64_t steps = 0;
  uint64_t hash = FNV_OFF;
  int32_t exit_code = 0;
  std::string trap;
  std::string out;
};

// ---------------- RV32M 算术原语（引擎与基准共用，保证语义一致） ----------------

uint32_t m_div(uint32_t a, uint32_t b) {
  int32_t x = (int32_t)a, y = (int32_t)b;
  if (y == 0) return 0xFFFFFFFFu;
  if (x == INT32_MIN && y == -1) return 0x80000000u;
  return (uint32_t)(x / y);
}
uint32_t m_divu(uint32_t a, uint32_t b) {
  if (b == 0) return 0xFFFFFFFFu;
  return a / b;
}
uint32_t m_rem(uint32_t a, uint32_t b) {
  int32_t x = (int32_t)a, y = (int32_t)b;
  if (y == 0) return a;
  if (x == INT32_MIN && y == -1) return 0;
  return (uint32_t)(x % y);
}
uint32_t m_remu(uint32_t a, uint32_t b) {
  if (b == 0) return a;
  return a % b;
}
uint32_t m_mulh(uint32_t a, uint32_t b) {
  __int128 t = (__int128)(int32_t)a * (__int128)(int32_t)b;
  return (uint32_t)((unsigned __int128)t >> 32);
}
uint32_t m_mulhsu(uint32_t a, uint32_t b) {
  __int128 t = (__int128)(int32_t)a * (__int128)(uint64_t)b;
  return (uint32_t)((unsigned __int128)t >> 32);
}
uint32_t m_mulhu(uint32_t a, uint32_t b) {
  return (uint32_t)(((uint64_t)a * (uint64_t)b) >> 32);
}
uint32_t apply_mop(int kind, uint32_t a, uint32_t b) {
  switch (kind) {
    case 0: return m_div(a, b);
    case 1: return m_divu(a, b);
    case 2: return m_rem(a, b);
    case 3: return m_remu(a, b);
    case 4: return a * b;
    case 5: return m_mulh(a, b);
    case 6: return m_mulhsu(a, b);
    default: return m_mulhu(a, b);
  }
}

uint64_t fnv32(uint64_t h, uint32_t v) {
  for (int i = 0; i < 4; i++) {
    h ^= (v >> (8 * i)) & 0xFFu;
    h *= FNV_PRI;
  }
  return h;
}

// ---------------- 仿真内核 ----------------

void run(Machine& m) {
  uint32_t R[32];
  std::memcpy(R, m.regs, sizeof(R));
  uint32_t pc = m.pc;
  uint64_t steps = 0;
  uint64_t hash = FNV_OFF;
  std::string trap;

  auto page_of = [&](uint32_t addr) -> Page* {
    auto it = m.pages.find(addr >> 12);
    return it == m.pages.end() ? nullptr : &it->second;
  };
  auto load_mem = [&](uint32_t addr, int width, bool sign, uint32_t& val) -> const char* {
    if ((width == 4 && (addr & 3u)) || (width == 2 && (addr & 1u))) return "MISALIGNED";
    Page* p = page_of(addr);
    if (!p || !(p->perm & PERM_R)) return "READ_FAULT";
    const uint8_t* d = p->data.data() + (addr & 0xFFFu);
    if (width == 1) {
      val = sign ? (uint32_t)(int32_t)(int8_t)d[0] : (uint32_t)d[0];
    } else if (width == 2) {
      uint16_t h = (uint16_t)((uint16_t)d[0] | ((uint16_t)d[1] << 8));
      val = sign ? (uint32_t)(int32_t)(int16_t)h : (uint32_t)h;
    } else {
      val = (uint32_t)d[0] | ((uint32_t)d[1] << 8) | ((uint32_t)d[2] << 16) | ((uint32_t)d[3] << 24);
    }
    return nullptr;
  };
  auto store_mem = [&](uint32_t addr, int width, uint32_t val) -> const char* {
    if ((width == 4 && (addr & 3u)) || (width == 2 && (addr & 1u))) return "MISALIGNED";
    Page* p = page_of(addr);
    if (!p || !(p->perm & PERM_W)) return "WRITE_FAULT";
    uint8_t* d = p->data.data() + (addr & 0xFFFu);
    d[0] = (uint8_t)(val & 0xFFu);
    if (width >= 2) d[1] = (uint8_t)((val >> 8) & 0xFFu);
    if (width == 4) {
      d[2] = (uint8_t)((val >> 16) & 0xFFu);
      d[3] = (uint8_t)((val >> 24) & 0xFFu);
    }
    return nullptr;
  };

  while (true) {
    if (steps >= m.max_steps) { trap = "STEP_LIMIT"; break; }
    if (pc & 3u) { trap = "MISALIGNED"; break; }
    Page* fp = page_of(pc);
    if (!fp || !(fp->perm & PERM_X)) { trap = "EXEC_FAULT"; break; }
    const uint8_t* pd = fp->data.data() + (pc & 0xFFFu);
    uint32_t insn = (uint32_t)pd[0] | ((uint32_t)pd[1] << 8) |
                    ((uint32_t)pd[2] << 16) | ((uint32_t)pd[3] << 24);

    uint32_t op = insn & 0x7Fu;
    uint32_t rd = (insn >> 7) & 31u;
    uint32_t f3 = (insn >> 12) & 7u;
    uint32_t rs1 = (insn >> 15) & 31u;
    uint32_t rs2 = (insn >> 20) & 31u;
    uint32_t f7 = insn >> 25;
    int32_t imm_i = (int32_t)insn >> 20;
    uint32_t next = pc + 4u;
    bool ok = true, halt_after = false, wr = false;
    uint32_t wval = 0;

    switch (op) {
      case 0x37:  // LUI
        wr = true; wval = insn & 0xFFFFF000u; break;
      case 0x17:  // AUIPC
        wr = true; wval = pc + (insn & 0xFFFFF000u); break;
      case 0x6F: {  // JAL
        uint32_t uj = (((insn >> 31) & 1u) << 20) | (((insn >> 12) & 0xFFu) << 12) |
                      (((insn >> 20) & 1u) << 11) | (((insn >> 21) & 0x3FFu) << 1);
        int32_t imm_j = (int32_t)(uj << 11) >> 11;
        wr = true; wval = pc + 4u; next = pc + (uint32_t)imm_j;
        break;
      }
      case 0x67: {  // JALR
        if (f3 != 0) { ok = false; trap = "ILLEGAL_INSN"; break; }
        uint32_t t = (R[rs1] + (uint32_t)imm_i) & ~1u;
        wr = true; wval = pc + 4u; next = t;
        break;
      }
      case 0x63: {  // 条件分支
        uint32_t ub = (((insn >> 31) & 1u) << 12) | (((insn >> 7) & 1u) << 11) |
                      (((insn >> 25) & 0x3Fu) << 5) | (((insn >> 8) & 0xFu) << 1);
        int32_t imm_b = (int32_t)(ub << 19) >> 19;
        uint32_t a = R[rs1], b = R[rs2];
        bool take = false;
        switch (f3) {
          case 0: take = (a == b); break;
          case 1: take = (a != b); break;
          case 4: take = ((int32_t)a < (int32_t)b); break;
          case 5: take = ((int32_t)a >= (int32_t)b); break;
          case 6: take = (a < b); break;
          case 7: take = (a >= b); break;
          default: ok = false; trap = "ILLEGAL_INSN"; break;
        }
        if (!ok) break;
        if (take) next = pc + (uint32_t)imm_b;
        break;
      }
      case 0x03: {  // 加载
        int width = 0; bool sign = false;
        switch (f3) {
          case 0: width = 1; sign = true; break;
          case 1: width = 2; sign = true; break;
          case 2: width = 4; sign = false; break;
          case 4: width = 1; sign = false; break;
          case 5: width = 2; sign = false; break;
          default: ok = false; trap = "ILLEGAL_INSN"; break;
        }
        if (!ok) break;
        uint32_t addr = R[rs1] + (uint32_t)imm_i;
        uint32_t val = 0;
        const char* t = load_mem(addr, width, sign, val);
        if (t) { ok = false; trap = t; break; }
        wr = true; wval = val;
        break;
      }
      case 0x23: {  // 存储
        int width = 0;
        switch (f3) {
          case 0: width = 1; break;
          case 1: width = 2; break;
          case 2: width = 4; break;
          default: ok = false; trap = "ILLEGAL_INSN"; break;
        }
        if (!ok) break;
        int32_t imm_s = ((int32_t)(insn & 0xFE000000u) >> 20) | (int32_t)((insn >> 7) & 0x1Fu);
        uint32_t addr = R[rs1] + (uint32_t)imm_s;
        const char* t = store_mem(addr, width, R[rs2]);
        if (t) { ok = false; trap = t; }
        break;
      }
      case 0x13: {  // 立即数运算
        uint32_t a = R[rs1];
        uint32_t sh = (insn >> 20) & 31u;
        switch (f3) {
          case 0: wval = a + (uint32_t)imm_i; break;
          case 2: wval = ((int32_t)a < imm_i) ? 1u : 0u; break;
          case 3: wval = (a < (uint32_t)imm_i) ? 1u : 0u; break;
          case 4: wval = a ^ (uint32_t)imm_i; break;
          case 6: wval = a | (uint32_t)imm_i; break;
          case 7: wval = a & (uint32_t)imm_i; break;
          case 1:
            if (f7 != 0) { ok = false; trap = "ILLEGAL_INSN"; break; }
            wval = a << sh; break;
          case 5:
            if (f7 == 0) wval = a >> sh;
            else if (f7 == 0x20) wval = (uint32_t)((int32_t)a >> sh);
            else { ok = false; trap = "ILLEGAL_INSN"; }
            break;
          default: ok = false; trap = "ILLEGAL_INSN"; break;
        }
        if (ok) wr = true;
        break;
      }
      case 0x33: {  // 寄存器运算 + M 扩展
        uint32_t a = R[rs1], b = R[rs2];
        if (f7 == 0x01) {
          switch (f3) {
            case 0: wval = a * b; break;
            case 1: wval = m_mulh(a, b); break;
            case 2: wval = m_mulhsu(a, b); break;
            case 3: wval = m_mulhu(a, b); break;
            case 4: wval = m_div(a, b); break;
            case 5: wval = m_divu(a, b); break;
            case 6: wval = m_rem(a, b); break;
            default: wval = m_remu(a, b); break;
          }
          wr = true;
        } else if (f7 == 0x00 || f7 == 0x20) {
          bool alt = (f7 == 0x20);
          switch (f3) {
            case 0: wval = alt ? (a - b) : (a + b); break;
            case 1:
              if (alt) { ok = false; trap = "ILLEGAL_INSN"; break; }
              wval = a << (b & 31u); break;
            case 2:
              if (alt) { ok = false; trap = "ILLEGAL_INSN"; break; }
              wval = ((int32_t)a < (int32_t)b) ? 1u : 0u; break;
            case 3:
              if (alt) { ok = false; trap = "ILLEGAL_INSN"; break; }
              wval = (a < b) ? 1u : 0u; break;
            case 4:
              if (alt) { ok = false; trap = "ILLEGAL_INSN"; break; }
              wval = a ^ b; break;
            case 5:
              wval = alt ? (uint32_t)((int32_t)a >> (b & 31u)) : (a >> (b & 31u)); break;
            case 6:
              if (alt) { ok = false; trap = "ILLEGAL_INSN"; break; }
              wval = a | b; break;
            default:
              if (alt) { ok = false; trap = "ILLEGAL_INSN"; break; }
              wval = a & b; break;
          }
          if (ok) wr = true;
        } else {
          ok = false; trap = "ILLEGAL_INSN";
        }
        break;
      }
      case 0x0F:  // FENCE：沙箱内视为空操作
        break;
      case 0x73: {  // SYSTEM / ECALL
        if (insn != 0x00000073u) { ok = false; trap = "ILLEGAL_INSN"; break; }
        uint32_t no = R[17];
        if (no == 1) {
          m.out.push_back((char)(R[10] & 0xFFu));
        } else if (no == 93) {
          m.exit_code = (int32_t)R[10];
          trap = "HALT";
          halt_after = true;
        } else {
          trap = "ILLEGAL_ECALL";
          halt_after = true;
        }
        break;
      }
      default:
        ok = false; trap = "ILLEGAL_INSN"; break;
    }

    if (!ok) break;  // 未成功执行的指令不计步、不入哈希、无副作用
    hash = fnv32(hash, pc);
    hash = fnv32(hash, insn);
    steps++;
    if (wr && rd != 0) R[rd] = wval;
    R[0] = 0;  // x0 恒零
    pc = next;
    if (halt_after) break;
  }

  std::memcpy(m.regs, R, sizeof(R));
  m.pc = pc;
  m.steps = steps;
  m.hash = hash;
  m.trap = trap;
}

// ---------------- 镜像文本解析 ----------------

bool parse_u64(const std::string& s, uint64_t& out) {
  if (s.empty()) return false;
  uint64_t v = 0;
  int base = 10;
  size_t i = 0;
  if (s.size() > 2 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) { base = 16; i = 2; }
  if (i == s.size()) return false;
  for (; i < s.size(); i++) {
    char c = s[i];
    int d = -1;
    if (c >= '0' && c <= '9') d = c - '0';
    else if (base == 16 && c >= 'a' && c <= 'f') d = c - 'a' + 10;
    else if (base == 16 && c >= 'A' && c <= 'F') d = c - 'A' + 10;
    if (d < 0 || d >= base) return false;
    if (v > (UINT64_MAX - (uint64_t)d) / (uint64_t)base) return false;
    v = v * (uint64_t)base + (uint64_t)d;
  }
  out = v;
  return true;
}

bool parse_u32(const std::string& s, uint32_t& out) {
  uint64_t v = 0;
  if (!parse_u64(s, v) || v > 0xFFFFFFFFull) return false;
  out = (uint32_t)v;
  return true;
}

bool load_image(const std::string& path, Image& img) {
  std::ifstream in(path);
  if (!in) return false;
  std::string line;
  while (std::getline(in, line)) {
    size_t hash_pos = line.find('#');
    if (hash_pos != std::string::npos) line.erase(hash_pos);
    std::istringstream ss(line);
    std::vector<std::string> tok;
    std::string t;
    while (ss >> t) tok.push_back(t);
    if (tok.empty()) continue;
    const std::string& kw = tok[0];
    if (kw == "ENTRY") {
      if (tok.size() != 2 || !parse_u32(tok[1], img.entry)) return false;
      img.has_entry = true;
    } else if (kw == "MAX_STEPS") {
      uint64_t v = 0;
      if (tok.size() != 2 || !parse_u64(tok[1], v) || v < 1 || v > 5000000) return false;
      img.max_steps = v;
      img.has_steps = true;
    } else if (kw == "REG") {
      uint32_t idx = 0, val = 0;
      if (tok.size() != 3 || !parse_u32(tok[1], idx) || !parse_u32(tok[2], val)) return false;
      if (idx < 1 || idx > 31) return false;
      img.regs[idx] = val;
    } else if (kw == "PAGE") {
      uint32_t base = 0;
      if (tok.size() != 3 || !parse_u32(tok[1], base)) return false;
      if (base & 0xFFFu) return false;
      if (img.pages.count(base >> 12)) return false;
      const std::string& pm = tok[2];
      if (pm.empty()) return false;
      uint8_t perm = 0;
      for (char c : pm) {
        if (c == 'R') perm |= PERM_R;
        else if (c == 'W') perm |= PERM_W;
        else if (c == 'X') perm |= PERM_X;
        else return false;
      }
      Page& p = img.pages[base >> 12];
      p.perm = perm;
    } else if (kw == "WORD") {
      uint32_t addr = 0, val = 0;
      if (tok.size() != 3 || !parse_u32(tok[1], addr) || !parse_u32(tok[2], val)) return false;
      if (addr & 3u) return false;
      auto it = img.pages.find(addr >> 12);
      if (it == img.pages.end()) return false;
      uint8_t* d = it->second.data.data() + (addr & 0xFFFu);
      d[0] = (uint8_t)(val & 0xFFu);
      d[1] = (uint8_t)((val >> 8) & 0xFFu);
      d[2] = (uint8_t)((val >> 16) & 0xFFu);
      d[3] = (uint8_t)((val >> 24) & 0xFFu);
    } else if (kw == "BYTE") {
      uint32_t addr = 0, val = 0;
      if (tok.size() != 3 || !parse_u32(tok[1], addr) || !parse_u32(tok[2], val)) return false;
      if (val > 255) return false;
      auto it = img.pages.find(addr >> 12);
      if (it == img.pages.end()) return false;
      it->second.data[addr & 0xFFFu] = (uint8_t)val;
    } else {
      return false;
    }
  }
  if (!img.has_entry || !img.has_steps) return false;
  if (img.entry & 3u) return false;
  if (!img.pages.count(img.entry >> 12)) return false;
  return true;
}

// ---------------- run 子命令 ----------------

std::string to_hex(const std::string& s) {
  static const char* H = "0123456789abcdef";
  std::string r;
  r.reserve(s.size() * 2);
  for (unsigned char c : s) {
    r += H[c >> 4];
    r += H[c & 15];
  }
  return r;
}

int cmd_run(const std::string& path) {
  Image img;
  if (!load_image(path, img)) {
    std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
    return 1;
  }
  Machine m;
  m.pages = img.pages;
  std::memcpy(m.regs, img.regs, sizeof(m.regs));
  m.pc = img.entry;
  m.max_steps = img.max_steps;
  run(m);
  char hbuf[17];
  std::snprintf(hbuf, sizeof(hbuf), "%016llx", (unsigned long long)m.hash);
  std::string j = "{\"op\":\"run\",\"ok\":true,\"trap\":\"" + m.trap +
                  "\",\"exit_code\":" + std::to_string(m.exit_code) +
                  ",\"steps\":" + std::to_string(m.steps) +
                  ",\"pc\":" + std::to_string(m.pc) +
                  ",\"a0\":" + std::to_string(m.regs[10]) + ",\"regs\":[";
  for (int i = 0; i < 32; i++) {
    j += std::to_string(m.regs[i]);
    if (i < 31) j += ',';
  }
  j += "],\"stdout_hex\":\"" + to_hex(m.out) + "\",\"trace_hash\":\"";
  j += hbuf;
  j += "\"}";
  std::cout << j << "\n";
  return 0;
}

// ---------------- 内置基准：微型汇编器与载荷 ----------------

uint32_t encR(uint32_t f7, uint32_t rs2, uint32_t rs1, uint32_t f3, uint32_t rd, uint32_t op) {
  return (f7 << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op;
}
uint32_t encI(int32_t imm, uint32_t rs1, uint32_t f3, uint32_t rd, uint32_t op) {
  return (((uint32_t)imm & 0xFFFu) << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op;
}
uint32_t encS(int32_t imm, uint32_t rs2, uint32_t rs1, uint32_t f3, uint32_t op) {
  uint32_t u = (uint32_t)imm & 0xFFFu;
  return ((u >> 5) << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | ((u & 0x1Fu) << 7) | op;
}
uint32_t encB(int32_t imm, uint32_t rs2, uint32_t rs1, uint32_t f3, uint32_t op) {
  uint32_t u = (uint32_t)imm & 0x1FFFu;
  return (((u >> 12) & 1u) << 31) | (((u >> 5) & 0x3Fu) << 25) | (rs2 << 20) | (rs1 << 15) |
         (f3 << 12) | (((u >> 1) & 0xFu) << 8) | (((u >> 11) & 1u) << 7) | op;
}
uint32_t encU(uint32_t imm, uint32_t rd, uint32_t op) {
  return (imm & 0xFFFFF000u) | (rd << 7) | op;
}
uint32_t encJ(int32_t imm, uint32_t rd, uint32_t op) {
  uint32_t u = (uint32_t)imm & 0x1FFFFFu;
  return (((u >> 20) & 1u) << 31) | (((u >> 1) & 0x3FFu) << 21) | (((u >> 11) & 1u) << 20) |
         (((u >> 12) & 0xFFu) << 12) | (rd << 7) | op;
}

enum Reg {
  ZERO = 0, RA = 1, SP = 2,
  T0 = 5, T1 = 6, T2 = 7,
  S0 = 8, S1 = 9,
  A0 = 10, A1 = 11, A2 = 12, A7 = 17,
  S2 = 18, S3 = 19, S4 = 20, S7 = 23,
  T3 = 28, T4 = 29, T5 = 30, T6 = 31
};

struct Asm {
  struct Fix {
    size_t idx;
    std::string lab;
    int type;  // 0 = 分支, 1 = JAL
    uint32_t a, b, c;
  };
  std::vector<uint32_t> w;
  std::map<std::string, uint32_t> labs;
  std::vector<Fix> fixes;

  void emit(uint32_t x) { w.push_back(x); }
  void label(const std::string& s) { labs[s] = (uint32_t)(w.size() * 4); }
  void lui(int rd, uint32_t imm20) { emit(encU(imm20 << 12, (uint32_t)rd, 0x37)); }
  void addi(int rd, int rs1, int32_t imm) { emit(encI(imm, (uint32_t)rs1, 0, (uint32_t)rd, 0x13)); }
  void add(int rd, int r1, int r2) { emit(encR(0, (uint32_t)r2, (uint32_t)r1, 0, (uint32_t)rd, 0x33)); }
  void sub(int rd, int r1, int r2) { emit(encR(0x20, (uint32_t)r2, (uint32_t)r1, 0, (uint32_t)rd, 0x33)); }
  void lw(int rd, int rs1, int32_t imm) { emit(encI(imm, (uint32_t)rs1, 2, (uint32_t)rd, 0x03)); }
  void sw(int rs2, int rs1, int32_t imm) { emit(encS(imm, (uint32_t)rs2, (uint32_t)rs1, 2, 0x23)); }
  void jalr(int rd, int rs1, int32_t imm) { emit(encI(imm, (uint32_t)rs1, 0, (uint32_t)rd, 0x67)); }
  void ecall() { emit(0x00000073u); }
  void branch(int f3, int r1, int r2, const std::string& l) {
    fixes.push_back({w.size(), l, 0, (uint32_t)r2, (uint32_t)r1, (uint32_t)f3});
    emit(0);
  }
  void blt(int r1, int r2, const std::string& l) { branch(4, r1, r2, l); }
  void bge(int r1, int r2, const std::string& l) { branch(5, r1, r2, l); }
  void jal(int rd, const std::string& l) {
    fixes.push_back({w.size(), l, 1, (uint32_t)rd, 0, 0});
    emit(0);
  }
  void resolve() {
    for (const Fix& f : fixes) {
      int32_t off = (int32_t)(labs[f.lab] - f.idx * 4);
      if (f.type == 0) w[f.idx] = encB(off, f.a, f.b, f.c, 0x63);
      else w[f.idx] = encJ(off, f.a, 0x6F);
    }
  }
};

void li(Asm& a, int rd, uint32_t v) {
  uint32_t hi = (v + 0x800u) >> 12;
  int32_t lo = (int32_t)(v - (hi << 12));
  if (hi != 0) {
    a.lui(rd, hi);
    if (lo != 0) a.addi(rd, rd, lo);
  } else {
    a.addi(rd, ZERO, lo);
  }
}

Image base_image(const Asm& a) {
  Image img;
  img.has_entry = true;
  img.entry = 0x1000;
  img.has_steps = true;
  img.max_steps = 5000000;
  Page& cp = img.pages[0x1000 >> 12];
  cp.perm = PERM_R | PERM_X;
  for (size_t i = 0; i < a.w.size(); i++) {
    uint32_t wd = a.w[i];
    for (int k = 0; k < 4; k++) cp.data[i * 4 + (size_t)k] = (uint8_t)((wd >> (8 * k)) & 0xFFu);
  }
  img.pages[0x2000 >> 12].perm = PERM_R | PERM_W;
  img.pages[0x3000 >> 12].perm = PERM_R | PERM_W;
  return img;
}

void put_data(Image& img, uint32_t addr, const std::vector<uint32_t>& vals) {
  Page& p = img.pages[addr >> 12];
  for (size_t i = 0; i < vals.size(); i++) {
    for (int k = 0; k < 4; k++)
      p.data[(addr & 0xFFFu) + i * 4 + (size_t)k] = (uint8_t)((vals[i] >> (8 * k)) & 0xFFu);
  }
}

Machine make_machine(const Image& img) {
  Machine m;
  m.pages = img.pages;
  std::memcpy(m.regs, img.regs, sizeof(m.regs));
  m.pc = img.entry;
  m.max_steps = img.max_steps;
  return m;
}

std::vector<uint32_t> gen_data(int n, uint32_t seed) {
  std::vector<uint32_t> v;
  uint32_t x = seed;
  for (int i = 0; i < n; i++) {
    x = x * 1103515245u + 12345u;
    v.push_back(x);
  }
  return v;
}

bool mem_sorted(const Machine& m, uint32_t base, int n) {
  const Page& p = m.pages.at(base >> 12);
  const uint8_t* d = p.data.data() + (base & 0xFFFu);
  int32_t prev = 0;
  for (int i = 0; i < n; i++) {
    uint32_t u = (uint32_t)d[i * 4] | ((uint32_t)d[i * 4 + 1] << 8) |
                 ((uint32_t)d[i * 4 + 2] << 16) | ((uint32_t)d[i * 4 + 3] << 24);
    int32_t v = (int32_t)u;
    if (i && v < prev) return false;
    prev = v;
  }
  return true;
}

int cmd_bench() {
  uint64_t total = 0;
  bool inv = true;
  uint64_t cs = FNV_OFF;
  auto fb = [&](uint8_t b) { cs ^= b; cs *= FNV_PRI; };
  auto f32 = [&](uint32_t v) { for (int i = 0; i < 4; i++) fb((uint8_t)(v >> (8 * i))); };
  auto f64 = [&](uint64_t v) { for (int i = 0; i < 8; i++) fb((uint8_t)(v >> (8 * i))); };
  auto fstr = [&](const std::string& s) { for (char c : s) fb((uint8_t)c); };
  auto absorb = [&](const Machine& m) {
    fstr(m.trap);
    f64(m.steps);
    f32((uint32_t)m.exit_code);
    for (int i = 0; i < 32; i++) f32(m.regs[i]);
    fstr(m.out);
    f64(m.hash);
  };

  auto t_begin = std::chrono::steady_clock::now();

  // 载荷 1：冒泡排序循环计算（200 字，有符号比较）
  {
    std::vector<uint32_t> data = gen_data(200, 1111);
    Asm a;
    a.lui(S0, 2);
    a.addi(S1, ZERO, 200);
    a.label("outer");
    a.addi(T0, ZERO, 0);
    a.addi(T2, S0, 0);
    a.addi(T5, S1, -1);
    a.label("inner");
    a.lw(T3, T2, 0);
    a.lw(T4, T2, 4);
    a.bge(T4, T3, "noswap");
    a.sw(T4, T2, 0);
    a.sw(T3, T2, 4);
    a.label("noswap");
    a.addi(T2, T2, 4);
    a.addi(T0, T0, 1);
    a.blt(T0, T5, "inner");
    a.addi(S1, S1, -1);
    a.addi(T6, ZERO, 1);
    a.blt(T6, S1, "outer");
    a.addi(T0, ZERO, 0);
    a.addi(T2, S0, 0);
    a.addi(T5, ZERO, 200);
    a.addi(A0, ZERO, 0);
    a.label("sum");
    a.lw(T3, T2, 0);
    a.add(A0, A0, T3);
    a.addi(T2, T2, 4);
    a.addi(T0, T0, 1);
    a.blt(T0, T5, "sum");
    a.addi(A7, ZERO, 93);
    a.ecall();
    a.resolve();
    Image img = base_image(a);
    put_data(img, 0x2000, data);
    Machine m = make_machine(img);
    run(m);
    total += m.steps;
    absorb(m);
    std::vector<int32_t> v(data.begin(), data.end());
    std::sort(v.begin(), v.end());
    uint32_t exp = 0;
    for (int32_t e : v) exp += (uint32_t)e;
    if (!(m.trap == "HALT" && m.regs[10] == exp && mem_sorted(m, 0x2000, 200))) inv = false;
  }

  // 载荷 2：递归斐波那契（子程序调用与栈帧）
  {
    Asm a;
    a.lui(SP, 4);
    a.addi(A0, ZERO, 21);
    a.jal(RA, "fib");
    a.addi(A7, ZERO, 93);
    a.ecall();
    a.label("fib");
    a.addi(SP, SP, -16);
    a.sw(RA, SP, 12);
    a.sw(S0, SP, 8);
    a.sw(S1, SP, 4);
    a.addi(S0, A0, 0);
    a.addi(T0, ZERO, 2);
    a.blt(S0, T0, "base");
    a.addi(A0, S0, -1);
    a.jal(RA, "fib");
    a.addi(S1, A0, 0);
    a.addi(A0, S0, -2);
    a.jal(RA, "fib");
    a.add(A0, A0, S1);
    a.jal(ZERO, "done");
    a.label("base");
    a.addi(A0, S0, 0);
    a.label("done");
    a.lw(RA, SP, 12);
    a.lw(S0, SP, 8);
    a.lw(S1, SP, 4);
    a.addi(SP, SP, 16);
    a.jalr(ZERO, RA, 0);
    a.resolve();
    Image img = base_image(a);
    Machine m = make_machine(img);
    run(m);
    total += m.steps;
    absorb(m);
    if (!(m.trap == "HALT" && m.regs[10] == 10946 && m.exit_code == 10946)) inv = false;
  }

  // 载荷 3：RV32M 除零/溢出/高位乘法全边界
  {
    struct MOp { int kind; uint32_t a, b; };
    const MOp mops[] = {
        {0, 100u, 0u}, {1, 100u, 0u}, {2, 100u, 0u}, {3, 100u, 0u},
        {0, 0x80000000u, 0xFFFFFFFFu}, {1, 0x80000000u, 0xFFFFFFFFu},
        {2, 0x80000000u, 0xFFFFFFFFu}, {3, 0x80000000u, 0xFFFFFFFFu},
        {4, 0xFFFFFFFFu, 0xFFFFFFFFu}, {5, 0xFFFFFFFFu, 0xFFFFFFFFu},
        {6, 0xFFFFFFFFu, 0xFFFFFFFFu}, {7, 0xFFFFFFFFu, 0xFFFFFFFFu},
        {4, 0x80000000u, 2u}, {5, 0x80000000u, 2u}, {6, 0x80000000u, 2u}, {7, 0x80000000u, 2u},
        {0, 123456789u, 1000u}, {1, 123456789u, 1000u}, {2, 123456789u, 1000u}, {3, 123456789u, 1000u},
        {4, 123456789u, 1000u}, {5, 123456789u, 1000u}, {6, 123456789u, 1000u}, {7, 123456789u, 1000u},
        {0, 0xFFFFFFFFu, 1u}, {2, 7u, 0xFFFFFFFFu}, {5, 0x7FFFFFFFu, 0xFFFFFFFFu}, {7, 3u, 0x80000000u},
    };
    const uint8_t f3map[8] = {4, 5, 6, 7, 0, 1, 2, 3};
    Asm a;
    a.addi(S0, ZERO, 0);
    uint32_t exp = 0;
    for (const MOp& mo : mops) {
      li(a, A0, mo.a);
      li(a, A1, mo.b);
      a.emit(encR(1, A1, A0, f3map[mo.kind], A2, 0x33));
      a.add(S0, S0, A2);
      exp += apply_mop(mo.kind, mo.a, mo.b);
    }
    a.addi(A0, S0, 0);
    a.addi(A7, ZERO, 1);
    a.ecall();
    a.addi(A0, S0, 0);
    a.addi(A7, ZERO, 93);
    a.ecall();
    a.resolve();
    Image img = base_image(a);
    Machine m = make_machine(img);
    run(m);
    total += m.steps;
    absorb(m);
    if (!(m.trap == "HALT" && m.regs[8] == exp && m.exit_code == (int32_t)exp &&
          m.out.size() == 1 && (uint8_t)m.out[0] == (uint8_t)(exp & 0xFFu))) inv = false;
  }

  // 载荷 4：内存数组归并排序（64 字，自底向上）
  {
    std::vector<uint32_t> data = gen_data(64, 7777);
    Asm a;
    a.lui(S0, 2);               // 数组基址 0x2000
    a.addi(S1, ZERO, 256);      // 字节数
    a.addi(S7, S0, 0x100);      // 临时缓冲 0x2100
    a.add(S4, S0, S1);          // 数组末尾
    a.addi(S2, ZERO, 4);        // 归并宽度（字节）
    a.label("outer");
    a.bge(S2, S1, "fin");
    a.addi(S3, ZERO, 0);
    a.label("inner");
    a.bge(S3, S1, "nextw");
    a.add(A0, S0, S3);
    a.add(A1, A0, S2);
    a.blt(A1, S4, "m1");
    a.addi(A1, S4, 0);
    a.label("m1");
    a.add(A2, A1, S2);
    a.blt(A2, S4, "m2");
    a.addi(A2, S4, 0);
    a.label("m2");
    a.jal(RA, "merge");
    a.add(S3, S3, S2);
    a.add(S3, S3, S2);
    a.jal(ZERO, "inner");
    a.label("nextw");
    a.add(S2, S2, S2);
    a.jal(ZERO, "outer");
    a.label("fin");
    a.addi(T0, ZERO, 0);
    a.addi(T2, S0, 0);
    a.addi(A0, ZERO, 0);
    a.label("sum");
    a.lw(T3, T2, 0);
    a.add(A0, A0, T3);
    a.addi(T2, T2, 4);
    a.addi(T0, T0, 4);
    a.blt(T0, S1, "sum");
    a.addi(A7, ZERO, 93);
    a.ecall();
    // merge(a0=lo, a1=mid, a2=hi)：归并到临时缓冲后写回
    a.label("merge");
    a.addi(T0, A0, 0);
    a.addi(T1, A1, 0);
    a.sub(T3, A0, S0);
    a.add(T3, T3, S7);
    a.label("l1");
    a.bge(T0, A1, "t1");
    a.bge(T1, A2, "t1");
    a.lw(T4, T0, 0);
    a.lw(T5, T1, 0);
    a.blt(T5, T4, "takeR");
    a.sw(T4, T3, 0);
    a.addi(T0, T0, 4);
    a.jal(ZERO, "nx");
    a.label("takeR");
    a.sw(T5, T3, 0);
    a.addi(T1, T1, 4);
    a.label("nx");
    a.addi(T3, T3, 4);
    a.jal(ZERO, "l1");
    a.label("t1");
    a.bge(T0, A1, "t2");
    a.lw(T4, T0, 0);
    a.sw(T4, T3, 0);
    a.addi(T0, T0, 4);
    a.addi(T3, T3, 4);
    a.jal(ZERO, "t1");
    a.label("t2");
    a.bge(T1, A2, "cp");
    a.lw(T5, T1, 0);
    a.sw(T5, T3, 0);
    a.addi(T1, T1, 4);
    a.addi(T3, T3, 4);
    a.jal(ZERO, "t2");
    a.label("cp");
    a.addi(T0, A0, 0);
    a.sub(T3, A0, S0);
    a.add(T3, T3, S7);
    a.label("cpl");
    a.bge(T0, A2, "mdone");
    a.lw(T4, T3, 0);
    a.sw(T4, T0, 0);
    a.addi(T0, T0, 4);
    a.addi(T3, T3, 4);
    a.jal(ZERO, "cpl");
    a.label("mdone");
    a.jalr(ZERO, RA, 0);
    a.resolve();
    Image img = base_image(a);
    put_data(img, 0x2000, data);
    Machine m = make_machine(img);
    run(m);
    total += m.steps;
    absorb(m);
    std::vector<int32_t> v(data.begin(), data.end());
    std::sort(v.begin(), v.end());
    uint32_t exp = 0;
    for (int32_t e : v) exp += (uint32_t)e;
    if (!(m.trap == "HALT" && m.regs[10] == exp && mem_sorted(m, 0x2000, 64))) inv = false;
  }

  // 载荷 5：非对齐访存拦截
  {
    Asm a;
    a.lui(T0, 2);
    a.addi(T0, T0, 2);
    a.lw(T1, T0, 0);
    a.addi(A7, ZERO, 93);
    a.ecall();
    a.resolve();
    Image img = base_image(a);
    Machine m = make_machine(img);
    run(m);
    total += m.steps;
    absorb(m);
    if (!(m.trap == "MISALIGNED" && m.steps == 2)) inv = false;
  }

  // 载荷 6：NX 攻击拦截（向只读代码页写入自修改指令）
  {
    Asm a;
    a.lui(T0, 1);
    a.addi(T1, ZERO, 0x13);
    a.sw(T1, T0, 0);
    a.addi(A7, ZERO, 93);
    a.ecall();
    a.resolve();
    Image img = base_image(a);
    Machine m = make_machine(img);
    run(m);
    total += m.steps;
    absorb(m);
    if (!(m.trap == "WRITE_FAULT" && m.steps == 2)) inv = false;
  }

  auto t_end = std::chrono::steady_clock::now();
  double secs = std::chrono::duration<double>(t_end - t_begin).count();
  struct rusage ru {};
  getrusage(RUSAGE_SELF, &ru);
  uint64_t rss = (uint64_t)ru.ru_maxrss;
#ifdef __APPLE__
  // macOS 下 ru_maxrss 单位即为字节
#else
  rss *= 1024;
#endif
  bool ok = inv && total >= 500000;
  std::printf(
      "{\"op\":\"bench\",\"ok\":%s,\"payloads\":6,\"total_steps\":%llu,\"invariants_ok\":%s,"
      "\"checksum\":\"%016llx\",\"seconds\":%.3f,\"peak_rss_bytes\":%llu}\n",
      ok ? "true" : "false", (unsigned long long)total, inv ? "true" : "false",
      (unsigned long long)cs, secs, (unsigned long long)rss);
  return ok ? 0 : 1;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc >= 2) {
    std::string cmd = argv[1];
    if (cmd == "run" && argc == 3) return cmd_run(argv[2]);
    if (cmd == "bench" && argc == 2) return cmd_bench();
  }
  std::cout << "{\"ok\":false,\"error\":\"INVALID\"}\n";
  return 1;
}
