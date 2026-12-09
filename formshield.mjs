import { cleanHtml, cleanStyle, idPattern, list, object, record, safeUrl, scrubKeys } from "./policy.mjs";
import { validExpression, unavailable } from "./expressions.mjs";
import { releaseReport } from "./release.mjs";
import { launch } from "./cli.mjs";

function clean(raw) {
  const config = object(raw);
  const report = { ok: true, config, blocked_endpoints: 0, blocked_expressions: 0, sanitized_fields: 0, removed_keys: 0 };
  scrubKeys(config, report);
  const violations = new Set();
  const fieldNames = new Set(Object.keys(object(config.schema?.properties)).filter((name) =>
    /^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(name) && !unavailable.has(name)));
  function expression(target, field, owner) {
    if (!Object.hasOwn(target, field) || validExpression(target[field], fieldNames)) return;
    delete target[field];
    report.blocked_expressions++;
    violations.add(owner + ":" + field);
  }
  function presentation(target, field, sanitize, owner) {
    if (!Object.hasOwn(target, field)) return;
    const result = sanitize(target[field]);
    if (result === target[field]) return;
    target[field] = result;
    report.sanitized_fields++;
    violations.add(owner + ":" + field);
  }
  function endpoint(target, field, owner, valid) {
    if (!Object.hasOwn(target, field) || valid(target[field])) return;
    delete target[field];
    report.blocked_endpoints++;
    violations.add(owner + ":" + field);
  }
  const validSelector = (name) => typeof name === "string" && idPattern.test(name) && !unavailable.has(name);
  for (const [index, field] of list(config.fields).entries()) {
    if (!record(field)) continue;
    const owner = "field:" + (typeof field.id === "string" ? field.id : index);
    for (const key of ["visibleWhen", "validateWhen"]) expression(field, key, owner);
    endpoint(field, "dataSource", owner, (source) => record(source) && safeUrl(source.url) &&
      ["labelKey", "valueKey"].every((key) => !Object.hasOwn(source, key) || validSelector(source[key])) &&
      (!Object.hasOwn(source, "dependsOn") ||
        (Array.isArray(source.dependsOn) && source.dependsOn.every((name) => fieldNames.has(name)))));
    for (const key of ["hint", "helpHtml"]) presentation(field, key, cleanHtml, owner);
    presentation(field, "helpStyle", cleanStyle, owner);
  }
  for (const [index, step] of list(config.workflow).entries()) {
    if (record(step)) expression(step, "when", "step:" + (typeof step.id === "string" ? step.id : index));
  }
  endpoint(config, "submit", "form", (submit) => record(submit) && safeUrl(submit.url));
  report.form_violations = [...violations].sort();
  return report;
}

const audit = (root) => releaseReport(root, "form-release.json",
  [["controls", "control", false], ["chunks", "chunk", false]], ["entry", "renderer"]);

launch("formshield", clean, audit, {
  manifest: "form-release.json",
  standalone: "entry",
  assetGroup: "chunks",
  assetPrefix: "chunk:",
  sample(index) {
    return {
      id: "item-" + index, visibleWhen: 'filled(fields.city) && region == "north"',
      validateWhen: "length(city) >= 2",
      dataSource: {
        url: index % 8 ? "https://forms.example.test/options/" + index : "http://forms.example.test/draft",
        dependsOn: ["region"], valueKey: "code", labelKey: "label",
      },
      hint: "<p>Choose a city</p><!-- draft --!>",
      helpStyle: "COLOR: Navy; text-align: center",
    };
  },
  input: (fields) => ({
    schema: { type: "object", properties: { region: { type: "string" }, city: { type: "string" } } },
    fields,
    workflow: [{ id: "confirm", when: "filled(city)" }],
  }),
  accepted: (report) => report.config.fields.length - report.blocked_endpoints,
});
