"""Bounded expression interpreter. Validate every branch before reading any values."""

import ast
import math
import operator


class FormulaError(ValueError):
    pass


_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_COMPARE = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}
_FUNCTIONS = {"round": round, "abs": abs, "min": min, "max": max}
_ARITY = {"round": (1, 2), "abs": (1,), "if_else": (3,)}


def _number(value):
    if type(value) is int and value.bit_length() <= 1024:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise FormulaError("Expected a finite, bounded number")


def _parse(expression, allowed_fields):
    if not isinstance(expression, str) or len(expression) > 512:
        raise FormulaError("Invalid or oversized formula")
    try:
        root = ast.parse(expression.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, OverflowError) as exc:
        raise FormulaError("Invalid formula") from exc
    if sum(1 for _ in ast.walk(root)) > 128:
        raise FormulaError("Too many formula nodes")

    def check(node):
        if isinstance(node, ast.Constant):
            _number(node.value)
        elif isinstance(node, ast.Name):
            if "__" in node.id or (allowed_fields is not None and node.id not in allowed_fields):
                raise FormulaError(f"Invalid field: {node.id}")
        elif isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            check(node.left)
            check(node.right)
        elif isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            check(node.operand)
        elif isinstance(node, ast.Compare) and all(type(op) in _COMPARE for op in node.ops):
            check(node.left)
            for child in node.comparators:
                check(child)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            name = node.func.id
            valid = len(node.args) >= 2 if name in ("min", "max") else len(node.args) in _ARITY.get(name, ())
            if not valid:
                raise FormulaError("Invalid function or argument count")
            for arg in node.args:
                check(arg)
        else:
            raise FormulaError("Unsupported formula syntax")

    check(root)
    return root


def validate_formula(expression: str, allowed_fields=None) -> None:
    _parse(expression, allowed_fields)


def evaluate_formula(expression: str, record: dict) -> int | float | bool:
    root = _parse(expression, record)

    def visit(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return _number(record[node.id])
        if isinstance(node, ast.BinOp):
            return _number(_BINARY[type(node.op)](visit(node.left), visit(node.right)))
        if isinstance(node, ast.UnaryOp):
            return _number(_UNARY[type(node.op)](visit(node.operand)))
        if isinstance(node, ast.Compare):
            left = visit(node.left)
            for op, child in zip(node.ops, node.comparators):
                right = visit(child)
                if not _COMPARE[type(op)](left, right):
                    return False
                left = right
            return True
        if node.func.id == "if_else":
            condition, yes, no = node.args
            return visit(yes if visit(condition) else no)
        args = [visit(arg) for arg in node.args]
        if node.func.id == "round" and len(args) == 2:
            # Integer rounding can otherwise allocate an unbounded power of ten.
            if type(args[1]) is not int or abs(args[1]) > 1024:
                raise FormulaError("Invalid rounding precision")
        return _number(_FUNCTIONS[node.func.id](*args))

    try:
        return visit(root)
    except (ArithmeticError, TypeError) as exc:
        raise FormulaError("Invalid arithmetic") from exc
