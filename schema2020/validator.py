"""JSON Schema Draft 2020-12 validator (zero third-party dependencies).

Implements the core (refs, dynamic scope, anchors) and validation
applicators of Draft 2020-12, including:

* ``$ref`` coexisting with sibling keywords (siblings are still evaluated);
* ``$dynamicRef`` / ``$dynamicAnchor`` with outermost dynamic-scope lookup;
* ``prefixItems`` together with ``items`` / ``unevaluatedItems``;
* ``unevaluatedProperties`` / ``unevaluatedItems`` driven by annotations that
  only propagate from *passing* branches of applicators;
* strict JSON typing (``True``/``False`` are never numbers) and strict JSON
  equality for ``enum`` / ``const`` / ``uniqueItems``;
* a guard against cyclic references that never descend into the instance.
"""
import math
import re
import sys
from urllib.parse import unquote, urldefrag, urljoin

__all__ = ["SchemaError", "evaluate_case", "validate_instance"]

_RECURSION_LIMIT = 10000

# ---------------------------------------------------------------------------
# Schema traversal descriptors (keyword -> child keys holding subschemas)
# ---------------------------------------------------------------------------
_CHILD_LIST = ("allOf", "anyOf", "oneOf", "prefixItems")
_CHILD_DICT = ("$defs", "dependentSchemas", "properties", "patternProperties")
_CHILD_SINGLE = (
    "items",
    "contains",
    "additionalProperties",
    "unevaluatedProperties",
    "unevaluatedItems",
    "not",
    "if",
    "then",
    "else",
)


class SchemaError(ValueError):
    """Raised when a schema is malformed or a reference cannot be resolved."""


class _Resource:
    """A schema resource addressed by an absolute URI."""

    def __init__(self, uri):
        self.uri = uri
        self.anchors = {}          # plain $anchor name -> node
        self.dynamic_anchors = {}  # $dynamicAnchor name -> node
        self.node = None


class _Registry:
    """All known schema resources plus dynamic-scope machinery."""

    def __init__(self):
        self.resources = {}        # uri (no fragment) -> _Resource
        self.node_resource = {}    # id(node) -> _Resource
        self._dynamic_stack = []   # outermost-first list of _Resource
        self._guard = set()        # (node id, instance path) while following refs

    # -- resource construction ------------------------------------------------
    def add_resource(self, uri, node):
        if uri in self.resources:
            raise SchemaError("duplicate $id %r" % uri)
        res = _Resource(uri)
        res.node = node
        self.resources[uri] = res
        return res

    def assign(self, node, res):
        self.node_resource[id(node)] = res

    def resource_of(self, node):
        return self.node_resource.get(id(node))

    # -- static reference resolution ------------------------------------------
    def resolve(self, ref, base_node):
        base_res = self.resource_of(base_node)
        base_uri = base_res.uri if base_res is not None else ""
        full = urljoin(base_uri, ref)
        uri, frag = urldefrag(full)
        res = self.resources.get(uri)
        if res is None:
            raise SchemaError("unresolvable $ref %r" % ref)
        if frag == "":
            return res.node
        if frag.startswith("/"):
            return self._pointer(res.node, frag, ref)
        name = unquote(frag)
        if name in res.anchors:
            return res.anchors[name]
        if name in res.dynamic_anchors:
            return res.dynamic_anchors[name]
        raise SchemaError("unresolvable $ref %r (no anchor %r)" % (ref, name))

    def resolve_dynamic(self, ref, base_node):
        base_res = self.resource_of(base_node)
        full = urljoin(base_res.uri if base_res is not None else "", ref)
        uri, frag = urldefrag(full)
        res = self.resources.get(uri)
        if res is None:
            raise SchemaError("unresolvable $dynamicRef %r" % ref)
        if frag == "":
            return res.node
        if frag.startswith("/"):
            return self._pointer(res.node, frag, ref)
        name = unquote(frag)
        if name in res.dynamic_anchors:
            target = res.dynamic_anchors[name]
            # Outermost-first dynamic scope: the nearest enclosing resource
            # (top of stack) that carries a matching dynamic anchor wins.
            for scope_res in reversed(self._dynamic_stack):
                if name in scope_res.dynamic_anchors:
                    target = scope_res.dynamic_anchors[name]
                    break
            return target
        # No matching dynamic anchor at the static target: fall back to the
        # normal static resolution rules (plain anchor / error).
        if name in res.anchors:
            return res.anchors[name]
        # Last resort: a dynamic anchor of that name may still exist in the
        # enclosing dynamic scope even if the static target lacks one.
        for scope_res in reversed(self._dynamic_stack):
            if name in scope_res.dynamic_anchors:
                return scope_res.dynamic_anchors[name]
        raise SchemaError("unresolvable $dynamicRef %r" % ref)

    @staticmethod
    def _pointer(root, fragment, ref):
        cur = root
        for raw in fragment.split("/")[1:]:
            part = unquote(raw).replace("~1", "/").replace("~0", "~")
            if isinstance(cur, list):
                if not re.fullmatch(r"0|([1-9][0-9]*)", part):
                    raise SchemaError("invalid JSON pointer %r" % ref)
                idx = int(part)
                if idx >= len(cur):
                    raise SchemaError("unresolvable $ref %r" % ref)
                cur = cur[idx]
            elif isinstance(cur, dict):
                if part not in cur:
                    raise SchemaError("unresolvable $ref %r" % ref)
                cur = cur[part]
            else:
                raise SchemaError("unresolvable $ref %r" % ref)
        return cur

    # -- cycle guard / dynamic scope ------------------------------------------
    def enter_ref(self, node, path):
        key = (id(node), path)
        if key in self._guard:
            raise SchemaError("cyclic $ref detected")
        self._guard.add(key)
        return key

    def leave_ref(self, key):
        self._guard.discard(key)

    def push_scope(self, res):
        self._dynamic_stack.append(res)

    def pop_scope(self):
        self._dynamic_stack.pop()


def _build_registry(root, registry=None):
    reg = _Registry()

    def walk(node, enclosing=None):
        if not isinstance(node, dict):
            return
        res = enclosing
        if "$id" in node:
            raw_id = node["$id"]
            if not isinstance(raw_id, str) or not raw_id or raw_id.startswith("#"):
                raise SchemaError("$id must be a non-fragment URI string")
            uri, frag = urldefrag(raw_id)
            if frag:
                raise SchemaError("$id must not contain a fragment")
            res = reg.add_resource(uri, node)
        # Every node belongs to its nearest enclosing schema resource.
        reg.assign(node, res)
        for key in ("$anchor", "$dynamicAnchor"):
            if key in node:
                name = node[key]
                if not isinstance(name, str) or not name or name.startswith("#"):
                    raise SchemaError("%s must be a plain-name string" % key)
                if res is None:
                    raise SchemaError("%s cannot be resolved without an enclosing $id" % key)
                table = res.anchors if key == "$anchor" else res.dynamic_anchors
                if name in table:
                    raise SchemaError("duplicate %s %r" % (key, name))
                table[name] = node
        for key in _CHILD_SINGLE:
            if key in node and isinstance(node[key], (dict, bool)):
                walk(node[key], res)
        for key in _CHILD_LIST:
            if key in node:
                for child in node[key]:
                    walk(child, res)
        for key in _CHILD_DICT:
            if key in node:
                for child in node[key].values():
                    walk(child, res)

    # Implicit root resource so an $id-less root (and its anchors) has a home.
    root_res = None
    if isinstance(root, dict) and "$id" not in root:
        root_res = reg.add_resource("", root)
    walk(root, root_res)
    if reg.resource_of(root) is None:
        root_res = reg.add_resource("", root)
        reg.assign(root, root_res)

    for ext in (registry or {}).values():
        if not isinstance(ext, (dict, bool)):
            raise SchemaError("registry resources must be schemas")
        walk(ext)
        if reg.resource_of(ext) is None:
            raise SchemaError("registry resource requires an $id")
    return reg


# ---------------------------------------------------------------------------
# JSON value semantics
# ---------------------------------------------------------------------------
def _type_of(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        if not math.isfinite(value):
            return "number"
        return "integer" if value.is_integer() else "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _matches_type(value, type_name):
    t = _type_of(value)
    if type_name == "number":
        return t in ("integer", "number")
    return t == type_name


def json_equal(a, b):
    """Strict JSON equality: booleans are not numbers; 1 == 1.0."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, str) or isinstance(b, str):
        return isinstance(a, str) and isinstance(b, str) and a == b
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    return False


def _is_multiple(value, divisor):
    if divisor == 0:
        return False
    if isinstance(value, int) and isinstance(divisor, int):
        return value % divisor == 0
    q = value / divisor
    return math.isclose(q, round(q), rel_tol=0.0, abs_tol=1e-12)


# ---------------------------------------------------------------------------
# Validation result
# ---------------------------------------------------------------------------
class _Result:
    __slots__ = ("valid", "errors", "props", "items", "all_items")

    def __init__(self):
        self.valid = True
        self.errors = []
        self.props = set()
        self.items = set()
        self.all_items = False

    def fail(self, msg):
        self.valid = False
        self.errors.append(msg)
        return self

    def absorb(self, other):
        """Roll up a *child-location* result: errors propagate, annotations do
        not (annotations are scoped to one node evaluating one instance)."""
        if not other.valid:
            self.valid = False
            self.errors.extend(other.errors)
        return self

    def merge(self, other):
        """Combine results of sibling keywords/branches evaluating the *same*
        instance: errors and passing annotations both propagate."""
        if not other.valid:
            self.valid = False
            self.errors.extend(other.errors)
        if other.valid:
            self.props |= other.props
            self.items |= other.items
            self.all_items = self.all_items or other.all_items
        return self


_PATTERN_CACHE = {}


def _compile_pattern(pattern):
    if pattern not in _PATTERN_CACHE:
        try:
            _PATTERN_CACHE[pattern] = re.compile(pattern)
        except re.error as exc:
            raise SchemaError("invalid regex %r: %s" % (pattern, exc))
    return _PATTERN_CACHE[pattern]


def _require(cond, msg):
    if not cond:
        raise SchemaError(msg)


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------
class Validator:
    def __init__(self, schema, registry=None):
        self.root = schema
        self.registry = _build_registry(schema, registry)
        # The initial dynamic scope contains the root schema resource.
        root_res = self.registry.resource_of(schema)
        if root_res is not None:
            self.registry.push_scope(root_res)

    def validate(self, instance):
        result = _Result()
        self._run(self.root, instance, (), result)
        return result

    # -- entry point -----------------------------------------------------------
    def _run(self, node, inst, path, out):
        if isinstance(node, bool):
            if not node:
                out.fail("%s: false schema" % self._loc(path))
            return out
        if not isinstance(node, dict):
            raise SchemaError("schema must be an object or boolean")
        self._run_object(node, inst, path, out)
        return out

    @staticmethod
    def _loc(path):
        return "#" + "".join("/%s" % p for p in path) if path else "#"

    def _run_object(self, s, inst, path, out):
        # --- core: refs (sibling keywords are still evaluated afterwards) ---
        if "$ref" in s:
            target = self.registry.resolve(s["$ref"], s)
            out.merge(self._follow_ref(target, inst, path))
        if "$dynamicRef" in s:
            # The dynamic scope starts with the root resource (Validator ctor);
            # the ref chain plus the cycle guard supply the rest at runtime.
            target = self.registry.resolve_dynamic(s["$dynamicRef"], s)
            out.merge(self._follow_ref(target, inst, path))

        # --- type / enum / const ---
        if "type" in s:
            types = s["type"]
            if isinstance(types, str):
                types = [types]
            _require(isinstance(types, list) and types,
                     "'type' must be a string or non-empty array")
            for t in types:
                _require(t in ("null", "boolean", "object", "array", "number",
                               "string", "integer"), "unknown type %r" % t)
            if not any(_matches_type(inst, t) for t in types):
                out.fail("%s: expected type %r, got %s"
                         % (self._loc(path), s["type"], _type_of(inst)))
        if "enum" in s:
            _require(isinstance(s["enum"], list), "'enum' must be an array")
            if not any(json_equal(inst, cand) for cand in s["enum"]):
                out.fail("%s: value not in enum" % self._loc(path))
        if "const" in s and not json_equal(inst, s["const"]):
            out.fail("%s: value does not match const" % self._loc(path))

        # --- numeric assertions (booleans are never numbers) ---
        if isinstance(inst, (int, float)) and not isinstance(inst, bool):
            if "minimum" in s and inst < s["minimum"]:
                out.fail("%s: %s < minimum %s" % (self._loc(path), inst, s["minimum"]))
            if "maximum" in s and inst > s["maximum"]:
                out.fail("%s: %s > maximum %s" % (self._loc(path), inst, s["maximum"]))
            if "exclusiveMinimum" in s and inst <= s["exclusiveMinimum"]:
                out.fail("%s: %s <= exclusiveMinimum" % (self._loc(path), inst))
            if "exclusiveMaximum" in s and inst >= s["exclusiveMaximum"]:
                out.fail("%s: %s >= exclusiveMaximum" % (self._loc(path), inst))
            if "multipleOf" in s and not _is_multiple(inst, s["multipleOf"]):
                out.fail("%s: %s is not a multiple of %s"
                         % (self._loc(path), inst, s["multipleOf"]))

        # --- string assertions ---
        if isinstance(inst, str):
            if "minLength" in s and len(inst) < s["minLength"]:
                out.fail("%s: shorter than minLength %s" % (self._loc(path), s["minLength"]))
            if "maxLength" in s and len(inst) > s["maxLength"]:
                out.fail("%s: longer than maxLength %s" % (self._loc(path), s["maxLength"]))
            if "pattern" in s:
                rx = _compile_pattern(s["pattern"])
                if rx.search(inst) is None:
                    out.fail("%s: does not match pattern %r" % (self._loc(path), s["pattern"]))

        # --- array / object assertions ---
        if isinstance(inst, list):
            self._validate_array(s, inst, path, out)
        if isinstance(inst, dict):
            self._validate_object(s, inst, path, out)

        # --- generic applicators ---
        if "allOf" in s:
            for sub in s["allOf"]:
                self._run(sub, inst, path, out)
        if "anyOf" in s:
            branch_results = [self._sub(sub, inst, path) for sub in s["anyOf"]]
            passing = [r for r in branch_results if r.valid]
            if not passing:
                out.fail("%s: no anyOf branch matched" % self._loc(path))
            else:
                # Annotations come from passing branches only; failures of
                # non-matching branches do not surface as instance errors.
                for r in passing:
                    out.merge(r)
        if "oneOf" in s:
            branch_results = [self._sub(sub, inst, path) for sub in s["oneOf"]]
            matched = [r for r in branch_results if r.valid]
            if len(matched) != 1:
                out.fail("%s: oneOf matched %d branches" % (self._loc(path), len(matched)))
            else:
                out.merge(matched[0])
        if "not" in s:
            if self._sub(s["not"], inst, path).valid:
                out.fail("%s: 'not' schema matched" % self._loc(path))
        if "if" in s:
            cond = self._sub(s["if"], inst, path)
            if cond.valid and "then" in s:
                out.merge(self._sub(s["then"], inst, path))
            elif not cond.valid and "else" in s:
                out.merge(self._sub(s["else"], inst, path))
        if "dependentSchemas" in s and isinstance(inst, dict):
            for name, sub in s["dependentSchemas"].items():
                if name in inst:
                    self._run(sub, inst, path, out)

        # --- unevaluated applicators (see everything gathered above) ---
        if "unevaluatedProperties" in s and isinstance(inst, dict):
            sub = s["unevaluatedProperties"]
            for name in inst:
                if name not in out.props:
                    r = self._sub(sub, inst[name], path + (name,))
                    if r.valid:
                        out.props.add(name)
                    out.absorb(r)
        if "unevaluatedItems" in s and isinstance(inst, list) and not out.all_items:
            sub = s["unevaluatedItems"]
            ok_all = True
            for i, item in enumerate(inst):
                if i not in out.items:
                    r = self._sub(sub, item, path + (i,))
                    if not r.valid:
                        ok_all = False
                    out.absorb(r)
            if ok_all:
                out.items.clear()
                out.all_items = True

    # -- refs ------------------------------------------------------------------
    def _follow_ref(self, target, inst, path):
        # Evaluate in a fresh result so annotations stay scoped to this node
        # instance; the caller (same instance location) merges them upwards.
        # The dynamic scope is managed separately: it starts with the root
        # resource and is extended only when a $dynamicRef enters a resource.
        result = _Result()
        key = self.registry.enter_ref(target, path)
        try:
            self._run(target, inst, path, result)
        finally:
            self.registry.leave_ref(key)
        return result

    def _sub(self, node, inst, path):
        r = _Result()
        self._run(node, inst, path, r)
        return r

    # -- arrays ----------------------------------------------------------------
    def _validate_array(self, s, inst, path, out):
        n = len(inst)
        if "minItems" in s and n < s["minItems"]:
            out.fail("%s: array shorter than minItems" % self._loc(path))
        if "maxItems" in s and n > s["maxItems"]:
            out.fail("%s: array longer than maxItems" % self._loc(path))
        if s.get("uniqueItems") is True:
            for i in range(n):
                duplicate = False
                for j in range(i + 1, n):
                    if json_equal(inst[i], inst[j]):
                        out.fail("%s: items %d and %d are not unique" % (self._loc(path), i, j))
                        duplicate = True
                        break
                if duplicate:
                    break
        if "contains" in s:
            sub = s["contains"]
            hits = []
            for i, item in enumerate(inst):
                if self._sub(sub, item, path + (i,)).valid:
                    hits.append(i)
            min_c = s.get("minContains", 1)
            max_c = s.get("maxContains")
            _require(isinstance(min_c, int) and not isinstance(min_c, bool) and min_c >= 0,
                     "'minContains' must be a non-negative integer")
            if max_c is not None:
                _require(isinstance(max_c, int) and not isinstance(max_c, bool) and max_c >= 0,
                         "'maxContains' must be a non-negative integer")
            if len(hits) < min_c or (max_c is not None and len(hits) > max_c):
                out.fail("%s: contains matched %d item(s)" % (self._loc(path), len(hits)))
            elif hits:
                # contains annotation: the indices it successfully evaluated
                out.items.update(hits)
        if "prefixItems" in s:
            prefixes = s["prefixItems"]
            _require(isinstance(prefixes, list), "'prefixItems' must be an array")
            for i, sub in enumerate(prefixes):
                if i < n:
                    r = self._sub(sub, inst[i], path + (i,))
                    if r.valid:
                        out.items.add(i)
                    out.absorb(r)
        if "items" in s:
            items_schema = s["items"]
            start = len(s["prefixItems"]) if "prefixItems" in s else 0
            ok_all = True
            for i in range(start, n):
                r = self._sub(items_schema, inst[i], path + (i,))
                if not r.valid:
                    ok_all = False
                if r.valid:
                    out.items.add(i)
                out.absorb(r)
            if ok_all and start == 0:
                out.items.clear()
                out.all_items = True

    # -- objects ---------------------------------------------------------------
    def _validate_object(self, s, inst, path, out):
        if "required" in s:
            req = s["required"]
            _require(isinstance(req, list) and all(isinstance(x, str) for x in req),
                     "'required' must be an array of strings")
            if len(set(req)) != len(req):
                raise SchemaError("'required' entries must be unique")
            for name in req:
                if name not in inst:
                    out.fail("%s: missing required property %r" % (self._loc(path), name))
        if "minProperties" in s and len(inst) < s["minProperties"]:
            out.fail("%s: fewer than minProperties" % self._loc(path))
        if "maxProperties" in s and len(inst) > s["maxProperties"]:
            out.fail("%s: more than maxProperties" % self._loc(path))
        if "propertyNames" in s:
            for name in inst:
                if not self._sub(s["propertyNames"], name, path).valid:
                    out.fail("%s: property name %r rejected by propertyNames" % (self._loc(path), name))
        if "dependentRequired" in s:
            for name, deps in s["dependentRequired"].items():
                _require(isinstance(deps, list) and all(isinstance(x, str) for x in deps),
                         "'dependentRequired' values must be arrays of strings")
                if name in inst:
                    for dep in deps:
                        if dep not in inst:
                            out.fail("%s: dependent property %r required by %r"
                                     % (self._loc(path), dep, name))

        matched = set()
        if "properties" in s:
            for name, sub in s["properties"].items():
                if name in inst:
                    r = self._sub(sub, inst[name], path + (name,))
                    if r.valid:
                        out.props.add(name)
                        matched.add(name)
                    out.absorb(r)
        if "patternProperties" in s:
            compiled = [(pat, _compile_pattern(pat), sub)
                        for pat, sub in s["patternProperties"].items()]
            for name, value in inst.items():
                name_matched = False
                for pat, rx, sub in compiled:
                    if rx.search(name):
                        name_matched = True
                        r = self._sub(sub, value, path + (name,))
                        if r.valid:
                            out.props.add(name)
                        out.absorb(r)
                if name_matched:
                    matched.add(name)
        if "additionalProperties" in s:
            sub = s["additionalProperties"]
            for name, value in inst.items():
                if name not in matched:
                    r = self._sub(sub, value, path + (name,))
                    if r.valid:
                        out.props.add(name)
                    out.absorb(r)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def validate_instance(schema, instance, registry=None):
    """Validate one instance; returns the documented result dictionary."""
    validator = Validator(schema, registry=registry)
    result = validator.validate(instance)
    if result.valid:
        props = sorted(result.props) if isinstance(instance, dict) else None
        items = (True if result.all_items else sorted(result.items)) \
            if isinstance(instance, list) else None
        return {"valid": True, "evaluated_properties": props,
                "evaluated_items": items, "error": None}
    return {"valid": False, "evaluated_properties": None,
            "evaluated_items": None, "error": "; ".join(result.errors)}


def evaluate_case(case, default_name="case"):
    """Evaluate a whole case document (as described in the README)."""
    name = case.get("name") if isinstance(case, dict) and isinstance(case.get("name"), str) else default_name
    try:
        if not isinstance(case, dict):
            raise SchemaError("case must be a JSON object")
        schema = case["schema"]
        registry = case.get("registry")
        instances = case.get("instances", [])
        _require(isinstance(instances, list), "'instances' must be an array")
        # Build once so schema errors surface before evaluating instances.
        validator = Validator(schema, registry=registry)
        results, valid_count = [], 0
        for item in instances:
            res = validate_instance(schema, item["data"], registry=registry)
            if res["valid"]:
                valid_count += 1
            results.append({"id": item.get("id"), **res})
        return {"name": name, "schema_valid": True, "error": None,
                "total": len(results), "valid_count": valid_count, "results": results}
    except Exception as exc:  # malformed schema / registry -> whole case fails
        return {"name": name, "schema_valid": False, "error": str(exc),
                "total": 0, "valid_count": 0, "results": []}


if hasattr(sys, "setrecursionlimit"):  # environment guard
    sys.setrecursionlimit(max(sys.getrecursionlimit(), _RECURSION_LIMIT))
