import os
p = "/private/tmp/zq-single-pilot-9uegrdqb/N43/work/.tmp/dbg.sse"
d = 'data: {"ch":0,"delta":"<tool_call id=\\"a\\" name=\\"b\\"></tool_call>"}\n\n'
with open(p, "w") as f:
    f.write(d)
print(os.path.getsize(p))