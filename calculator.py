"""Agents write sums as {{name = 2 * 3.5}}; this file works them out."""
import ast
import operator as op
import re

RULES = (" CALCULATOR: never do arithmetic yourself. Write every calculated number as a sum in "
         "double curly brackets and the program fills in the result. Name results so you can "
         "reuse them: {{fare5 = 30 + 4 * 20}} then {{driver5 = fare5 * 0.8}}. Use {{fare5}} to "
         "show it again and {{driver5 >= 0}} for a yes/no check. Inside the brackets use only "
         "numbers, names, + - * / ( ) and comparisons: no units, symbols or words. Label every result; never leave one on its own line. Write general formulas in words, outside the brackets. If the answer "
         "needs no calculations, ignore this.")
OPS = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv,
       ast.USub: op.neg, ast.UAdd: op.pos, ast.GtE: op.ge, ast.LtE: op.le,
       ast.Gt: op.gt, ast.Lt: op.lt}
SUM = re.compile(r"\{\{(.+?)\}\}", re.S)

def work_out(node, names):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in names:
            raise ValueError(f"{node.id} is not defined")
        return names[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in OPS:
        return OPS[type(node.op)](work_out(node.left, names), work_out(node.right, names))
    if isinstance(node, ast.UnaryOp) and type(node.op) in OPS:
        return OPS[type(node.op)](work_out(node.operand, names))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in OPS:
        return OPS[type(node.ops[0])](work_out(node.left, names),
                                      work_out(node.comparators[0], names))
    raise ValueError("only numbers, names, + - * / and comparisons are allowed")

def fill(text):
    """Returns (text with results filled in, number of sums, list of errors)."""
    names, errors = {}, []
    def one(match):
        raw = match.group(1).strip()
        s = re.sub(r"(?<=\d),(?=\d{2,3}\b)", "", raw)
        for a, b in (("×", "*"), ("÷", "/"), ("−", "-"), ("₹", ""), ("\\_", "_")):
            s = s.replace(a, b)
        name = re.match(r"\s*([^\W\d]\w*)\s*=(?!=)", s)
        try:
            body = s[name.end():] if name else s
            value = work_out(ast.parse(body.strip(), mode="eval").body, names)
        except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, AttributeError) as e:
            errors.append(f"{raw}: {e}")
            return f"[CHECK: {raw}]"
        if name:
            names[name.group(1)] = value
        if isinstance(value, bool):
            return "yes" if value else "NO"
        return f"{value:,.2f}".removesuffix(".00")
    filled, count = SUM.subn(one, text)
    return filled, count, errors

def calc_ask(agent, system, user):
    reply = agent.ask(system + RULES, user)
    text, count, errors = fill(reply)
    if errors:
        try:
            reply = agent.ask(system + RULES, f"{user}\n\nYOUR LAST REPLY:\n{reply}\n\nThe "
                              "calculator could not read these sums. Return the complete "
                              "answer again with them fixed:\n" + "\n".join(errors[:10]))
            again = fill(reply)
            if again[1] and len(again[2]) < len(errors):
                text, count, errors = again
        except Exception as e:
            print(f"  ! could not fix the sums: {e}")
    if count:
        print(f"  = calculator did {count - len(errors)} sums for {agent.name}, "
              f"{len(errors)} unreadable")
    return text
