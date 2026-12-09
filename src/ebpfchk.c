#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define EBPF_MAGIC "EBPF01\0\0"
#define HEADER_SIZE 16u
#define SECTION_HEADER_SIZE 22u
#define MAX_SECTIONS 1024u
#define MAX_NAME_LEN 64u
#define MAX_PROG_SLOTS 4096u
#define MAX_PROG_BYTES (MAX_PROG_SLOTS * 8u)
#define SECTION_RAW_LIMIT (4u * 1024u * 1024u)
#define PACKAGE_RAW_LIMIT (64u * 1024u * 1024u)
#define LZ_DIST_MAX 32768u
#define FNV_OFFSET_64 0xCBF29CE484222325ULL
#define FNV_PRIME_64 0x100000001B3ULL

enum error_code {
    E_OK = 0,
    E_IO,
    E_HEADER,
    E_TRUNCATED,
    E_TRAILING,
    E_SECTION,
    E_CODEC,
    E_NAME,
    E_DUP,
    E_BOMB,
    E_BITSTREAM,
    E_SIZE,
    E_CRC,
    E_MAP,
    E_INSN,
    E_REG,
    E_DIV_ZERO,
    E_STACK,
    E_JUMP,
    E_HELPER,
    E_LOOP,
    E_FALLTHROUGH
};

static const char *error_name(int code) {
    switch (code) {
        case E_IO: return "IO_ERROR";
        case E_HEADER: return "BAD_HEADER";
        case E_TRUNCATED: return "TRUNCATED";
        case E_TRAILING: return "TRAILING_DATA";
        case E_SECTION: return "BAD_SECTION";
        case E_CODEC: return "BAD_CODEC";
        case E_NAME: return "BAD_NAME";
        case E_DUP: return "DUP_SECTION";
        case E_BOMB: return "BOMB_LIMIT";
        case E_BITSTREAM: return "BAD_BITSTREAM";
        case E_SIZE: return "SIZE_MISMATCH";
        case E_CRC: return "CRC_MISMATCH";
        case E_MAP: return "BAD_MAP";
        case E_INSN: return "BAD_INSN";
        case E_REG: return "BAD_REG";
        case E_DIV_ZERO: return "DIV_BY_ZERO";
        case E_STACK: return "BAD_STACK";
        case E_JUMP: return "BAD_JUMP";
        case E_HELPER: return "BAD_HELPER";
        case E_LOOP: return "LOOP_DETECTED";
        case E_FALLTHROUGH: return "FALLTHROUGH_EXIT";
        default: return "BAD_INSN";
    }
}

static void emit_error(int code) {
    printf("{\"ok\":false,\"error\":\"%s\"}\n", error_name(code));
}

static uint32_t rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint16_t rd_u16(const uint8_t *p) {
    return (uint16_t)p[0] | (uint16_t)((uint16_t)p[1] << 8);
}

static int32_t rd_i32(const uint8_t *p) {
    uint32_t u = rd_u32(p);
    int64_t v = (int64_t)u;
    if (v >= 0x80000000LL) v -= 0x100000000LL;
    return (int32_t)v;
}

static int16_t rd_i16(const uint8_t *p) {
    uint16_t u = rd_u16(p);
    int32_t v = (int32_t)u;
    if (v >= 0x8000) v -= 0x10000;
    return (int16_t)v;
}

static void wr_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static void wr_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
}

static int read_exact(FILE *fp, void *buf, size_t n) {
    size_t got = fread(buf, 1, n, fp);
    if (got == n) return E_OK;
    if (ferror(fp)) return E_IO;
    return E_TRUNCATED;
}

static uint32_t crc_table[256];
static int crc_table_ready = 0;

static void crc32_init(void) {
    if (crc_table_ready) return;
    for (uint32_t i = 0; i < 256u; ++i) {
        uint32_t c = i;
        for (int b = 0; b < 8; ++b) {
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        }
        crc_table[i] = c;
    }
    crc_table_ready = 1;
}

static uint32_t crc32_calc(const uint8_t *buf, size_t n) {
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; ++i) {
        crc = crc_table[(crc ^ buf[i]) & 0xFFu] ^ (crc >> 8);
    }
    return crc ^ 0xFFFFFFFFu;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *buf, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)buf[i];
        h *= FNV_PRIME_64;
    }
    return h;
}

typedef struct {
    FILE *fp;
    uint8_t buf[4096];
    size_t pos;
    size_t have;
    uint32_t left;
} ByteReader;

static int reader_fill(ByteReader *r) {
    if (r->left == 0) return E_BITSTREAM;
    size_t want = r->left;
    if (want > sizeof(r->buf)) want = sizeof(r->buf);

    size_t got = fread(r->buf, 1, want, r->fp);
    r->pos = 0;
    r->have = got;
    if (got == 0) return ferror(r->fp) ? E_IO : E_TRUNCATED;
    return E_OK;
}

static int reader_read(ByteReader *r, void *dst, size_t n) {
    if (n > (size_t)r->left) return E_BITSTREAM;

    uint8_t *out = (uint8_t *)dst;
    while (n > 0) {
        if (r->pos == r->have) {
            int rc = reader_fill(r);
            if (rc != E_OK) return rc;
        }
        size_t avail = r->have - r->pos;
        size_t take = n < avail ? n : avail;
        memcpy(out, r->buf + r->pos, take);
        r->pos += take;
        out += take;
        n -= take;
        r->left -= (uint32_t)take;
    }
    return E_OK;
}

static int lz77_decode(FILE *fp, uint32_t comp_len,
                       uint8_t *out, uint32_t raw_len) {
    ByteReader r;
    memset(&r, 0, sizeof(r));
    r.fp = fp;
    r.left = comp_len;

    uint32_t op = 0;
    while (r.left != 0) {
        /* A complete output before another token means trailing bitstream. */
        if (op >= raw_len) return E_BITSTREAM;

        uint8_t tok;
        int rc = reader_read(&r, &tok, 1);
        if (rc != E_OK) return rc;

        if ((tok & 0x80u) == 0) {
            uint32_t lit = (uint32_t)(tok & 0x7Fu) + 1u;
            if ((uint64_t)op + lit > (uint64_t)raw_len) return E_BOMB;
            rc = reader_read(&r, out + op, lit);
            if (rc != E_OK) return rc;
            op += lit;
        } else {
            uint32_t len = (uint32_t)(tok & 0x7Fu) + 3u;
            uint8_t dist_bytes[2];
            rc = reader_read(&r, dist_bytes, sizeof(dist_bytes));
            if (rc != E_OK) return rc;

            uint32_t dist = ((uint32_t)dist_bytes[0] << 8) |
                            (uint32_t)dist_bytes[1];
            if (dist == 0 || dist > LZ_DIST_MAX || dist > op) {
                return E_BITSTREAM;
            }
            if ((uint64_t)op + len > (uint64_t)raw_len) return E_BOMB;

            /* Sequential copy preserves the mandated overlapping semantics. */
            for (uint32_t k = 0; k < len; ++k) {
                out[op + k] = out[op + k - dist];
            }
            op += len;
        }
    }

    return op == raw_len ? E_OK : E_SIZE;
}

static int section_name_valid(const char *name, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = (unsigned char)name[i];
        int ok = (c >= 'A' && c <= 'Z') ||
                 (c >= 'a' && c <= 'z') ||
                 (c >= '0' && c <= '9') ||
                 c == '_' || c == '-' || c == '.';
        if (!ok) return 0;
        if (i + 1 < len && c == '.' && name[i + 1] == '.') return 0;
    }
    return 1;
}

static int section_name_exists(char names[][MAX_NAME_LEN + 1],
                               size_t count, const char *name) {
    for (size_t i = 0; i < count; ++i) {
        if (strcmp(names[i], name) == 0) return 1;
    }
    return 0;
}

typedef struct {
    uint32_t id;
    uint32_t map_type;
    uint32_t key_size;
    uint32_t value_size;
    uint32_t max_entries;
    int initialized;
} MapDef;

static MapDef *map_find(MapDef *maps, size_t count, uint32_t id) {
    for (size_t i = 0; i < count; ++i) {
        if (maps[i].id == id) return &maps[i];
    }
    return NULL;
}

static int stack_offset_bad(int16_t off, unsigned width) {
    int o = (int)off;
    int min_off = -512;
    int max_off = -(int)width;
    return o < min_off || o > max_off || (o % (int)width) != 0;
}

static int is_alu_imm_op(uint8_t op) {
    return op == 0x07 || op == 0x17 || op == 0x27 || op == 0x37 ||
           op == 0x47 || op == 0x57 || op == 0x67 || op == 0x77 ||
           op == 0x97 || op == 0xA7 || op == 0xB7;
}

static int is_alu_reg_op(uint8_t op) {
    return op == 0x0F || op == 0x1F || op == 0x2F || op == 0x3F ||
           op == 0x4F || op == 0x5F || op == 0x6F || op == 0x7F ||
           op == 0x9F || op == 0xAF || op == 0xBF;
}

static int is_jump_op(uint8_t op) {
    return op == 0x05 || op == 0x15 || op == 0x1D || op == 0x25 ||
           op == 0x2D || op == 0x35 || op == 0x3D || op == 0x55 ||
           op == 0x5D;
}

static int is_conditional_jump_op(uint8_t op) {
    return op == 0x15 || op == 0x1D || op == 0x25 || op == 0x2D ||
           op == 0x35 || op == 0x3D || op == 0x55 || op == 0x5D;
}

static int jump_target(size_t pc, int16_t off, size_t slot_count) {
    int target = (int)pc + 1 + (int)off;
    if (target < 0 || (size_t)target >= slot_count) return -1;
    return target;
}

static int check_plain_instruction(uint8_t op, uint8_t regs,
                                   uint8_t dst, uint8_t src,
                                   int16_t off, int32_t imm) {
    if (is_alu_imm_op(op)) {
        if (dst > 9) return E_REG;
        if (src != 0 || off != 0) return E_INSN;
        if (op == 0x37 || op == 0x97) {
            if (imm == 0) return E_DIV_ZERO;
        } else if (op == 0x67 || op == 0x77) {
            if (imm < 0 || imm >= 64) return E_INSN;
        }
        return E_OK;
    }

    if (is_alu_reg_op(op)) {
        if (dst > 9) return E_REG;
        if (src > 10) return E_REG;
        if (off != 0 || imm != 0) return E_INSN;
        return E_OK;
    }

    if (op == 0x79 || op == 0x61) {
        unsigned width = (op == 0x79) ? 8u : 4u;
        if (dst > 9) return E_REG;
        if (src > 10) return E_REG;
        if (imm != 0) return E_INSN;
        if (src == 10 && stack_offset_bad(off, width)) return E_STACK;
        return E_OK;
    }

    if (op == 0x7B || op == 0x63) {
        unsigned width = (op == 0x7B) ? 8u : 4u;
        if (dst > 10) return E_REG;
        if (src > 10) return E_REG;
        if (imm != 0) return E_INSN;
        if (dst == 10 && stack_offset_bad(off, width)) return E_STACK;
        return E_OK;
    }

    if (op == 0x05) {
        if (regs != 0 || imm != 0) return E_INSN;
        return E_OK;
    }

    if (is_conditional_jump_op(op) && (op & 0x08u) == 0) {
        /* J*_IMM: low nibble is the tested register; high nibble is zero. */
        if (dst > 10) return E_REG;
        if (src != 0) return E_INSN;
        return E_OK;
    }

    if (is_conditional_jump_op(op) && (op & 0x08u) != 0) {
        /* J*_REG: both register operands are present and imm is reserved. */
        if (dst > 10 || src > 10) return E_REG;
        if (imm != 0) return E_INSN;
        return E_OK;
    }

    if (op == 0x85) {
        if (regs != 0 || off != 0) return E_HELPER;
        switch (imm) {
            case 1: case 2: case 3: case 5: case 6: case 12: case 14:
                return E_OK;
            default:
                return E_HELPER;
        }
    }

    if (op == 0x95) {
        if (regs != 0 || off != 0 || imm != 0) return E_INSN;
        return E_OK;
    }

    return E_INSN;
}

typedef struct {
    uint16_t pc;
    uint8_t idx;
    uint8_t nsucc;
    uint16_t succ[2];
} CfgFrame;

static int cfg_build_frame(size_t pc, const uint8_t *code, size_t nslots,
                           CfgFrame *frame) {
    const uint8_t *p = code + (size_t)pc * 8u;
    uint8_t op = p[0];
    int16_t off = rd_i16(p + 2);

    memset(frame, 0, sizeof(*frame));
    frame->pc = (uint16_t)pc;

    if (op == 0x95) {
        return E_OK;
    }

    if (op == 0x05) {
        int target = jump_target(pc, off, nslots);
        if (target < 0) return E_JUMP;
        frame->succ[frame->nsucc++] = (uint16_t)target;
        return E_OK;
    }

    if (is_conditional_jump_op(op)) {
        int target = jump_target(pc, off, nslots);
        if (target < 0) return E_JUMP;
        frame->succ[frame->nsucc++] = (uint16_t)target;

        /* nslots is the sentinel meaning "falls past the instruction stream". */
        size_t fallthrough = pc + 1u;
        frame->succ[frame->nsucc++] = (uint16_t)fallthrough;
        return E_OK;
    }

    size_t fallthrough = (op == 0x18) ? pc + 2u : pc + 1u;
    frame->succ[frame->nsucc++] = (uint16_t)fallthrough;
    return E_OK;
}

static int cfg_validate(const uint8_t *code, size_t nslots) {
    uint8_t color[MAX_PROG_SLOTS + 1];
    CfgFrame stack[MAX_PROG_SLOTS];
    size_t sp = 0;

    memset(color, 0, sizeof(color));
    color[0] = 1;
    int rc = cfg_build_frame(0, code, nslots, &stack[0]);
    if (rc != E_OK) return rc;
    sp = 1;

    while (sp > 0) {
        CfgFrame *frame = &stack[sp - 1];
        if (frame->idx < frame->nsucc) {
            size_t next = frame->succ[frame->idx++];
            if (next == nslots) return E_FALLTHROUGH;
            if (color[next] == 0) {
                if (sp >= MAX_PROG_SLOTS) return E_INSN;
                color[next] = 1;
                rc = cfg_build_frame(next, code, nslots, &stack[sp]);
                if (rc != E_OK) return rc;
                ++sp;
            } else if (color[next] == 1) {
                return E_LOOP;
            }
        } else {
            color[frame->pc] = 2;
            --sp;
        }
    }
    return E_OK;
}

static int validate_program(const uint8_t *code, size_t raw_len,
                            const MapDef *maps, size_t map_count,
                            uint64_t *insn_count) {
    if (raw_len == 0 || (raw_len % 8u) != 0 ||
        raw_len > MAX_PROG_BYTES) {
        return E_INSN;
    }

    size_t nslots = raw_len / 8u;
    uint8_t second_slot[MAX_PROG_SLOTS];
    memset(second_slot, 0, sizeof(second_slot));

    /* First pass: decode every instruction and complete LD_IMM64 pairs. */
    for (size_t pc = 0; pc < nslots; ) {
        const uint8_t *p = code + pc * 8u;
        uint8_t op = p[0];
        uint8_t regs = p[1];
        uint8_t dst = (uint8_t)(regs & 0x0Fu);
        uint8_t src = (uint8_t)(regs >> 4);
        int16_t off = rd_i16(p + 2);
        int32_t imm = rd_i32(p + 4);

        if (op == 0x18) {
            if (pc + 1u >= nslots) return E_INSN;
            if (dst > 9) return E_REG;
            if (src > 1) return E_REG;
            if (off != 0) return E_INSN;

            const uint8_t *q = code + (pc + 1u) * 8u;
            if (q[0] != 0 || q[1] != 0 || rd_u16(q + 2) != 0) {
                return E_INSN;
            }
            int32_t high_imm = rd_i32(q + 4);
            if (src == 1) {
                if (high_imm != 0 || imm < 0) return E_INSN;
                if (map_find((MapDef *)maps, map_count, (uint32_t)imm) == NULL) {
                    return E_INSN;
                }
            }

            second_slot[pc + 1u] = 1;
            pc += 2u;
            continue;
        }

        int rc = check_plain_instruction(op, regs, dst, src, off, imm);
        if (rc != E_OK) return rc;
        ++pc;
    }

    /* Second pass: all jump targets are known after wide slots are marked. */
    for (size_t pc = 0; pc < nslots; ++pc) {
        if (second_slot[pc]) continue;
        const uint8_t *p = code + pc * 8u;
        uint8_t op = p[0];
        if (!is_jump_op(op)) continue;

        int target = jump_target(pc, rd_i16(p + 2), nslots);
        if (target < 0 || second_slot[target]) return E_JUMP;
    }

    int rc = cfg_validate(code, nslots);
    if (rc != E_OK) return rc;

    *insn_count = (uint64_t)nslots;
    return E_OK;
}

static int validate_map_definition(const uint8_t *raw, size_t len,
                                   MapDef *def) {
    if (len != 16u) return E_MAP;

    uint32_t map_type = rd_u32(raw);
    uint32_t key_size = rd_u32(raw + 4);
    uint32_t value_size = rd_u32(raw + 8);
    uint32_t max_entries = rd_u32(raw + 12);

    if (map_type != 1 && map_type != 2) return E_MAP;
    if (key_size < 1u || key_size > 256u) return E_MAP;
    if (value_size < 1u || value_size > 4096u) return E_MAP;
    if (max_entries < 1u || max_entries > 65536u) return E_MAP;
    if (map_type == 2 && key_size != 4u) return E_MAP;

    uint64_t slot_bytes = (uint64_t)key_size + (uint64_t)value_size;
    if (slot_bytes * (uint64_t)max_entries > 16u * 1024u * 1024u) {
        return E_MAP;
    }

    memset(def, 0, sizeof(*def));
    def->map_type = map_type;
    def->key_size = key_size;
    def->value_size = value_size;
    def->max_entries = max_entries;
    return E_OK;
}

static int map_keys_are_unique(const uint8_t *raw, uint32_t entry_count,
                               const MapDef *def) {
    if (entry_count == 0) return E_OK;

    size_t key_size = def->key_size;
    size_t record_size = (size_t)def->key_size + def->value_size;

    /* Keep load factor at or below 1/2; entry_count is bounded by 65536. */
    size_t capacity = 1;
    while (capacity < (size_t)entry_count * 2u) capacity <<= 1;

    uint64_t *hashes = (uint64_t *)calloc(capacity, sizeof(*hashes));
    uint32_t *owners = (uint32_t *)malloc(capacity * sizeof(*owners));
    uint8_t *used = (uint8_t *)calloc(capacity, sizeof(*used));
    if (hashes == NULL || owners == NULL || used == NULL) {
        free(hashes);
        free(owners);
        free(used);
        return E_IO;
    }

    int result = E_OK;
    for (uint32_t i = 0; i < entry_count; ++i) {
        const uint8_t *key = raw + 4u + (size_t)i * record_size;
        uint64_t fingerprint = fnv1a_update(FNV_OFFSET_64, key, key_size);
        size_t pos = (size_t)(fingerprint & (uint64_t)(capacity - 1u));

        while (used[pos]) {
            if (hashes[pos] == fingerprint) {
                uint32_t owner = owners[pos];
                const uint8_t *previous =
                    raw + 4u + (size_t)owner * record_size;
                if (memcmp(key, previous, key_size) == 0) {
                    result = E_MAP;
                    break;
                }
            }
            pos = (pos + 1u) & (capacity - 1u);
        }

        if (result != E_OK) break;
        used[pos] = 1;
        hashes[pos] = fingerprint;
        owners[pos] = i;
    }

    free(hashes);
    free(owners);
    free(used);
    return result;
}

static int validate_map_data(const uint8_t *raw, size_t len,
                             const MapDef *def) {
    if (len < 4u) return E_MAP;

    uint32_t entry_count = rd_u32(raw);
    if (entry_count > def->max_entries) return E_MAP;

    uint64_t record_size = (uint64_t)def->key_size +
                           (uint64_t)def->value_size;
    uint64_t expected_len = 4u + (uint64_t)entry_count * record_size;
    if ((uint64_t)len != expected_len) return E_MAP;

    for (uint32_t i = 0; i < entry_count; ++i) {
        const uint8_t *record = raw + 4u + (size_t)i * (size_t)record_size;
        if (def->map_type == 2) {
            uint32_t key = rd_u32(record);
            if (key >= def->max_entries) return E_MAP;
        }
    }

    return map_keys_are_unique(raw, entry_count, def);
}

static int verify_file(const char *path, int quiet,
                       uint64_t *out_raw_bytes) {
    FILE *fp = fopen(path, "rb");
    if (fp == NULL) {
        if (!quiet) emit_error(E_IO);
        return 1;
    }

    crc32_init();

    uint8_t header[HEADER_SIZE];
    int rc = read_exact(fp, header, sizeof(header));
    if (rc != E_OK) {
        fclose(fp);
        if (!quiet) emit_error(rc);
        return 1;
    }

    if (memcmp(header, EBPF_MAGIC, 8) != 0) rc = E_HEADER;
    uint32_t section_count = rd_u32(header + 8);
    uint32_t flags = rd_u32(header + 12);
    if (rc == E_OK && (section_count < 1u || section_count > MAX_SECTIONS ||
                       flags != 0u)) {
        rc = E_HEADER;
    }
    if (rc != E_OK) {
        fclose(fp);
        if (!quiet) emit_error(rc);
        return 1;
    }

    MapDef maps[MAX_SECTIONS];
    char names[MAX_SECTIONS][MAX_NAME_LEN + 1u];
    size_t map_count = 0;
    size_t name_count = 0;
    uint32_t prog_count = 0;
    uint64_t total_insns = 0;
    uint64_t total_raw = 0;
    uint64_t digest = FNV_OFFSET_64;
    uint8_t *raw = NULL;

    for (uint32_t section_index = 0;
         section_index < section_count; ++section_index) {
        uint8_t sh[SECTION_HEADER_SIZE];
        rc = read_exact(fp, sh, sizeof(sh));
        if (rc != E_OK) goto cleanup;

        uint8_t sec_type = sh[0];
        uint8_t codec = sh[1];
        uint16_t reserved = rd_u16(sh + 2);
        uint16_t name_len = rd_u16(sh + 4);
        uint32_t raw_len = rd_u32(sh + 6);
        uint32_t comp_len = rd_u32(sh + 10);
        uint32_t wanted_crc = rd_u32(sh + 14);
        uint32_t sec_id = rd_u32(sh + 18);

        if (sec_type < 1u || sec_type > 3u) { rc = E_SECTION; goto cleanup; }
        if (reserved != 0u) { rc = E_SECTION; goto cleanup; }
        if (codec > 1u) { rc = E_CODEC; goto cleanup; }
        if (codec == 1u && sec_type != 3u) { rc = E_CODEC; goto cleanup; }
        if (name_len < 1u || name_len > MAX_NAME_LEN) {
            rc = E_NAME; goto cleanup;
        }

        char name[MAX_NAME_LEN + 1u];
        rc = read_exact(fp, name, name_len);
        if (rc != E_OK) goto cleanup;
        name[name_len] = '\0';

        if (!section_name_valid(name, name_len)) {
            rc = E_NAME; goto cleanup;
        }
        if (section_name_exists(names, name_count, name)) {
            rc = E_DUP; goto cleanup;
        }
        memcpy(names[name_count], name, (size_t)name_len + 1u);
        ++name_count;

        if (raw_len > SECTION_RAW_LIMIT ||
            total_raw + (uint64_t)raw_len > PACKAGE_RAW_LIMIT) {
            rc = E_BOMB; goto cleanup;
        }
        if (codec == 0u && raw_len != comp_len) {
            rc = E_SECTION; goto cleanup;
        }

        MapDef *referenced_map = NULL;
        if (sec_type == 1u) {
            if (sec_id != 0u) { rc = E_SECTION; goto cleanup; }
        } else if (sec_type == 2u) {
            if (sec_id < 1u || sec_id > 65535u) {
                rc = E_SECTION; goto cleanup;
            }
            if (map_find(maps, map_count, sec_id) != NULL) {
                rc = E_DUP; goto cleanup;
            }
        } else {
            referenced_map = map_find(maps, map_count, sec_id);
            if (referenced_map == NULL) { rc = E_SECTION; goto cleanup; }
            if (referenced_map->initialized) { rc = E_DUP; goto cleanup; }
        }

        if (sec_type == 1u &&
            (raw_len < 8u || raw_len > MAX_PROG_BYTES ||
             (raw_len & 7u) != 0u)) {
            rc = E_INSN; goto cleanup;
        }

        raw = (uint8_t *)malloc(raw_len != 0u ? raw_len : 1u);
        if (raw == NULL) { rc = E_IO; goto cleanup; }

        if (codec == 0u) {
            rc = read_exact(fp, raw, raw_len);
            if (rc != E_OK) goto cleanup;
        } else {
            rc = lz77_decode(fp, comp_len, raw, raw_len);
            if (rc != E_OK) goto cleanup;
        }

        if (crc32_calc(raw, raw_len) != wanted_crc) {
            rc = E_CRC; goto cleanup;
        }

        digest = fnv1a_update(digest, raw, raw_len);
        total_raw += raw_len;

        if (sec_type == 1u) {
            uint64_t insn_count = 0;
            rc = validate_program(raw, raw_len, maps, map_count,
                                  &insn_count);
            if (rc != E_OK) goto cleanup;
            ++prog_count;
            total_insns += insn_count;
        } else if (sec_type == 2u) {
            MapDef definition;
            rc = validate_map_definition(raw, raw_len, &definition);
            if (rc != E_OK) goto cleanup;
            definition.id = sec_id;
            definition.initialized = 0;
            maps[map_count++] = definition;
        } else {
            rc = validate_map_data(raw, raw_len, referenced_map);
            if (rc != E_OK) goto cleanup;
            referenced_map->initialized = 1;
        }

        free(raw);
        raw = NULL;
    }

    int trailing = fgetc(fp);
    if (trailing != EOF) {
        rc = E_TRAILING;
        goto cleanup;
    }
    if (ferror(fp)) {
        rc = E_IO;
        goto cleanup;
    }

    if (prog_count == 0u) {
        rc = E_SECTION;
        goto cleanup;
    }

    if (out_raw_bytes != NULL) *out_raw_bytes = total_raw;
    if (!quiet) {
        printf("{\"ok\":true,\"sections\":%u,\"progs\":%u,\"maps\":%zu,"
               "\"insns\":%llu,\"raw_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               section_count, prog_count, map_count,
               (unsigned long long)total_insns,
               (unsigned long long)total_raw,
               (unsigned long long)digest);
    }
    rc = E_OK;

cleanup:
    free(raw);
    fclose(fp);
    if (rc != E_OK) {
        if (!quiet) emit_error(rc);
        return 1;
    }
    return 0;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static size_t lz77_encode_array_chunk(const uint8_t *raw, size_t n,
                                      uint8_t *out) {
    size_t ip = 0, op = 0;
    while (ip < n) {
        if (ip >= 504 && n - ip >= 3) {
            size_t max_m = n - ip;
            if (max_m > 130) max_m = 130;
            size_t m = 0;
            while (m < max_m && raw[ip + m] == raw[ip - 504 + m]) m++;
            if (m >= 3) {
                out[op++] = (uint8_t)(0x80u | (uint8_t)(m - 3));
                out[op++] = (uint8_t)(504 >> 8);
                out[op++] = (uint8_t)(504 & 0xFF);
                ip += m;
                continue;
            }
        }
        size_t lit = 1;
        while (lit < 128 && ip + lit < n) {
            if (ip + lit >= 504 && n - (ip + lit) >= 3 &&
                raw[ip + lit] == raw[ip + lit - 504] &&
                raw[ip + lit + 1] == raw[ip + lit + 1 - 504] &&
                raw[ip + lit + 2] == raw[ip + lit + 2 - 504]) {
                break;
            }
            lit++;
        }
        out[op++] = (uint8_t)(lit - 1);
        memcpy(out + op, raw + ip, lit);
        op += lit;
        ip += lit;
    }
    return op;
}

static int run_bench(void) {
    const char *path = ".bench_tmp.ebpf";
    FILE *fp = fopen(path, "wb");
    if (fp == NULL) return 1;

    crc32_init();

    const uint32_t pairs = 9;
    const uint32_t section_count = 1 + pairs * 2;
    uint8_t hdr[16] = {'E', 'B', 'P', 'F', '0', '1', 0, 0};
    wr_u32(hdr + 8, section_count);
    wr_u32(hdr + 12, 0);
    if (fwrite(hdr, 1, sizeof(hdr), fp) != sizeof(hdr)) {
        fclose(fp);
        return 1;
    }

    /* One valid PROG section: MOV64_IMM R0, 0; EXIT. */
    uint8_t prog[16] = {
        0xB7, 0x00, 0, 0, 0, 0, 0, 0,
        0x95, 0x00, 0, 0, 0, 0, 0, 0
    };
    uint8_t sh[SECTION_HEADER_SIZE];
    memset(sh, 0, sizeof(sh));
    sh[0] = 1;
    sh[1] = 0;
    wr_u16(sh + 4, 4);
    wr_u32(sh + 6, sizeof(prog));
    wr_u32(sh + 10, sizeof(prog));
    wr_u32(sh + 14, crc32_calc(prog, sizeof(prog)));
    wr_u32(sh + 18, 0);
    fwrite(sh, 1, sizeof(sh), fp);
    fwrite("main", 1, 4, fp);
    fwrite(prog, 1, sizeof(prog), fp);

    const uint32_t entries = 8000;
    const uint32_t rec_sz = 504;
    size_t raw_len = 4u + (size_t)entries * rec_sz;
    uint8_t *raw = (uint8_t *)malloc(raw_len);
    uint8_t *comp = (uint8_t *)malloc(raw_len + 65536u);
    if (raw == NULL || comp == NULL) {
        free(raw);
        free(comp);
        fclose(fp);
        return 1;
    }
    wr_u32(raw, entries);
    for (uint32_t e = 0; e < entries; ++e) {
        uint8_t *p = raw + 4u + (size_t)e * rec_sz;
        wr_u32(p, e);
        memset(p + 4, (int)('A' + (e & 15u)), 500);
    }
    uint32_t raw_crc = crc32_calc(raw, raw_len);
    size_t comp_len = lz77_encode_array_chunk(raw, raw_len, comp);

    for (uint32_t i = 0; i < pairs; ++i) {
        uint32_t mid = i + 1;
        uint8_t mdef[16];
        wr_u32(mdef + 0, 2);
        wr_u32(mdef + 4, 4);
        wr_u32(mdef + 8, 500);
        wr_u32(mdef + 12, entries);

        char mname[16];
        int mn = snprintf(mname, sizeof(mname), "map_%u", mid);
        if (mn <= 0 || (size_t)mn >= sizeof(mname)) {
            free(raw); free(comp); fclose(fp); return 1;
        }

        memset(sh, 0, sizeof(sh));
        sh[0] = 2;
        sh[1] = 0;
        wr_u16(sh + 4, (uint16_t)mn);
        wr_u32(sh + 6, sizeof(mdef));
        wr_u32(sh + 10, sizeof(mdef));
        wr_u32(sh + 14, crc32_calc(mdef, sizeof(mdef)));
        wr_u32(sh + 18, mid);
        fwrite(sh, 1, sizeof(sh), fp);
        fwrite(mname, 1, (size_t)mn, fp);
        fwrite(mdef, 1, sizeof(mdef), fp);

        int use_lz = (i >= 5);
        char dname[16];
        int dn = snprintf(dname, sizeof(dname), "zdat_%u", mid);
        if (dn <= 0 || (size_t)dn >= sizeof(dname)) {
            free(raw); free(comp); fclose(fp); return 1;
        }

        memset(sh, 0, sizeof(sh));
        sh[0] = 3;
        sh[1] = (uint8_t)(use_lz ? 1 : 0);
        wr_u16(sh + 4, (uint16_t)dn);
        wr_u32(sh + 6, (uint32_t)raw_len);
        wr_u32(sh + 10, (uint32_t)(use_lz ? comp_len : raw_len));
        wr_u32(sh + 14, raw_crc);
        wr_u32(sh + 18, mid);
        fwrite(sh, 1, sizeof(sh), fp);
        fwrite(dname, 1, (size_t)dn, fp);
        fwrite(use_lz ? comp : raw, 1,
               use_lz ? comp_len : raw_len, fp);
    }

    free(raw);
    free(comp);
    if (fclose(fp) != 0) return 1;

    double t0 = now_sec();
    uint64_t got_raw = 0;
    int rc = verify_file(path, 1, &got_raw);
    double dt = now_sec() - t0;
    remove(path);

    if (rc != 0) {
        printf("{\"ok\":false,\"error\":\"BENCH_FAIL\"}\n");
        return 1;
    }

    double mib_s = ((double)got_raw / (1024.0 * 1024.0)) /
                  (dt > 1e-9 ? dt : 1e-9);
    printf("{\"ok\":true,\"raw_bytes\":%llu,\"elapsed_s\":%.4f,"
           "\"mib_per_s\":%.2f}\n",
           (unsigned long long)got_raw, dt, mib_s);
    return 0;
}

int main(int argc, char **argv) {
    crc32_init();
    if (argc == 2 && strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    if (argc == 3 && strcmp(argv[1], "verify") == 0) {
        return verify_file(argv[2], 0, NULL);
    }
    fprintf(stderr, "usage: %s verify <file> | bench\n", argv[0]);
    return 2;
}
