"""Interpret a bounded Python subset. Never eval/exec model text."""

import ast
import operator
import time

CONTRACT = """Write Python using only simple variable assignments, if/else, literals,
dicts, lists, variable references, subscripts, and calls to the three documented tools.
Call tools by their plain function names, with named arguments only.
No imports, attributes, loops, functions, comprehensions, builtins, or arithmetic.
Assign result to {"status": "booked", "booking_id": ..., "total": ...} on success,
or {"status": "no_match"} if search returns an empty list.
Search first, choose the first vehicle (the cheapest), quote it, then book it.
Use returned tool values for IDs and totals. Do not guess them.
"""


def execute(code, tools, *, extended=False, max_calls=12, max_iterations=200):
    if len(code) > 12_000:
        raise ValueError("Program exceeds size limit")
    tree = ast.parse(code)
    if sum(1 for _ in ast.walk(tree)) > 500:
        raise ValueError("Program exceeds node limit")
    variables = {}
    calls = 0
    iterations = 0
    deadline = time.monotonic() + 2

    def tick():
        if time.monotonic() > deadline:
            raise ValueError("Program time limit")

    def arithmetic(left, right, op):
        if type(left) not in {int, float} or type(right) not in {int, float}:
            raise ValueError("Arithmetic requires numbers")
        result = op(left, right)
        if not -1e15 < result < 1e15:
            raise ValueError("Arithmetic magnitude limit")
        return result

    def expression(node):
        nonlocal calls
        tick()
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
        if extended:
            if isinstance(node, ast.Compare) and len(node.ops) == 1:
                comparisons = {
                    ast.Eq: operator.eq,
                    ast.NotEq: operator.ne,
                    ast.Lt: operator.lt,
                    ast.LtE: operator.le,
                    ast.Gt: operator.gt,
                    ast.GtE: operator.ge,
                    ast.In: lambda a, b: a in b,
                    ast.NotIn: lambda a, b: a not in b,
                }
                op = comparisons.get(type(node.ops[0]))
                if op:
                    return op(expression(node.left), expression(node.comparators[0]))
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                return not expression(node.operand)
            if isinstance(node, ast.BoolOp):
                if isinstance(node.op, ast.And):
                    return all(expression(v) for v in node.values)
                return any(expression(v) for v in node.values)
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
                return arithmetic(
                    expression(node.left),
                    expression(node.right),
                    operator.add if isinstance(node.op, ast.Add) else operator.sub,
                )
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and not node.keywords
            ):
                owner = expression(node.func.value)
                args = [expression(a) for a in node.args]
                if isinstance(owner, dict) and node.func.attr == "get" and len(args) in {1, 2}:
                    return owner.get(*args)
                if isinstance(owner, list) and node.func.attr == "append" and len(args) == 1:
                    if len(owner) >= max_iterations:
                        raise ValueError("List size limit")
                    owner.append(args[0])
                    return None
                raise ValueError("Unsupported method")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"len", "round"}
            ):
                args = [expression(a) for a in node.args]
                if node.keywords:
                    raise ValueError("Builtin keyword arguments unsupported")
                if (
                    node.func.id == "len"
                    and len(args) == 1
                    and isinstance(args[0], (list, dict, str))
                ):
                    return len(args[0])
                if (
                    node.func.id == "round"
                    and len(args) in {1, 2}
                    and type(args[0]) in {int, float}
                    and (len(args) == 1 or type(args[1]) is int and 0 <= args[1] <= 6)
                ):
                    return round(*args)
                raise ValueError("Unsupported builtin arguments")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.args:
            calls += 1
            if calls > max_calls or any(k.arg is None for k in node.keywords):
                raise ValueError("Tool call limit or unsupported argument expansion")
            return tools.call(node.func.id, {k.arg: expression(k.value) for k in node.keywords})
        raise ValueError(f"Unsupported expression: {type(node).__name__}")

    def statements(nodes):
        nonlocal iterations
        for node in nodes:
            tick()
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                variables[node.targets[0].id] = expression(node.value)
            elif isinstance(node, ast.If):
                statements(node.body if expression(node.test) else node.orelse)
            elif (
                extended
                and isinstance(node, ast.For)
                and isinstance(node.target, ast.Name)
                and not node.orelse
            ):
                values = expression(node.iter)
                if not isinstance(values, (list, dict)):
                    raise ValueError("For loops require lists or dictionaries")
                for value in list(values):
                    iterations += 1
                    if iterations > max_iterations:
                        raise ValueError("Program iteration limit")
                    variables[node.target.id] = value
                    statements(node.body)
            elif (
                extended
                and isinstance(node, ast.AugAssign)
                and isinstance(node.target, ast.Name)
                and isinstance(node.op, ast.Add)
            ):
                variables[node.target.id] = arithmetic(
                    variables[node.target.id], expression(node.value), operator.add
                )
            elif (
                extended
                and isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "append"
            ):
                expression(node.value)
            else:
                raise ValueError(f"Unsupported statement: {type(node).__name__}")

    statements(tree.body)
    result = variables.get("result")
    if not isinstance(result, dict):
        raise TypeError("Program must assign a result dictionary")
    return result
