# webdavlock

规范：RFC 4918 §6 Locking、§7 Write Lock、§9 HTTP Methods for Distributed Authoring、§10.4 If。

## CLI

```bash
python3 -B webdavlock_check.py <input.json> [input.json ...]
python3 -B -m unittest discover -s tests
```

无参数退出 `2`，全部输入合法退出 `0`，存在文件、JSON 或 Schema 错误退出 `1`。

## 输入

- `{name:str, resources:{path:str|null}={}, operations:[Operation]}`。名称和操作数组非空。
- 路径为绝对路径。路径段非空且不能是 `.` 或 `..`。资源值为 ETag，根 `/` 隐含存在。其余资源须有父资源。
- 公共字段 `{op:str,path:str,now:int,if:str|null=null}`。`now` 为非负、非递减秒数。
- `LOCK` 增加 `{owner:str,scope:"exclusive"|"shared"="exclusive",depth:"0"|"infinity"="infinity",timeout:int=600}`。
- `REFRESH` 增加 `{timeout:int=600}`。超时以秒计且为正整数。
- `UNLOCK` 增加 `{token:str,owner:str}`。令牌不带尖括号，属主名非空。
- `PUT` 增加 `{etag:str}`。`DELETE` 无附加字段。`MOVE` 增加 `{destination:str,overwrite:bool=true}`。

## 输出

- 每个文件一份报告，按参数顺序组成数组。报告为 `{file:str,name:str,valid:bool,error:str|null,results,locks,resources}`，非法输入的后三项为 `null`。
- `results` 为操作序的 `[{op:str,ok:bool,status:int,code:str,token:str|null,expires:int|null}]`。
- `ok` 表示 `status<400`。令牌和到期秒数仅在 `LOCK`、`REFRESH` 成功时返回。
- 令牌格式为 `urn:uuid:00000000-0000-4000-8000-` 接从 1 开始的 12 位十进制发放序号。
- `locks` 为最终有效锁 `[{token:str,root:str,scope:str,depth:str,owner:str,expires:int}]`，按 `root,token` 升序。
- `resources` 为最终资源 `[{path:str,etag:str|null}]`，按路径升序，省略根。
- `200 OK`、`201 CREATED`、`204 NO_CONTENT`、`400 BAD_REQUEST`、`403 FORBIDDEN`、`404 NOT_FOUND`、`409 CONFLICT`、`412 PRECONDITION_FAILED`、`423 LOCKED`。
