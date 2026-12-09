#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* ===================== Constants (see README wire spec) ===================== */

#define FNV_OFFSET 0xcbf29ce484222325ULL
#define FNV_PRIME  0x100000001b3ULL

#define NCHAN        64
#define MAX_PAYLOAD  (4U * 1024U * 1024U)   /* 4 MiB single-frame payload cap */
#define READBUF_CAP  (16U * 1024U)

/* Inner frame parser states. */
enum {
    H_B0 = 0, H_B1, H_LEN16, H_LEN64, H_MASK, P_DATA, P_CLOSE_STATUS
};
/* Per-channel message states. */
enum {
    MSG_IDLE = 0, MSG_TEXT, MSG_BINARY
};
/* Outer mux parser states. */
enum {
    M_MAGIC0 = 0, M_MAGIC1, M_CH0, M_CH1, M_CLEN0, M_CLEN1, M_PAYLOAD
};

/* ===================== FNV-1a 64 ===================== */

static inline uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        h ^= (uint64_t)p[i];
        h *= FNV_PRIME;
    }
    return h;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

/* ===================== Incremental strict RFC 3629 UTF-8 ===================== */

typedef struct {
    uint32_t need;   /* remaining continuation bytes expected */
    uint32_t cp;     /* codepoint accumulator */
    uint32_t min_cp; /* minimum legal codepoint for the current sequence */
} utf8_t;

static inline void utf8_reset(utf8_t *u) {
    u->need = 0; u->cp = 0; u->min_cp = 0;
}

/* Feed one byte; returns 1 while valid so far, 0 on any protocol violation. */
static inline int utf8_put(utf8_t *u, uint8_t b) {
    if (u->need == 0) {
        if (b < 0x80) {
            return 1;
        } else if ((b & 0xE0) == 0xC0) {          /* C2..DF: 2-byte */
            if (b < 0xC2) return 0;                /* C0/C1 overlong */
            u->need = 1; u->min_cp = 0x80;
            u->cp = (uint32_t)(b & 0x1F);
        } else if ((b & 0xF0) == 0xE0) {          /* E0..EF: 3-byte */
            u->need = 2; u->min_cp = 0x800;
            u->cp = (uint32_t)(b & 0x0F);
        } else if ((b & 0xF8) == 0xF0) {          /* F0..F4: 4-byte */
            if (b > 0xF4) return 0;                /* > U+10FFFF */
            u->need = 3; u->min_cp = 0x10000;
            u->cp = (uint32_t)(b & 0x07);
        } else {
            return 0;                              /* lead 0xF8+ / lone continuation */
        }
        return 1;
    }
    if ((b & 0xC0) != 0x80) return 0;             /* missing continuation */
    u->cp = (u->cp << 6) | (uint32_t)(b & 0x3F);
    if (--u->need == 0) {
        if (u->cp < u->min_cp) return 0;          /* overlong encoding */
        if (u->cp >= 0xD800 && u->cp <= 0xDFFF) return 0; /* surrogate */
        if (u->cp > 0x10FFFF) return 0;
        utf8_reset(u);
    }
    return 1;
}

/*
 * E0 / F0 / F4 first-continuation bounds: min_cp enforces that E0 sequences
 * need a second byte >= A0 (else overlong), F0 needs >= 90, and the 0x10FFFF
 * cap rejects F4 90..BF overflow. All paths therefore implement strict
 * RFC 3629, including multibyte sequences split across arbitrary fragments.
 */

/* ===================== Per-channel state ===================== */

typedef struct engine_s engine_t;

typedef struct {
    int      dead;          /* permanently isolated after first channel error */
    int      touched;       /* saw at least one mux byte */
    int      state;         /* inner frame parser state */
    int      msg;           /* MSG_IDLE / MSG_TEXT / MSG_BINARY */
    uint8_t  hdr[10];       /* extended length / mask scratch */
    int      hlen;          /* scratch valid length */
    int      fin;
    int      opcode;
    int      masked;
    uint8_t  mask[4];
    uint64_t mask_phase;    /* payload index modulo 4 for the current frame */
    uint64_t total;         /* payload bytes of current frame */
    uint64_t seen;          /* payload bytes consumed from current frame */
    uint64_t msg_bytes;     /* accumulated data-message length */
    uint64_t fnv;           /* accumulated FNV-1a of current data message */
    uint64_t ctl_fnv;       /* FNV-1a of the current control frame */
    utf8_t   utf8;          /* incremental text-message validator */
    utf8_t   cutf8;         /* incremental close-reason validator */
    uint8_t  close_status[2];
    int      close_got;
} chan_t;

struct engine_s {
    chan_t chans[NCHAN];
    int    mstate;
    uint8_t mhdr[6];
    int    cur_chan;
    uint64_t m_remain;
    int    fatal;
    int    quiet;     /* bench mode: count/hash events without stdout writes */
    /* output accounting shared by parse and bench */
    uint64_t events;
    uint64_t digest;        /* FNV-1a over every emitted NDJSON line */
};

/* ===================== Event emission ===================== */

static inline void emit_line(engine_t *e, const char *s, size_t n) {
    if (!e->quiet) fwrite(s, 1, n, stdout);
    e->events++;
    e->digest = fnv1a_update(e->digest, (const uint8_t *)s, n);
}

static inline void emit_data(engine_t *e, int c, const char *kind,
                             uint64_t bytes, uint64_t h) {
    char buf[160];
    int n = snprintf(buf, sizeof(buf),
                     "{\"chan\":%d,\"type\":\"%s\",\"bytes\":%llu,\"fnv64\":\"%016llx\"}\n",
                     c, kind, (unsigned long long)bytes, (unsigned long long)h);
    emit_line(e, buf, (size_t)n);
}

static inline void emit_close(engine_t *e, int c, uint16_t status,
                              uint64_t rbytes, uint64_t h) {
    char buf[160];
    int n = snprintf(buf, sizeof(buf),
                     "{\"chan\":%d,\"type\":\"close\",\"status\":%u,\"bytes\":%llu,\"fnv64\":\"%016llx\"}\n",
                     c, (unsigned)status, (unsigned long long)rbytes,
                     (unsigned long long)h);
    emit_line(e, buf, (size_t)n);
}

static inline void fail_mux(engine_t *e, const char *code) {
    char buf[80];
    int n = snprintf(buf, sizeof(buf),
                     "{\"chan\":-1,\"type\":\"error\",\"code\":\"%s\"}\n", code);
    emit_line(e, buf, (size_t)n);
    e->fatal = 1;
}

static inline void fail_chan(engine_t *e, int c, const char *code) {
    chan_t *ch = &e->chans[c];
    if (ch->dead) return;
    ch->dead = 1;
    char buf[96];
    int n = snprintf(buf, sizeof(buf),
                     "{\"chan\":%d,\"type\":\"error\",\"code\":\"%s\"}\n", c, code);
    emit_line(e, buf, (size_t)n);
}

/* ===================== Inner frame machinery ===================== */

static void begin_payload(engine_t *e, int c);
static void end_frame(engine_t *e, int c);

static void begin_payload(engine_t *e, int c) {
    chan_t *ch = &e->chans[c];
    ch->seen = 0;
    ch->mask_phase = 0;
    ch->close_got = 0;
    if (ch->total == 0) {
        /* Zero-length frame: control frames (incl. empty close) complete now;
         * data frames only emit when FIN closes the (possibly accumulated) msg. */
        if (ch->opcode >= 0x8 || ch->fin)
            end_frame(e, c);
        else
            ch->state = H_B0;
        return;
    }
    if (ch->opcode == 0x1 || ch->opcode == 0x2 || ch->opcode == 0x0) {
        ch->state = P_DATA;
        return;
    }
    /* Control frame: close reserves its first two payload bytes for status. */
    if (ch->opcode == 0x8 && ch->total >= 2)
        ch->state = P_CLOSE_STATUS;
    else
        ch->state = P_DATA;
}

static void end_frame(engine_t *e, int c) {
    chan_t *ch = &e->chans[c];
    int op = ch->opcode;

    if (op == 0x8) {
        /* A reason ending mid-sequence is invalid UTF-8 even at frame end. */
        if (ch->cutf8.need != 0) {
            fail_chan(e, c, "BAD_UTF8");
            return;
        }
        uint16_t status = 0;
        uint64_t rbytes = 0, rh = FNV_OFFSET;
        if (ch->total >= 2) {
            status = (uint16_t)(((uint16_t)ch->close_status[0] << 8) |
                                ch->close_status[1]);
            rbytes = ch->total - 2;
            rh = ch->ctl_fnv;
        }
        emit_close(e, c, status, rbytes, rh);
        ch->state = H_B0;
        return;
    }
    if (op == 0x9 || op == 0xA) {
        emit_data(e, c, op == 0x9 ? "ping" : "pong", ch->total, ch->ctl_fnv);
        ch->state = H_B0;
        return;
    }

    /* Data / continuation frame: merge into the in-progress message. */
    if (ch->fin) {
        const char *kind = (ch->msg == MSG_TEXT) ? "text" : "binary";
        if (ch->msg == MSG_TEXT && (ch->utf8.need != 0)) {
            fail_chan(e, c, "BAD_UTF8");          /* truncated multibyte at end */
            return;
        }
        emit_data(e, c, kind, ch->msg_bytes, ch->fnv);
        ch->msg = MSG_IDLE;
        utf8_reset(&ch->utf8);
        ch->msg_bytes = 0;
        ch->fnv = FNV_OFFSET;
    }
    ch->state = H_B0;
}

/* Feed one already-unmasked payload byte. */
static inline void payload_byte(engine_t *e, int c, uint8_t v) {
    chan_t *ch = &e->chans[c];
    int op = ch->opcode;

    if (op == 0x8) {
        if (ch->seen < 2) {
            ch->close_status[ch->close_got++] = v;
        } else {
            if (!utf8_put(&ch->cutf8, v)) { fail_chan(e, c, "BAD_UTF8"); return; }
            ch->ctl_fnv ^= (uint64_t)v;
            ch->ctl_fnv *= FNV_PRIME;
        }
    } else if (op == 0x1 || op == 0x2 || op == 0x0) {
        if (ch->msg == MSG_TEXT && !utf8_put(&ch->utf8, v)) {
            fail_chan(e, c, "BAD_UTF8");
            return;
        }
        ch->fnv ^= (uint64_t)v;
        ch->fnv *= FNV_PRIME;
        ch->msg_bytes++;
    } else { /* ping / pong */
        ch->ctl_fnv ^= (uint64_t)v;
        ch->ctl_fnv *= FNV_PRIME;
    }
    ch->seen++;
    if (ch->seen == ch->total) end_frame(e, c);
}

/* Consume one inner-stream byte belonging to channel c. */
static inline void chan_byte(engine_t *e, int c, uint8_t b) {
    chan_t *ch = &e->chans[c];

    switch (ch->state) {
    case H_B0:
        if (b & 0x70) { fail_chan(e, c, "BAD_RSV"); return; }
        ch->fin = (b >> 7) & 1;
        ch->opcode = b & 0x0F;
        switch (ch->opcode) {
        case 0x0: case 0x1: case 0x2:
        case 0x8: case 0x9: case 0xA:
            break;
        default:
            fail_chan(e, c, "BAD_OPCODE");
            return;
        }
        if (ch->opcode >= 0x8) {
            if (!ch->fin) { fail_chan(e, c, "BAD_CONTROL"); return; }
        } else if (ch->opcode == 0x0) {
            if (ch->msg == MSG_IDLE) { fail_chan(e, c, "UNEXPECTED_CONT"); return; }
        } else { /* 0x1 / 0x2 */
            if (ch->msg != MSG_IDLE) { fail_chan(e, c, "BAD_FRAGMENT"); return; }
            ch->msg = (ch->opcode == 0x1) ? MSG_TEXT : MSG_BINARY;
            ch->msg_bytes = 0;
            ch->fnv = FNV_OFFSET;
            utf8_reset(&ch->utf8);
        }
        ch->state = H_B1;
        return;

    case H_B1: {
        ch->masked = (b >> 7) & 1;
        uint8_t len7 = (uint8_t)(b & 0x7F);
        if (ch->opcode >= 0x8 && len7 > 125) {
            fail_chan(e, c, "BAD_CONTROL");
            return;
        }
        if (len7 < 126) {
            ch->total = len7;
            ch->hlen = 0;
            if (ch->masked) ch->state = H_MASK;
            else {
                if (ch->opcode == 0x8 && ch->total == 1) {
                    fail_chan(e, c, "BAD_CLOSE");
                    return;
                }
                if (ch->opcode >= 0x8) {
                    ch->ctl_fnv = FNV_OFFSET;
                    utf8_reset(&ch->cutf8);
                }
                begin_payload(e, c);
            }
        } else if (len7 == 126) {
            ch->hlen = 0;
            ch->state = H_LEN16;
        } else {
            ch->hlen = 0;
            ch->state = H_LEN64;
        }
        return;
    }

    case H_LEN16:
        ch->hdr[ch->hlen++] = b;
        if (ch->hlen == 2) {
            uint64_t plen = ((uint64_t)ch->hdr[0] << 8) | ch->hdr[1];
            if (plen < 126) { fail_chan(e, c, "NON_MINIMAL_LEN"); return; }
            if (plen > MAX_PAYLOAD) { fail_chan(e, c, "FRAME_TOO_LARGE"); return; }
            ch->total = plen;
            ch->hlen = 0;
            if (ch->masked) ch->state = H_MASK;
            else {
                if (ch->opcode == 0x8 && plen == 1) { fail_chan(e, c, "BAD_CLOSE"); return; }
                if (ch->opcode >= 0x8) {
                    ch->ctl_fnv = FNV_OFFSET;
                    utf8_reset(&ch->cutf8);
                }
                begin_payload(e, c);
            }
        }
        return;

    case H_LEN64:
        ch->hdr[ch->hlen++] = b;
        if (ch->hlen == 8) {
            uint64_t plen = 0;
            for (int k = 0; k < 8; ++k)
                plen = (plen << 8) | ch->hdr[k];
            if (ch->hdr[0] & 0x80) { fail_chan(e, c, "NON_MINIMAL_LEN"); return; }
            if (plen < 65536) { fail_chan(e, c, "NON_MINIMAL_LEN"); return; }
            if (plen > MAX_PAYLOAD) { fail_chan(e, c, "FRAME_TOO_LARGE"); return; }
            ch->total = plen;
            ch->hlen = 0;
            if (ch->masked) ch->state = H_MASK;
            else {
                if (ch->opcode == 0x8 && plen == 1) { fail_chan(e, c, "BAD_CLOSE"); return; }
                if (ch->opcode >= 0x8) {
                    ch->ctl_fnv = FNV_OFFSET;
                    utf8_reset(&ch->cutf8);
                }
                begin_payload(e, c);
            }
        }
        return;

    case H_MASK:
        ch->mask[ch->hlen++] = b;
        if (ch->hlen == 4) {
            if (ch->opcode == 0x8 && ch->total == 1) { fail_chan(e, c, "BAD_CLOSE"); return; }
            if (ch->opcode >= 0x8) {
                ch->ctl_fnv = FNV_OFFSET;
                utf8_reset(&ch->cutf8);
            }
            begin_payload(e, c);
        }
        return;

    case P_CLOSE_STATUS: {
        /* Close status bytes are payload too, so the mask still applies. */
        uint8_t cv = ch->masked
            ? (uint8_t)(b ^ ch->mask[ch->mask_phase & 3])
            : b;
        ch->mask_phase++;
        if (ch->seen == 0) {
            ch->close_status[0] = cv;
            ch->close_got = 1;
            ch->seen = 1;
            if (ch->total == 1) { /* unreachable: length-1 closes rejected earlier */
                fail_chan(e, c, "BAD_CLOSE");
                return;
            }
            return;
        }
        ch->close_status[1] = cv;
        ch->close_got = 2;
        ch->seen = 2;
        {
            uint16_t st = (uint16_t)(((uint16_t)ch->close_status[0] << 8) | cv);
            int ok = (st >= 1000 && st <= 1003) ||
                     (st >= 1007 && st <= 1011) ||
                     (st >= 3000 && st <= 4999);
            if (!ok) { fail_chan(e, c, "BAD_CLOSE"); return; }
        }
        if (ch->seen == ch->total) end_frame(e, c);
        else ch->state = P_DATA;
        return;
    }

    case P_DATA: {
        uint8_t v = ch->masked
            ? (uint8_t)(b ^ ch->mask[ch->mask_phase & 3])
            : b;
        ch->mask_phase++;
        payload_byte(e, c, v);
        return;
    }
    }
}

/* ===================== Outer mux state machine ===================== */

static inline void mux_byte(engine_t *e, uint8_t b) {
    switch (e->mstate) {
    case M_MAGIC0:
        e->mhdr[0] = b;
        if (b != 'W') { fail_mux(e, "BAD_MUX"); return; }
        e->mstate = M_MAGIC1;
        return;
    case M_MAGIC1:
        e->mhdr[1] = b;
        if (b != 'S') { fail_mux(e, "BAD_MUX"); return; }
        e->mstate = M_CH0;
        return;
    case M_CH0:
        e->mhdr[2] = b;
        e->mstate = M_CH1;
        return;
    case M_CH1:
        e->mhdr[3] = b;
        e->mstate = M_CLEN0;
        return;
    case M_CLEN0:
        e->mhdr[4] = b;
        e->mstate = M_CLEN1;
        return;
    case M_CLEN1: {
        e->mhdr[5] = b;
        uint16_t cid = (uint16_t)(((uint16_t)e->mhdr[2] << 8) | e->mhdr[3]);
        uint16_t clen = (uint16_t)(((uint16_t)e->mhdr[4] << 8) | e->mhdr[5]);
        if (cid >= NCHAN) { fail_mux(e, "BAD_MUX"); return; }
        e->cur_chan = cid;
        e->m_remain = clen;
        e->chans[cid].touched = 1;
        e->mstate = (clen == 0) ? M_MAGIC0 : M_PAYLOAD;
        return;
    }
    case M_PAYLOAD:
        /* Dead channels keep consuming their mux bytes in isolation. */
        if (!e->chans[e->cur_chan].dead)
            chan_byte(e, e->cur_chan, b);
        e->m_remain--;
        if (e->m_remain == 0) e->mstate = M_MAGIC0;
        return;
    }
}

static void engine_feed(engine_t *e, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        mux_byte(e, p[i]);
        if (e->fatal) return;
    }
}

/* EOF handling: residual outer frame or unfinished inner frames/messages. */
static int engine_finish(engine_t *e) {
    if (e->fatal) return 1;
    if (e->mstate != M_MAGIC0) {                 /* truncated outer encapsulation */
        fail_mux(e, "TRUNCATED");
        return 1;
    }
    for (int c = 0; c < NCHAN; ++c) {
        chan_t *ch = &e->chans[c];
        if (ch->dead || !ch->touched) continue;
        if (ch->state != H_B0 || ch->msg != MSG_IDLE)
            fail_chan(e, c, "TRUNCATED");
    }
    return 0;
}

/* ===================== parse command ===================== */

static uint64_t xorshift64(uint64_t *s) {
    uint64_t x = *s;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    *s = x;
    return x;
}

static int run_parse(FILE *fp, size_t chunk_size, int rand_mode,
                     uint64_t seed, uint64_t rmax) {
    engine_t e;
    memset(&e, 0, sizeof(e));
    uint8_t buf[READBUF_CAP];
    int rc = 0;

    for (;;) {
        size_t want;
        if (rand_mode) {
            want = (size_t)(xorshift64(&seed) % rmax) + 1;
            if (want > sizeof(buf)) want = sizeof(buf);
        } else {
            want = (chunk_size > 0 && chunk_size < sizeof(buf))
                   ? chunk_size : sizeof(buf);
        }
        size_t got = fread(buf, 1, want, fp);
        if (got == 0) break;
        engine_feed(&e, buf, got);
        if (e.fatal) { rc = 1; break; }
    }
    if (rc == 0) rc = engine_finish(&e);
    fflush(stdout);
    return rc;
}

/* ===================== bench: streaming 32 MiB mixed masked stream ======== */

/*
 * The stream is generated and parsed incrementally (never materialized):
 *   - outer mux chunks are 64 bytes each (6-byte mux header + 58 payload)
 *   - each chunk carries bytes of exactly one WS frame, so a frame spans mux
 *     boundaries and adjacent chunks may target different channels
 *   - opcodes rotate text/binary/ping/pong; text is periodically fragmented
 *     into FIN=0 text + continuation
 *   - every frame is masked with a deterministic key, payloads masked on wire
 * The same engine_feed() path used by `parse` consumes the bytes, so bench
 * exercises the real incremental multi-channel parser.
 */

#define BENCH_TARGET (32UL * 1024UL * 1024UL)
#define CHUNK_TOTAL  64
#define CHUNK_PAY    (CHUNK_TOTAL - 6)
#define WS_PAYLEN    52
#define WS_FRAMELEN  (2 + 4 + WS_PAYLEN)   /* 58 == CHUNK_PAY */

static int run_bench(void) {
    engine_t e;
    memset(&e, 0, sizeof(e));
    e.quiet = 1;   /* suppress per-event stdout; summary is printed at the end */

    uint8_t chunk[CHUNK_TOTAL];
    uint32_t seq = 0;
    size_t produced = 0;
    double t0 = now_sec();

    while (produced < BENCH_TARGET) {
        /*
         * Frames are grouped in blocks of 100; a FIN=0 text at slot 99 is
         * closed by the continuation at the next block's slot 0, so that
         * continuation inherits the previous block's channel. All other
         * frames use the current block's channel, which rotates across 64.
         */
        uint32_t block = seq / 100;
        int slot = (int)(seq % 100);
        int cid = (int)(((slot == 0 && seq != 0) ? block - 1 : block) % NCHAN);
        int opcode, fin;
        if (slot == 99) {
            opcode = 0x1; fin = 0;                 /* fragmented text start      */
        } else if (slot == 0 && seq != 0) {
            opcode = 0x0; fin = 1;                 /* its continuation, same cid  */
        } else if (seq % 11 == 5) {
            opcode = 0x9; fin = 1;                 /* ping */
        } else if (seq % 13 == 7) {
            opcode = 0xA; fin = 1;                 /* pong */
        } else if (seq % 7 == 3) {
            opcode = 0x2; fin = 1;                 /* binary */
        } else {
            opcode = 0x1; fin = 1;                 /* text */
        }

        uint8_t mask[4];
        for (int k = 0; k < 4; ++k)
            mask[k] = (uint8_t)((seq * 1103515245u + 12345u +
                                 (uint32_t)k * 2654435761u) >> (k * 7));
        uint8_t payload[WS_PAYLEN];
        for (int i = 0; i < WS_PAYLEN; ++i)
            payload[i] = (uint8_t)('a' + ((seq + i) % 26));

        chunk[0] = 'W'; chunk[1] = 'S';
        chunk[2] = (uint8_t)(cid >> 8); chunk[3] = (uint8_t)(cid & 0xFF);
        chunk[4] = (uint8_t)(WS_FRAMELEN >> 8);
        chunk[5] = (uint8_t)(WS_FRAMELEN & 0xFF);
        chunk[6] = (uint8_t)((fin ? 0x80 : 0x00) | (opcode & 0x0F));
        chunk[7] = (uint8_t)(0x80 | WS_PAYLEN);
        chunk[8]  = mask[0]; chunk[9]  = mask[1];
        chunk[10] = mask[2]; chunk[11] = mask[3];
        for (int i = 0; i < WS_PAYLEN; ++i)
            chunk[12 + i] = (uint8_t)(payload[i] ^ mask[i & 3]);

        engine_feed(&e, chunk, CHUNK_TOTAL);
        produced += CHUNK_TOTAL;
        seq++;
    }
    int rc = engine_finish(&e);
    double sec = now_sec() - t0;
    double mib_s = ((double)produced / (1024.0 * 1024.0)) / (sec > 1e-9 ? sec : 1e-9);
    printf("{\"ok\":true,\"bytes\":%zu,\"events\":%llu,\"digest\":\"%016llx\","
           "\"seconds\":%.6f,\"mib_per_sec\":%.2f}\n",
           produced, (unsigned long long)e.events, (unsigned long long)e.digest,
           sec, mib_s);
    return rc;
}

/* ===================== entry point ===================== */

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: wsstream <parse <file|->|bench>\n");
        return 2;
    }
    if (strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    if (strcmp(argv[1], "parse") == 0 && argc >= 3) {
        size_t chunk = 0;
        int rand_mode = 0;
        uint64_t seed = 1, rmax = 16;
        for (int i = 3; i < argc; ++i) {
            if (strcmp(argv[i], "--chunk-size") == 0 && i + 1 < argc) {
                chunk = (size_t)strtoull(argv[++i], NULL, 10);
            } else if (strcmp(argv[i], "--rand-chunk") == 0 && i + 2 < argc) {
                rand_mode = 1;
                seed = (uint64_t)strtoull(argv[++i], NULL, 10);
                rmax = (uint64_t)strtoull(argv[++i], NULL, 10);
                if (rmax == 0) rmax = 1;
            }
        }
        FILE *fp = (strcmp(argv[2], "-") == 0) ? stdin : fopen(argv[2], "rb");
        if (!fp) return 1;
        int rc = run_parse(fp, chunk, rand_mode, seed, rmax);
        if (fp != stdin) fclose(fp);
        return rc;
    }
    return 2;
}
