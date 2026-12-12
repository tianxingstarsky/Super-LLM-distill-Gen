"""Contract for a standalone, side-effect-free Python function and its JSON examples."""
import ast


def validate_function(source, function, parameters):
    """Check the submitted interface. Only the isolated runtime may execute it."""
    if len(source.encode()) > 4096:
        raise ValueError("source_too_large")
    try:
        module = ast.parse(source)
    except (SyntaxError, RecursionError) as error:
        raise ValueError("invalid_syntax") from error
    if len(module.body) != 1 or not isinstance(module.body[0], ast.FunctionDef):
        raise ValueError("expected_single_function")
    definition = module.body[0]
    args = definition.args
    if (definition.name != function or definition.decorator_list or getattr(definition, "type_params", ())
            or args.posonlyargs or args.kwonlyargs or args.defaults or args.vararg or args.kwarg
            or [arg.arg for arg in args.args] != parameters):
        raise ValueError("wrong_signature")
    for node in ast.walk(definition):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.ClassDef)):
            raise ValueError("unsupported_statement")
        if isinstance(node, ast.Name) and (node.id.startswith("__") or node.id in {
                "open", "print", "input", "exec", "eval", "compile", "globals", "locals", "getattr", "setattr"}):
            raise ValueError("unsupported_name")
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise ValueError("unsupported_attribute")


def same_value(actual, expected):
    """Python equality alone would accept True for 1 or False for 0, even inside lists."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(same_value(a, b) for a, b in zip(actual, expected))
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(same_value(actual[k], v) for k, v in expected.items())
    return actual == expected
