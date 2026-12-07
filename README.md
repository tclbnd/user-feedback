# grpoeval

依据 DeepSeekMath GRPO、DAPO、Dr. GRPO、Schulman KL 近似。
python3 -B grpoeval_check.py [--json] <fixture.json> 输出 JSON，
退出码 0 成功，1 输入或计算失败，2 用法错误。

## 输入

顶层 {config?,groups}，未知字段拒绝。config 默认 advantage=grpo|dr_grpo、
eps=1e-6、clip_low=clip_high=0.2、kl_coef=0.04、
reduction=seq_mean|token_mean、ratio_alarm=10、process_weight=w=0.5。
groups[i]={id,rollouts}，采样 {id,reward,logp_new,logp_old,logp_ref,action_mask}，
id 全批唯一。reward 为数或 {outcome,process}，取 (1-w)*outcome+w*process。
mask 为整数 0/1，与 logp 等长；0 处不计，logp 可为 null。

## 口径
组内用样本标准差（ddof=1），eps 只加在标准差上，全组奖励相等时优势为 0。
不足 2 条采样的组跳过；无有效 token 的采样仅计入优势。
loss=policy_loss+kl_coef*kl，按 reduction 归约；clip_fraction 与
approx_kl（logp_ref 换成 logp_old）按有效 token 平均；ratio_outliers 计
比率超出 [1/ratio_alarm,ratio_alarm] 的有效 token。
输出 {loss,policy_loss,kl,stats,groups,diagnostics,error:null}，
stats={tokens,clip_fraction,approx_kl,ratio_outliers}，tokens=0 时浮点为 null。
groups[i]={id,mean,std,advantages}，跳过组仅 id 非 null。
diagnostics={zero_variance,skipped,empty_mask}，按输入序。
浮点仅输出时舍入 6 位。错误 {"error":CODE}：
INVALID_{FIXTURE,CONFIG,GROUP,ROLLOUT,REWARD,MASK}、
LENGTH_MISMATCH、DUPLICATE_ID、NONFINITE_LOGP、NUMERIC_ERROR。
