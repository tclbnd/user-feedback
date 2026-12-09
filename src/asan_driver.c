#include "energy.h"
#include <assert.h>

int main(void)
{
    const double rows[] = {0, 1, 0, 0, 1, 1};
    EnergyResult result;
    assert(energy_rows(rows, 2, 0, &result) == 0);
    assert(result.positive == 2 && result.metric[0] == 0);
}
