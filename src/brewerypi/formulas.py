"""Formulas for calculated measurements and properties.

A formula is arithmetic over named inputs, such as ADF's
``(OE - Gravity) / OE * 100``: numbers, ``+ - * /``, parentheses and
variable names, nothing else. It is parsed with :mod:`ast` against an
allow-list and evaluated by walking the tree -- never ``eval`` -- so a
formula cannot call anything, reach an attribute or loop.

This module knows nothing about the database. Which attribute a variable
stands for, and whether the result is a reading or a property, live in
``services.calculations``. See *Calculated measurements* in
``docs/design-decisions.md``.
"""

from __future__ import annotations

import ast
import math
from collections.abc import Mapping
from dataclasses import dataclass

#: Longest formula accepted; the column holding it is this wide.
MAX_LENGTH = 500

_OPERATORS = {
    ast.Add: "+",
    ast.Sub: "-",
    ast.Mult: "*",
    ast.Div: "/",
}


class FormulaError(ValueError):
    """A formula that cannot be used, with a message for the person."""


@dataclass(frozen=True)
class Formula:
    """A parsed formula and the variable names it uses."""

    text: str
    tree: ast.Expression
    variables: frozenset[str]


def parse(text: str) -> Formula:
    """Parse a formula, refusing anything beyond plain arithmetic."""
    if not isinstance(text, str) or not text.strip():
        raise FormulaError("a calculation needs a formula")
    text = text.strip()
    if len(text) > MAX_LENGTH:
        raise FormulaError(
            f"a formula can be at most {MAX_LENGTH} characters"
        )
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise FormulaError(
            f"the formula {text!r} is not valid arithmetic: check the "
            "brackets and operators. Names with spaces are written with "
            "underscores (Lower_temperature)"
        ) from exc
    variables: set[str] = set()
    _check(tree.body, variables)
    if not variables:
        raise FormulaError(
            "a formula needs at least one input; this one is a constant"
        )
    return Formula(text=text, tree=tree, variables=frozenset(variables))


def evaluate(formula: Formula, values: Mapping[str, float]) -> float | None:
    """The formula's value, or None where it has none.

    None when an input is missing, on division by zero (an OE of 0 gives
    no ADF), and when the result is not a finite number.
    """
    try:
        result = _value(formula.tree.body, values)
    except (KeyError, ZeroDivisionError, OverflowError):
        return None
    if result is None or not math.isfinite(result):
        return None
    return result


def check_units(
    formula: Formula, units: Mapping[str, object | None]
) -> None:
    """Refuse adding or subtracting values in different units.

    ``units`` maps each variable to its input's unit (any hashable, such
    as a unit id; None for an input with no unit). ``OE - Gravity`` with
    OE in °P and Gravity in specific gravity is refused; multiplying and
    dividing may combine anything, and a plain number takes the unit of
    what it is added to.
    """
    _unit(formula.tree.body, units)


# -- internals ---------------------------------------------------------------

#: Stands for "a plain number": adapts to whatever it is added to.
_ANY = object()
#: Stands for "the result of * or /": not checked further.
_DERIVED = object()


def _check(node: ast.AST, variables: set[str]) -> None:
    if isinstance(node, ast.BinOp):
        if type(node.op) not in _OPERATORS:
            raise FormulaError(
                "a formula can only use + - * / and brackets"
            )
        _check(node.left, variables)
        _check(node.right, variables)
    elif isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, (ast.UAdd, ast.USub)):
            raise FormulaError(
                "a formula can only use + - * / and brackets"
            )
        _check(node.operand, variables)
    elif isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise FormulaError(
                f"{value!r} is not a number; a formula uses numbers and "
                "input names only"
            )
    elif isinstance(node, ast.Name):
        variables.add(node.id)
    else:
        raise FormulaError(
            "a formula can only use numbers, input names, + - * / and "
            "brackets"
        )


def _value(node: ast.AST, values: Mapping[str, float]) -> float | None:
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        found = values[node.id]
        return None if found is None else float(found)
    if isinstance(node, ast.UnaryOp):
        operand = _value(node.operand, values)
        if operand is None:
            return None
        return -operand if isinstance(node.op, ast.USub) else operand
    left = _value(node.left, values)
    right = _value(node.right, values)
    if left is None or right is None:
        return None
    if isinstance(node.op, ast.Add):
        return left + right
    if isinstance(node.op, ast.Sub):
        return left - right
    if isinstance(node.op, ast.Mult):
        return left * right
    return left / right


def _unit(node: ast.AST, units: Mapping[str, object | None]) -> object:
    if isinstance(node, ast.Constant):
        return _ANY
    if isinstance(node, ast.Name):
        return ("unit", units.get(node.id))
    if isinstance(node, ast.UnaryOp):
        return _unit(node.operand, units)
    left = _unit(node.left, units)
    right = _unit(node.right, units)
    if not isinstance(node.op, (ast.Add, ast.Sub)):
        return _DERIVED
    if left is _ANY or left is _DERIVED:
        return right
    if right is _ANY or right is _DERIVED:
        return left
    if left != right:
        symbol = _OPERATORS[type(node.op)]
        raise FormulaError(
            f"{ast.unparse(node.left)} and {ast.unparse(node.right)} are "
            f"in different units, so they can't be combined with "
            f"{symbol!r}"
        )
    return left
