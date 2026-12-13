"""Observable changes in two small sandbox modules, without importing either."""
import ast
from difflib import SequenceMatcher


def _inventory(source):
    definitions, bodies, public = [], {}, {}
    try:
        for node in ast.parse(source).body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
            params = ", ".join(ast.unparse(t) for t in getattr(node, "type_params", ()))
            generic = f"[{params}]" if params else ""
            signature = f"{prefix}{node.name}{generic}({ast.unparse(node.args)})"
            if node.returns is not None:
                signature += " -> " + ast.unparse(node.returns)
            definitions.append({
                "name": node.name, "line": node.lineno, "end_line": node.end_lineno,
                "signature": signature, "documented": bool(ast.get_docstring(node)),
                "decorators": len(node.decorator_list),
            })
            # Preserve repeated definitions. Moving an unchanged function is not a rewrite.
            bodies.setdefault(node.name, []).append(ast.dump(node, include_attributes=False))
            if not node.name.startswith("_"):
                public.setdefault(node.name, []).append(signature)
    except (SyntaxError, ValueError, OverflowError, RecursionError) as exc:
        return {"parse_status": type(exc).__name__, "functions": None}, None, None
    return {"parse_status": "parsed", "functions": definitions}, bodies, public


def _changed(left, right):
    if left is None or right is None:
        return None
    return sorted(name for name in left.keys() | right.keys() if left.get(name) != right.get(name))


def measure_change(before: str, after: str) -> dict:
    """Count line edits and top-level declarations, without inferring compatibility or quality.

    Replacements count as both removals and additions. Public signatures are
    declared parameters and return annotations on non-private functions, not
    runtime exports or the effects of decorators.
    """
    left, right = before.splitlines(keepends=True), after.splitlines(keepends=True)
    matched = sum(block.size for block in SequenceMatcher(None, left, right).get_matching_blocks())
    old, old_bodies, old_public = _inventory(before)
    new, new_bodies, new_public = _inventory(after)
    return {
        "files_changed": int(before != after),
        "added_lines": len(right) - matched,
        "removed_lines": len(left) - matched,
        "before": old, "after": new,
        "changed_functions": _changed(old_bodies, new_bodies),
        "changed_public_signatures": _changed(old_public, new_public),
    }
