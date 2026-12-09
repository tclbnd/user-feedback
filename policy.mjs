const isRecord = (value) => value && typeof value === 'object' && !Array.isArray(value);
const https = (value) => typeof value === 'string' && /^https:\/\/[^/\s]+/i.test(value);
const strings = (items) => Array.isArray(items) && items.length > 0 &&
  items.every((item) => typeof item === 'string' && item.length > 0);

function preview(value) {
  return typeof value === 'string' ? value.replace(/<!--[\s\S]*?-->/g, '') : '';
}

export function clean(input) {
  if (!Array.isArray(input?.policies)) throw new Error('Expected policies array');
  return input.policies.map((record) => {
    if (!isRecord(record) || typeof record.id !== 'string' || !record.id) {
      return { id: null, accepted: false, reasons: ['policy'] };
    }
    const { id, uploadUrl, callbackUrl = null, maxBytes, expiresSeconds, mime, extensions,
      publicBucket, cors, headers = {}, filenameNote, description } = record;
    const reasons = [];
    if (!https(uploadUrl)) reasons.push('upload-url');
    if (callbackUrl !== null && !https(callbackUrl)) reasons.push('callback-url');
    if (!strings(mime)) reasons.push('mime');
    if (!strings(extensions)) reasons.push('extension');
    if (!Number.isInteger(maxBytes) || maxBytes <= 0) reasons.push('size');
    if (!Number.isInteger(expiresSeconds) || expiresSeconds <= 0) reasons.push('expiry');
    if (typeof publicBucket !== 'boolean' || !Array.isArray(cors)) reasons.push('cors');
    if (!isRecord(headers)) reasons.push('headers');
    if (reasons.length) return { id, accepted: false, reasons };
    return { id, accepted: true, policy: {
      uploadUrl, callbackUrl, maxBytes, expiresSeconds, mime, extensions, publicBucket, cors,
      headers, filenameNote: preview(filenameNote), description: preview(description),
    } };
  });
}
