/*
 * ssejson - multi-channel SSE streaming parser (C11)
 *
 * Fully streaming, chunk-boundary independent state machine:
 *   layer 1: SSE framing (BOM, \r\n / \n / \r line ends, fields, dispatch,
 *            oversized-event quarantine, [DONE])
 *   layer 2: strict JSON object parser for {"ch":0..31,"delta":"..."}
 *   layer 3: 32 independent per-channel text state machines
 *            (TEXT / <think> / <tool_call ...> with JSON-string-aware close)
 *
 * No input-sized allocation: all working storage is fixed/small, so RSS stays
 * flat regardless of stream length. Identical bytes produce identical results
 * for whole-buffer, byte-at-a-time and arbitrary random chunking.
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* ------------------------------------------------------------------ */
/* constants                                                           */
/* ------------------------------------------------------------------ */

#define FNV_OFF 14695981039346656037ULL
#define FNV_PRIME 1099511628211ULL

#define NCH 32                 /* channels 0..31 */
#define MAX_EVENT_DATA 65536   /* event data limit (strictly greater = drop) */
#define LINE_CAP 66000         /* line scratch cap */
#define TAG_CAP 16             /* longest matched marker "</tool_call>" = 12 */
#define ATTR_CAP 65536         /* per-channel tool-tag attribute cap */
#define READ_CAP (1u << 16)    /* streaming read buffer: 64 KiB */

#define LEN_THINK_OPEN 7       /* strlen("<think>") */
#define LEN_TOOL_OPEN 10       /* strlen("<tool_call") */
#define LEN_THINK_CLOSE 8      /* strlen("</think>") */
#define LEN_TOOL_CLOSE 12      /* strlen("</tool_call>") */

enum { ST_TEXT = 0, ST_THINK, ST_TAG, ST_BODY };

/* ------------------------------------------------------------------ */
/* FNV-1a 64                                                           */
/* ------------------------------------------------------------------ */

static inline uint64_t fnv_byte(uint64_t h, uint8_t b) {
    return (h ^ b) * FNV_PRIME;
}
static inline uint64_t fnv_mem(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) h = fnv_byte(h, p[i]);
    return h;
}

/* ------------------------------------------------------------------ */
/* global statistics                                                   */
/* ------------------------------------------------------------------ */

typedef struct {
    uint64_t events, tool_calls, text_bytes, think_bytes, errors;
    uint64_t text_dig, think_dig, tool_dig;
} Stats;

/* ------------------------------------------------------------------ */
/* per-channel text state machine                                      */
/* ------------------------------------------------------------------ */

typedef struct {
    int state;

    /* generic tag matcher (TEXT/THINK/BODY), holds matched marker bytes */
    uint8_t tag[TAG_CAP];
    size_t taglen;

    /* JSON string lexer while inside a tool body */
    int in_string;
    int esc;

    /* opening <tool_call ...> attribute accumulation */
    uint8_t *attr;
    size_t attrlen, attrcap;
    int in_qattr;
    int attr_overflow;

    /* id / name captured from the opening tag */
    uint8_t id[256];
    size_t idlen;
    uint8_t name[256];
    size_t namelen;
    int have_id, have_name;

    /* per-tool local FNV-1a over: ch, NUL, id, NUL, name, NUL, payload */
    uint64_t tool_hash;
} Channel;

typedef struct {
    Stats st;
    Channel ch[NCH];
    /* JSON decode scratch (single event at a time) */
    uint8_t *jbuf;
    size_t jcap;
    /* SSE frame layer */
    uint8_t *line;
    size_t linelen;
    int line_overflow;
    uint8_t *data;
    size_t datalen;
    int have_data;
    int oversized;
    int last_cr;
    int bom_left; /* bytes of the 3-byte BOM still expected at stream start */
} Engine;

/* ------------------------------------------------------------------ */
/* engine lifecycle                                                    */
/* ------------------------------------------------------------------ */

static int engine_init(Engine *e) {
    memset(e, 0, sizeof(*e));
    e->st.text_dig = FNV_OFF;
    e->st.think_dig = FNV_OFF;
    e->st.tool_dig = FNV_OFF;
    e->bom_left = 3;
    e->jcap = MAX_EVENT_DATA * 4u + 16u;
    e->jbuf = (uint8_t *)malloc(e->jcap);
    e->line = (uint8_t *)malloc(LINE_CAP);
    e->data = (uint8_t *)malloc(MAX_EVENT_DATA + 1);
    if (!e->jbuf || !e->line || !e->data) return -1;
    for (int c = 0; c < NCH; c++) {
        e->ch[c].attrcap = 256;
        e->ch[c].attr = (uint8_t *)malloc(e->ch[c].attrcap);
        if (!e->ch[c].attr) return -1;
    }
    return 0;
}

static void engine_free(Engine *e) {
    free(e->jbuf);
    free(e->line);
    free(e->data);
    for (int c = 0; c < NCH; c++) free(e->ch[c].attr);
    memset(e, 0, sizeof(*e));
}

static inline void add_text(Engine *e, uint8_t b) {
    e->st.text_bytes++;
    e->st.text_dig = fnv_byte(e->st.text_dig, b);
}
static inline void add_think(Engine *e, uint8_t b) {
    e->st.think_bytes++;
    e->st.think_dig = fnv_byte(e->st.think_dig, b);
}

static void reset_channel(Engine *e, int c) {
    Channel *ch = &e->ch[c];
    ch->state = ST_TEXT;
    ch->taglen = 0;
    ch->in_string = ch->esc = 0;
    ch->attrlen = 0;
    ch->in_qattr = 0;
    ch->attr_overflow = 0;
    ch->idlen = ch->namelen = 0;
    ch->have_id = ch->have_name = 0;
    ch->tool_hash = 0;
}

/* ------------------------------------------------------------------ */
/* opening tool tag: attribute parsing                                 */
/* ------------------------------------------------------------------ */

static void open_tool(Engine *e, int c) {
    Channel *ch = &e->ch[c];

    ch->have_id = ch->have_name = 0;
    ch->idlen = ch->namelen = 0;

    /* scan key="value" pairs; quote boundaries are respected so '>' and
       spaces inside a value never terminate the opening tag */
    size_t i = LEN_TOOL_OPEN; /* skip "<tool_call" */
    while (i < ch->attrlen) {
        while (i < ch->attrlen &&
               (ch->attr[i] == ' ' || ch->attr[i] == '\t'))
            i++;
        if (i >= ch->attrlen) break;
        size_t ks = i;
        while (i < ch->attrlen && ch->attr[i] != '=' &&
               ch->attr[i] != ' ' && ch->attr[i] != '\t')
            i++;
        size_t ke = i;
        while (i < ch->attrlen &&
               (ch->attr[i] == ' ' || ch->attr[i] == '\t'))
            i++;
        if (i >= ch->attrlen || ch->attr[i] != '=') {
            i = ke + 1; /* skip malformed token, guarantee progress */
            continue;
        }
        i++; /* '=' */
        while (i < ch->attrlen &&
               (ch->attr[i] == ' ' || ch->attr[i] == '\t'))
            i++;
        if (i >= ch->attrlen || ch->attr[i] != '"') continue;
        i++;
        size_t vs = i;
        while (i < ch->attrlen && ch->attr[i] != '"') i++;
        size_t ve = (i < ch->attrlen) ? i : ch->attrlen;
        if (i < ch->attrlen) i++; /* closing quote */

        size_t klen = ke - ks;
        size_t vlen = ve - vs;
        if (klen == 2 && memcmp(ch->attr + ks, "id", 2) == 0) {
            if (vlen < sizeof(ch->id)) {
                memcpy(ch->id, ch->attr + vs, vlen);
                ch->idlen = vlen;
                ch->have_id = 1;
            }
        } else if (klen == 4 && memcmp(ch->attr + ks, "name", 4) == 0) {
            if (vlen < sizeof(ch->name)) {
                memcpy(ch->name, ch->attr + vs, vlen);
                ch->namelen = vlen;
                ch->have_name = 1;
            }
        }
    }

    /* begin local per-tool hash: ch, NUL, id, NUL, name, NUL */
    uint64_t h = FNV_OFF;
    h = fnv_byte(h, (uint8_t)c);
    h = fnv_byte(h, 0);
    h = fnv_mem(h, ch->id, ch->idlen);
    h = fnv_byte(h, 0);
    h = fnv_mem(h, ch->name, ch->namelen);
    h = fnv_byte(h, 0);
    ch->tool_hash = h;

    ch->attrlen = 0;
    ch->in_qattr = 0;
    ch->attr_overflow = 0;
    ch->state = ST_BODY;
    ch->taglen = 0;
    ch->in_string = 0;
    ch->esc = 0;
}

static void close_tool(Engine *e, int c) {
    Channel *ch = &e->ch[c];
    e->st.tool_calls++;
    /* fold the completed tool's local digest (little endian bytes) into the
       global tool digest, in completion order */
    uint64_t h = ch->tool_hash;
    for (int k = 0; k < 8; k++) {
        e->st.tool_dig = fnv_byte(e->st.tool_dig, (uint8_t)(h & 0xffu));
        h >>= 8;
    }
    reset_channel(e, c);
}

/* ------------------------------------------------------------------ */
/* per-channel byte ingestion                                          */
/* ------------------------------------------------------------------ */

static void chan_feed(Engine *e, int c, const uint8_t *buf, size_t len) {
    Channel *ch = &e->ch[c];
    static const uint8_t think_p[] = "<think>";
    static const uint8_t tool_p[] = "<tool_call";
    static const uint8_t close_think_p[] = "</think>";
    static const uint8_t close_tool_p[] = "</tool_call>";

    for (size_t n = 0; n < len; n++) {
        uint8_t b = buf[n];

        switch (ch->state) {
        case ST_TEXT: {
            if (ch->taglen == 0) {
                if (b != '<') { add_text(e, b); break; }
                ch->tag[ch->taglen++] = b;
                break;
            }
            /* buffer is a common prefix of "<think>" and "<tool_call"; as
               soon as a byte breaks both prefixes the candidate is flushed
               immediately, so queued bytes never depend on chunk cuts */
            int ok_think = (ch->taglen < LEN_THINK_OPEN &&
                            b == think_p[ch->taglen]);
            int ok_tool = (ch->taglen < LEN_TOOL_OPEN &&
                           b == tool_p[ch->taglen]);
            if (ok_think || ok_tool) {
                ch->tag[ch->taglen++] = b;
                if (ch->taglen == LEN_THINK_OPEN &&
                    memcmp(ch->tag, think_p, LEN_THINK_OPEN) == 0) {
                    ch->state = ST_THINK;
                    ch->taglen = 0;
                } else if (ch->taglen == LEN_TOOL_OPEN &&
                           memcmp(ch->tag, tool_p, LEN_TOOL_OPEN) == 0) {
                    ch->state = ST_TAG;
                    memcpy(ch->attr, ch->tag, LEN_TOOL_OPEN);
                    ch->attrlen = LEN_TOOL_OPEN;
                    ch->in_qattr = 0;
                    ch->attr_overflow = 0;
                    ch->taglen = 0;
                }
                break;
            }
            for (size_t k = 0; k < ch->taglen; k++) add_text(e, ch->tag[k]);
            ch->taglen = 0;
            if (b == '<')
                ch->tag[ch->taglen++] = b;
            else
                add_text(e, b);
            break;
        }

        case ST_THINK: {
            /* everything inside think is think content, including literal
               <tool_call ...> examples, until a full </think> */
            if (ch->taglen == 0) {
                if (b != '<') { add_think(e, b); break; }
                ch->tag[ch->taglen++] = b;
                break;
            }
            /* buffer holds a prefix of "</think>"; as soon as a byte breaks
               the prefix, flush the whole candidate and restart from that
               byte, so no bytes stay queued across chunk boundaries */
            if (ch->taglen < LEN_THINK_CLOSE &&
                b == close_think_p[ch->taglen]) {
                ch->tag[ch->taglen++] = b;
                if (ch->taglen == LEN_THINK_CLOSE) {
                    ch->state = ST_TEXT;
                    ch->taglen = 0;
                    /* closing '>' consumed by the marker, not text */
                    continue;
                }
                break;
            }
            for (size_t k = 0; k < ch->taglen; k++) add_think(e, ch->tag[k]);
            ch->taglen = 0;
            if (b == '<')
                ch->tag[ch->taglen++] = b;
            else
                add_think(e, b);
            break;
        }

        case ST_TAG: {
            /* accumulate the opening tag until a '>' outside quoted attrs */
            if (ch->attr_overflow) {
                if (b == '"') ch->in_qattr = !ch->in_qattr;
                else if (b == '>' && !ch->in_qattr) {
                    e->st.errors++;
                    reset_channel(e, c);
                }
                break;
            }
            if (ch->attrlen == ch->attrcap) {
                if (ch->attrcap >= ATTR_CAP) {
                    ch->attr_overflow = 1;
                    if (b == '"') ch->in_qattr = !ch->in_qattr;
                    else if (b == '>' && !ch->in_qattr) {
                        e->st.errors++;
                        reset_channel(e, c);
                    }
                    break;
                }
                size_t ncap = ch->attrcap * 2;
                if (ncap > ATTR_CAP) ncap = ATTR_CAP;
                uint8_t *na = (uint8_t *)realloc(ch->attr, ncap);
                if (!na) {
                    ch->attr_overflow = 1;
                    break;
                }
                ch->attr = na;
                ch->attrcap = ncap;
            }
            ch->attr[ch->attrlen++] = b;
            if (b == '"') ch->in_qattr = !ch->in_qattr;
            else if (b == '>' && !ch->in_qattr) {
                open_tool(e, c);
            }
            break;
        }

        case ST_BODY: {
            /* JSON string lexer over the tool body */
            if (ch->in_string) {
                ch->tool_hash = fnv_byte(ch->tool_hash, b);
                if (ch->esc) {
                    ch->esc = 0;
                } else if (b == '\\') {
                    ch->esc = 1;
                } else if (b == '"') {
                    ch->in_string = 0;
                }
                break;
            }
            if (b == '"') {
                ch->in_string = 1;
                ch->esc = 0;
                ch->tool_hash = fnv_byte(ch->tool_hash, b);
                break;
            }
            /* outside strings: match </tool_call> only here */
            if (ch->taglen == 0) {
                if (b != '<') {
                    ch->tool_hash = fnv_byte(ch->tool_hash, b);
                    break;
                }
                ch->tag[ch->taglen++] = b;
                break;
            }
            if (ch->taglen < LEN_TOOL_CLOSE &&
                b == close_tool_p[ch->taglen]) {
                ch->tag[ch->taglen++] = b;
                if (ch->taglen == LEN_TOOL_CLOSE) {
                    close_tool(e, c);
                    /* the closing '>' was consumed by the marker; after the
                       reset the channel is back in TEXT and must not count
                       this byte again */
                    continue;
                }
                break;
            }
            /* prefix broken: hash the queued candidate immediately and
               re-drive this byte, keeping chunking out of the equation */
            for (size_t k = 0; k < ch->taglen; k++)
                ch->tool_hash = fnv_byte(ch->tool_hash, ch->tag[k]);
            ch->taglen = 0;
            if (b == '<')
                ch->tag[ch->taglen++] = b;
            else
                ch->tool_hash = fnv_byte(ch->tool_hash, b);
            break;
        }
        }
    }
}

/* ------------------------------------------------------------------ */
/* strict JSON parser for {"ch":0..31,"delta":"..."}                   */
/* ------------------------------------------------------------------ */

static const uint8_t *jp_skip_ws(const uint8_t *p, const uint8_t *end) {
    while (p < end && (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r'))
        p++;
    return p;
}

static int hexval(uint8_t b) {
    if (b >= '0' && b <= '9') return b - '0';
    if (b >= 'a' && b <= 'f') return b - 'a' + 10;
    if (b >= 'A' && b <= 'F') return b - 'A' + 10;
    return -1;
}

/* encode one unicode code point as UTF-8; 0 on invalid code point */
static int utf8_encode(uint32_t cp, uint8_t *out) {
    if (cp <= 0x7f) {
        out[0] = (uint8_t)cp;
        return 1;
    } else if (cp <= 0x7ff) {
        out[0] = (uint8_t)(0xc0 | (cp >> 6));
        out[1] = (uint8_t)(0x80 | (cp & 0x3f));
        return 2;
    } else if (cp <= 0xffff) {
        out[0] = (uint8_t)(0xe0 | (cp >> 12));
        out[1] = (uint8_t)(0x80 | ((cp >> 6) & 0x3f));
        out[2] = (uint8_t)(0x80 | (cp & 0x3f));
        return 3;
    } else if (cp <= 0x10ffff) {
        out[0] = (uint8_t)(0xf0 | (cp >> 18));
        out[1] = (uint8_t)(0x80 | ((cp >> 12) & 0x3f));
        out[2] = (uint8_t)(0x80 | ((cp >> 6) & 0x3f));
        out[3] = (uint8_t)(0x80 | (cp & 0x3f));
        return 4;
    }
    return 0;
}

/* parse a JSON string at p[0]=='"'; append decoded bytes to *op; returns
   pointer just past the closing quote, NULL on error */
static const uint8_t *jp_string(const uint8_t *p, const uint8_t *end,
                                uint8_t **op, size_t *olen, size_t ocap,
                                int append) {
    if (p >= end || *p != '"') return NULL;
    p++;
    if (!append) *olen = 0;
    while (p < end) {
        uint8_t b = *p++;
        if (b == '"') return p;
        if (b < 0x20) return NULL; /* unescaped control character */
        if (b == '\\') {
            if (p >= end) return NULL;
            uint8_t ec = *p++;
            uint8_t simple;
            switch (ec) {
            case '"': simple = '"'; goto emit_one;
            case '\\': simple = '\\'; goto emit_one;
            case '/': simple = '/'; goto emit_one;
            case 'b': simple = '\b'; goto emit_one;
            case 'f': simple = '\f'; goto emit_one;
            case 'n': simple = '\n'; goto emit_one;
            case 'r': simple = '\r'; goto emit_one;
            case 't': simple = '\t'; goto emit_one;
            emit_one:
                if (*olen >= ocap) return NULL;
                (*op)[(*olen)++] = simple;
                break;
            case 'u': {
                if ((size_t)(end - p) < 4) return NULL;
                uint32_t cp = 0;
                for (int k = 0; k < 4; k++) {
                    int h = hexval(*p++);
                    if (h < 0) return NULL;
                    cp = (cp << 4) | (uint32_t)h;
                }
                if (cp >= 0xd800 && cp <= 0xdbff) {
                    /* high surrogate requires a following \u low surrogate */
                    if ((size_t)(end - p) < 6 || p[0] != '\\' || p[1] != 'u')
                        return NULL;
                    p += 2;
                    uint32_t lo = 0;
                    for (int k = 0; k < 4; k++) {
                        int h = hexval(*p++);
                        if (h < 0) return NULL;
                        lo = (lo << 4) | (uint32_t)h;
                    }
                    if (lo < 0xdc00 || lo > 0xdfff) return NULL;
                    cp = 0x10000u + ((cp - 0xd800u) << 10) + (lo - 0xdc00u);
                } else if (cp >= 0xdc00 && cp <= 0xdfff) {
                    return NULL; /* lone low surrogate */
                }
                uint8_t tmp[4];
                int nb = utf8_encode(cp, tmp);
                if (nb == 0) return NULL;
                if (*olen + (size_t)nb > ocap) return NULL;
                memcpy(*op + *olen, tmp, (size_t)nb);
                *olen += (size_t)nb;
                break;
            }
            default:
                return NULL; /* unknown escape */
            }
        } else {
            if (*olen >= ocap) return NULL;
            (*op)[(*olen)++] = b;
        }
    }
    return NULL; /* unterminated string */
}

/* skip a JSON string without decoding it */
static const uint8_t *jp_skip_string(const uint8_t *p, const uint8_t *end) {
    if (p >= end || *p != '"') return NULL;
    p++;
    while (p < end) {
        uint8_t b = *p++;
        if (b == '"') return p;
        if (b < 0x20) return NULL;
        if (b == '\\') {
            if (p >= end) return NULL;
            if (*p == 'u') {
                if ((size_t)(end - p) < 5) return NULL;
                for (int k = 1; k <= 4; k++)
                    if (hexval(p[k]) < 0) return NULL;
                p += 5;
            } else {
                if (*p != '"' && *p != '\\' && *p != '/' && *p != 'b' &&
                    *p != 'f' && *p != 'n' && *p != 'r' && *p != 't')
                    return NULL;
                p++;
            }
        }
    }
    return NULL;
}

/* skip an arbitrary JSON value; NULL on error */
static const uint8_t *jp_skip_value(const uint8_t *p, const uint8_t *end);

static const uint8_t *jp_skip_value(const uint8_t *p, const uint8_t *end) {
    p = jp_skip_ws(p, end);
    if (p >= end) return NULL;
    uint8_t b = *p;
    if (b == '"') return jp_skip_string(p, end);
    if (b == '{') {
        p++;
        p = jp_skip_ws(p, end);
        if (p < end && *p == '}') return p + 1;
        for (;;) {
            p = jp_skip_ws(p, end);
            p = jp_skip_string(p, end);
            if (!p) return NULL;
            p = jp_skip_ws(p, end);
            if (p >= end || *p != ':') return NULL;
            p++;
            p = jp_skip_value(p, end);
            if (!p) return NULL;
            p = jp_skip_ws(p, end);
            if (p >= end) return NULL;
            if (*p == ',') { p++; continue; }
            if (*p == '}') return p + 1;
            return NULL;
        }
    }
    if (b == '[') {
        p++;
        p = jp_skip_ws(p, end);
        if (p < end && *p == ']') return p + 1;
        for (;;) {
            p = jp_skip_value(p, end);
            if (!p) return NULL;
            p = jp_skip_ws(p, end);
            if (p >= end) return NULL;
            if (*p == ',') { p++; continue; }
            if (*p == ']') return p + 1;
            return NULL;
        }
    }
    if (b == 't') {
        if ((size_t)(end - p) >= 4 && memcmp(p, "true", 4) == 0) return p + 4;
        return NULL;
    }
    if (b == 'f') {
        if ((size_t)(end - p) >= 5 && memcmp(p, "false", 5) == 0) return p + 5;
        return NULL;
    }
    if (b == 'n') {
        if ((size_t)(end - p) >= 4 && memcmp(p, "null", 4) == 0) return p + 4;
        return NULL;
    }
    /* number: -?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)? */
    const uint8_t *s = p;
    if (p < end && *p == '-') p++;
    if (p >= end) return NULL;
    if (*p == '0') {
        p++;
    } else if (*p >= '1' && *p <= '9') {
        while (p < end && *p >= '0' && *p <= '9') p++;
    } else {
        return NULL;
    }
    if (p < end && *p == '.') {
        p++;
        if (p >= end || *p < '0' || *p > '9') return NULL;
        while (p < end && *p >= '0' && *p <= '9') p++;
    }
    if (p < end && (*p == 'e' || *p == 'E')) {
        p++;
        if (p < end && (*p == '+' || *p == '-')) p++;
        if (p >= end || *p < '0' || *p > '9') return NULL;
        while (p < end && *p >= '0' && *p <= '9') p++;
    }
    if (p == s) return NULL;
    return p;
}

/* validate a UTF-8 byte sequence */
static int utf8_valid(const uint8_t *p, size_t n) {
    size_t i = 0;
    while (i < n) {
        uint8_t b = p[i];
        if (b <= 0x7f) { i++; continue; }
        size_t need;
        uint32_t cp;
        if ((b & 0xe0) == 0xc0) {
            need = 1; cp = b & 0x1f;
        } else if ((b & 0xf0) == 0xe0) {
            need = 2; cp = b & 0x0f;
        } else if ((b & 0xf8) == 0xf0) {
            need = 3; cp = b & 0x07;
        } else {
            return 0;
        }
        if (i + need >= n + 1) return 0;
        for (size_t k = 1; k <= need; k++) {
            if ((p[i + k] & 0xc0) != 0x80) return 0;
            cp = (cp << 6) | (p[i + k] & 0x3f);
        }
        if (need == 1 && cp < 0x80) return 0;
        if (need == 2 && (cp < 0x800 || (cp >= 0xd800 && cp <= 0xdfff)))
            return 0;
        if (need == 3 && cp > 0x10ffff) return 0;
        i += need + 1;
    }
    return 1;
}

/* parse one event data line; on success feed the decoded delta to the
   channel state machine. Any malformed event increments errors and is
   isolated: channel state is never touched. */
static void handle_event_data(Engine *e, const uint8_t *d, size_t n) {
    const uint8_t *end = d + n;
    const uint8_t *p = jp_skip_ws(d, end);
    if (p >= end || *p != '{') { e->st.errors++; return; }
    p++;

    int have_ch = 0, have_delta = 0;
    int chv = -1;
    size_t dlen = 0;

    p = jp_skip_ws(p, end);
    if (p < end && *p == '}') { e->st.errors++; return; }

    for (;;) {
        p = jp_skip_ws(p, end);
        uint8_t kbuf[64];
        size_t klen = 0;
        uint8_t *kp = kbuf;
        const uint8_t *np = jp_string(p, end, &kp, &klen, sizeof(kbuf), 0);
        if (!np) { e->st.errors++; return; }
        p = np;

        p = jp_skip_ws(p, end);
        if (p >= end || *p != ':') { e->st.errors++; return; }
        p++;
        p = jp_skip_ws(p, end);

        if (klen == 2 && memcmp(kbuf, "ch", 2) == 0) {
            if (p >= end || *p < '0' || *p > '9') { e->st.errors++; return; }
            uint32_t v = 0;
            if (*p == '0') {
                p++;
                if (p < end && *p >= '0' && *p <= '9') {
                    e->st.errors++;
                    return;
                }
            } else {
                while (p < end && *p >= '0' && *p <= '9') {
                    v = v * 10u + (uint32_t)(*p - '0');
                    if (v > 31) break;
                    p++;
                }
                if (v > 31) { e->st.errors++; return; }
            }
            chv = (int)v;
            have_ch = 1;
        } else if (klen == 5 && memcmp(kbuf, "delta", 5) == 0) {
            dlen = 0;
            np = jp_string(p, end, &e->jbuf, &dlen, e->jcap, 0);
            if (!np) { e->st.errors++; return; }
            p = np;
            have_delta = 1;
        } else {
            np = jp_skip_value(p, end);
            if (!np) { e->st.errors++; return; }
            p = np;
        }

        p = jp_skip_ws(p, end);
        if (p >= end) { e->st.errors++; return; }
        if (*p == ',') { p++; continue; }
        if (*p == '}') { p++; break; }
        e->st.errors++;
        return;
    }
    p = jp_skip_ws(p, end);
    if (p != end) { e->st.errors++; return; }

    if (!have_ch || !have_delta || chv < 0) { e->st.errors++; return; }
    if (!utf8_valid(e->jbuf, dlen)) { e->st.errors++; return; }

    e->st.events++;
    chan_feed(e, chv, e->jbuf, dlen);
}

/* ------------------------------------------------------------------ */
/* SSE frame layer                                                     */
/* ------------------------------------------------------------------ */

static void dispatch_event(Engine *e) {
    if (!e->have_data) {
        e->datalen = 0;
        e->oversized = 0;
        return;
    }
    if (e->oversized) {
        e->st.errors++;
    } else if (e->datalen == 6 && memcmp(e->data, "[DONE]", 6) == 0) {
        /* stream-end marker: reset any channel left inside an open block */
        for (int c = 0; c < NCH; c++) {
            if (e->ch[c].state != ST_TEXT) {
                e->st.errors++;
                reset_channel(e, c);
            }
        }
    } else {
        handle_event_data(e, e->data, e->datalen);
    }
    e->datalen = 0;
    e->have_data = 0;
    e->oversized = 0;
}

static void process_line(Engine *e) {
    size_t n = e->linelen;
    const uint8_t *l = e->line;

    if (n == 0) {
        dispatch_event(e);
        return;
    }
    if (l[0] == ':') return; /* comment */

    size_t ci = 0;
    while (ci < n && l[ci] != ':') ci++;
    if (ci == n) return; /* no colon: ignore */
    size_t f0 = 0, f1 = ci;
    size_t v0 = ci + 1, v1 = n;
    if (v0 < v1 && l[v0] == ' ') v0++; /* strip at most one leading space */

    size_t flen = f1 - f0;
    size_t vlen = v1 - v0;

    if (flen == 4 && memcmp(l + f0, "data", 4) == 0) {
        if (e->oversized) {
            e->have_data = 1;
            return;
        }
        if (e->have_data) {
            if (e->datalen + 1 > MAX_EVENT_DATA) {
                e->oversized = 1;
                e->have_data = 1;
                return;
            }
            e->data[e->datalen++] = '\n';
        }
        if (e->datalen + vlen > MAX_EVENT_DATA) {
            e->oversized = 1;
            e->have_data = 1;
            return;
        }
        memcpy(e->data + e->datalen, l + v0, vlen);
        e->datalen += vlen;
        e->have_data = 1;
    }
    /* event: / id: / retry: and unknown fields need no further tracking */
}

static void end_line(Engine *e) {
    if (e->line_overflow) {
        /* a physical line exceeded the scratch cap; a data line is already
           quarantined via oversized -- make sure the following blank line
           still dispatches (and counts) the dropped event */
        e->line_overflow = 0;
        e->linelen = 0;
        if (e->oversized) e->have_data = 1;
        return;
    }
    process_line(e);
    e->linelen = 0;
}

static void frame_byte(Engine *e, uint8_t b) {
    /* BOM handling, including a BOM split across chunk boundaries */
    if (e->bom_left > 0) {
        static const uint8_t bom[3] = {0xef, 0xbb, 0xbf};
        if (b == bom[3 - e->bom_left]) {
            e->bom_left--;
            return;
        }
        /* not a BOM: any previously matched BOM prefix bytes are plain input */
        int matched = 3 - e->bom_left;
        e->bom_left = 0;
        for (int k = 0; k < matched; k++) frame_byte(e, bom[k]);
        /* fall through and process b normally */
    }

    /* line endings: \r\n, \n and a lone \r all terminate one line; a \r|\n
       split across chunks must never produce a phantom blank line. A CR is
       itself the line ending and is never kept as line content. */
    if (b == '\r') {
        end_line(e);
        e->last_cr = 1;
        return;
    }
    if (b == '\n') {
        if (e->last_cr) {
            /* second half of a CRLF pair: the CR already ended the line */
            e->last_cr = 0;
            return;
        }
        end_line(e);
        return;
    }
    e->last_cr = 0;

    if (e->linelen < LINE_CAP) {
        e->line[e->linelen++] = b;
    } else if (!e->line_overflow) {
        e->line_overflow = 1;
        /* only oversized data lines threaten the event data limit */
        if (e->linelen >= 5 && memcmp(e->line, "data:", 5) == 0)
            e->oversized = 1;
    }
}

static void engine_feed(Engine *e, const uint8_t *buf, size_t len) {
    for (size_t i = 0; i < len; i++) frame_byte(e, buf[i]);
}

static void engine_finish(Engine *e) {
    /* flush a final line whose line end was missing at EOF */
    if (e->last_cr) {
        e->last_cr = 0;
        end_line(e);
    } else if (e->linelen > 0 || e->line_overflow) {
        end_line(e);
    }
    /* dispatch an event whose terminating blank line was missing */
    if (e->have_data) dispatch_event(e);
    /* any channel still inside an open block is an error */
    for (int c = 0; c < NCH; c++) {
        if (e->ch[c].state != ST_TEXT) {
            e->st.errors++;
            reset_channel(e, c);
        }
    }
}

/* ------------------------------------------------------------------ */
/* driver: file parsing with arbitrary chunk sizes                     */
/* ------------------------------------------------------------------ */

static int run_parse(const char *path, size_t chunk_size, int silent,
                     uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return 1;

    Engine eng;
    if (engine_init(&eng) != 0) {
        fclose(fp);
        engine_free(&eng);
        return 1;
    }

    uint8_t *rbuf = (uint8_t *)malloc(READ_CAP);
    if (!rbuf) {
        fclose(fp);
        engine_free(&eng);
        return 1;
    }

    uint64_t total = 0;
    size_t want = chunk_size == 0 ? READ_CAP : chunk_size;
    if (want > READ_CAP) want = READ_CAP;

    for (;;) {
        size_t got = fread(rbuf, 1, want, fp);
        if (got == 0) break;
        total += got;
        engine_feed(&eng, rbuf, got);
        if (got < want) break;
    }
    engine_finish(&eng);

    int ferr = ferror(fp);
    fclose(fp);
    free(rbuf);

    Stats *st = &eng.st;
    if (out_bytes) *out_bytes = total;
    if (!silent) {
        printf("{\"ok\":true,\"events\":%llu,\"tool_calls\":%llu,\"text_bytes\":%llu,"
               "\"think_bytes\":%llu,\"errors\":%llu,\"text_digest\":\"%016llx\","
               "\"think_digest\":\"%016llx\",\"tool_digest\":\"%016llx\"}\n",
               (unsigned long long)st->events, (unsigned long long)st->tool_calls,
               (unsigned long long)st->text_bytes, (unsigned long long)st->think_bytes,
               (unsigned long long)st->errors, (unsigned long long)st->text_dig,
               (unsigned long long)st->think_dig, (unsigned long long)st->tool_dig);
    }
    engine_free(&eng);
    return ferr ? 1 : 0;
}

/* ------------------------------------------------------------------ */
/* benchmark: >= 32 MiB multi-channel mixed stream                     */
/* ------------------------------------------------------------------ */

static int run_bench(void) {
    const char *path = "bench_tmp.sse";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;

    /* multi-channel mixed content covering every state and edge: text,
       think with nested tool-call examples, string-embedded close markers,
       escaped quotes, unicode escapes, comments and [DONE] resumption */
    static const char *const lines[] = {
        "data: {\"ch\":0,\"delta\":\"Streaming token payload <think>reason step one</think> and <tool_call id=\\\"t1\\\" name=\\\"search\\\">{\\\"q\\\":\\\"fast </tool_call> inside string\\\"}</tool_call> tail 0123456789abcdef.\"}\n\n",
        "data: {\"ch\":7,\"delta\":\"plain prose with   multiple   spaces preserved here\"}\n\n",
        "data: {\"ch\":15,\"delta\":\"<think>nested example: <tool_call id=\\\"x\\\" name=\\\"y\\\">{}</tool_call> stays inside think</think>\"}\n\n",
        "data: {\"ch\":31,\"delta\":\"<tool_call id=\\\"id 9\\\" name=\\\"compute\\\">[1,2,3,{\\\"a\\\":\\\"b\\\\\\\"c\\\"}]</tool_call>\"}\n\n",
        "data: {\"ch\":3,\"delta\":\"unicode \\u00e9\\u4e2d\\u6587 \\ud83d\\ude00 end\"}\n\n",
        ":comment line should be ignored\n\n",
        "data: {\"ch\":2,\"delta\":\"split\\r\\nlines and tabs\\tend\"}\n\n",
        "data: [DONE]\n\n",
        "data: {\"ch\":9,\"delta\":\"life after done continues\"}\n\n"
    };
    enum { NLINES = sizeof(lines) / sizeof(lines[0]) };
    size_t lens[NLINES];
    size_t block = 0;
    for (size_t i = 0; i < NLINES; i++) {
        lens[i] = strlen(lines[i]);
        block += lens[i];
    }

    size_t target = 34u * 1024u * 1024u;
    size_t reps = target / block + 1;
    for (size_t i = 0; i < reps; i++) {
        for (size_t j = 0; j < NLINES; j++) {
            if (fwrite(lines[j], 1, lens[j], fp) != lens[j]) {
                fclose(fp);
                remove(path);
                return 1;
            }
        }
    }
    if (fclose(fp) != 0) {
        remove(path);
        return 1;
    }

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0;
    int rc = run_parse(path, READ_CAP, 1, &total_bytes);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(path);
    if (rc != 0) return 1;

    double sec = (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) / 1e9;
    if (sec < 1e-6) sec = 1e-6;
    double mb_s = ((double)total_bytes / 1048576.0) / sec;
    printf("{\"ok\":true,\"total_bytes\":%llu,\"seconds\":%.4f,\"mb_s\":%.2f}\n",
           (unsigned long long)total_bytes, sec, mb_s);
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 3 && strcmp(argv[1], "parse") == 0) {
        size_t cs = argc >= 4 ? (size_t)strtoul(argv[3], NULL, 10) : 4096u;
        return run_parse(argv[2], cs, 0, NULL);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: ssejson <parse file [chunk_size]|bench>\n");
    return 2;
}
