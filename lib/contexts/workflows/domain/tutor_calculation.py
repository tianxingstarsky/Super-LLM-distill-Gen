"""Bounded numeric checks for tutoring. Interpret arithmetic nodes only."""
import ast
from fractions import Fraction
import math
import operator
import re

from .guided_answers import number
from .guided_student_calculations import asserted_arithmetic_errors


def unfinished_products(work: str) -> list[dict]:
    """Locate a dangling binary operator inside a closed arithmetic expression."""
    fragments = []
    for match in re.finditer(r"(?<!\\)(?P<fence>\${1,2})(?P<math>[^$\n]+)(?P=fence)", work):
        expression = match["math"]
        if re.search(r"[\w)}\]]\s*\\(?:cdot|times)(?:\s|\\[!,;:])*$", expression):
            fragments.append({"offset": match.start(), "text": match[0]})
    return fragments


def refuted_equations(question, work):
    """Keep spans stable when a display marks the result with a trailing text label."""
    label = r"(?<=\d)([ \t]*\\text\{\s*[a-zA-Z ]+\})(?=\s*(?:\\[,;!]|,|\$|$))"
    surface = re.sub(label, lambda m: " " * len(m[0]), work)
    return asserted_arithmetic_errors(surface, question=question)


def refuted_chain_equations(question, work):
    """Isolate exact numeric equalities between order signs without losing source offsets."""
    def normalize(match):
        token = match[0]
        if token.startswith(("\\cdot", "\\times", "\\div")):
            return ("÷" if token == "\\div" else "×").ljust(len(token))
        return "，".ljust(len(token))

    # Keep the original sentence for attribution checks. In TeX a digit ends a
    # command, so e.g. \cdot16 is multiplication even without a separating space.
    surface = re.sub(r"\\(?:cdot|times|div)(?=\d)|\\(?:geq?|leq?)(?![a-zA-Z])|[<>≤≥]", normalize, work)
    errors = refuted_equations(question, surface)
    for error in errors:
        start, end = error["span"]
        error["equation"] = work[start:end]
    return errors


def _conflicting_sum(column):
    """Allow each printed decimal (including the total) half a unit of rounding."""
    values = []
    tolerance = Fraction(0)
    for cell in column:
        literal = re.sub(r"^\\mathbf\{([^{}]+)\}$", r"\1", cell.strip("*$ "))
        value = number(literal)
        if value is None or not re.fullmatch(r"[-+−]?\d+(?:\.\d+)?", literal):
            return False
        values.append(value)
        if "." in literal:
            tolerance += Fraction(1, 2 * 10 ** len(literal.partition(".")[2]))
    return abs(sum(values[:-1]) - values[-1]) > tolerance


def inconsistent_table_total(answer):
    """Check only explicit final sum rows of flat, unquoted Markdown tables."""
    if "|" not in answer:
        return False
    from markdown_it import MarkdownIt

    rows = None
    for token in MarkdownIt("commonmark").enable("table").parse(answer):
        if token.type == "tbody_open" and token.level == 1:
            rows = []
        elif rows is not None:
            if token.type == "tr_open":
                rows.append([])
            elif token.type == "inline":
                rows[-1].append(token.content.strip())
            elif token.type == "tbody_close":
                if len(rows) > 1 and rows[-1][0].strip("*$ :：").casefold() in {"sum", "total", "总和", "合计", "总计"}:
                    if any(_conflicting_sum(column) for column in zip(*(row[1:] for row in rows))):
                        return True
                rows = None
    return False


_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_CONSTANTS = {"pi": math.pi, "e": math.e}
_FUNCTIONS = {function.__name__: function for function in (
    abs, math.sqrt, math.hypot, math.sin, math.cos, math.tan, math.asin, math.acos,
    math.atan, math.atan2, math.degrees, math.radians, math.log, math.log10, math.exp,
    math.floor, math.ceil, math.comb, math.perm, math.factorial,
)}
DESCRIPTION = (
    "计算一个实数表达式。支持数字、括号、+ - * / // % **（指数绝对值至多 256）、pi、e 和函数 "
    + ", ".join(_FUNCTIONS)
    + "。三角函数用弧度。例：comb(6,2) / 3 + sin(pi/6)。有理数运算保留分数，浮点结果为近似值。"
)


def _bounded(value):
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, (int, Fraction)) and max(value.numerator.bit_length(), value.denominator.bit_length()) <= 1024:
        # Keep integers rational too, so division and negative powers stay exact.
        return Fraction(value)
    raise ValueError("Expected a finite real number within the calculator's size limit")


def calculate(expression: str) -> str:
    """Return one numeric observation, or raise ValueError for unsupported checks."""
    if (not isinstance(expression, str) or len(expression) > 512
            or not re.fullmatch(r"[a-zA-Z0-9.,()+*/%^ \t-]+", expression)):
        raise ValueError("Expected a single numeric expression of at most 512 characters")
    # Handwritten powers use ^. Parse them with exponent precedence, never bitwise XOR.
    expression = expression.strip().replace("^", "**")

    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return _bounded(number(ast.get_source_segment(expression, node)))
        if isinstance(node, ast.Name) and node.id in _CONSTANTS:
            return _CONSTANTS[node.id]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = visit(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 256:
                raise ValueError("Exponent magnitude must be at most 256")
            return _bounded(_OPERATORS[type(node.op)](left, right))
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in _FUNCTIONS and not node.keywords):
            args = [visit(arg) for arg in node.args]
            if node.func.id in {"comb", "perm", "factorial"}:
                if any(not isinstance(x, Fraction) or x.denominator != 1 or not 0 <= x <= 1000 for x in args):
                    raise ValueError("Counting functions require integers from 0 to 1000")
                args = [int(x) for x in args]
            return _bounded(_FUNCTIONS[node.func.id](*args))
        raise ValueError("Unsupported calculator expression")

    try:
        tree = ast.parse(expression, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 128:
            raise ValueError("Calculator expression is too complex")
        return str(visit(tree.body))
    except (ArithmeticError, SyntaxError, TypeError) as error:
        raise ValueError("Invalid numeric expression or function arguments") from error
