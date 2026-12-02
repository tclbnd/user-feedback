import test from "node:test";
import assert from "node:assert/strict";
import {
  applyPatch,
  evaluateFilter,
  parseFilter,
  parsePath,
  evaluateCase,
  ScimError,
} from "../src/scim.mjs";

const PATCH_URN = "urn:ietf:params:scim:api:messages:2.0:PatchOp";
const ENTERPRISE_URN = "urn:ietf:params:scim:schemas:extension:enterprise:2.0:User";

function patch(Operations) {
  return { schemas: [PATCH_URN], Operations };
}

function baseUser(overrides = {}) {
  return {
    schemas: ["urn:ietf:params:scim:schemas:core:2.0:User"],
    id: "u-1",
    userName: "bjensen",
    displayName: "Babs Jensen",
    active: true,
    name: { givenName: "Barbara", familyName: "Jensen" },
    emails: [
      { value: "b@corp.example", type: "work", primary: true },
      { value: "babs@home.example", type: "home", primary: false },
    ],
    ...overrides,
  };
}

const schema = {
  userName: { mutability: "readWrite", required: true, caseExact: true },
  displayName: { mutability: "readWrite" },
  title: { mutability: "readWrite" },
  nickName: { mutability: "readOnly" },
  externalId: { mutability: "immutable" },
  emails: { multiValued: true },
  "emails.value": { caseExact: false },
  [`${ENTERPRISE_URN}:employeeNumber`]: { mutability: "immutable" },
  [`${ENTERPRISE_URN}:department`]: { mutability: "readWrite" },
};

function expectScim(fn, scimType) {
  try {
    fn();
    assert.fail("expected ScimError " + scimType);
  } catch (err) {
    assert.ok(err instanceof ScimError, "expected ScimError, got " + err);
    assert.equal(err.scimType, scimType);
  }
}

// ---------------------------------------------------------------------------
// Parser: precedence NOT > AND > OR (RFC 7644 §3.4.2.2)
// ---------------------------------------------------------------------------

test("parseFilter builds precedence tree: not > and > or", () => {
  const ast = parseFilter('a eq "1" or b eq "2" and not (c pr)');
  assert.equal(ast.type, "or");
  assert.equal(ast.left.type, "comp");
  assert.equal(ast.right.type, "and");
  assert.equal(ast.right.left.type, "comp");
  assert.equal(ast.right.right.type, "not");
});

test("parseFilter accepts parentheses and case-insensitive operators/names", () => {
  const ast = parseFilter('(userName Eq "x" Or active Eq true) And meta Pr');
  assert.equal(ast.type, "and");
  assert.equal(ast.left.type, "or");
  assert.equal(ast.right.path.attr, "meta");
});

test("parseFilter rejects malformed expressions", () => {
  expectScim(() => parseFilter("userName eq"), "invalidFilter");
  expectScim(() => parseFilter("userName eq \"unterminated"), "invalidFilter");
  expectScim(() => parseFilter("a eq 1 and"), "invalidFilter");
  expectScim(() => parseFilter("a eq 1 )"), "invalidFilter");
  expectScim(() => parseFilter(""), "invalidFilter");
});

test("parsePath handles valuePath, sub-attributes and schema URN prefixes", () => {
  const vp = parsePath('emails[type eq "work" and primary eq true].value');
  assert.equal(vp.uri, null);
  assert.equal(vp.attr, "emails");
  assert.equal(vp.subAttr, null);
  assert.equal(vp.tailSubAttr, "value");
  assert.equal(vp.filter.type, "and");
  const simple = parsePath('emails[type eq "work"]');
  assert.equal(simple.attr, "emails");
  assert.equal(simple.tailSubAttr, null);
  assert.equal(simple.filter.type, "comp");
  const ext = parsePath(`${ENTERPRISE_URN}:department`);
  assert.equal(ext.uri, ENTERPRISE_URN);
  assert.equal(ext.attr, "department");
  const sub = parsePath("name.givenName");
  assert.equal(sub.attr, "name");
  assert.equal(sub.subAttr, "givenName");
  expectScim(() => parsePath(""), "invalidPath");
  expectScim(() => parsePath("emails[bad syntax]"), "invalidPath");
});

// ---------------------------------------------------------------------------
// Filter evaluation (RFC 7644 §3.4.2.2)
// ---------------------------------------------------------------------------

test("comparison operators eq/ne/co/sw/ew are case-insensitive by default", () => {
  const user = baseUser();
  assert.equal(evaluateFilter('userName eq "BJENSEN"', user, schema), false); // userName is caseExact
  assert.equal(evaluateFilter('displayName eq "babs jensen"', user), true);
  assert.equal(evaluateFilter('displayName ne "other"', user), true);
  assert.equal(evaluateFilter('displayName co "JENS"', user), true);
  assert.equal(evaluateFilter('displayName sw "BABS"', user), true);
  assert.equal(evaluateFilter('displayName ew "jensen"', user), true);
});

test("pr, booleans, numbers and null literals evaluate correctly", () => {
  const user = baseUser({ title: null });
  assert.equal(evaluateFilter("userName pr", user), true);
  assert.equal(evaluateFilter("title pr", user), false);
  assert.equal(evaluateFilter("missing pr", user), false);
  assert.equal(evaluateFilter("active eq true", user), true);
  assert.equal(evaluateFilter("active ne false", user), true);
  assert.equal(evaluateFilter("title eq null", user), true);
  assert.equal(evaluateFilter("title ne null", user), false);
  assert.equal(evaluateFilter("missing eq null", user), true);
});

test("ordering operators support numbers and DateTime, reject boolean/null", () => {
  const user = baseUser({
    age: 42,
    meta: { created: "2025-01-10T08:00:00Z" },
  });
  assert.equal(evaluateFilter("age gt 40", user), true);
  assert.equal(evaluateFilter("age le 42", user), true);
  assert.equal(evaluateFilter('meta.created ge "2025-01-01T00:00:00Z"', user), true);
  assert.equal(evaluateFilter('meta.created lt "2026-01-01T00:00:00Z"', user), true);
  expectScim(() => evaluateFilter("active gt true", user), "invalidFilter");
  expectScim(() => evaluateFilter("title ge null", user), "invalidFilter");
});

test("logical precedence: or binds looser than and, not binds tightest", () => {
  const user = baseUser({ active: false });
  // false or (true and true-ish) => true
  assert.equal(evaluateFilter('active eq true or userName pr and displayName pr', user), true);
  // (false or true) and false => false
  assert.equal(evaluateFilter("(active eq true or userName pr) and active eq true", user), false);
  assert.equal(evaluateFilter("not (active eq true)", user), true);
});

test("valuePath locates complex array items, with and without tail sub-attribute", () => {
  const user = baseUser();
  assert.equal(evaluateFilter('emails[type eq "work"]', user), true);
  assert.equal(evaluateFilter('emails[type eq "work"].value pr', user), true);
  assert.equal(evaluateFilter('emails[type eq "work" and primary eq true]', user), true);
  assert.equal(evaluateFilter('emails[type eq "mobile"]', user), false);
  assert.equal(evaluateFilter('not (emails[type eq "home"])', user), false);
});

test("filters resolve schema URN extension attributes", () => {
  const user = baseUser({
    schemas: ["urn:ietf:params:scim:schemas:core:2.0:User", ENTERPRISE_URN],
    [ENTERPRISE_URN]: { department: "Platform", costCenter: "CC-1" },
  });
  assert.equal(evaluateFilter(`${ENTERPRISE_URN}:department sw "plat"`, user), true);
  assert.equal(evaluateFilter(`${ENTERPRISE_URN}:costCenter eq "CC-1"`, user), true);
  assert.equal(evaluateFilter(`${ENTERPRISE_URN}:missing pr`, user), false);
});

test("ne on a missing attribute is true (negation of eq)", () => {
  const user = baseUser();
  assert.equal(evaluateFilter('nickName ne "ghost"', user), true);
  assert.equal(evaluateFilter('nickName eq "ghost"', user), false);
});

// ---------------------------------------------------------------------------
// PatchOp: replace
// ---------------------------------------------------------------------------

test("basic top-level replace updates displayName without touching the input", () => {
  const res = baseUser();
  const next = applyPatch(res, patch([{ op: "replace", path: "displayName", value: "Ada Lovelace" }]));
  assert.equal(next.displayName, "Ada Lovelace");
  assert.equal(res.displayName, "Babs Jensen");
});

test("sequential top-level replaces keep the final value", () => {
  const next = applyPatch(
    baseUser(),
    patch([
      { op: "replace", path: "title", value: "Senior Engineer" },
      { op: "replace", path: "displayName", value: "Ada" },
    ]),
  );
  assert.equal(next.title, "Senior Engineer");
  assert.equal(next.displayName, "Ada");
});

test("replace through valuePath targets the matching sub-attribute", () => {
  const next = applyPatch(
    baseUser(),
    patch([{ op: "replace", path: 'emails[type eq "work" and primary eq true].value', value: "new@corp.example" }]),
  );
  assert.equal(next.emails[0].value, "new@corp.example");
  assert.equal(next.emails[1].value, "babs@home.example");
});

test("replace valuePath without sub-attribute fails with tooMany on multiple matches", () => {
  const res = baseUser();
  expectScim(
    () => applyPatch(res, patch([{ op: "replace", path: "emails[primary pr]", value: { value: "x" } }]), schema),
    "tooMany",
  );
});

test("replace valuePath without sub-attribute succeeds on a single match", () => {
  const next = applyPatch(
    baseUser(),
    patch([{ op: "replace", path: 'emails[type eq "home"]', value: { value: "home2@example.com", type: "home" } }]),
  );
  assert.equal(next.emails[1].value, "home2@example.com");
  assert.equal(next.emails[1].type, "home");
});

test("replace on valuePath matching zero items fails with noTarget", () => {
  expectScim(
    () => applyPatch(baseUser(), patch([{ op: "replace", path: 'emails[type eq "mobile"].value', value: "x" }])),
    "noTarget",
  );
});

test("replace without a path deep-merges complex attributes", () => {
  const next = applyPatch(
    baseUser(),
    patch([{ op: "replace", value: { name: { middleName: "Jane" }, title: "Staff Eng" } }]),
  );
  assert.deepEqual(next.name, { givenName: "Barbara", familyName: "Jensen", middleName: "Jane" });
  assert.equal(next.title, "Staff Eng");
});

// ---------------------------------------------------------------------------
// PatchOp: add (merge + dedupe + primary + schema URN sync)
// ---------------------------------------------------------------------------

test("add appends to multi-valued arrays and deep-deduplicates", () => {
  const next = applyPatch(
    baseUser(),
    patch([
      {
        op: "add",
        path: "emails",
        value: [
          { value: "b@corp.example", type: "work", primary: true },
          { value: "oncall@corp.example", type: "pager", primary: true },
        ],
      },
    ]),
  );
  assert.equal(next.emails.length, 3);
  assert.deepEqual(next.emails[2], { value: "oncall@corp.example", type: "pager", primary: true });
  // The duplicate work entry was not appended.
  assert.equal(next.emails.filter((e) => e.type === "work").length, 1);
});

test("add with primary=true only clears siblings of the same type", () => {
  const next = applyPatch(
    baseUser(),
    patch([{ op: "add", path: "emails", value: [{ value: "oncall@corp.example", type: "pager", primary: true }] }]),
  );
  const work = next.emails.find((e) => e.type === "work");
  const pager = next.emails.find((e) => e.type === "pager");
  assert.equal(work.primary, true);
  assert.equal(pager.primary, true);
});

test("add to a singular attribute creates it; add on populated singular replaces it", () => {
  const withTitle = applyPatch(baseUser(), patch([{ op: "add", path: "title", value: "Eng" }]));
  assert.equal(withTitle.title, "Eng");
  const replaced = applyPatch(withTitle, patch([{ op: "add", path: "title", value: "Senior" }]));
  assert.equal(replaced.title, "Senior");
});

test("add sub-attribute extends a complex attribute", () => {
  const next = applyPatch(baseUser(), patch([{ op: "add", path: "name.middleName", value: "Jane" }]));
  assert.equal(next.name.middleName, "Jane");
  assert.equal(next.name.givenName, "Barbara");
});

test("add through a valuePath updates matched items", () => {
  const next = applyPatch(
    baseUser(),
    patch([{ op: "add", path: 'emails[type eq "work"]', value: { display: "Work mailbox" } }]),
  );
  assert.equal(next.emails[0].display, "Work mailbox");
  assert.equal(next.emails[1].display, undefined);
});

test("add under an extension URN writes the object and registers the schema", () => {
  const next = applyPatch(
    baseUser(),
    patch([{ op: "add", path: `${ENTERPRISE_URN}:department`, value: "Platform" }]),
    schema,
  );
  assert.ok(next.schemas.includes(ENTERPRISE_URN));
  assert.equal(next[ENTERPRISE_URN].department, "Platform");
});

// ---------------------------------------------------------------------------
// PatchOp: remove
// ---------------------------------------------------------------------------

test("remove a valuePath deletes matched items and unassigns emptied arrays", () => {
  const next = applyPatch(baseUser(), patch([{ op: "remove", path: 'emails[type eq "home"]' }]));
  assert.equal(next.emails.length, 1);
  assert.equal(next.emails[0].type, "work");
  const emptied = applyPatch(
    baseUser(),
    patch([{ op: "remove", path: "emails[primary pr]" }]),
  );
  assert.equal(emptied.emails, undefined);
});

test("remove a valuePath tail sub-attribute only clears that sub-attribute", () => {
  const next = applyPatch(baseUser(), patch([{ op: "remove", path: 'emails[type eq "home"].primary' }]));
  assert.equal("primary" in next.emails[1], false);
  assert.equal(next.emails[1].value, "babs@home.example");
});

test("remove requires a path and fails on zero matches", () => {
  expectScim(() => applyPatch(baseUser(), patch([{ op: "remove" }])), "noTarget");
  expectScim(() => applyPatch(baseUser(), patch([{ op: "remove", path: 'emails[type eq "mobile"]' }])), "noTarget");
  expectScim(() => applyPatch(baseUser(), patch([{ op: "remove", path: "missing" }])), "noTarget");
});

test("remove of a sub-attribute and of a plain attribute work", () => {
  const sub = applyPatch(baseUser(), patch([{ op: "remove", path: "name.familyName" }]));
  assert.equal(sub.name.familyName, undefined);
  assert.equal(sub.name.givenName, "Barbara");
  const whole = applyPatch(baseUser(), patch([{ op: "remove", path: "displayName" }]));
  assert.equal(whole.displayName, undefined);
});

test("removing the last extension attribute unregisters the extension schema", () => {
  const seeded = {
    ...baseUser(),
    schemas: ["urn:ietf:params:scim:schemas:core:2.0:User", ENTERPRISE_URN],
    [ENTERPRISE_URN]: { department: "Platform" },
  };
  const next = applyPatch(seeded, patch([{ op: "remove", path: `${ENTERPRISE_URN}:department` }]), schema);
  assert.equal(next[ENTERPRISE_URN], undefined);
  assert.equal(next.schemas.includes(ENTERPRISE_URN), false);
});

// ---------------------------------------------------------------------------
// Mutability: readOnly / immutable / required (RFC 7644 §3.12, §2.4)
// ---------------------------------------------------------------------------

test("id and meta are always readOnly", () => {
  expectScim(() => applyPatch(baseUser(), patch([{ op: "replace", path: "id", value: "x" }])), "mutability");
  expectScim(() => applyPatch(baseUser(), patch([{ op: "remove", path: "id" }])), "mutability");
  expectScim(() => applyPatch(baseUser(), patch([{ op: "replace", value: { meta: { resourceType: "X" } } }])), "mutability");
});

test("schema-declared readOnly attributes reject writes and removals", () => {
  expectScim(
    () => applyPatch(baseUser(), patch([{ op: "replace", path: "nickName", value: "Babs" }]), schema),
    "mutability",
  );
  const res = baseUser({ nickName: "Babs" });
  expectScim(() => applyPatch(res, patch([{ op: "remove", path: "nickName" }]), schema), "mutability");
});

test("immutable attributes accept an initial add but reject later changes/removal", () => {
  const created = applyPatch(
    baseUser(),
    patch([{ op: "add", path: `${ENTERPRISE_URN}:employeeNumber`, value: "E-1" }]),
    schema,
  );
  assert.equal(created[ENTERPRISE_URN].employeeNumber, "E-1");
  const populated = {
    ...created,
    schemas: created.schemas,
  };
  expectScim(
    () => applyPatch(populated, patch([{ op: "replace", path: `${ENTERPRISE_URN}:employeeNumber`, value: "E-2" }]), schema),
    "mutability",
  );
  expectScim(
    () => applyPatch(populated, patch([{ op: "remove", path: `${ENTERPRISE_URN}:employeeNumber` }]), schema),
    "mutability",
  );
  // An unpopulated immutable attribute may be removed without error.
  const empty = applyPatch(created, patch([{ op: "remove", path: `${ENTERPRISE_URN}:department` }]), schema);
  assert.equal(empty[ENTERPRISE_URN].employeeNumber, "E-1");
});

test("required populated attributes cannot be removed", () => {
  expectScim(() => applyPatch(baseUser(), patch([{ op: "remove", path: "userName" }]), schema), "mutability");
});

// ---------------------------------------------------------------------------
// Syntax / value validation and atomic rollback
// ---------------------------------------------------------------------------

test("patch envelope validation", () => {
  expectScim(() => applyPatch(baseUser(), { Operations: [] }), "invalidSyntax");
  expectScim(
    () => applyPatch(baseUser(), { schemas: ["urn:other"], Operations: [{ op: "replace", path: "x", value: 1 }] }),
    "invalidSyntax",
  );
  expectScim(() => applyPatch(baseUser(), patch([{ op: "frobnicate", path: "x", value: 1 }])), "invalidSyntax");
  expectScim(() => applyPatch(baseUser(), patch([{ op: "replace", path: "x" }])), "invalidValue");
  expectScim(() => applyPatch(baseUser(), patch([{ op: "add", path: "x", value: null }])), "invalidValue");
});

test("a failing operation rolls the whole resource back atomically", () => {
  const res = baseUser({ nickName: "Babs" });
  const snapshot = structuredClone(res);
  expectScim(
    () =>
      applyPatch(
        res,
        patch([
          { op: "replace", path: "displayName", value: "Changed" },
          { op: "replace", path: "id", value: "forbidden" },
        ]),
        schema,
      ),
    "mutability",
  );
  assert.deepEqual(res, snapshot);
});

test("atomic rollback also covers valuePath noTarget late in the batch", () => {
  const res = baseUser();
  const snapshot = structuredClone(res);
  expectScim(
    () =>
      applyPatch(
        res,
        patch([
          { op: "add", path: "title", value: "Eng" },
          { op: "remove", path: 'emails[type eq "mobile"]' },
        ]),
      ),
    "noTarget",
  );
  assert.deepEqual(res, snapshot);
});

// ---------------------------------------------------------------------------
// End-to-end case runner (the CLI contract)
// ---------------------------------------------------------------------------

test("evaluateCase reports untouched resource and scimType on failure", () => {
  const rep = evaluateCase({
    name: "rollback",
    resource: baseUser(),
    schema,
    patch: patch([{ op: "replace", path: "id", value: "nope" }]),
    filters: ["userName pr"],
  });
  assert.equal(rep.valid, false);
  assert.equal(rep.scimType, "mutability");
  assert.ok(rep.error.length > 0);
  assert.equal(rep.resource.id, "u-1");
  assert.deepEqual(rep.filter_results, []);
});

test("evaluateCase evaluates filters on the patched resource", () => {
  const rep = evaluateCase({
    name: "ok",
    resource: baseUser(),
    patch: patch([{ op: "replace", path: "displayName", value: "Renamed" }]),
    filters: ['displayName eq "renamed"', "missing pr"],
  });
  assert.equal(rep.valid, true);
  assert.deepEqual(rep.filter_results, [true, false]);
});

test("full workflow fixture succeeds with all filters true", async () => {
  const fs = await import("node:fs");
  const url = new URL("../fixtures/patch_workflow.json", import.meta.url);
  const c = JSON.parse(fs.readFileSync(url, "utf8"));
  const rep = evaluateCase(c);
  assert.equal(rep.valid, true, rep.error);
  assert.deepEqual(rep.filter_results, [true, true, true]);
  // valuePath replace landed before the home entry was removed.
  assert.equal(rep.resource.emails[0].value, "barbara.j@corp.example");
  assert.equal(rep.resource.emails.some((e) => e.type === "home"), false);
  // Extension URN was registered and the no-path replace deep-merged name.
  assert.ok(rep.resource.schemas.includes(ENTERPRISE_URN));
  assert.equal(rep.resource[ENTERPRISE_URN].department, "Platform");
  assert.equal(rep.resource.name.middleName, "Jane");
  assert.equal(rep.resource.title, "Staff Eng");
});

