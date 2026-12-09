export const unavailable = new Set(["__proto__", "constructor", "prototype"]);

export function validExpression(input) {
  return typeof input === "string" && input.trim().length > 0;
}
