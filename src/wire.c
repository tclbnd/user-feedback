#include "grpcwire.h"

void stream_start(Stream *s) {
    *s = (Stream){.value_hash = HASH_START};
}

static void scalar(Stream *s, uint64_t value) {
    s->value_hash = hash_word(s->value_hash, value);
    ++s->values;
}

static Error key(Stream *s, uint64_t value) {
    uint64_t field = value >> 3;
    unsigned wire = value & 7;
    static const unsigned expected[] = {8, 0, 2, 0, 1, 5, 2, 0, 2};

    if (field > 536870911)
        return ERR_FIELD;
    if (wire != 0 && wire != 1 && wire != 2 && wire != 5)
        return OK;
    if (field && field < sizeof expected / sizeof *expected && wire != expected[field] &&
        !(field == 7 && wire == 2))
        return ERR_WIRE;

    s->field = (uint32_t)field;
    if (wire == 0) {
        s->state = VAR;
    } else if (wire == 2) {
        s->state = SIZE;
    } else {
        unsigned width = wire == 1 ? 8 : 4;
        if (width > s->ends[s->depth] - s->offset)
            return ERR_LENGTH;
        s->state = WORD;
        s->word_used = 0;
        s->data_end = s->offset + width;
    }
    return OK;
}

static Error size_field(Stream *s, uint64_t length) {
    if (length > s->ends[s->depth] - s->offset)
        return ERR_LENGTH;

    s->data_end = s->offset + (uint32_t)length;
    switch (s->field) {
    case 2: s->state = length ? TEXT : KEY; break;
    case 7: s->state = length ? PACKED : KEY; break;
    case 8:
        if (s->depth == MAX_DEPTH)
            return ERR_DEPTH;
        s->ends[++s->depth] = s->data_end;
        s->state = KEY;
        break;
    default: s->state = length ? BYTES : KEY; break;
    }
    return OK;
}

static Error varint(Stream *s, unsigned byte) {
    if (s->var_used < 10)
        s->value |= (uint64_t)(byte & 127) << (7 * s->var_used++);
    if (byte & 128)
        return OK;

    uint64_t value = s->value;
    s->value = 0;
    s->var_used = 0;
    switch (s->state) {
    case KEY:
        return key(s, value);
    case SIZE:
        return size_field(s, value);
    case PACKED:
        scalar(s, value);
        if (s->offset == s->data_end)
            s->state = KEY;
        break;
    default:
        if (s->field == 3)
            value = (value >> 1) ^ (UINT64_C(0) - (value & 1));
        scalar(s, value);
        s->state = KEY;
        break;
    }
    return OK;
}

static Error settle(Stream *s) {
    while (s->offset == s->ends[s->depth]) {
        if (s->state != KEY || s->var_used)
            return s->state == SIZE ? ERR_LENGTH : ERR_VARINT;
        if (!s->depth) {
            s->in_message = false;
            ++s->messages;
            break;
        }
        --s->depth;
    }
    return OK;
}

Error stream_input(Stream *s, const unsigned char *data, size_t size) {
    while (size) {
        if (!s->in_message) {
            s->message_size = (s->message_size << 8) | *data++;
            --size;
            if (++s->size_used != 4)
                continue;
            if (s->message_size > 1024)
                return ERR_MSG_LIMIT;
            s->in_message = true;
            s->size_used = 0;
            s->offset = 0;
            s->ends[0] = s->message_size;
            s->message_size = 0;
            s->state = KEY;
        } else if (s->state == TEXT || s->state == BYTES) {
            size_t take = s->data_end - s->offset;
            if (take > size)
                take = size;
            if (s->state == TEXT) {
                Error error = text_input(s->text, data, take);
                if (error != OK)
                    return error;
            }
            s->offset += (uint32_t)take;
            data += take;
            size -= take;
            if (s->offset == s->data_end) {
                if (s->state == TEXT)
                    text_fragment(s->text);
                s->state = KEY;
            }
        } else {
            unsigned byte = *data++;
            --size;
            ++s->offset;
            if (s->state == WORD) {
                s->value |= (uint64_t)byte << (8 * s->word_used++);
                if (s->offset == s->data_end) {
                    scalar(s, s->value);
                    s->value = 0;
                    s->state = KEY;
                }
            } else {
                Error error = varint(s, byte);
                if (error != OK)
                    return error;
                if (s->state == PACKED && s->offset == s->data_end)
                    return ERR_VARINT;
            }
        }
        Error error = settle(s);
        if (error != OK)
            return error;
    }
    return OK;
}

Error stream_end(Stream *s) {
    if (s->in_message || s->size_used)
        return ERR_TRUNCATED_MESSAGE;
    return text_end(s->text);
}
