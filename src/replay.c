#define _POSIX_C_SOURCE 200809L
#include "mpstream.h"

#include <inttypes.h>
#include <string.h>
#include <time.h>

enum { RECORD = 8192, BLOCK = 2 * RECORD, TOTAL = 32 * 1024 * 1024 };

typedef struct {
    unsigned char block[BLOCK];
    size_t sent;
} Replay;

static size_t copy_replay(void *context, unsigned char *out, size_t capacity)
{
    Replay *replay = context;
    size_t left = TOTAL - replay->sent;
    size_t count = left < capacity ? left : capacity;
    for (size_t copied = 0; copied < count;) {
        size_t offset = replay->sent % BLOCK;
        size_t room = BLOCK - offset;
        size_t take = count - copied < room ? count - copied : room;
        memcpy(out + copied, replay->block + offset, take);
        copied += take;
        replay->sent += take;
    }
    return count;
}

static size_t add(unsigned char *record, size_t size, const char *value)
{
    size_t length = strlen(value);
    memcpy(record + size, value, length);
    return size + length;
}

static void make_record(unsigned char *record, uint16_t id)
{
    enum { PAYLOAD = RECORD - 10, ENCODED = 980, ATTACHMENTS = 7 };
    const char alphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    const char end[] = "\r\n--parent--\r\n";
    memcpy(record, "MP\1\0", 4);
    record[4] = (unsigned char)(id >> 8);
    record[5] = (unsigned char)id;
    record[6] = record[7] = 0;
    record[8] = (unsigned char)(PAYLOAD >> 8);
    record[9] = (unsigned char)PAYLOAD;
    size_t size = add(record, 10,
        "Boundary: parent\r\n\r\n--parent\r\n"
        "Content-Type: multipart/related; boundary=parent-child\r\n\r\n"
        "--parent-child\r\nContent-Type: text/plain\r\n\r\n"
        "中文🚀<tool_call>{\"action\": \"summarize\", \"n\": 8}</tool_call>好了");
    uint32_t state = id;
    for (unsigned i = 0; i < ATTACHMENTS; ++i) {
        size = add(record, size,
            "\r\n--parent-child\r\nContent-Type: application/octet-stream\r\n"
            "Content-Transfer-Encoding: base64\r\n\r\n");
        for (size_t j = 0; j < ENCODED; ++j) {
            state = state * UINT32_C(1664525) + UINT32_C(1013904223);
            record[size++] = (unsigned char)alphabet[state >> 26];
        }
    }
    size = add(record, size,
        "\r\n--parent-child--\r\n--parent\r\nContent-Type: text/plain\r\n\r\n");
    size_t stop = RECORD - (sizeof end - 1);
    memset(record + size, 'q', stop - size);
    memcpy(record + stop, end, sizeof end - 1);
}

int replay(void)
{
    FILE *sink = fopen("/dev/null", "wb");
    if (!sink) {
        perror("/dev/null");
        return 2;
    }
    unsigned char sink_buffer[32768];
    setvbuf(sink, (char *)sink_buffer, _IOFBF, sizeof sink_buffer);
    Output output = { .file = sink };
    Replay sample = {0};
    struct timespec start, end;
    if (clock_gettime(CLOCK_MONOTONIC, &start)) {
        fclose(sink);
        return 2;
    }
    make_record(sample.block, 17);
    make_record(sample.block + RECORD, 65535);
    int status = parse_input(copy_replay, &sample, 65536, &output);
    int close_status = fclose(sink);
    if (clock_gettime(CLOCK_MONOTONIC, &end) || close_status || status == 2) return 2;
    double seconds = (end.tv_sec - start.tv_sec) +
                     (end.tv_nsec - start.tv_nsec) / 1000000000.0;
    printf("{\"bytes\":%zu,\"events\":%" PRIu64 ",\"seconds\":%.9f,\"mb_s\":%.3f}\n",
           sample.sent, output.count, seconds, sample.sent / (1024.0 * 1024.0 * seconds));
    return status;
}
