#ifndef TSFILE_H
#define TSFILE_H

#include <stddef.h>
#include "tscore.h"

enum { TS_TILE = 4096, TS_HEADER = 24, TS_RECORD = 16 };

typedef struct { double w, x; } TSRow;
typedef struct { int fd; int64_t rows; } TSFile;

int ts_open(TSFile *file, const char *path);
int ts_read(const TSFile *file, int64_t start, size_t count, TSRow *rows);
int ts_row_check(double weight, double value);

#endif
