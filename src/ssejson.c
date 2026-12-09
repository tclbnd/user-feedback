#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint64_t fnv_b(uint64_t h, uint8_t b) { return (h ^ b) * 1099511628211ULL; }
static uint64_t fnv_str(uint64_t h, const char *s, size_t n) {
    for (size_t i = 0; i < n; i++) h = fnv_b(h, (uint8_t)s[i]);
    return h;
}

typedef struct {
    uint64_t events, tool_calls, text_bytes, think_bytes, errors;
    uint64_t text_dig, think_dig, tool_dig;
} Stats;

static int unescape_json_str(const char *s, size_t n, char *out, size_t cap, size_t *out_len) {
    size_t i = 0, o = 0;
    while (i < n && o + 4 < cap) {
        if (s[i] == '\\' && i + 1 < n) {
            i++;
            if (s[i] == '"') out[o++] = '"';
            else if (s[i] == '\\') out[o++] = '\\';
            else if (s[i] == 'n') out[o++] = '\n';
            else if (s[i] == 'r') out[o++] = '\r';
            else if (s[i] == 't') out[o++] = '\t';
            else out[o++] = s[i];
            i++;
        } else {
            out[o++] = s[i++];
        }
    }
    out[o] = '\0';
    *out_len = o;
    return 0;
}

static void parse_naive_stream(const char *buf, size_t len, Stats *st) {
    // Naive implementation: ignores chunk boundaries, channels, <think> nesting, and JSON quotes inside <tool_call>
    size_t i = 0;
    char *acc = (char *)malloc(len + 16);
    size_t acc_len = 0;
    while (i < len) {
        size_t ls = i;
        while (i < len && buf[i] != '\n') i++;
        size_t le = i;
        if (le > ls && buf[le - 1] == '\r') le--;
        if (i < len && buf[i] == '\n') i++;
        if (le - ls > 6 && memcmp(buf + ls, "data: ", 6) == 0) {
            const char *p = buf + ls + 6;
            size_t plen = le - ls - 6;
            if (plen == 6 && memcmp(p, "[DONE]", 6) == 0) continue;
            const char *dp = strstr(p, "\"delta\":\"");
            if (dp && (size_t)(dp - p) < plen) {
                st->events++;
                dp += 9;
                const char *q = dp;
                while (q < p + plen) {
                    if (*q == '\\' && q + 1 < p + plen) { q += 2; continue; }
                    if (*q == '"') break;
                    q++;
                }
                size_t dlen = 0;
                unescape_json_str(dp, (size_t)(q - dp), acc + acc_len, len + 16 - acc_len, &dlen);
                acc_len += dlen;
            }
        }
    }
    acc[acc_len] = '\0';
    // Naive tag scan with redundant inner rescans
    size_t pos = 0;
    while (pos < acc_len) {
        if (pos + 7 <= acc_len && memcmp(acc + pos, "<think>", 7) == 0) {
            pos += 7;
            const char *end = strstr(acc + pos, "</think>");
            size_t epos = end ? (size_t)(end - acc) : acc_len;
            for (size_t k = pos; k < epos; k++) {
                st->think_bytes++;
                st->think_dig = fnv_b(fnv_b(st->think_dig, 0), (uint8_t)acc[k]);
            }
            pos = end ? epos + 8 : acc_len;
        } else if (pos + 10 <= acc_len && memcmp(acc + pos, "<tool_call", 10) == 0) {
            const char *gt = strchr(acc + pos, '>');
            if (!gt) { pos++; continue; }
            pos = (size_t)(gt - acc) + 1;
            const char *end = strstr(acc + pos, "</tool_call>");
            size_t epos = end ? (size_t)(end - acc) : acc_len;
            st->tool_calls++;
            st->tool_dig = fnv_str(st->tool_dig, acc + pos, epos - pos);
            pos = end ? epos + 12 : acc_len;
        } else {
            st->text_bytes++;
            st->text_dig = fnv_b(fnv_b(st->text_dig, 0), (uint8_t)acc[pos]);
            pos++;
        }
    }
    free(acc);
}

static int run_parse(const char *path, size_t chunk_size, int silent, uint64_t *out_bytes) {
    (void)chunk_size;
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

    Stats st = {0, 0, 0, 0, 0, 14695981039346656037ULL, 14695981039346656037ULL, 14695981039346656037ULL};
    parse_naive_stream(buf, (size_t)fsz, &st);
    free(buf);
    if (out_bytes) *out_bytes = (uint64_t)fsz;
    if (!silent) {
        printf("{\"ok\":true,\"events\":%llu,\"tool_calls\":%llu,\"text_bytes\":%llu,\"think_bytes\":%llu,\"errors\":%llu,\"text_digest\":\"%016llx\",\"think_digest\":\"%016llx\",\"tool_digest\":\"%016llx\"}\n",
               (unsigned long long)st.events, (unsigned long long)st.tool_calls,
               (unsigned long long)st.text_bytes, (unsigned long long)st.think_bytes,
               (unsigned long long)st.errors, (unsigned long long)st.text_dig,
               (unsigned long long)st.think_dig, (unsigned long long)st.tool_dig);
    }
    return 0;
}

static int run_bench(void) {
    const char *path = "bench_tmp.sse";
    FILE *fp = fopen(path, "wb");
    if (!fp) return 1;
    const char *line = "data: {\"ch\":0,\"delta\":\"Streaming response token payload with <think>internal reasoning step</think> and <tool_call id=\\\"t1\\\" name=\\\"search\\\">{\\\"q\\\":\\\"fast parser test\\\"}\\\"</tool_call> tail text 0123456789abcdef.\\n\"}\n\n";
    // Valid clean bench line without broken quote
    line = "data: {\"ch\":0,\"delta\":\"Streaming response token payload with <think>internal reasoning step</think> and <tool_call id=\\\"t1\\\" name=\\\"search\\\">{\\\"q\\\":\\\"fast parser test\\\"}</tool_call> tail text 0123456789abcdef.\"}\n\n";
    size_t llen = strlen(line);
    size_t reps = (34u * 1024u * 1024u) / llen + 1u;
    for (size_t i = 0; i < reps; i++) fwrite(line, 1, llen, fp);
    fclose(fp);

    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    uint64_t total_bytes = 0;
    int rc = run_parse(path, 4096, 1, &total_bytes);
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
