#include "grpcwire.h"

#include <string.h>

enum { PLAIN, OPENING, CLOSING, REF, REF_END };

static const char open_tag[] = "<cite ref=\"";
static const char close_tag[] = "</cite>";

void text_start(Text *t) {
    *t = (Text){.hash = HASH_START, .cite_hash = HASH_START};
}

static unsigned newline(unsigned byte, bool *after_cr) {
    if (byte == '\n' && *after_cr) {
        *after_cr = false;
        return 256;
    }
    *after_cr = byte == '\r';
    return *after_cr ? '\n' : byte;
}

static void content(Text *t, unsigned byte) {
    unsigned normalized = newline(byte, &t->after_cr);
    if (normalized < 256) {
        t->hash = hash_byte(t->hash, normalized);
        ++t->bytes;
    }
    if (t->in_cite) {
        normalized = newline(byte, &t->body_after_cr);
        if (normalized < 256)
            t->body_hash = hash_byte(t->body_hash, normalized);
    }
}

static void literal_tag(Text *t, const char *pattern) {
    for (unsigned i = 0; i < t->matched; ++i)
        content(t, (unsigned char)pattern[i]);
    t->tag = PLAIN;
}

static Error markup(Text *t, unsigned byte, bool c1) {
    if (t->tag == REF) {
        if (byte == '"') {
            if (!t->has_ref)
                return ERR_CITE;
            t->tag = REF_END;
        } else {
            if (byte < 32 || byte == 127 || c1)
                return ERR_CITE;
            t->has_ref = true;
            t->ref_hash = hash_byte(t->ref_hash, byte);
        }
        return OK;
    }
    if (t->tag == REF_END) {
        if (byte != '>')
            return ERR_CITE;
        t->tag = PLAIN;
        t->in_cite = true;
        t->body_after_cr = false;
        t->body_hash = HASH_START;
        return OK;
    }
    if (t->tag != PLAIN) {
        if (t->matched == 1 && byte == '/')
            t->tag = CLOSING;

        bool opening = t->tag == OPENING;
        const char *pattern = opening ? open_tag : close_tag;
        if (byte == (unsigned char)pattern[t->matched]) {
            ++t->matched;
            if (!pattern[t->matched]) {
                if (opening) {
                    if (t->in_cite)
                        return ERR_CITE;
                    t->tag = REF;
                    t->has_ref = false;
                    t->ref_hash = HASH_START;
                } else {
                    if (!t->in_cite)
                        return ERR_CITE;
                    t->tag = PLAIN;
                    t->in_cite = false;
                    t->body_after_cr = false;
                    t->cite_hash = hash_word(hash_word(t->cite_hash, t->ref_hash),
                                             t->body_hash);
                    ++t->cites;
                }
            }
            return OK;
        }
        if (t->matched >= (opening ? 5U : 6U))
            return ERR_CITE;
        literal_tag(t, pattern);
    }
    if (byte == '<') {
        t->tag = OPENING;
        t->matched = 1;
    } else {
        content(t, byte);
    }
    return OK;
}

static bool utf8(Text *t, unsigned byte) {
    if (t->utf_left) {
        if (byte < t->utf_low || byte > t->utf_high)
            return false;
        --t->utf_left;
        t->utf_low = 0x80;
        t->utf_high = 0xbf;
        t->utf_c2 = false;
        return true;
    }
    if (byte < 0x80)
        return true;
    t->utf_c2 = byte == 0xc2;
    t->utf_low = 0x80;
    t->utf_high = 0xbf;
    if (byte >= 0xc2 && byte <= 0xdf) {
        t->utf_left = 1;
    } else if (byte >= 0xe0 && byte <= 0xef) {
        t->utf_left = 2;
        if (byte == 0xe0)
            t->utf_low = 0xa0;
        if (byte == 0xed)
            t->utf_high = 0x9f;
    } else if (byte >= 0xf0 && byte <= 0xf4) {
        t->utf_left = 3;
        if (byte == 0xf0)
            t->utf_low = 0x90;
        if (byte == 0xf4)
            t->utf_high = 0x8f;
    } else {
        return false;
    }
    return true;
}

static void replacement(Text *t) {
    content(t, 0xef);
    content(t, 0xbf);
    content(t, 0xbd);
}

void text_fragment(Text *t) {
    if (t->utf_used || t->tag != PLAIN) {
        replacement(t);
        t->utf_used = 0;
        t->utf_left = 0;
        t->utf_c2 = false;
        t->tag = PLAIN;
    }
}

Error text_input(Text *t, const unsigned char *data, size_t size) {
    for (size_t i = 0; i < size; ++i) {
        unsigned byte = data[i];
        if (!t->utf_left && byte < 128) {
            Error error = markup(t, byte, false);
            if (error != OK)
                return error;
            continue;
        }
        bool c1 = t->utf_c2 && byte >= 0x80 && byte <= 0x9f;
        if (!utf8(t, byte)) {
            bool pending = t->utf_left != 0;
            text_fragment(t);
            if (!pending)
                replacement(t);
            else if (byte < 0x80) {
                Error error = markup(t, byte, false);
                if (error != OK)
                    return error;
            }
            continue;
        }
        if (t->utf_used == sizeof t->utf_pending)
            return ERR_UTF8;
        t->utf_pending[t->utf_used++] = (unsigned char)byte;
        if (!t->utf_left) {
            for (unsigned j = 0; j < t->utf_used; ++j) {
                Error error = markup(t, t->utf_pending[j], c1 && j + 1 == t->utf_used);
                if (error != OK)
                    return error;
            }
            t->utf_used = 0;
        }
    }
    return OK;
}

Error text_end(Text *t) {
    if (t->utf_left)
        return ERR_UTF8;
    if (t->in_cite || t->tag == REF || t->tag == REF_END)
        return ERR_CITE;
    if (t->tag == OPENING || t->tag == CLOSING) {
        bool opening = t->tag == OPENING;
        if (t->matched >= (opening ? 5U : 6U))
            return ERR_CITE;
        literal_tag(t, opening ? open_tag : close_tag);
    }
    return OK;
}
