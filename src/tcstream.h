#ifndef TCSTREAM_H
#define TCSTREAM_H

#include <stddef.h>

typedef enum { TC_TEXT, TC_START, TC_ARGS, TC_END, TC_ERROR } tc_kind;

typedef struct {
    tc_kind kind;
    const char *id;           /* 工具调用 id（TC_TEXT 时为 NULL） */
    const char *data;         /* TC_TEXT / TC_ARGS 的增量内容（合法 UTF-8） */
    size_t len;
    long long index;          /* 工具调用序号，从 0 开始 */
    const char *code;         /* TC_ERROR 的错误码 */
    unsigned long long offset;/* TC_ERROR 的输入字节偏移 */
} tc_event;

typedef void (*tc_sink)(void *user, const tc_event *ev);

typedef struct tc_parser tc_parser;

tc_parser *tc_new(tc_sink sink, void *user);
void tc_feed(tc_parser *p, const unsigned char *buf, size_t n);
void tc_finish(tc_parser *p);
void tc_free(tc_parser *p);

unsigned long long tc_bytes(const tc_parser *p);
long long tc_tools(const tc_parser *p);
long long tc_errors(const tc_parser *p);

#endif
