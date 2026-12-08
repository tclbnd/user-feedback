/* bm25idx 原生核心：语料生成、BM25 分量计算、批量检索引擎与 Top-K 选取。 */
#ifndef BMCORE_H
#define BMCORE_H

#include <stddef.h>
#include <stdint.h>

#define BM_CORPUS_MAGIC "BM25CRP1"
#define BM_UPDATE_MAGIC "BM25UPD1"
#define BM_QUERY_MAGIC "BM25QRY1"

#define BM_K1 1.2
#define BM_B 0.75
#define BM_TIE_EPS 1e-12

#define BM_MAX_DOC_TERMS 256
#define BM_MAX_DOC_LEN 4096
#define BM_MAX_QUERY_TERMS 64
#define BM_MAX_BATCH 65536
#define BM_MAX_TOP_K 4096
#define BM_MAX_SLOTS (1 << 20)

/* 逐查询候选标记的位布局：低 6 位为查询代号（回绕清零），高 2 位为候选状态。 */
#define BM_STAMP_GEN_MASK 0x3Fu
#define BM_STAMP_STATE_MASK 0xC0u
#define BM_STAMP_KEEP 0x40u
#define BM_STAMP_DROP 0x80u

enum bm_status {
  BM_OK = 0,
  BM_ERR_IO = 1,
  BM_ERR_FORMAT = 2,
  BM_ERR_ARGUMENT = 3,
  BM_ERR_QUERY_CAP = 4,
  BM_ERR_MEMORY = 5
};

int bm_gen_corpus(const char *path, int64_t docs, int64_t vocab, uint64_t seed);
int bm_gen_updates(const char *path, int64_t docs, int64_t vocab, int64_t count, uint64_t seed);
int bm_gen_queries(const char *path, int64_t count, int64_t vocab, int32_t top_k, int32_t terms,
                   uint64_t seed);

/* 单个词项的逆文档频率。 */
double bm_idf(int64_t active, int64_t df);

/* 单篇文档在单个词项上的 BM25 分量。 */
double bm_term_score(double idf, int32_t tf, int32_t doc_len, double avgdl);

/* 单篇文档对一条查询的 BM25 得分，文档正文与查询词项都按词项编号升序给出。 */
double bm_doc_score(const int32_t *doc_terms, const int32_t *doc_tfs, int32_t doc_term_count,
                    const int32_t *query_terms, const double *query_idf, int32_t query_count,
                    int32_t doc_len, double avgdl);

/* 从候选集合中选出排名最前的若干条，返回实际写入条数。 */
int bm_select_topk(const int32_t *ids, const double *scores, int64_t count, int32_t top_k,
                   int32_t *out_ids, double *out_scores);

/*
 * 批量检索结果。命中按查询顺序紧密排布在 out_doc_id/out_score 中，第 i 条查询占用
 * offsets[i] 到 offsets[i+1] 之间的元素。
 */
typedef struct bm_batch_result {
  int32_t *out_doc_id;
  double *out_score;
  int32_t *offsets;
  int64_t query_count;
  int64_t total_hits;
  int64_t docs_total;
  int64_t docs_active;
  int64_t postings;
  double avgdl;
} bm_batch_result;

/*
 * 加载语料与更新日志，对整批查询执行 BM25 检索。返回 BM_OK 或对应的错误码；
 * 成功时 *out_result 指向堆内存，调用方必须用 bm_batch_free 释放。
 */
int bm_run_search(const char *corpus_path, const char *update_path, const char *query_path,
                  bm_batch_result **out_result);

/* 释放批量检索结果，传入 NULL 为空操作。 */
void bm_batch_free(bm_batch_result *result);

/*
 * 直接在原生层完成检索并把结果序列化为严格 JSON 字符串，避免在宿主语言侧构造大量
 * 临时字典。返回 BM_OK 或错误码；成功时 *out_json 指向以 NUL 结尾的堆内存，
 * 调用方必须用 bm_json_free 释放。
 */
int bm_run_search_json(const char *corpus_path, const char *update_path,
                       const char *query_path, char **out_json, int64_t *out_doc_count,
                       int64_t *out_active, int64_t *out_postings, double *out_avgdl,
                       int64_t *out_queries, int64_t *out_returned, uint64_t *out_checksum,
                       double *out_score_sum);

/* 释放 bm_run_search_json 返回的字符串，传入 NULL 为空操作。 */
void bm_json_free(char *json);

#endif
