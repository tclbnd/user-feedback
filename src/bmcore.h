/* bm25idx 原生核心：语料生成、BM25 分量计算与 Top-K 选取。 */
#ifndef BMCORE_H
#define BMCORE_H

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

#endif
