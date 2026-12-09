#include "circ.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static void require(int condition, const char *message) {
    if (!condition) {
        fprintf(stderr, "%s\n", message);
        exit(1);
    }
}

static void put64(FILE *file, uint64_t word) {
    for (unsigned i = 0; i < 8; ++i) {
        require(fputc((int)((word >> (i*8)) & 255), file) != EOF, "fixture write");
    }
}

int main(int argc, char **argv) {
    require(argc == 2, "expected scratch capture path");
    circ_result out;
    double data[] = {0.25, 1.0, 2.0, 3.0, -1.0, 0.0};
    double invalid[] = {0.0, 1.0, INFINITY, 0.0};
    require(circ_audit_buffer(data, 3, 0.1, 1, &out) == 0, "small buffer");
    require(out.n == 3 && out.positive == 2, "row counts");
    require(circ_audit_buffer(invalid, 2, 0.0, 7, &out) == -1, "nonfinite row");
    require(circ_audit_buffer(data, 3, 0.0, 0, &out) == -1, "empty shard");
    require(circ_audit_buffer(data, SIZE_MAX, 0.0, 1, &out) == -1, "size bound");

    FILE *file = fopen(argv[1], "wb");
    require(file != NULL, "open fixture");
    require(fwrite("CIRC01\0\0", 1, 8, file) == 8, "write magic");
    put64(file, 2049);
    put64(file, 0);
    for (unsigned i = 0; i < 2049; ++i) {
        put64(file, UINT64_C(0x3fd0000000000000));
        put64(file, UINT64_C(0x3ff0000000000000));
    }
    require(fclose(file) == 0, "close fixture");
    require(circ_audit_file(argv[1], 0.0, 2048, &out) == 0, "shard boundary");
    require(out.n == 2049, "capture count");
    file = fopen(argv[1], "ab");
    require(file != NULL, "open trailing fixture");
    require(fputc(0, file) != EOF && fclose(file) == 0, "write trailing fixture");
    require(circ_audit_file(argv[1], 0.0, 2048, &out) == -2, "reject trailing bytes");

    file = fopen(argv[1], "wb");
    require(file != NULL, "open truncated fixture");
    require(fwrite("CIRC01\0\0", 1, 8, file) == 8, "write magic");
    put64(file, UINT64_MAX);
    put64(file, 0);
    require(fclose(file) == 0, "close truncated fixture");
    require(circ_audit_file(argv[1], 0.0, 1, &out) == -2, "reject truncated data");
    puts("native ASan/UBSan checks passed");
}
