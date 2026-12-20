"""One isolated Monty worker per mathematical check. No host interpreter fallback."""
import ast
from collections.abc import Callable
from datetime import datetime
from importlib.metadata import distribution


_VERSION = "1.7.0"
NOTEBOOK_ENGINE = f"monty/{_VERSION}"
_MODULES = {"math", "itertools", "statistics", "decimal", "collections", "functools"}
_LIMITS = {
    "max_feed_duration_secs": 0.5,
    "max_memory": 8 * 1024 * 1024,
    "max_recursion_depth": 64,
    "max_suspensions": 0,
}
_OS_POLICY = {"datetime": datetime(2000, 1, 1), "sleep": "zero", "random_start": {"seed": 0}}
_UNAVAILABLE = "Local math notebook unavailable. Install requirements-tutor.txt."


class NotebookUnavailable(ValueError):
    """The isolated worker could not be loaded or did not return a response."""


def _cell(code: str) -> str:
    if not isinstance(code, str) or len(code) > 4096 or len(code.encode()) > 4096 or not code.strip():
        raise ValueError("Expected a non-empty notebook cell of at most 4096 UTF-8 bytes")
    code = code.replace("\r\n", "\n").replace("\r", "\n")
    try:
        tree = ast.parse(code)
    except (SyntaxError, RecursionError) as error:
        raise ValueError("Invalid or overly nested notebook syntax") from error
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(item.name not in _MODULES for item in node.names):
            raise ValueError("Unsupported notebook import")
        if isinstance(node, ast.ImportFrom) and (node.level or node.module not in _MODULES):
            raise ValueError("Unsupported notebook import")

    # Render inside the worker so even a large final collection goes through the
    # same capped output channel as print(). AST column offsets count UTF-8 bytes.
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        tail = tree.body[-1]
        lines = code.encode().split(b"\n")
        line = lines[tail.lineno - 1]
        lines[tail.lineno - 1] = line[:tail.col_offset] + b"__tutor_value = " + line[tail.col_offset:]
        code = b"\n".join(lines).decode()
        code += "\nif __tutor_value is not None: print(repr(__tutor_value), end='')"
    return code


def make_notebook() -> Callable[[str], str]:
    """Resolve only the optional wheel's worker. Never search PATH for a substitute."""
    try:
        import pydantic_monty as monty

        runtime = distribution("pydantic-monty-runtime")
        binary = next(f.locate() for f in runtime.files or () if f.name in {"monty", "monty.exe"})
        if monty.__version__ != _VERSION or runtime.version != _VERSION or not binary.is_file():
            raise NotebookUnavailable(_UNAVAILABLE)
    except (ImportError, OSError, StopIteration) as error:
        raise NotebookUnavailable(_UNAVAILABLE) from error

    def run(code: str) -> str:
        cell = _cell(code)
        output = monty.CollectString(max_bytes=2048)
        try:
            with monty.Monty(binary_path=binary, max_processes=1, request_timeout=2) as pool:
                with pool.checkout(limits=_LIMITS, os_policy=_OS_POLICY) as session:
                    session.feed_run(cell, print_callback=output)
        except (monty.MontySyntaxError, monty.MontyRuntimeError) as error:
            raise ValueError(error.display("type-msg")[:240]) from error
        except (monty.MontyError, OSError) as error:
            raise NotebookUnavailable("Local notebook worker unavailable or interrupted") from error
        if not output.output.strip():
            raise ValueError("Print a value or end the cell with an expression")
        return output.output.rstrip("\n")

    return run
