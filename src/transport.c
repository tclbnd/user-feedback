#define _POSIX_C_SOURCE 200809L
#include "mpstream.h"
#include "multipart.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum {
    HEADER_SIZE = 10,
    ID_COUNT = 65536,
    FIN = 1
};

typedef struct {
    ReadBytes reader;
    void *context;
    Output *out;
    unsigned char *buffer;
    size_t capacity, size, pos;
    Multipart *parser[ID_COUNT];  /* lazy per-stream message parser */
    unsigned char rejected[ID_COUNT];
    bool io_failed;
    bool magic_fault;
    const char *frame_error;      /* truncated frame pending EOF reporting */
    uint16_t frame_id;
    bool frame_id_known;
} Wire;

static bool refill(Wire *wire)
{
    size_t count = wire->reader(wire->context, wire->buffer, wire->capacity);
    if (count == 0) return false;
    wire->pos = 0;
    wire->size = count;
    return true;
}

static void feed_body(Wire *wire, uint16_t id, const unsigned char *data, size_t size)
{
    if (wire->rejected[id] || !size) return;
    if (!wire->parser[id]) {
        wire->parser[id] = multipart_open();
        if (!wire->parser[id]) {
            wire->io_failed = true;
            return;
        }
    }
    const char *error = multipart_feed(wire->parser[id], wire->out, id, data, size);
    if (error) {
        report_error(wire->out, id, error);
        wire->rejected[id] = 1;
    }
}

static void packet_end(Wire *wire, uint16_t id, bool fin)
{
    if (wire->rejected[id]) {
        if (fin) {
            /* Rejection scope ends at this FIN; the ID may be reused. */
            multipart_drop(wire->parser[id]);
            wire->parser[id] = NULL;
            wire->rejected[id] = 0;
        }
        return;
    }
    if (!fin) return;
    if (!wire->parser[id]) {
        /* A FIN carrying no content cannot be a complete message. */
        wire->parser[id] = multipart_open();
        if (!wire->parser[id]) {
            wire->io_failed = true;
            return;
        }
    }
    const char *error = multipart_finish(wire->parser[id]);
    if (error)
        report_error(wire->out, id, error);
    else
        report_fin(wire->out, id);
    multipart_drop(wire->parser[id]);
    wire->parser[id] = NULL;
}

static int eof_reports(Wire *wire)
{
    if (wire->magic_fault)
        report_error(wire->out, 0, "ERR_MAGIC");
    if (wire->frame_error)
        report_error(wire->out, wire->frame_id_known ? wire->frame_id : 0,
                     wire->frame_error);
    /* Unfinished IDs report in ascending order at physical EOF. */
    for (unsigned i = 0; i < ID_COUNT; ++i) {
        if (!wire->parser[i]) continue;
        bool truncated_here = wire->frame_error && wire->frame_id_known &&
                              wire->frame_id == (uint16_t)i;
        if (!wire->rejected[i] && !truncated_here)
            report_error(wire->out, (uint16_t)i, "ERR_MISSING_FIN");
        multipart_drop(wire->parser[i]);
        wire->parser[i] = NULL;
    }
    if (wire->io_failed) return 2;
    return wire->out->rejected ? 1 : 0;
}

/*
 * The whole frame parser shares one cursor over the read buffer. take_bytes
 * returns a contiguous span of up to want bytes and advances the cursor,
 * refilling only when the buffer is exhausted. Header and payload reads use
 * the same primitive, so a header that ends mid-buffer leaves the following
 * payload bytes correctly positioned.
 */
static size_t take_bytes(Wire *wire, unsigned char const **span, size_t want)
{
    if (wire->pos >= wire->size && !refill(wire)) return 0;
    size_t avail = wire->size - wire->pos;
    size_t take = avail < want ? avail : want;
    *span = wire->buffer + wire->pos;
    wire->pos += take;
    return take;
}

/* Copies exactly want bytes across read boundaries; EOF yields fewer. */
static size_t read_exact(Wire *wire, unsigned char *dest, size_t want)
{
    size_t got = 0;
    while (got < want) {
        const unsigned char *span = NULL;
        size_t take = take_bytes(wire, &span, want - got);
        if (!take) break;
        memcpy(dest + got, span, take);
        got += take;
    }
    return got;
}

int parse_input(ReadBytes reader, void *context, size_t capacity, Output *out)
{
    if (!capacity) capacity = 1;
    unsigned char *buffer = malloc(capacity);
    Wire *wire = calloc(1, sizeof *wire);
    if (!buffer || !wire) {
        free(buffer);
        free(wire);
        return 2;
    }
    wire->reader = reader;
    wire->context = context;
    wire->out = out;
    wire->buffer = buffer;
    wire->capacity = capacity;

    int status = 0;
    unsigned char head[HEADER_SIZE];
    for (;;) {
        size_t used = read_exact(wire, head, HEADER_SIZE);
        if (used == 0) {
            status = eof_reports(wire);
            break;
        }
        if (used < HEADER_SIZE) {
            wire->frame_error = "ERR_TRUNCATED_FRAME";
            if (used >= 6) {
                wire->frame_id = packet_id(head);
                wire->frame_id_known = true;
            } else {
                wire->frame_id_known = false;
            }
            status = eof_reports(wire);
            break;
        }
        if (head[0] != 'M' || head[1] != 'P') {
            wire->magic_fault = true;
            status = eof_reports(wire);
            break;
        }

        uint16_t id = packet_id(head);
        uint32_t length = packet_size(head);
        const char *meta_error = NULL;
        if (head[3] != 0) meta_error = "ERR_RESERVED";      /* reserved first */
        else if (head[2] & ~FIN) meta_error = "ERR_FLAGS";
        if (meta_error) {
            report_error(out, id, meta_error);
            wire->rejected[id] = 1;
        }

        /* Stream the declared payload through the shared cursor. */
        uint32_t remaining = length;
        while (remaining) {
            const unsigned char *span = NULL;
            size_t take = take_bytes(wire, &span, remaining);
            if (!take) {
                wire->frame_error = "ERR_TRUNCATED_FRAME";
                wire->frame_id = id;
                wire->frame_id_known = true;
                break;
            }
            feed_body(wire, id, span, take);
            if (wire->io_failed) break;
            remaining -= (uint32_t)take;
        }
        if (wire->frame_error || wire->io_failed) {
            status = eof_reports(wire);
            break;
        }
        packet_end(wire, id, (head[2] & FIN) != 0);
        if (wire->io_failed) {
            status = 2;
            break;
        }
    }

    free(buffer);
    free(wire);
    return status;
}
