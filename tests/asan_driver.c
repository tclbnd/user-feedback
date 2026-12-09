#include "../src/wass.h"
#include <assert.h>
#include <math.h>
#include <string.h>

static void approx(double got, double want)
{
    assert(fabs(got - want) <= 1e-12 * (1.0 + fabs(want)));
}

int main(void)
{
    WassResult result;
    const double small[] = {-1, 1, 0, 3, 1, 1, 7, 0, 0};
    const double weighted[] = {5, 2, 0, 5, 6, 1, 7, 0, 1};
    const double bad[] = {0, 2, 0, 0, -1, 1};

    /* 零权离群点 7 不影响统计；两点 {-1} 与 {3} */
    assert(wass_flat(small, 3, 1, &result) == 0);
    assert(result.n == 3 && result.positive[0] == 1 && result.positive[1] == 1);
    assert(result.w1 == 4 && result.w2 == 4 && result.ks == 1);
    assert(result.shift_ratio == 1);

    /* 两组在 x=5 完全重合（权重 2 对 6，各自归一化），比值无定义 */
    assert(wass_flat(weighted, 3, 4096, &result) == 0);
    assert(result.w1 == 0 && result.w2 == 0 && result.ks == 0 &&
           isnan(result.shift_ratio));
    assert(result.positive[0] == 1 && result.positive[1] == 1);

    /* 负权明确退回 */
    assert(wass_flat(bad, 2, 1, &result) != 0);

    /* 缺少正权观测（全零权）退回 */
    const double no_mass[] = {1, 0, 0, 2, 0, 1};
    assert(wass_flat(no_mass, 2, 1, &result) != 0);

    /* 某一组完全缺失退回 */
    const double one_group[] = {1, 1, 0, 2, 1, 0};
    assert(wass_flat(one_group, 2, 1, &result) != 0);

    /* 非有限观测 / 非有限权重 / 非法样本编号退回 */
    const double nan_x[] = {NAN, 1, 0, 1, 1, 1};
    const double inf_w[] = {1, 1, 0, 1, INFINITY, 1};
    const double bad_id[] = {1, 1, 0, 1, 1, 2};
    assert(wass_flat(nan_x, 2, 1, &result) != 0);
    assert(wass_flat(inf_w, 2, 1, &result) != 0);
    assert(wass_flat(bad_id, 2, 1, &result) != 0);
    assert(wass_flat(bad_id, 2, 0, &result) != 0);

    /* 同均值不同形状：点质量 0 对加权对称分布 {-2,0,2} */
    const double shape[] = {0, 1, 0, -2, 1, 1, 0, 2, 1, 2, 1, 1};
    assert(wass_flat(shape, 4, 2, &result) == 0);
    approx(result.w1, 1.0);
    approx(result.w2, sqrt(2.0));
    approx(result.ks, 0.25);
    approx(result.shift_ratio, 1.0 / sqrt(2.0));

    /* 各组整体同比例改权重单位（均乘 3）、记录换序：归一化分布不变，四项读数一致 */
    const double reordered[] = {2, 3, 1, -2, 3, 1, 0, 6, 1, 0, 3, 0};
    assert(wass_flat(reordered, 4, 4096, &result) == 0);
    approx(result.w1, 1.0);
    approx(result.w2, sqrt(2.0));
    approx(result.ks, 0.25);
    approx(result.shift_ratio, 1.0 / sqrt(2.0));

    /* 紧凑二进制布局 0：A={0 权 3, 4 权 1}，B={0 权 1, 8 权 3}，外加零权 15 */
    unsigned char packed[5 * 24];
    struct { double x, w; long long g; } row0[5] = {
        {0, 3, 0}, {4, 1, 0}, {0, 1, 1}, {8, 3, 1}, {15, 0, 1}};
    memcpy(packed, row0, sizeof(row0));
    assert(wass_packed(packed, 5, 0, &result) == 0);
    approx(result.w1, 5.0);
    approx(result.w2, 6.0);
    approx(result.ks, 0.75);
    assert(result.n == 5 && result.positive[0] == 2 && result.positive[1] == 2);

    /* 布局 1（double 样本编号）结果一致 */
    struct { double x, w, g; } row1[5] = {
        {0, 3, 0}, {4, 1, 0}, {0, 1, 1}, {8, 3, 1}, {15, 0, 1}};
    memcpy(packed, row1, sizeof(row1));
    assert(wass_packed(packed, 5, 1, &result) == 0);
    approx(result.w1, 5.0);
    approx(result.w2, 6.0);
    approx(result.ks, 0.75);

    /* packed 非法布局与负权退回 */
    assert(wass_packed(packed, 5, 2, &result) != 0);
    struct { double x, w; long long g; } badrow[2] = {{0, -1, 0}, {1, 1, 1}};
    memcpy(packed, badrow, sizeof(badrow));
    assert(wass_packed(packed, 2, 0, &result) != 0);

    /* 空数据与空指针退回：n=0 时两组都缺少正权观测 */
    assert(wass_packed(NULL, 0, 0, &result) != 0);
    assert(wass_flat(NULL, 0, 1, &result) != 0);
    assert(wass_packed(packed, 1, 7, &result) != 0);
    assert(wass_packed(NULL, 3, 0, &result) != 0);
    assert(wass_flat(NULL, 3, 1, &result) != 0);

    /* 一组全零权、另一组有正权：缺少正权观测，退回 */
    struct { double x, w; long long g; } zerogroup[3] = {
        {1, 0, 0}, {2, 0, 0}, {3, 1, 1}};
    memcpy(packed, zerogroup, sizeof(zerogroup));
    assert(wass_packed(packed, 3, 0, &result) != 0);

    /* 布局 1 下非 0/1 的 double 样本编号退回 */
    struct { double x, w, g; } badid[2] = {{1, 1, 0}, {2, 1, 0.99}};
    memcpy(packed, badid, sizeof(badid));
    assert(wass_packed(packed, 2, 1, &result) != 0);

    return 0;
}
