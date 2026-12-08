#ifndef MP_MULTIPART_H
#define MP_MULTIPART_H

#include "mpstream.h"

typedef struct Multipart Multipart;

/* Allocates a zeroed parser for one stream message. */
Multipart *multipart_open(void);
void multipart_drop(Multipart *message);

/*
 * Feeds any number of bytes from any transport packet; partial structural
 * lines and pending delimiter candidates are retained inside the parser, so
 * output is independent of feed boundaries. An error code is returned once,
 * after which the stream must be skipped through its transport FIN.
 */
const char *multipart_feed(Multipart *message, Output *out, uint16_t id,
                           const unsigned char *data, size_t size);

/* Called when the transport FIN for the current message is consumed. */
const char *multipart_finish(const Multipart *message);

#endif
