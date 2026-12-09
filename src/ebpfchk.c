#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint32_t rd_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint16_t rd_u16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}
static void wr_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF); p[3] = (uint8_t)((v >> 24) & 0xFF);
}
static void wr_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFF); p[1] = (uint8_t)((v >> 8) & 0xFF);
}

#define MAX_SECTIONS 1024u
#define MAX_NAME_LEN 64u
#define SEC_RAW_MAX (4u * 1024u * 1024u)
#define TOTAL_RAW_MAX (64ull * 1024ull * 1024ull)
#define MAP_MEM_MAX (16ull * 1024ull * 1024ull)
#define MAX_INSNS 4096u
#define STACK_DEPTH 512
#define LZ_DIST_MAX 32768u

static int16_t rd_i16(const uint8_t *p) { return (int16_t)rd_u16(p); }
static int32_t rd_i32(const uint8_t *p) { return (int32_t)rd_u32(p); }

static uint32_t crc_tab[256];
static void crc_init(void) {
    static int done = 0;
    if (done) return;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int b = 0; b < 8; b++) c = (c & 1u) ? ((c >> 1) ^ 0xEDB88320u) : (c >> 1);
        crc_tab[i] = c;
    }
    done = 1;
}
static uint32_t crc32_fast(const uint8_t *p, size_t n) {
    uint32_t c = 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++) c = crc_tab[(c ^ p[i]) & 0xFFu] ^ (c >> 8);
    return c ^ 0xFFFFFFFFu;
}

static uint64_t fnv1a_update(uint64_t h, const uint8_t *buf, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)buf[i];
        h *= 0x100000001B3ULL;
    }
    return h;
}

typedef struct {
    FILE *fp;
    uint64_t left;   /* compressed bytes not yet fetched from file */
    size_t len, pos; /* buffered window */
    uint8_t buf[65536];
} CompReader;

static void cr_setup(CompReader *cr, FILE *fp, uint64_t left) {
    cr->fp = fp;
    cr->left = left;
    cr->len = 0;
    cr->pos = 0;
}
/* 1 = byte read, 0 = clean end of input, -1 = truncated read */
static int cr_get(CompReader *cr, uint8_t *out) {
    if (cr->pos == cr->len) {
        if (cr->left == 0) return 0;
        size_t want = cr->left < sizeof(cr->buf) ? (size_t)cr->left : sizeof(cr->buf);
        size_t got = fread(cr->buf, 1, want, cr->fp);
        if (got == 0) return -1;
        cr->len = got;
        cr->pos = 0;
        cr->left -= got;
    }
    *out = cr->buf[cr->pos++];
    return 1;
}
/* 0 = ok, -1 = input exhausted mid-read */
static int cr_read(CompReader *cr, uint8_t *dst, size_t n) {
    while (n > 0) {
        if (cr->pos == cr->len) {
            if (cr->left == 0) return -1;
            size_t want = cr->left < sizeof(cr->buf) ? (size_t)cr->left : sizeof(cr->buf);
            size_t got = fread(cr->buf, 1, want, cr->fp);
            if (got == 0) return -1;
            cr->len = got;
            cr->pos = 0;
            cr->left -= got;
        }
        size_t avail = cr->len - cr->pos;
        size_t take = n < avail ? n : avail;
        memcpy(dst, cr->buf + cr->pos, take);
        cr->pos += take;
        dst += take;
        n -= take;
    }
    return 0;
}

static const char *lz77_decode_stream(CompReader *cr, uint8_t *out, size_t raw_len) {
    size_t op = 0;
    while (op < raw_len) {
        uint8_t tok;
        int r = cr_get(cr, &tok);
        if (r < 0) return "BAD_BITSTREAM"; /* truncated input */
        if (r == 0) break;                /* clean end, output short */
        if (tok < 0x80) {
            size_t lit = (size_t)(tok & 0x7Fu) + 1;
            if (lit > raw_len - op) return "BOMB_LIMIT";
            if (cr_read(cr, out + op, lit) != 0) return "BAD_BITSTREAM";
            op += lit;
        } else {
            size_t len = (size_t)(tok & 0x7Fu) + 3;
            uint8_t hi, lo;
            if (cr_get(cr, &hi) != 1 || cr_get(cr, &lo) != 1) return "BAD_BITSTREAM";
            size_t dist = ((size_t)hi << 8) | (size_t)lo;
            if (dist == 0 || dist > LZ_DIST_MAX || dist > op) return "BAD_BITSTREAM";
            if (len > raw_len - op) return "BOMB_LIMIT";
            if (dist >= 8) {
                size_t k = 0;
                for (; k + 8 <= len; k += 8) memcpy(out + op + k, out + op + k - dist, 8);
                for (; k < len; k++) out[op + k] = out[op + k - dist];
            } else {
                for (size_t k = 0; k < len; k++) out[op + k] = out[op + k - dist];
            }
            op += len;
        }
    }
    if (op != raw_len) return "SIZE_MISMATCH";
    if (cr->left != 0 || cr->pos != cr->len) return "BAD_BITSTREAM"; /* unconsumed input */
    return NULL;
}

/* ---------- map registry ---------- */
typedef struct {
    uint32_t id;
    uint32_t map_type;
    uint32_t key_size;
    uint32_t value_size;
    uint32_t max_entries;
    int initialized;
} MapDef;

static MapDef *map_find_mut(MapDef *maps, size_t n, uint32_t id) {
    for (size_t i = 0; i < n; i++) if (maps[i].id == id) return &maps[i];
    return NULL;
}
static const MapDef *map_find(const MapDef *maps, size_t n, uint32_t id) {
    for (size_t i = 0; i < n; i++) if (maps[i].id == id) return &maps[i];
    return NULL;
}

static const char *validate_mapdef(const uint8_t *raw, uint32_t raw_len, MapDef *out) {
    if (raw_len != 16) return "BAD_MAP";
    uint32_t type = rd_u32(raw);
    uint32_t ksz = rd_u32(raw + 4);
    uint32_t vsz = rd_u32(raw + 8);
    uint32_t maxent = rd_u32(raw + 12);
    if (type != 1 && type != 2) return "BAD_MAP";
    if (ksz < 1 || ksz > 256) return "BAD_MAP";
    if (type == 2 && ksz != 4) return "BAD_MAP";
    if (vsz < 1 || vsz > 4096) return "BAD_MAP";
    if (maxent < 1 || maxent > 65536) return "BAD_MAP";
    if ((uint64_t)(ksz + vsz) * (uint64_t)maxent > MAP_MEM_MAX) return "BAD_MAP";
    out->map_type = type;
    out->key_size = ksz;
    out->value_size = vsz;
    out->max_entries = maxent;
    return NULL;
}

static size_t g_key_len;
static int key_ptr_cmp(const void *a, const void *b) {
    const uint8_t *pa = *(const uint8_t *const *)a;
    const uint8_t *pb = *(const uint8_t *const *)b;
    return memcmp(pa, pb, g_key_len);
}

static const char *validate_zmap(const uint8_t *raw, uint32_t raw_len, const MapDef *m) {
    if (raw_len < 4) return "BAD_MAP";
    uint32_t cnt = rd_u32(raw);
    uint64_t rec = (uint64_t)m->key_size + (uint64_t)m->value_size;
    if (cnt > m->max_entries) return "BAD_MAP";
    if ((uint64_t)raw_len != 4ull + (uint64_t)cnt * rec) return "BAD_MAP";
    const uint8_t *base = raw + 4;
    if (m->map_type == 2) { /* ARRAY: 4-byte LE key must be < max_entries */
        for (uint32_t i = 0; i < cnt; i++) {
            if (rd_u32(base + (uint64_t)i * rec) >= m->max_entries) return "BAD_MAP";
        }
    }
    if (cnt > 1) {
        const uint8_t **ptrs = (const uint8_t **)malloc((size_t)cnt * sizeof(*ptrs));
        if (!ptrs) return "IO_ERROR";
        for (uint32_t i = 0; i < cnt; i++) ptrs[i] = base + (uint64_t)i * rec;
        g_key_len = m->key_size;
        qsort(ptrs, cnt, sizeof(*ptrs), key_ptr_cmp);
        const char *err = NULL;
        for (uint32_t i = 1; i < cnt; i++) {
            if (memcmp(ptrs[i - 1], ptrs[i], m->key_size) == 0) { err = "BAD_MAP"; break; }
        }
        free(ptrs);
        if (err) return err;
    }
    return NULL;
}

/* ---------- bytecode validation ---------- */
static int alu64_imm_op(uint8_t op) {
    switch (op) {
    case 0x07: case 0x17: case 0x27: case 0x37: case 0x47: case 0x57:
    case 0x67: case 0x77: case 0x97: case 0xA7: case 0xB7:
        return 1;
    default:
        return 0;
    }
}
static int alu64_reg_op(uint8_t op) {
    switch (op) {
    case 0x0F: case 0x1F: case 0x2F: case 0x3F: case 0x4F: case 0x5F:
    case 0x6F: case 0x7F: case 0x9F: case 0xAF: case 0xBF:
        return 1;
    default:
        return 0;
    }
}
static int jmp_imm_op(uint8_t op) {
    return op == 0x15 || op == 0x25 || op == 0x35 || op == 0x55;
}
static int jmp_reg_op(uint8_t op) {
    return op == 0x1D || op == 0x2D || op == 0x3D || op == 0x5D;
}

static const char *validate_prog(const uint8_t *raw, uint32_t n, const MapDef *maps, size_t nmaps) {
    uint8_t second[MAX_INSNS];
    memset(second, 0, n);

    /* pass A: LD_IMM64 wide-immediate pairs (also marks second slots) */
    for (uint32_t pc = 0; pc < n; pc++) {
        if (second[pc]) continue;
        const uint8_t *ins = raw + (size_t)pc * 8;
        if (ins[0] != 0x18) continue;
        uint8_t dst = ins[1] & 0x0F;
        uint8_t src = ins[1] >> 4;
        int16_t off = rd_i16(ins + 2);
        int32_t imm = rd_i32(ins + 4);
        if (dst > 9) return "BAD_REG";
        if (src > 1) return "BAD_INSN";
        if (off != 0) return "BAD_INSN";
        if (pc + 1 >= n) return "BAD_INSN"; /* incomplete wide load */
        const uint8_t *s2 = ins + 8;
        if (s2[0] != 0 || s2[1] != 0 || rd_i16(s2 + 2) != 0) return "BAD_INSN";
        if (src == 1) {
            if (rd_i32(s2 + 4) != 0) return "BAD_INSN";
            if (imm < 1 || !map_find(maps, nmaps, (uint32_t)imm)) return "BAD_INSN";
        }
        second[pc + 1] = 1;
    }

    /* pass B: all remaining instructions */
    for (uint32_t pc = 0; pc < n; pc++) {
        if (second[pc]) continue;
        const uint8_t *ins = raw + (size_t)pc * 8;
        uint8_t op = ins[0];
        uint8_t regs = ins[1];
        uint8_t dst = regs & 0x0F;
        uint8_t src = regs >> 4;
        int16_t off = rd_i16(ins + 2);
        int32_t imm = rd_i32(ins + 4);
        if (op == 0x18) continue; /* handled in pass A */
        if (alu64_imm_op(op)) {
            if (dst > 9) return "BAD_REG";
            if (src != 0 || off != 0) return "BAD_INSN";
            if ((op == 0x37 || op == 0x97) && imm == 0) return "DIV_BY_ZERO";
            if ((op == 0x67 || op == 0x77) && (imm < 0 || imm >= 64)) return "BAD_INSN";
        } else if (alu64_reg_op(op)) {
            if (dst > 9 || src > 10) return "BAD_REG";
            if (off != 0 || imm != 0) return "BAD_INSN";
        } else if (op == 0x79 || op == 0x61) { /* LDX_MEM u64/u32 */
            int w = (op == 0x79) ? 8 : 4;
            if (dst > 9 || src > 10) return "BAD_REG";
            if (imm != 0) return "BAD_INSN";
            if (src == 10 && (off < -STACK_DEPTH || off > -w || (off % w) != 0)) return "BAD_STACK";
        } else if (op == 0x7B || op == 0x63) { /* STX_MEM u64/u32 */
            int w = (op == 0x7B) ? 8 : 4;
            if (dst > 10 || src > 10) return "BAD_REG";
            if (imm != 0) return "BAD_INSN";
            if (dst == 10 && (off < -STACK_DEPTH || off > -w || (off % w) != 0)) return "BAD_STACK";
        } else if (op == 0x05) { /* JA */
            if (regs != 0 || imm != 0) return "BAD_INSN";
            int64_t t = (int64_t)pc + 1 + off;
            if (t < 0 || t >= (int64_t)n || second[t]) return "BAD_JUMP";
        } else if (jmp_imm_op(op)) {
            if (dst > 10) return "BAD_REG";
            if (src != 0) return "BAD_INSN";
            int64_t t = (int64_t)pc + 1 + off;
            if (t < 0 || t >= (int64_t)n || second[t]) return "BAD_JUMP";
        } else if (jmp_reg_op(op)) {
            if (dst > 10 || src > 10) return "BAD_REG";
            if (imm != 0) return "BAD_INSN";
            int64_t t = (int64_t)pc + 1 + off;
            if (t < 0 || t >= (int64_t)n || second[t]) return "BAD_JUMP";
        } else if (op == 0x85) { /* CALL */
            if (regs != 0 || off != 0) return "BAD_INSN";
            switch (imm) {
            case 1: case 2: case 3: case 5: case 6: case 12: case 14:
                break;
            default:
                return "BAD_HELPER";
            }
        } else if (op == 0x95) { /* EXIT */
            if (regs != 0 || off != 0 || imm != 0) return "BAD_INSN";
        } else {
            return "BAD_INSN";
        }
    }

    /* pass C: control flow from pc=0 -- no reachable cycle, no fall off the end */
    uint8_t state[MAX_INSNS], ei[MAX_INSNS];
    uint32_t stk[MAX_INSNS];
    memset(state, 0, n);
    memset(ei, 0, n);
    uint32_t sp = 0;
    state[0] = 1;
    stk[sp++] = 0;
    while (sp > 0) {
        uint32_t pc = stk[sp - 1];
        uint8_t op = raw[(size_t)pc * 8];
        uint32_t succ[2] = {0, 0};
        int ne;
        if (op == 0x95) {
            ne = 0;
        } else if (op == 0x05) {
            succ[0] = (uint32_t)((int64_t)pc + 1 + rd_i16(raw + (size_t)pc * 8 + 2));
            ne = 1;
        } else if (jmp_imm_op(op) || jmp_reg_op(op)) {
            succ[0] = pc + 1;
            succ[1] = (uint32_t)((int64_t)pc + 1 + rd_i16(raw + (size_t)pc * 8 + 2));
            ne = 2;
        } else if (op == 0x18) {
            succ[0] = pc + 2;
            ne = 1;
        } else {
            succ[0] = pc + 1;
            ne = 1;
        }
        if (ei[pc] >= (uint8_t)ne) {
            state[pc] = 2;
            sp--;
            continue;
        }
        uint32_t s = succ[ei[pc]++];
        if (s >= n) return "FALLTHROUGH_EXIT";
        if (state[s] == 1) return "LOOP_DETECTED";
        if (state[s] == 0) {
            state[s] = 1;
            stk[sp++] = s;
        }
    }
    return NULL;
}

static int name_char_ok(uint8_t c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') ||
           c == '_' || c == '.' || c == '-';
}

static int verify_file(const char *path, int quiet, uint64_t *out_raw_bytes) {
    const char *err = NULL;
    FILE *fp = NULL;
    uint8_t *buf = NULL;
    char(*names)[MAX_NAME_LEN + 1] = NULL;
    MapDef *maps = NULL;
    uint32_t sec_cnt = 0, progs = 0;
    uint64_t total_insns = 0, total_raw = 0;
    uint64_t digest = 0xCBF29CE484222325ULL;

    crc_init();
    fp = fopen(path, "rb");
    if (!fp) { err = "IO_ERROR"; goto done; }
    long fsz = -1;
    if (fseek(fp, 0, SEEK_END) == 0) {
        fsz = ftell(fp);
        if (fsz < 0 || fseek(fp, 0, SEEK_SET) != 0) fsz = -1;
    }
    uint8_t hdr[16];
    if (fread(hdr, 1, 16, fp) != 16) { err = "TRUNCATED"; goto done; }
    if (memcmp(hdr, "EBPF01\0\0", 8) != 0) { err = "BAD_HEADER"; goto done; }
    sec_cnt = rd_u32(hdr + 8);
    if (sec_cnt < 1 || sec_cnt > MAX_SECTIONS) { err = "BAD_HEADER"; goto done; }
    if (rd_u32(hdr + 12) != 0) { err = "BAD_HEADER"; goto done; }

    buf = (uint8_t *)malloc(SEC_RAW_MAX);
    names = (char(*)[MAX_NAME_LEN + 1])calloc(sec_cnt, sizeof(*names));
    maps = (MapDef *)calloc(sec_cnt, sizeof(*maps));
    if (!buf || !names || !maps) { err = "IO_ERROR"; goto done; }

    uint64_t pos = 16;
    uint32_t nnames = 0, nmaps = 0;
    for (uint32_t i = 0; i < sec_cnt; i++) {
        uint8_t sh[22];
        if ((fsz >= 0 && pos + 22 > (uint64_t)fsz) || fread(sh, 1, 22, fp) != 22) {
            err = "TRUNCATED"; goto done;
        }
        pos += 22;
        uint8_t stype = sh[0];
        uint8_t codec = sh[1];
        uint16_t reserved = rd_u16(sh + 2);
        uint16_t nlen = rd_u16(sh + 4);
        uint32_t raw_len = rd_u32(sh + 6);
        uint32_t comp_len = rd_u32(sh + 10);
        uint32_t want_crc = rd_u32(sh + 14);
        uint32_t sec_id = rd_u32(sh + 18);

        if (stype < 1 || stype > 3) { err = "BAD_SECTION"; goto done; }
        if (codec > 1 || (codec == 1 && stype != 3)) { err = "BAD_CODEC"; goto done; }
        if (reserved != 0) { err = "BAD_SECTION"; goto done; }
        if (nlen < 1 || nlen > MAX_NAME_LEN) { err = "BAD_NAME"; goto done; }
        if (fsz >= 0 && pos + nlen > (uint64_t)fsz) { err = "TRUNCATED"; goto done; }
        char name[MAX_NAME_LEN + 1];
        if (fread(name, 1, nlen, fp) != nlen) { err = "TRUNCATED"; goto done; }
        pos += nlen;
        name[nlen] = '\0';
        int bad_name = 0;
        for (uint16_t k = 0; k < nlen; k++)
            if (!name_char_ok((uint8_t)name[k])) { bad_name = 1; break; }
        for (uint16_t k = 0; k + 1 < nlen; k++)
            if (name[k] == '.' && name[k + 1] == '.') { bad_name = 1; break; }
        if (bad_name) { err = "BAD_NAME"; goto done; }
        int dup = 0;
        for (uint32_t k = 0; k < nnames; k++)
            if (strcmp(names[k], name) == 0) { dup = 1; break; }
        if (dup) { err = "DUP_SECTION"; goto done; }
        memcpy(names[nnames], name, (size_t)nlen + 1);
        nnames++;

        if (raw_len > SEC_RAW_MAX) { err = "BOMB_LIMIT"; goto done; }
        if (total_raw + (uint64_t)raw_len > TOTAL_RAW_MAX) { err = "BOMB_LIMIT"; goto done; }
        if (codec == 0 && comp_len != raw_len) { err = "BAD_SECTION"; goto done; }
        if (fsz >= 0 && pos + comp_len > (uint64_t)fsz) { err = "TRUNCATED"; goto done; }

        if (stype == 1 && sec_id != 0) { err = "BAD_SECTION"; goto done; }
        if (stype == 2) {
            if (sec_id < 1 || sec_id > 65535) { err = "BAD_MAP"; goto done; }
            if (map_find_mut(maps, nmaps, sec_id)) { err = "BAD_MAP"; goto done; }
        }
        MapDef *zm = NULL;
        if (stype == 3) {
            zm = map_find_mut(maps, nmaps, sec_id);
            if (!zm || zm->initialized) { err = "BAD_MAP"; goto done; }
        }

        if (codec == 0) {
            if (fread(buf, 1, raw_len, fp) != raw_len) { err = "TRUNCATED"; goto done; }
        } else {
            CompReader cr;
            cr_setup(&cr, fp, comp_len);
            err = lz77_decode_stream(&cr, buf, raw_len);
            if (err) goto done;
        }
        pos += comp_len;

        if (crc32_fast(buf, raw_len) != want_crc) { err = "CRC_MISMATCH"; goto done; }

        if (stype == 1) {
            if (raw_len == 0 || (raw_len % 8) != 0) { err = "BAD_INSN"; goto done; }
            uint32_t ninsn = raw_len / 8;
            if (ninsn > MAX_INSNS) { err = "BAD_INSN"; goto done; }
            err = validate_prog(buf, ninsn, maps, nmaps);
            if (err) goto done;
            progs++;
            total_insns += ninsn;
        } else if (stype == 2) {
            MapDef m;
            err = validate_mapdef(buf, raw_len, &m);
            if (err) goto done;
            m.id = sec_id;
            m.initialized = 0;
            maps[nmaps++] = m;
        } else {
            err = validate_zmap(buf, raw_len, zm);
            if (err) goto done;
            zm->initialized = 1;
        }
        digest = fnv1a_update(digest, buf, raw_len);
        total_raw += raw_len;
    }
    if (fgetc(fp) != EOF) { err = "TRAILING_DATA"; goto done; }
    if (progs == 0) { err = "BAD_HEADER"; goto done; }

done:
    free(buf);
    free(names);
    free(maps);
    if (fp) fclose(fp);
    if (err) {
        if (!quiet) printf("{\"ok\":false,\"error\":\"%s\"}\n", err);
        return 1;
    }
    if (out_raw_bytes) *out_raw_bytes = total_raw;
    if (!quiet) {
        printf("{\"ok\":true,\"sections\":%u,\"progs\":%u,\"maps\":%u,\"insns\":%llu,\"raw_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               sec_cnt, progs, nmaps, (unsigned long long)total_insns, (unsigned long long)total_raw,
               (unsigned long long)digest);
    }
    return 0;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static size_t lz77_encode_array_chunk(const uint8_t *raw, size_t n, uint8_t *out) {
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
    crc_init();
    const char *path = ".bench_tmp.ebpf";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    const uint32_t pairs = 9;
    const uint32_t sec_cnt = 1 + pairs * 2;
    uint8_t hdr[16] = {'E','B','P','F','0','1',0,0};
    wr_u32(hdr + 8, sec_cnt);
    wr_u32(hdr + 12, 0);
    fwrite(hdr, 1, 16, fp);

    /* 1 valid PROG section: MOV64_IMM R0, 0; EXIT */
    uint8_t prog[16] = {0xB7, 0x00, 0, 0, 0, 0, 0, 0, 0x95, 0x00, 0, 0, 0, 0, 0, 0};
    uint8_t sh[22];
    memset(sh, 0, sizeof(sh));
    sh[0] = 1; sh[1] = 0; wr_u16(sh + 4, 4); wr_u32(sh + 6, 16); wr_u32(sh + 10, 16);
    wr_u32(sh + 14, crc32_fast(prog, 16)); wr_u32(sh + 18, 0);
    fwrite(sh, 1, 22, fp);
    fwrite("main", 1, 4, fp);
    fwrite(prog, 1, 16, fp);

    const uint32_t entries = 8000;
    const uint32_t rec_sz = 504;
    const uint32_t raw_len = 4 + entries * rec_sz;
    uint8_t *raw = (uint8_t *)malloc(raw_len);
    uint8_t *comp = (uint8_t *)malloc(raw_len + 65536);
    if (!raw || !comp) { free(raw); free(comp); fclose(fp); return 1; }
    wr_u32(raw, entries);
    for (uint32_t e = 0; e < entries; e++) {
        uint8_t *p = raw + 4 + (size_t)e * rec_sz;
        wr_u32(p, e);
        memset(p + 4, (int)('A' + (e & 15)), 500);
    }
    uint32_t raw_crc = crc32_fast(raw, raw_len);
    size_t comp_len = lz77_encode_array_chunk(raw, raw_len, comp);

    for (uint32_t i = 0; i < pairs; i++) {
        uint32_t mid = i + 1;
        uint8_t mdef[16];
        wr_u32(mdef + 0, 2); wr_u32(mdef + 4, 4); wr_u32(mdef + 8, 500); wr_u32(mdef + 12, entries);
        char mname[16];
        int mn = snprintf(mname, sizeof(mname), "map_%u", mid);
        memset(sh, 0, sizeof(sh));
        sh[0] = 2; sh[1] = 0; wr_u16(sh + 4, (uint16_t)mn); wr_u32(sh + 6, 16); wr_u32(sh + 10, 16);
        wr_u32(sh + 14, crc32_fast(mdef, 16)); wr_u32(sh + 18, mid);
        fwrite(sh, 1, 22, fp);
        fwrite(mname, 1, (size_t)mn, fp);
        fwrite(mdef, 1, 16, fp);

        int use_lz = (i >= 5);
        char dname[16];
        int dn = snprintf(dname, sizeof(dname), "zdat_%u", mid);
        memset(sh, 0, sizeof(sh));
        sh[0] = 3; sh[1] = (uint8_t)(use_lz ? 1 : 0); wr_u16(sh + 4, (uint16_t)dn);
        wr_u32(sh + 6, raw_len); wr_u32(sh + 10, (uint32_t)(use_lz ? comp_len : raw_len));
        wr_u32(sh + 14, raw_crc); wr_u32(sh + 18, mid);
        fwrite(sh, 1, 22, fp);
        fwrite(dname, 1, (size_t)dn, fp);
        fwrite(use_lz ? comp : raw, 1, use_lz ? comp_len : raw_len, fp);
    }
    free(raw);
    free(comp);
    fclose(fp);

    double t0 = now_sec();
    uint64_t got_raw = 0;
    int rc = verify_file(path, 1, &got_raw);
    double dt = now_sec() - t0;
    remove(path);
    if (rc != 0) {
        printf("{\"ok\":false,\"error\":\"BENCH_FAIL\"}\n");
        return 1;
    }
    double mib_s = ((double)got_raw / (1024.0 * 1024.0)) / (dt > 1e-9 ? dt : 1e-9);
    printf("{\"ok\":true,\"raw_bytes\":%llu,\"elapsed_s\":%.4f,\"mib_per_s\":%.2f}\n",
           (unsigned long long)got_raw, dt, mib_s);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    if (argc == 3 && strcmp(argv[1], "verify") == 0) {
        return verify_file(argv[2], 0, NULL);
    }
    fprintf(stderr, "usage: %s verify <file> | bench\n", argv[0]);
    return 2;
}
