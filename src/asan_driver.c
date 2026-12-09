#include "evt.h"
#include <math.h>
#include <stdio.h>
int main(void) {
    double rows[] = {2, 1, 4, 1, 8, 1, 16, 1};
    evt_result out;
    if (evt_audit_buffer(rows, 4, 0.5, 20, 2, &out) || out.threshold != 8 ||
        fabs(out.hill - log(2.0) / 2) > 1e-12) return 1;
    puts("native diagnostics passed");
    return 0;
}
