#include "lreg.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>

int main(void) {
    double x[] = {-2, -4, 3, 1, -1, -2, 1, 1, 0, 0, 0, 1,
                   1,  2, 2, 1,  2,  4, 9, 1};
    double errors[5], leverage[5];
    LregResult result;
    assert(lreg_audit(x, 5, 2, 0.2, 2, 0, &result, errors, leverage) == LREG_OK);
    assert(isfinite(result.press) && isfinite(leverage[4]));
    x[3] = -1.0;
    assert(lreg_audit(x, 5, 2, 0.2, 2, 0, &result, errors, leverage) == LREG_INPUT);
    assert(lreg_audit(NULL, 5, 2, 0.2, 2, 0, &result, NULL, NULL) == LREG_INPUT);
    size_t n, p;
    const char *path = ".tmp/asan-rows";
    assert(lreg_generate(path, 257, 8, 51, 0.0) == LREG_OK);
    assert(lreg_file(path, 0.2, 13, 0, &result, &n, &p, 0, NULL, NULL) == LREG_OK);
    assert(n == 257 && p == 8 && result.positive > 200 && isfinite(result.gcv));
    assert(lreg_file(path, 0.2, 13, 0, &result, &n, &p, 5, errors, leverage) == LREG_INPUT);
    double file_errors[257], file_leverage[257];
    assert(lreg_file(path, 0.2, 13, 0, &result, &n, &p, 257, file_errors, file_leverage) == LREG_OK);
    assert(isfinite(file_errors[0]) && isfinite(file_leverage[256]));
    FILE *file = fopen(path, "ab");
    assert(file && fputc(1, file) != EOF && fclose(file) == 0);
    assert(lreg_file(path, 0.2, 13, 0, &result, &n, &p, 0, NULL, NULL) == LREG_INPUT);
    assert(remove(path) == 0);
    puts("native diagnostics passed");
    return 0;
}
