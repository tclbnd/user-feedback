"""Basic flat heading parser prototype."""


class ChunkSchemaError(ValueError):
    """Raised on invalid chunking case or config schema."""


def parse_sections(markdown):
    if not isinstance(markdown, str):
        raise ChunkSchemaError("markdown must be a string")
    doc = markdown.replace("\r\n", "\n").replace("\r", "\n")
    sections = []
    cur_path = []
    cur_lines = []
    pos = 0
    start = 0
    for line in doc.splitlines(keepends=True):
        if line.startswith("# "):
            if cur_lines:
                txt = "".join(cur_lines).strip()
                if txt:
                    s = doc.find(txt, start)
                    sections.append({"heading_path": list(cur_path), "start": s, "end": s + len(txt), "text": txt})
            cur_path = [line[2:].strip()]
            cur_lines = []
            start = pos + len(line)
        else:
            cur_lines.append(line)
        pos += len(line)
    if cur_lines:
        txt = "".join(cur_lines).strip()
        if txt:
            s = doc.find(txt, start)
            sections.append({"heading_path": list(cur_path), "start": s, "end": s + len(txt), "text": txt})
    return doc, sections
