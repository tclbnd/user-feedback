#ifndef ROBCORE_H
#define ROBCORE_H

#include <stddef.h>
#include <stdint.h>

int rb_solve(size_t n, const double *matrix, const double *rhs, double *solution);

#endif
