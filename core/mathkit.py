"""Yasumi's calculator — exact math, fully on-device, no model guessing.

Local LLMs are unreliable at arithmetic, so every calculation runs through
this module instead: a safe AST evaluator over a whitelist of operators,
functions and constants. No eval(), no names outside the whitelist, hard
caps on input size and result magnitude — a hostile expression degrades to
a polite error string, never to code execution or a hung process.

Public API (never raises):

    evaluate(expression) -> str          — "2+2 = 4" or a readable error
    route_expression(user_text) -> str?  — the cleaned expression if the
        message is *purely* math (used by core/yasumi.py to call the
        calculate tool deterministically), else None.

Understood input: + - * / // % ** ^, parentheses, n! factorials, "15% of
240" and "20%" percentages, thousands commas, unicode × ÷ − √ π °, and the
functions/constants listed in _FUNCTIONS/_CONSTANTS (trig in radians;
sind/cosd/tand take degrees; log = base 10, ln = natural).
"""

from __future__ import annotations

import ast
import math
import operator
import re
import sys
from typing import Any, Callable, Dict, List, Optional

MAX_INPUT_CHARS = 300
MAX_AST_NODES = 200
MAX_RESULT_DIGITS = 100000  # integer-size ceiling for ** results
MAX_FACTORIAL = 5000
MAX_COMB_N = 100000

# Python 3.11 caps int->str at 4300 digits; our results may legally reach
# MAX_RESULT_DIGITS, so lift the cap enough to format them (input literals
# stay bounded by MAX_INPUT_CHARS, so this cannot be abused for DoS).
try:
    if sys.get_int_max_str_digits() < MAX_RESULT_DIGITS + 100:
        sys.set_int_max_str_digits(MAX_RESULT_DIGITS + 100)
except (AttributeError, ValueError):
    pass


class MathError(ValueError):
    """A calculation problem with a user-readable message."""


def _ensure_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MathError("%s needs a whole number" % name)
    if isinstance(value, float):
        if not value.is_integer():
            raise MathError("%s needs a whole number, got %s" % (name, value))
        value = int(value)
    return value


def _factorial(n: Any) -> int:
    n = _ensure_int(n, "factorial")
    if n < 0:
        raise MathError("factorial needs n >= 0")
    if n > MAX_FACTORIAL:
        raise MathError("factorial is capped at %d! here" % MAX_FACTORIAL)
    return math.factorial(n)


def _comb(n: Any, k: Any) -> int:
    n, k = _ensure_int(n, "comb"), _ensure_int(k, "comb")
    if n < 0 or k < 0:
        raise MathError("comb needs n, k >= 0")
    if n > MAX_COMB_N:
        raise MathError("comb is capped at n = %d here" % MAX_COMB_N)
    return math.comb(n, k)


def _perm(n: Any, k: Any) -> int:
    n, k = _ensure_int(n, "perm"), _ensure_int(k, "perm")
    if n < 0 or k < 0:
        raise MathError("perm needs n, k >= 0")
    if n > MAX_COMB_N:
        raise MathError("perm is capped at n = %d here" % MAX_COMB_N)
    return math.perm(n, k)


def _gcd(*args: Any) -> int:
    if len(args) < 2:
        raise MathError("gcd needs at least two numbers")
    return math.gcd(*[_ensure_int(a, "gcd") for a in args])


def _lcm(*args: Any) -> int:
    if len(args) < 2:
        raise MathError("lcm needs at least two numbers")
    return math.lcm(*[_ensure_int(a, "lcm") for a in args])


def _sqrt(x: Any) -> float:
    if x < 0:
        raise MathError("sqrt of a negative number isn't a real number")
    return math.sqrt(x)


def _cbrt(x: Any) -> float:
    return math.copysign(abs(x) ** (1.0 / 3.0), x)


def _log(x: Any, base: Any = None) -> float:
    if x <= 0:
        raise MathError("log needs a positive number")
    if base is None:
        return math.log10(x)
    if base <= 0 or base == 1:
        raise MathError("log base must be positive and not 1")
    return math.log(x, base)


def _ln(x: Any) -> float:
    if x <= 0:
        raise MathError("ln needs a positive number")
    return math.log(x)


def _round(x: Any, ndigits: Any = 0) -> Any:
    return round(x, _ensure_int(ndigits, "round"))


_FUNCTIONS: Dict[str, Callable[..., Any]] = {
    "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan,
    "atan2": math.atan2,
    "sind": lambda x: math.sin(math.radians(x)),
    "cosd": lambda x: math.cos(math.radians(x)),
    "tand": lambda x: math.tan(math.radians(x)),
    "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "asinh": math.asinh, "acosh": math.acosh, "atanh": math.atanh,
    "degrees": math.degrees, "radians": math.radians,
    "sqrt": _sqrt, "cbrt": _cbrt, "exp": math.exp, "hypot": math.hypot,
    "log": _log, "ln": _ln, "log2": math.log2, "log10": math.log10,
    "factorial": _factorial, "gcd": _gcd, "lcm": _lcm,
    "comb": _comb, "ncr": _comb, "choose": _comb,
    "perm": _perm, "npr": _perm,
    "abs": abs, "floor": math.floor, "ceil": math.ceil,
    "trunc": math.trunc, "round": _round,
    "min": min, "max": max, "sum": lambda *a: sum(a),
}

_CONSTANTS: Dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
    "phi": (1.0 + math.sqrt(5.0)) / 2.0,
    "inf": math.inf,
}


def _normalize(text: str) -> str:
    s = text.strip().lower()
    for src, dst in (("×", "*"), ("⋅", "*"), ("·", "*"), ("÷", "/"),
                     ("−", "-"), ("–", "-"), ("π", "pi"), ("τ", "tau"),
                     ("∞", "inf"), ("^", "**")):
        s = s.replace(src, dst)
    # 30° → radians(30)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*°", r"radians(\1)", s)
    # √9 / √(…) → sqrt
    s = re.sub(r"√\s*\(", "sqrt(", s)
    s = re.sub(r"√\s*(\d+(?:\.\d+)?)", r"sqrt(\1)", s)
    # thousands separators: 1,234,567 → 1234567
    s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", s)
    # percentages: "15% of 240" → "(15/100)*240"; "20%" → "(20/100)"
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\s+", r"(\1/100)*", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%(?!\s*[\d(.])", r"(\1/100)", s)
    # implicit multiplication: 2(3+4), (1+2)(3+4), (2)3, 2pi — but never
    # inside identifiers like log2( or atan2(
    s = re.sub(r"(?<![\w.])(\d+(?:\.\d+)?)\s*\(", r"\1*(", s)
    s = re.sub(r"\)\s*(\d)", r")*\1", s)
    s = re.sub(r"\)\s*\(", ")*(", s)
    s = re.sub(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(pi|tau|phi)\b", r"\1*\2", s)
    s = re.sub(r"\bmod\b", "%", s)
    s = re.sub(r"\b(times|multiplied\s+by)\b", "*", s)
    s = re.sub(r"\bdivided\s+by\b", "/", s)
    s = re.sub(r"\bplus\b", "+", s)
    s = re.sub(r"\bminus\b", "-", s)
    s = re.sub(r"\b(to\s+the\s+power\s+of|power)\b", "**", s)
    # factorials: 5! → factorial(5), looped for 3!! style nesting
    for _ in range(4):
        new = re.sub(r"(\d+)\s*!", r"factorial(\1)", s)
        if new == s:
            break
        s = new
    return s.strip()


def _safe_pow(a: Any, b: Any) -> Any:
    if isinstance(a, int) and isinstance(b, int) and b > 0 and abs(a) > 1:
        digits = b * math.log10(abs(a))
        if digits > MAX_RESULT_DIGITS:
            raise MathError("that power is too large to compute here "
                            "(> %d digits)" % MAX_RESULT_DIGITS)
    return a ** b


_BIN_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: _safe_pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _eval_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)) \
                and not isinstance(node.value, bool):
            return node.value
        raise MathError("only numbers are allowed")
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        return _BIN_OPS[type(node.op)](_eval_node(node.left),
                                       _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise MathError("only plain function calls are allowed")
        fn = _FUNCTIONS.get(node.func.id.lower())
        if fn is None:
            raise MathError("unknown function '%s'" % node.func.id)
        return fn(*[_eval_node(a) for a in node.args])
    if isinstance(node, ast.Name):
        value = _CONSTANTS.get(node.id.lower())
        if value is None:
            raise MathError("unknown name '%s'" % node.id)
        return value
    raise MathError("unsupported syntax: %s" % type(node).__name__)


def _compute(normalized: str) -> Any:
    """Parse + evaluate a normalized expression. Raises MathError."""
    if not normalized:
        raise MathError("empty expression")
    if len(normalized) > MAX_INPUT_CHARS:
        raise MathError("expression too long (max %d chars)" % MAX_INPUT_CHARS)
    try:
        tree = ast.parse(normalized, mode="eval")
    except (SyntaxError, ValueError, MemoryError):
        raise MathError("couldn't parse that as a math expression")
    if sum(1 for _ in ast.walk(tree)) > MAX_AST_NODES:
        raise MathError("expression too complex")
    try:
        return _eval_node(tree)
    except MathError:
        raise
    except ZeroDivisionError:
        raise MathError("that divides by zero")
    except OverflowError:
        raise MathError("result too large for on-device float math")
    except ValueError:
        raise MathError("outside the real-number domain "
                        "(e.g. sqrt/log of a negative)")
    except TypeError:
        raise MathError("wrong arguments for that function")
    except RecursionError:
        raise MathError("expression too deeply nested")


def _format_number(value: Any) -> str:
    if isinstance(value, int):
        s = str(abs(value))
        if len(s) > 40:
            mantissa = s[0] + "." + s[1:13]
            return "%s%se+%d (a %d-digit integer)" % \
                ("-" if value < 0 else "", mantissa, len(s) - 1, len(s))
        return "{:,}".format(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "undefined (NaN)"
        if math.isinf(value):
            return ("-" if value < 0 else "") + "infinity"
        if abs(value) < 1e16 and value == int(value):
            return "{:,}".format(int(value))
        return "%.12g" % value
    return str(value)


def evaluate(expression: str) -> str:
    """Compute an expression; always returns a human-readable string."""
    original = (expression or "").strip().rstrip("=").strip()
    if not original:
        return ("Give me an expression to calculate, "
                "e.g. '15% of 240' or 'solve x^2 - 5x + 6 = 0'.")
    try:
        try:
            result = _compute(_normalize(original))
        except MathError:
            # symbolic math (equations, calculus, algebra with variables)
            # lives in sympy, not the arithmetic AST evaluator
            sym = _symbolic(original)
            if sym is not None:
                return sym
            # the model sometimes passes the whole question as the
            # expression — retry with conversational wrapping stripped
            stripped = _strip_wrapping(original)
            if not stripped or stripped == original.lower():
                raise
            try:
                result = _compute(_normalize(stripped))
            except MathError:
                sym = _symbolic(stripped)
                if sym is not None:
                    return sym
                raise
            original = stripped
        return "%s = %s" % (original, _format_number(result))
    except MathError as exc:
        return "Can't calculate '%s': %s." % (original[:80], exc)
    except Exception as exc:
        return "Can't calculate '%s': %s." % (original[:80], exc)


_SYM_MAX_CHARS = 220
# blocklist: code-execution vectors AND eager-evaluation DoS vectors —
# sympy's parse_expr(evaluate=True) computes Integer**Integer and
# factorial(Integer) immediately, so huge exponents/factorials would hang
# the server. Factorials belong to the AST path (which caps them); the
# symbolic layer refuses them outright, along with 7+ digit literals and
# 4+ digit exponents.
_SYM_BLOCK = re.compile(
    r"__|lambda|import|exec|eval|factorial|['\"\\\[\]{};@#$&|`~!]")
_SYM_BIG_NUM = re.compile(r"\d{7,}|(?:\^|\*\*)\s*\(?\s*\d{4,}")

_SYM_CMD = re.compile(
    r"^\s*(solve|simplify|factor|expand|differentiate|derivative|diff|"
    r"integrate|integral|limit)\b(?:\s+of\b)?\s*(.+)$", re.I | re.DOTALL)

_SYM_WRT = re.compile(
    r"\s+(?:with\s+respect\s+to|wrt|w\.r\.t\.?|in\s+terms\s+of|for)\s+"
    r"([a-zA-Z]\w*)\s*$", re.I)
_SYM_BOUNDS = re.compile(
    r"\s+from\s+(.+?)\s+to\s+(.+?)\s*$", re.I)
_SYM_LIMIT_AT = re.compile(
    r"\s+as\s+([a-zA-Z]\w*)\s*(?:->|→|approaches|tends\s+to|goes\s+to)\s*"
    r"(.+?)\s*$", re.I)


def _sym_parse(text: str):
    """parse_expr with a locked-down namespace; raises MathError on junk."""
    from sympy.parsing.sympy_parser import (
        parse_expr, standard_transformations,
        implicit_multiplication_application, convert_xor)
    s = text.strip().rstrip("?.!").strip()
    if not s or len(s) > _SYM_MAX_CHARS:
        raise MathError("expression too long for symbolic math")
    if _SYM_BLOCK.search(s):
        raise MathError("unsupported characters in expression")
    if _SYM_BIG_NUM.search(s):
        raise MathError("numbers that large aren't supported symbolically")
    # parse_expr(evaluate=True) computes numeric powers eagerly — a power
    # tower (9^9^9) or a large literal exponent would hang the server, so
    # both are rejected here; the AST path's caps handle plain arithmetic.
    # Factorials are the AST evaluator's job too (it caps n at 5000).
    if re.search(r"(\^|\*\*)[^^*]*(\^|\*\*)", s):
        raise MathError("nested exponents aren't supported symbolically")
    if re.search(r"(\^|\*\*)\s*\(?\s*\d{4,}", s):
        raise MathError("exponents that large aren't supported symbolically")
    if re.search(r"factorial|!", s):
        raise MathError("factorials belong to the arithmetic evaluator")
    transformations = standard_transformations + (
        implicit_multiplication_application, convert_xor)
    import sympy
    local = {"e": sympy.E, "pi": sympy.pi, "oo": sympy.oo}
    try:
        return parse_expr(s, transformations=transformations,
                          local_dict=local, evaluate=True)
    except Exception as exc:
        raise MathError("couldn't read '%s' as math (%s)" % (s[:60], exc))


def _sym_fmt(obj) -> str:
    import sympy
    if isinstance(obj, (list, tuple, set, frozenset)):
        return ", ".join(_sym_fmt(o) for o in obj) or "no solutions"
    try:
        return sympy.sstr(sympy.nsimplify(obj, rational=False))
    except Exception:
        return str(obj)


def _sym_var(expr, name: str = ""):
    """The variable to operate on: named, else the sole free symbol, else x."""
    import sympy
    if name:
        return sympy.Symbol(name)
    free = sorted(expr.free_symbols, key=lambda s: s.name)
    if free:
        # prefer x if present, else the alphabetically-first variable
        for sym in free:
            if sym.name == "x":
                return sym
        return free[0]
    return sympy.Symbol("x")


def _symbolic(text: str) -> Optional[str]:
    """Try the text as symbolic math. Returns an answer string, or None if
    this isn't symbolic math territory. Raises nothing."""
    try:
        import sympy
    except Exception:
        return None
    try:
        s = (text or "").strip()
        if not s or len(s) > _SYM_MAX_CHARS:
            return None
        m = _SYM_CMD.match(s)
        cmd, body = (m.group(1).lower(), m.group(2)) if m else ("", s)
        # a command needs actual math in its body — "solve my problem"
        # must fall through to the model, not produce symbol soup
        if cmd and not re.search(r"[=^*/+\-]|\d|\b[a-zA-Z]\(", body):
            return None

        if cmd == "solve":
            body2 = _SYM_WRT.sub("", body)
            wrt = _SYM_WRT.search(body)
            if "=" in body2:
                lhs, rhs = body2.split("=", 1)
                eq = sympy.Eq(_sym_parse(lhs), _sym_parse(rhs))
            else:
                eq = sympy.Eq(_sym_parse(body2), 0)
            var = _sym_var(eq.lhs - eq.rhs, wrt.group(1) if wrt else "")
            sols = sympy.solve(eq, var)
            return "%s  →  %s = %s" % (body2.strip(), var, _sym_fmt(sols))

        if cmd in ("differentiate", "derivative", "diff"):
            wrt = _SYM_WRT.search(body)
            expr = _sym_parse(_SYM_WRT.sub("", body))
            var = _sym_var(expr, wrt.group(1) if wrt else "")
            return "d/d%s (%s) = %s" % (var, body.strip(),
                                        _sym_fmt(sympy.diff(expr, var)))

        if cmd in ("integrate", "integral"):
            bounds = _SYM_BOUNDS.search(body)
            body2 = _SYM_BOUNDS.sub("", body)
            wrt = _SYM_WRT.search(body2)
            expr = _sym_parse(_SYM_WRT.sub("", body2))
            var = _sym_var(expr, wrt.group(1) if wrt else "")
            if bounds:
                lo, hi = _sym_parse(bounds.group(1)), _sym_parse(bounds.group(2))
                val = sympy.integrate(expr, (var, lo, hi))
                return "∫ %s d%s from %s to %s = %s" % (
                    body2.strip(), var, _sym_fmt(lo), _sym_fmt(hi),
                    _sym_fmt(val))
            val = sympy.integrate(expr, var)
            return "∫ %s d%s = %s + C" % (body2.strip(), var, _sym_fmt(val))

        if cmd == "limit":
            at = _SYM_LIMIT_AT.search(body)
            if not at:
                return None
            expr_text = _SYM_LIMIT_AT.sub("", body).strip()
            expr = _sym_parse(expr_text)
            var = sympy.Symbol(at.group(1))
            point = _sym_parse(at.group(2)) if at.group(2).strip() not in \
                ("infinity", "inf", "oo", "∞") else sympy.oo
            val = sympy.limit(expr, var, point)
            return "limit of %s as %s → %s = %s" % (
                expr_text, var, _sym_fmt(point), _sym_fmt(val))

        if cmd in ("simplify", "factor", "expand"):
            expr = _sym_parse(body)
            fn = {"simplify": sympy.simplify, "factor": sympy.factor,
                  "expand": sympy.expand}[cmd]
            return "%s(%s) = %s" % (cmd, body.strip(), _sym_fmt(fn(expr)))

        # no command word: an equation solves, an expression with free
        # variables simplifies; pure arithmetic stays with the AST path.
        # Must look like math at all (operator or digit), and implicit
        # multiplication turns English words into products of letters
        # ("my problem" → m*y*p*r*o*b*l*E*m) — the free-symbol cap
        # rejects that soup while keeping real algebra
        if not re.search(r"[=^*/+\-()]|\d", s):
            return None
        if "=" in s and "==" not in s:
            lhs, rhs = s.split("=", 1)
            eq = sympy.Eq(_sym_parse(lhs), _sym_parse(rhs))
            if len(eq.free_symbols) > 3:
                return None
            var = _sym_var(eq.lhs - eq.rhs)
            sols = sympy.solve(eq, var)
            return "%s  →  %s = %s" % (s, var, _sym_fmt(sols))
        expr = _sym_parse(s)
        if expr.free_symbols and len(expr.free_symbols) <= 3:
            return "%s = %s" % (s, _sym_fmt(sympy.simplify(expr)))
        return None
    except MathError:
        return None
    except Exception:
        return None


_PREFIXES = [
    "hey yasumi", "ok yasumi", "yo yasumi", "yasumi", "hey", "hi", "hello",
    "yo", "ok", "okay", "so", "umm", "um", "please", "kindly",
    "can you", "could you", "would you", "will you", "quickly", "just",
    "tell me", "give me", "what is", "what's", "whats", "what does",
    "how much is", "how many is", "calculate", "compute", "evaluate",
    "work out", "solve", "the value of", "value of", "the answer to",
    "the result of", "result of", "math:",
]
_SUFFIXES = ["please", "for me", "thanks", "thank you", "equals", "equal"]

_HAS_OPERATOR = re.compile(r"[+\-*/%^!]|\*\*|//")


def _strip_wrapping(text: str) -> str:
    s = text.strip().lower()
    changed = True
    while changed:
        changed = False
        s = s.lstrip(" ,:;")
        for p in _PREFIXES:
            if s.startswith(p) and (len(s) == len(p)
                                    or not s[len(p)].isalnum()):
                s = s[len(p):]
                changed = True
                break
    changed = True
    while changed:
        changed = False
        s = s.rstrip(" ,.?")
        for p in _SUFFIXES:
            if s.endswith(p) and (len(s) == len(p)
                                  or not s[-len(p) - 1].isalnum()):
                s = s[:-len(p)]
                changed = True
                break
    return s.strip()


_SYM_ROUTE = re.compile(
    r"^\s*(solve|simplify|factor|expand|differentiate|derivative|diff|"
    r"integrate|integral|limit)\b", re.I)


def route_expression(user_text: str) -> Optional[str]:
    """Cleaned expression if the message is purely math, else None.

    Deliberately conservative: any word that isn't a known function or
    constant disqualifies the message, so ordinary requests ("set volume
    to 40") never get hijacked.
    """
    try:
        # symbolic command ("solve x^2-5x+6=0", "integrate 1/x") — checked
        # on the RAW text because _strip_wrapping would eat the command
        # word ("solve" is a conversational prefix there); must contain
        # actual math characters ("solve my problem" must not match) and
        # must actually parse+answer in a dry run
        raw = (user_text or "").strip().rstrip(" ?.!").strip()
        if (2 <= len(raw) <= MAX_INPUT_CHARS
                and _SYM_ROUTE.match(raw)
                and re.search(r"[=^*/+\-]|\d", raw)
                and _symbolic(raw) is not None):
            return raw
        candidate = _strip_wrapping(user_text or "")
        if not (2 <= len(candidate) <= MAX_INPUT_CHARS):
            return None
        normalized = _normalize(candidate)
        if not re.search(r"\d", normalized):
            return None
        # every alphabetic token must be a whitelisted function/constant
        words: List[str] = re.findall(r"[a-z_]+", normalized)
        for w in words:
            if w not in _FUNCTIONS and w not in _CONSTANTS:
                return None
        # only math characters may remain
        if not re.fullmatch(r"[0-9a-z_\s+\-*/%().,!]*", normalized):
            return None
        # a bare number ("42") is not a calculation
        if not _HAS_OPERATOR.search(normalized) and not words:
            return None
        _compute(normalized)  # dry run — must actually evaluate
        return candidate
    except Exception:
        return None
