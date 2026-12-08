/*
 * netpcap (PCX3) — compact multi-block capture container decoder and
 * fragment reassembly validator.
 *
 * Strict, streaming implementation:
 *   - the 32-byte file header and every 24-byte block header are fully
 *     validated against the PCX3 specification;
 *   - block payloads are read one at a time into reused buffers
 *     (no whole-file loading, no per-block allocation churn);
 *   - raw and LZ77 codecs are decoded with hard bounds on every read and
 *     every output write;
 *   - frame records are validated (timestamps, link types, flags,
 *     lengths, VLAN tags);
 *   - fragmented frames are reassembled per flow with overlap / duplicate
 *     / range / completion checks and immediate slot release.
 *
 * Every malformed input is rejected with the specification error code and
 * no out-of-bounds access can occur: all parsing is bounds-checked.
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define PCX_MAGIC "PCX3"
#define PKBK_MAGIC "PKBK"
#define PCX_VERSION 3u

#define HEADER_SIZE 32u
#define BLOCK_HDR_SIZE 24u
#define FRAME_HDR_SIZE 24u

#define MIN_SNAPLEN 64u
#define MAX_SNAPLEN 65535u
#define MIN_BLOCK_COUNT 1u
#define MAX_BLOCK_COUNT 4096u
#define MIN_FLOW_LIMIT 1u
#define MAX_FLOW_LIMIT 1024u

#define MIN_BLOCK_LEN 1u
#define MAX_BLOCK_LEN 1048576u
#define MAX_PKT_COUNT 4096u

#define TS_MAX 4102444800000000000ULL
#define FRAG_SPACE_END 65536u
#define MAX_ORIG_LEN 1048576u

#define FNV_OFFSET_BASIS 14695981039346656037ULL
#define FNV_PRIME 1099511628211ULL

/* ------------------------------------------------------------------ */
/* Little-endian accessors                                             */
/* ------------------------------------------------------------------ */

static inline uint16_t rd16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static inline uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

static inline uint64_t rd64(const uint8_t *p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; i++) v |= (uint64_t)p[i] << (i * 8);
    return v;
}

static inline void wr16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static inline void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static inline void wr64(uint8_t *p, uint64_t v) {
    for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (i * 8));
}

/* ------------------------------------------------------------------ */
/* IEEE CRC32 (same polynomial as zlib.crc32) — slice-by-8 tables     */
/* ------------------------------------------------------------------ */

static uint32_t crc_tab[8][256];
static int crc_table_built = 0;

static void crc32_build_table(void) {
    for (uint32_t i = 0; i < 256u; i++) {
        uint32_t c = i;
        for (int b = 0; b < 8; b++) {
            c = (c >> 1) ^ (0xEDB88320u & (uint32_t)(0u - (c & 1u)));
        }
        crc_tab[0][i] = c;
    }
    /* crc_tab[j] advances the CRC by j further bytes. */
    for (int j = 1; j < 8; j++) {
        for (uint32_t i = 0; i < 256u; i++) {
            uint32_t prev = crc_tab[j - 1][i];
            crc_tab[j][i] = crc_tab[0][prev & 0xFFu] ^ (prev >> 8);
        }
    }
    crc_table_built = 1;
}

static uint32_t crc32_ieee(const uint8_t *data, size_t len) {
    if (!crc_table_built) crc32_build_table();
    uint32_t crc = 0xFFFFFFFFu;

    while (len >= 8) {
        crc = crc_tab[7][(crc ^ data[0]) & 0xFFu]
            ^ crc_tab[6][((crc >> 8) ^ data[1]) & 0xFFu]
            ^ crc_tab[5][((crc >> 16) ^ data[2]) & 0xFFu]
            ^ crc_tab[4][((crc >> 24) ^ data[3]) & 0xFFu]
            ^ crc_tab[3][data[4]]
            ^ crc_tab[2][data[5]]
            ^ crc_tab[1][data[6]]
            ^ crc_tab[0][data[7]];
        data += 8;
        len -= 8;
    }
    while (len > 0) {
        crc = crc_tab[0][(crc ^ data[0]) & 0xFFu] ^ (crc >> 8);
        data++;
        len--;
    }
    return crc ^ 0xFFFFFFFFu;
}

/* ------------------------------------------------------------------ */
/* FNV-1a 64-bit                                                      */
/* ------------------------------------------------------------------ */

static uint64_t fnv1a_update(uint64_t h, const uint8_t *data, size_t len) {
    for (size_t i = 0; i < len; i++) {
        h ^= (uint64_t)data[i];
        h *= FNV_PRIME;
    }
    return h;
}

/* A complete (non-fragmented) frame is digested together with its
 * 6-byte record meta: link_type (LE u16) + payload length (LE u32). */
static uint64_t fnv1a_packet(uint64_t h, uint16_t link_type,
                              const uint8_t *payload, uint32_t len) {
    uint8_t meta[6];
    wr16(meta, link_type);
    wr32(meta + 2, len);
    h = fnv1a_update(h, meta, sizeof(meta));
    h = fnv1a_update(h, payload, len);
    return h;
}

/* ------------------------------------------------------------------ */
/* Strict LZ77 bitstream decoder                                       */
/* ------------------------------------------------------------------ */

/*
 * Format: repeated control-mask bytes; bits are consumed bit0..bit7.
 *   bit 0 -> one literal byte
 *   bit 1 -> LE u16 token: dist = (token >> 4) + 1 (1..4096),
 *                          len  = (token & 0xF) + 3  (3..18)
 * Decoding stops the instant out_len bytes have been produced.  Every
 * input read and every output write is bounds checked.  Returns 0 on
 * success and sets *err to a specification error code on failure.
 */
static int lz77_decode(const uint8_t *in, size_t in_len,
                       uint8_t *out, size_t out_len, const char **err) {
    size_t ip = 0;   /* next input byte */
    size_t op = 0;   /* next output position */
    uint8_t ctrl = 0;
    int bit_pos = 8; /* 8 => a fresh control byte is needed */

    while (op < out_len) {
        if (bit_pos >= 8) {
            if (ip >= in_len) {
                *err = "BAD_LZ"; /* control mask missing */
                return -1;
            }
            ctrl = in[ip++];
            bit_pos = 0;
        }

        int flag = (ctrl >> bit_pos) & 1;
        bit_pos++;

        if (flag == 0) {
            /* Literal byte. */
            if (ip >= in_len) {
                *err = "BAD_LZ";
                return -1;
            }
            out[op++] = in[ip++];
        } else {
            /* Match token. */
            if (ip + 2 > in_len) {
                *err = "BAD_LZ";
                return -1;
            }
            uint16_t token = rd16(in + ip);
            ip += 2;

            uint32_t dist = (uint32_t)(token >> 4) + 1u;
            uint32_t mlen = (uint32_t)(token & 0x000Fu) + 3u;

            if ((size_t)dist > op) {
                *err = "BAD_LZ"; /* back-reference before output start */
                return -1;
            }
            if ((uint64_t)op + mlen > (uint64_t)out_len) {
                *err = "BAD_LZ"; /* match runs past uncomp_len */
                return -1;
            }

            /* Byte-wise copy so overlapping (RLE-style) matches work. */
            size_t src = op - (size_t)dist;
            for (uint32_t i = 0; i < mlen; i++) {
                out[op++] = out[src++];
            }
        }
    }

    /* Exactly out_len bytes produced: no unconsumed input bytes allowed. */
    if (ip != in_len) {
        *err = "BAD_LZ";
        return -1;
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* Fragment reassembly table                                           */
/* ------------------------------------------------------------------ */

typedef struct {
    uint32_t start;
    uint32_t end; /* exclusive */
} Interval;

typedef struct {
    uint32_t flow_id;
    uint32_t total_len; /* declared by the unique final fragment; 0 until then */
    uint8_t used;
    uint8_t *buf;       /* reassembly bytes, grown to high-water mark */
    uint32_t buf_cap;
    Interval *iv;       /* sorted, merged disjoint intervals */
    uint32_t niv;
    uint32_t iv_cap;
} Flow;

typedef struct {
    Flow *flows;
    uint32_t cap; /* max_reasm_flows */
    uint32_t active;
} FlowTable;

typedef struct {
    uint64_t packets;
    uint64_t reassembled;
    uint64_t total_bytes;
    uint64_t digest;
} Stats;

static void flow_release(Flow *f) {
    free(f->buf);
    free(f->iv);
    memset(f, 0, sizeof(*f));
}

/* Insert [s,e) into the sorted interval list, merging adjacent ranges.
 * Overlapping ranges are rejected by the caller before insertion. */
static int interval_insert(Flow *f, uint32_t s, uint32_t e) {
    uint32_t pos = 0;
    while (pos < f->niv && f->iv[pos].start <= s) pos++;

    if (f->niv == f->iv_cap) {
        uint32_t nc = f->iv_cap ? f->iv_cap * 2u : 8u;
        Interval *ni = (Interval *)realloc(f->iv, (size_t)nc * sizeof(Interval));
        if (!ni) return -1;
        f->iv = ni;
        f->iv_cap = nc;
    }

    memmove(f->iv + pos + 1, f->iv + pos,
            (size_t)(f->niv - pos) * sizeof(Interval));
    f->iv[pos].start = s;
    f->iv[pos].end = e;
    f->niv++;

    /* Merge with neighbours (adjacent ranges become one contiguous run). */
    uint32_t i = 0;
    while (i + 1 < f->niv) {
        if (f->iv[i].end >= f->iv[i + 1].start) {
            if (f->iv[i + 1].end > f->iv[i].end) {
                f->iv[i].end = f->iv[i + 1].end;
            }
            memmove(f->iv + i + 1, f->iv + i + 2,
                    (size_t)(f->niv - i - 2u) * sizeof(Interval));
            f->niv--;
        } else {
            i++;
        }
    }
    return 0;
}

/*
 * Submit one fragment record.  `payload` points at the cap_len frame
 * payload whose first 8 bytes are the fragment header.  Returns NULL on
 * success (and updates stats / possibly completes the flow) or a static
 * specification error code.
 */
static const char *frag_submit(FlowTable *t, uint32_t flow_id,
                                const uint8_t *payload, uint32_t cap_len,
                                int more_frags, Stats *st) {
    if (cap_len < 9u) return "BAD_FRAG"; /* 8-byte frag header + >=1 data */

    uint32_t frag_off = rd32(payload + 0);
    uint32_t frag_resv = rd32(payload + 4);
    if (frag_resv != 0u) return "BAD_FRAG";

    uint32_t plen = cap_len - 8u;
    if ((frag_off & 7u) != 0u) return "BAD_FRAG"; /* 8-byte aligned offset */

    uint64_t end64 = (uint64_t)frag_off + (uint64_t)plen;
    if (end64 > (uint64_t)FRAG_SPACE_END) return "BAD_FRAG";
    uint32_t end = (uint32_t)end64;

    if (more_frags && ((plen == 0u) || ((plen & 7u) != 0u))) {
        return "BAD_FRAG"; /* non-final fragment data must be >0 and aligned */
    }

    /* Locate an active flow or open a new slot. */
    Flow *f = NULL;
    for (uint32_t i = 0; i < t->cap; i++) {
        if (t->flows[i].used && t->flows[i].flow_id == flow_id) {
            f = &t->flows[i];
            break;
        }
    }
    if (!f) {
        if (t->active >= t->cap) return "FLOW_LIMIT";
        for (uint32_t i = 0; i < t->cap; i++) {
            if (!t->flows[i].used) {
                f = &t->flows[i];
                memset(f, 0, sizeof(*f));
                f->used = 1;
                f->flow_id = flow_id;
                t->active++;
                break;
            }
        }
        if (!f) return "FLOW_LIMIT";
    }

    if (!more_frags) {
        /* Exactly one terminal fragment per flow. */
        if (f->total_len != 0u) return "BAD_FRAG";
        /* Every earlier fragment must end within the declared total. */
        for (uint32_t i = 0; i < f->niv; i++) {
            if (f->iv[i].end > end) return "BAD_FRAG";
        }
        f->total_len = end;
    } else if (f->total_len != 0u && end > f->total_len) {
        /* A fragment arriving after the terminal must not pass its end. */
        return "BAD_FRAG";
    }

    /* No byte interval may overlap an already received range. */
    for (uint32_t i = 0; i < f->niv; i++) {
        if (frag_off < f->iv[i].end && end > f->iv[i].start) {
            return "BAD_FRAG";
        }
    }

    /* Grow the byte buffer to cover this fragment's end (bounded by 64K). */
    if (f->buf_cap < end) {
        uint32_t nc = f->buf_cap ? f->buf_cap : 64u;
        while (nc < end) {
            if (nc > FRAG_SPACE_END) return "BAD_FRAG";
            nc *= 2u;
        }
        uint8_t *nb = (uint8_t *)realloc(f->buf, nc);
        if (!nb) return "IO_ERROR";
        f->buf = nb;
        f->buf_cap = nc;
    }

    memcpy(f->buf + frag_off, payload + 8, (size_t)plen);

    if (interval_insert(f, frag_off, end) != 0) return "IO_ERROR";

    /* Complete iff the merged coverage is exactly [0, total_len). */
    if (f->total_len != 0u && f->niv == 1u &&
        f->iv[0].start == 0u && f->iv[0].end == f->total_len) {
        st->digest = fnv1a_update(st->digest, f->buf, (size_t)f->total_len);
        st->reassembled++;
        st->packets++;
        st->total_bytes += f->total_len;
        flow_release(f);
        t->active--;
    }

    return NULL;
}

/* ------------------------------------------------------------------ */
/* File decoding                                                       */
/* ------------------------------------------------------------------ */

static int report_error(int silent, const char *code) {
    if (!silent) {
        printf("{\"ok\":false,\"error\":\"%s\"}\n", code);
    }
    return 1;
}

static int decode_file(const char *path, int silent, uint64_t *out_bytes) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return report_error(silent, "IO_ERROR");

    /* Large stdio buffer so block reads issue few syscalls. */
    setvbuf(fp, NULL, _IOFBF, 1u << 16);

    const char *err = NULL;

    /* ---- File header (32 bytes) ---------------------------------- */
    uint8_t hdr[HEADER_SIZE];
    if (fread(hdr, 1, HEADER_SIZE, fp) != HEADER_SIZE) {
        fclose(fp);
        return report_error(silent, "TRUNCATED");
    }

    if (memcmp(hdr, PCX_MAGIC, 4) != 0) {
        fclose(fp);
        return report_error(silent, "BAD_MAGIC");
    }
    if (rd16(hdr + 4) != PCX_VERSION) {
        fclose(fp);
        return report_error(silent, "BAD_VERSION");
    }
    uint16_t global_flags = rd16(hdr + 6);
    if ((global_flags & (uint16_t)0xFFFEu) != 0u) {
        fclose(fp);
        return report_error(silent, "BAD_FLAGS");
    }
    uint32_t snaplen = rd32(hdr + 8);
    uint32_t block_count = rd32(hdr + 12);
    uint32_t max_flows = rd32(hdr + 16);
    uint64_t reserved = rd64(hdr + 20);
    uint32_t hdr_crc = rd32(hdr + 28);

    if (snaplen < MIN_SNAPLEN || snaplen > MAX_SNAPLEN ||
        block_count < MIN_BLOCK_COUNT || block_count > MAX_BLOCK_COUNT ||
        max_flows < MIN_FLOW_LIMIT || max_flows > MAX_FLOW_LIMIT ||
        reserved != 0) {
        fclose(fp);
        return report_error(silent, "BAD_HEADER");
    }
    if (crc32_ieee(hdr, 28) != hdr_crc) {
        fclose(fp);
        return report_error(silent, "BAD_CRC");
    }

    /* Reused per-block buffers (peak ~2 MiB regardless of file size). */
    uint8_t *comp_buf = (uint8_t *)malloc(MAX_BLOCK_LEN);
    uint8_t *blk_buf = (uint8_t *)malloc(MAX_BLOCK_LEN);
    FlowTable ft;
    memset(&ft, 0, sizeof(ft));
    ft.cap = max_flows;
    ft.flows = (Flow *)calloc((size_t)max_flows, sizeof(Flow));
    if (!comp_buf || !blk_buf || !ft.flows) {
        free(comp_buf);
        free(blk_buf);
        free(ft.flows);
        fclose(fp);
        return report_error(silent, "IO_ERROR");
    }

    Stats st;
    memset(&st, 0, sizeof(st));
    st.digest = FNV_OFFSET_BASIS;
    uint64_t last_ts = 0;

    for (uint32_t bi = 0; bi < block_count; bi++) {
        uint8_t bh[BLOCK_HDR_SIZE];
        if (fread(bh, 1, BLOCK_HDR_SIZE, fp) != BLOCK_HDR_SIZE) {
            err = "TRUNCATED";
            goto cleanup;
        }

        if (memcmp(bh, PKBK_MAGIC, 4) != 0) {
            err = "BAD_BLOCK_MAGIC";
            goto cleanup;
        }
        uint16_t codec = rd16(bh + 4);
        uint16_t blk_reserved = rd16(bh + 6);
        uint32_t comp_len = rd32(bh + 8);
        uint32_t uncomp_len = rd32(bh + 12);
        uint32_t pkt_count = rd32(bh + 16);
        uint32_t payload_crc = rd32(bh + 20);

        if (codec > 1u || (codec == 1u && (global_flags & 1u) == 0u)) {
            err = "BAD_CODEC";
            goto cleanup;
        }
        if (blk_reserved != 0u) {
            err = "BAD_BLOCK_HEADER";
            goto cleanup;
        }
        if (comp_len < MIN_BLOCK_LEN || comp_len > MAX_BLOCK_LEN ||
            uncomp_len < MIN_BLOCK_LEN || uncomp_len > MAX_BLOCK_LEN) {
            err = "BAD_LENGTH";
            goto cleanup;
        }
        if (codec == 0u && comp_len != uncomp_len) {
            err = "BAD_LENGTH";
            goto cleanup;
        }
        /* Compression-ratio logic bomb guard (checked before decoding). */
        if ((uint64_t)uncomp_len > (uint64_t)comp_len * 32u) {
            err = "BOMB_LIMIT";
            goto cleanup;
        }
        if (pkt_count < 1u || pkt_count > MAX_PKT_COUNT) {
            err = "BAD_BLOCK_HEADER";
            goto cleanup;
        }

        const uint8_t *block_data;
        size_t block_data_len = (size_t)uncomp_len;

        if (codec == 0u) {
            /* Raw block: read straight into the reusable block buffer. */
            if (fread(blk_buf, 1, comp_len, fp) != comp_len) {
                err = "TRUNCATED";
                goto cleanup;
            }
            block_data = blk_buf;
        } else {
            if (fread(comp_buf, 1, comp_len, fp) != comp_len) {
                err = "TRUNCATED";
                goto cleanup;
            }
            if (lz77_decode(comp_buf, (size_t)comp_len,
                            blk_buf, (size_t)uncomp_len, &err) != 0) {
                goto cleanup;
            }
            block_data = blk_buf;
        }

        if (crc32_ieee(block_data, block_data_len) != payload_crc) {
            err = "BAD_CRC";
            goto cleanup;
        }

        /* ---- Frame records ---------------------------------------- */
        size_t boff = 0;
        for (uint32_t pi = 0; pi < pkt_count; pi++) {
            if (boff + FRAME_HDR_SIZE > block_data_len) {
                err = "TRUNCATED";
                goto cleanup;
            }
            const uint8_t *fr = block_data + boff;

            uint64_t ts = rd64(fr + 0);
            uint16_t link_type = rd16(fr + 8);
            uint16_t pkt_flags = rd16(fr + 10);
            uint32_t orig_len = rd32(fr + 12);
            uint32_t cap_len = rd32(fr + 16);
            uint32_t flow_id = rd32(fr + 20);
            boff += FRAME_HDR_SIZE;

            if (ts > TS_MAX || ts < last_ts) {
                err = "BAD_TIMESTAMP";
                goto cleanup;
            }
            last_ts = ts;

            if (link_type != 1u && link_type != 101u && link_type != 113u) {
                err = "BAD_LINKTYPE";
                goto cleanup;
            }

            int is_frag = (pkt_flags & 0x0001u) != 0;
            int more_frags = (pkt_flags & 0x0002u) != 0;
            int vlan_tag = (pkt_flags & 0x0004u) != 0;

            if ((pkt_flags & (uint16_t)0xFFF8u) != 0u) {
                err = "BAD_PKT_FLAGS";
                goto cleanup;
            }
            if (more_frags && !is_frag) {
                err = "BAD_FRAG";
                goto cleanup;
            }
            if (vlan_tag && link_type != 1u) {
                err = "BAD_PKT_FLAGS";
                goto cleanup;
            }

            if (orig_len < cap_len || orig_len > MAX_ORIG_LEN) {
                err = "BAD_LENGTH";
                goto cleanup;
            }
            if (cap_len < 1u || cap_len > snaplen) {
                err = "BAD_LENGTH";
                goto cleanup;
            }
            if ((uint64_t)boff + (uint64_t)cap_len > block_data_len) {
                err = "TRUNCATED";
                goto cleanup;
            }
            const uint8_t *payload = block_data + boff;

            if (!is_frag) {
                if (flow_id != 0u) {
                    err = "BAD_FRAG";
                    goto cleanup;
                }
            } else {
                if (flow_id == 0u) {
                    err = "BAD_FRAG";
                    goto cleanup;
                }
            }

            if (vlan_tag) {
                if (cap_len < 4u) {
                    err = "BAD_VLAN";
                    goto cleanup;
                }
                uint16_t tpid = (uint16_t)(((uint16_t)payload[0] << 8) |
                                           (uint16_t)payload[1]);
                if (tpid != 0x8100u && tpid != 0x88A8u) {
                    err = "BAD_VLAN";
                    goto cleanup;
                }
                uint16_t vid = (uint16_t)(((uint16_t)payload[2] << 8) |
                                          (uint16_t)payload[3]) & 0x0FFFu;
                if (vid < 1u || vid > 4094u) {
                    err = "BAD_VLAN";
                    goto cleanup;
                }
            }

            if (!is_frag) {
                st.digest = fnv1a_packet(st.digest, link_type, payload, cap_len);
                st.packets++;
                st.total_bytes += cap_len;
                boff += cap_len;
            } else {
                const char *ferr = frag_submit(&ft, flow_id, payload,
                                               cap_len, more_frags, &st);
                if (ferr) {
                    err = ferr;
                    goto cleanup;
                }
                boff += cap_len;
            }
        }

        if (boff != block_data_len) {
            err = "TRAILING_RECORD";
            goto cleanup;
        }
    }

    /* No bytes may follow the declared blocks. */
    int tail = fgetc(fp);
    if (tail != EOF) {
        err = "TRAILING_DATA";
        goto cleanup;
    }
    if (ferror(fp)) {
        err = "IO_ERROR";
        goto cleanup;
    }

    /* Every reassembly flow must be complete. */
    for (uint32_t i = 0; i < ft.cap; i++) {
        if (ft.flows[i].used) {
            err = "INCOMPLETE_FRAG";
            goto cleanup;
        }
    }

    free(comp_buf);
    free(blk_buf);
    free(ft.flows);
    fclose(fp);

    if (out_bytes) *out_bytes = st.total_bytes;
    if (!silent) {
        printf("{\"ok\":true,\"blocks\":%u,\"packets\":%llu,"
               "\"reassembled\":%llu,\"total_bytes\":%llu,\"digest\":\"%016llx\"}\n",
               block_count,
               (unsigned long long)st.packets,
               (unsigned long long)st.reassembled,
               (unsigned long long)st.total_bytes,
               (unsigned long long)st.digest);
    }
    return 0;

cleanup:
    for (uint32_t i = 0; i < ft.cap; i++) {
        if (ft.flows[i].used) flow_release(&ft.flows[i]);
    }
    free(comp_buf);
    free(blk_buf);
    free(ft.flows);
    fclose(fp);
    return report_error(silent, err ? err : "IO_ERROR");
}

/* ------------------------------------------------------------------ */
/* Built-in 32 MiB throughput benchmark                                */
/* ------------------------------------------------------------------ */

static int run_bench(void) {
    const char *path = "bench_tmp.pcx";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;

    uint32_t blocks = 64;
    uint32_t pkts_per_blk = 256;
    uint32_t pay_len = 2048;
    uint32_t rec_len = FRAME_HDR_SIZE + pay_len;
    uint32_t blk_len = pkts_per_blk * rec_len; /* 530432 */

    uint8_t hdr[HEADER_SIZE];
    memset(hdr, 0, sizeof(hdr));
    memcpy(hdr, PCX_MAGIC, 4);
    wr16(hdr + 4, PCX_VERSION);
    wr16(hdr + 6, 0);
    wr32(hdr + 8, 4096);
    wr32(hdr + 12, blocks);
    wr32(hdr + 16, 64);
    wr64(hdr + 20, 0);
    wr32(hdr + 28, crc32_ieee(hdr, 28));
    fwrite(hdr, 1, sizeof(hdr), fp);

    uint8_t *blk = (uint8_t *)malloc(blk_len);
    if (!blk) { fclose(fp); remove(path); return 1; }
    for (uint32_t p = 0; p < pkts_per_blk; p++) {
        uint8_t *r = blk + (size_t)p * rec_len;
        wr64(r + 0, (uint64_t)(p + 1) * 1000ULL);
        wr16(r + 8, 1);
        wr16(r + 10, 0);
        wr32(r + 12, pay_len);
        wr32(r + 16, pay_len);
        wr32(r + 20, 0);
        memset(r + FRAME_HDR_SIZE, (uint8_t)(p & 0xFF), pay_len);
    }

    uint8_t bh[BLOCK_HDR_SIZE];
    memcpy(bh, PKBK_MAGIC, 4);
    wr16(bh + 4, 0);
    wr16(bh + 6, 0);
    wr32(bh + 8, blk_len);
    wr32(bh + 12, blk_len);
    wr32(bh + 16, pkts_per_blk);

    for (uint32_t b = 0; b < blocks; b++) {
        for (uint32_t p = 0; p < pkts_per_blk; p++) {
            wr64(blk + (size_t)p * rec_len + 0,
                 ((uint64_t)b * pkts_per_blk + p + 1ULL) * 1000ULL);
        }
        wr32(bh + 20, crc32_ieee(blk, blk_len));
        fwrite(bh, 1, sizeof(bh), fp);
        fwrite(blk, 1, blk_len, fp);
    }
    free(blk);
    fclose(fp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0;
    int rc = decode_file(path, 1, &total_bytes);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(path);
    if (rc != 0) return 1;

    double sec = (double)(t1.tv_sec - t0.tv_sec) +
                 (double)(t1.tv_nsec - t0.tv_nsec) / 1e9;
    if (sec < 1e-6) sec = 1e-6;
    double mb_s = ((double)total_bytes / 1048576.0) / sec;
    printf("{\"ok\":true,\"total_bytes\":%llu,\"seconds\":%.4f,\"mb_s\":%.2f}\n",
           (unsigned long long)total_bytes, sec, mb_s);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "decode") == 0) {
        return decode_file(argv[2], 0, NULL);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    fprintf(stderr, "usage: netpcap <decode file|bench>\n");
    return 2;
}
