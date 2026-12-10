# fftconv

任意长度高精度双精度离散傅里叶变换（Radix-2 + Bluestein Chirp-Z）与多通道流式分段线性卷积引擎（纯标准 C++17，无第三方依赖）。

## 构建与命令

```bash
make all
make test
make asan
./fftconv run <case.txt>
./fftconv bench
```

## 核心规范

1. **任意长度 `O(N log N)` 高精度 FFT / IFFT**：
   - 支持 2 的幂（Radix-2）、大素数（如 `10007`、`65521`）及任意合数长度的正逆变换，采用精确角度取模与非递推三角旋转因子表，杜绝大动态范围频谱（如直流 `1e12` 叠加微弱高频 `1e-3`）下的相位累积漂移；
   - 正逆往返重构相对误差 `<= 1e-12`，Parseval 能量守恒相对误差 `<= 1e-12`。
2. **多通道任意分片流式线性卷积（Overlap-Add / Overlap-Save）**：
   - 支持 `C` 通道（`C >= 1`）复数或实数任意长度脉冲响应（`K >= 1`），输入可按任意不均匀块长分片推送（含单点、素数块长与超大块）；
   - 流式输出与整段直接线性卷积长度（`total_in + K - 1`）及逐点数值一致，最大绝对/相对误差 `<= 1e-11`，彻底消除块边界循环混叠。
3. **严格输入校验**：
   - 长度 `<= 0`、通道不匹配、未初始化内核即推送、非有限数（`NaN`/`Inf`）或未知指令退出码 `1` 输出 `{"error":"INVALID"}`；命令行参数错误退出码 `2`。

## 脚本协议（`case.txt`）

每行一条指令（忽略空行与 `#` 注释）：

- `FFT <N> <re0> <im0> ... <re_{N-1}> <im_{N-1}>`：输出 `{"op":"fft","ok":true,"n":N,"out":[[re,im],...],"parseval_err":E}`；
- `IFFT <N> <re0> <im0> ... <re_{N-1}> <im_{N-1}>`：输出 `{"op":"ifft","ok":true,"n":N,"out":[[re,im],...]}`；
- `ROUNDTRIP_SEED <N> <seed> [dc_scale]`：生成长度为 `N` 的复信号（可选超大直流偏置 `dc_scale` 叠加微弱高频），执行正逆变换并输出 `{"op":"roundtrip","ok":true,"n":N,"rel_err":E1,"parseval_err":E2,"high_freq_err":E3}`；
- `CONV_INIT <channels> <kernel_len>`，随后 `channels` 行，每行 `2 * kernel_len` 个双精度数（交错 `re im`），输出 `{"op":"conv_init","ok":true,"channels":C,"kernel_len":K}`；
- `CONV_PUSH <chunk_len>`，随后 `channels` 行，每行 `2 * chunk_len` 个双精度数，输出 `{"op":"conv_push","ok":true,"emitted":M,"data":[[[re,im],...],...]}`；
- `CONV_FLUSH`：吐出剩余尾段并复位流状态，输出 `{"op":"conv_flush","ok":true,"emitted":M,"total_out":T,"data":[[[re,im],...],...]}`。

## 性能门槛

- `./fftconv bench`：包含素数长度 `65521` 往返与能量守恒校验，以及 `2,000,000` 采样点 × `2,048` 抽头多通道不均匀分片流式卷积与抽样直接卷积核验，须达成 `ok == true`、`prime_n == 65521`、`stream_samples >= 2000000`、`kernel_len >= 2048`、`max_err <= 1e-11`、`seconds <= 0.70`、峰值 RSS `<= 64 MiB`；
- `make test` 与 `make asan` 全部零错误、零告警通过。
