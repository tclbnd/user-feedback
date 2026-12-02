export class TemplateError extends Error {
  constructor(message) {
    super(message);
    this.name = "TemplateError";
  }
}

function evalSimpleExpr(expr, env) {
  const s = expr.trim();
  if ((s.startsWith("'") && s.endsWith("'")) || (s.startsWith('"') && s.endsWith('"'))) {
    return s.slice(1, -1);
  }
  if (s === "true" || s === "True") return true;
  if (s === "false" || s === "False") return false;
  if (/^-?\d+$/.test(s)) return Number(s);
  if (s.includes("==")) {
    const [l, r] = s.split("==").map((x) => evalSimpleExpr(x, env));
    return l === r;
  }
  if (s.includes("|")) {
    const [head, flt] = s.split("|").map((x) => x.trim());
    const v = evalSimpleExpr(head, env);
    if (flt === "trim") return String(v ?? "").trim();
    return v;
  }
  if (s.startsWith("namespace(")) {
    return {};
  }
  const parts = s.split(".");
  let cur = env[parts[0]];
  for (let i = 1; i < parts.length; i++) {
    if (cur == null) return "";
    cur = cur[parts[i]];
  }
  return cur;
}

export function renderChatTemplate(template, context = {}) {
  if (typeof template !== "string") throw new TemplateError("Template must be a string");
  const env = { ...context };
  const tokens = [];
  const re = /\{\{([\s\S]*?)\}\}|\{%([\s\S]*?)%\}/g;
  let last = 0;
  let m;
  while ((m = re.exec(template)) !== null) {
    if (m.index > last) tokens.push({ type: "text", val: template.slice(last, m.index) });
    if (m[1] !== undefined) tokens.push({ type: "var", val: m[1].trim() });
    else tokens.push({ type: "stmt", val: m[2].trim() });
    last = re.lastIndex;
  }
  if (last < template.length) tokens.push({ type: "text", val: template.slice(last) });

  let pos = 0;
  function runUntil(stops) {
    let out = "";
    while (pos < tokens.length) {
      const tk = tokens[pos];
      if (tk.type === "text") { out += tk.val; pos++; continue; }
      if (tk.type === "var") { const v = evalSimpleExpr(tk.val, env); out += v == null ? "" : String(v); pos++; continue; }
      const cmd = tk.val.split(/\s+/)[0];
      if (stops.includes(cmd)) return { out, stop: cmd };
      pos++;
      if (cmd === "if") {
        const cond = Boolean(evalSimpleExpr(tk.val.slice(2), env));
        const thenRes = runUntil(["else", "endif"]);
        pos++;
        let elseOut = "";
        if (thenRes.stop === "else") { elseOut = runUntil(["endif"]).out; pos++; }
        out += cond ? thenRes.out : elseOut;
      } else if (cmd === "for") {
        const fm = /^for\s+(\w+)\s+in\s+(.+)$/.exec(tk.val);
        const startPos = pos;
        const seq = evalSimpleExpr(fm[2], env) || [];
        let endPos = startPos;
        if (seq.length === 0) {
          runUntil(["endfor"]);
          endPos = pos + 1;
        } else {
          for (let i = 0; i < seq.length; i++) {
            pos = startPos;
            env[fm[1]] = seq[i];
            env.loop = { index: i + 1, index0: i, first: i === 0, last: i === seq.length - 1 };
            out += runUntil(["endfor"]).out;
            endPos = pos + 1;
          }
        }
        pos = endPos;
      } else if (cmd === "set") {
        const sm = /^set\s+(\w+)\s*=\s*(.+)$/.exec(tk.val);
        if (sm) env[sm[1]] = evalSimpleExpr(sm[2], env);
      }
    }
    return { out, stop: null };
  }
  return runUntil([]).out;
}
