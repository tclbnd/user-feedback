/*
 * binmod - BMD2 multi-section relocatable binary image container.
 *
 * Strict, streaming, bounds-safe C11 validator:
 *   - the whole image is never resident at once (constant ~200 KiB of
 *     working buffers regardless of image size);
 *   - every multi-byte decode goes through byte-wise LE helpers, so no
 *     alignment requirements are imposed on input buffers;
 *   - all offset arithmetic is performed in uint64_t with explicit
 *     overflow and range checks;
 *   - compressed sections are decoded through a fixed 64 KiB ring
 *     buffer, so back-reference (overlap) copies never need the full
 *     uncompressed section in memory.
 */
#define _FILE_OFFSET_BITS 64

#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

/* ------------------------------------------------------------------ */
/* Constants                                                           */
/* ------------------------------------------------------------------ */

#define BMD_HDR_SIZE   40u
#define SEC_HDR_SIZE   40u
#define ENTRY_SIZE     16u
#define MAX_SECTIONS   1024u
#define MAX_SEC_UNCOMP (16u * 1024u * 1024u)
#define MAX_TOT_UNCOMP (64u * 1024u * 1024u)
#define IO_BUF_SIZE    (64u * 1024u)
#define RING_SIZE      (64u * 1024u)
#define RING_MASK      ((size_t)RING_SIZE - 1u)
#define MAX_ALIGN      4096u

#define ST_PROGBITS 1u
#define ST_STRTAB   2u
#define ST_SYMTAB   3u
#define ST_RELA     4u
#define ST_NOTE     5u

#define SF_COMPRESSED 0x01u
#define SF_EXEC       0x02u
#define SF_WRITE      0x04u
#define SF_KNOWN      (SF_COMPRESSED | SF_EXEC | SF_WRITE)

static const uint8_t BMD_MAGIC[8] = {'B', 'M', 'D', '2', 0x7F, 0x01, '\r', '\n'};
#define FNV_OFFSET 14695981039346656037ULL
#define FNV_PRIME  1099511628211ULL

/* ------------------------------------------------------------------ */
/* Result / error helpers                                              */
/* ------------------------------------------------------------------ */

typedef struct {
    int ok;
    const char *err;
    uint32_t sections;
    uint32_t symbols;
    uint32_t relocs;
    uint64_t total_uncomp;
    uint64_t digest;
} inspect_result_t;

static inspect_result_t fail_result(const char *code) {
    inspect_result_t r;
    memset(&r, 0, sizeof(r));
    r.ok = 0;
    r.err = code;
    return r;
}

/* ------------------------------------------------------------------ */
/* Byte-wise little-endian readers/writers (alignment safe)            */
/* ------------------------------------------------------------------ */

static uint16_t rd_le16(const uint8_t *p) {
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}
static uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint64_t rd_le64(const uint8_t *p) {
    return (uint64_t)rd_le32(p) | ((uint64_t)rd_le32(p + 4) << 32);
}
static void wr_le16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
}
static void wr_le32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void wr_le64(uint8_t *p, uint64_t v) {
    wr_le32(p, (uint32_t)v);
    wr_le32(p + 4, (uint32_t)(v >> 32));
}

/* ------------------------------------------------------------------ */
/* IEEE CRC32 and FNV-1a                                               */
/* ------------------------------------------------------------------ */

static uint32_t crc_table[256];

static void crc_init(void) {
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++)
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        crc_table[i] = c;
    }
}
static uint32_t crc_feed(uint32_t crc, const uint8_t *p, size_t n) {
    crc ^= 0xFFFFFFFFu;
    for (size_t i = 0; i < n; i++)
        crc = crc_table[(crc ^ p[i]) & 0xFFu] ^ (crc >> 8);
    return crc ^ 0xFFFFFFFFu;
}
static uint64_t fnv_feed(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= (uint64_t)p[i];
        h *= FNV_PRIME;
    }
    return h;
}

/* ------------------------------------------------------------------ */
/* Streaming file access                                               */
/* ------------------------------------------------------------------ */

typedef void (*chunk_cb)(const uint8_t *p, size_t n, void *ud);

/*
 * Read [off, off+len) in fixed-size chunks and invoke cb for each.
 * Returns 0 on success, 1 on truncated/short input, -1 on I/O error.
 */
static int stream_range(FILE *fp, uint64_t off, uint32_t len,
                        uint8_t *iobuf, chunk_cb cb, void *ud) {
    if (len == 0) return 0;
    if (fseeko(fp, (off_t)off, SEEK_SET) != 0) return -1;
    uint32_t remain = len;
    while (remain > 0) {
        size_t want = remain > IO_BUF_SIZE ? IO_BUF_SIZE : (size_t)remain;
        size_t got = fread(iobuf, 1, want, fp);
        if (got == 0) return ferror(fp) ? -1 : 1;
        cb(iobuf, got, ud);
        remain -= (uint32_t)got;
        if (got < want && remain > 0) return ferror(fp) ? -1 : 1;
    }
    return 0;
}

/* Load [off, off+len) into a freshly allocated buffer. */
static int load_range(FILE *fp, uint64_t off, uint32_t len, uint8_t **out) {
    uint8_t *buf = (uint8_t *)malloc(len ? (size_t)len : 1u);
    if (!buf) return -1;
    if (len == 0) { *out = buf; return 0; }
    if (fseeko(fp, (off_t)off, SEEK_SET) != 0) { free(buf); return -1; }
    uint32_t done = 0;
    while (done < len) {
        size_t got = fread(buf + done, 1, (size_t)(len - done), fp);
        if (got == 0) { free(buf); return ferror(fp) ? -1 : 1; }
        done += (uint32_t)got;
    }
    *out = buf;
    return 0;
}

/* Bounded byte source over a section's on-disk byte range. */
typedef struct {
    FILE *fp;
    uint64_t end;      /* absolute end offset of the section  */
    uint64_t pos;      /* current absolute offset             */
    uint64_t consumed; /* bytes consumed within the section   */
    uint8_t buf[IO_BUF_SIZE];
    size_t bpos, blen;
} bytesrc_t;

static int bytesrc_open(bytesrc_t *s, FILE *fp, uint64_t off, uint32_t len) {
    s->fp = fp;
    s->end = off + (uint64_t)len;
    s->pos = off;
    s->consumed = 0;
    s->bpos = s->blen = 0;
    if (len && fseeko(fp, (off_t)off, SEEK_SET) != 0) return -1;
    return 0;
}
/* Returns 0 with a byte, 1 on end-of-section (truncated stream), -1 I/O. */
static int bytesrc_get(bytesrc_t *s, uint8_t *out) {
    if (s->bpos == s->blen) {
        if (s->pos >= s->end) return 1;
        uint64_t avail = s->end - s->pos;
        size_t want = avail > IO_BUF_SIZE ? IO_BUF_SIZE : (size_t)avail;
        size_t got = fread(s->buf, 1, want, s->fp);
        if (got == 0) return ferror(s->fp) ? -1 : 1;
        s->bpos = 0;
        s->blen = got;
        s->pos += got;
    }
    *out = s->buf[s->bpos++];
    s->consumed++;
    return 0;
}

/* ------------------------------------------------------------------ */
/* Chunk callbacks                                                     */
/* ------------------------------------------------------------------ */

static void cb_crc(const uint8_t *p, size_t n, void *ud) {
    uint32_t *crc = (uint32_t *)ud;
    *crc = crc_feed(*crc, p, n);
}
typedef struct { uint32_t crc; uint64_t hash; } mix_t;
static void cb_crc_hash(const uint8_t *p, size_t n, void *ud) {
    mix_t *m = (mix_t *)ud;
    m->crc = crc_feed(m->crc, p, n);
    m->hash = fnv_feed(m->hash, p, n);
}

/* ------------------------------------------------------------------ */
/* Section descriptor                                                  */
/* ------------------------------------------------------------------ */

typedef struct {
    uint32_t name_off;
    uint32_t type;
    uint32_t flags;
    uint32_t link;
    uint64_t file_off;
    uint32_t file_size;
    uint32_t uncomp_size;
    uint32_t align;
    uint32_t crc;
} sec_t;

/* ------------------------------------------------------------------ */
/* String table validation                                             */
/* ------------------------------------------------------------------ */

/*
 * Validate a referenced string: offset must be non-zero, in range, and
 * point at one or more visible ASCII bytes (0x21..0x7E) terminated by
 * NUL inside the table.  On success returns 0 and *len receives the
 * string length (excluding NUL).
 */
static int str_lookup(const uint8_t *tab, uint32_t tlen,
                      uint32_t off, uint32_t *len) {
    if (off == 0 || off >= tlen) return -1;
    uint32_t k = off;
    while (k < tlen && tab[k] != 0) {
        uint8_t c = tab[k];
        if (c < 0x21u || c > 0x7Eu) return -1;
        k++;
    }
    if (k >= tlen || k == off) return -1; /* no NUL, or empty string */
    *len = k - off;
    return 0;
}

/* ------------------------------------------------------------------ */
/* LZ section decoder (streaming, 64 KiB output ring)                  */
/* ------------------------------------------------------------------ */

/*
 * Decode one compressed section while updating the FNV hash.
 * Assumes the compressed byte CRC has already been verified.
 * Returns 0 on success, 1 on TRUNCATED, 2 on BAD_COMPRESS.
 */
static int lz_decode(FILE *fp, const sec_t *sec, uint64_t *hash) {
    bytesrc_t in;
    int rc = bytesrc_open(&in, fp, sec->file_off, sec->file_size);
    if (rc) return 1;
    uint8_t ring[RING_SIZE];
    size_t dp = 0;
    const size_t want = sec->uncomp_size;

    while (dp < want) {
        uint8_t ctrl;
        rc = bytesrc_get(&in, &ctrl);
        if (rc) return 1;                    /* control word cut off */

        if ((ctrl & 0x80u) == 0) {
            /* Literal run: ctrl+1 bytes. */
            size_t run = (size_t)ctrl + 1u;
            if (run > want - dp) return 2;  /* output overrun */
            for (size_t k = 0; k < run; k++) {
                uint8_t b;
                rc = bytesrc_get(&in, &b);
                if (rc) return 1;            /* literal cut off */
                ring[dp & RING_MASK] = b;
                *hash = fnv_feed(*hash, &b, 1);
                dp++;
            }
        } else {
            /* Back copy: length (ctrl&0x7f)+3, u16 LE distance. */
            uint8_t lo, hi;
            rc = bytesrc_get(&in, &lo);
            if (rc) return 1;
            rc = bytesrc_get(&in, &hi);
            if (rc) return 1;
            uint32_t dist = (uint32_t)lo | ((uint32_t)hi << 8);
            size_t mlen = (size_t)(ctrl & 0x7Fu) + 3u;
            if (dist == 0u || (size_t)dist > dp) return 2; /* bad distance */
            if (mlen > want - dp) return 2;                /* output overrun */
            for (size_t k = 0; k < mlen; k++) {
                uint8_t b = ring[(dp - (size_t)dist) & RING_MASK];
                ring[dp & RING_MASK] = b;
                *hash = fnv_feed(*hash, &b, 1);
                dp++;
            }
        }
    }
    if (in.consumed != sec->file_size) return 2; /* trailing bytes */
    return 0;
}

/* ------------------------------------------------------------------ */
/* Core inspection                                                     */
/* ------------------------------------------------------------------ */

static inspect_result_t inspect_image(const char *path) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return fail_result("IO_ERROR");

    if (fseeko(fp, 0, SEEK_END) != 0) { fclose(fp); return fail_result("IO_ERROR"); }
    off_t fsz = ftello(fp);
    if (fsz < 0) { fclose(fp); return fail_result("IO_ERROR"); }
    uint64_t fsize = (uint64_t)fsz;

    /* Magic: anything shorter than 8 bytes cannot carry the magic. */
    if (fsize < 8) { fclose(fp); return fail_result("BAD_MAGIC"); }
    uint8_t magic[8];
    if (fseeko(fp, 0, SEEK_SET) != 0 ||
        fread(magic, 1, 8, fp) != 8) { fclose(fp); return fail_result("IO_ERROR"); }
    if (memcmp(magic, BMD_MAGIC, 8) != 0) { fclose(fp); return fail_result("BAD_MAGIC"); }
    if (fsize < BMD_HDR_SIZE) { fclose(fp); return fail_result("TRUNCATED"); }

    uint8_t hdr[BMD_HDR_SIZE];
    if (fseeko(fp, 0, SEEK_SET) != 0 ||
        fread(hdr, 1, BMD_HDR_SIZE, fp) != BMD_HDR_SIZE) {
        fclose(fp);
        return fail_result("IO_ERROR");
    }

    uint16_t version   = rd_le16(hdr + 8);
    uint16_t hdr_flags = rd_le16(hdr + 10);
    uint32_t sec_count = rd_le32(hdr + 12);
    uint32_t shstr_idx = rd_le32(hdr + 16);
    uint32_t reserved  = rd_le32(hdr + 20);
    uint64_t sh_off    = rd_le64(hdr + 24);
    uint32_t entry_sec = rd_le32(hdr + 32);
    uint32_t entry_off = rd_le32(hdr + 36);

    if (sec_count > MAX_SECTIONS) { fclose(fp); return fail_result("BOMB_LIMIT"); }
    if (version != 1u || hdr_flags != 0u || reserved != 0u ||
        sec_count == 0u || shstr_idx >= sec_count || entry_sec >= sec_count) {
        fclose(fp);
        return fail_result("BAD_HEADER");
    }

    /* Section header table range (table body + trailing CRC32 word). */
    uint64_t body_bytes = (uint64_t)sec_count * SEC_HDR_SIZE;
    uint64_t sh_end;
    if (__builtin_add_overflow(sh_off, body_bytes, &sh_end) ||
        __builtin_add_overflow(sh_end, 4u, &sh_end) ||
        sh_off < BMD_HDR_SIZE || sh_end > fsize) {
        fclose(fp);
        return fail_result("BAD_OFFSET");
    }

    uint8_t *shbuf = (uint8_t *)malloc((size_t)body_bytes);
    sec_t *secs = (sec_t *)calloc(sec_count, sizeof(sec_t));
    uint8_t **tabs = (uint8_t **)calloc(sec_count, sizeof(uint8_t *));
    uint32_t *tab_len = (uint32_t *)calloc(sec_count, sizeof(uint32_t));
    uint8_t *iobuf = (uint8_t *)malloc(IO_BUF_SIZE);
    if (!shbuf || !secs || !tabs || !tab_len || !iobuf) {
        free(shbuf); free(secs); free(tabs); free(tab_len); free(iobuf);
        fclose(fp);
        return fail_result("IO_ERROR");
    }

    inspect_result_t result;
    memset(&result, 0, sizeof(result));
    const char *err = NULL;
    int rc;

    /* Read the section header table body and verify its CRC. */
    rc = load_range(fp, sh_off, (uint32_t)body_bytes, &shbuf);
    if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
    if (rc < 0) { err = "IO_ERROR"; goto cleanup; }
    uint32_t sh_crc = crc_feed(0, shbuf, (size_t)body_bytes);
    uint8_t crcword[4];
    if (fseeko(fp, (off_t)(sh_off + body_bytes), SEEK_SET) != 0 ||
        fread(crcword, 1, 4, fp) != 4) { err = "IO_ERROR"; goto cleanup; }
    if (sh_crc != rd_le32(crcword)) { err = "BAD_CRC"; goto cleanup; }

    /* Parse descriptors and validate every self-contained field. */
    uint64_t total_uncomp = 0;
    for (uint32_t i = 0; i < sec_count; i++) {
        const uint8_t *e = shbuf + (size_t)i * SEC_HDR_SIZE;
        sec_t *s = &secs[i];
        s->name_off    = rd_le32(e);
        s->type        = rd_le32(e + 4);
        s->flags       = rd_le32(e + 8);
        s->link        = rd_le32(e + 12);
        s->file_off    = rd_le64(e + 16);
        s->file_size   = rd_le32(e + 24);
        s->uncomp_size = rd_le32(e + 28);
        s->align       = rd_le32(e + 32);
        s->crc         = rd_le32(e + 36);

        if (s->type < ST_PROGBITS || s->type > ST_NOTE) { err = "BAD_SECTION"; goto cleanup; }
        if (s->flags & ~SF_KNOWN) { err = "BAD_SECTION"; goto cleanup; }
        if ((s->flags & SF_EXEC) && (s->flags & SF_WRITE)) { err = "BAD_WX"; goto cleanup; }
        if ((s->flags & SF_COMPRESSED) &&
            s->type != ST_PROGBITS && s->type != ST_NOTE) { err = "BAD_SECTION"; goto cleanup; }
        if (!(s->flags & SF_COMPRESSED) && s->file_size != s->uncomp_size) {
            err = "BAD_SECTION"; goto cleanup;
        }
        if (s->align < 1u || s->align > MAX_ALIGN ||
            (s->align & (s->align - 1u)) != 0u ||
            (s->file_off & ((uint64_t)s->align - 1u)) != 0u) {
            err = "BAD_ALIGN"; goto cleanup;
        }
        if (s->uncomp_size > MAX_SEC_UNCOMP) { err = "BOMB_LIMIT"; goto cleanup; }
        total_uncomp += s->uncomp_size;
        if (total_uncomp > MAX_TOT_UNCOMP) { err = "BOMB_LIMIT"; goto cleanup; }
    }

    /* All data intervals must live in [40, fsize). */
    for (uint32_t i = 0; i < sec_count; i++) {
        const sec_t *s = &secs[i];
        uint64_t end;
        if (__builtin_add_overflow(s->file_off, (uint64_t)s->file_size, &end) ||
            s->file_off < BMD_HDR_SIZE || end > fsize) {
            err = "BAD_OFFSET"; goto cleanup;
        }
    }
    /* Pairwise non-overlap, including the section header table interval. */
    for (uint32_t i = 0; i < sec_count; i++) {
        uint64_t a0 = secs[i].file_off;
        uint64_t a1 = a0 + secs[i].file_size;
        if (a0 < sh_end && sh_off < a1) { err = "BAD_OFFSET"; goto cleanup; }
        for (uint32_t j = i + 1; j < sec_count; j++) {
            uint64_t b0 = secs[j].file_off;
            uint64_t b1 = b0 + secs[j].file_size;
            if (a0 < b1 && b0 < a1) { err = "BAD_OFFSET"; goto cleanup; }
        }
    }

    /* Entry point must land inside an executable PROGBITS section. */
    {
        const sec_t *es = &secs[entry_sec];
        if (es->type != ST_PROGBITS || !(es->flags & SF_EXEC) ||
            entry_off >= es->uncomp_size) {
            err = "BAD_ENTRY"; goto cleanup;
        }
    }

    /* Load and structurally validate every string table (with CRC). */
    for (uint32_t i = 0; i < sec_count; i++) {
        if (secs[i].type != ST_STRTAB) continue;
        uint32_t len = secs[i].file_size;
        uint32_t crc = 0;
        rc = stream_range(fp, secs[i].file_off, len, iobuf, cb_crc, &crc);
        if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
        if (rc < 0) { err = "IO_ERROR"; goto cleanup; }
        if (crc != secs[i].crc) { err = "BAD_CRC"; goto cleanup; }
        uint8_t *tab;
        rc = load_range(fp, secs[i].file_off, len, &tab);
        if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
        if (rc < 0) { err = "IO_ERROR"; goto cleanup; }
        if (len < 2u || tab[0] != 0u || tab[len - 1u] != 0u) {
            free(tab); err = "BAD_STRTAB"; goto cleanup;
        }
        tabs[i] = tab;
        tab_len[i] = len;
    }
    if (!tabs[shstr_idx]) { err = "BAD_HEADER"; goto cleanup; }

    /* ---- Digest pass A: section names ---- */
    uint64_t digest = FNV_OFFSET;
    for (uint32_t i = 0; i < sec_count; i++) {
        uint32_t nlen;
        if (str_lookup(tabs[shstr_idx], tab_len[shstr_idx],
                       secs[i].name_off, &nlen) != 0) {
            err = "BAD_STRTAB"; goto cleanup;
        }
        digest = fnv_feed(digest, tabs[shstr_idx] + secs[i].name_off, nlen);
    }

    /* ---- Validation + digest pass B: symbol tables and their names ---- */
    uint32_t symbol_count = 0;
    for (uint32_t i = 0; i < sec_count; i++) {
        if (secs[i].type != ST_SYMTAB) continue;
        const sec_t *s = &secs[i];
        if (s->file_size % ENTRY_SIZE != 0u ||
            s->link >= sec_count || !tabs[s->link]) {
            err = "BAD_SYMTAB"; goto cleanup;
        }
        uint32_t crc = 0;
        rc = stream_range(fp, s->file_off, s->file_size, iobuf, cb_crc, &crc);
        if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
        if (rc < 0) { err = "IO_ERROR"; goto cleanup; }
        if (crc != s->crc) { err = "BAD_CRC"; goto cleanup; }
        uint8_t *sym;
        rc = load_range(fp, s->file_off, s->file_size, &sym);
        if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
        if (rc < 0) { err = "IO_ERROR"; goto cleanup; }

        uint32_t nsym = s->file_size / ENTRY_SIZE;
        const uint8_t *strtab = tabs[s->link];
        uint32_t strlen_ = tab_len[s->link];
        int bad = 0;
        for (uint32_t k = 0; k < nsym; k++) {
            const uint8_t *en = sym + (size_t)k * ENTRY_SIZE;
            uint32_t noff  = rd_le32(en);
            uint32_t sidx  = rd_le32(en + 4);
            uint32_t voff  = rd_le32(en + 8);
            uint32_t vsize = rd_le32(en + 12);
            uint32_t nlen;
            if (str_lookup(strtab, strlen_, noff, &nlen) != 0) { bad = 1; break; }
            if (sidx >= sec_count || secs[sidx].type != ST_PROGBITS) { bad = 1; break; }
            uint64_t span = (uint64_t)voff + (uint64_t)vsize;
            if (span > secs[sidx].uncomp_size) { bad = 1; break; }
            digest = fnv_feed(digest, strtab + noff, nlen);
            symbol_count++;
        }
        free(sym);
        if (bad) { err = "BAD_SYMTAB"; goto cleanup; }
    }

    /* String tables are no longer needed. */
    for (uint32_t i = 0; i < sec_count; i++) { free(tabs[i]); tabs[i] = NULL; }

    /* ---- Validation + digest pass C: relocation tables ---- */
    uint32_t reloc_count = 0;
    for (uint32_t i = 0; i < sec_count; i++) {
        if (secs[i].type != ST_RELA) continue;
        const sec_t *s = &secs[i];
        if (s->file_size % ENTRY_SIZE != 0u ||
            s->link >= sec_count || secs[s->link].type != ST_SYMTAB) {
            err = "BAD_RELOC"; goto cleanup;
        }
        uint32_t nsym = secs[s->link].file_size / ENTRY_SIZE;
        uint32_t crc = 0;
        rc = stream_range(fp, s->file_off, s->file_size, iobuf, cb_crc, &crc);
        if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
        if (rc < 0) { err = "IO_ERROR"; goto cleanup; }
        if (crc != s->crc) { err = "BAD_CRC"; goto cleanup; }
        uint8_t *rel;
        rc = load_range(fp, s->file_off, s->file_size, &rel);
        if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
        if (rc < 0) { err = "IO_ERROR"; goto cleanup; }

        uint32_t nrel = s->file_size / ENTRY_SIZE;
        int bad = 0;
        for (uint32_t k = 0; k < nrel; k++) {
            const uint8_t *en = rel + (size_t)k * ENTRY_SIZE;
            uint32_t tsec  = rd_le32(en);
            uint32_t off   = rd_le32(en + 4);
            uint32_t sidx  = rd_le32(en + 8);
            uint32_t rtype = rd_le32(en + 12);
            if (rtype != 1u && rtype != 2u) { bad = 1; break; }
            uint32_t width = rtype == 1u ? 4u : 8u;
            if (sidx >= nsym) { bad = 1; break; }
            if (tsec >= sec_count || secs[tsec].type != ST_PROGBITS) { bad = 1; break; }
            uint64_t span = (uint64_t)off + (uint64_t)width;
            if (span > secs[tsec].uncomp_size) { bad = 1; break; }
        }
        if (!bad) {
            digest = fnv_feed(digest, rel, s->file_size);
            reloc_count += nrel;
        }
        free(rel);
        if (bad) { err = "BAD_RELOC"; goto cleanup; }
    }

    /* ---- Pass D: PROGBITS / NOTE data, CRC + streaming decode/digest ---- */
    for (uint32_t i = 0; i < sec_count; i++) {
        const sec_t *s = &secs[i];
        if (s->type != ST_PROGBITS && s->type != ST_NOTE) continue;

        if (!(s->flags & SF_COMPRESSED)) {
            /* Single streaming pass: CRC and FNV over the raw bytes. */
            mix_t mix;
            mix.crc = 0;
            mix.hash = digest;
            rc = stream_range(fp, s->file_off, s->file_size, iobuf,
                              cb_crc_hash, &mix);
            if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
            if (rc < 0) { err = "IO_ERROR"; goto cleanup; }
            if (mix.crc != s->crc) { err = "BAD_CRC"; goto cleanup; }
            digest = mix.hash;
        } else {
            /* Pass 1: CRC of the on-disk compressed bytes. */
            uint32_t crc = 0;
            rc = stream_range(fp, s->file_off, s->file_size, iobuf,
                              cb_crc, &crc);
            if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
            if (rc < 0) { err = "IO_ERROR"; goto cleanup; }
            if (crc != s->crc) { err = "BAD_CRC"; goto cleanup; }
            /* Pass 2: bounded streaming decode directly into the digest. */
            rc = lz_decode(fp, s, &digest);
            if (rc == 1) { err = "TRUNCATED"; goto cleanup; }
            if (rc == 2) { err = "BAD_COMPRESS"; goto cleanup; }
        }
    }

    result.ok = 1;
    result.sections = sec_count;
    result.symbols = symbol_count;
    result.relocs = reloc_count;
    result.total_uncomp = total_uncomp;
    result.digest = digest;

cleanup: {
    inspect_result_t failed;
    if (err) failed = fail_result(err);
    for (uint32_t i = 0; i < sec_count; i++) free(tabs[i]);
    free(tab_len);
    free(tabs);
    free(secs);
    free(shbuf);
    free(iobuf);
    fclose(fp);
    if (err) return failed;
    return result;
}
}

/* ------------------------------------------------------------------ */
/* 32 MiB benchmark: build a real compressed multi-section image,      */
/* then stream-validate it, measuring throughput and peak RSS.         */
/* ------------------------------------------------------------------ */

#define BENCH_PROG_SECTIONS 32u
#define BENCH_SEC_UNCOMP    (1024u * 1024u)

typedef struct {
    FILE *fp;
    uint8_t buf[IO_BUF_SIZE];
    size_t len;
    uint32_t crc;
} writer_t;

static int writer_flush(writer_t *w) {
    size_t off = 0;
    while (off < w->len) {
        size_t n = fwrite(w->buf + off, 1, w->len - off, w->fp);
        if (n == 0) return -1;
        off += n;
    }
    w->len = 0;
    return 0;
}
static int writer_put(writer_t *w, uint8_t b) {
    w->crc = crc_feed(w->crc, &b, 1);
    w->buf[w->len++] = b;
    if (w->len == IO_BUF_SIZE) return writer_flush(w);
    return 0;
}
static int writer_write(writer_t *w, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++)
        if (writer_put(w, p[i]) != 0) return -1;
    return 0;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static int open_bench_temp(char *tpl, size_t cap, int *out_fd) {
    static const char *candidates[] = {
        ".", ".tmp", NULL
    };
    const char *env = getenv("TMPDIR");
    const char *dirs[4];
    int nd = 0;
    for (int i = 0; candidates[i] && nd < 3; i++) dirs[nd++] = candidates[i];
    if (env && env[0]) dirs[nd++] = env;
    dirs[nd++] = "/tmp";
    for (int i = 0; i < nd; i++) {
        snprintf(tpl, cap, "%s/binmod_bench_XXXXXX", dirs[i]);
        int fd = mkstemp(tpl);
        if (fd >= 0) { *out_fd = fd; return 0; }
    }
    return -1;
}

static int run_bench(void) {
    char tpl[512];
    int fd;
    if (open_bench_temp(tpl, sizeof(tpl), &fd) != 0) {
        printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }
    FILE *fp = fdopen(fd, "wb+");
    if (!fp) { close(fd); unlink(tpl); printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n"); return 1; }

    /* Build the section-name string table. */
    uint8_t shstr[2048];
    uint32_t shstr_len = 0;
    uint32_t name_off[BENCH_PROG_SECTIONS + 1];
    shstr[shstr_len++] = 0;
    const char *sname = ".shstrtab";
    name_off[0] = shstr_len;
    memcpy(shstr + shstr_len, sname, strlen(sname));
    shstr_len += (uint32_t)strlen(sname);
    shstr[shstr_len++] = 0;
    for (uint32_t i = 0; i < BENCH_PROG_SECTIONS; i++) {
        char nm[16];
        snprintf(nm, sizeof(nm), ".text%02u", i);
        name_off[i + 1] = shstr_len;
        memcpy(shstr + shstr_len, nm, strlen(nm));
        shstr_len += (uint32_t)strlen(nm);
        shstr[shstr_len++] = 0;
    }

    uint32_t total_sec = BENCH_PROG_SECTIONS + 1u; /* + shstrtab */
    uint64_t sec_off[BENCH_PROG_SECTIONS + 1];
    uint32_t sec_flen[BENCH_PROG_SECTIONS + 1];
    uint32_t sec_crc[BENCH_PROG_SECTIONS + 1];

    /* Reserve the 40-byte file header. */
    uint8_t zeros[BMD_HDR_SIZE];
    memset(zeros, 0, sizeof(zeros));
    if (fwrite(zeros, 1, BMD_HDR_SIZE, fp) != BMD_HDR_SIZE) goto bench_io_fail;

    writer_t w;
    w.fp = fp;
    w.len = 0;

    /* Section 0: string table (uncompressed). */
    while ((uint64_t)ftello(fp) % 8u != 0u) {
        uint8_t z = 0;
        if (fwrite(&z, 1, 1, fp) != 1) goto bench_io_fail;
    }
    sec_off[0] = (uint64_t)ftello(fp);
    w.crc = 0;
    if (writer_write(&w, shstr, shstr_len) != 0 || writer_flush(&w) != 0) goto bench_io_fail;
    sec_flen[0] = shstr_len;
    sec_crc[0] = w.crc;

    /* Sections 1..32: 1 MiB each, LZ-compressed with overlap back-copies. */
    for (uint32_t si = 1; si <= BENCH_PROG_SECTIONS; si++) {
        while ((uint64_t)ftello(fp) % 8u != 0u) {
            uint8_t z = 0;
            if (fwrite(&z, 1, 1, fp) != 1) goto bench_io_fail;
        }
        sec_off[si] = (uint64_t)ftello(fp);
        w.crc = 0;
        w.len = 0;
        size_t dp = 0;
        /* Seed literal run (also seeds the ring window). */
        uint8_t seed[128];
        for (uint32_t k = 0; k < 128u; k++)
            seed[k] = (uint8_t)((k * 37u + 11u) & 0xFFu);
        if (writer_put(&w, 127) != 0 || writer_write(&w, seed, 128) != 0) goto bench_io_fail;
        dp += 128;
        while (dp < BENCH_SEC_UNCOMP) {
            size_t rem = BENCH_SEC_UNCOMP - dp;
            if (rem >= 130u) {
                /* match: len 130, dist 64 (deliberately overlapping). */
                if (writer_put(&w, 0xFFu) != 0) goto bench_io_fail;
                if (writer_put(&w, 64u) != 0 || writer_put(&w, 0u) != 0) goto bench_io_fail;
                dp += 130u;
            } else if (rem <= 128u) {
                if (writer_put(&w, (uint8_t)(rem - 1u)) != 0) goto bench_io_fail;
                for (size_t k = 0; k < rem; k++)
                    if (writer_put(&w, (uint8_t)(((dp + k) * 37u + 11u) & 0xFFu)) != 0)
                        goto bench_io_fail;
                dp += rem;
            } else { /* rem == 129 */
                if (writer_put(&w, 127) != 0) goto bench_io_fail;
                for (size_t k = 0; k < 128u; k++)
                    if (writer_put(&w, (uint8_t)(((dp + k) * 37u + 11u) & 0xFFu)) != 0)
                        goto bench_io_fail;
                dp += 128u;
                if (writer_put(&w, 0) != 0) goto bench_io_fail;
                if (writer_put(&w, (uint8_t)((dp * 37u + 11u) & 0xFFu)) != 0)
                    goto bench_io_fail;
                dp += 1u;
            }
        }
        if (writer_flush(&w) != 0) goto bench_io_fail;
        sec_flen[si] = (uint32_t)((uint64_t)ftello(fp) - sec_off[si]);
        sec_crc[si] = w.crc;
    }
    while ((uint64_t)ftello(fp) % 8u != 0u) {
        uint8_t z = 0;
        if (fwrite(&z, 1, 1, fp) != 1) goto bench_io_fail;
    }

    uint64_t sh_off = (uint64_t)ftello(fp);
    uint8_t shbuf[MAX_SECTIONS * SEC_HDR_SIZE];
    uint32_t shlen = 0;
    for (uint32_t i = 0; i < total_sec; i++) {
        uint8_t e[SEC_HDR_SIZE];
        memset(e, 0, sizeof(e));
        uint32_t type = (i == 0) ? ST_STRTAB : ST_PROGBITS;
        uint32_t flags = (i == 0) ? 0u : SF_COMPRESSED;
        if (i == 1) flags |= SF_EXEC; /* entry section */
        uint32_t ulen = (i == 0) ? shstr_len : BENCH_SEC_UNCOMP;
        wr_le32(e, name_off[i]);
        wr_le32(e + 4, type);
        wr_le32(e + 8, flags);
        wr_le32(e + 12, 0);
        wr_le64(e + 16, sec_off[i]);
        wr_le32(e + 24, sec_flen[i]);
        wr_le32(e + 28, ulen);
        wr_le32(e + 32, 8);
        wr_le32(e + 36, sec_crc[i]);
        memcpy(shbuf + shlen, e, SEC_HDR_SIZE);
        shlen += SEC_HDR_SIZE;
    }
    uint32_t sh_crc = crc_feed(0, shbuf, shlen);
    if (fwrite(shbuf, 1, shlen, fp) != shlen) goto bench_io_fail;
    uint8_t cw[4];
    wr_le32(cw, sh_crc);
    if (fwrite(cw, 1, 4, fp) != 4) goto bench_io_fail;

    /* Rewrite the file header now that sh_off is known. */
    uint8_t hdr[BMD_HDR_SIZE];
    memset(hdr, 0, sizeof(hdr));
    memcpy(hdr, BMD_MAGIC, 8);
    wr_le16(hdr + 8, 1);
    wr_le16(hdr + 10, 0);
    wr_le32(hdr + 12, total_sec);
    wr_le32(hdr + 16, 0);              /* shstr_idx */
    wr_le32(hdr + 20, 0);              /* reserved */
    wr_le64(hdr + 24, sh_off);
    wr_le32(hdr + 32, 1);              /* entry_sec */
    wr_le32(hdr + 36, 0);              /* entry_off */
    if (fseeko(fp, 0, SEEK_SET) != 0 ||
        fwrite(hdr, 1, BMD_HDR_SIZE, fp) != BMD_HDR_SIZE) goto bench_io_fail;
    if (fclose(fp) != 0) {
        unlink(tpl);
        printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
        return 1;
    }

    double t0 = now_sec();
    inspect_result_t r = inspect_image(tpl);
    double dt = now_sec() - t0;
    uint64_t total = (uint64_t)BENCH_PROG_SECTIONS * BENCH_SEC_UNCOMP;
    unlink(tpl);

    if (!r.ok) {
        printf("{\"ok\":false,\"error\":\"%s\"}\n", r.err);
        return 1;
    }
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    long rss = ru.ru_maxrss;
#if !defined(__APPLE__)
    rss *= 1024L; /* Linux reports KiB, macOS reports bytes */
#endif
    double mbps = dt > 1e-9 ? ((double)total / (1024.0 * 1024.0)) / dt : 9999.0;
    printf("{\"ok\":true,\"sections\":%u,\"total_uncomp\":%llu,\"seconds\":%.4f,"
           "\"mb_s\":%.2f,\"max_rss\":%ld,\"digest\":\"%016" PRIx64 "\"}\n",
           r.sections, (unsigned long long)total, dt, mbps, rss, r.digest);
    return 0;

bench_io_fail:
    fclose(fp);
    unlink(tpl);
    printf("{\"ok\":false,\"error\":\"IO_ERROR\"}\n");
    return 1;
}

/* ------------------------------------------------------------------ */

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    crc_init();

    if (strcmp(argv[1], "bench") == 0) {
        return run_bench();
    }
    if (strcmp(argv[1], "inspect") == 0 && argc >= 3) {
        inspect_result_t r = inspect_image(argv[2]);
        if (r.ok) {
            printf("{\"ok\":true,\"sections\":%u,\"symbols\":%u,\"relocs\":%u,"
                   "\"total_uncomp\":%" PRIu64 ",\"digest\":\"%016" PRIx64 "\"}\n",
                   r.sections, r.symbols, r.relocs, r.total_uncomp, r.digest);
            return 0;
        }
        printf("{\"ok\":false,\"error\":\"%s\"}\n", r.err);
        return 1;
    }
    return 2;
}
