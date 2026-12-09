/*
 * msgpackx - 严格规范 MessagePack + LZ77 压缩归档容器对抗解码与流式校验工具
 *
 * 纯 C11 / 无第三方依赖。流式读取外层容器，单记录驻留内存，
 * 所有输入均做严格边界与规范校验，解码路径不依赖任何实现定义行为。
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* ===================== 错误码 ===================== */
enum {
    ERR_IO = 1, ERR_TRUNCATED, ERR_BAD_MAGIC, ERR_BAD_HEADER, ERR_BAD_CODEC,
    ERR_BOMB, ERR_BAD_BITSTREAM, ERR_BAD_CRC, ERR_BAD_MSGPACK,
    ERR_NON_CANONICAL, ERR_BAD_MAP_KEY, ERR_DUP_KEY, ERR_DEPTH, ERR_TRAILING
};

static const char *err_name(int e) {
    switch (e) {
        case ERR_IO:            return "IO_ERROR";
        case ERR_TRUNCATED:     return "TRUNCATED";
        case ERR_BAD_MAGIC:     return "BAD_MAGIC";
        case ERR_BAD_HEADER:    return "BAD_HEADER";
        case ERR_BAD_CODEC:     return "BAD_CODEC";
        case ERR_BOMB:          return "BOMB_LIMIT";
        case ERR_BAD_BITSTREAM: return "BAD_BITSTREAM";
        case ERR_BAD_CRC:       return "BAD_CRC";
        case ERR_BAD_MSGPACK:   return "BAD_MSGPACK";
        case ERR_NON_CANONICAL: return "NON_CANONICAL";
        case ERR_BAD_MAP_KEY:   return "BAD_MAP_KEY";
        case ERR_DUP_KEY:       return "DUPLICATE_KEY";
        case ERR_DEPTH:         return "DEPTH_LIMIT";
        case ERR_TRAILING:      return "TRAILING_DATA";
        default:                return "UNKNOWN";
    }
}

/* ===================== 限额 ===================== */
#define MAX_REC_RAW    (4u * 1024u * 1024u)   /* 单条 4 MiB    */
#define MAX_TOTAL_RAW  (64u * 1024u * 1024u)  /* 全归档 64 MiB */
#define MAX_REC_COMP   (8u * 1024u * 1024u)   /* 单条压缩 8 MiB */
#define MAX_DEPTH      32
#define LZ_WINDOW      32768u

/* ===================== 小端 / 大端读取 ===================== */
static uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0]        | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static void wr_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;         p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static uint16_t rd_be16(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
}
static uint32_t rd_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8)  | (uint32_t)p[3];
}
static uint64_t rd_be64(const uint8_t *p) {
    return ((uint64_t)rd_be32(p) << 32) | rd_be32(p + 4);
}

/* ===================== CRC32 (IEEE, 表驱动) ===================== */
static uint32_t crc_table[256];
static void crc_init(void) {
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++)
            c = (c >> 1) ^ (0xEDB88320U & (uint32_t)(0U - (c & 1U)));
        crc_table[i] = c;
    }
}
static uint32_t crc32_fast(const uint8_t *d, size_t n) {
    uint32_t c = 0xFFFFFFFFU;
    for (size_t i = 0; i < n; i++) c = crc_table[(c ^ d[i]) & 0xFFU] ^ (c >> 8);
    return ~c;
}

/* ===================== FNV-1a 64 ===================== */
static uint64_t fnv1a(uint64_t h, const uint8_t *b, size_t n) {
    for (size_t i = 0; i < n; i++) { h ^= b[i]; h *= 0x100000001b3ULL; }
    return h;
}

/* ===================== 严格 RFC 3629 UTF-8 校验 ===================== */
static int utf8_ok(const uint8_t *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t c = s[i];
        if (c < 0x80) { i++; continue; }
        size_t need;
        uint32_t cp;
        if ((c & 0xE0) == 0xC0) {            /* 2 字节: 110xxxxx */
            if (c < 0xC2) return 0;          /* 禁止超长 0xC0/0xC1 */
            need = 1; cp = c & 0x1FU;
        } else if ((c & 0xF0) == 0xE0) {     /* 3 字节 */
            need = 2; cp = c & 0x0FU;
        } else if ((c & 0xF8) == 0xF0) {     /* 4 字节 */
            if (c > 0xF4) return 0;
            need = 3; cp = c & 0x07U;
        } else {
            return 0;                        /* 续字节/0xF8../非法前导 */
        }
        if (need > n - i - 1) return 0;      /* 续字节不足（无符号算术） */
        for (size_t k = 1; k <= need; k++) {
            uint8_t cc = s[i + k];
            if ((cc & 0xC0) != 0x80) return 0;
            cp = (cp << 6) | (cc & 0x3FU);
        }
        if (need == 2) {
            uint8_t c1 = s[i + 1];
            if (c == 0xE0 && c1 < 0xA0) return 0;                 /* 超长 */
            if (c == 0xED && c1 > 0x9F) return 0;                 /* 代理区 */
        } else if (need == 3) {
            uint8_t c1 = s[i + 1];
            if (c == 0xF0 && c1 < 0x90) return 0;                 /* 超长 */
            if (c == 0xF4 && c1 > 0x8F) return 0;                 /* > U+10FFFF */
        }
        i += need + 1;
    }
    return 1;
}

/* ===================== 严格规范 MessagePack 校验 ===================== */
typedef struct {
    size_t off;   /* 键内容（不含类型/长度前缀）相对缓冲区的偏移 */
    size_t len;   /* 键内容字节数 */
} mp_key_t;

typedef struct {
    const uint8_t *buf;
    size_t         size;
    size_t         pos;
    uint64_t       values;
    mp_key_t      *keys;        /* 所有打开中的映射键描述符（复用缓冲） */
    size_t         nkeys;
    size_t         cap;
    size_t        *frame_base;  /* 各嵌套层级映射在 keys 中的起始下标 */
    int            frame_n;
} mp_ctx_t;

static int keys_reserve(mp_ctx_t *c, size_t need) {
    if (need <= c->cap) return 0;
    size_t nc = c->cap ? c->cap : 16;
    while (nc < need) {
        if (nc > ((size_t)-1) / 2) return -1;
        nc *= 2;
    }
    mp_key_t *nk = (mp_key_t *)realloc(c->keys, nc * sizeof(mp_key_t));
    if (!nk) return -1;
    c->keys = nk;
    c->cap = nc;
    return 0;
}

static int mp_need(mp_ctx_t *c, size_t n) {
    return n > c->size - c->pos;   /* size_t 无符号减法，天然安全 */
}

static int mp_validate(mp_ctx_t *c, int depth);

/* 映射：键必须为规范字符串，键唯一且按无符号字节字典序严格递增 */
static int mp_check_map(mp_ctx_t *c, uint32_t cnt, int depth) {
    if (depth + 1 > MAX_DEPTH) return ERR_DEPTH;
    if (c->frame_n >= MAX_DEPTH + 2) return ERR_DEPTH;
    size_t base = c->nkeys;
    c->frame_base[c->frame_n++] = base;

    for (uint32_t i = 0; i < cnt; i++) {
        if (c->pos >= c->size) { c->frame_n--; return ERR_BAD_MSGPACK; }
        uint8_t kt = c->buf[c->pos];
        size_t klen = 0, koff = 0;
        if ((kt & 0xE0) == 0xA0) {                 /* fixstr */
            klen = kt & 0x1FU;
            c->pos++;
        } else if (kt == 0xD9) {                   /* str8 */
            if (mp_need(c, 2)) { c->frame_n--; return ERR_BAD_MSGPACK; }
            klen = c->buf[c->pos + 1];
            if (klen < 32) { c->frame_n--; return ERR_NON_CANONICAL; }
            c->pos += 2;
        } else if (kt == 0xDA) {                   /* str16 */
            if (mp_need(c, 3)) { c->frame_n--; return ERR_BAD_MSGPACK; }
            klen = rd_be16(c->buf + c->pos + 1);
            if (klen < 256) { c->frame_n--; return ERR_NON_CANONICAL; }
            c->pos += 3;
        } else if (kt == 0xDB) {                   /* str32 */
            if (mp_need(c, 5)) { c->frame_n--; return ERR_BAD_MSGPACK; }
            klen = rd_be32(c->buf + c->pos + 1);
            if (klen < 65536u) { c->frame_n--; return ERR_NON_CANONICAL; }
            c->pos += 5;
        } else {
            c->frame_n--;
            return ERR_BAD_MAP_KEY;                /* 非字符串键 */
        }
        if (mp_need(c, klen)) { c->frame_n--; return ERR_BAD_MSGPACK; }
        koff = c->pos;
        if (!utf8_ok(c->buf + koff, klen)) { c->frame_n--; return ERR_BAD_MSGPACK; }
        c->values++;                               /* 键作为值节点计数 */
        if (keys_reserve(c, c->nkeys + 1)) { c->frame_n--; return ERR_IO; }
        c->keys[c->nkeys].off = koff;
        c->keys[c->nkeys].len = klen;
        /* 与同一映射内此前所有键比较：重复 -> DUPLICATE_KEY，逆序 -> NON_CANONICAL */
        for (size_t j = base; j < c->nkeys; j++) {
            const mp_key_t *p = &c->keys[j];
            const mp_key_t *q = &c->keys[c->nkeys];
            size_t cm = p->len < q->len ? p->len : q->len;
            int span_eq = (cm == 0) || (memcmp(c->buf + p->off, c->buf + q->off, cm) == 0);
            if (span_eq && p->len == q->len) { c->frame_n--; return ERR_DUP_KEY; }
            if (span_eq) {
                if (p->len > q->len) { c->frame_n--; return ERR_NON_CANONICAL; }
            } else if (memcmp(c->buf + p->off, c->buf + q->off, cm) > 0) {
                c->frame_n--; return ERR_NON_CANONICAL;
            }
        }
        c->nkeys++;
        c->pos += klen;

        int r = mp_validate(c, depth + 1);         /* 值 */
        if (r != 0) { c->frame_n--; return r; }
    }
    c->frame_n--;
    c->nkeys = base;                                /* 弹出本映射全部键 */
    return 0;
}

static int mp_validate(mp_ctx_t *c, int depth) {
    if (depth > MAX_DEPTH) return ERR_DEPTH;
    if (c->pos >= c->size) return ERR_BAD_MSGPACK;
    uint8_t t = c->buf[c->pos++];
    c->values++;

    /* fixint / nil / false / true */
    if (t <= 0x7F || t >= 0xE0 || t == 0xC0 || t == 0xC2 || t == 0xC3) return 0;

    /* 禁用类型：never-used 0xC1 与全部 ext */
    if (t == 0xC1 || t == 0xC7 || t == 0xC8 || t == 0xC9 ||
        t == 0xD4 || t == 0xD5 || t == 0xD6 || t == 0xD7 || t == 0xD8)
        return ERR_BAD_MSGPACK;

    /* fixstr */
    if ((t & 0xE0) == 0xA0) {
        size_t l = t & 0x1FU;
        if (mp_need(c, l)) return ERR_BAD_MSGPACK;
        if (!utf8_ok(c->buf + c->pos, l)) return ERR_BAD_MSGPACK;
        c->pos += l;
        return 0;
    }
    /* fixarray */
    if ((t & 0xF0) == 0x90) {
        uint32_t l = t & 0x0FU;
        for (uint32_t i = 0; i < l; i++) {
            int r = mp_validate(c, depth + 1);
            if (r) return r;
        }
        return 0;
    }
    /* fixmap */
    if ((t & 0xF0) == 0x80) return mp_check_map(c, t & 0x0FU, depth);

    switch (t) {
        /* ---- 无符号整数：最短编码 ---- */
        case 0xCC: {
            if (mp_need(c, 1)) return ERR_BAD_MSGPACK;
            uint32_t v = c->buf[c->pos++];
            if (v < 128) return ERR_NON_CANONICAL;
            return 0;
        }
        case 0xCD: {
            if (mp_need(c, 2)) return ERR_BAD_MSGPACK;
            uint32_t v = rd_be16(c->buf + c->pos); c->pos += 2;
            if (v < 256) return ERR_NON_CANONICAL;
            return 0;
        }
        case 0xCE: {
            if (mp_need(c, 4)) return ERR_BAD_MSGPACK;
            uint32_t v = rd_be32(c->buf + c->pos); c->pos += 4;
            if (v < 65536u) return ERR_NON_CANONICAL;
            return 0;
        }
        case 0xCF: {
            if (mp_need(c, 8)) return ERR_BAD_MSGPACK;
            uint64_t v = rd_be64(c->buf + c->pos); c->pos += 8;
            if (v < 0x100000000ULL) return ERR_NON_CANONICAL;
            return 0;
        }
        /* ---- 有符号整数：最短编码 ---- */
        case 0xD0: {
            if (mp_need(c, 1)) return ERR_BAD_MSGPACK;
            int32_t v = (int32_t)(int8_t)c->buf[c->pos++];
            if (v > -33) return ERR_NON_CANONICAL;     /* 合法区间 [-128,-33] */
            return 0;
        }
        case 0xD1: {
            if (mp_need(c, 2)) return ERR_BAD_MSGPACK;
            int32_t v = (int32_t)(int16_t)rd_be16(c->buf + c->pos); c->pos += 2;
            if (v > -129) return ERR_NON_CANONICAL;    /* [-32768,-129] */
            return 0;
        }
        case 0xD2: {
            if (mp_need(c, 4)) return ERR_BAD_MSGPACK;
            int64_t v = (int64_t)(int32_t)rd_be32(c->buf + c->pos); c->pos += 4;
            if (v > -32769) return ERR_NON_CANONICAL;  /* [-2147483648,-32769] */
            return 0;
        }
        case 0xD3: {
            if (mp_need(c, 8)) return ERR_BAD_MSGPACK;
            uint64_t bits = rd_be64(c->buf + c->pos); c->pos += 8;
            if (!(bits >> 63)) return ERR_NON_CANONICAL;             /* 必须为负 */
            if (bits >= 0xFFFFFFFF80000000ULL) return ERR_NON_CANONICAL; /* >= -2^31 */
            return 0;
        }
        /* ---- 浮点：禁 NaN / ±Inf / -0.0（纯位判断，无浮点 UB） ---- */
        case 0xCA: {
            if (mp_need(c, 4)) return ERR_BAD_MSGPACK;
            uint32_t b = rd_be32(c->buf + c->pos); c->pos += 4;
            uint32_t exp = (b >> 23) & 0xFFu;
            if (exp == 0xFFu) return ERR_NON_CANONICAL;              /* Inf / NaN */
            if ((b & 0x7FFFFFFFu) == 0u && (b >> 31)) return ERR_NON_CANONICAL; /* -0.0 */
            return 0;
        }
        case 0xCB: {
            if (mp_need(c, 8)) return ERR_BAD_MSGPACK;
            uint64_t b = rd_be64(c->buf + c->pos); c->pos += 8;
            uint64_t exp = (b >> 52) & 0x7FFULL;
            if (exp == 0x7FFULL) return ERR_NON_CANONICAL;
            if ((b & 0x7FFFFFFFFFFFFFFFULL) == 0ULL && (b >> 63)) return ERR_NON_CANONICAL;
            return 0;
        }
        /* ---- 二进制 ---- */
        case 0xC4: {
            if (mp_need(c, 1)) return ERR_BAD_MSGPACK;
            size_t l = c->buf[c->pos++];
            if (mp_need(c, l)) return ERR_BAD_MSGPACK;
            c->pos += l;
            return 0;
        }
        case 0xC5: {
            if (mp_need(c, 2)) return ERR_BAD_MSGPACK;
            size_t l = rd_be16(c->buf + c->pos); c->pos += 2;
            if (l < 256) return ERR_NON_CANONICAL;
            if (mp_need(c, l)) return ERR_BAD_MSGPACK;
            c->pos += l;
            return 0;
        }
        case 0xC6: {
            if (mp_need(c, 4)) return ERR_BAD_MSGPACK;
            size_t l = rd_be32(c->buf + c->pos); c->pos += 4;
            if (l < 65536u) return ERR_NON_CANONICAL;
            if (mp_need(c, l)) return ERR_BAD_MSGPACK;
            c->pos += l;
            return 0;
        }
        /* ---- 字符串 ---- */
        case 0xD9: {
            if (mp_need(c, 1)) return ERR_BAD_MSGPACK;
            size_t l = c->buf[c->pos++];
            if (l < 32) return ERR_NON_CANONICAL;
            if (mp_need(c, l)) return ERR_BAD_MSGPACK;
            if (!utf8_ok(c->buf + c->pos, l)) return ERR_BAD_MSGPACK;
            c->pos += l;
            return 0;
        }
        case 0xDA: {
            if (mp_need(c, 2)) return ERR_BAD_MSGPACK;
            size_t l = rd_be16(c->buf + c->pos); c->pos += 2;
            if (l < 256) return ERR_NON_CANONICAL;
            if (mp_need(c, l)) return ERR_BAD_MSGPACK;
            if (!utf8_ok(c->buf + c->pos, l)) return ERR_BAD_MSGPACK;
            c->pos += l;
            return 0;
        }
        case 0xDB: {
            if (mp_need(c, 4)) return ERR_BAD_MSGPACK;
            size_t l = rd_be32(c->buf + c->pos); c->pos += 4;
            if (l < 65536u) return ERR_NON_CANONICAL;
            if (mp_need(c, l)) return ERR_BAD_MSGPACK;
            if (!utf8_ok(c->buf + c->pos, l)) return ERR_BAD_MSGPACK;
            c->pos += l;
            return 0;
        }
        /* ---- 数组 ---- */
        case 0xDC: {
            if (mp_need(c, 2)) return ERR_BAD_MSGPACK;
            uint32_t l = rd_be16(c->buf + c->pos); c->pos += 2;
            if (l < 16) return ERR_NON_CANONICAL;
            if (depth + 1 > MAX_DEPTH) return ERR_DEPTH;
            for (uint32_t i = 0; i < l; i++) {
                int r = mp_validate(c, depth + 1);
                if (r) return r;
            }
            return 0;
        }
        case 0xDD: {
            if (mp_need(c, 4)) return ERR_BAD_MSGPACK;
            uint32_t l = rd_be32(c->buf + c->pos); c->pos += 4;
            if (l < 65536u) return ERR_NON_CANONICAL;
            if (depth + 1 > MAX_DEPTH) return ERR_DEPTH;
            for (uint32_t i = 0; i < l; i++) {
                int r = mp_validate(c, depth + 1);
                if (r) return r;
            }
            return 0;
        }
        /* ---- 映射 ---- */
        case 0xDE: {
            if (mp_need(c, 2)) return ERR_BAD_MSGPACK;
            uint32_t l = rd_be16(c->buf + c->pos); c->pos += 2;
            if (l < 16) return ERR_NON_CANONICAL;
            return mp_check_map(c, l, depth);
        }
        case 0xDF: {
            if (mp_need(c, 4)) return ERR_BAD_MSGPACK;
            uint32_t l = rd_be32(c->buf + c->pos); c->pos += 4;
            if (l < 65536u) return ERR_NON_CANONICAL;
            return mp_check_map(c, l, depth);
        }
        default:
            return ERR_BAD_MSGPACK;
    }
}

/* 校验一条记录的解压字节：恰好 1 个完整 MessagePack 值，无尾随 */
static int mp_validate_record(const uint8_t *buf, size_t n, uint64_t *out_values) {
    mp_ctx_t c;
    c.buf = buf; c.size = n; c.pos = 0; c.values = 0;
    c.keys = NULL; c.nkeys = 0; c.cap = 0; c.frame_n = 0;
    c.frame_base = (size_t *)malloc((MAX_DEPTH + 2) * sizeof(size_t));
    if (!c.frame_base) { free(c.keys); return ERR_IO; }
    int r = mp_validate(&c, 1);
    if (r == 0 && c.pos != n) r = ERR_BAD_MSGPACK;
    if (r == 0) *out_values = c.values;
    free(c.frame_base);
    free(c.keys);
    return r;
}

/* ===================== LZ77 内层令牌流解码 ===================== */
static int lz77_decode(const uint8_t *in, size_t in_len, uint8_t *out, size_t raw_len) {
    size_t ip = 0, op = 0;
    while (ip < in_len) {
        uint8_t tag = in[ip++];
        if (tag < 0x80) {                              /* 字面量 */
            size_t lit = (size_t)tag + 1;
            if (lit > in_len - ip || lit > raw_len - op) return ERR_BAD_BITSTREAM;
            memcpy(out + op, in + ip, lit);
            ip += lit; op += lit;
        } else {                                       /* 回溯 */
            if (ip + 2 > in_len) return ERR_BAD_BITSTREAM;
            uint32_t dist = (uint32_t)rd_be16(in + ip); ip += 2;
            size_t mlen = (size_t)(tag & 0x7Fu) + 3;
            if (dist < 1u || dist > LZ_WINDOW || (size_t)dist > op) return ERR_BAD_BITSTREAM;
            if (op + mlen > raw_len) return ERR_BAD_BITSTREAM;
            uint8_t *src = out + op - dist;
            for (size_t k = 0; k < mlen; k++) out[op++] = src[k]; /* 支持重叠拷贝 */
        }
    }
    if (op != raw_len) return ERR_BAD_BITSTREAM;       /* 残余输入 / 输出长度不符 */
    return 0;
}

/* ===================== 外层容器流式解码 ===================== */
typedef struct {
    int       ok;
    int       err;
    uint32_t  records;
    uint64_t  values;
    uint64_t  raw_bytes;
    uint64_t  digest;
} decode_result_t;

static int read_exact(FILE *f, uint8_t *b, size_t n) {
    return fread(b, 1, n, f) == n;
}

static decode_result_t decode_stream(const char *path) {
    decode_result_t res = {0, ERR_IO, 0, 0, 0, 0xcbf29ce484222325ULL};
    FILE *f = fopen(path, "rb");
    if (!f) { res.err = ERR_IO; return res; }
    setvbuf(f, NULL, _IOFBF, 1 << 16);

    uint8_t hdr[16];
    if (!read_exact(f, hdr, 16)) {
        res.err = feof(f) ? ERR_TRUNCATED : ERR_IO;
        fclose(f); return res;
    }
    if (memcmp(hdr, "MPKA01\0\0", 8) != 0) { res.err = ERR_BAD_MAGIC; fclose(f); return res; }
    uint32_t rcnt  = rd_le32(hdr + 8);
    uint32_t flags = rd_le32(hdr + 12);
    if (rcnt == 0 || flags != 0) { res.err = ERR_BAD_HEADER; fclose(f); return res; }

    uint8_t *raw  = (uint8_t *)malloc(MAX_REC_RAW);
    uint8_t *comp = (uint8_t *)malloc(MAX_REC_COMP);
    if (!raw || !comp) {
        free(raw); free(comp); fclose(f); res.err = ERR_IO; return res;
    }

    uint64_t total_raw = 0;
    for (uint32_t i = 0; i < rcnt; i++) {
        uint8_t rh[14];
        if (!read_exact(f, rh, 14)) { res.err = ERR_TRUNCATED; goto out; }
        uint8_t  codec    = rh[0];
        uint8_t  reserved = rh[1];
        uint32_t raw_len  = rd_le32(rh + 2);
        uint32_t comp_len = rd_le32(rh + 6);
        uint32_t crc_exp  = rd_le32(rh + 10);

        if (reserved != 0) { res.err = ERR_BAD_HEADER; goto out; }
        if (codec > 1) { res.err = ERR_BAD_CODEC; goto out; }
        if (raw_len == 0) { res.err = ERR_BAD_MSGPACK; goto out; }
        if (raw_len > MAX_REC_RAW) { res.err = ERR_BOMB; goto out; }
        if (comp_len == 0) { res.err = ERR_BAD_BITSTREAM; goto out; }
        if (comp_len > MAX_REC_COMP) { res.err = ERR_BOMB; goto out; }
        if (codec == 0 && comp_len != raw_len) { res.err = ERR_BAD_BITSTREAM; goto out; }
        if ((uint64_t)total_raw + raw_len > MAX_TOTAL_RAW) { res.err = ERR_BOMB; goto out; }

        if (!read_exact(f, comp, comp_len)) { res.err = ERR_TRUNCATED; goto out; }

        if (codec == 0) {
            memcpy(raw, comp, raw_len);
        } else {
            int r = lz77_decode(comp, comp_len, raw, raw_len);
            if (r) { res.err = r; goto out; }
        }

        if (crc32_fast(raw, raw_len) != crc_exp) { res.err = ERR_BAD_CRC; goto out; }

        uint64_t rec_values = 0;
        int r = mp_validate_record(raw, raw_len, &rec_values);
        if (r) { res.err = r; goto out; }

        res.digest = fnv1a(res.digest, raw, raw_len);
        total_raw += raw_len;
        res.values += rec_values;
    }

    /* 尾随字节检测 */
    if (fgetc(f) != EOF) { res.err = ERR_TRAILING; goto out; }
    if (ferror(f)) { res.err = ERR_IO; goto out; }

    res.ok = 1;
    res.records = rcnt;
    res.raw_bytes = total_raw;
out:
    free(raw);
    free(comp);
    fclose(f);
    return res;
}

/* ===================== Benchmark：生成混合压缩规范归档 ===================== */
#define BENCH_RECS   128u
#define BENCH_PAY    (256u * 1024u)            /* 每条 bin 负载 256 KiB */
#define BENCH_RAWLEN (5u + BENCH_PAY)          /* bin32 头 5B */

/* 确定性 LCG 生成可压缩块状模式数据 */
static void gen_payload(uint8_t *p, size_t n, uint32_t seed) {
    uint32_t s = seed ? seed : 1u;
    for (size_t i = 0; i < n; i++) {
        s = s * 1103515245u + 12345u;
        uint32_t r = (s >> 16) & 0xFFFFu;
        p[i] = (uint8_t)((r / 16u) + (uint8_t)(i & 3u));
    }
}

/* 规范 LZ77 编码（滑窗 32768，贪心匹配），输出最坏不超过 n + n/128 + 1 */
static int lz77_encode(const uint8_t *in, size_t n, uint8_t *out, size_t cap, size_t *out_len) {
    int32_t *head = (int32_t *)malloc((size_t)LZ_WINDOW * sizeof(int32_t));
    if (!head) return -1;
    for (uint32_t q = 0; q < LZ_WINDOW; q++) head[q] = -1;   /* -1 = 空槽，位置可含 0 */
    size_t ip = 0, op = 0;
    size_t lit_start = 0;

    #define MPX_FLUSH_LITS() do {                                        \
        size_t ll = ip - lit_start;                                      \
        while (ll > 0) {                                                 \
            size_t chunk = ll > 128 ? 128 : ll;                          \
            if (op + 1 + chunk > cap) { free(head); return -1; }         \
            out[op++] = (uint8_t)(chunk - 1);                            \
            memcpy(out + op, in + (ip - ll), chunk); op += chunk;        \
            ll -= chunk;                                                 \
        }                                                                \
    } while (0)

    while (ip < n) {
        size_t best = 0, best_at = 0;
        if (ip + 4 <= n) {
            uint32_t h = ((uint32_t)in[ip] << 24) | ((uint32_t)in[ip + 1] << 16) |
                         ((uint32_t)in[ip + 2] << 8) | in[ip + 3];
            h %= LZ_WINDOW;
            int32_t cand = head[h];
            if (cand >= 0) {
                size_t cp = (size_t)cand;
                if (ip - cp >= 1 && ip - cp <= LZ_WINDOW) {
                    size_t mx = n - ip;
                    if (mx > 130) mx = 130;
                    size_t k = 0;
                    while (k < mx && in[cp + k] == in[ip + k]) k++;
                    if (k >= 4) { best = k; best_at = cp; }
                }
            }
            head[h] = (int32_t)ip;
        }
        if (best >= 4) {
            MPX_FLUSH_LITS();
            if (op + 3 > cap) { free(head); return -1; }
            uint32_t dist = (uint32_t)(ip - best_at);
            out[op++] = (uint8_t)(0x80u | (uint8_t)(best - 3));
            out[op++] = (uint8_t)(dist >> 8);
            out[op++] = (uint8_t)(dist & 0xFFu);
            size_t step = best;
            for (size_t k = 1; k < step && ip + k + 4 <= n; k++) {
                uint32_t hh = ((uint32_t)in[ip + k] << 24) | ((uint32_t)in[ip + k + 1] << 16) |
                              ((uint32_t)in[ip + k + 2] << 8) | in[ip + k + 3];
                head[hh % LZ_WINDOW] = (int32_t)(ip + k);
            }
            ip += step;
            lit_start = ip;
        } else {
            ip++;
        }
    }
    MPX_FLUSH_LITS();
    #undef MPX_FLUSH_LITS
    free(head);
    *out_len = op;
    return 0;
}

static int run_bench(void) {
    const char *tmp = ".bench_tmp.mpk";
    const uint32_t n_rec = BENCH_RECS;
    const uint32_t raw_len = BENCH_RAWLEN;

    uint8_t *raw = (uint8_t *)malloc(raw_len);
    uint8_t *comp_buf = (uint8_t *)malloc(raw_len + raw_len / 128 + 16);
    if (!raw || !comp_buf) { free(raw); free(comp_buf); return 1; }
    raw[0] = 0xC6;                                        /* bin32 规范前缀 */
    raw[1] = (uint8_t)(BENCH_PAY >> 24); raw[2] = (uint8_t)(BENCH_PAY >> 16);
    raw[3] = (uint8_t)(BENCH_PAY >> 8);  raw[4] = (uint8_t)(BENCH_PAY);

    FILE *f = fopen(tmp, "wb");
    if (!f) { free(raw); free(comp_buf); return 1; }
    setvbuf(f, NULL, _IOFBF, 1 << 16);
    uint8_t fh[16] = {'M','P','K','A','0','1',0,0};
    wr_le32(fh + 8, n_rec); wr_le32(fh + 12, 0);
    if (fwrite(fh, 1, 16, f) != 16) { fclose(f); return 1; }

    for (uint32_t i = 0; i < n_rec; i++) {
        gen_payload(raw + 5, BENCH_PAY, i * 2654435761u + 1u);
        uint32_t crc = crc32_fast(raw, raw_len);
        uint8_t rh[14];
        memset(rh, 0, sizeof(rh));
        if ((i & 1u) == 0) {
            /* 原始记录 */
            wr_le32(rh + 2, raw_len); wr_le32(rh + 6, raw_len); wr_le32(rh + 10, crc);
            if (fwrite(rh, 1, 14, f) != 14 || fwrite(raw, 1, raw_len, f) != raw_len) {
                fclose(f); return 1;
            }
        } else {
            /* LZ77 压缩记录 */
            size_t cl = 0;
            if (lz77_encode(raw, raw_len, comp_buf, raw_len + raw_len / 128 + 16, &cl) != 0) {
                fclose(f); free(raw); free(comp_buf); remove(tmp); return 1;
            }
            rh[0] = 1;
            wr_le32(rh + 2, raw_len); wr_le32(rh + 6, (uint32_t)cl); wr_le32(rh + 10, crc);
            if (fwrite(rh, 1, 14, f) != 14 || fwrite(comp_buf, 1, cl, f) != cl) {
                fclose(f); return 1;
            }
        }
    }
    fclose(f);
    free(comp_buf);
    free(raw);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    decode_result_t r = decode_stream(tmp);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(tmp);
    if (!r.ok) {
        printf("{\"ok\":false,\"error\":\"%s\"}\n", err_name(r.err));
        return 1;
    }

    double sec = (double)(t1.tv_sec - t0.tv_sec) + (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib = (double)r.raw_bytes / (1024.0 * 1024.0);
    printf("{\"ok\":true,\"records\":%u,\"values\":%llu,\"raw_bytes\":%llu,"
           "\"digest\":\"%016llx\",\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           r.records, (unsigned long long)r.values, (unsigned long long)r.raw_bytes,
           (unsigned long long)r.digest, sec, mib / (sec > 1e-9 ? sec : 1e-9));
    return 0;
}

int main(int argc, char **argv) {
    crc_init();
    if (argc == 3 && strcmp(argv[1], "decode") == 0) {
        decode_result_t r = decode_stream(argv[2]);
        if (r.ok) {
            printf("{\"ok\":true,\"records\":%u,\"values\":%llu,\"raw_bytes\":%llu,"
                   "\"digest\":\"%016llx\"}\n",
                   r.records, (unsigned long long)r.values,
                   (unsigned long long)r.raw_bytes, (unsigned long long)r.digest);
            return 0;
        }
        printf("{\"ok\":false,\"error\":\"%s\"}\n", err_name(r.err));
        return 1;
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: msgpackx <decode file | bench>\n");
    return 2;
}
