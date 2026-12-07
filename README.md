# minhashlsh

`python3 -B minhashlsh_check.py <input.json> [...]`
JSON 数组按文件顺序。退出码 0 全有效，1 无效，2 无参数。

## 输入
`{name:str,documents:{doc_id,text:str}[],operations:object[]}`
名称、操作非空，ID 非空且唯一。
op,shingle_mode:word|char,shingle_k,num_perm:正整数,seed:int
pair_similarity(doc_a,doc_b:str)
deduplicate(bands,rows:正整数,threshold:[0,1],verify_mode:exact|minhash|none)
keep_policy:first_id（默认最小 ID）|longest（最长原文，同长取最小 ID）

## 输出
`{name:str,valid:bool,error:str|null,results:list}`
结果含 op,ok:bool,error_code:str|null，失败专有字段为 null。
exact_jaccard,est_jaccard:num,shingle_counts:[int,int]。
kept_ids,dropped_ids:str[],candidate_pair_count:int。
clusters:{representative:str,members:str[]}[] 仅列成员数 >= 2 的簇。单例保留。
verified_pairs:{a,b,exact_jaccard,est_jaccard}[]。
ID 字典序，簇按最小成员，对按 (a,b)，相似度保留六位。
UNKNOWN_DOC、INVALID_LSH_CONFIG 或 null。

参考《Mining of Massive Datasets》第 3 章。
