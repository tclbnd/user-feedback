/*
 * tlsrec - 多连接 TLS 1.3 记录层 / 跨记录握手分片重组流式解析器
 *
 * 设计要点:
 *   1. 外层多路复用封装帧与内层 TLS 记录层均为纯字节流状态机, 不假设任何
 *      投递边界: 整块、逐字节、随机小块投递产生逐字节一致的输出与退出码。
 *   2. 64 个连接槽 (conn_id 0..63), 每连接独立状态, 单连接协议错误仅隔离
 *      该连接; 外层帧魔数/保留位/连接号非法为全局致命错误 (退出码 1)。
 *   3. 全部缓冲静态分配且有界: 记录体上限 16384, 握手重组缓冲有明确上界
 *      (msg_len 上限 65536 + 4B 头 + 单条记录 16384B)。无动态分配、无越界、
 *      无未定义行为, 兼容 ASan/UBSan。
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* ----------------------------- 常量定义 ----------------------------- */

#define MAX_CONNS        64
#define OUTER_HDR_LEN    8u
#define REC_HDR_LEN      5u
#define MAX_REC_LEN      16384u
#define MAX_HS_MSG_LEN   65536u
#define HS_HDR_LEN       4u
/* 握手重组缓冲上界: 已缓冲一条待完成消息 (4+65536) 再追加一整条记录 (16384) */
#define HS_CAP           (HS_HDR_LEN + MAX_HS_MSG_LEN + MAX_REC_LEN)
#define IO_BUF_SIZE      (64u * 1024u)

/* 协议错误码 (与 README 一一对应) */
typedef enum {
    ERR_BAD_RECORD_TYPE = 0,
    ERR_BAD_VERSION,
    ERR_RECORD_OVERFLOW,
    ERR_ZERO_LENGTH_RECORD,
    ERR_BAD_CCS,
    ERR_BAD_ALERT,
    ERR_INTERLEAVED_HANDSHAKE,
    ERR_BAD_HANDSHAKE_TYPE,
    ERR_HANDSHAKE_OVERFLOW,
    ERR_BAD_EXTENSIONS,
    ERR_DUPLICATE_EXTENSION,
    ERR_TRUNCATED_RECORD,
    ERR_TRUNCATED_HANDSHAKE,
    ERR__COUNT
} ErrCode;

static const char *const ERR_NAMES[ERR__COUNT] = {
    "BAD_RECORD_TYPE",
    "BAD_VERSION",
    "RECORD_OVERFLOW",
    "ZERO_LENGTH_RECORD",
    "BAD_CCS",
    "BAD_ALERT",
    "INTERLEAVED_HANDSHAKE",
    "BAD_HANDSHAKE_TYPE",
    "HANDSHAKE_OVERFLOW",
    "BAD_EXTENSIONS",
    "DUPLICATE_EXTENSION",
    "TRUNCATED_RECORD",
    "TRUNCATED_HANDSHAKE"
};

/* ----------------------------- 连接状态 ----------------------------- */

typedef struct {
    int      dead;                 /* 已出错终止或已 EOF 关闭 */

    /* 记录层状态机 */
    uint8_t  rhdr[REC_HDR_LEN];   /* 正在收集的 5B 记录头 */
    size_t   rhdr_n;
    uint8_t  rbuf[MAX_REC_LEN];   /* 正在收集的记录体 */
    size_t   rbody_need;          /* 当前记录体总长度 */
    size_t   rbody_n;

    /* 握手消息重组器 (仅 type 22 记录体喂入) */
    uint8_t  hbuf[HS_CAP];
    size_t   hlen;
} Conn;

static Conn     g_conns[MAX_CONNS];
static uint64_t g_events = 0;
static int      g_quiet  = 0;    /* bench 模式不输出 NDJSON */

/* ----------------------------- 基础工具 ----------------------------- */

static uint16_t read_u16_be(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static uint32_t read_u24_be(const uint8_t *p) {
    return ((uint32_t)p[0] << 16) | ((uint32_t)p[1] << 8) | (uint32_t)p[2];
}

static uint64_t fnv1a_bytes(const uint8_t *b, size_t n) {
    uint64_t h = 0xcbf29ce484222325ULL;
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)b[i];
        h *= 0x100000001b3ULL;
    }
    return h;
}

static void emit_raw(char *line, int n, size_t cap) {
    if (n > 0) {
        if ((size_t)n >= cap) n = (int)cap - 1;
        if (!g_quiet) {
            fwrite(line, 1, (size_t)n, stdout);
            fputc('\n', stdout);
        }
        g_events++;
    }
}

static void emit_error(uint16_t cid, ErrCode code) {
    char line[96];
    int n = snprintf(line, sizeof(line),
                     "{\"conn\":%u,\"type\":\"error\",\"code\":\"%s\"}",
                     (unsigned)cid, ERR_NAMES[code]);
    emit_raw(line, n, sizeof(line));
}

/* ------------------------- Hello 扩展表校验 ------------------------- */

/*
 * 校验 ClientHello(1)/ServerHello(2) 消息体。
 * 返回 0 = 合法; 1 = BAD_EXTENSIONS; 2 = DUPLICATE_EXTENSION。
 * 所有访问严格做边界检查, 绝不越界。
 */
static int validate_hello(uint8_t mtype, const uint8_t *b, size_t n) {
    size_t p = 0;

    if (n < 2) return 1;
    if (read_u16_be(b + p) != 0x0303u) return 1;   /* version */
    p += 2;
    if (p + 32u > n) return 1;                     /* random */
    p += 32;
    if (p + 1u > n) return 1;
    uint8_t sid_len = b[p];                        /* session_id 长度 */
    p += 1;
    if (p + sid_len > n) return 1;
    p += sid_len;

    if (mtype == 1) {
        /* ClientHello: 2B cs_len (非零偶数) + cs */
        if (p + 2u > n) return 1;
        uint16_t cs_len = read_u16_be(b + p);
        p += 2;
        if (cs_len == 0 || (cs_len & 1u) != 0) return 1;
        if (p + cs_len > n) return 1;
        p += cs_len;
        /* 1B comp_len 必须为 1, 且压缩方法单字节须为 0x00 */
        if (p + 1u > n) return 1;
        uint8_t comp_len = b[p];
        p += 1;
        if (comp_len != 1 || p + 1u > n || b[p] != 0x00) return 1;
        p += 1;
    } else {
        /* ServerHello: 2B 单 cipher_suite + 1B comp 须为 0x00 */
        if (p + 2u > n) return 1;
        p += 2;
        if (p + 1u > n || b[p] != 0x00) return 1;
        p += 1;
    }

    if (p + 2u > n) return 1;
    uint16_t ext_total = read_u16_be(b + p);
    p += 2;
    if (p + ext_total > n) return 1;               /* 扩展表越界 */
    size_t ext_end = p + ext_total;
    if (ext_end != n) return 1;                    /* 尾随冗余字节 */

    /* 扩展列表: [u16 type][u16 len][data], 单 Hello 内禁止重复类型 */
    uint16_t seen[256];
    size_t   seen_n = 0;
    while (p < ext_end) {
        if (p + 4u > ext_end) return 1;
        uint16_t etype = read_u16_be(b + p);
        uint16_t elen  = read_u16_be(b + p + 2);
        p += 4;
        if (p + elen > ext_end) return 1;
        for (size_t i = 0; i < seen_n; i++) {
            if (seen[i] == etype) return 2;        /* DUPLICATE_EXTENSION */
        }
        if (seen_n < sizeof(seen) / sizeof(seen[0])) seen[seen_n++] = etype;
        p += elen;
    }
    if (p != ext_end) return 1;
    return 0;
}

/* --------------------------- 握手重组处理 --------------------------- */

static void fail_conn(Conn *c, uint16_t cid, ErrCode code) {
    emit_error(cid, code);
    c->dead = 1;
}

/* 处理一条已完成的握手消息 (hbuf 前 hlen 字节, hlen >= 4) */
static void process_handshake_msg(Conn *c, uint16_t cid) {
    uint8_t  mtype = c->hbuf[0];
    uint32_t mlen  = read_u24_be(c->hbuf + 1);
    const uint8_t *body = c->hbuf + HS_HDR_LEN;

    static const uint8_t VALID_TYPES[] = {1, 2, 8, 11, 15, 20};
    int valid = 0;
    for (size_t i = 0; i < sizeof(VALID_TYPES); i++) {
        if (mtype == VALID_TYPES[i]) { valid = 1; break; }
    }
    if (!valid) {
        fail_conn(c, cid, ERR_BAD_HANDSHAKE_TYPE);
        return;
    }
    if (mlen > MAX_HS_MSG_LEN) {
        fail_conn(c, cid, ERR_HANDSHAKE_OVERFLOW);
        return;
    }

    unsigned exts = 0;
    if (mtype == 1 || mtype == 2) {
        int vr = validate_hello(mtype, body, (size_t)mlen);
        if (vr == 2) { fail_conn(c, cid, ERR_DUPLICATE_EXTENSION); return; }
        if (vr == 1) { fail_conn(c, cid, ERR_BAD_EXTENSIONS); return; }
        exts = 1;
    }

    char line[224];
    int n = snprintf(line, sizeof(line),
                     "{\"conn\":%u,\"type\":\"handshake\",\"msg_type\":%u,"
                     "\"bytes\":%u,\"exts\":%u,\"hash\":\"%016llx\"}",
                     (unsigned)cid, (unsigned)mtype, (unsigned)mlen, exts,
                     (unsigned long long)fnv1a_bytes(body, (size_t)mlen));
    if (n > 0) {
        if ((size_t)n >= sizeof(line)) n = (int)sizeof(line) - 1;
        if (!g_quiet) {
            fwrite(line, 1, (size_t)n, stdout);
            fputc('\n', stdout);
        }
        g_events++;
    }
}

/* 向连接 c 的握手重组器喂入 type-22 记录体 (可任意分片) */
static void feed_handshake(Conn *c, uint16_t cid, const uint8_t *p, size_t n) {
    while (n > 0 && !c->dead) {
        size_t room = HS_CAP - c->hlen;
        size_t take = n < room ? n : room;
        if (take > 0) {
            memcpy(c->hbuf + c->hlen, p, take);
            c->hlen += take;
            p += take;
            n -= take;
        }

        /* 尽可能多地取出完整握手消息; 单记录可打包多条消息 */
        while (!c->dead && c->hlen >= HS_HDR_LEN) {
            uint32_t mlen = read_u24_be(c->hbuf + 1);
            if (mlen > MAX_HS_MSG_LEN) {
                /* 消息头一读齐即可判定, 无需等待消息体, 缓冲上界确定 */
                fail_conn(c, cid, ERR_HANDSHAKE_OVERFLOW);
                c->hlen = 0;
                return;
            }
            size_t need = HS_HDR_LEN + (size_t)mlen;
            if (c->hlen < need) break;               /* 消息体未到齐, 跨记录等 */
            process_handshake_msg(c, cid);
            if (c->dead) { c->hlen = 0; return; }
            size_t remain = c->hlen - need;
            memmove(c->hbuf, c->hbuf + need, remain);
            c->hlen = remain;
        }

        if (take == 0) {
            /* 理论不可达: 上界保证溢出前必先因 HANDSHAKE_OVERFLOW 终止 */
            fail_conn(c, cid, ERR_HANDSHAKE_OVERFLOW);
            return;
        }
    }
}

/* ----------------------------- 记录处理 ----------------------------- */

static void process_record(Conn *c, uint16_t cid) {
    uint8_t  ctype = c->rhdr[0];
    uint16_t ver   = read_u16_be(c->rhdr + 1);
    uint16_t rlen  = (uint16_t)c->rbody_need;
    const uint8_t *body = c->rbuf;

    /* 校验顺序固定, 保证任意分片下事件/错误严格一致 */
    if (ctype != 20 && ctype != 21 && ctype != 22 && ctype != 23) {
        fail_conn(c, cid, ERR_BAD_RECORD_TYPE);
        return;
    }
    if (ver != 0x0301u && ver != 0x0303u) {
        fail_conn(c, cid, ERR_BAD_VERSION);
        return;
    }
    if (rlen > MAX_REC_LEN) {
        fail_conn(c, cid, ERR_RECORD_OVERFLOW);
        return;
    }
    if ((ctype == 21 || ctype == 22) && rlen == 0) {
        fail_conn(c, cid, ERR_ZERO_LENGTH_RECORD);
        return;
    }

    switch (ctype) {
    case 20: { /* ChangeCipherSpec */
        if (rlen != 1 || body[0] != 0x01) {
            fail_conn(c, cid, ERR_BAD_CCS);
            return;
        }
        char line[64];
        int k = snprintf(line, sizeof(line),
                         "{\"conn\":%u,\"type\":\"ccs\"}", (unsigned)cid);
        emit_raw(line, k, sizeof(line));
        break;
    }
    case 21: { /* Alert: 未闭合握手期间穿插告警 -> 先报 INTERLEAVED_HANDSHAKE */
        if (c->hlen > 0) {
            fail_conn(c, cid, ERR_INTERLEAVED_HANDSHAKE);
            return;
        }
        if (rlen != 2 || (body[0] != 1 && body[0] != 2)) {
            fail_conn(c, cid, ERR_BAD_ALERT);
            return;
        }
        char line[96];
        int k = snprintf(line, sizeof(line),
                         "{\"conn\":%u,\"type\":\"alert\",\"level\":%u,\"desc\":%u}",
                         (unsigned)cid, (unsigned)body[0], (unsigned)body[1]);
        emit_raw(line, k, sizeof(line));
        break;
    }
    case 23: { /* ApplicationData: 未闭合握手期间穿插 -> 隔离报错 */
        if (c->hlen > 0) {
            fail_conn(c, cid, ERR_INTERLEAVED_HANDSHAKE);
            return;
        }
        char line[160];
        int k = snprintf(line, sizeof(line),
                         "{\"conn\":%u,\"type\":\"app_data\",\"bytes\":%u,"
                         "\"hash\":\"%016llx\"}",
                         (unsigned)cid, (unsigned)rlen,
                         (unsigned long long)fnv1a_bytes(body, rlen));
        emit_raw(line, k, sizeof(line));
        break;
    }
    case 22: /* Handshake: 喂入跨记录重组器 */
        feed_handshake(c, cid, body, rlen);
        break;
    default:
        break;
    }
}

/* 向连接 c 的记录层状态机喂入任意长度字节切片 */
static void feed_conn(uint16_t cid, const uint8_t *data, size_t n) {
    Conn *c = &g_conns[cid];
    if (c->dead) return;

    while (n > 0 || (c->rhdr_n == REC_HDR_LEN && c->rbody_n == c->rbody_need)) {
        if (c->rhdr_n < REC_HDR_LEN) {
            size_t take = REC_HDR_LEN - c->rhdr_n;
            if (take > n) take = n;
            memcpy(c->rhdr + c->rhdr_n, data, take);
            c->rhdr_n += take;
            data += take;
            n -= take;
            if (c->rhdr_n == REC_HDR_LEN) {
                uint16_t rlen = read_u16_be(c->rhdr + 3);
                /* 长度上限在记录头读齐即判定, 不依赖记录体是否送达 */
                if (rlen > MAX_REC_LEN) {
                    fail_conn(c, cid, ERR_RECORD_OVERFLOW);
                    return;
                }
                c->rbody_need = rlen;
                c->rbody_n = 0;
            }
            /* 零长度记录: 头读齐即完整, 直接进入处理 */
            if (c->rhdr_n == REC_HDR_LEN && c->rbody_need == 0) {
                process_record(c, cid);
                c->rhdr_n = 0;
                c->rbody_n = 0;
                c->rbody_need = 0;
                if (c->dead) return;
            }
            continue;
        }
        size_t take = c->rbody_need - c->rbody_n;
        if (take > n) take = n;
        if (take > 0) {
            memcpy(c->rbuf + c->rbody_n, data, take);
            c->rbody_n += take;
            data += take;
            n -= take;
        }
        if (c->rbody_n == c->rbody_need) {
            process_record(c, cid);
            c->rhdr_n = 0;
            c->rbody_n = 0;
            c->rbody_need = 0;
            if (c->dead) return;
        }
    }
}

/* 连接 EOF: 检查未闭合的记录 / 握手碎片 */
static void eof_conn(uint16_t cid) {
    Conn *c = &g_conns[cid];
    if (c->dead) return;
    if (c->rhdr_n > 0 || c->rbody_n > 0) {
        fail_conn(c, cid, ERR_TRUNCATED_RECORD);
        return;
    }
    if (c->hlen > 0) {
        fail_conn(c, cid, ERR_TRUNCATED_HANDSHAKE);
        return;
    }
    c->dead = 1;
    char line[64];
    int k = snprintf(line, sizeof(line),
                     "{\"conn\":%u,\"type\":\"fin\"}", (unsigned)cid);
    emit_raw(line, k, sizeof(line));
}

/* --------------------------- 外层封装帧状态机 --------------------------- */

typedef struct {
    uint8_t  hdr[OUTER_HDR_LEN];
    size_t   hdr_n;
    uint16_t cid;
    uint16_t clen;
    uint8_t  flags;
    size_t   payload_n;
    int      in_payload;
} Outer;

static Outer g_outer;

static void engine_reset(void) {
    memset(g_conns, 0, sizeof(g_conns));
    memset(&g_outer, 0, sizeof(g_outer));
    g_events = 0;
}

/*
 * 喂入外层字节流。
 * 返回: 0 正常; 1 致命外层错误 (魔数/保留位/flags 高位/conn_id 越界)。
 * 内层协议错误仅隔离对应连接, 不影响返回值与其他连接。
 */
static int feed_outer(const uint8_t *data, size_t n) {
    Outer *o = &g_outer;
    while (n > 0) {
        if (!o->in_payload) {
            size_t take = OUTER_HDR_LEN - o->hdr_n;
            if (take > n) take = n;
            memcpy(o->hdr + o->hdr_n, data, take);
            o->hdr_n += take;
            data += take;
            n -= take;
            if (o->hdr_n < OUTER_HDR_LEN) return 0;

            if (o->hdr[0] != 'T' || o->hdr[1] != 'L') return 1;
            o->flags    = o->hdr[2];
            uint8_t rsv = o->hdr[3];
            o->cid      = read_u16_be(o->hdr + 4);
            o->clen     = read_u16_be(o->hdr + 6);
            if ((o->flags & 0xfeu) != 0 || rsv != 0 || o->cid >= MAX_CONNS) {
                return 1;
            }
            o->in_payload = 1;
            o->payload_n = 0;
        }
        size_t take = (size_t)o->clen - o->payload_n;
        if (take > n) take = n;
        if (take > 0) {
            feed_conn(o->cid, data, take);
            o->payload_n += take;
            data += take;
            n -= take;
        }
        if (o->payload_n == (size_t)o->clen) {
            if (o->flags & 0x01u) eof_conn(o->cid);
            o->in_payload = 0;
            o->hdr_n = 0;
        }
    }
    return 0;
}

/* 流尾: 外层帧本身不完整 -> 致命错误 */
static int finalize_outer(void) {
    return g_outer.hdr_n != 0 ? 1 : 0;
}

/* ----------------------------- 文件解析 ----------------------------- */

static uint64_t splitmix64(uint64_t *s) {
    uint64_t z = (*s += 0x9e3779b97f4a7c15ULL);
    z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9ULL;
    z = (z ^ (z >> 27)) * 0x94d049bb133111ebULL;
    return z ^ (z >> 31);
}

static int parse_file(const char *path, int mode, size_t fixed_chunk,
                      uint64_t seed, unsigned rand_max) {
    FILE *f = fopen(path, "rb");
    if (!f) return 1;

    static uint8_t iobuf[IO_BUF_SIZE];
    engine_reset();
    uint64_t rng = seed;
    int fatal = 0;

    for (;;) {
        size_t got = fread(iobuf, 1, sizeof(iobuf), f);
        if (got == 0) break;
        size_t off = 0;
        while (off < got) {
            size_t take;
            if (mode == 1) {                    /* 固定小块 */
                take = fixed_chunk;
            } else if (mode == 2) {             /* 随机小块 [1, rand_max] */
                take = (size_t)(splitmix64(&rng) % rand_max) + 1u;
            } else {
                take = sizeof(iobuf);
            }
            if (take > got - off) take = got - off;
            if (feed_outer(iobuf + off, take) != 0) { fatal = 1; break; }
            off += take;
        }
        if (fatal) break;
        if (got < sizeof(iobuf)) break;
    }
    if (!fatal) fatal = finalize_outer();
    fclose(f);
    fflush(stdout);
    return fatal ? 1 : 0;
}

/* ----------------------------- Benchmark ----------------------------- */

/*
 * 生成并解析 32 MiB (内层 TLS 记录层有效字节) 多连接交错混合流。
 * 走与 parse 完全相同的外层/内层状态机; 全部静态缓冲, 无动态分配。
 */
#define BENCH_TARGET   (32u * 1024u * 1024u)
#define BENCH_CONNS    8

static int run_bench(void) {
    engine_reset();
    g_quiet = 1;

    static uint8_t gen[IO_BUF_SIZE];
    size_t glen = 0;
    size_t inner_bytes = 0;
    uint64_t rng = 0x123456789abcdef0ULL;
    uint16_t cid = 0;

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);

    while (inner_bytes < BENCH_TARGET) {
        uint8_t rec[5u + MAX_REC_LEN];
        size_t  rec_len;
        uint64_t pick = splitmix64(&rng) % 100u;

        if (pick < 55) {
            /* 大块 ApplicationData */
            uint16_t body_len = (uint16_t)(4096u + splitmix64(&rng) % 12289u);
            rec[0] = 23;
            rec[1] = 0x03; rec[2] = 0x03;
            rec[3] = (uint8_t)(body_len >> 8);
            rec[4] = (uint8_t)(body_len & 0xffu);
            for (uint16_t i = 0; i < body_len; i++) {
                rec[5u + i] = (uint8_t)(i * 13u + 7u + (uint8_t)cid);
            }
            rec_len = 5u + body_len;
        } else if (pick < 65) {
            /* ChangeCipherSpec */
            rec[0] = 20; rec[1] = 0x03; rec[2] = 0x03;
            rec[3] = 0x00; rec[4] = 0x01; rec[5] = 0x01;
            rec_len = 6;
        } else if (pick < 80) {
            /* Alert */
            rec[0] = 21; rec[1] = 0x03; rec[2] = 0x03;
            rec[3] = 0x00; rec[4] = 0x02;
            rec[5] = (uint8_t)(1u + splitmix64(&rng) % 2u);  /* level 1/2 */
            rec[6] = (uint8_t)(splitmix64(&rng) & 0xffu);
            rec_len = 7;
        } else {
            /* Handshake: 一条记录内打包 1~3 条 Finished(msg_type 20) */
            unsigned msgs = 1u + (unsigned)(splitmix64(&rng) % 3u);
            size_t body = 0;
            for (unsigned m = 0; m < msgs; m++) {
                uint32_t ml = 16u + (uint32_t)(splitmix64(&rng) % 256u);
                rec[5u + body] = 20;
                rec[5u + body + 1] = (uint8_t)(ml >> 16);
                rec[5u + body + 2] = (uint8_t)(ml >> 8);
                rec[5u + body + 3] = (uint8_t)(ml & 0xffu);
                for (uint32_t i = 0; i < ml; i++) {
                    rec[5u + body + 4u + i] =
                        (uint8_t)(splitmix64(&rng) & 0xffu);
                }
                body += 4u + ml;
            }
            rec[0] = 22; rec[1] = 0x03; rec[2] = 0x03;
            rec[3] = (uint8_t)(body >> 8);
            rec[4] = (uint8_t)(body & 0xffu);
            rec_len = 5u + body;
        }
        inner_bytes += rec_len;

        /* 将该记录随机切成 1~3 个外层帧, 模拟连接间交错投递 */
        size_t sent = 0;
        unsigned parts = 1u + (unsigned)(splitmix64(&rng) % 3u);
        for (unsigned part = 0; part < parts && sent < rec_len; part++) {
            int last_part = (part + 1u == parts);
            size_t remain = rec_len - sent;
            size_t plen = last_part ? remain
                                    : (size_t)(splitmix64(&rng) % (remain + 1u));
            while (glen + 8u + plen > sizeof(gen)) {
                if (feed_outer(gen, glen) != 0) return 1;
                glen = 0;
            }
            gen[glen] = 'T'; gen[glen + 1] = 'L';
            gen[glen + 2] = 0;
            gen[glen + 3] = 0;
            gen[glen + 4] = (uint8_t)(cid >> 8);
            gen[glen + 5] = (uint8_t)(cid & 0xffu);
            gen[glen + 6] = (uint8_t)(plen >> 8);
            gen[glen + 7] = (uint8_t)(plen & 0xffu);
            memcpy(gen + glen + 8u, rec + sent, plen);
            glen += 8u + plen;
            sent += plen;
        }
        cid = (uint16_t)((cid + 1u) % BENCH_CONNS);
    }

    /* 全部连接 EOF */
    for (uint16_t c = 0; c < BENCH_CONNS; c++) {
        while (glen + 8u > sizeof(gen)) {
            if (feed_outer(gen, glen) != 0) return 1;
            glen = 0;
        }
        gen[glen] = 'T'; gen[glen + 1] = 'L';
        gen[glen + 2] = 0x01; gen[glen + 3] = 0;
        gen[glen + 4] = 0x00; gen[glen + 5] = (uint8_t)c;
        gen[glen + 6] = 0x00; gen[glen + 7] = 0x00;
        glen += 8u;
    }
    if (feed_outer(gen, glen) != 0) return 1;
    if (finalize_outer() != 0) return 1;

    clock_gettime(CLOCK_MONOTONIC, &t1);
    double sec = (double)(t1.tv_sec - t0.tv_sec) +
                 (double)(t1.tv_nsec - t0.tv_nsec) * 1e-9;
    double mib = (double)inner_bytes / (1024.0 * 1024.0);
    printf("{\"ok\":true,\"bytes\":%zu,\"events\":%llu,\"seconds\":%.6f,"
           "\"mib_per_sec\":%.2f}\n",
           inner_bytes, (unsigned long long)g_events, sec,
           mib / (sec > 1e-9 ? sec : 1e-9));
    g_quiet = 0;
    return 0;
}

/* ------------------------------- main ------------------------------- */

int main(int argc, char **argv) {
    if (argc >= 3 && strcmp(argv[1], "parse") == 0) {
        int mode = 0;                  /* 0=整块 1=固定 2=随机 */
        size_t fixed_chunk = 1;
        uint64_t seed = 0;
        unsigned rand_max = 1;
        for (int i = 3; i < argc; i++) {
            if (strcmp(argv[i], "--chunk-size") == 0 && i + 1 < argc) {
                long v = strtol(argv[++i], NULL, 10);
                if (v < 1) v = 1;
                mode = 1;
                fixed_chunk = (size_t)v;
            } else if (strcmp(argv[i], "--rand-chunk") == 0 && i + 2 < argc) {
                seed = (uint64_t)strtoull(argv[++i], NULL, 10);
                long v = strtol(argv[++i], NULL, 10);
                if (v < 1) v = 1;
                mode = 2;
                rand_max = (unsigned)v;
            }
        }
        return parse_file(argv[2], mode, fixed_chunk, seed, rand_max);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: tlsrec <parse file | bench>\n");
    return 2;
}
