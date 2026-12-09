#ifndef WASS_H
#define WASS_H
#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint64_t n, positive[2];
    double w1, w2, ks, shift_ratio;
} WassResult;

/*
 * 按 (观测值, 权重, 样本编号) 三元组平铺的 double 序列。
 * shard_rows >= 1：仅决定内部逐批喂入的批次大小，统计口径与批次无关。
 * 成功返回 0，输入非法返回 1。
 */
int wass_flat(const double *flat, size_t n, size_t shard_rows, WassResult *result);

/*
 * 小端紧凑二进制行：每行 24 字节。
 * layout 0 = <double x, double w, int64_t group>；layout 1 = <double x, double w, double group>。
 * 成功返回 0，输入非法返回 1。
 */
int wass_packed(const void *data, size_t n, int layout, WassResult *result);
#endif
