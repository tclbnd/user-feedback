#ifndef MP_MULTIPART_H
#define MP_MULTIPART_H

#include "mpstream.h"

typedef struct Multipart Multipart;

Multipart *multipart_open(void);
void multipart_drop(Multipart *message);
const char *multipart_feed(Multipart *message, Output *out, uint16_t id,
                           const unsigned char *data, size_t size);
const char *multipart_finish(const Multipart *message);

#endif
