"""Safe filter-expression evaluator used by recall endpoints.
See README.md (Semantic recall) for the filter expression overview and Vearch pushdown rules.

The expression is parsed with Python's `ast` and only a whitelist of nodes
is allowed — no attribute access, no function calls except a small allowed
set, no name lookups outside the bound context. The result of evaluating
the expression for a given resource (`Resource`) returns truthy/falsy.

Available identifiers in the expression:
  * tags         — list[str]   (resource.tags)
  * name         — str          (resource.name)
  * content      — str
  * notes        — str
  * recall_count — int
  * descriptors  — list[str]
  * test_queries — list[str]
  * candidates   — list[str]
  * <custom field key>  — value of resource.custom[key]; missing -> None

Allowed Python:
  * Literals:        str, int, float, bool, None, list, tuple
  * Boolean ops:     and, or, not
  * Comparisons:     == != < <= > >= in, not in
  * Arithmetic:      + - * / % (rarely useful but harmless)
  * Membership:      `'tag' in tags`, `priority in [1, 2, 3]`
  * Helper calls:    len(x), lower(x), upper(x), startswith(x, y), endswith(x, y), contains(x, y)

Anything else (attribute access, function definitions, lambdas, comprehensions,
imports, indexing) is rejected.
"""

from __future__ import annotations

import ast
from typing import Any

ALLOWED_NODE_TYPES: tuple = (
    ast.Expression, ast.BoolOp, ast.UnaryOp, ast.BinOp, ast.Compare,
    ast.And, ast.Or, ast.Not, ast.UAdd, ast.USub,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod,
    ast.Constant, ast.Name, ast.Load, ast.List, ast.Tuple, ast.Call,
)


def _helper_lower(s: Any) -> str:
    return str(s).lower() if s is not None else ""


def _helper_upper(s: Any) -> str:
    return str(s).upper() if s is not None else ""


def _helper_startswith(s: Any, prefix: Any) -> bool:
    return str(s).startswith(str(prefix)) if s is not None else False


def _helper_endswith(s: Any, suffix: Any) -> bool:
    return str(s).endswith(str(suffix)) if s is not None else False


def _helper_contains(haystack: Any, needle: Any) -> bool:
    if haystack is None or needle is None:
        return False
    return str(needle) in str(haystack)


def _helper_len(x: Any) -> int:
    if x is None:
        return 0
    try:
        return len(x)
    except TypeError:
        return 0


HELPERS: dict[str, Any] = {
    "len": _helper_len,
    "lower": _helper_lower,
    "upper": _helper_upper,
    "startswith": _helper_startswith,
    "endswith": _helper_endswith,
    "contains": _helper_contains,
}


class FilterExpressionError(ValueError):
    pass


def compile_filter(expr: str):
    """Parse and validate the filter expression. Returns a callable
    `f(context: dict) -> bool`. Raises FilterExpressionError on invalid syntax
    or disallowed nodes.

    A blank/None expression compiles to a function that always returns True.
    """
    if expr is None:
        expr_str = ""
    else:
        expr_str = expr.strip()
    if not expr_str:
        return lambda ctx: True

    try:
        tree = ast.parse(expr_str, mode="eval")
    except SyntaxError as e:
        raise FilterExpressionError(f"Syntax error: {e.msg}") from None

    for node in ast.walk(tree):
        if not isinstance(node, ALLOWED_NODE_TYPES):
            raise FilterExpressionError(f"Disallowed expression element: {type(node).__name__}")
        if isinstance(node, ast.Call):
            # Only allow calls to whitelisted helpers via plain Name (no attribute).
            if not isinstance(node.func, ast.Name) or node.func.id not in HELPERS:
                raise FilterExpressionError(
                    f"Only these helpers are allowed: {sorted(HELPERS.keys())}"
                )
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise FilterExpressionError("Names starting with '__' are not allowed")

    code = compile(tree, "<filter>", "eval")

    def evaluator(context: dict) -> bool:
        # Build a scope with helpers + the resource context.
        scope = dict(HELPERS)
        scope.update(context)
        try:
            result = eval(code, {"__builtins__": {}}, scope)
        except Exception:
            return False
        return bool(result)

    return evaluator


def build_resource_context(resource, custom_fields: list | None = None) -> dict:
    """Map a Resource into the dict that the evaluator sees.

    Custom fields not present on the resource fall back to the field's
    `default` (if defined in the pool schema) so a filter referencing the
    field doesn't raise NameError.
    """
    ctx = {
        "name": resource.name,
        "content": resource.content,
        "notes": resource.notes or "",
        "tags": list(resource.tags or []),
        "descriptors": list(resource.descriptors or []),
        "test_queries": list(resource.test_queries or []),
        "candidates": list(resource.candidates or []),
        "recall_count": int(resource.recall_count or 0),
    }
    custom = getattr(resource, "custom", {}) or {}
    if custom_fields:
        for f in custom_fields:
            key = f.key
            if key in custom:
                ctx[key] = custom[key]
            else:
                ctx[key] = f.default
    # Always overlay the raw custom dict so unknown fields still bind.
    for k, v in custom.items():
        if k not in ctx:
            ctx[k] = v
    return ctx


def validate_expression(expr: str) -> tuple[bool, str | None]:
    """Lightweight syntax check used by the API to surface errors at save time."""
    try:
        # Strip placeholders before validating, otherwise `{{value}}` would
        # parse as an empty set comprehension (or worse) under Python AST.
        compile_filter(_strip_placeholders(expr))
        return True, None
    except FilterExpressionError as e:
        return False, str(e)


# ============================================================================
# Placeholder support: filter expressions may reference call-time variables as
# `{{name}}`. They get substituted before the expression is evaluated.
# ============================================================================

import re as _re

PLACEHOLDER_RE = _re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def extract_placeholders(expr: str) -> list[str]:
    """Return a deduplicated list of `{{name}}` placeholders in expression order."""
    if not expr:
        return []
    seen: dict[str, None] = {}
    for m in PLACEHOLDER_RE.finditer(expr):
        seen.setdefault(m.group(1), None)
    return list(seen.keys())


def _strip_placeholders(expr: str) -> str:
    """Replace `{{var}}` with a literal `None` so Python AST validation passes."""
    if not expr:
        return ""
    return PLACEHOLDER_RE.sub("None", expr)


def substitute_placeholders(expr: str, params: dict | None) -> str:
    """Substitute `{{name}}` with the Python literal of `params[name]`.

    Strings are repr'd (so `{{value}}` → `'q_q'`), numbers / bools / None pass
    through, lists become Python list literals, dicts are rejected.
    """
    if not expr:
        return ""
    params = params or {}
    def _emit(name: str) -> str:
        if name not in params:
            raise FilterExpressionError(f"Missing required parameter: {name}")
        v = params[name]
        return _to_py_literal(v, name)
    def _replace(m):
        return _emit(m.group(1))
    return PLACEHOLDER_RE.sub(_replace, expr)


def _to_py_literal(v, name: str) -> str:
    if v is None:
        return "None"
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_to_py_literal(x, name) for x in v) + "]"
    raise FilterExpressionError(f"Parameter '{name}' has unsupported type: {type(v).__name__}")


# ============================================================================
# Vearch 3.3 filter DSL compiler.
#
# Turns a (parameter-substituted) filter expression into a list of clauses
# combined under `query.filter` as logical AND. Supported subset:
#
#   field == "value"            → {"term":  {field: "value"}}
#   field == 42                 → {"term":  {field: 42}}
#   field == True/False         → {"term":  {field: "true" / "false"}}
#   field in ["a", "b", 3]      → {"terms": {field: ["a", "b", 3]}}
#   field >= n                  → {"range": {field: {"gte": n}}}      (number fields)
#   field >  n / <= n / < n     → range with gt/lte/lt
#   <expr> and <expr>           → both clauses appended (top-level AND)
#   <expr> or <expr>            → not pushed down — see CompileNotPushable
#   not <expr>                  → not pushed down
#   helpers (len, contains...)  → not pushed down
#
# Unsupported subexpressions raise CompileNotPushable; the recall path then
# falls back to Python post-filtering on top of unfiltered vector results.
# ============================================================================

class CompileNotPushable(Exception):
    """Raised when a sub-expression can't be expressed in Vearch filter DSL."""


_VEARCH_FIELDABLE_BUILTINS = {"vec_type", "resource_id"}


def compile_filter_to_vearch(
    expr: str,
    custom_fields: list | None = None,
) -> list[dict]:
    """Compile a filter expression into a list of Vearch 3.3 filter clauses.

    The expression should already have any `{{var}}` placeholders substituted.
    Raises FilterExpressionError on invalid syntax, CompileNotPushable when
    the expression contains constructs Vearch can't handle.
    """
    expr = (expr or "").strip()
    if not expr:
        return []
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise FilterExpressionError(f"Syntax error: {e.msg}") from None

    # Build the set of acceptable field names (built-ins + each custom_field key).
    fieldable = set(_VEARCH_FIELDABLE_BUILTINS)
    field_types: dict[str, str] = {}
    for f in (custom_fields or []):
        key = getattr(f, "key", None)
        if not key:
            continue
        fieldable.add(key)
        field_types[key] = getattr(f, "type", "string")

    clauses: list[dict] = []
    _compile_node(tree.body, clauses, fieldable, field_types)
    return clauses


def _compile_node(node, clauses: list[dict], fieldable: set, field_types: dict):
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            for v in node.values:
                _compile_node(v, clauses, fieldable, field_types)
            return
        if isinstance(node.op, ast.Or):
            # Vearch 3.3 `query.filter` ANDs clauses; OR isn't supported here.
            raise CompileNotPushable("`or` cannot be pushed down to Vearch")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        raise CompileNotPushable("`not` cannot be pushed down to Vearch")
    if isinstance(node, ast.Compare):
        if len(node.ops) != 1 or len(node.comparators) != 1:
            raise CompileNotPushable("chained comparisons are not pushable")
        op = node.ops[0]
        left = node.left
        right = node.comparators[0]
        if isinstance(op, ast.Eq):
            field, value = _eq_pair(left, right, fieldable)
            ftype = field_types.get(field, "string")
            clauses.append({"term": {field: _coerce_for_filter(value, ftype, field)}})
            return
        if isinstance(op, ast.NotEq):
            raise CompileNotPushable("`!=` is not supported in Vearch filter DSL here")
        if isinstance(op, ast.In):
            # left in [a, b, c]
            if not isinstance(left, ast.Name) or left.id not in fieldable:
                # Could be `'tag' in tags` — Vearch's array contains is a `term`
                if isinstance(right, ast.Name) and right.id in fieldable:
                    if not isinstance(left, ast.Constant):
                        raise CompileNotPushable("only `<literal> in <field>` is pushable")
                    ftype = field_types.get(right.id, "string")
                    clauses.append({"term": {right.id: _coerce_for_filter(left.value, ftype, right.id)}})
                    return
                raise CompileNotPushable("`in` left side must be a field")
            if not isinstance(right, (ast.List, ast.Tuple)):
                raise CompileNotPushable("`in` right side must be a list literal")
            values = []
            for elt in right.elts:
                if not isinstance(elt, ast.Constant):
                    raise CompileNotPushable("`in` list elements must be literals")
                values.append(elt.value)
            ftype = field_types.get(left.id, "string")
            values = [_coerce_for_filter(v, ftype, left.id) for v in values]
            clauses.append({"terms": {left.id: values}})
            return
        if isinstance(op, ast.NotIn):
            raise CompileNotPushable("`not in` is not supported")
        if isinstance(op, (ast.Gt, ast.GtE, ast.Lt, ast.LtE)):
            field, value = _eq_pair(left, right, fieldable)
            ftype = field_types.get(field, "string")
            if ftype != "number":
                raise CompileNotPushable(f"range comparisons need a number field, '{field}' is {ftype}")
            key = {ast.Gt: "gt", ast.GtE: "gte", ast.Lt: "lt", ast.LtE: "lte"}[type(op)]
            try:
                num = float(value)
            except (TypeError, ValueError):
                raise CompileNotPushable("range comparison value must be a number")
            clauses.append({"range": {field: {key: num}}})
            return
    if isinstance(node, ast.Call):
        raise CompileNotPushable("helper calls cannot be pushed down")
    raise CompileNotPushable(f"unsupported expression node: {type(node).__name__}")


def _eq_pair(left, right, fieldable):
    """Pull out (field, literal_value) from `field == lit` or `lit == field`."""
    if isinstance(left, ast.Name) and left.id in fieldable and isinstance(right, ast.Constant):
        return left.id, right.value
    if isinstance(right, ast.Name) and right.id in fieldable and isinstance(left, ast.Constant):
        return right.id, left.value
    raise CompileNotPushable("comparison must be `<field> <op> <literal>`")


def _coerce_for_filter(value, field_type: str, field_name: str):
    """Wire-form a literal for the Vearch filter clause based on the field type."""
    if field_type == "number":
        try:
            return float(value)
        except (TypeError, ValueError):
            raise CompileNotPushable(f"value for number field '{field_name}' must be numeric")
    if field_type == "bool":
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower()
        raise CompileNotPushable(f"value for bool field '{field_name}' must be true/false")
    # string / tags fall through to str
    return str(value)
