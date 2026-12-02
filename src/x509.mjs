export class X509Error extends Error {
  constructor(message) {
    super(message);
    this.name = "X509Error";
  }
}

const DN_OIDS = { "2.5.4.3": "CN", "2.5.4.10": "O", "2.5.4.11": "OU", "2.5.4.6": "C" };

function readTlv(buf, off) {
  if (off >= buf.length) throw new X509Error("Unexpected end of input");
  const tag = buf[off++];
  const constructed = Boolean(tag & 0x20);
  const lb = buf[off++];
  let len = 0;
  if (lb === 0x80) {
    let end = off;
    while (end + 1 < buf.length && !(buf[end] === 0x00 && buf[end + 1] === 0x00)) end++;
    return { tag, constructed, value: buf.subarray(off, end), end: Math.min(end + 2, buf.length) };
  }
  if (lb < 0x80) {
    len = lb;
  } else {
    const n = lb & 0x7f;
    for (let i = 0; i < n; i++) len = len * 256 + buf[off++];
  }
  if (off + len > buf.length) throw new X509Error("Truncated element");
  return { tag, constructed, value: buf.subarray(off, off + len), end: off + len };
}

function readChildren(buf) {
  const out = [];
  let off = 0;
  while (off < buf.length) {
    const child = readTlv(buf, off);
    out.push(child);
    off = child.end;
  }
  return out;
}

function decodeOid(node) {
  const v = node.value;
  const first = v[0];
  const arcs = [Math.floor(first / 40), first % 40];
  let acc = 0;
  for (let i = 1; i < v.length; i++) {
    acc = (acc << 7) | (v[i] & 0x7f);
    if ((v[i] & 0x80) === 0) {
      arcs.push(acc);
      acc = 0;
    }
  }
  return arcs.join(".");
}

function decodeTime(node) {
  const s = Buffer.from(node.value).toString("ascii");
  if (node.tag === 0x17) {
    const y = `20${s.slice(0, 2)}`;
    const iso = `${y}-${s.slice(2, 4)}-${s.slice(4, 6)}T${s.slice(6, 8)}:${s.slice(8, 10)}:${s.slice(10, 12)}Z`;
    return { iso, ms: Date.parse(iso) };
  }
  const iso = `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}T${s.slice(8, 10)}:${s.slice(10, 12)}:${s.slice(12, 14)}Z`;
  return { iso, ms: Date.parse(iso) };
}

function decodeName(seq) {
  const out = {};
  for (const rdn of readChildren(seq.value)) {
    for (const atv of readChildren(rdn.value)) {
      const [oidNode, valNode] = readChildren(atv.value);
      const oid = decodeOid(oidNode);
      if (DN_OIDS[oid]) out[DN_OIDS[oid]] = Buffer.from(valNode.value).toString("utf8");
    }
  }
  return out;
}

export function parseCertificate(derBuffer) {
  const buf = Buffer.isBuffer(derBuffer) ? derBuffer : Buffer.from(derBuffer);
  const root = readTlv(buf, 0);
  const [tbsNode] = readChildren(root.value);
  const tbs = readChildren(tbsNode.value);
  let idx = 0, version = 1;
  if (tbs[idx]?.tag === 0xa0) {
    const vNode = readTlv(tbs[idx++].value, 0);
    version = vNode.value[0] + 1;
  }
  const serialHex = BigInt("0x" + Buffer.from(tbs[idx++].value).toString("hex")).toString(16);
  const sigAlg = readChildren(tbs[idx++].value);
  const signature_oid = decodeOid(sigAlg[0]);
  const issuer = decodeName(tbs[idx++]);
  const [nbNode, naNode] = readChildren(tbs[idx++].value);
  const notBefore = decodeTime(nbNode);
  const notAfter = decodeTime(naNode);
  const subject = decodeName(tbs[idx++]);
  idx++; // skip subjectPublicKeyInfo

  const san = { dns: [], ip: [] };
  const extensions = [];
  if (tbs[idx]?.tag === 0xa3) {
    const extSeq = readTlv(tbs[idx].value, 0);
    for (const ext of readChildren(extSeq.value)) {
      const ep = readChildren(ext.value);
      const oid = decodeOid(ep[0]);
      const critical = ep.length === 3 ? ep[1].value[0] !== 0 : false;
      const oct = ep[ep.length - 1];
      if (oid === "2.5.29.17") {
        const sanSeq = readTlv(oct.value, 0);
        for (const gn of readChildren(sanSeq.value)) {
          if (gn.tag === 0x82) san.dns.push(Buffer.from(gn.value).toString("ascii"));
          else if (gn.tag === 0x87 && gn.value.length === 4) {
            san.ip.push(`${gn.value[0]}.${gn.value[1]}.${gn.value[2]}.${gn.value[3]}`);
          }
        }
      }
      extensions.push({ oid, critical, recognized: oid === "2.5.29.17" });
    }
  }

  return {
    version,
    serial_hex: serialHex,
    signature_oid,
    issuer,
    subject,
    not_before: notBefore.iso,
    not_after: notAfter.iso,
    basic_constraints: { present: false, critical: false, ca: false, path_len: null },
    key_usage: [],
    san,
    extensions,
    _meta: { notBeforeMs: notBefore.ms, notAfterMs: notAfter.ms },
  };
}

function matchDns(pattern, host) {
  const p = pattern.toLowerCase();
  const h = host.toLowerCase();
  if (p.startsWith("*.")) return h.endsWith(p.slice(1));
  return p === h;
}

export function evaluateCase(input) {
  const name = input.name || "case";
  let parsed;
  try {
    const raw = input.cert_pem
      ? input.cert_pem.replace(/-----[^-]+-----/g, "").replace(/\s+/g, "")
      : String(input.cert_der_b64 || "").replace(/\s+/g, "");
    parsed = parseCertificate(Buffer.from(raw, "base64"));
  } catch (err) {
    return { name, der_valid: false, allowed: false, error: err?.message || String(err), reasons: ["parse_error"], cert: null };
  }
  const { _meta, ...cert } = parsed;
  const reasons = [];
  if (input.now) {
    const nowMs = Date.parse(input.now);
    if (nowMs < _meta.notBeforeMs) reasons.push("not_yet_valid");
    if (nowMs > _meta.notAfterMs) reasons.push("expired");
  }
  const pol = input.policy || {};
  if (pol.hostname) {
    const list = cert.san.dns.length ? cert.san.dns : (cert.subject.CN ? [cert.subject.CN] : []);
    if (!list.some((pat) => matchDns(pat, pol.hostname))) reasons.push("hostname_mismatch");
  }
  if (pol.ip && !cert.san.ip.includes(pol.ip)) reasons.push("ip_mismatch");
  return { name, der_valid: true, allowed: reasons.length === 0, error: null, reasons, cert };
}
