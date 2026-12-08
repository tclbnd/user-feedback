#define _POSIX_C_SOURCE 200809L
#include "mpstream.h"
#include "multipart.h"

#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

enum { HEADER_SIZE = 10, ID_COUNT = 65536, FIN = 1 };

typedef struct ReadBlock {
    struct ReadBlock *next;
    size_t size;
    unsigned char bytes[];
} ReadBlock;

typedef struct Packet {
    struct Packet *next;
    unsigned char head[HEADER_SIZE];
    char *body;
    size_t size;
} Packet;

static void drop_blocks(ReadBlock *block)
{
    while (block) {
        ReadBlock *next = block->next;
        free(block);
        block = next;
    }
}

static void drop_packets(Packet *packet)
{
    while (packet) {
        Packet *next = packet->next;
        free(packet->body);
        free(packet);
        packet = next;
    }
}

static bool capture(ReadBytes reader, void *context, size_t capacity,
                    ReadBlock **blocks, size_t *length)
{
    unsigned char *buffer = malloc(capacity);
    if (!buffer) return false;
    ReadBlock **tail = blocks;
    size_t count;
    while ((count = reader(context, buffer, capacity))) {
        if (count > SIZE_MAX - *length || count > SIZE_MAX - sizeof(ReadBlock)) {
            free(buffer);
            return false;
        }
        ReadBlock *block = malloc(sizeof *block + count);
        if (!block) {
            free(buffer);
            return false;
        }
        block->next = NULL;
        block->size = count;
        memcpy(block->bytes, buffer, count);
        *length += count;
        *tail = block;
        tail = &block->next;
    }
    free(buffer);
    return true;
}

static bool collect_body(FILE *wire, Packet *packet, uint32_t length)
{
    if (!length) return true;
    FILE *body = open_memstream(&packet->body, &packet->size);
    if (!body) return false;
    bool ok = true;
    for (uint32_t i = 0; i < length; ++i) {
        int byte = fgetc(wire);
        if (byte == EOF || fputc(byte, body) == EOF) {
            ok = false;
            break;
        }
    }
    if (fclose(body) == EOF) ok = false;
    return ok;
}

static bool queue_packets(ReadBlock *blocks, unsigned char *bytes, size_t length,
                          Packet **packets, const char **fault, uint16_t *fault_id)
{
    if (!length) return true;
    FILE *wire = fmemopen(bytes, length, "rb");
    if (!wire) return false;
    Packet **tail = packets;
    size_t offset = 0, limit = blocks->size;
    bool ok = true;
    while (offset < length) {
        while (limit <= offset) {
            blocks = blocks->next;
            limit += blocks->size;
        }
        unsigned char head[HEADER_SIZE];
        size_t available = limit - offset;
        size_t take = available < HEADER_SIZE ? available : HEADER_SIZE;
        if (fread(head, 1, take, wire) != take) {
            ok = false;
            break;
        }
        if (take < HEADER_SIZE) {
            *fault = "ERR_TRUNCATED_FRAME";
            if (take >= 6) *fault_id = packet_id(head);
            break;
        }
        if (head[0] != 'M' || head[1] != 'P') {
            *fault = "ERR_MAGIC";
            break;
        }
        offset += HEADER_SIZE;
        uint32_t size = packet_size(head);
        if (size > length - offset) {
            *fault = "ERR_TRUNCATED_FRAME";
            *fault_id = packet_id(head);
            break;
        }
        Packet *packet = calloc(1, sizeof *packet);
        if (!packet) {
            ok = false;
            break;
        }
        memcpy(packet->head, head, HEADER_SIZE);
        *tail = packet;
        tail = &packet->next;
        if (!collect_body(wire, packet, size)) {
            ok = false;
            break;
        }
        offset += size;
    }
    fclose(wire);
    return ok;
}

static int dispatch(Packet *packets, Output *out)
{
    bool *rejected = calloc(ID_COUNT, sizeof *rejected);
    Multipart *message = NULL;
    uint16_t last = 0;
    if (!rejected) return 2;
    for (Packet *p = packets; p; p = p->next) {
        uint16_t id = packet_id(p->head);
        last = id;
        const char *error = NULL;
        if (!rejected[id]) {
            if (p->head[2] & ~FIN) error = "ERR_FLAGS";
            if (!error && !message) {
                message = multipart_open();
                if (!message) {
                    free(rejected);
                    return 2;
                }
            }
            if (!error && p->size)
                error = multipart_feed(message, out, id, (const unsigned char *)p->body, p->size);
            if (!error && (p->head[2] & FIN)) {
                error = multipart_finish(message);
                if (!error) report_fin(out, id);
            }
        }
        if (error) {
            report_error(out, id, error);
            rejected[id] = true;
        }
        if (error || (p->head[2] & FIN)) {
            multipart_drop(message);
            message = NULL;
        }
        if (p->head[2] & FIN) rejected[id] = false;
    }
    if (message) {
        const char *error = multipart_finish(message);
        report_error(out, last, error ? error : "ERR_MISSING_FIN");
        multipart_drop(message);
    }
    free(rejected);
    return out->rejected;
}

int parse_input(ReadBytes reader, void *context, size_t capacity, Output *out)
{
    ReadBlock *blocks = NULL;
    Packet *packets = NULL;
    unsigned char *bytes = NULL;
    size_t length = 0;
    int status = 2;
    if (capture(reader, context, capacity, &blocks, &length)) {
        bytes = malloc(length ? length : 1);
        if (bytes) {
            size_t offset = 0;
            for (ReadBlock *b = blocks; b; b = b->next) {
                memcpy(bytes + offset, b->bytes, b->size);
                offset += b->size;
            }
            const char *fault = NULL;
            uint16_t fault_id = 0;
            if (queue_packets(blocks, bytes, length, &packets, &fault, &fault_id)) {
                status = dispatch(packets, out);
                if (status != 2 && fault) {
                    report_error(out, fault_id, fault);
                    status = 1;
                }
            }
        }
    }
    drop_packets(packets);
    free(bytes);
    drop_blocks(blocks);
    return status;
}
