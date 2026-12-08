#include "cos.h"
#include <assert.h>
#include <stdio.h>

int main(void) {
    const char *base = ".tmp/asan-base", *log = ".tmp/asan-log", *batch = ".tmp/asan-batch";
    assert(cos_gen(base, log, batch, 257, 401, 103, 40, 17, 52) == COS_OK);
    uint64_t n, k;
    assert(cos_shape(batch, &n, &k) == COS_OK && n == 40 && k == 680);
    Mapping map = {0};
    Cursor cursor;
    Header header;
    assert(cos_open(base, CORPUS_MAGIC, &map, &cursor, &header) == COS_OK);
    for (size_t i = 0; i < header.count; ++i) {
        const Row *row = cos_row(&cursor, header.vocab, 0);
        assert(row && row->id == i + 1 && row->nnz > 0);
    }
    assert(cursor.at == cursor.end);
    cos_close(&map);
    FILE *file = fopen(batch, "ab");
    assert(file && fputc(1, file) != EOF && fclose(file) == 0);
    assert(cos_shape(batch, &n, &k) == COS_FORMAT);
    assert(remove(base) == 0 && remove(log) == 0 && remove(batch) == 0);
    puts("native diagnostics passed");
    return 0;
}
