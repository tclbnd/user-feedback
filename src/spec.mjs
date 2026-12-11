// Project protocol constants: request kinds and the directive fallback tree
// documented in README.md ("指令回退树").

export const REQUEST_KINDS = [
  'script',
  'script-elem',
  'style',
  'style-elem',
  'img',
  'connect',
  'font',
  'frame',
  'worker',
  'object',
  'base-uri',
  'form-action',
  'frame-ancestors',
];

export const KIND_SET = new Set(REQUEST_KINDS);

// Ordered fallback chains: the FIRST directive declared inside a policy wins.
// Every fetch-style chain terminates at default-src; the three navigation /
// embedding directives intentionally have no default-src fallback.
export const FALLBACK_CHAINS = {
  'script-elem': ['script-src-elem', 'script-src', 'default-src'],
  script: ['script-src', 'default-src'],
  'style-elem': ['style-src-elem', 'style-src', 'default-src'],
  style: ['style-src', 'default-src'],
  worker: ['worker-src', 'child-src', 'script-src', 'default-src'],
  frame: ['frame-src', 'child-src', 'default-src'],
  img: ['img-src', 'default-src'],
  connect: ['connect-src', 'default-src'],
  font: ['font-src', 'default-src'],
  object: ['object-src', 'default-src'],
  'base-uri': ['base-uri'],
  'form-action': ['form-action'],
  'frame-ancestors': ['frame-ancestors'],
};

// Non-fetch directives: when undeclared they default to ALLOW and must never
// inherit default-src.
export const NON_FETCH_KINDS = new Set(['base-uri', 'form-action', 'frame-ancestors']);

export const SCRIPT_KINDS = new Set(['script', 'script-elem']);
export const STYLE_KINDS = new Set(['style', 'style-elem']);
export const INLINE_CAPABLE_KINDS = new Set(['script', 'script-elem', 'style', 'style-elem']);

// Audit tags, already in lexicographic output order.
export const AUDIT_TAGS = [
  'MISSING_BASE_URI',
  'MISSING_OBJECT_SRC',
  'UNSAFE_INLINE_SCRIPT',
  'WILDCARD_SCRIPT_HOST',
];

export const AUDIT_TAG_SET = new Set(AUDIT_TAGS);
