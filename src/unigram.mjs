// Initial greedy longest-match SentencePiece prototype.
const META = "\u2581";

export class SpmError extends Error {
  constructor(message) {
    super(message);
    this.name = "SpmError";
  }
}

export class UnigramTokenizer {
  constructor(model) {
    if (!model || !Array.isArray(model.pieces)) {
      throw new SpmError("model must contain pieces");
    }
    this.options = Object.assign(
      { nfkc: true, add_dummy_prefix: true, remove_extra_whitespaces: true, byte_fallback: true, unk_surface: " \u2047 " },
      model.options || {}
    );
    this.byId = new Map();
    this.byPiece = new Map();
    this.byteByVal = new Map();
    this.unkEntry = model.pieces[0];
    for (const p of model.pieces) {
      this.byId.set(p.id, p);
      this.byPiece.set(p.piece, p);
      if (p.type === "UNKNOWN") this.unkEntry = p;
      const m = /^<0x([0-9A-F]{2})>$/.exec(p.piece);
      if (m) this.byteByVal.set(parseInt(m[1], 16), p);
    }
    this.sortedPieces = model.pieces
      .filter((p) => !p.type || p.type === "NORMAL" || p.type === "USER_DEFINED")
      .slice()
      .sort((a, b) => b.piece.length - a.piece.length);
  }

  normalize(text) {
    let s = this.options.nfkc ? text.normalize("NFKC") : text;
    if (this.options.add_dummy_prefix && s.length > 0) s = META + s;
    return s.replace(/ /g, META);
  }

  encode(text, { add_bos = false, add_eos = false } = {}) {
    const norm = this.normalize(text);
    const ids = [];
    const pieces = [];
    let score = 0;
    if (add_bos && this.byPiece.has("<s>")) {
      const b = this.byPiece.get("<s>");
      ids.push(b.id);
      pieces.push(b.piece);
    }
    let i = 0;
    while (i < norm.length) {
      const match = this.sortedPieces.find((p) => norm.startsWith(p.piece, i));
      if (match) {
        ids.push(match.id);
        pieces.push(match.piece);
        score += match.score || 0;
        i += match.piece.length;
      } else {
        const ch = norm[i];
        if (this.options.byte_fallback) {
          for (const b of Buffer.from(ch, "utf8")) {
            const be = this.byteByVal.get(b) || this.unkEntry;
            ids.push(be.id);
            pieces.push(be.piece);
          }
        } else {
          ids.push(this.unkEntry.id);
          pieces.push(this.unkEntry.piece);
        }
        i += 1;
      }
    }
    if (add_eos && this.byPiece.has("</s>")) {
      const e = this.byPiece.get("</s>");
      ids.push(e.id);
      pieces.push(e.piece);
    }
    return { ids, pieces, viterbi_score: Math.round(score * 1e6) / 1e6 };
  }

  decode(ids) {
    let out = "";
    for (const id of ids) {
      const entry = this.byId.get(id);
      if (!entry) throw new SpmError(`unknown id: ${id}`);
      if (entry.type === "CONTROL") continue;
      const m = /^<0x([0-9A-F]{2})>$/.exec(entry.piece);
      if (m) {
        out += String.fromCharCode(parseInt(m[1], 16));
      } else {
        out += entry.piece.replaceAll(META, " ");
      }
    }
    return out.startsWith(" ") ? out.slice(1) : out;
  }
}

export function evaluateCase(caseObj, defaultName = "case") {
  const name = caseObj && typeof caseObj.name === "string" ? caseObj.name : defaultName;
  try {
    const tok = new UnigramTokenizer(caseObj.model);
    const results = (caseObj.operations || []).map((op) => {
      if (op.op === "normalize") return { op: "normalize", normalized: tok.normalize(op.text) };
      if (op.op === "encode") return { op: "encode", ...tok.encode(op.text, op) };
      if (op.op === "decode") return { op: "decode", text: tok.decode(op.ids) };
      throw new SpmError(`unsupported op: ${op.op}`);
    });
    return { name, valid: true, error: null, results };
  } catch (err) {
    if (err instanceof SpmError) return { name, valid: false, error: err.message, results: [] };
    throw err;
  }
}
