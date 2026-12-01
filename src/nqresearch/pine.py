"""Translate a bounded subset of Pine v5/v6 into declarative strategy rules."""

from dataclasses import dataclass
from functools import cache
from math import isfinite
import re
import unicodedata


class PineError(ValueError):
    """A Pine import error tied to a source line."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(f"Pine line {line}: {message}")
        self.line = line


_TOKEN = re.compile(
    r"""(?P<space>\s+)|(?P<comment>//.*)|(?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|"""
    r"(?P<number>(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)|"
    r"(?P<name>[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*)|"
    r"(?P<symbol>:=|=>|==|!=|<=|>=|[=<>+\-*/%(),.:\[\]?;])",
)
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_DIRECTIVE = re.compile(r"//@version\s*=\s*([0-9]+)\s*")
_MAX_BYTES = 16 * 1024
_CLOSE = {"indicator": "close"}
_ENUMS = {"strategy.fixed", "strategy.long", "strategy.short", "display.all", "display.none",
          "display.data_window", "display.status_line"}
_INDICATORS = {
    "ta.sma": "sma", "ta.ema": "ema_pine", "ta.roc": "roc_percent",
    "ta.highest": "highest_inclusive", "ta.lowest": "lowest_inclusive",
}
_DRAWINGS = {"plot", "plotshape", "plotchar", "barcolor", "bgcolor", "hline", "fill"}
_ORDER_CALLS = {"strategy.entry", "strategy.close", "strategy.close_all"}
_COMPARISONS = {">": "gt", ">=": "gte", "<": "lt", "<=": "lte", "==": "eq", "!=": "eq"}
_TYPES = {"bool", "int", "float", "string"}
_RELATIONS = {
    "gt": {1}, "gte": {0, 1}, "lt": {-1}, "lte": {-1, 0}, "eq": {0},
    "cross_above": {1}, "cross_below": {-1},
}


@dataclass(frozen=True, slots=True)
class _Token:
    text: str
    line: int
    kind: str


@dataclass(frozen=True, slots=True)
class _Statement:
    line: int
    indent: int
    tokens: list[_Token]


@dataclass(frozen=True, slots=True)
class _Enum:
    name: str


@dataclass(frozen=True, slots=True)
class _Order:
    line: int
    action: str
    name: str
    guard: bool | dict
    side: str = ""
    quantity: int = 0


def _statements(source: str, *, indicator: bool = False) -> list[_Statement]:
    result = []
    pending = []
    parentheses: list[int] = []
    first_line = indent = 0
    version = False
    lines = source.splitlines()
    if len(lines) > 512:
        raise PineError(513, "The import supports at most 512 source lines.")
    for line, raw in enumerate(lines, start=1):
        if raw.strip().startswith("//@version"):
            directive = _DIRECTIVE.fullmatch(raw.strip())
            if version or pending or result or directive is None or directive[1] not in {"5", "6"}:
                kind = "indicator" if indicator else "strategy"
                raise PineError(line, f"Put exactly one //@version=5 or //@version=6 before your {kind}.")
            version = True
            continue
        offset = 0
        tokens = []
        while offset < len(raw):
            match = _TOKEN.match(raw, offset)
            if match is None:
                raise PineError(line, f"Unsupported character {raw[offset]!r} or unterminated string.")
            kind, value = match.lastgroup, match[0]
            offset = match.end()
            if kind == "comment":
                break
            if kind == "space":
                continue
            tokens.append(_Token(value, line, kind))
        if not tokens:
            continue
        if not version:
            raise PineError(line, "Start the script with //@version=5 or //@version=6.")
        if not pending:
            first_line = line
            leading = len(raw) - len(raw.lstrip() if indicator else raw.lstrip(" \t"))
            indent = len(raw[:leading].expandtabs(4))
        pending.extend(tokens)
        if len(pending) > 384:
            raise PineError(first_line, "The statement has too many tokens.")
        for token in tokens:
            if token.text == "(":
                parentheses.append(token.line)
                if len(parentheses) > 16:
                    raise PineError(token.line, "Parentheses are nested too deeply.")
            elif token.text == ")":
                if not parentheses:
                    raise PineError(token.line, "Unexpected closing parenthesis.")
                parentheses.pop()
        if not parentheses and not (indicator and pending[-1].text in {"?", ":"}):
            result.append(_Statement(first_line, indent, pending))
            pending = []
    if parentheses:
        raise PineError(parentheses[-1], "Missing closing parenthesis.")
    if pending:
        raise PineError(first_line, "An expression is incomplete.")
    if not result:
        if indicator:
            raise PineError(1, "Add an indicator declaration and at least one plot().")
        raise PineError(1, "Add a strategy declaration and at least one market entry.")
    return result


def _condition(value, line: int) -> bool | dict:
    if type(value) is bool or (isinstance(value, dict) and "indicator" not in value):
        return value
    raise PineError(line, "This expression must be a Boolean comparison or condition.")


def _operand(value, line: int):
    if type(value) in {int, float} or (isinstance(value, dict) and "indicator" in value):
        return value
    raise PineError(line, "Compare a number, close, or a supported indicator.")


def _numeric(value, line: int):
    if type(value) not in {int, float}:
        raise PineError(line, "Arithmetic is supported only for constant numbers and input defaults.")
    try:
        if isfinite(value):
            return value
    except OverflowError:
        pass
    raise PineError(line, "The number is outside the finite range.")


def _bounded_int(value, low: int, high: int, line: int, description: str) -> int:
    if type(value) in {int, float} and low <= value <= high and value == int(value):
        return int(value)
    raise PineError(line, f"{description} must be a whole number between {low} and {high}.")


def _join(kind: str, items: list, line: int) -> bool | dict:
    identity = kind == "all"
    terms = []
    for item in items:
        if item is (not identity):
            return not identity
        if item is identity:
            continue
        children = item[kind] if isinstance(item, dict) and kind in item else [item]
        if len(terms) + len(children) > 128:
            raise PineError(line, "Expanded rules exceed 128 nodes. Simplify the repeated guards.")
        terms.extend(children)
    if not terms:
        return identity
    return terms[0] if len(terms) == 1 else {kind: terms}


def _negate(value: bool | dict) -> bool | dict:
    if type(value) is bool:
        return not value
    return value["not"] if "not" in value else {"not": value}


def _string(token: _Token) -> str:
    escapes = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
    raw = token.text[1:-1]

    def decode(match):
        if match[1] not in escapes:
            raise PineError(token.line, "This string escape is unsupported.")
        return escapes[match[1]]

    return re.sub(r"\\(.)", decode, raw)


class _Expression:
    def __init__(self, tokens: list[_Token], variables: dict) -> None:
        self.tokens = tokens
        self.variables = variables
        self.index = 0

    @property
    def line(self) -> int:
        return self.tokens[min(self.index, len(self.tokens) - 1)].line if self.tokens else 1

    def peek(self, distance: int = 0) -> str:
        index = self.index + distance
        return self.tokens[index].text if index < len(self.tokens) else ""

    def take(self) -> _Token:
        if self.index >= len(self.tokens):
            raise PineError(self.line, "An expression is incomplete.")
        token = self.tokens[self.index]
        self.index += 1
        return token

    def accept(self, text: str) -> bool:
        if self.peek() != text:
            return False
        self.index += 1
        return True

    def expect(self, text: str) -> None:
        if not self.accept(text):
            raise PineError(self.line, f"Expected {text!r}.")

    def finish(self) -> None:
        if self.peek():
            raise PineError(self.line, f"Unsupported syntax near {self.peek()!r}.")

    def arguments(self) -> tuple[list, dict]:
        self.expect("(")
        positional, named = [], {}
        if self.accept(")"):
            return positional, named
        while True:
            if self.peek(1) == "=" and _IDENTIFIER.fullmatch(self.peek()):
                name = self.take().text
                line = self.take().line
                if name in named:
                    raise PineError(line, f"Duplicate argument {name!r}.")
                named[name] = self.parse()
            else:
                if named:
                    raise PineError(self.line, "Positional arguments must come before named arguments.")
                positional.append(self.parse())
            if self.accept(")"):
                return positional, named
            self.expect(",")

    def parse(self):
        conditions = [self._and()]
        while self.accept("or"):
            conditions.append(self._and())
        return self._join_conditions("any", conditions)

    def _and(self):
        conditions = [self._compare()]
        while self.accept("and"):
            conditions.append(self._compare())
        return self._join_conditions("all", conditions)

    def _join_conditions(self, name, conditions):
        if len(conditions) == 1:
            return conditions[0]
        return _join(name, [_condition(item, self.line) for item in conditions], self.line)

    def _compare(self):
        left = self._sum()
        if self.peek() not in _COMPARISONS:
            return left
        operator = self.take()
        right = self._sum()
        comparison = {
            "op": _COMPARISONS[operator.text],
            "left": _operand(left, operator.line), "right": _operand(right, operator.line),
        }
        return {"not": comparison} if operator.text == "!=" else comparison

    def _sum(self):
        value = self._product()
        while self.peek() in {"+", "-"}:
            operator = self.take()
            left = _numeric(value, operator.line)
            right = _numeric(self._product(), operator.line)
            value = _numeric(left + right if operator.text == "+" else left - right, operator.line)
        return value

    def _product(self):
        value = self._unary()
        while self.peek() == "*":
            operator = self.take()
            left = _numeric(value, operator.line)
            right = _numeric(self._unary(), operator.line)
            value = _numeric(left * right, operator.line)
        return value

    def _unary(self):
        prefixes = []
        while self.peek() in {"+", "-", "not"}:
            prefixes.append(self.take())
            if len(prefixes) > 12:
                raise PineError(self.line, "Too many nested unary operators.")
        value = self._atom()
        for token in reversed(prefixes):
            if token.text == "not":
                value = _negate(_condition(value, token.line))
            else:
                operand = _numeric(value, token.line)
                value = -operand if token.text == "-" else operand
        return value

    def _atom(self):
        token = self.take()
        word = token.text
        if token.kind == "number":
            if len(word) > 64:
                raise PineError(token.line, "This numeric literal is too long.")
            number = float(word) if any(char in word for char in ".eE") else int(word)
            return _numeric(number, token.line)
        if token.kind == "string":
            return _string(token)
        if word == "(":
            value = self.parse()
            self.expect(")")
            return value
        if self.peek() == "(":
            return self._function(token)
        if word == "close":
            return _CLOSE
        if word in {"true", "false"}:
            return word == "true"
        if word in _ENUMS:
            return _Enum(word)
        if word in self.variables:
            return self.variables[word]
        raise PineError(token.line, f"Unknown or unsupported expression {word!r}. Use close, a constant, or an earlier assignment.")

    def _function(self, token: _Token):
        word = token.text
        if word not in {"input.int", "input.float", "input.bool", "ta.crossover", "ta.crossunder", *_INDICATORS}:
            raise PineError(token.line, f"Function {word!r} is outside the supported Pine subset.")
        positional, named = self.arguments()
        if word.startswith("input."):
            args = _bind(positional, named, ("defval", "title"), {
                "minval", "maxval", "step", "tooltip", "inline", "group", "confirm", "display", "active",
            }, token.line)
            if "defval" not in args:
                raise PineError(token.line, f"{word} needs a literal default.")
            default = args.pop("defval")
            expected = {"input.int": {int}, "input.float": {int, float}, "input.bool": {bool}}[word]
            if type(default) not in expected:
                raise PineError(token.line, f"{word} needs a literal default of the matching type.")
            _input_options(args, expected, default, token.line)
            return default
        if word in _INDICATORS:
            args = _bind(positional, named, ("source", "length"), set(), token.line)
            if args.get("source") != _CLOSE:
                raise PineError(token.line, f"{word} accepts close or an alias of close as its source.")
            length = _bounded_int(args.get("length"), 1, 1000, token.line, "Indicator length")
            return {"indicator": _INDICATORS[word], "window": length}
        args = _bind(positional, named, ("source1", "source2"), set(), token.line)
        return {
            "op": "cross_above" if word == "ta.crossover" else "cross_below",
            "left": _operand(args.get("source1"), token.line),
            "right": _operand(args.get("source2"), token.line),
        }


def _bind(positional: list, named: dict, names: tuple, allowed: set, line: int) -> dict:
    if len(positional) > len(names):
        raise PineError(line, "Too many positional arguments for this call.")
    result = dict(zip(names, positional))
    for name, value in named.items():
        if name in result:
            raise PineError(line, f"Duplicate argument {name!r}.")
        if name not in names and name not in allowed:
            raise PineError(line, f"Unsupported argument {name!r}.")
        result[name] = value
    return result


def _input_options(args: dict, expected: set, default, line: int) -> None:
    for name, value in args.items():
        if name in {"minval", "maxval", "step"}:
            allowed = bool not in expected and type(value) in expected
            if name == "minval":
                allowed = allowed and default >= value
            elif name == "maxval":
                allowed = allowed and default <= value
            else:
                allowed = allowed and value > 0
        elif name in {"confirm", "active"}:
            allowed = type(value) is bool
        elif name == "display":
            allowed = isinstance(value, _Enum) and value.name.startswith("display.")
        else:
            allowed = isinstance(value, str)
        if not allowed:
            raise PineError(line, f"Invalid static input argument {name!r}.")


def _expanded_limits(roots: list[tuple[bool | dict, int]]) -> None:
    count = 0
    indicators = set()
    for root, line in roots:
        pending = [(root, 1)]
        while pending:
            item, depth = pending.pop()
            count += 1
            if count > 128 or depth > 12:
                raise PineError(line, "Expanded rules exceed 128 nodes or 12 condition levels. Simplify the repeated guards.")
            if not isinstance(item, dict):
                continue
            if "indicator" in item:
                indicators.add((item["indicator"], item.get("window")))
            elif "not" in item:
                pending.append((item["not"], depth + 1))
            elif "op" in item:
                pending.extend((item[side], depth) for side in ("left", "right"))
            else:
                pending.extend((child, depth + 1) for children in item.values() for child in children)
            if len(indicators) > 32:
                raise PineError(line, "Use no more than 32 distinct indicators.")


def _relation(rule: dict):
    if "op" in rule:
        return rule["left"], rule["right"], _RELATIONS[rule["op"]]
    if "not" in rule and isinstance(inner := rule["not"], dict) and "op" in inner:
        if not inner["op"].startswith("cross_"):
            left, right, allowed = _relation(inner)
            return left, right, {-1, 0, 1} - allowed
    return None


def _threshold(relation: tuple):
    left, right, signs = relation
    if isinstance(left, dict) and type(right) in {int, float}:
        return left, right, signs
    if isinstance(right, dict) and type(left) in {int, float}:
        return right, left, {-sign for sign in signs}
    return None


def _disjoint_comparisons(left: dict, right: dict) -> bool:
    a, b = _relation(left), _relation(right)
    if a is not None and b is not None:
        if a[:2] == b[:2]:
            return not (a[2] & b[2])
        if a[:2] == b[:2][::-1]:
            return not (a[2] & {-value for value in b[2]})
        lower, upper = _threshold(a), _threshold(b)
        if lower is not None and upper is not None and lower[0] == upper[0]:
            if lower[1] > upper[1]:
                lower, upper = upper, lower
            possible = ((-1, -1), (0, -1), (1, -1), (1, 0), (1, 1))
            return not any(x in lower[2] and y in upper[2] for x, y in possible)
    return False


def _exclusive(left, right) -> bool:
    """Prove simple guard disjointness; reject guesses about indicator behavior."""
    # Group decomposition in both directions can visit the same pair more than once.
    groups = {}

    def check(first, second):
        groups[id(first)] = first
        groups[id(second)] = second
        return prove(id(first), id(second))

    @cache
    def prove(first_id, second_id):
        first, second = groups[first_id], groups[second_id]
        if first is False or second is False:
            return True
        if first is True or second is True:
            return False
        if first.get("not") == second or second.get("not") == first:
            return True
        for group, other in ((first, second), (second, first)):
            if "all" in group and any(check(child, other) for child in group["all"]):
                return True
            if "any" in group and all(check(child, other) for child in group["any"]):
                return True
        return _disjoint_comparisons(first, second)

    return check(left, right)


class _Parser:
    def __init__(self, statements: list[_Statement]) -> None:
        self.statements = statements
        self.variables = {}
        self.orders: list[_Order] = []
        self.default_quantity = 1

    def parse(self) -> dict:
        declaration = self.statements[0]
        expression = _Expression(declaration.tokens, self.variables)
        if declaration.indent or not expression.accept("strategy"):
            raise PineError(declaration.line, "The first statement must declare strategy(...).")
        title = self._declaration(expression, declaration.line)
        stop = self._block(1, 0, True, 1)
        if stop != len(self.statements):
            raise PineError(self.statements[stop].line, "An else branch requires a preceding if at the same indent.")
        return self._rules(title, declaration.line)

    def _declaration(self, expression: _Expression, line: int) -> str:
        positional, named = expression.arguments()
        expression.finish()
        boolean_display = {"overlay", "explicit_plot_zorder", "behind_chart"}
        integer_display = {"precision", "max_lines_count", "max_labels_count", "max_boxes_count", "max_polylines_count"}
        next_open = {"process_orders_on_close", "calc_on_every_tick", "calc_on_order_fills", "use_bar_magnifier"}
        args = _bind(positional, named, ("title", "shorttitle"), {
            *boolean_display, *integer_display, *next_open, "pyramiding", "default_qty_type", "default_qty_value",
        }, line)
        title = args.pop("title", None)
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80 or not title.isprintable():
            raise PineError(line, "strategy(...) needs a printable title of up to 80 characters.")
        if "shorttitle" in args and not isinstance(args.pop("shorttitle"), str):
            raise PineError(line, "shorttitle must be text.")
        for key in next_open & args.keys():
            if args.pop(key) is not False:
                raise PineError(line, f"{key} must be false for next-open execution.")
        for key in boolean_display & args.keys():
            if type(args.pop(key)) is not bool:
                raise PineError(line, f"{key} must be true or false.")
        for key in integer_display & args.keys():
            _bounded_int(args.pop(key), 0, 1000, line, key)
        _bounded_int(args.pop("pyramiding", 1), 0, 1, line, "pyramiding")
        if args.pop("default_qty_type", _Enum("strategy.fixed")) != _Enum("strategy.fixed"):
            raise PineError(line, "Only strategy.fixed order sizing is supported.")
        self.default_quantity = _bounded_int(args.pop("default_qty_value", 1), 1, 100, line, "Contract quantity")
        return title.strip()

    def _block(self, start: int, indent: int, guard: bool | dict, depth: int) -> int:
        if depth > 12:
            raise PineError(self.statements[start].line, "Nested if branches are limited to 12 levels.")
        index = start
        while index < len(self.statements):
            statement = self.statements[index]
            if statement.indent < indent:
                break
            if statement.indent > indent:
                raise PineError(statement.line, "Unexpected indentation. Put order calls inside an if or else block.")
            first = statement.tokens[0].text
            if first == "else":
                break
            if first == "if":
                index = self._branches(index, indent, guard, depth)
            else:
                self._simple(statement, guard, top_level=indent == 0)
                index += 1
        return index

    def _branches(self, index: int, indent: int, guard: bool | dict, depth: int) -> int:
        remaining = guard
        first_branch = True
        while index < len(self.statements):
            statement = self.statements[index]
            tokens = statement.tokens[1:]
            if not first_branch and tokens and tokens[0].text == "if":
                tokens = tokens[1:]
            elif not first_branch and tokens:
                raise PineError(statement.line, "Only else or else if is supported here.")
            if first_branch or len(statement.tokens) > 1:
                if not tokens:
                    raise PineError(statement.line, "Add a Boolean expression to this if branch.")
                expression = _Expression(tokens, self.variables)
                condition = _condition(expression.parse(), statement.line)
                expression.finish()
                _expanded_limits([(condition, statement.line)])
                branch_guard = _join("all", [remaining, condition], statement.line)
                remaining = _join("all", [remaining, _negate(condition)], statement.line)
                _expanded_limits([(branch_guard, statement.line)])
                _expanded_limits([(remaining, statement.line)])
            else:
                branch_guard = remaining
            child = index + 1
            if child >= len(self.statements) or self.statements[child].indent <= indent:
                raise PineError(statement.line, "Indent at least one statement beneath this branch.")
            index = self._block(child, self.statements[child].indent, branch_guard, depth + 1)
            if (index >= len(self.statements) or self.statements[index].indent != indent
                    or self.statements[index].tokens[0].text != "else"):
                return index
            if not first_branch and len(statement.tokens) == 1:
                raise PineError(self.statements[index].line, "An else branch cannot follow a final else.")
            first_branch = False
        return index

    def _simple(self, statement: _Statement, guard: bool | dict, *, top_level: bool) -> None:
        expression = _Expression(statement.tokens, self.variables)
        name = expression.peek()
        if name in _ORDER_CALLS:
            self._order(expression, guard)
        elif name in _DRAWINGS:
            expression.take()
            expression.expect("(")
            remaining = 1
            while remaining:
                token = expression.take().text
                remaining += (token == "(") - (token == ")")
            expression.finish()
        elif top_level:
            self._assignment(expression)
        else:
            raise PineError(statement.line, f"Unsupported statement {name!r} inside an if block.")

    def _assignment(self, expression: _Expression) -> None:
        token = expression.take()
        type_name = None
        constant = token.text == "const"
        if constant:
            token = expression.take()
        if token.text in _TYPES:
            type_name = token.text
            token = expression.take()
        name = token.text
        if not _IDENTIFIER.fullmatch(name) or name in {"if", "else", "true", "false", "close", "and", "or", "not", "strategy"}:
            raise PineError(token.line, f"Unsupported statement or assignment name {name!r}.")
        if name in self.variables:
            raise PineError(token.line, "Assignments must have a unique name. Reassignment is unsupported.")
        if not expression.accept("="):
            raise PineError(token.line, f"Unsupported statement {name!r}. Expected a single assignment with =.")
        result = expression.parse()
        expression.finish()
        if constant and not isinstance(result, (int, float, bool, str)):
            raise PineError(token.line, "A constant assignment must use a static value.")
        if type_name == "bool":
            _condition(result, token.line)
        elif type_name == "int" and type(result) is not int:
            raise PineError(token.line, "An int assignment must have an integer value.")
        elif type_name == "float":
            _operand(result, token.line)
        elif type_name == "string" and not isinstance(result, str):
            raise PineError(token.line, "A string assignment must have a text value.")
        if isinstance(result, dict) and "indicator" not in result:
            _expanded_limits([(result, token.line)])
        self.variables[name] = result

    def _order(self, expression: _Expression, guard: bool | dict) -> None:
        token = expression.take()
        function = token.text
        positional, named = expression.arguments()
        expression.finish()
        shared = {"comment", "disable_alert"}
        if function == "strategy.entry":
            args = _bind(positional, named, ("id", "direction", "qty"), shared, token.line)
        elif function == "strategy.close":
            args = _bind(positional, named, ("id",), shared | {"immediately"}, token.line)
        else:
            args = _bind(positional, named, ("comment",), shared | {"immediately"}, token.line)
        if "comment" in args and not isinstance(args.pop("comment"), str):
            raise PineError(token.line, "Order comment must be text.")
        if type(args.pop("disable_alert", True)) is not bool:
            raise PineError(token.line, "disable_alert must be Boolean.")
        if args.pop("immediately", False) is not False:
            raise PineError(token.line, "Same-bar closes are unsupported. Leave immediately false.")
        if function == "strategy.close_all":
            order = _Order(token.line, "close_all", "", guard)
        else:
            order_id = args.get("id")
            if not isinstance(order_id, str) or not 1 <= len(order_id) <= 100 or not order_id.isprintable():
                raise PineError(token.line, "A market order needs a printable string ID.")
            if function == "strategy.entry":
                direction = args.get("direction")
                if direction not in (_Enum("strategy.long"), _Enum("strategy.short")):
                    raise PineError(token.line, "Use strategy.long or strategy.short for direction.")
                quantity = _bounded_int(args.get("qty", self.default_quantity), 1, 100, token.line, "Contract quantity")
                order = _Order(token.line, "entry", order_id, guard, direction.name.split(".")[1], quantity)
            else:
                order = _Order(token.line, "close", order_id, guard)
        if len(self.orders) >= 32:
            raise PineError(token.line, "Use no more than 32 order statements.")
        _expanded_limits([(guard, token.line)])
        self.orders.append(order)

    def _rules(self, title: str, line: int) -> dict:
        entries = [order for order in self.orders if order.action == "entry"]
        exits = [order for order in self.orders if order.action != "entry"]
        if not entries:
            raise PineError(line, "Add at least one strategy.entry market order.")
        ids_by_side = {}
        sides_by_id = {}
        quantity = entries[0].quantity
        for entry in entries:
            if entry.quantity != quantity:
                raise PineError(entry.line, "All entries must use the same fixed whole-contract quantity.")
            if ids_by_side.setdefault(entry.side, entry.name) != entry.name:
                raise PineError(entry.line, "Each direction must use just one entry ID.")
            if sides_by_id.setdefault(entry.name, entry.side) != entry.side:
                raise PineError(entry.line, "Long and short entries need distinct IDs.")
        for exit_order in exits:
            if exit_order.action == "close" and exit_order.name not in sides_by_id:
                raise PineError(exit_order.line, f"Close references unknown entry ID {exit_order.name!r}.")
        for index, entry in enumerate(entries):
            for other in [*entries[index + 1:], *exits]:
                compatible = other.action == "entry" and entry.side == other.side
                if not compatible and not _exclusive(entry.guard, other.guard):
                    raise PineError(max(entry.line, other.line),
                                    f"Orders on lines {entry.line} and {other.line} may fire together. Use mutually exclusive guards or if/else.")
        output = {
            "version": 1, "id": _strategy_id(title), "label": title, "position_mode": "hold",
            "long": False, "fixed_contracts": quantity,
        }
        roots = []
        for side in ids_by_side:
            side_entries = [entry for entry in entries if entry.side == side]
            side_exits = [exit_order for exit_order in exits
                          if exit_order.action == "close_all" or sides_by_id[exit_order.name] == side]
            for name, orders in ((side, side_entries), (f"exit_{side}", side_exits)):
                if orders:
                    order_line = orders[-1].line
                    output[name] = _join("any", [order.guard for order in orders], order_line)
                    roots.append((output[name], order_line))
        if "long" not in ids_by_side:
            roots.append((False, line))
        _expanded_limits(roots)
        return output


def _strategy_id(title: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = "-".join(re.findall(r"[a-z0-9]+", ascii_title.lower()))
    return ("pine-" + (slug or "strategy"))[:48].rstrip("-")


def parse_pine(source: str) -> dict:
    """Translate supported Pine to validated JSON rule data without executing source code."""
    if not isinstance(source, str) or len(source) > _MAX_BYTES:
        raise PineError(1, "Pine source must be text no larger than 16 KiB.")
    try:
        size = len(source.encode("utf-8"))
    except UnicodeError:
        raise PineError(1, "Pine source must be valid UTF-8 text.") from None
    if size > _MAX_BYTES:
        raise PineError(1, "Pine source must be text no larger than 16 KiB.")
    return _Parser(_statements(source.removeprefix("\ufeff"))).parse()
