export const currency = 'CNY';

export function formatMoney(value) {
  return `${currency} ${value}`;
}

export function formatPercent(value) {
  return `${value}%`;
}
