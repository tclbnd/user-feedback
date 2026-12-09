#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#if defined(__ARM_FEATURE_CRC32)
#include <arm_acle.h>
#endif

#define FNV_OFFSET 0xcbf29ce484222325ULL
#define FNV_PRIME  0x100000001b3ULL

#define DNS_HEADER_LEN 12u
#define MAX_DNS_LEN 65535u
#define MAX_ARCHIVE_MSG_BYTES ((uint64_t)64u * 1024u * 1024u)
#define MAX_NAME_EXPANDED_LEN 255u
#define MAX_POINTER_HOPS 32u

typedef enum {
    ST_OK = 0,
    ST_TRUNCATED,
    ST_BAD_MAGIC,
    ST_BAD_HEADER,
    ST_BAD_DNS_HEADER,
    ST_BAD_CRC,
    ST_TRAILING_DATA,
    ST_BOMB_LIMIT,
    ST_BAD_POINTER,
    ST_BAD_NAME,
    ST_NAME_TOO_LONG,
    ST_BAD_RDATA,
    ST_BAD_EDNS,
    ST_IO_ERROR
} status_t;

typedef struct {
    uint64_t questions;
    uint64_t records;
    uint64_t names;
} counts_t;

static const char *status_text(status_t status) {
    switch (status) {
        case ST_OK:             return "OK";
        case ST_TRUNCATED:      return "TRUNCATED";
        case ST_BAD_MAGIC:      return "BAD_MAGIC";
        case ST_BAD_HEADER:     return "BAD_HEADER";
        case ST_BAD_DNS_HEADER:return "BAD_DNS_HEADER";
        case ST_BAD_CRC:        return "BAD_CRC";
        case ST_TRAILING_DATA:  return "TRAILING_DATA";
        case ST_BOMB_LIMIT:     return "BOMB_LIMIT";
        case ST_BAD_POINTER:    return "BAD_POINTER";
        case ST_BAD_NAME:       return "BAD_NAME";
        case ST_NAME_TOO_LONG:  return "NAME_TOO_LONG";
        case ST_BAD_RDATA:      return "BAD_RDATA";
        case ST_BAD_EDNS:       return "BAD_EDNS";
        case ST_IO_ERROR:       return "IO_ERROR";
    }
    return "IO_ERROR";
}

static int report_failure(status_t status) {
    printf("{\"ok\":false,\"error\":\"%s\"}\n", status_text(status));
    return 1;
}

static double now_sec(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static uint16_t rd_le16(const uint8_t *p) {
    return (uint16_t)(p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0] |
           ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static uint16_t rd_be16(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static uint32_t crc_table[256];

static void crc_init(void) {
    for (uint32_t i = 0; i < 256u; ++i) {
        uint32_t c = i;
        for (unsigned bit = 0; bit < 8u; ++bit) {
            if ((c & 1u) != 0u)
                c = (c >> 1) ^ 0xEDB88320u;
            else
                c >>= 1;
        }
        crc_table[i] = c;
    }
}

static uint32_t crc32_update(uint32_t crc, const uint8_t *p, size_t n) {
#if defined(__ARM_FEATURE_CRC32)
    while (n >= 8u) {
        uint64_t word;
        memcpy(&word, p, sizeof(word));
        crc = __crc32d(crc, word);
        p += 8;
        n -= 8;
    }
    if (n >= 4u) {
        uint32_t word;
        memcpy(&word, p, sizeof(word));
        crc = __crc32w(crc, word);
        p += 4;
        n -= 4;
    }
    while (n > 0u) {
        crc = __crc32b(crc, *p);
        ++p;
        --n;
    }
    return crc;
#else
    for (size_t i = 0; i < n; ++i)
        crc = crc_table[(crc ^ p[i]) & 0xffu] ^ (crc >> 8);
    return crc;
#endif
}

static uint32_t crc32_ieee(const uint8_t *p, size_t n) {
    return crc32_update(0xffffffffu, p, n) ^ 0xffffffffu;
}

static uint64_t fnv1a_update(uint64_t hash, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        hash ^= p[i];
        hash *= FNV_PRIME;
    }
    return hash;
}

/*
 * Decode one DNS name.
 *
 * start is the first byte of the name field. field_limit is the exclusive end
 * of the enclosing wire field (the message for QNAME/owner names, or the
 * RDATA end for embedded names). Compression targets may refer anywhere in
 * the complete DNS message, so mlen is used after following a pointer.
 *
 * On success *wire_end is the end of the name as it appears on the wire:
 * for a compressed name this is immediately after the first two-byte pointer,
 * not the end of the fully expanded suffix chain.
 */
static status_t parse_name(const uint8_t *msg, size_t mlen, size_t start,
                           size_t field_limit, size_t *wire_end,
                           int allow_compression) {
    size_t p = start;
    size_t bound = field_limit;
    size_t wire_field_end = start;
    size_t expanded_len = 0;
    size_t seen[256];
    unsigned seen_count = 0;
    unsigned pointer_hops = 0;
    int jumped = 0;

    if (field_limit > mlen || start > field_limit)
        return ST_TRUNCATED;

    for (;;) {
        if (p >= bound)
            return ST_TRUNCATED;

        if (seen_count >= sizeof(seen) / sizeof(seen[0]))
            return ST_BAD_POINTER;
        for (unsigned i = 0; i < seen_count; ++i) {
            if (seen[i] == p)
                return ST_BAD_POINTER;
        }
        seen[seen_count++] = p;

        uint8_t label_len = msg[p];

        if (label_len == 0u) {
            if (expanded_len + 1u > MAX_NAME_EXPANDED_LEN)
                return ST_NAME_TOO_LONG;
            if (!jumped)
                wire_field_end = p + 1;
            *wire_end = wire_field_end;
            return ST_OK;
        }

        if ((label_len & 0xC0u) == 0xC0u) {
            if (!allow_compression)
                return ST_BAD_RDATA;

            /* A pointer occupies two bytes in the current name field. */
            if (p + 1u >= bound)
                return ST_TRUNCATED;

            size_t target = ((size_t)(label_len & 0x3Fu) << 8) |
                            (size_t)msg[p + 1];

            if (target < DNS_HEADER_LEN || target >= p || target >= mlen)
                return ST_BAD_POINTER;
            if (pointer_hops >= MAX_POINTER_HOPS)
                return ST_BAD_POINTER;

            for (unsigned i = 0; i < seen_count; ++i) {
                if (seen[i] == target)
                    return ST_BAD_POINTER;
            }

            ++pointer_hops;
            if (!jumped) {
                wire_field_end = p + 2u;
                jumped = 1;
                bound = mlen;
            }
            p = target;
            continue;
        }

        if ((label_len & 0xC0u) != 0u)
            return ST_BAD_NAME;

        size_t label_bytes = label_len;
        if (p + 1u + label_bytes > bound)
            return ST_TRUNCATED;

        expanded_len += 1u + label_bytes;
        /* The mandatory root label adds one more byte. */
        if (expanded_len > MAX_NAME_EXPANDED_LEN - 1u)
            return ST_NAME_TOO_LONG;

        p += 1u + label_bytes;
    }
}

static status_t parse_rdata(const uint8_t *msg, size_t mlen,
                            size_t rdata_start, size_t rdlen,
                            size_t owner_start, size_t owner_end,
                            uint16_t type, uint16_t rclass,
                            unsigned section, int *opt_seen,
                            counts_t *counts) {
    size_t rdata_end = rdata_start + rdlen;

    switch (type) {
        case 1u: /* A */
            if (rdlen != 4u)
                return ST_BAD_RDATA;
            return ST_OK;

        case 28u: /* AAAA */
            if (rdlen != 16u)
                return ST_BAD_RDATA;
            return ST_OK;

        case 2u:  /* NS */
        case 5u:  /* CNAME */
        case 12u: /* PTR */ {
            size_t name_end = 0;
            status_t status = parse_name(msg, mlen, rdata_start, rdata_end,
                                         &name_end, 1);
            if (status != ST_OK)
                return status;
            if (name_end != rdata_end)
                return ST_BAD_RDATA;
            ++counts->names;
            return ST_OK;
        }

        case 15u: /* MX: preference + exchange */ {
            if (rdlen < 3u)
                return ST_BAD_RDATA;
            size_t name_end = 0;
            status_t status = parse_name(msg, mlen, rdata_start + 2u,
                                         rdata_end, &name_end, 1);
            if (status != ST_OK)
                return status;
            if (name_end != rdata_end)
                return ST_BAD_RDATA;
            ++counts->names;
            return ST_OK;
        }

        case 6u: /* SOA: MNAME + RNAME + 20 fixed bytes */ {
            size_t mname_end = 0;
            size_t rname_end = 0;
            status_t status = parse_name(msg, mlen, rdata_start, rdata_end,
                                         &mname_end, 1);
            if (status != ST_OK)
                return status;
            ++counts->names;

            status = parse_name(msg, mlen, mname_end, rdata_end,
                                &rname_end, 1);
            if (status != ST_OK)
                return status;
            ++counts->names;

            if (rname_end + 20u != rdata_end)
                return ST_BAD_RDATA;
            return ST_OK;
        }

        case 16u: /* TXT: concatenated length-prefixed character strings */ {
            if (rdlen < 1u)
                return ST_BAD_RDATA;
            size_t p = rdata_start;
            while (p < rdata_end) {
                size_t chunk_len = msg[p];
                ++p;
                if (chunk_len > rdata_end - p)
                    return ST_BAD_RDATA;
                p += chunk_len;
            }
            return ST_OK;
        }

        case 33u: /* SRV: priority/weight/port + uncompressed target */ {
            if (rdlen < 7u)
                return ST_BAD_RDATA;
            size_t target_end = 0;
            status_t status = parse_name(msg, mlen, rdata_start + 6u,
                                         rdata_end, &target_end, 0);
            if (status != ST_OK)
                return status;
            if (target_end != rdata_end)
                return ST_BAD_RDATA;
            ++counts->names;
            return ST_OK;
        }

        case 41u: /* EDNS0 OPT */ {
            if (section != 2u)
                return ST_BAD_EDNS;
            if (*opt_seen != 0)
                return ST_BAD_EDNS;
            if (rclass < 512u)
                return ST_BAD_EDNS;
            if (owner_end != owner_start + 1u)
                return ST_BAD_EDNS;

            *opt_seen = 1;
            size_t p = rdata_start;
            while (p < rdata_end) {
                if (rdata_end - p < 4u)
                    return ST_BAD_EDNS;
                uint16_t option_len = rd_be16(msg + p + 2u);
                p += 4u;
                if ((size_t)option_len > rdata_end - p)
                    return ST_BAD_EDNS;
                p += option_len;
            }
            return ST_OK;
        }

        default:
            /* Unknown and untyped RDATA is opaque and length bounded. */
            return ST_OK;
    }
}

static status_t parse_message(const uint8_t *msg, size_t mlen,
                              counts_t *counts) {
    if (mlen < DNS_HEADER_LEN || mlen > MAX_DNS_LEN)
        return ST_BAD_DNS_HEADER;

    uint16_t flags = rd_be16(msg + 2u);
    uint16_t qdcount = rd_be16(msg + 4u);
    uint16_t ancount = rd_be16(msg + 6u);
    uint16_t nscount = rd_be16(msg + 8u);
    uint16_t arcount = rd_be16(msg + 10u);

    if ((flags & 0x0040u) != 0u)
        return ST_BAD_DNS_HEADER;
    unsigned opcode = (unsigned)((flags >> 11) & 0x0Fu);
    if (opcode != 0u && opcode != 1u && opcode != 2u &&
        opcode != 4u && opcode != 5u) {
        return ST_BAD_DNS_HEADER;
    }

    size_t pos = DNS_HEADER_LEN;
    int opt_seen = 0;

    for (uint16_t q = 0; q < qdcount; ++q) {
        size_t name_end = 0;
        status_t status = parse_name(msg, mlen, pos, mlen, &name_end, 1);
        if (status != ST_OK)
            return status;
        ++counts->names;

        if (name_end + 4u > mlen)
            return ST_TRUNCATED;
        pos = name_end + 4u;
        ++counts->questions;
    }

    uint16_t section_counts[3] = {ancount, nscount, arcount};
    for (unsigned section = 0; section < 3u; ++section) {
        for (uint16_t rr = 0; rr < section_counts[section]; ++rr) {
            size_t owner_start = pos;
            size_t owner_end = 0;
            status_t status = parse_name(msg, mlen, owner_start, mlen,
                                         &owner_end, 1);
            if (status != ST_OK)
                return status;
            ++counts->names;

            if (owner_end + 10u > mlen)
                return ST_TRUNCATED;

            uint16_t type = rd_be16(msg + owner_end);
            uint16_t rclass = rd_be16(msg + owner_end + 2u);
            uint16_t rdlen = rd_be16(msg + owner_end + 8u);
            size_t rdata_start = owner_end + 10u;

            if (rdlen > mlen - rdata_start)
                return ST_TRUNCATED;
            size_t rdata_end = rdata_start + rdlen;

            status = parse_rdata(msg, mlen, rdata_start, rdlen,
                                 owner_start, owner_end, type, rclass,
                                 section, &opt_seen, counts);
            if (status != ST_OK)
                return status;

            pos = rdata_end;
            ++counts->records;
        }
    }

    if (pos != mlen)
        return ST_TRAILING_DATA;
    return ST_OK;
}

static status_t process_packet(const uint8_t *msg, size_t mlen,
                               uint32_t expected_crc, int verify_crc,
                               counts_t *counts, uint64_t *digest) {
    if (verify_crc) {
        uint32_t actual_crc = crc32_ieee(msg, mlen);
        if (actual_crc != expected_crc)
            return ST_BAD_CRC;
    }

    status_t status = parse_message(msg, mlen, counts);
    if (status != ST_OK)
        return status;

    *digest = fnv1a_update(*digest, msg, mlen);
    return ST_OK;
}

static int read_exact(FILE *fp, uint8_t *buffer, size_t length) {
    size_t total = 0;
    while (total < length) {
        size_t got = fread(buffer + total, 1u, length - total, fp);
        if (got == 0u) {
            if (ferror(fp))
                return -1;
            return 0;
        }
        total += got;
    }
    return 1;
}

static int decode_file(const char *path) {
    FILE *fp = fopen(path, "rb");
    if (fp == NULL)
        return report_failure(ST_IO_ERROR);

    uint8_t file_header[16];
    int header_read = read_exact(fp, file_header, sizeof(file_header));
    if (header_read < 0) {
        fclose(fp);
        return report_failure(ST_IO_ERROR);
    }
    if (header_read == 0) {
        fclose(fp);
        return report_failure(ST_TRUNCATED);
    }

    if (memcmp(file_header, "DNSW01\0\0", 8) != 0) {
        fclose(fp);
        return report_failure(ST_BAD_MAGIC);
    }

    uint32_t packet_count = rd_le32(file_header + 8);
    uint32_t flags = rd_le32(file_header + 12);
    if (packet_count == 0u || flags != 0u) {
        fclose(fp);
        return report_failure(ST_BAD_HEADER);
    }

    uint8_t frame_header[12];
    uint8_t dns_packet[MAX_DNS_LEN + 1u];
    counts_t counts = {0, 0, 0};
    uint64_t digest = FNV_OFFSET;
    uint64_t total_msg_bytes = 0;

    for (uint32_t packet = 0; packet < packet_count; ++packet) {
        int frame_read = read_exact(fp, frame_header, sizeof(frame_header));
        if (frame_read < 0) {
            fclose(fp);
            return report_failure(ST_IO_ERROR);
        }
        if (frame_read == 0) {
            fclose(fp);
            return report_failure(ST_TRUNCATED);
        }

        uint16_t reserved = rd_le16(frame_header);
        uint16_t msg_len = rd_le16(frame_header + 2u);
        uint32_t expected_crc = rd_le32(frame_header + 8u);

        if (reserved != 0u) {
            fclose(fp);
            return report_failure(ST_BAD_HEADER);
        }
        if (msg_len < DNS_HEADER_LEN) {
            fclose(fp);
            return report_failure(ST_BAD_DNS_HEADER);
        }
        if (total_msg_bytes + (uint64_t)msg_len > MAX_ARCHIVE_MSG_BYTES) {
            fclose(fp);
            return report_failure(ST_BOMB_LIMIT);
        }

        int message_read = read_exact(fp, dns_packet, msg_len);
        if (message_read < 0) {
            fclose(fp);
            return report_failure(ST_IO_ERROR);
        }
        if (message_read == 0) {
            fclose(fp);
            return report_failure(ST_TRUNCATED);
        }
        total_msg_bytes += (uint64_t)msg_len;

        status_t status = process_packet(dns_packet, msg_len, expected_crc,
                                        1, &counts, &digest);
        if (status != ST_OK) {
            fclose(fp);
            return report_failure(status);
        }
    }

    int trailing_byte = fgetc(fp);
    if (trailing_byte != EOF) {
        fclose(fp);
        return report_failure(ST_TRAILING_DATA);
    }
    if (ferror(fp)) {
        fclose(fp);
        return report_failure(ST_IO_ERROR);
    }
    if (fclose(fp) != 0)
        return report_failure(ST_IO_ERROR);

    printf("{\"ok\":true,\"packets\":%u,\"questions\":%llu,"
           "\"records\":%llu,\"names\":%llu,\"digest\":\"%016llx\"}\n",
           packet_count,
           (unsigned long long)counts.questions,
           (unsigned long long)counts.records,
           (unsigned long long)counts.names,
           (unsigned long long)digest);
    return 0;
}

static int run_bench(void) {
    /*
     * Exactly 64 bytes and repeated 524,288 times gives exactly 32 MiB.
     * The stream contains an uncompressed QNAME, a compression pointer in
     * the A answer owner, and one valid EDNS0 OPT additional record.
     */
    static const uint8_t bench_packet[64] = {
        0x12, 0x34, 0x81, 0x80, 0x00, 0x01, 0x00, 0x01,
        0x00, 0x00, 0x00, 0x01,
        0x03, 'w', 'w', 'w',
        0x07, 'e', 'x', 'a', 'm', 'p', 'l', 'e',
        0x03, 'c', 'o', 'm', 0x00,
        0x00, 0x01, 0x00, 0x01,
        0xC0, 0x0C,
        0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x3C,
        0x00, 0x04, 0x5D, 0xB8, 0xD8, 0x22,
        0x00,
        0x00, 0x29, 0x04, 0xD0, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x04,
        0x00, 0x0A, 0x00, 0x00
    };
    const size_t packet_len = sizeof(bench_packet);
    const size_t packet_count =
        (32u * 1024u * 1024u) / packet_len;
    const size_t raw_bytes = packet_count * packet_len;

    counts_t counts = {0, 0, 0};
    uint64_t digest = FNV_OFFSET;
    uint32_t frame_crc = crc32_ieee(bench_packet, packet_len);

    double start = now_sec();
    for (size_t i = 0; i < packet_count; ++i) {
        status_t status = process_packet(bench_packet, packet_len, frame_crc,
                                        1, &counts, &digest);
        if (status != ST_OK)
            return report_failure(status);
    }
    double elapsed = now_sec() - start;
    double mib_per_second =
        ((double)raw_bytes / (1024.0 * 1024.0)) /
        (elapsed > 1e-9 ? elapsed : 1e-9);

    printf("{\"ok\":true,\"packets\":%zu,\"questions\":%llu,"
           "\"records\":%llu,\"names\":%llu,\"raw_bytes\":%zu,"
           "\"digest\":\"%016llx\",\"seconds\":%.6f,"
           "\"mib_per_sec\":%.2f}\n",
           packet_count,
           (unsigned long long)counts.questions,
           (unsigned long long)counts.records,
           (unsigned long long)counts.names,
           raw_bytes,
           (unsigned long long)digest,
           elapsed, mib_per_second);
    return 0;
}

int main(int argc, char **argv) {
    crc_init();

    if (argc >= 2 && strcmp(argv[1], "bench") == 0)
        return run_bench();
    if (argc >= 3 && strcmp(argv[1], "decode") == 0)
        return decode_file(argv[2]);

    fputs("usage: dnswire decode <file>\n"
          "       dnswire bench\n", stderr);
    return 2;
}
