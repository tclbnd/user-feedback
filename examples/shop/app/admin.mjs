import { formatMoney, auditTag } from '../core/index.mjs';
import * as rules from '../core/rules.mjs';
import { log } from '../shared/log.mjs';
import '../runtime/polyfill-array.mjs';
import '../runtime/telemetry.mjs';

const picked = Object.keys(rules).length;

export const adminLabel = log(formatMoney(picked) + auditTag);
