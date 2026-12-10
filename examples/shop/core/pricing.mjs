import { ringB } from '../util/ring-a.mjs';

export function subtotal(items) {
  return items.reduce((sum, item) => sum + item, ringB);
}

export function discount(value) {
  return value * 0.9;
}

export const shipping = 18;

export function taxOf(value) {
  return value * 0.06;
}
