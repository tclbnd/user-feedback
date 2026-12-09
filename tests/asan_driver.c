#include "../src/iso.h"
#include <assert.h>
#include <math.h>

int main(void)
{
    double rows[] = {
        3.0, 5.0, 2.0,
        1.0, 2.0, 1.0,
        2.0, 1.0, 2.0,
        2.0, 3.0, 2.0,
        1e200, -1e200, 0.0
    };
    IsoResult rep;
    assert(iso_flat(rows, 5, 2, &rep) == ISO_OK);
    assert(rep.n == 5 && rep.positive == 4);
    assert(rep.blocks >= 1 && (rep.flags & ISO_R2));
    assert(isfinite(rep.rmse) && rep.fit_min <= rep.fit_max);
    assert(iso_flat(NULL, 1, 1, &rep) == ISO_INVALID);
    return 0;
}
