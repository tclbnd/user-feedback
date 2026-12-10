import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, existsSync, statSync } from 'node:fs';
import { join, resolve, relative, dirname, isAbsolute, posix as pathPosix } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';

/* =========================================================================
 * satguard — 遥感授权策略净化 + 地面站静态分包审计（零第三方依赖，Node 20+）
 * ========================================================================= */

const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const LICENSE_TIERS = new Set(['OPEN_EDU', 'COMMERCIAL', 'EMERGENCY', 'SOVEREIGN', 'INTERNAL']);
const SENSOR_MODES = new Set(['pan-05m', 'multispec-2m', 'sar-xband']);
const STRONG_SRI = { sha256: 32, sha384: 48, sha512: 64 };
const CRED_RE_SOURCE = 'SAT_KEY_[A-Z0-9]{16,}';

const CONTROL_RE = /[\x00-\x1f\x7f]/;
const INVISIBLE_RE = /[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]/;

function isObject(v) {
  return v !== null && typeof v === 'object';
}

function compareStrings(a, b) {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

function compareArrays(a, b) {
  const len = Math.min(a.length, b.length);
  for (let i = 0; i < len; i += 1) {
    const c = compareStrings(String(a[i]), String(b[i]));
    if (c !== 0) return c;
  }
  return a.length - b.length;
}

/* ----------------------- 多层百分号编码/路径穿越 ----------------------- */

function deepPercentDecode(s) {
  let cur = String(s);
  for (let i = 0; i < 32; i += 1) {
    let next;
    try {
      next = decodeURIComponent(cur);
    } catch {
      next = cur.replace(/%([0-9a-fA-F]{2})/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
    }
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function decodedHasTraversal(decoded) {
  const segments = decoded.split(/[\/\\]+/);
  for (const seg of segments) {
    if (seg === '.' || seg === '..') return true;
  }
  return false;
}

function pathTraversalBlocked(rawPath) {
  if (typeof rawPath !== 'string') return true;
  const decoded = deepPercentDecode(rawPath);
  if (decodedHasTraversal(decoded)) return true;
  return false;
}

/** 安全站内路径：单 `/` 开头、无 `//`、无反斜杠/控制/零宽、无多层编码穿越。 */
function isValidStationPath(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (INVISIBLE_RE.test(raw)) return false;
  if (!raw.startsWith('/') || raw.startsWith('//')) return false;
  if (raw.includes('\\') || raw.includes('//')) return false;
  if (pathTraversalBlocked(raw)) return false;
  const decoded = deepPercentDecode(raw);
  if (decoded.includes('\\') || decoded.includes('//')) return false;
  if (INVISIBLE_RE.test(decoded)) return false;
  return true;
}

/* --------------------- 畸形数字 IPv4 规范化与公网判定 --------------------- */

/** 兼容八进制/十六进制/单整数/简写等 inet_aton 变形，返回无符号 32 位整数或 null。 */
function parseFlexIPv4(host) {
  const parts = String(host).split('.');
  if (parts.length < 1 || parts.length > 4) return null;
  const nums = [];
  for (const p of parts) {
    if (p === '') return null;
    let n;
    if (/^0[xX][0-9a-fA-F]+$/.test(p)) n = parseInt(p, 16);
    else if (/^0[0-7]+$/.test(p)) n = parseInt(p, 8);
    else if (/^[0-9]+$/.test(p)) n = parseInt(p, 10);
    else return null;
    if (!Number.isSafeInteger(n) || n < 0 || n > 0xffffffff) return null;
    nums.push(n);
  }
  if (nums.length === 1) return nums[0] >>> 0;
  if (nums.length === 2) {
    if (nums[0] > 0xff || nums[1] > 0xffffff) return null;
    return ((nums[0] << 24) | nums[1]) >>> 0;
  }
  if (nums.length === 3) {
    if (nums[0] > 0xff || nums[1] > 0xff || nums[2] > 0xffff) return null;
    return ((nums[0] << 24) | (nums[1] << 16) | nums[2]) >>> 0;
  }
  if (nums.some((n) => n > 0xff)) return null;
  return ((nums[0] << 24) | (nums[1] << 16) | (nums[2] << 8) | nums[3]) >>> 0;
}

function looksLikeNumericHost(h) {
  const parts = h.split('.');
  return parts.length > 0 && parts.every(
    (p) => /^[0-9]+$/.test(p) || /^0[0-7]+$/.test(p) || /^0[xX][0-9a-fA-F]+$/.test(p),
  );
}

/** 仅当 IPv4 落在公网地址空间时返回 true（私网/回环/链路本地/CGNAT/零/保留/文档段均 false）。 */
function isPublicIPv4(value) {
  if (!Number.isInteger(value)) return false;
  const n = value >>> 0; // 统一为无符号 32 位，避免位运算有符号比较问题
  if ((n & 0xff000000) === 0x00000000) return false; // 0.0.0.0/8 零网段
  if (((n & 0xff000000) >>> 0) === 0x0a000000) return false; // 10.0.0.0/8
  if (((n & 0xfff00000) >>> 0) === 0xac100000) return false; // 172.16.0.0/12
  if (((n & 0xffff0000) >>> 0) === 0xc0a80000) return false; // 192.168.0.0/16
  if (((n & 0xffff0000) >>> 0) === 0xa9fe0000) return false; // 169.254.0.0/16 链路本地
  if (((n & 0xffc00000) >>> 0) === 0x64400000) return false; // 100.64.0.0/10 CGNAT 共享网段
  if (((n & 0xff000000) >>> 0) === 0x7f000000) return false; // 127.0.0.0/8 回环
  if (((n & 0xf0000000) >>> 0) === 0xe0000000) return false; // 224.0.0.0/4 多播
  if (((n & 0xf0000000) >>> 0) === 0xf0000000) return false; // 240.0.0.0/4 保留（含广播）
  if (((n & 0xffffff00) >>> 0) === 0xc0000000) return false; // 192.0.0.0/24
  if (((n & 0xffffff00) >>> 0) === 0xc0000200) return false; // 192.0.2.0/24 文档
  if (((n & 0xffffff00) >>> 0) === 0xc6336400) return false; // 198.51.100.0/24 文档
  if (((n & 0xffffff00) >>> 0) === 0xcb007100) return false; // 203.0.113.0/24 文档
  if (((n & 0xfffe0000) >>> 0) === 0xc6120000) return false; // 198.18.0.0/15 基准测试
  if (((n & 0xffffff00) >>> 0) === 0xc0586300) return false; // 192.88.99.0/24 6to4 中继任播
  return true;
}

/** 解析 IPv6 字面量（支持 `::` 压缩与内嵌 IPv4、zone 剥离），返回 BigInt 或 null。 */
function parseIPv6(raw) {
  let s = String(raw).trim();
  const pct = s.indexOf('%');
  if (pct >= 0) s = s.slice(0, pct);
  const lastColon = s.lastIndexOf(':');
  const tail = s.slice(lastColon + 1);
  if (tail.includes('.')) {
    const n = parseFlexIPv4(tail);
    if (n === null) return null;
    s = `${s.slice(0, lastColon + 1)}${(n >>> 16).toString(16)}:${(n & 0xffff).toString(16)}`;
  }
  let groups;
  const dc = s.indexOf('::');
  if (dc >= 0) {
    if (s.indexOf('::', dc + 2) >= 0) return null;
    const left = s.slice(0, dc).split(':').filter(Boolean);
    const right = s.slice(dc + 2).split(':').filter(Boolean);
    const missing = 8 - left.length - right.length;
    if (missing < 0) return null;
    groups = left.concat(new Array(missing).fill('0'), right);
  } else {
    groups = s.split(':');
  }
  if (groups.length !== 8) return null;
  let addr = 0n;
  for (const g of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null;
    addr = (addr << 16n) | BigInt(parseInt(g, 16));
  }
  return addr;
}

/** IPv6 公网判定：拦截未指定/回环/ULA/链路本地/多播/文档段及各类过渡机制内嵌非公网 IPv4。 */
function isPublicIPv6(addr) {
  if (addr === 0n) return false; // ::
  if (addr === 1n) return false; // ::1
  if ((addr >> 120n) === 0xffn) return false; // ff00::/8 多播
  if ((addr >> 121n) === 0x7en) return false; // fc00::/7 ULA
  if ((addr >> 118n) === 0x3fan) return false; // fe80::/10 链路本地
  if ((addr >> 96n) === 0x20010db8n) return false; // 2001:db8::/32 文档
  if ((addr >> 32n) === 0xffffn) {
    // ::ffff:a.b.c.d 映射
    return isPublicIPv4(Number(addr & 0xffffffffn));
  }
  if ((addr >> 32n) === 0x64ff9b0000000000000000n) {
    // 64:ff9b::/96 知名 NAT64
    return isPublicIPv4(Number(addr & 0xffffffffn));
  }
  if ((addr >> 80n) === 0x64ff9b0001n) return false; // 64:ff9b:1::/48 NAT64 本地专用
  if ((addr >> 112n) === 0x2002n) {
    // 2002::/16 6to4 内嵌 IPv4
    return isPublicIPv4(Number((addr >> 80n) & 0xffffffffn));
  }
  if ((addr >> 96n) === 0x20010000n) {
    // 2001:0000::/32 Teredo：服务器地址与客户端地址均须公网
    const server = Number((addr >> 64n) & 0xffffffffn);
    const client = Number(addr & 0xffffffffn);
    return isPublicIPv4(server) && isPublicIPv4(client);
  }
  return true;
}

const DOMAIN_EXACT_BLOCK = new Set([
  'localhost', 'ip6-localhost', 'ip6-loopback', 'localhost.localdomain', 'broadcasthost',
]);
const DOMAIN_SUFFIX_BLOCK = ['.localhost', '.local', '.internal', '.home.arpa'];

/** 判定 URL host（可为 [IPv6]、变形 IPv4 或域名）是否指向公网目标。 */
function classifyHost(hostRaw) {
  let h = String(hostRaw).trim();
  if (h.startsWith('[')) {
    const end = h.indexOf(']');
    if (end < 0) return false;
    const addr = parseIPv6(h.slice(1, end));
    return addr !== null && isPublicIPv6(addr);
  }
  h = h.replace(/\.$/, '').toLowerCase();
  if (looksLikeNumericHost(h)) {
    const n = parseFlexIPv4(h);
    return n !== null && isPublicIPv4(n);
  }
  if (DOMAIN_EXACT_BLOCK.has(h)) return false;
  for (const suf of DOMAIN_SUFFIX_BLOCK) {
    if (h.endsWith(suf)) return false;
  }
  return true;
}

function extractAuthority(rawUrl) {
  const m = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\/([^/?#\\]*)/.exec(rawUrl);
  return m ? m[1] : null;
}

function extractRawHost(rawUrl) {
  const authority = extractAuthority(rawUrl);
  if (authority === null) return null;
  let a = authority;
  const at = a.lastIndexOf('@');
  if (at >= 0) a = a.slice(at + 1);
  if (a.startsWith('[')) {
    const rb = a.indexOf(']');
    return rb >= 0 ? a.slice(0, rb + 1) : a;
  }
  const colon = a.lastIndexOf(':');
  if (colon >= 0) a = a.slice(0, colon);
  return a;
}

function extractRawPath(rawUrl) {
  const sm = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.exec(rawUrl);
  let rest = sm ? rawUrl.slice(sm[0].length) : rawUrl;
  const am = /^[^/?#\\]*/.exec(rest);
  let after = rest.slice(am[0].length);
  const q = after.search(/[?#]/);
  if (q >= 0) after = after.slice(0, q);
  return after;
}

/** 安全公网 https 链接：保留大写协议；拦凭据/本机内网域名/私网 IP/变形地址/危险 IPv6/穿越。 */
function isValidPublicHttps(raw) {
  if (typeof raw !== 'string' || raw.length === 0) return false;
  if (INVISIBLE_RE.test(raw)) return false;
  let u;
  try {
    u = new URL(raw);
  } catch {
    return false;
  }
  if (u.protocol.toLowerCase() !== 'https:') return false;
  if (u.username !== '' || u.password !== '') return false;
  const authority = extractAuthority(raw);
  if (authority === null || authority.includes('@')) return false;
  if (!classifyHost(u.hostname)) return false;
  const rawHost = extractRawHost(raw);
  if (rawHost === null || !classifyHost(rawHost)) return false;
  if (pathTraversalBlocked(extractRawPath(raw))) return false;
  if (pathTraversalBlocked(u.pathname)) return false;
  return true;
}

/** 三类链接字段统一入口校验。downlink 仅公网 https；quicklook/orbit 兼容站内路径。 */
function isValidLinkField(key, value) {
  if (typeof value !== 'string') return false;
  if (key === 'downlinkNotifyUrl') return isValidPublicHttps(value);
  return isValidStationPath(value) || isValidPublicHttps(value);
}

/* ----------------------- HTML 实体多轮解码 ----------------------- */

const HTML_ENTITIES = {"Aacute":"Á","aacute":"á","Aacute;":"Á","aacute;":"á","Abreve;":"Ă","abreve;":"ă","ac;":"∾","acd;":"∿","acE;":"∾̳","Acirc":"Â","acirc":"â","Acirc;":"Â","acirc;":"â","acute":"´","acute;":"´","Acy;":"А","acy;":"а","AElig":"Æ","aelig":"æ","AElig;":"Æ","aelig;":"æ","af;":"⁡","Afr;":"𝔄","afr;":"𝔞","Agrave":"À","agrave":"à","Agrave;":"À","agrave;":"à","alefsym;":"ℵ","aleph;":"ℵ","Alpha;":"Α","alpha;":"α","Amacr;":"Ā","amacr;":"ā","amalg;":"⨿","AMP":"&","amp":"&","AMP;":"&","amp;":"&","And;":"⩓","and;":"∧","andand;":"⩕","andd;":"⩜","andslope;":"⩘","andv;":"⩚","ang;":"∠","ange;":"⦤","angle;":"∠","angmsd;":"∡","angmsdaa;":"⦨","angmsdab;":"⦩","angmsdac;":"⦪","angmsdad;":"⦫","angmsdae;":"⦬","angmsdaf;":"⦭","angmsdag;":"⦮","angmsdah;":"⦯","angrt;":"∟","angrtvb;":"⊾","angrtvbd;":"⦝","angsph;":"∢","angst;":"Å","angzarr;":"⍼","Aogon;":"Ą","aogon;":"ą","Aopf;":"𝔸","aopf;":"𝕒","ap;":"≈","apacir;":"⩯","apE;":"⩰","ape;":"≊","apid;":"≋","apos;":"'","ApplyFunction;":"⁡","approx;":"≈","approxeq;":"≊","Aring":"Å","aring":"å","Aring;":"Å","aring;":"å","Ascr;":"𝒜","ascr;":"𝒶","Assign;":"≔","ast;":"*","asymp;":"≈","asympeq;":"≍","Atilde":"Ã","atilde":"ã","Atilde;":"Ã","atilde;":"ã","Auml":"Ä","auml":"ä","Auml;":"Ä","auml;":"ä","awconint;":"∳","awint;":"⨑","backcong;":"≌","backepsilon;":"϶","backprime;":"‵","backsim;":"∽","backsimeq;":"⋍","Backslash;":"∖","Barv;":"⫧","barvee;":"⊽","Barwed;":"⌆","barwed;":"⌅","barwedge;":"⌅","bbrk;":"⎵","bbrktbrk;":"⎶","bcong;":"≌","Bcy;":"Б","bcy;":"б","bdquo;":"„","becaus;":"∵","Because;":"∵","because;":"∵","bemptyv;":"⦰","bepsi;":"϶","bernou;":"ℬ","Bernoullis;":"ℬ","Beta;":"Β","beta;":"β","beth;":"ℶ","between;":"≬","Bfr;":"𝔅","bfr;":"𝔟","bigcap;":"⋂","bigcirc;":"◯","bigcup;":"⋃","bigodot;":"⨀","bigoplus;":"⨁","bigotimes;":"⨂","bigsqcup;":"⨆","bigstar;":"★","bigtriangledown;":"▽","bigtriangleup;":"△","biguplus;":"⨄","bigvee;":"⋁","bigwedge;":"⋀","bkarow;":"⤍","blacklozenge;":"⧫","blacksquare;":"▪","blacktriangle;":"▴","blacktriangledown;":"▾","blacktriangleleft;":"◂","blacktriangleright;":"▸","blank;":"␣","blk12;":"▒","blk14;":"░","blk34;":"▓","block;":"█","bne;":"=⃥","bnequiv;":"≡⃥","bNot;":"⫭","bnot;":"⌐","Bopf;":"𝔹","bopf;":"𝕓","bot;":"⊥","bottom;":"⊥","bowtie;":"⋈","boxbox;":"⧉","boxDL;":"╗","boxDl;":"╖","boxdL;":"╕","boxdl;":"┐","boxDR;":"╔","boxDr;":"╓","boxdR;":"╒","boxdr;":"┌","boxH;":"═","boxh;":"─","boxHD;":"╦","boxHd;":"╤","boxhD;":"╥","boxhd;":"┬","boxHU;":"╩","boxHu;":"╧","boxhU;":"╨","boxhu;":"┴","boxminus;":"⊟","boxplus;":"⊞","boxtimes;":"⊠","boxUL;":"╝","boxUl;":"╜","boxuL;":"╛","boxul;":"┘","boxUR;":"╚","boxUr;":"╙","boxuR;":"╘","boxur;":"└","boxV;":"║","boxv;":"│","boxVH;":"╬","boxVh;":"╫","boxvH;":"╪","boxvh;":"┼","boxVL;":"╣","boxVl;":"╢","boxvL;":"╡","boxvl;":"┤","boxVR;":"╠","boxVr;":"╟","boxvR;":"╞","boxvr;":"├","bprime;":"‵","Breve;":"˘","breve;":"˘","brvbar":"¦","brvbar;":"¦","Bscr;":"ℬ","bscr;":"𝒷","bsemi;":"⁏","bsim;":"∽","bsime;":"⋍","bsol;":"\\","bsolb;":"⧅","bsolhsub;":"⟈","bull;":"•","bullet;":"•","bump;":"≎","bumpE;":"⪮","bumpe;":"≏","Bumpeq;":"≎","bumpeq;":"≏","Cacute;":"Ć","cacute;":"ć","Cap;":"⋒","cap;":"∩","capand;":"⩄","capbrcup;":"⩉","capcap;":"⩋","capcup;":"⩇","capdot;":"⩀","CapitalDifferentialD;":"ⅅ","caps;":"∩︀","caret;":"⁁","caron;":"ˇ","Cayleys;":"ℭ","ccaps;":"⩍","Ccaron;":"Č","ccaron;":"č","Ccedil":"Ç","ccedil":"ç","Ccedil;":"Ç","ccedil;":"ç","Ccirc;":"Ĉ","ccirc;":"ĉ","Cconint;":"∰","ccups;":"⩌","ccupssm;":"⩐","Cdot;":"Ċ","cdot;":"ċ","cedil":"¸","cedil;":"¸","Cedilla;":"¸","cemptyv;":"⦲","cent":"¢","cent;":"¢","CenterDot;":"·","centerdot;":"·","Cfr;":"ℭ","cfr;":"𝔠","CHcy;":"Ч","chcy;":"ч","check;":"✓","checkmark;":"✓","Chi;":"Χ","chi;":"χ","cir;":"○","circ;":"ˆ","circeq;":"≗","circlearrowleft;":"↺","circlearrowright;":"↻","circledast;":"⊛","circledcirc;":"⊚","circleddash;":"⊝","CircleDot;":"⊙","circledR;":"®","circledS;":"Ⓢ","CircleMinus;":"⊖","CirclePlus;":"⊕","CircleTimes;":"⊗","cirE;":"⧃","cire;":"≗","cirfnint;":"⨐","cirmid;":"⫯","cirscir;":"⧂","ClockwiseContourIntegral;":"∲","CloseCurlyDoubleQuote;":"”","CloseCurlyQuote;":"’","clubs;":"♣","clubsuit;":"♣","Colon;":"∷","colon;":":","Colone;":"⩴","colone;":"≔","coloneq;":"≔","comma;":",","commat;":"@","comp;":"∁","compfn;":"∘","complement;":"∁","complexes;":"ℂ","cong;":"≅","congdot;":"⩭","Congruent;":"≡","Conint;":"∯","conint;":"∮","ContourIntegral;":"∮","Copf;":"ℂ","copf;":"𝕔","coprod;":"∐","Coproduct;":"∐","COPY":"©","copy":"©","COPY;":"©","copy;":"©","copysr;":"℗","CounterClockwiseContourIntegral;":"∳","crarr;":"↵","Cross;":"⨯","cross;":"✗","Cscr;":"𝒞","cscr;":"𝒸","csub;":"⫏","csube;":"⫑","csup;":"⫐","csupe;":"⫒","ctdot;":"⋯","cudarrl;":"⤸","cudarrr;":"⤵","cuepr;":"⋞","cuesc;":"⋟","cularr;":"↶","cularrp;":"⤽","Cup;":"⋓","cup;":"∪","cupbrcap;":"⩈","CupCap;":"≍","cupcap;":"⩆","cupcup;":"⩊","cupdot;":"⊍","cupor;":"⩅","cups;":"∪︀","curarr;":"↷","curarrm;":"⤼","curlyeqprec;":"⋞","curlyeqsucc;":"⋟","curlyvee;":"⋎","curlywedge;":"⋏","curren":"¤","curren;":"¤","curvearrowleft;":"↶","curvearrowright;":"↷","cuvee;":"⋎","cuwed;":"⋏","cwconint;":"∲","cwint;":"∱","cylcty;":"⌭","Dagger;":"‡","dagger;":"†","daleth;":"ℸ","Darr;":"↡","dArr;":"⇓","darr;":"↓","dash;":"‐","Dashv;":"⫤","dashv;":"⊣","dbkarow;":"⤏","dblac;":"˝","Dcaron;":"Ď","dcaron;":"ď","Dcy;":"Д","dcy;":"д","DD;":"ⅅ","dd;":"ⅆ","ddagger;":"‡","ddarr;":"⇊","DDotrahd;":"⤑","ddotseq;":"⩷","deg":"°","deg;":"°","Del;":"∇","Delta;":"Δ","delta;":"δ","demptyv;":"⦱","dfisht;":"⥿","Dfr;":"𝔇","dfr;":"𝔡","dHar;":"⥥","dharl;":"⇃","dharr;":"⇂","DiacriticalAcute;":"´","DiacriticalDot;":"˙","DiacriticalDoubleAcute;":"˝","DiacriticalGrave;":"`","DiacriticalTilde;":"˜","diam;":"⋄","Diamond;":"⋄","diamond;":"⋄","diamondsuit;":"♦","diams;":"♦","die;":"¨","DifferentialD;":"ⅆ","digamma;":"ϝ","disin;":"⋲","div;":"÷","divide":"÷","divide;":"÷","divideontimes;":"⋇","divonx;":"⋇","DJcy;":"Ђ","djcy;":"ђ","dlcorn;":"⌞","dlcrop;":"⌍","dollar;":"$","Dopf;":"𝔻","dopf;":"𝕕","Dot;":"¨","dot;":"˙","DotDot;":"⃜","doteq;":"≐","doteqdot;":"≑","DotEqual;":"≐","dotminus;":"∸","dotplus;":"∔","dotsquare;":"⊡","doublebarwedge;":"⌆","DoubleContourIntegral;":"∯","DoubleDot;":"¨","DoubleDownArrow;":"⇓","DoubleLeftArrow;":"⇐","DoubleLeftRightArrow;":"⇔","DoubleLeftTee;":"⫤","DoubleLongLeftArrow;":"⟸","DoubleLongLeftRightArrow;":"⟺","DoubleLongRightArrow;":"⟹","DoubleRightArrow;":"⇒","DoubleRightTee;":"⊨","DoubleUpArrow;":"⇑","DoubleUpDownArrow;":"⇕","DoubleVerticalBar;":"∥","DownArrow;":"↓","Downarrow;":"⇓","downarrow;":"↓","DownArrowBar;":"⤓","DownArrowUpArrow;":"⇵","DownBreve;":"̑","downdownarrows;":"⇊","downharpoonleft;":"⇃","downharpoonright;":"⇂","DownLeftRightVector;":"⥐","DownLeftTeeVector;":"⥞","DownLeftVector;":"↽","DownLeftVectorBar;":"⥖","DownRightTeeVector;":"⥟","DownRightVector;":"⇁","DownRightVectorBar;":"⥗","DownTee;":"⊤","DownTeeArrow;":"↧","drbkarow;":"⤐","drcorn;":"⌟","drcrop;":"⌌","Dscr;":"𝒟","dscr;":"𝒹","DScy;":"Ѕ","dscy;":"ѕ","dsol;":"⧶","Dstrok;":"Đ","dstrok;":"đ","dtdot;":"⋱","dtri;":"▿","dtrif;":"▾","duarr;":"⇵","duhar;":"⥯","dwangle;":"⦦","DZcy;":"Џ","dzcy;":"џ","dzigrarr;":"⟿","Eacute":"É","eacute":"é","Eacute;":"É","eacute;":"é","easter;":"⩮","Ecaron;":"Ě","ecaron;":"ě","ecir;":"≖","Ecirc":"Ê","ecirc":"ê","Ecirc;":"Ê","ecirc;":"ê","ecolon;":"≕","Ecy;":"Э","ecy;":"э","eDDot;":"⩷","Edot;":"Ė","eDot;":"≑","edot;":"ė","ee;":"ⅇ","efDot;":"≒","Efr;":"𝔈","efr;":"𝔢","eg;":"⪚","Egrave":"È","egrave":"è","Egrave;":"È","egrave;":"è","egs;":"⪖","egsdot;":"⪘","el;":"⪙","Element;":"∈","elinters;":"⏧","ell;":"ℓ","els;":"⪕","elsdot;":"⪗","Emacr;":"Ē","emacr;":"ē","empty;":"∅","emptyset;":"∅","EmptySmallSquare;":"◻","emptyv;":"∅","EmptyVerySmallSquare;":"▫","emsp13;":" ","emsp14;":" ","emsp;":" ","ENG;":"Ŋ","eng;":"ŋ","ensp;":" ","Eogon;":"Ę","eogon;":"ę","Eopf;":"𝔼","eopf;":"𝕖","epar;":"⋕","eparsl;":"⧣","eplus;":"⩱","epsi;":"ε","Epsilon;":"Ε","epsilon;":"ε","epsiv;":"ϵ","eqcirc;":"≖","eqcolon;":"≕","eqsim;":"≂","eqslantgtr;":"⪖","eqslantless;":"⪕","Equal;":"⩵","equals;":"=","EqualTilde;":"≂","equest;":"≟","Equilibrium;":"⇌","equiv;":"≡","equivDD;":"⩸","eqvparsl;":"⧥","erarr;":"⥱","erDot;":"≓","Escr;":"ℰ","escr;":"ℯ","esdot;":"≐","Esim;":"⩳","esim;":"≂","Eta;":"Η","eta;":"η","ETH":"Ð","eth":"ð","ETH;":"Ð","eth;":"ð","Euml":"Ë","euml":"ë","Euml;":"Ë","euml;":"ë","euro;":"€","excl;":"!","exist;":"∃","Exists;":"∃","expectation;":"ℰ","ExponentialE;":"ⅇ","exponentiale;":"ⅇ","fallingdotseq;":"≒","Fcy;":"Ф","fcy;":"ф","female;":"♀","ffilig;":"ﬃ","fflig;":"ﬀ","ffllig;":"ﬄ","Ffr;":"𝔉","ffr;":"𝔣","filig;":"ﬁ","FilledSmallSquare;":"◼","FilledVerySmallSquare;":"▪","fjlig;":"fj","flat;":"♭","fllig;":"ﬂ","fltns;":"▱","fnof;":"ƒ","Fopf;":"𝔽","fopf;":"𝕗","ForAll;":"∀","forall;":"∀","fork;":"⋔","forkv;":"⫙","Fouriertrf;":"ℱ","fpartint;":"⨍","frac12":"½","frac12;":"½","frac13;":"⅓","frac14":"¼","frac14;":"¼","frac15;":"⅕","frac16;":"⅙","frac18;":"⅛","frac23;":"⅔","frac25;":"⅖","frac34":"¾","frac34;":"¾","frac35;":"⅗","frac38;":"⅜","frac45;":"⅘","frac56;":"⅚","frac58;":"⅝","frac78;":"⅞","frasl;":"⁄","frown;":"⌢","Fscr;":"ℱ","fscr;":"𝒻","gacute;":"ǵ","Gamma;":"Γ","gamma;":"γ","Gammad;":"Ϝ","gammad;":"ϝ","gap;":"⪆","Gbreve;":"Ğ","gbreve;":"ğ","Gcedil;":"Ģ","Gcirc;":"Ĝ","gcirc;":"ĝ","Gcy;":"Г","gcy;":"г","Gdot;":"Ġ","gdot;":"ġ","gE;":"≧","ge;":"≥","gEl;":"⪌","gel;":"⋛","geq;":"≥","geqq;":"≧","geqslant;":"⩾","ges;":"⩾","gescc;":"⪩","gesdot;":"⪀","gesdoto;":"⪂","gesdotol;":"⪄","gesl;":"⋛︀","gesles;":"⪔","Gfr;":"𝔊","gfr;":"𝔤","Gg;":"⋙","gg;":"≫","ggg;":"⋙","gimel;":"ℷ","GJcy;":"Ѓ","gjcy;":"ѓ","gl;":"≷","gla;":"⪥","glE;":"⪒","glj;":"⪤","gnap;":"⪊","gnapprox;":"⪊","gnE;":"≩","gne;":"⪈","gneq;":"⪈","gneqq;":"≩","gnsim;":"⋧","Gopf;":"𝔾","gopf;":"𝕘","grave;":"`","GreaterEqual;":"≥","GreaterEqualLess;":"⋛","GreaterFullEqual;":"≧","GreaterGreater;":"⪢","GreaterLess;":"≷","GreaterSlantEqual;":"⩾","GreaterTilde;":"≳","Gscr;":"𝒢","gscr;":"ℊ","gsim;":"≳","gsime;":"⪎","gsiml;":"⪐","GT":">","gt":">","GT;":">","Gt;":"≫","gt;":">","gtcc;":"⪧","gtcir;":"⩺","gtdot;":"⋗","gtlPar;":"⦕","gtquest;":"⩼","gtrapprox;":"⪆","gtrarr;":"⥸","gtrdot;":"⋗","gtreqless;":"⋛","gtreqqless;":"⪌","gtrless;":"≷","gtrsim;":"≳","gvertneqq;":"≩︀","gvnE;":"≩︀","Hacek;":"ˇ","hairsp;":" ","half;":"½","hamilt;":"ℋ","HARDcy;":"Ъ","hardcy;":"ъ","hArr;":"⇔","harr;":"↔","harrcir;":"⥈","harrw;":"↭","Hat;":"^","hbar;":"ℏ","Hcirc;":"Ĥ","hcirc;":"ĥ","hearts;":"♥","heartsuit;":"♥","hellip;":"…","hercon;":"⊹","Hfr;":"ℌ","hfr;":"𝔥","HilbertSpace;":"ℋ","hksearow;":"⤥","hkswarow;":"⤦","hoarr;":"⇿","homtht;":"∻","hookleftarrow;":"↩","hookrightarrow;":"↪","Hopf;":"ℍ","hopf;":"𝕙","horbar;":"―","HorizontalLine;":"─","Hscr;":"ℋ","hscr;":"𝒽","hslash;":"ℏ","Hstrok;":"Ħ","hstrok;":"ħ","HumpDownHump;":"≎","HumpEqual;":"≏","hybull;":"⁃","hyphen;":"‐","Iacute":"Í","iacute":"í","Iacute;":"Í","iacute;":"í","ic;":"⁣","Icirc":"Î","icirc":"î","Icirc;":"Î","icirc;":"î","Icy;":"И","icy;":"и","Idot;":"İ","IEcy;":"Е","iecy;":"е","iexcl":"¡","iexcl;":"¡","iff;":"⇔","Ifr;":"ℑ","ifr;":"𝔦","Igrave":"Ì","igrave":"ì","Igrave;":"Ì","igrave;":"ì","ii;":"ⅈ","iiiint;":"⨌","iiint;":"∭","iinfin;":"⧜","iiota;":"℩","IJlig;":"Ĳ","ijlig;":"ĳ","Im;":"ℑ","Imacr;":"Ī","imacr;":"ī","image;":"ℑ","ImaginaryI;":"ⅈ","imagline;":"ℐ","imagpart;":"ℑ","imath;":"ı","imof;":"⊷","imped;":"Ƶ","Implies;":"⇒","in;":"∈","incare;":"℅","infin;":"∞","infintie;":"⧝","inodot;":"ı","Int;":"∬","int;":"∫","intcal;":"⊺","integers;":"ℤ","Integral;":"∫","intercal;":"⊺","Intersection;":"⋂","intlarhk;":"⨗","intprod;":"⨼","InvisibleComma;":"⁣","InvisibleTimes;":"⁢","IOcy;":"Ё","iocy;":"ё","Iogon;":"Į","iogon;":"į","Iopf;":"𝕀","iopf;":"𝕚","Iota;":"Ι","iota;":"ι","iprod;":"⨼","iquest":"¿","iquest;":"¿","Iscr;":"ℐ","iscr;":"𝒾","isin;":"∈","isindot;":"⋵","isinE;":"⋹","isins;":"⋴","isinsv;":"⋳","isinv;":"∈","it;":"⁢","Itilde;":"Ĩ","itilde;":"ĩ","Iukcy;":"І","iukcy;":"і","Iuml":"Ï","iuml":"ï","Iuml;":"Ï","iuml;":"ï","Jcirc;":"Ĵ","jcirc;":"ĵ","Jcy;":"Й","jcy;":"й","Jfr;":"𝔍","jfr;":"𝔧","jmath;":"ȷ","Jopf;":"𝕁","jopf;":"𝕛","Jscr;":"𝒥","jscr;":"𝒿","Jsercy;":"Ј","jsercy;":"ј","Jukcy;":"Є","jukcy;":"є","Kappa;":"Κ","kappa;":"κ","kappav;":"ϰ","Kcedil;":"Ķ","kcedil;":"ķ","Kcy;":"К","kcy;":"к","Kfr;":"𝔎","kfr;":"𝔨","kgreen;":"ĸ","KHcy;":"Х","khcy;":"х","KJcy;":"Ќ","kjcy;":"ќ","Kopf;":"𝕂","kopf;":"𝕜","Kscr;":"𝒦","kscr;":"𝓀","lAarr;":"⇚","Lacute;":"Ĺ","lacute;":"ĺ","laemptyv;":"⦴","lagran;":"ℒ","Lambda;":"Λ","lambda;":"λ","Lang;":"⟪","lang;":"⟨","langd;":"⦑","langle;":"⟨","lap;":"⪅","Laplacetrf;":"ℒ","laquo":"«","laquo;":"«","Larr;":"↞","lArr;":"⇐","larr;":"←","larrb;":"⇤","larrbfs;":"⤟","larrfs;":"⤝","larrhk;":"↩","larrlp;":"↫","larrpl;":"⤹","larrsim;":"⥳","larrtl;":"↢","lat;":"⪫","lAtail;":"⤛","latail;":"⤙","late;":"⪭","lates;":"⪭︀","lBarr;":"⤎","lbarr;":"⤌","lbbrk;":"❲","lbrace;":"{","lbrack;":"[","lbrke;":"⦋","lbrksld;":"⦏","lbrkslu;":"⦍","Lcaron;":"Ľ","lcaron;":"ľ","Lcedil;":"Ļ","lcedil;":"ļ","lceil;":"⌈","lcub;":"{","Lcy;":"Л","lcy;":"л","ldca;":"⤶","ldquo;":"“","ldquor;":"„","ldrdhar;":"⥧","ldrushar;":"⥋","ldsh;":"↲","lE;":"≦","le;":"≤","LeftAngleBracket;":"⟨","LeftArrow;":"←","Leftarrow;":"⇐","leftarrow;":"←","LeftArrowBar;":"⇤","LeftArrowRightArrow;":"⇆","leftarrowtail;":"↢","LeftCeiling;":"⌈","LeftDoubleBracket;":"⟦","LeftDownTeeVector;":"⥡","LeftDownVector;":"⇃","LeftDownVectorBar;":"⥙","LeftFloor;":"⌊","leftharpoondown;":"↽","leftharpoonup;":"↼","leftleftarrows;":"⇇","LeftRightArrow;":"↔","Leftrightarrow;":"⇔","leftrightarrow;":"↔","leftrightarrows;":"⇆","leftrightharpoons;":"⇋","leftrightsquigarrow;":"↭","LeftRightVector;":"⥎","LeftTee;":"⊣","LeftTeeArrow;":"↤","LeftTeeVector;":"⥚","leftthreetimes;":"⋋","LeftTriangle;":"⊲","LeftTriangleBar;":"⧏","LeftTriangleEqual;":"⊴","LeftUpDownVector;":"⥑","LeftUpTeeVector;":"⥠","LeftUpVector;":"↿","LeftUpVectorBar;":"⥘","LeftVector;":"↼","LeftVectorBar;":"⥒","lEg;":"⪋","leg;":"⋚","leq;":"≤","leqq;":"≦","leqslant;":"⩽","les;":"⩽","lescc;":"⪨","lesdot;":"⩿","lesdoto;":"⪁","lesdotor;":"⪃","lesg;":"⋚︀","lesges;":"⪓","lessapprox;":"⪅","lessdot;":"⋖","lesseqgtr;":"⋚","lesseqqgtr;":"⪋","LessEqualGreater;":"⋚","LessFullEqual;":"≦","LessGreater;":"≶","lessgtr;":"≶","LessLess;":"⪡","lesssim;":"≲","LessSlantEqual;":"⩽","LessTilde;":"≲","lfisht;":"⥼","lfloor;":"⌊","Lfr;":"𝔏","lfr;":"𝔩","lg;":"≶","lgE;":"⪑","lHar;":"⥢","lhard;":"↽","lharu;":"↼","lharul;":"⥪","lhblk;":"▄","LJcy;":"Љ","ljcy;":"љ","Ll;":"⋘","ll;":"≪","llarr;":"⇇","llcorner;":"⌞","Lleftarrow;":"⇚","llhard;":"⥫","lltri;":"◺","Lmidot;":"Ŀ","lmidot;":"ŀ","lmoust;":"⎰","lmoustache;":"⎰","lnap;":"⪉","lnapprox;":"⪉","lnE;":"≨","lne;":"⪇","lneq;":"⪇","lneqq;":"≨","lnsim;":"⋦","loang;":"⟬","loarr;":"⇽","lobrk;":"⟦","LongLeftArrow;":"⟵","Longleftarrow;":"⟸","longleftarrow;":"⟵","LongLeftRightArrow;":"⟷","Longleftrightarrow;":"⟺","longleftrightarrow;":"⟷","longmapsto;":"⟼","LongRightArrow;":"⟶","Longrightarrow;":"⟹","longrightarrow;":"⟶","looparrowleft;":"↫","looparrowright;":"↬","lopar;":"⦅","Lopf;":"𝕃","lopf;":"𝕝","loplus;":"⨭","lotimes;":"⨴","lowast;":"∗","lowbar;":"_","LowerLeftArrow;":"↙","LowerRightArrow;":"↘","loz;":"◊","lozenge;":"◊","lozf;":"⧫","lpar;":"(","lparlt;":"⦓","lrarr;":"⇆","lrcorner;":"⌟","lrhar;":"⇋","lrhard;":"⥭","lrm;":"‎","lrtri;":"⊿","lsaquo;":"‹","Lscr;":"ℒ","lscr;":"𝓁","Lsh;":"↰","lsh;":"↰","lsim;":"≲","lsime;":"⪍","lsimg;":"⪏","lsqb;":"[","lsquo;":"‘","lsquor;":"‚","Lstrok;":"Ł","lstrok;":"ł","LT":"<","lt":"<","LT;":"<","Lt;":"≪","lt;":"<","ltcc;":"⪦","ltcir;":"⩹","ltdot;":"⋖","lthree;":"⋋","ltimes;":"⋉","ltlarr;":"⥶","ltquest;":"⩻","ltri;":"◃","ltrie;":"⊴","ltrif;":"◂","ltrPar;":"⦖","lurdshar;":"⥊","luruhar;":"⥦","lvertneqq;":"≨︀","lvnE;":"≨︀","macr":"¯","macr;":"¯","male;":"♂","malt;":"✠","maltese;":"✠","Map;":"⤅","map;":"↦","mapsto;":"↦","mapstodown;":"↧","mapstoleft;":"↤","mapstoup;":"↥","marker;":"▮","mcomma;":"⨩","Mcy;":"М","mcy;":"м","mdash;":"—","mDDot;":"∺","measuredangle;":"∡","MediumSpace;":" ","Mellintrf;":"ℳ","Mfr;":"𝔐","mfr;":"𝔪","mho;":"℧","micro":"µ","micro;":"µ","mid;":"∣","midast;":"*","midcir;":"⫰","middot":"·","middot;":"·","minus;":"−","minusb;":"⊟","minusd;":"∸","minusdu;":"⨪","MinusPlus;":"∓","mlcp;":"⫛","mldr;":"…","mnplus;":"∓","models;":"⊧","Mopf;":"𝕄","mopf;":"𝕞","mp;":"∓","Mscr;":"ℳ","mscr;":"𝓂","mstpos;":"∾","Mu;":"Μ","mu;":"μ","multimap;":"⊸","mumap;":"⊸","nabla;":"∇","Nacute;":"Ń","nacute;":"ń","nang;":"∠⃒","nap;":"≉","napE;":"⩰̸","napid;":"≋̸","napos;":"ŉ","napprox;":"≉","natur;":"♮","natural;":"♮","naturals;":"ℕ","nbsp":" ","nbsp;":" ","nbump;":"≎̸","nbumpe;":"≏̸","ncap;":"⩃","Ncaron;":"Ň","ncaron;":"ň","Ncedil;":"Ņ","ncedil;":"ņ","ncong;":"≇","ncongdot;":"⩭̸","ncup;":"⩂","Ncy;":"Н","ncy;":"н","ndash;":"–","ne;":"≠","nearhk;":"⤤","neArr;":"⇗","nearr;":"↗","nearrow;":"↗","nedot;":"≐̸","NegativeMediumSpace;":"​","NegativeThickSpace;":"​","NegativeThinSpace;":"​","NegativeVeryThinSpace;":"​","nequiv;":"≢","nesear;":"⤨","nesim;":"≂̸","NestedGreaterGreater;":"≫","NestedLessLess;":"≪","NewLine;":"\n","nexist;":"∄","nexists;":"∄","Nfr;":"𝔑","nfr;":"𝔫","ngE;":"≧̸","nge;":"≱","ngeq;":"≱","ngeqq;":"≧̸","ngeqslant;":"⩾̸","nges;":"⩾̸","nGg;":"⋙̸","ngsim;":"≵","nGt;":"≫⃒","ngt;":"≯","ngtr;":"≯","nGtv;":"≫̸","nhArr;":"⇎","nharr;":"↮","nhpar;":"⫲","ni;":"∋","nis;":"⋼","nisd;":"⋺","niv;":"∋","NJcy;":"Њ","njcy;":"њ","nlArr;":"⇍","nlarr;":"↚","nldr;":"‥","nlE;":"≦̸","nle;":"≰","nLeftarrow;":"⇍","nleftarrow;":"↚","nLeftrightarrow;":"⇎","nleftrightarrow;":"↮","nleq;":"≰","nleqq;":"≦̸","nleqslant;":"⩽̸","nles;":"⩽̸","nless;":"≮","nLl;":"⋘̸","nlsim;":"≴","nLt;":"≪⃒","nlt;":"≮","nltri;":"⋪","nltrie;":"⋬","nLtv;":"≪̸","nmid;":"∤","NoBreak;":"⁠","NonBreakingSpace;":" ","Nopf;":"ℕ","nopf;":"𝕟","not":"¬","Not;":"⫬","not;":"¬","NotCongruent;":"≢","NotCupCap;":"≭","NotDoubleVerticalBar;":"∦","NotElement;":"∉","NotEqual;":"≠","NotEqualTilde;":"≂̸","NotExists;":"∄","NotGreater;":"≯","NotGreaterEqual;":"≱","NotGreaterFullEqual;":"≧̸","NotGreaterGreater;":"≫̸","NotGreaterLess;":"≹","NotGreaterSlantEqual;":"⩾̸","NotGreaterTilde;":"≵","NotHumpDownHump;":"≎̸","NotHumpEqual;":"≏̸","notin;":"∉","notindot;":"⋵̸","notinE;":"⋹̸","notinva;":"∉","notinvb;":"⋷","notinvc;":"⋶","NotLeftTriangle;":"⋪","NotLeftTriangleBar;":"⧏̸","NotLeftTriangleEqual;":"⋬","NotLess;":"≮","NotLessEqual;":"≰","NotLessGreater;":"≸","NotLessLess;":"≪̸","NotLessSlantEqual;":"⩽̸","NotLessTilde;":"≴","NotNestedGreaterGreater;":"⪢̸","NotNestedLessLess;":"⪡̸","notni;":"∌","notniva;":"∌","notnivb;":"⋾","notnivc;":"⋽","NotPrecedes;":"⊀","NotPrecedesEqual;":"⪯̸","NotPrecedesSlantEqual;":"⋠","NotReverseElement;":"∌","NotRightTriangle;":"⋫","NotRightTriangleBar;":"⧐̸","NotRightTriangleEqual;":"⋭","NotSquareSubset;":"⊏̸","NotSquareSubsetEqual;":"⋢","NotSquareSuperset;":"⊐̸","NotSquareSupersetEqual;":"⋣","NotSubset;":"⊂⃒","NotSubsetEqual;":"⊈","NotSucceeds;":"⊁","NotSucceedsEqual;":"⪰̸","NotSucceedsSlantEqual;":"⋡","NotSucceedsTilde;":"≿̸","NotSuperset;":"⊃⃒","NotSupersetEqual;":"⊉","NotTilde;":"≁","NotTildeEqual;":"≄","NotTildeFullEqual;":"≇","NotTildeTilde;":"≉","NotVerticalBar;":"∤","npar;":"∦","nparallel;":"∦","nparsl;":"⫽⃥","npart;":"∂̸","npolint;":"⨔","npr;":"⊀","nprcue;":"⋠","npre;":"⪯̸","nprec;":"⊀","npreceq;":"⪯̸","nrArr;":"⇏","nrarr;":"↛","nrarrc;":"⤳̸","nrarrw;":"↝̸","nRightarrow;":"⇏","nrightarrow;":"↛","nrtri;":"⋫","nrtrie;":"⋭","nsc;":"⊁","nsccue;":"⋡","nsce;":"⪰̸","Nscr;":"𝒩","nscr;":"𝓃","nshortmid;":"∤","nshortparallel;":"∦","nsim;":"≁","nsime;":"≄","nsimeq;":"≄","nsmid;":"∤","nspar;":"∦","nsqsube;":"⋢","nsqsupe;":"⋣","nsub;":"⊄","nsubE;":"⫅̸","nsube;":"⊈","nsubset;":"⊂⃒","nsubseteq;":"⊈","nsubseteqq;":"⫅̸","nsucc;":"⊁","nsucceq;":"⪰̸","nsup;":"⊅","nsupE;":"⫆̸","nsupe;":"⊉","nsupset;":"⊃⃒","nsupseteq;":"⊉","nsupseteqq;":"⫆̸","ntgl;":"≹","Ntilde":"Ñ","ntilde":"ñ","Ntilde;":"Ñ","ntilde;":"ñ","ntlg;":"≸","ntriangleleft;":"⋪","ntrianglelefteq;":"⋬","ntriangleright;":"⋫","ntrianglerighteq;":"⋭","Nu;":"Ν","nu;":"ν","num;":"#","numero;":"№","numsp;":" ","nvap;":"≍⃒","nVDash;":"⊯","nVdash;":"⊮","nvDash;":"⊭","nvdash;":"⊬","nvge;":"≥⃒","nvgt;":">⃒","nvHarr;":"⤄","nvinfin;":"⧞","nvlArr;":"⤂","nvle;":"≤⃒","nvlt;":"<⃒","nvltrie;":"⊴⃒","nvrArr;":"⤃","nvrtrie;":"⊵⃒","nvsim;":"∼⃒","nwarhk;":"⤣","nwArr;":"⇖","nwarr;":"↖","nwarrow;":"↖","nwnear;":"⤧","Oacute":"Ó","oacute":"ó","Oacute;":"Ó","oacute;":"ó","oast;":"⊛","ocir;":"⊚","Ocirc":"Ô","ocirc":"ô","Ocirc;":"Ô","ocirc;":"ô","Ocy;":"О","ocy;":"о","odash;":"⊝","Odblac;":"Ő","odblac;":"ő","odiv;":"⨸","odot;":"⊙","odsold;":"⦼","OElig;":"Œ","oelig;":"œ","ofcir;":"⦿","Ofr;":"𝔒","ofr;":"𝔬","ogon;":"˛","Ograve":"Ò","ograve":"ò","Ograve;":"Ò","ograve;":"ò","ogt;":"⧁","ohbar;":"⦵","ohm;":"Ω","oint;":"∮","olarr;":"↺","olcir;":"⦾","olcross;":"⦻","oline;":"‾","olt;":"⧀","Omacr;":"Ō","omacr;":"ō","Omega;":"Ω","omega;":"ω","Omicron;":"Ο","omicron;":"ο","omid;":"⦶","ominus;":"⊖","Oopf;":"𝕆","oopf;":"𝕠","opar;":"⦷","OpenCurlyDoubleQuote;":"“","OpenCurlyQuote;":"‘","operp;":"⦹","oplus;":"⊕","Or;":"⩔","or;":"∨","orarr;":"↻","ord;":"⩝","order;":"ℴ","orderof;":"ℴ","ordf":"ª","ordf;":"ª","ordm":"º","ordm;":"º","origof;":"⊶","oror;":"⩖","orslope;":"⩗","orv;":"⩛","oS;":"Ⓢ","Oscr;":"𝒪","oscr;":"ℴ","Oslash":"Ø","oslash":"ø","Oslash;":"Ø","oslash;":"ø","osol;":"⊘","Otilde":"Õ","otilde":"õ","Otilde;":"Õ","otilde;":"õ","Otimes;":"⨷","otimes;":"⊗","otimesas;":"⨶","Ouml":"Ö","ouml":"ö","Ouml;":"Ö","ouml;":"ö","ovbar;":"⌽","OverBar;":"‾","OverBrace;":"⏞","OverBracket;":"⎴","OverParenthesis;":"⏜","par;":"∥","para":"¶","para;":"¶","parallel;":"∥","parsim;":"⫳","parsl;":"⫽","part;":"∂","PartialD;":"∂","Pcy;":"П","pcy;":"п","percnt;":"%","period;":".","permil;":"‰","perp;":"⊥","pertenk;":"‱","Pfr;":"𝔓","pfr;":"𝔭","Phi;":"Φ","phi;":"φ","phiv;":"ϕ","phmmat;":"ℳ","phone;":"☎","Pi;":"Π","pi;":"π","pitchfork;":"⋔","piv;":"ϖ","planck;":"ℏ","planckh;":"ℎ","plankv;":"ℏ","plus;":"+","plusacir;":"⨣","plusb;":"⊞","pluscir;":"⨢","plusdo;":"∔","plusdu;":"⨥","pluse;":"⩲","PlusMinus;":"±","plusmn":"±","plusmn;":"±","plussim;":"⨦","plustwo;":"⨧","pm;":"±","Poincareplane;":"ℌ","pointint;":"⨕","Popf;":"ℙ","popf;":"𝕡","pound":"£","pound;":"£","Pr;":"⪻","pr;":"≺","prap;":"⪷","prcue;":"≼","prE;":"⪳","pre;":"⪯","prec;":"≺","precapprox;":"⪷","preccurlyeq;":"≼","Precedes;":"≺","PrecedesEqual;":"⪯","PrecedesSlantEqual;":"≼","PrecedesTilde;":"≾","preceq;":"⪯","precnapprox;":"⪹","precneqq;":"⪵","precnsim;":"⋨","precsim;":"≾","Prime;":"″","prime;":"′","primes;":"ℙ","prnap;":"⪹","prnE;":"⪵","prnsim;":"⋨","prod;":"∏","Product;":"∏","profalar;":"⌮","profline;":"⌒","profsurf;":"⌓","prop;":"∝","Proportion;":"∷","Proportional;":"∝","propto;":"∝","prsim;":"≾","prurel;":"⊰","Pscr;":"𝒫","pscr;":"𝓅","Psi;":"Ψ","psi;":"ψ","puncsp;":" ","Qfr;":"𝔔","qfr;":"𝔮","qint;":"⨌","Qopf;":"ℚ","qopf;":"𝕢","qprime;":"⁗","Qscr;":"𝒬","qscr;":"𝓆","quaternions;":"ℍ","quatint;":"⨖","quest;":"?","questeq;":"≟","QUOT":"\"","quot":"\"","QUOT;":"\"","quot;":"\"","rAarr;":"⇛","race;":"∽̱","Racute;":"Ŕ","racute;":"ŕ","radic;":"√","raemptyv;":"⦳","Rang;":"⟫","rang;":"⟩","rangd;":"⦒","range;":"⦥","rangle;":"⟩","raquo":"»","raquo;":"»","Rarr;":"↠","rArr;":"⇒","rarr;":"→","rarrap;":"⥵","rarrb;":"⇥","rarrbfs;":"⤠","rarrc;":"⤳","rarrfs;":"⤞","rarrhk;":"↪","rarrlp;":"↬","rarrpl;":"⥅","rarrsim;":"⥴","Rarrtl;":"⤖","rarrtl;":"↣","rarrw;":"↝","rAtail;":"⤜","ratail;":"⤚","ratio;":"∶","rationals;":"ℚ","RBarr;":"⤐","rBarr;":"⤏","rbarr;":"⤍","rbbrk;":"❳","rbrace;":"}","rbrack;":"]","rbrke;":"⦌","rbrksld;":"⦎","rbrkslu;":"⦐","Rcaron;":"Ř","rcaron;":"ř","Rcedil;":"Ŗ","rcedil;":"ŗ","rceil;":"⌉","rcub;":"}","Rcy;":"Р","rcy;":"р","rdca;":"⤷","rdldhar;":"⥩","rdquo;":"”","rdquor;":"”","rdsh;":"↳","Re;":"ℜ","real;":"ℜ","realine;":"ℛ","realpart;":"ℜ","reals;":"ℝ","rect;":"▭","REG":"®","reg":"®","REG;":"®","reg;":"®","ReverseElement;":"∋","ReverseEquilibrium;":"⇋","ReverseUpEquilibrium;":"⥯","rfisht;":"⥽","rfloor;":"⌋","Rfr;":"ℜ","rfr;":"𝔯","rHar;":"⥤","rhard;":"⇁","rharu;":"⇀","rharul;":"⥬","Rho;":"Ρ","rho;":"ρ","rhov;":"ϱ","RightAngleBracket;":"⟩","RightArrow;":"→","Rightarrow;":"⇒","rightarrow;":"→","RightArrowBar;":"⇥","RightArrowLeftArrow;":"⇄","rightarrowtail;":"↣","RightCeiling;":"⌉","RightDoubleBracket;":"⟧","RightDownTeeVector;":"⥝","RightDownVector;":"⇂","RightDownVectorBar;":"⥕","RightFloor;":"⌋","rightharpoondown;":"⇁","rightharpoonup;":"⇀","rightleftarrows;":"⇄","rightleftharpoons;":"⇌","rightrightarrows;":"⇉","rightsquigarrow;":"↝","RightTee;":"⊢","RightTeeArrow;":"↦","RightTeeVector;":"⥛","rightthreetimes;":"⋌","RightTriangle;":"⊳","RightTriangleBar;":"⧐","RightTriangleEqual;":"⊵","RightUpDownVector;":"⥏","RightUpTeeVector;":"⥜","RightUpVector;":"↾","RightUpVectorBar;":"⥔","RightVector;":"⇀","RightVectorBar;":"⥓","ring;":"˚","risingdotseq;":"≓","rlarr;":"⇄","rlhar;":"⇌","rlm;":"‏","rmoust;":"⎱","rmoustache;":"⎱","rnmid;":"⫮","roang;":"⟭","roarr;":"⇾","robrk;":"⟧","ropar;":"⦆","Ropf;":"ℝ","ropf;":"𝕣","roplus;":"⨮","rotimes;":"⨵","RoundImplies;":"⥰","rpar;":")","rpargt;":"⦔","rppolint;":"⨒","rrarr;":"⇉","Rrightarrow;":"⇛","rsaquo;":"›","Rscr;":"ℛ","rscr;":"𝓇","Rsh;":"↱","rsh;":"↱","rsqb;":"]","rsquo;":"’","rsquor;":"’","rthree;":"⋌","rtimes;":"⋊","rtri;":"▹","rtrie;":"⊵","rtrif;":"▸","rtriltri;":"⧎","RuleDelayed;":"⧴","ruluhar;":"⥨","rx;":"℞","Sacute;":"Ś","sacute;":"ś","sbquo;":"‚","Sc;":"⪼","sc;":"≻","scap;":"⪸","Scaron;":"Š","scaron;":"š","sccue;":"≽","scE;":"⪴","sce;":"⪰","Scedil;":"Ş","scedil;":"ş","Scirc;":"Ŝ","scirc;":"ŝ","scnap;":"⪺","scnE;":"⪶","scnsim;":"⋩","scpolint;":"⨓","scsim;":"≿","Scy;":"С","scy;":"с","sdot;":"⋅","sdotb;":"⊡","sdote;":"⩦","searhk;":"⤥","seArr;":"⇘","searr;":"↘","searrow;":"↘","sect":"§","sect;":"§","semi;":";","seswar;":"⤩","setminus;":"∖","setmn;":"∖","sext;":"✶","Sfr;":"𝔖","sfr;":"𝔰","sfrown;":"⌢","sharp;":"♯","SHCHcy;":"Щ","shchcy;":"щ","SHcy;":"Ш","shcy;":"ш","ShortDownArrow;":"↓","ShortLeftArrow;":"←","shortmid;":"∣","shortparallel;":"∥","ShortRightArrow;":"→","ShortUpArrow;":"↑","shy":"­","shy;":"­","Sigma;":"Σ","sigma;":"σ","sigmaf;":"ς","sigmav;":"ς","sim;":"∼","simdot;":"⩪","sime;":"≃","simeq;":"≃","simg;":"⪞","simgE;":"⪠","siml;":"⪝","simlE;":"⪟","simne;":"≆","simplus;":"⨤","simrarr;":"⥲","slarr;":"←","SmallCircle;":"∘","smallsetminus;":"∖","smashp;":"⨳","smeparsl;":"⧤","smid;":"∣","smile;":"⌣","smt;":"⪪","smte;":"⪬","smtes;":"⪬︀","SOFTcy;":"Ь","softcy;":"ь","sol;":"/","solb;":"⧄","solbar;":"⌿","Sopf;":"𝕊","sopf;":"𝕤","spades;":"♠","spadesuit;":"♠","spar;":"∥","sqcap;":"⊓","sqcaps;":"⊓︀","sqcup;":"⊔","sqcups;":"⊔︀","Sqrt;":"√","sqsub;":"⊏","sqsube;":"⊑","sqsubset;":"⊏","sqsubseteq;":"⊑","sqsup;":"⊐","sqsupe;":"⊒","sqsupset;":"⊐","sqsupseteq;":"⊒","squ;":"□","Square;":"□","square;":"□","SquareIntersection;":"⊓","SquareSubset;":"⊏","SquareSubsetEqual;":"⊑","SquareSuperset;":"⊐","SquareSupersetEqual;":"⊒","SquareUnion;":"⊔","squarf;":"▪","squf;":"▪","srarr;":"→","Sscr;":"𝒮","sscr;":"𝓈","ssetmn;":"∖","ssmile;":"⌣","sstarf;":"⋆","Star;":"⋆","star;":"☆","starf;":"★","straightepsilon;":"ϵ","straightphi;":"ϕ","strns;":"¯","Sub;":"⋐","sub;":"⊂","subdot;":"⪽","subE;":"⫅","sube;":"⊆","subedot;":"⫃","submult;":"⫁","subnE;":"⫋","subne;":"⊊","subplus;":"⪿","subrarr;":"⥹","Subset;":"⋐","subset;":"⊂","subseteq;":"⊆","subseteqq;":"⫅","SubsetEqual;":"⊆","subsetneq;":"⊊","subsetneqq;":"⫋","subsim;":"⫇","subsub;":"⫕","subsup;":"⫓","succ;":"≻","succapprox;":"⪸","succcurlyeq;":"≽","Succeeds;":"≻","SucceedsEqual;":"⪰","SucceedsSlantEqual;":"≽","SucceedsTilde;":"≿","succeq;":"⪰","succnapprox;":"⪺","succneqq;":"⪶","succnsim;":"⋩","succsim;":"≿","SuchThat;":"∋","Sum;":"∑","sum;":"∑","sung;":"♪","sup1":"¹","sup1;":"¹","sup2":"²","sup2;":"²","sup3":"³","sup3;":"³","Sup;":"⋑","sup;":"⊃","supdot;":"⪾","supdsub;":"⫘","supE;":"⫆","supe;":"⊇","supedot;":"⫄","Superset;":"⊃","SupersetEqual;":"⊇","suphsol;":"⟉","suphsub;":"⫗","suplarr;":"⥻","supmult;":"⫂","supnE;":"⫌","supne;":"⊋","supplus;":"⫀","Supset;":"⋑","supset;":"⊃","supseteq;":"⊇","supseteqq;":"⫆","supsetneq;":"⊋","supsetneqq;":"⫌","supsim;":"⫈","supsub;":"⫔","supsup;":"⫖","swarhk;":"⤦","swArr;":"⇙","swarr;":"↙","swarrow;":"↙","swnwar;":"⤪","szlig":"ß","szlig;":"ß","Tab;":"\t","target;":"⌖","Tau;":"Τ","tau;":"τ","tbrk;":"⎴","Tcaron;":"Ť","tcaron;":"ť","Tcedil;":"Ţ","tcedil;":"ţ","Tcy;":"Т","tcy;":"т","tdot;":"⃛","telrec;":"⌕","Tfr;":"𝔗","tfr;":"𝔱","there4;":"∴","Therefore;":"∴","therefore;":"∴","Theta;":"Θ","theta;":"θ","thetasym;":"ϑ","thetav;":"ϑ","thickapprox;":"≈","thicksim;":"∼","ThickSpace;":"  ","thinsp;":" ","ThinSpace;":" ","thkap;":"≈","thksim;":"∼","THORN":"Þ","thorn":"þ","THORN;":"Þ","thorn;":"þ","Tilde;":"∼","tilde;":"˜","TildeEqual;":"≃","TildeFullEqual;":"≅","TildeTilde;":"≈","times":"×","times;":"×","timesb;":"⊠","timesbar;":"⨱","timesd;":"⨰","tint;":"∭","toea;":"⤨","top;":"⊤","topbot;":"⌶","topcir;":"⫱","Topf;":"𝕋","topf;":"𝕥","topfork;":"⫚","tosa;":"⤩","tprime;":"‴","TRADE;":"™","trade;":"™","triangle;":"▵","triangledown;":"▿","triangleleft;":"◃","trianglelefteq;":"⊴","triangleq;":"≜","triangleright;":"▹","trianglerighteq;":"⊵","tridot;":"◬","trie;":"≜","triminus;":"⨺","TripleDot;":"⃛","triplus;":"⨹","trisb;":"⧍","tritime;":"⨻","trpezium;":"⏢","Tscr;":"𝒯","tscr;":"𝓉","TScy;":"Ц","tscy;":"ц","TSHcy;":"Ћ","tshcy;":"ћ","Tstrok;":"Ŧ","tstrok;":"ŧ","twixt;":"≬","twoheadleftarrow;":"↞","twoheadrightarrow;":"↠","Uacute":"Ú","uacute":"ú","Uacute;":"Ú","uacute;":"ú","Uarr;":"↟","uArr;":"⇑","uarr;":"↑","Uarrocir;":"⥉","Ubrcy;":"Ў","ubrcy;":"ў","Ubreve;":"Ŭ","ubreve;":"ŭ","Ucirc":"Û","ucirc":"û","Ucirc;":"Û","ucirc;":"û","Ucy;":"У","ucy;":"у","udarr;":"⇅","Udblac;":"Ű","udblac;":"ű","udhar;":"⥮","ufisht;":"⥾","Ufr;":"𝔘","ufr;":"𝔲","Ugrave":"Ù","ugrave":"ù","Ugrave;":"Ù","ugrave;":"ù","uHar;":"⥣","uharl;":"↿","uharr;":"↾","uhblk;":"▀","ulcorn;":"⌜","ulcorner;":"⌜","ulcrop;":"⌏","ultri;":"◸","Umacr;":"Ū","umacr;":"ū","uml":"¨","uml;":"¨","UnderBar;":"_","UnderBrace;":"⏟","UnderBracket;":"⎵","UnderParenthesis;":"⏝","Union;":"⋃","UnionPlus;":"⊎","Uogon;":"Ų","uogon;":"ų","Uopf;":"𝕌","uopf;":"𝕦","UpArrow;":"↑","Uparrow;":"⇑","uparrow;":"↑","UpArrowBar;":"⤒","UpArrowDownArrow;":"⇅","UpDownArrow;":"↕","Updownarrow;":"⇕","updownarrow;":"↕","UpEquilibrium;":"⥮","upharpoonleft;":"↿","upharpoonright;":"↾","uplus;":"⊎","UpperLeftArrow;":"↖","UpperRightArrow;":"↗","Upsi;":"ϒ","upsi;":"υ","upsih;":"ϒ","Upsilon;":"Υ","upsilon;":"υ","UpTee;":"⊥","UpTeeArrow;":"↥","upuparrows;":"⇈","urcorn;":"⌝","urcorner;":"⌝","urcrop;":"⌎","Uring;":"Ů","uring;":"ů","urtri;":"◹","Uscr;":"𝒰","uscr;":"𝓊","utdot;":"⋰","Utilde;":"Ũ","utilde;":"ũ","utri;":"▵","utrif;":"▴","uuarr;":"⇈","Uuml":"Ü","uuml":"ü","Uuml;":"Ü","uuml;":"ü","uwangle;":"⦧","vangrt;":"⦜","varepsilon;":"ϵ","varkappa;":"ϰ","varnothing;":"∅","varphi;":"ϕ","varpi;":"ϖ","varpropto;":"∝","vArr;":"⇕","varr;":"↕","varrho;":"ϱ","varsigma;":"ς","varsubsetneq;":"⊊︀","varsubsetneqq;":"⫋︀","varsupsetneq;":"⊋︀","varsupsetneqq;":"⫌︀","vartheta;":"ϑ","vartriangleleft;":"⊲","vartriangleright;":"⊳","Vbar;":"⫫","vBar;":"⫨","vBarv;":"⫩","Vcy;":"В","vcy;":"в","VDash;":"⊫","Vdash;":"⊩","vDash;":"⊨","vdash;":"⊢","Vdashl;":"⫦","Vee;":"⋁","vee;":"∨","veebar;":"⊻","veeeq;":"≚","vellip;":"⋮","Verbar;":"‖","verbar;":"|","Vert;":"‖","vert;":"|","VerticalBar;":"∣","VerticalLine;":"|","VerticalSeparator;":"❘","VerticalTilde;":"≀","VeryThinSpace;":" ","Vfr;":"𝔙","vfr;":"𝔳","vltri;":"⊲","vnsub;":"⊂⃒","vnsup;":"⊃⃒","Vopf;":"𝕍","vopf;":"𝕧","vprop;":"∝","vrtri;":"⊳","Vscr;":"𝒱","vscr;":"𝓋","vsubnE;":"⫋︀","vsubne;":"⊊︀","vsupnE;":"⫌︀","vsupne;":"⊋︀","Vvdash;":"⊪","vzigzag;":"⦚","Wcirc;":"Ŵ","wcirc;":"ŵ","wedbar;":"⩟","Wedge;":"⋀","wedge;":"∧","wedgeq;":"≙","weierp;":"℘","Wfr;":"𝔚","wfr;":"𝔴","Wopf;":"𝕎","wopf;":"𝕨","wp;":"℘","wr;":"≀","wreath;":"≀","Wscr;":"𝒲","wscr;":"𝓌","xcap;":"⋂","xcirc;":"◯","xcup;":"⋃","xdtri;":"▽","Xfr;":"𝔛","xfr;":"𝔵","xhArr;":"⟺","xharr;":"⟷","Xi;":"Ξ","xi;":"ξ","xlArr;":"⟸","xlarr;":"⟵","xmap;":"⟼","xnis;":"⋻","xodot;":"⨀","Xopf;":"𝕏","xopf;":"𝕩","xoplus;":"⨁","xotime;":"⨂","xrArr;":"⟹","xrarr;":"⟶","Xscr;":"𝒳","xscr;":"𝓍","xsqcup;":"⨆","xuplus;":"⨄","xutri;":"△","xvee;":"⋁","xwedge;":"⋀","Yacute":"Ý","yacute":"ý","Yacute;":"Ý","yacute;":"ý","YAcy;":"Я","yacy;":"я","Ycirc;":"Ŷ","ycirc;":"ŷ","Ycy;":"Ы","ycy;":"ы","yen":"¥","yen;":"¥","Yfr;":"𝔜","yfr;":"𝔶","YIcy;":"Ї","yicy;":"ї","Yopf;":"𝕐","yopf;":"𝕪","Yscr;":"𝒴","yscr;":"𝓎","YUcy;":"Ю","yucy;":"ю","yuml":"ÿ","Yuml;":"Ÿ","yuml;":"ÿ","Zacute;":"Ź","zacute;":"ź","Zcaron;":"Ž","zcaron;":"ž","Zcy;":"З","zcy;":"з","Zdot;":"Ż","zdot;":"ż","zeetrf;":"ℨ","ZeroWidthSpace;":"​","Zeta;":"Ζ","zeta;":"ζ","Zfr;":"ℨ","zfr;":"𝔷","ZHcy;":"Ж","zhcy;":"ж","zigrarr;":"⇝","Zopf;":"ℤ","zopf;":"𝕫","Zscr;":"𝒵","zscr;":"𝓏","zwj;":"‍","zwnj;":"‌","Alpha":"Α","Beta":"Β","Chi":"Χ","Dagger":"‡","Delta":"Δ","Epsilon":"Ε","Eta":"Η","Gamma":"Γ","Iota":"Ι","Kappa":"Κ","Lambda":"Λ","Mu":"Μ","Nu":"Ν","OElig":"Œ","Omega":"Ω","Omicron":"Ο","Phi":"Φ","Pi":"Π","Prime":"″","Psi":"Ψ","Rho":"Ρ","Scaron":"Š","Sigma":"Σ","Tau":"Τ","Theta":"Θ","Upsilon":"Υ","Xi":"Ξ","Yuml":"Ÿ","Zeta":"Ζ","alefsym":"ℵ","alpha":"α","and":"∧","ang":"∠","asymp":"≈","bdquo":"„","beta":"β","bull":"•","cap":"∩","chi":"χ","circ":"ˆ","clubs":"♣","cong":"≅","crarr":"↵","cup":"∪","dArr":"⇓","dagger":"†","darr":"↓","delta":"δ","diams":"♦","empty":"∅","emsp":" ","ensp":" ","epsilon":"ε","equiv":"≡","eta":"η","euro":"€","exist":"∃","fnof":"ƒ","forall":"∀","frasl":"⁄","gamma":"γ","ge":"≥","hArr":"⇔","harr":"↔","hearts":"♥","hellip":"…","image":"ℑ","infin":"∞","int":"∫","iota":"ι","isin":"∈","kappa":"κ","lArr":"⇐","lambda":"λ","lang":"〈","larr":"←","lceil":"⌈","ldquo":"“","le":"≤","lfloor":"⌊","lowast":"∗","loz":"◊","lrm":"‎","lsaquo":"‹","lsquo":"‘","mdash":"—","minus":"−","mu":"μ","nabla":"∇","ndash":"–","ne":"≠","ni":"∋","notin":"∉","nsub":"⊄","nu":"ν","oelig":"œ","oline":"‾","omega":"ω","omicron":"ο","oplus":"⊕","or":"∨","otimes":"⊗","part":"∂","permil":"‰","perp":"⊥","phi":"φ","pi":"π","piv":"ϖ","prime":"′","prod":"∏","prop":"∝","psi":"ψ","rArr":"⇒","radic":"√","rang":"〉","rarr":"→","rceil":"⌉","rdquo":"”","real":"ℜ","rfloor":"⌋","rho":"ρ","rlm":"‏","rsaquo":"›","rsquo":"’","sbquo":"‚","scaron":"š","sdot":"⋅","sigma":"σ","sigmaf":"ς","sim":"∼","spades":"♠","sub":"⊂","sube":"⊆","sum":"∑","sup":"⊃","supe":"⊇","tau":"τ","there4":"∴","theta":"θ","thetasym":"ϑ","thinsp":" ","tilde":"˜","trade":"™","uArr":"⇑","uarr":"↑","upsih":"ϒ","upsilon":"υ","weierp":"℘","xi":"ξ","zeta":"ζ","zwj":"‍","zwnj":"‌"};

function codePointToChar(cp) {
  try {
    return String.fromCodePoint(cp);
  } catch {
    return '';
  }
}

/** 多轮递归解码 HTML 实体至不动点，穿透多层编码伪装。 */
function decodeHtmlEntitiesDeep(input) {
  let cur = String(input);
  for (let round = 0; round < 32; round += 1) {
    const next = cur.replace(
      /&(?:#x([0-9a-fA-F]+)|#([0-9]+)|([a-zA-Z][a-zA-Z0-9]*));?/g,
      (m, hex, dec, name) => {
        if (hex !== undefined) return codePointToChar(parseInt(hex, 16));
        if (dec !== undefined) return codePointToChar(parseInt(dec, 10));
        if (name !== undefined) {
          if (Object.prototype.hasOwnProperty.call(HTML_ENTITIES, `${name};`)) return HTML_ENTITIES[`${name};`];
          if (Object.prototype.hasOwnProperty.call(HTML_ENTITIES, name)) return HTML_ENTITIES[name];
        }
        return m;
      },
    );
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

/* ----------------------- 富文本 HTML 净化 ----------------------- */

const DANGEROUS_HTML_TAGS = new Set([
  'script', 'style', 'iframe', 'svg', 'template', 'math', 'object', 'form', 'embed', 'applet',
  'link', 'meta', 'base', 'title', 'head', 'noscript', 'noframes', 'frame', 'frameset', 'xml',
  'input', 'button', 'select', 'textarea', 'option', 'optgroup',
]);

const SAFE_HTML_TAGS = new Set([
  'a', 'p', 'br', 'hr', 'div', 'span', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'blockquote', 'pre', 'code', 'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'colgroup', 'col',
  'b', 'i', 'em', 'strong', 'u', 's', 'del', 'ins', 'mark', 'small', 'sub', 'sup',
  'abbr', 'cite', 'kbd', 'samp', 'var', 'time', 'figure', 'figcaption', 'details', 'summary',
  'section', 'article', 'header', 'footer', 'main', 'nav', 'aside', 'address', 'hgroup', 'img',
]);

const VOID_HTML_TAGS = new Set(['br', 'hr', 'img', 'col']);
const SAFE_ANCHOR_RE = /^#[\w.-]+$/;

function escapeHtmlText(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function escapeHtmlAttr(s) {
  return escapeHtmlText(s).replace(/"/g, '&quot;');
}

function findTagEnd(s, start) {
  let quote = null;
  for (let i = start; i < s.length; i += 1) {
    const ch = s[i];
    if (quote !== null) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '>') {
      return i;
    }
  }
  return -1;
}

function parseTagNameAt(s, pos) {
  let i = pos;
  const start = i;
  while (i < s.length && /[a-zA-Z0-9-]/.test(s[i])) i += 1;
  if (i === start || !/[a-zA-Z]/.test(s[start])) return null;
  return s.slice(start, i).toLowerCase();
}

function parseOpenTag(s, lt) {
  let i = lt + 1;
  const tag = parseTagNameAt(s, i);
  if (!tag) return null;
  i += tag.length;
  const attrs = [];
  let selfClosing = false;
  while (i < s.length) {
    while (i < s.length && /\s/.test(s[i])) i += 1;
    if (s[i] === '>') return { tag, attrs, selfClosing, end: i + 1 };
    if (s[i] === '/') {
      if (s[i + 1] === '>') return { tag, attrs, selfClosing: true, end: i + 2 };
      i += 1;
      continue;
    }
    const nameStart = i;
    while (i < s.length && !/[\s=/>]/.test(s[i])) i += 1;
    const name = s.slice(nameStart, i);
    let value = '';
    while (i < s.length && /\s/.test(s[i])) i += 1;
    if (s[i] === '=') {
      i += 1;
      while (i < s.length && /\s/.test(s[i])) i += 1;
      if (s[i] === '"' || s[i] === "'") {
        const q = s[i];
        i += 1;
        const vStart = i;
        while (i < s.length && s[i] !== q) i += 1;
        value = s.slice(vStart, i);
        if (s[i] === q) i += 1;
      } else {
        const vStart = i;
        while (i < s.length && !/[\s>]/.test(s[i])) i += 1;
        value = s.slice(vStart, i);
      }
    }
    if (name) attrs.push({ name: name.toLowerCase(), value });
  }
  return null;
}

function parseHtmlTree(decoded) {
  const root = { type: 'root', children: [] };
  const stack = [root];
  let i = 0;
  const n = decoded.length;
  const pushText = (t) => {
    if (t) stack[stack.length - 1].children.push({ type: 'text', value: t });
  };
  while (i < n) {
    const lt = decoded.indexOf('<', i);
    if (lt < 0) {
      pushText(decoded.slice(i));
      break;
    }
    if (lt > i) pushText(decoded.slice(i, lt));
    if (decoded.startsWith('<!--', lt)) {
      const end = decoded.indexOf('-->', lt + 4);
      i = end >= 0 ? end + 3 : n;
      continue;
    }
    if (decoded.startsWith('<![CDATA[', lt)) {
      const end = decoded.indexOf(']]>', lt + 9);
      i = end >= 0 ? end + 3 : n;
      continue;
    }
    if (decoded.startsWith('<!', lt)) {
      const gt = findTagEnd(decoded, lt);
      i = gt >= 0 ? gt + 1 : n;
      continue;
    }
    if (decoded.startsWith('<?', lt)) {
      const end = decoded.indexOf('?>', lt + 2);
      if (end >= 0) i = end + 2;
      else {
        const gt = decoded.indexOf('>', lt);
        i = gt >= 0 ? gt + 1 : n;
      }
      continue;
    }
    if (decoded[lt + 1] === '/') {
      const tag = parseTagNameAt(decoded, lt + 2);
      const gt = findTagEnd(decoded, lt);
      i = gt >= 0 ? gt + 1 : n;
      if (tag) {
        for (let s = stack.length - 1; s > 0; s -= 1) {
          if (stack[s].type === 'element' && stack[s].tag === tag) {
            stack.length = s;
            break;
          }
        }
      }
      continue;
    }
    if (lt + 1 < n && /[a-zA-Z]/.test(decoded[lt + 1])) {
      const info = parseOpenTag(decoded, lt);
      if (!info) {
        pushText('<');
        i = lt + 1;
        continue;
      }
      i = info.end;
      const el = { type: 'element', tag: info.tag, attrs: info.attrs, children: [] };
      stack[stack.length - 1].children.push(el);
      if (!info.selfClosing && !VOID_HTML_TAGS.has(info.tag)) stack.push(el);
      continue;
    }
    pushText('<');
    i = lt + 1;
  }
  return root;
}

function safeAttrValue(name, value, tag) {
  if (name === 'class' || name === 'lang' || name === 'title') return value;
  if (tag === 'img' && name === 'alt') return value;
  if (tag === 'img' && name === 'src') {
    return (isValidStationPath(value) || isValidPublicHttps(value)) ? value : null;
  }
  if (tag === 'a' && name === 'href') {
    if (SAFE_ANCHOR_RE.test(value)) return value;
    return (isValidStationPath(value) || isValidPublicHttps(value)) ? value : null;
  }
  return null;
}

function serializeHtmlNodes(nodes) {
  let out = '';
  for (const node of nodes) {
    if (node.type === 'text') {
      out += escapeHtmlText(node.value);
      continue;
    }
    const tag = node.tag;
    if (DANGEROUS_HTML_TAGS.has(tag)) continue; // 危险元素子树整体丢弃
    if (!SAFE_HTML_TAGS.has(tag)) {
      out += serializeHtmlNodes(node.children); // 未知标签去壳留正文
      continue;
    }
    const keptAttrs = [];
    for (const attr of node.attrs) {
      const name = attr.name;
      if (name.startsWith('on')) continue; // 事件属性全剔
      if (name === 'style') continue; // 行内样式注入全剔
      const v = safeAttrValue(name, attr.value, tag);
      if (v !== null) keptAttrs.push([name, v]);
    }
    out += `<${tag}`;
    for (const [k, v] of keptAttrs) out += ` ${k}="${escapeHtmlAttr(v)}"`;
    out += '>';
    if (!VOID_HTML_TAGS.has(tag)) out += `${serializeHtmlNodes(node.children)}</${tag}>`;
  }
  return out;
}

export function sanitizeHtml(input) {
  if (typeof input !== 'string') return input;
  const decoded = decodeHtmlEntitiesDeep(input);
  const tree = parseHtmlTree(decoded);
  return serializeHtmlNodes(tree.children);
}

/* ----------------------- 视窗 HUD CSS 净化 ----------------------- */

const SAFE_CSS_PROPS = new Set([
  // 颜色与透明度
  'color', 'background-color', 'opacity', 'caret-color', 'accent-color',
  // 字体与文本
  'font', 'font-family', 'font-size', 'font-weight', 'font-style', 'font-variant',
  'font-stretch', 'font-size-adjust', 'line-height', 'letter-spacing', 'word-spacing',
  'text-align', 'text-align-last', 'text-decoration', 'text-decoration-color',
  'text-decoration-line', 'text-decoration-style', 'text-decoration-thickness',
  'text-transform', 'text-indent', 'text-overflow', 'text-shadow', 'white-space',
  'word-break', 'word-wrap', 'overflow-wrap', 'hyphens', 'line-clamp', '-webkit-line-clamp',
  // 边框/圆角/轮廓
  'border', 'border-color', 'border-style', 'border-width', 'border-radius',
  'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color',
  'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-top-left-radius', 'border-top-right-radius', 'border-bottom-left-radius',
  'border-bottom-right-radius', 'border-image', 'border-collapse', 'border-spacing',
  'outline', 'outline-color', 'outline-style', 'outline-width', 'outline-offset',
  // 间距与盒模型
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'width', 'min-width', 'max-width', 'height', 'min-height', 'max-height',
  'box-sizing', 'box-shadow', 'aspect-ratio',
  // 布局与外观
  'display', 'vertical-align', 'visibility', 'float', 'clear', 'z-index',
  'position', 'top', 'right', 'bottom', 'left',
  'overflow', 'overflow-x', 'overflow-y', 'resize', 'clip', 'clip-path',
  'object-fit', 'object-position', 'cursor', 'pointer-events', 'user-select',
  'list-style', 'list-style-type', 'list-style-position', 'list-style-image',
  'table-layout', 'empty-cells', 'caption-side',
  // 弹性/网格
  'flex', 'flex-grow', 'flex-shrink', 'flex-basis', 'flex-direction', 'flex-wrap',
  'justify-content', 'justify-items', 'justify-self', 'align-items', 'align-self',
  'align-content', 'gap', 'row-gap', 'column-gap', 'order',
  'grid', 'grid-template', 'grid-template-columns', 'grid-template-rows',
  'grid-template-areas', 'grid-column', 'grid-row', 'grid-area',
  // 变换/过渡/动画（仅外观，危险值已由值扫描拦截）
  'transform', 'transform-origin', 'transform-style', 'transition', 'transition-property',
  'transition-duration', 'transition-timing-function', 'transition-delay',
  'animation', 'animation-name', 'animation-duration', 'animation-timing-function',
  'animation-delay', 'animation-iteration-count', 'animation-direction', 'animation-fill-mode',
  'filter', 'backdrop-filter', 'mix-blend-mode', 'isolation',
]);

const DANGEROUS_CSS_VALUE_RE = /expression\s*\(|url\s*\(|image-set\s*\(|-moz-binding|javascript\s*:|vbscript\s*:|data\s*:|behavior/i;

function unescapeCss(s) {
  return s
    .replace(/\\([0-9a-fA-F]{1,6})[ \t]?/g, (_, h) => codePointToChar(parseInt(h, 16)))
    .replace(/\\([\s\S])/g, '$1');
}

function splitCssDeclarations(s) {
  const out = [];
  let depth = 0;
  let quote = null;
  let start = 0;
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i];
    if (quote !== null) {
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '(') depth += 1;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    else if (ch === ';' && depth === 0) {
      out.push(s.slice(start, i));
      start = i + 1;
    }
  }
  out.push(s.slice(start));
  return out;
}

function findCssColon(t) {
  let quote = null;
  for (let i = 0; i < t.length; i += 1) {
    const ch = t[i];
    if (quote !== null) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") quote = ch;
    else if (ch === ':') return i;
  }
  return -1;
}

export function sanitizeCss(input) {
  if (typeof input !== 'string') return input;
  let s = input.replace(/\/\*[\s\S]*?\*\//g, ''); // 剥离注释
  s = unescapeCss(s); // 剥离反斜杠十六进制/字符转义
  s = s.replace(/@import\b[^;]*(?:;|$)/gi, ''); // 剔除 @import
  const kept = [];
  for (const decl of splitCssDeclarations(s)) {
    const t = decl.trim();
    if (!t) continue;
    const colon = findCssColon(t);
    if (colon < 0) continue; // 选择器/噪声片段
    const propRaw = t.slice(0, colon).trim();
    const value = t.slice(colon + 1).trim();
    const prop = propRaw.toLowerCase();
    if (!SAFE_CSS_PROPS.has(prop)) continue; // 非白名单外观属性
    if (DANGEROUS_CSS_VALUE_RE.test(`${prop}:${value}`)) continue; // 危险函数/协议
    kept.push(`${propRaw}: ${value}`);
  }
  return kept.join('; ');
}

/* ----------------------- 通用有向简单环枚举 ----------------------- */

/**
 * 枚举全部有向简单环：每个环以字典序最小节点旋转开头并闭合尾节点。
 * 以每个节点 start 为最小节点做 DFS，只允许经过 > start 的中间节点，保证每环恰好一次。
 */
function enumerateSimpleCycles(nodes, adj) {
  const sorted = Array.from(new Set(nodes)).sort(compareStrings);
  const cycles = [];
  const seenKeys = new Set();
  for (const start of sorted) {
    const path = [start];
    const onPath = new Set([start]);
    const dfs = (cur) => {
      const neighbors = adj.get(cur);
      if (!neighbors) return;
      for (const nb of neighbors) {
        if (nb === start) {
          const cycle = [...path, start];
          const key = cycle.join('\u0000');
          if (!seenKeys.has(key)) {
            seenKeys.add(key);
            cycles.push(cycle);
          }
        } else if (!onPath.has(nb) && compareStrings(nb, start) > 0) {
          onPath.add(nb);
          path.push(nb);
          dfs(nb);
          path.pop();
          onPath.delete(nb);
        }
      }
    };
    dfs(start);
  }
  cycles.sort(compareArrays);
  return cycles;
}

/* ----------------------- 授权策略递归净化 ----------------------- */

function cleanLicenseTiers(raw, rem) {
  if (!Array.isArray(raw)) {
    rem.tiers += 1;
    return [];
  }
  const kept = [];
  const seen = new Set();
  for (const item of raw) {
    if (typeof item !== 'string') {
      rem.tiers += 1;
      continue;
    }
    const norm = item.trim().toUpperCase();
    if (!LICENSE_TIERS.has(norm)) {
      rem.tiers += 1;
      continue;
    }
    if (seen.has(norm)) continue; // 保序去重，合法重复不计剔除
    seen.add(norm);
    kept.push(norm);
  }
  return kept;
}

function cleanGroundHeaders(raw, rem) {
  const out = {};
  if (!isObject(raw) || Array.isArray(raw)) return out;
  const valid = [];
  for (const [k, v] of Object.entries(raw)) {
    if (RESERVED_KEYS.has(k)) {
      rem.keys += 1; // 保留键全量清出记账
      continue;
    }
    if (CONTROL_RE.test(k) || typeof v !== 'string' || CONTROL_RE.test(v)) {
      rem.headers += 1; // 控制字符 / 非字符串条目
      continue;
    }
    valid.push([k, v]);
  }
  const groups = new Map();
  for (const [k, v] of valid) {
    const lk = k.toLowerCase();
    if (!groups.has(lk)) groups.set(lk, []);
    groups.get(lk).push([k, v]);
  }
  for (const group of groups.values()) {
    if (group.length > 1) {
      rem.headers += group.length; // 大小写撞名：重名键全部剔除
      continue;
    }
    out[group[0][0]] = group[0][1];
  }
  return out;
}

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map((x) => cleanNode(x, rem));
  if (!isObject(v)) return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (RESERVED_KEYS.has(k)) {
      rem.keys += 1;
      continue;
    }
    if (k === 'downlinkNotifyUrl' || k === 'quicklookUrl' || k === 'orbitCatalogUrl') {
      if (isValidLinkField(k, val)) out[k] = val;
      else rem.addresses += 1;
    } else if (k === 'licenseTiers') {
      out[k] = cleanLicenseTiers(val, rem);
    } else if (k === 'sensorMode') {
      if (typeof val === 'string' && SENSOR_MODES.has(val.trim().toLowerCase())) {
        out[k] = val.trim().toLowerCase();
      } else {
        rem.policies += 1; // 非法成像模式：剔除字段并计入 removed.policies
      }
    } else if (k === 'groundHeaders') {
      out[k] = cleanGroundHeaders(val, rem);
    } else if (k === 'metadataNoteHtml' || k === 'usageTermHtml') {
      out[k] = typeof val === 'string' ? sanitizeHtml(val) : val;
    } else if (k === 'viewerHudCss') {
      out[k] = typeof val === 'string' ? sanitizeCss(val) : val;
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

/* ----------------------- 星座拓扑：变形景号重号 ----------------------- */

function normalizeSceneId(raw) {
  return String(raw).trim().replace(/\s+/g, '-').replace(/-+/g, '-').toUpperCase();
}

function buildDuplicateScenes(policies) {
  const groups = new Map();
  for (const p of policies) {
    if (!isObject(p)) continue;
    const cid = typeof p.constellationId === 'string' ? p.constellationId : '';
    const pid = p.id !== undefined && p.id !== null ? String(p.id) : null;
    const scenes = Array.isArray(p.scenes) ? p.scenes : [];
    for (const sc of scenes) {
      const raw = isObject(sc) ? sc.sceneId : sc;
      if (raw === undefined || raw === null) continue;
      const sid = normalizeSceneId(raw);
      if (!sid) continue;
      const key = `${cid}\u0000${sid}`;
      let g = groups.get(key);
      if (!g) {
        g = { constellationId: cid, sceneId: sid, policyIds: new Set(), occurrences: 0 };
        groups.set(key, g);
      }
      g.occurrences += 1;
      if (pid !== null) g.policyIds.add(pid);
    }
  }
  const out = [];
  for (const g of groups.values()) {
    if (g.occurrences >= 2) {
      out.push({
        constellationId: g.constellationId,
        sceneId: g.sceneId,
        policies: Array.from(g.policyIds).sort(compareStrings),
      });
    }
  }
  out.sort((a, b) => compareStrings(a.constellationId, b.constellationId)
    || compareStrings(a.sceneId, b.sceneId));
  return out;
}

/* ----------------------- 星座拓扑：中继站闭合环路 ----------------------- */

function normStationNode(x) {
  return String(x).trim().replace(/\s+/g, ' ');
}

function stationIdOf(item) {
  if (typeof item === 'string') return item;
  if (isObject(item)) {
    return item.stationId ?? item.id ?? item.station ?? item.name ?? item.code ?? null;
  }
  return null;
}

function asStationList(v) {
  if (v === null || v === undefined) return [];
  if (Array.isArray(v)) {
    return v.map(stationIdOf).filter((x) => x !== null && x !== undefined).map(normStationNode);
  }
  if (typeof v === 'string') return [normStationNode(v)];
  if (isObject(v)) {
    const links = v.links ?? v.relays ?? v.neighbors ?? v.connections ?? v.connects ?? v.next ?? v.targets ?? v.to;
    if (links !== undefined) return asStationList(links);
    return Object.values(v).flatMap((x) => asStationList(x));
  }
  return [];
}

/** 从多种 relayStations 形态（邻接表/边数组/站对象数组）抽取有向边。 */
function extractRelayEdges(policy, adj) {
  const rs = policy.relayStations;
  if (rs === undefined || rs === null) return;
  const addEdge = (a, b) => {
    const x = normStationNode(a);
    const y = normStationNode(b);
    if (!x || !y) return;
    if (!adj.has(x)) adj.set(x, new Set());
    adj.get(x).add(y);
  };
  if (Array.isArray(rs)) {
    for (const item of rs) {
      if (Array.isArray(item)) {
        if (item.length >= 2) addEdge(item[0], item[1]);
        continue;
      }
      if (typeof item === 'string') continue; // 孤立节点，无边
      if (!isObject(item)) continue;
      const from = item.from ?? item.source ?? item.src ?? item.fromStation;
      const to = item.to ?? item.target ?? item.dst ?? item.toStation;
      if (from !== undefined && to !== undefined) {
        for (const t of asStationList(to)) addEdge(from, t);
        continue;
      }
      const id = item.stationId ?? item.id ?? item.station ?? item.name ?? item.code;
      const links = item.links ?? item.relays ?? item.relayStations ?? item.neighbors
        ?? item.connections ?? item.connects ?? item.next ?? item.upstreams ?? item.downlinks
        ?? item.relayTo ?? item.relay;
      if (id !== undefined && links !== undefined) {
        for (const t of asStationList(links)) addEdge(id, t);
      }
    }
  } else if (isObject(rs)) {
    for (const [k, v] of Object.entries(rs)) {
      const node = normStationNode(k);
      if (!node) continue;
      if (typeof v === 'string' || Array.isArray(v)) {
        for (const t of asStationList(v)) addEdge(node, t);
      } else if (isObject(v)) {
        const links = v.links ?? v.relays ?? v.neighbors ?? v.connections ?? v.connects
          ?? v.next ?? v.targets ?? v.to ?? v.relayStations;
        for (const t of asStationList(links !== undefined ? links : Object.values(v))) addEdge(node, t);
      }
    }
  }
}

function buildRelayCycles(policies) {
  const byConstellation = new Map();
  for (const p of policies) {
    if (!isObject(p)) continue;
    const cid = typeof p.constellationId === 'string' ? p.constellationId : '';
    if (!byConstellation.has(cid)) byConstellation.set(cid, new Map());
    extractRelayEdges(p, byConstellation.get(cid));
  }
  const result = [];
  for (const [cid, adj] of byConstellation) {
    for (const cycle of enumerateSimpleCycles(Array.from(adj.keys()), adj)) {
      result.push({ constellationId: cid, cycle });
    }
  }
  result.sort((a, b) => compareStrings(a.constellationId, b.constellationId)
    || compareArrays(a.cycle, b.cycle));
  return result;
}

export function cleanSatPolicies(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0, tiers: 0 };
  const config = cleanNode(val, removed);
  const policies = isObject(val) && Array.isArray(val.policies) ? val.policies : [];
  const duplicate_scenes = buildDuplicateScenes(policies);
  const relay_cycles = buildRelayCycles(policies);
  return { ok: true, config, removed, duplicate_scenes, relay_cycles };
}

/* ----------------------- 静态分包目录审计 ----------------------- */

/** 递归列出目录下全部文件（POSIX 风格相对路径，字典序），深层嵌套全部进台账。 */
function walkRelativeFiles(root) {
  const files = [];
  const stack = [''];
  while (stack.length) {
    const relDir = stack.pop();
    let entries;
    try {
      entries = readdirSync(join(root, relDir), { withFileTypes: true });
    } catch {
      continue;
    }
    for (const e of entries) {
      const rel = relDir ? `${relDir}/${e.name}` : e.name;
      if (e.isDirectory()) stack.push(rel);
      else if (e.isFile()) files.push(rel);
    }
  }
  return files.sort(compareStrings);
}

function isRegularFile(abs) {
  try {
    return statSync(abs).isFile();
  } catch {
    return false;
  }
}

/**
 * 把清单声明路径解析到 root 之内；绝对路径、`..` 越界、Windows 盘符均判越界。
 * 返回 { ok, rel, abs }；rel 为 POSIX 相对路径。
 */
function resolveDeclaredRef(root, declared) {
  if (typeof declared !== 'string' || declared.trim() === '') return { ok: false, rel: null, abs: null };
  if (/^[a-zA-Z]:[\\/]/.test(declared) || declared.startsWith('/')) {
    return { ok: false, rel: null, abs: null };
  }
  const posixDeclared = declared.replace(/\\/g, '/');
  const abs = resolve(root, posixDeclared);
  const relNative = relative(root, abs);
  if (relNative === '' || isAbsolute(relNative) || relNative.startsWith('..')) {
    return { ok: false, rel: null, abs };
  }
  return { ok: true, rel: relNative.split(/[\\/]/).join('/'), abs };
}

function collectAssetPaths(assets) {
  if (assets === undefined || assets === null) return [];
  if (typeof assets === 'string') return [assets];
  if (Array.isArray(assets)) {
    return assets
      .map((a) => (typeof a === 'string'
        ? a
        : isObject(a) ? (a.path ?? a.file ?? a.src ?? a.url) : null))
      .filter((x) => typeof x === 'string');
  }
  if (isObject(assets)) {
    const out = [];
    for (const v of Object.values(assets)) {
      if (typeof v === 'string') out.push(v);
      else if (Array.isArray(v)) out.push(...v.filter((x) => typeof x === 'string'));
    }
    return out;
  }
  return [];
}

/** 严格校验空白分隔的多条 SRI 声明，返回 reason 列表（missing/weak_algorithm/malformed/mismatch）。 */
function checkIntegrity(buf, integrity) {
  if (integrity === undefined || integrity === null || integrity === '') return ['missing'];
  if (typeof integrity !== 'string') return ['malformed'];
  const tokens = integrity.trim().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return ['missing'];
  const issues = [];
  for (const tok of tokens) {
    const dash = tok.indexOf('-');
    if (dash <= 0) {
      issues.push('malformed');
      continue;
    }
    const alg = tok.slice(0, dash).toLowerCase();
    const b64 = tok.slice(dash + 1);
    const expectedLen = STRONG_SRI[alg];
    if (!expectedLen) {
      issues.push('weak_algorithm'); // 仅认可 sha256/384/512 强档位
      continue;
    }
    if (!isCanonicalStandardBase64(b64, expectedLen)) {
      issues.push('malformed'); // 标准 base64 字母表/填充/字节长度
      continue;
    }
    const actual = createHash(alg).update(buf).digest('base64');
    if (actual !== b64) issues.push('mismatch'); // 实际摘要不匹配
  }
  return issues;
}

function isCanonicalStandardBase64(b64, byteLen) {
  if (typeof b64 !== 'string' || b64.length === 0) return false;
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) return false;
  const expectedPad = byteLen % 3 === 1 ? 2 : byteLen % 3 === 2 ? 1 : 0;
  if (b64.length !== 4 * Math.ceil(byteLen / 3)) return false;
  const pad = (b64.match(/=+$/) || [''])[0].length;
  if (pad !== expectedPad) return false;
  if (b64.includes('=') && !/^[A-Za-z0-9+/]*={1,2}$/.test(b64)) return false;
  try {
    if (Buffer.from(b64, 'base64').length !== byteLen) return false;
  } catch {
    return false;
  }
  return true;
}

function resolveImportTarget(imp, id, chunkIdSet, fileRelById, fileToChunkId) {
  if (typeof imp !== 'string') {
    if (isObject(imp) && typeof imp.id === 'string' && chunkIdSet.has(imp.id)) return imp.id;
    return null;
  }
  if (chunkIdSet.has(imp)) return imp; // 首选：chunk id 引用
  const norm = imp.replace(/\\/g, '/').replace(/^\.\//, '');
  if (fileToChunkId.has(norm)) return fileToChunkId.get(norm);
  const ownRel = fileRelById.get(id);
  if (ownRel) {
    const dir = ownRel.includes('/') ? ownRel.slice(0, ownRel.lastIndexOf('/')) : '';
    const cand = pathPosix.normalize(`${dir ? `${dir}/` : ''}${norm}`);
    if (fileToChunkId.has(cand)) return fileToChunkId.get(cand);
  }
  return null;
}

export function auditGroundDist(dir) {
  const root = resolve(dir);
  let manifest;
  try {
    manifest = JSON.parse(readFileSync(join(root, 'ground-ui-manifest.json'), 'utf8'));
  } catch (e) {
    throw new Error(`无法读取根部 ground-ui-manifest.json: ${e.message}`);
  }
  const chunks = isObject(manifest) && isObject(manifest.chunks) ? manifest.chunks : {};
  const chunkIds = Object.keys(chunks);
  const chunkIdSet = new Set(chunkIds);

  const allFiles = walkRelativeFiles(root);
  const broken_refs = [];
  const sri_issues = [];
  const credential_locations = [];
  const referenced = new Set(['ground-ui-manifest.json']);
  const fileRelById = new Map();
  const fileToChunkId = new Map();

  for (const id of chunkIds) {
    const spec = chunks[id];
    if (!isObject(spec)) continue;

    const declaredFile = typeof spec.file === 'string' ? spec.file : null;
    if (declaredFile !== null) {
      const ref = resolveDeclaredRef(root, declaredFile);
      if (!ref.ok || !isRegularFile(ref.abs)) {
        // 缺失或越界只报断链，不再产生 SRI 异常
        broken_refs.push({ chunk: id, path: declaredFile });
      } else {
        referenced.add(ref.rel);
        fileRelById.set(id, ref.rel);
        fileToChunkId.set(ref.rel, id);
        let buf;
        try {
          buf = readFileSync(ref.abs);
        } catch {
          broken_refs.push({ chunk: id, path: declaredFile });
          continue;
        }
        for (const reason of checkIntegrity(buf, spec.integrity)) {
          sri_issues.push({ chunk: id, path: declaredFile, reason });
        }
        scanCredentialsInScript(buf.toString('utf8'), ref.rel, ref.abs, credential_locations);
      }
    }

    for (const assetPath of collectAssetPaths(spec.assets)) {
      const ref = resolveDeclaredRef(root, assetPath);
      if (!ref.ok || !isRegularFile(ref.abs)) {
        broken_refs.push({ chunk: id, path: assetPath });
      } else {
        referenced.add(ref.rel);
      }
    }
  }

  // 孤儿资产：未被清单引用的文件；排除清单本身与全部 .map 伴生源映射
  const orphan_assets = allFiles
    .filter((f) => f !== 'ground-ui-manifest.json' && !f.endsWith('.map') && !referenced.has(f))
    .sort(compareStrings);

  // 分片间全部有向简单环
  const adj = new Map(chunkIds.map((id) => [id, new Set()]));
  for (const id of chunkIds) {
    const spec = chunks[id];
    if (!isObject(spec) || !Array.isArray(spec.imports)) continue;
    for (const imp of spec.imports) {
      const target = resolveImportTarget(imp, id, chunkIdSet, fileRelById, fileToChunkId);
      if (target && adj.has(id)) adj.get(id).add(target);
    }
  }
  const module_cycles = enumerateSimpleCycles(chunkIds, adj);

  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles, credential_locations };
}

/* ----------------------- SourceMap v3 解析与凭据逆向定位 ----------------------- */

const VLQ_B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const VLQ_VALUE = new Map(Array.from(VLQ_B64, (c, i) => [c, i]));

function decodeVLQ(str) {
  const out = [];
  let value = 0;
  let shift = 0;
  for (const ch of str) {
    const d = VLQ_VALUE.get(ch);
    if (d === undefined) throw new Error('非法 VLQ 字符');
    const continuation = d & 32;
    const digit = d & 31;
    value += digit * (2 ** shift);
    shift += 5;
    if (!continuation) {
      const negative = value & 1;
      const v = Math.floor(value / 2);
      out.push(negative ? -v : v);
      value = 0;
      shift = 0;
    }
  }
  if (shift !== 0 || value !== 0) throw new Error('VLQ 截断');
  return out;
}

/** 从 `//` 行注释与 `/* *\/` 块注释中提取全部 sourceMappingURL 声明（保持出现顺序）。 */
function extractSourceMapRefs(text) {
  const refs = [];
  const commentRe = /\/\*[\s\S]*?\*\/|\/\/[^\r\n]*/g;
  let cm;
  while ((cm = commentRe.exec(text)) !== null) {
    const comment = cm[0];
    const m = /sourceMappingURL\s*=\s*/i.exec(comment);
    if (!m) continue;
    let val = comment.slice(m.index + m[0].length);
    val = val.replace(/\*\/\s*$/, '').trim();
    if (val) refs.push(val);
  }
  return refs;
}

function parseDataUriMap(ref, baseDir, visited) {
  const comma = ref.indexOf(',');
  if (comma < 0) return null;
  const meta = ref.slice(5, comma); // 去掉 'data:'
  const payload = ref.slice(comma + 1);
  let jsonText;
  if (/;base64(?:;|$)/i.test(meta) || /^base64$/i.test(meta.trim())) {
    // 兼容带可选 charset 参数、base64 负载跨行/夹带空白
    const b64 = payload.replace(/\s+/g, '');
    try {
      jsonText = Buffer.from(b64, 'base64').toString('utf8');
    } catch {
      return null;
    }
  } else {
    try {
      jsonText = decodeURIComponent(payload);
    } catch {
      jsonText = payload;
    }
  }
  let json;
  try {
    json = JSON.parse(jsonText);
  } catch {
    return null;
  }
  return buildMapModel(json, baseDir, visited);
}

function loadMapRef(ref, baseDir, visited) {
  if (typeof ref !== 'string') return null;
  if (ref.startsWith('data:')) return parseDataUriMap(ref, baseDir, visited);
  let p = ref.trim().split('#')[0].split('?')[0];
  if (/^[a-z][a-z0-9+.-]*:/i.test(p)) {
    if (/^file:/i.test(p)) {
      try {
        p = fileURLToPath(p);
      } catch {
        return null;
      }
    } else {
      return null; // 离线工具不抓取远程外链
    }
  }
  const abs = resolve(baseDir || process.cwd(), p);
  if (visited.has(abs)) return null; // 循环外链环保护
  visited.add(abs);
  let json;
  try {
    json = JSON.parse(readFileSync(abs, 'utf8'));
  } catch {
    return null;
  }
  return buildMapModel(json, dirname(abs), visited);
}

function parseMappingsInto(mappings, model) {
  const lines = mappings.split(';');
  let srcIdx = 0;
  let srcLine = 0;
  let srcCol = 0;
  let nameIdx = 0;
  for (let li = 0; li < lines.length; li += 1) {
    const line = lines[li];
    if (!line) {
      model.byLine.set(li, []);
      continue;
    }
    const segments = [];
    let genCol = 0;
    for (const chunk of line.split(',')) {
      if (!chunk) continue;
      try {
        const vals = decodeVLQ(chunk);
        if (vals.length === 0) continue;
        genCol += vals[0];
        const seg = { owner: model, gLine: li, gCol: genCol };
        if (vals.length >= 4) {
          srcIdx += vals[1];
          srcLine += vals[2];
          srcCol += vals[3];
          seg.srcIdx = srcIdx;
          seg.srcLine = srcLine;
          seg.srcCol = srcCol;
        }
        if (vals.length === 5) {
          nameIdx += vals[4];
          seg.nameIdx = nameIdx;
        }
        segments.push(seg);
      } catch {
        // 坏段隔离：跳过该 VLQ 段，其余映射继续
      }
    }
    segments.sort((a, b) => a.gCol - b.gCol);
    model.byLine.set(li, segments);
  }
}

function mergeSection(target, sub, offsetLine, offsetCol) {
  for (const [localLine, segments] of sub.byLine) {
    const globalLine = offsetLine + localLine;
    const arr = target.byLine.get(globalLine) || [];
    for (const s of segments) {
      arr.push({
        owner: s.owner,
        srcIdx: s.srcIdx,
        srcLine: s.srcLine,
        srcCol: s.srcCol,
        nameIdx: s.nameIdx,
        gLine: globalLine,
        gCol: localLine === 0 ? offsetCol + s.gCol : s.gCol,
      });
    }
    arr.sort((a, b) => a.gCol - b.gCol);
    target.byLine.set(globalLine, arr);
  }
}

/** 构建统一映射模型；支持普通 v3 mappings 与混合分级 sections（内联 map / 外部 url，含环保护）。 */
function buildMapModel(json, baseDir, visited) {
  if (!isObject(json)) return null;
  const model = {
    sources: Array.isArray(json.sources) ? json.sources.map((s) => (typeof s === 'string' ? s : '')) : [],
    sourcesContent: Array.isArray(json.sourcesContent) ? json.sourcesContent : null,
    sourceRoot: typeof json.sourceRoot === 'string' ? json.sourceRoot : '',
    byLine: new Map(),
  };
  if (Array.isArray(json.sections) && json.sections.length > 0) {
    for (const sec of json.sections) {
      if (!isObject(sec)) continue;
      const offsetLine = isObject(sec.offset) && Number.isInteger(sec.offset.line) ? sec.offset.line : 0;
      const offsetCol = isObject(sec.offset) && Number.isInteger(sec.offset.column) ? sec.offset.column : 0;
      let sub = null;
      if (isObject(sec.map)) {
        sub = buildMapModel(sec.map, baseDir, visited);
      } else if (typeof sec.url === 'string') {
        sub = loadMapRef(sec.url, baseDir, visited);
      }
      if (sub) mergeSection(model, sub, offsetLine, offsetCol);
    }
    return model;
  }
  if (typeof json.mappings === 'string') parseMappingsInto(json.mappings, model);
  return model;
}

/** 取生成坐标 (0-based) 处列号不超过目标列的最后一个映射段。 */
function mapLookup(model, line0, col0) {
  const segments = model.byLine.get(line0);
  if (!segments || segments.length === 0) return null;
  let best = null;
  for (const s of segments) {
    if (s.gCol <= col0) {
      if (!best || s.gCol > best.gCol) best = s;
    } else {
      break;
    }
  }
  return best;
}

function joinLogicalSource(sourceRoot, name) {
  const n = String(name).replace(/\\/g, '/');
  if (/^[a-z][a-z0-9+.-]*:/i.test(n) || n.startsWith('/')) return pathPosix.normalize(n);
  const root = String(sourceRoot || '').replace(/\\/g, '/');
  return pathPosix.normalize(root ? `${root}/${n}` : n);
}

function buildLineStarts(text) {
  const starts = [0];
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === '\n') starts.push(i + 1);
  }
  return starts;
}

function lineColFromStarts(starts, index) {
  let lo = 0;
  let hi = starts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (starts[mid] <= index) lo = mid;
    else hi = mid - 1;
  }
  const line0 = lo;
  return { line0, col0: index - starts[line0] };
}

/** 以脚本中最后一个有效 sourceMappingURL 解析映射，对每个凭据命中输出逆向定位条目。 */
function scanCredentialsInScript(text, scriptRel, scriptAbs, out) {
  const re = new RegExp(CRED_RE_SOURCE, 'g');
  const matches = [];
  let m;
  while ((m = re.exec(text)) !== null) matches.push(m);
  if (matches.length === 0) return;

  const refs = extractSourceMapRefs(text);
  const visited = new Set();
  const scriptDir = dirname(scriptAbs);
  let model = null;
  for (let i = refs.length - 1; i >= 0; i -= 1) {
    const candidate = loadMapRef(refs[i], scriptDir, visited);
    if (candidate) {
      model = candidate; // 最后一个可解析的有效声明优先
      break;
    }
  }

  const lineStarts = buildLineStarts(text);
  for (const match of matches) {
    const token = match[0];
    const { line0, col0 } = lineColFromStarts(lineStarts, match.index);
    const entry = {
      file: scriptRel,
      line: line0 + 1,
      column: col0 + 1,
      source: null,
      source_line: 0,
      source_column: 0,
      confirmed: false,
    };
    if (model) {
      const seg = mapLookup(model, line0, col0);
      if (seg && seg.srcIdx !== undefined && seg.owner) {
        const owner = seg.owner;
        const sourceName = owner.sources[seg.srcIdx];
        if (typeof sourceName === 'string') entry.source = joinLogicalSource(owner.sourceRoot, sourceName);
        entry.source_line = seg.srcLine + 1; // 输出统一 1-based
        entry.source_column = seg.srcCol + 1;
        const content = owner.sourcesContent ? owner.sourcesContent[seg.srcIdx] : null;
        if (typeof content === 'string') {
          const sourceLines = content.split(/\r\n|\n|\r/);
          const sourceLineText = sourceLines[seg.srcLine];
          if (typeof sourceLineText === 'string') {
            entry.confirmed = sourceLineText.startsWith(token, seg.srcCol);
          }
        }
      }
    }
    out.push(entry);
  }
}

/* ----------------------- 基准与命令行 ----------------------- */

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanSatPolicies(src);
  const a = auditGroundDist(dir);
  return {
    ok: true,
    policies: (c.config.policies || []).length,
    removed: c.removed,
    duplicate_scenes: c.duplicate_scenes.length,
    relay_cycles: c.relay_cycles.length,
    orphan_assets: a.orphan_assets.length,
    broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length,
    module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') {
    return cleanSatPolicies(JSON.parse(readFileSync(a, 'utf8')));
  }
  if (cmd === 'audit') {
    return auditGroundDist(a);
  }
  if (cmd === 'bench') {
    return benchmark(a, b);
  }
  throw new Error('usage: node satguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : null;
if (invokedPath && import.meta.url === pathToFileURL(invokedPath).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (err) {
    process.stderr.write(`satguard: ${err && err.stack ? err.stack : String(err)}\n`);
    process.exitCode = 1;
  }
}
