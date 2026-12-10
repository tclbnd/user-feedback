#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "../src/tscore.h"

#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#define REQUIRE(condition) do { if (!(condition)) { \
    fprintf(stderr, "diagnostic line %d: %s\n", __LINE__, #condition); \
    status = 1; goto done; \
} } while (0)

int main(void)
{
    char path[] = ".tsaudit-asan-XXXXXX";
    int fd = mkstemp(path);
    if (fd < 0)
        return 1;
    close(fd);

    int status = 0, rc;
    TSAcf acf;
    TSEwma ewma;
    TSSeason seasonal;
    REQUIRE(ts_generate(path, 4357, 24, 51, 1e9, 1, 1000, 0) == TS_OK);
    REQUIRE(ts_acf(path, 16, 8, &acf) == TS_OK);
    REQUIRE(acf.rows == 4357 && isfinite(acf.acf[16]));
    rc = ts_acf(path, 256, 256, &acf);
    REQUIRE(rc == TS_OK || rc == TS_LAG_CAP);
    REQUIRE(rc != TS_OK || isfinite(acf.acf[256]));
    REQUIRE(ts_acf(path, 257, 1, &acf) == TS_LAG_CAP);
    REQUIRE(ts_acf(path, -1, 1, &acf) == TS_ARGUMENT);
    REQUIRE(ts_ewma(path, 0.005, 64, &ewma) == TS_OK);
    REQUIRE(isfinite(ewma.variance));
    REQUIRE(ts_ewma(path, 1, 1, &ewma) == TS_ARGUMENT);
    REQUIRE(ts_season(path, 24, &seasonal) == TS_OK);
    REQUIRE(seasonal.season_r2 >= 0 && seasonal.season_r2 <= 1);
    REQUIRE(ts_season(path, INT64_MAX, &seasonal) == TS_OK);
    REQUIRE(ts_season(path, 0, &seasonal) == TS_ARGUMENT);

    REQUIRE(ts_generate(path, 3, 2, 1, 9, 0, 1, 0) == TS_OK);
    rc = ts_acf(path, 2, INT64_MAX, &acf);
    REQUIRE(rc == TS_OK || rc == TS_SHARDS);
    REQUIRE(rc != TS_OK || (acf.shards == 3 && acf.acf[2] == 0));
    rc = ts_ewma(path, 0.5, INT64_MAX, &ewma);
    REQUIRE(rc == TS_OK || rc == TS_SHARDS);
    REQUIRE(rc != TS_OK || (ewma.shards == 3 && ewma.variance == 0));

    fd = open(path, O_WRONLY);
    REQUIRE(fd >= 0);
    unsigned char zero_weight[8] = {0};
    ssize_t written = pwrite(fd, zero_weight, sizeof zero_weight, 24 + 2 * 16);
    close(fd);
    REQUIRE(written == (ssize_t)sizeof zero_weight);
    REQUIRE(ts_acf(path, 1, 1, &acf) == TS_FORMAT);
    REQUIRE(ts_ewma(path, 0.5, 1, &ewma) == TS_FORMAT);
    REQUIRE(ts_season(path, 2, &seasonal) == TS_FORMAT);
    REQUIRE(truncate(path, 25) == 0);
    REQUIRE(ts_acf(path, 1, 1, &acf) == TS_FORMAT);
    REQUIRE(ts_ewma(path, 0.5, 1, &ewma) == TS_FORMAT);
    REQUIRE(ts_season(path, 2, &seasonal) == TS_FORMAT);

done:
    unlink(path);
    if (status == 0)
        puts("native diagnostics passed");
    return status;
}
