"""Interpret a bounded Python subset. Never eval/exec model text."""

import ast

CONTRACT = """Write Python using only simple variable assignments, if/else, literals,
dicts, lists, variable references, subscripts, and calls to the three documented tools.
Call tools by their plain function names, with named arguments only.
No imports, attributes, loops, functions, comprehensions, builtins, or arithmetic.
Assign result to {"status": "booked", "booking_id": ..., "total": ...} on success,
or {"status": "no_match"} if search returns an empty list.
Search first, choose the first vehicle (the cheapest), quote it, then book it.
Use returned tool values for IDs and totals. Do not guess them.
"""


def execute(code, tools):
    if len(code) > 12_000:
        raise ValueError("Program exceeds size limit")
    tree = ast.parse(code)
    if sum(1 for _ in ast.walk(tree)) > 500:
        raise ValueError("Program exceeds node limit")
    variables = {}
    calls = 0

    def expression(node):
        nonlocal calls
        if isinstance(node, ast.Constant) and type(node.value) in {
            str,
            int,
            float,
            bool,
            type(None),
        }:
            return node.value
        if isinstance(node, ast.Name):
            return variables[node.id]
        if isinstance(node, ast.Dict):
            return {
                expression(k): expression(v) for k, v in zip(node.keys, node.values, strict=True)
            }
        if isinstance(node, ast.List):
            return [expression(item) for item in node.elts]
        if isinstance(node, ast.Subscript):
            return expression(node.value)[expression(node.slice)]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.args:
            calls += 1
            if calls > 12 or any(k.arg is None for k in node.keywords):
                raise ValueError("Tool call limit or unsupported argument expansion")
            return tools.call(node.func.id, {k.arg: expression(k.value) for k in node.keywords})
        raise ValueError(f"Unsupported expression: {type(node).__name__}")

    def statements(nodes):
        for node in nodes:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                variables[node.targets[0].id] = expression(node.value)
            elif isinstance(node, ast.If):
                statements(node.body if expression(node.test) else node.orelse)
            else:
                raise ValueError(f"Unsupported statement: {type(node).__name__}")

    statements(tree.body)
    result = variables.get("result")
    if not isinstance(result, dict):
        raise TypeError("Program must assign a result dictionary")
    return result
