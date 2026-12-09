#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint64_t fnv_b(uint64_t h, uint8_t b) { return (h ^ b) * 1099511628211ULL; }

static void unescape_simple(const char *s, size_t n, char *out, size_t cap, size_t *olen) {
    size_t i = 0, o = 0;
    while (i < n && o + 2 < cap) {
        if (s[i] == '\\' && i + 1 < n) {
            i++;
            if (s[i] == 'n') out[o++] = '\n';
            else if (s[i] == 'r') out[o++] = '\r';
            else if (s[i] == 't') out[o++] = '\t';
            else out[o++] = s[i];
            i++;
        } else out[o++] = s[i++];
    }
    out[o] = '\0';
    *olen = o;
}

static int run_parse(const char *path, size_t cs, int silent, uint64_t *out_bytes) {
    (void)cs;
    FILE *fp = fopen(path, "rb");
    if (!fp) return 1;
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    char *buf = (char *)malloc((size_t)fsz + 1);
    if (!buf) { fclose(fp); return 1; }
    if (fread(buf, 1, (size_t)fsz, fp) != (size_t)fsz) { free(buf); fclose(fp); return 1; }
    buf[fsz] = '\0';
    fclose(fp);

    char *acc = (char *)malloc((size_t)fsz + 16);
    size_t alen = 0;
    uint64_t frames = 0;
    size_t i = 0;
    while (i < (size_t)fsz) {
        size_t ls = i;
        while (i < (size_t)fsz && buf[i] != '\n') i++;
        size_t le = i;
        if (i < (size_t)fsz && buf[i] == '\n') i++;
        if (le > ls && buf[ls] == '{') {
            const char *cp = strstr(buf + ls, "\"chunk\":\"");
            if (cp && (size_t)(cp - buf) < le) {
                frames++;
                cp += 9;
                const char *q = cp;
                while (q < buf + le) {
                    if (*q == '\\' && q + 1 < buf + le) { q += 2; continue; }
                    if (*q == '"') break;
                    q++;
                }
                size_t dl = 0;
                unescape_simple(cp, (size_t)(q - cp), acc + alen, (size_t)fsz + 16 - alen, &dl);
                alen += dl;
            }
        }
    }
    acc[alen] = '\0';

    uint64_t patches = 0, plain_b = 0, search_b = 0, repl_b = 0, errors = 0;
    uint64_t plain_d = 14695981039346656037ULL, patch_d = 14695981039346656037ULL;
    int st = 0;
    size_t p = 0;
    while (p < alen) {
        size_t ls = p;
        while (p < alen && acc[p] != '\n') p++;
        size_t le = p;
        int has_nl = (p < alen && acc[p] == '\n');
        if (has_nl) p++;
        size_t ll = le - ls;
        if (ll == 14 && memcmp(acc + ls, "<<<<<<< SEARCH", 14) == 0) { st = 1; continue; }
        if (ll == 7 && memcmp(acc + ls, "=======", 7) == 0) { st = 2; continue; }
        if (ll == 15 && memcmp(acc + ls, ">>>>>>> REPLACE", 15) == 0) { patches++; st = 0; continue; }
        size_t full = ll + (has_nl ? 1 : 0);
        if (st == 0) { plain_b += full; for (size_t k = 0; k < full; k++) plain_d = fnv_b(plain_d, (uint8_t)acc[ls + k]); }
        else if (st == 1) { search_b += full; for (size_t k = 0; k < full; k++) patch_d = fnv_b(patch_d, (uint8_t)acc[ls + k]); }
        else { repl_b += full; for (size_t k = 0; k < full; k++) patch_d = fnv_b(patch_d, (uint8_t)acc[ls + k]); }
    }
    free(acc); free(buf);
    if (out_bytes) *out_bytes = (uint64_t)fsz;
    if (!silent) {
        printf("{\"ok\":true,\"frames\":%llu,\"patches\":%llu,\"plain_bytes\":%llu,\"search_bytes\":%llu,\"replace_bytes\":%llu,\"errors\":%llu,\"plain_digest\":\"%016llx\",\"patch_digest\":\"%016llx\"}\n",
               (unsigned long long)frames, (unsigned long long)patches, (unsigned long long)plain_b,
               (unsigned long long)search_b, (unsigned long long)repl_b, (unsigned long long)errors,
               (unsigned long long)plain_d, (unsigned long long)patch_d);
    }
    return 0;
}

static int run_bench(void) {
    const char *path = "bench_tmp.rpc";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    const char *rec = "{\"ch\":0,\"chunk\":\"normal line of source code\\n<<<<<<< SEARCH\\nint old_val = 100;\\n=======\\nint new_val = 200;\\n>>>>>>> REPLACE\\ntrailing comment line\\n\"}\n";
    size_t rlen = strlen(rec);
    size_t reps = (34u * 1024u * 1024u) / rlen + 1u;
    for (size_t i = 0; i < reps; i++) fwrite(rec, 1, rlen, fp);
    fclose(fp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total = 0;
    int rc = run_parse(path, 4096, 1, &total);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    remove(path);
    if (rc != 0) return 1;
    double sec = (t1.tv_sec - t0.tv_sec) + (t1.tv_nsec - t0.tv_nsec) / 1e9;
    if (sec < 1e-6) sec = 1e-6;
    double mb_s = ((double)total / 1048576.0) / sec;
    printf("{\"ok\":true,\"total_bytes\":%llu,\"seconds\":%.4f,\"mb_s\":%.2f}\n",
           (unsigned long long)total, sec, mb_s);
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 3 && strcmp(argv[1], "parse") == 0) {
        size_t cs = argc >= 4 ? (size_t)strtoul(argv[3], NULL, 10) : 4096u;
        return run_parse(argv[2], cs, 0, NULL);
    }
    if (argc == 2 && strcmp(argv[1], "bench") == 0) return run_bench();
    fprintf(stderr, "usage: ndjsonrpc <parse file [chunk_size]|bench>\n");
    return 2;
}
