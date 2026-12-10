import { formatMoney } from '../core/index.mjs';
import * as pricing from '../core/pricing.mjs';
import { log } from '../shared/log.mjs';
import '../runtime/init.mjs';

export const cartLabel = log(formatMoney(pricing.subtotal([120, 80])));
