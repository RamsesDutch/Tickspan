"""Compile a bounded Pine indicator subset into data for live charts."""

from dataclasses import dataclass
import re

from .pine import (
    PineError, _DIRECTIVE, _Enum, _Expression, _IDENTIFIER, _bind, _bounded_int, _numeric,
    _statements, _string,
)


CHART_INDICATOR_MAX_BYTES = 16 * 1024
_MAX_PLOTS = 8
_MAX_TREE_NODES = 128
_MAX_TREE_DEPTH = 16
_MAX_TABLES = 4
_MAX_CELLS = 16
_MAX_TOTAL_NODES = 512
_SOURCES = frozenset({
    "open", "high", "low", "close", "volume", "hl2", "hlc3", "ohlc4", "hlcc4", "time_close", "timenow",
})
_AVERAGES = frozenset({"sma", "ema", "wma", "rma", "highest", "lowest", "rsi", "stdev"})
_ARITHMETIC = {"+": "add", "-": "sub", "*": "mul", "/": "div", "%": "mod"}
_COMPARE = {"<", "<=", ">", ">=", "==", "!="}
_SHAPES = {"shape.circle", "shape.diamond", "shape.triangleup", "shape.triangledown", "shape.square"}
_LOCATIONS = {"location.abovebar", "location.belowbar"}
_SIZES = {"size.tiny", "size.small", "size.normal", "size.large", "size.huge"}
_TABLE_POSITIONS = {f"position.{vertical}_{horizontal}"
                    for vertical in ("top", "middle", "bottom") for horizontal in ("left", "center", "right")}
_PLOT_STYLES = {"plot.style_line", "plot.style_linebr"}
_LINE_STYLES = {
    **{"plot.linestyle_" + style: style for style in ("solid", "dotted", "dashed")},
    **{"hline.style_" + style: style for style in ("solid", "dotted", "dashed")},
}
_FORMATS = {"format.inherit", "format.price", "format.volume", "format.percent"}
_COLORS = {
    "aqua": "#00bcd4", "black": "#363a45", "blue": "#2196f3", "fuchsia": "#e040fb",
    "gray": "#787b86", "green": "#4caf50", "lime": "#00e676", "maroon": "#880e4f",
    "navy": "#311b92", "olive": "#808000", "orange": "#ff9800", "purple": "#9c27b0",
    "red": "#f23645", "silver": "#b2b5be", "teal": "#089981", "white": "#ffffff", "yellow": "#fdd835",
}
_COLOR_LITERAL = re.compile(
    r"""//[^\r\n]*|"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?(?!\w)"""
)


@dataclass(frozen=True, slots=True)
class _Color:
    hex: str
    opacity: float = 1.0


@dataclass(frozen=True, slots=True)
class _InputNumber:
    number: float | int


@dataclass(frozen=True, slots=True)
class _Live:
    kind: str
    tree: dict


@dataclass(frozen=True, slots=True)
class _UserFunction:
    parameter: str
    result: object


@dataclass(frozen=True, slots=True)
class _Table:
    definition: dict


def _expand_color(match: re.Match) -> str:
    literal = match[0]
    if not literal.startswith("#"):
        return literal
    red, green, blue = (int(literal[index:index + 2], 16) for index in (1, 3, 5))
    alpha = int(literal[7:], 16) if len(literal) == 9 else 255
    # Reuse the strategy tokenizer by expressing a hex literal as a static RGB call.
    return f"color.rgb({red},{green},{blue},{100 * (255 - alpha) / 255})"


def _static(value):
    return value.number if isinstance(value, _InputNumber) else value


def _kind(value):
    if isinstance(value, _Live):
        return value.kind
    value = _static(value)
    if type(value) in (int, float, dict):
        return "number"
    return {bool: "bool", str: "string", _Color: "color"}.get(type(value))


def _css(color: _Color) -> str:
    return color.hex if color.opacity == 1 else f"{color.hex}{round(color.opacity * 255):02x}"


def _tree(value, kind: str, line: int) -> dict:
    if _kind(value) != kind:
        messages = {
            "number": "Use a numeric expression made from prices, volume, or supported indicators.",
            "bool": "Use a Boolean expression or comparison.",
            "string": "Use a string expression.",
            "color": "Use a color expression.",
        }
        raise PineError(line, messages[kind])
    value = _static(value)
    if isinstance(value, _Live):
        return value.tree
    if isinstance(value, dict):
        return value
    return {"op": "constant", "value": _css(value) if isinstance(value, _Color) else value}


def _value(kind: str, tree: dict):
    return tree if kind == "number" else _Live(kind, tree)


def _series(value, line: int) -> dict:
    return _tree(value, "number", line)


def _enum_suffix(value, allowed: set, line: int, label: str) -> str:
    if not isinstance(value, _Enum) or value.name not in allowed:
        raise PineError(line, f"Choose a supported {label}.")
    return value.name.split(".", 1)[1]


def _checked_text(value, line: int, label: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80 or not value.isprintable():
        raise PineError(line, f"{label} requires printable text of up to 80 characters.")
    return value.strip()


def _constant_arithmetic(left, right, operator, line, version):
    qualified_input = isinstance(left, _InputNumber) or isinstance(right, _InputNumber)
    left, right = _static(left), _static(right)
    if operator == "+":
        result = left + right
    elif operator == "-":
        result = left - right
    elif operator == "*":
        result = left * right
    elif right == 0:
        raise PineError(line, "A constant divisor cannot be zero.")
    elif operator == "%":
        result = left % right
        if result and (left < 0) != (right < 0):
            result -= right
    elif type(left) is type(right) is int and left % right == 0:
        result = left // right
    elif version == 5 and not qualified_input and type(left) is type(right) is int:
        result = abs(left) // abs(right)
        if (left < 0) != (right < 0):
            result = -result
    else:
        result = left / right
    checked = _numeric(result, line)
    return _InputNumber(checked) if qualified_input else checked


class _IndicatorExpression(_Expression):
    def __init__(self, tokens, variables: dict, version: int) -> None:
        super().__init__(tokens, variables)
        self.version = version

    def parse(self):
        test = self._logical(self._and, "or")
        if not self.accept("?"):
            return test
        line = self.line
        yes = self.parse()
        self.expect(":")
        no = self.parse()
        return self.conditional(test, yes, no, line)

    @staticmethod
    def conditional(test, yes, no, line):
        guard = _tree(test, "bool", line)
        kind = _kind(yes)
        if kind is None or _kind(no) != kind:
            raise PineError(line, "Conditional branches need values of the same supported type.")
        if type(test) is bool:
            return yes if test else no
        return _value(kind, {"op": "if", "test": guard, "yes": _tree(yes, kind, line), "no": _tree(no, kind, line)})

    def _and(self):
        return self._logical(self._comparison, "and")

    def _logical(self, operand, op):
        value = operand()
        while self.accept(op):
            line = self.line
            right = operand()
            left_tree, right_tree = _tree(value, "bool", line), _tree(right, "bool", line)
            value = _Live("bool", {"op": op, "left": left_tree, "right": right_tree})
        return value

    def _comparison(self):
        left = self._sum()
        if self.peek() not in _COMPARE:
            return left
        token = self.take()
        right = self._sum()
        kind = _kind(left)
        if kind is None or _kind(right) != kind or (kind != "number" and token.text not in {"==", "!="}):
            raise PineError(token.line, "Compare matching numeric values, or test matching expressions for equality.")
        return _Live("bool", {"op": token.text, "left": _tree(left, kind, token.line), "right": _tree(right, kind, token.line)})

    def _sum(self):
        return self._arithmetic(self._product, {"+", "-"})

    def _product(self):
        return self._arithmetic(self._unary, {"*", "/", "%"})

    def _arithmetic(self, operand, operators):
        value = operand()
        while self.peek() in operators:
            operator = self.take()
            right = operand()
            if type(_static(value)) in (int, float) and type(_static(right)) in (int, float):
                value = _constant_arithmetic(value, right, operator.text, operator.line, self.version)
            elif operator.text == "+" and _kind(value) == _kind(right) == "string":
                value = _Live("string", {"op": "add", "left": _tree(value, "string", operator.line),
                                         "right": _tree(right, "string", operator.line)})
            else:
                value = {"op": _ARITHMETIC[operator.text], "left": _series(value, operator.line),
                         "right": _series(right, operator.line)}
        return value

    def _unary(self):
        prefixes = []
        while self.peek() in {"+", "-", "not"}:
            prefixes.append(self.take())
            if len(prefixes) > 12:
                raise PineError(self.line, "Too many nested unary operators.")
        value = self._atom()
        if self.accept("["):
            line = self.line
            if not isinstance(value, (dict, _Live)):
                raise PineError(line, "History offsets need a chart series or earlier series assignment.")
            offset = _bounded_int(_static(self.parse()), 0, 1000, line, "History offset")
            self.expect("]")
            kind = _kind(value)
            value = _value(kind, {"op": "history", "input": _tree(value, kind, line), "offset": offset})
        for token in reversed(prefixes):
            if token.text == "not":
                value = _Live("bool", {"op": "not", "input": _tree(value, "bool", token.line)})
            elif token.text == "+":
                _series(value, token.line)
            elif type(_static(value)) in (int, float):
                value = _constant_arithmetic(0, value, "-", token.line, self.version)
            else:
                value = {"op": "sub", "left": _series(0, token.line), "right": _series(value, token.line)}
        return value

    def _atom(self):
        token = self.take()
        word = token.text
        if token.kind == "number":
            if len(word) > 64:
                raise PineError(token.line, "This numeric literal is too long.")
            value = float(word) if any(char in word for char in ".eE") else int(word)
            return _numeric(value, token.line)
        if token.kind == "string":
            value = _string(token)
            if len(value) > 256:
                raise PineError(token.line, "Indicator text literals can contain at most 256 characters.")
            return value
        if word == "(":
            value = self.parse()
            self.expect(")")
            return value
        if self.peek() == "(":
            return self._function(token)
        if word in {"true", "false"}:
            return word == "true"
        if word in _SOURCES:
            return {"op": "source", "name": word}
        if word.startswith("color.") and word[6:] in _COLORS:
            return _Color(_COLORS[word[6:]])
        if (word in _PLOT_STYLES or word in _LINE_STYLES or word in _FORMATS or word in _SHAPES
                or word in _LOCATIONS or word in _SIZES or word in _TABLE_POSITIONS or word in {"display.all", "display.none"}):
            return _Enum(word)
        if word in self.variables:
            return self.variables[word]
        raise PineError(token.line, f"Unknown or unsupported indicator expression {word!r}.")

    def _function(self, token):
        namespace, _, name = token.text.rpartition(".")
        if namespace == "ta" and (name in _AVERAGES or name == "atr"):
            return self._average(name, token.line)
        if token.text in {"input", "input.int", "input.float", "input.source", "input.bool", "input.color"}:
            return self._input(token)
        if token.text in {"color.new", "color.rgb"}:
            return self._color(name, token.line)
        if token.text in {"math.floor", "math.max", "str.tostring"}:
            return self._utility(token)
        if token.text == "table.new":
            return self._table(token.line)
        function = self.variables.get(token.text)
        if isinstance(function, _UserFunction):
            positional, named = self.arguments()
            args = _bind(positional, named, (function.parameter,), set(), token.line)
            argument = _series(args.get(function.parameter), token.line)
            result_kind = _kind(function.result)
            return _value(result_kind, self._substitute(_tree(function.result, result_kind, token.line), argument))
        raise PineError(token.line, f"Function {token.text!r} is outside the supported indicator subset.")

    @staticmethod
    def _substitute(node: dict, argument: dict) -> dict:
        if node["op"] == "arg":
            return argument
        return {key: _IndicatorExpression._substitute(value, argument) if isinstance(value, dict) else value
                for key, value in node.items()}

    def _utility(self, token) -> dict | _Live:
        positional, named = self.arguments()
        line = token.line
        if token.text == "math.max":
            args = _bind(positional, named, ("number0", "number1"), set(), line)
            return {"op": "max", "left": _series(args.get("number0"), line),
                    "right": _series(args.get("number1"), line)}
        args = _bind(positional, named, ("number" if token.text == "math.floor" else "value",), set(), line)
        if token.text == "math.floor":
            return {"op": "floor", "input": _series(args.get("number"), line)}
        value = args.get("value")
        kind = _kind(value)
        if kind not in {"number", "bool", "string"}:
            raise PineError(line, "str.tostring needs a number, Boolean, or string.")
        return _Live("string", {"op": "tostring", "input": _tree(value, kind, line)})

    def _table(self, line: int) -> _Table:
        positional, named = self.arguments()
        args = _bind(positional, named, ("position", "columns", "rows"),
                     {"border_width", "border_color", "frame_width", "frame_color"}, line)
        columns = _bounded_int(_static(args.get("columns")), 1, 8, line, "Table column count")
        rows = _bounded_int(_static(args.get("rows")), 1, 8, line, "Table row count")
        if columns * rows > _MAX_CELLS:
            raise PineError(line, f"Tables support at most {_MAX_CELLS} cells.")
        definition = {"position": _enum_suffix(args.get("position"), _TABLE_POSITIONS, line, "table position"),
                      "columns": columns, "rows": rows, "cells": []}
        for field in ("border", "frame"):
            width = field + "_width"
            color = field + "_color"
            definition[width] = _bounded_int(_static(args.get(width, 0)), 0, 5, line, width.replace("_", " ").title())
            paint = args.get(color, _Color(_COLORS["gray"]))
            if not isinstance(paint, _Color):
                raise PineError(line, f"{color} needs a static Pine color.")
            definition[color] = _css(paint)
        return _Table(definition)

    def _average(self, name: str, line: int) -> dict:
        positional, named = self.arguments()
        if name == "atr":
            args = _bind(positional, named, ("length",), set(), line)
        elif name in {"highest", "lowest"} and ((len(positional) == 1 and not named) or
                                                (not positional and set(named) == {"length"})):
            args = _bind(positional, named, ("length",), set(), line)
            args["source"] = {"op": "source", "name": "high" if name == "highest" else "low"}
        else:
            parameters = ("source", "length", "biased") if name == "stdev" else ("source", "length")
            args = _bind(positional, named, parameters, set(), line)
        if args.get("biased", True) is not True:
            raise PineError(line, "ta.stdev supports the default population standard deviation (biased=true).")
        length = _bounded_int(_static(args.get("length")), 1, 1000, line, "Indicator length")
        if name == "atr":
            return {"op": name, "length": length}
        return {"op": name, "input": _series(args.get("source"), line), "length": length}

    def _input(self, token):
        positional, named = self.arguments()
        args = _bind(positional, named, ("defval", "title"),
                     {"minval", "maxval", "step", "tooltip", "inline", "group", "confirm", "display"}, token.line)
        default = args.pop("defval", None)
        kind = token.text
        allowed_types = {
            "input.int": (int,), "input.float": (float, int), "input.bool": (bool,),
            "input.color": (_Color,), "input.source": (dict,), "input": (int, float, bool, str, _Color, dict),
        }
        if (type(default) not in allowed_types[kind]
                or (isinstance(default, dict) and default["op"] != "source")):
            raise PineError(token.line, f"{kind} requires a supported default of the matching type.")
        for name, value in args.items():
            if name in {"minval", "maxval", "step"}:
                valid = type(default) in (int, float) and type(value) in (int, float)
                if valid:
                    if name == "minval":
                        valid = value <= default
                    elif name == "maxval":
                        valid = value >= default
                    else:
                        valid = value > 0
            elif name == "confirm":
                valid = type(value) is bool
            elif name == "display":
                valid = isinstance(value, _Enum) and value.name in ("display.all", "display.none")
            else:
                valid = isinstance(value, str)
            if not valid:
                raise PineError(token.line, f"Invalid static input argument {name!r}.")
        if type(default) in (int, float):
            return _InputNumber(float(default) if kind == "input.float" else default)
        return default

    def _color(self, name: str, line: int) -> _Color | _Live:
        positional, named = self.arguments()
        if name == "new":
            args = _bind(positional, named, ("color", "transp"), set(), line)
            base = args.get("color")
            if not isinstance(base, _Color) or isinstance(args.get("transp"), dict):
                return _Live("color", {"op": "color_alpha", "input": _tree(base, "color", line),
                                       "transparency": _series(args.get("transp"), line)})
            hex_color = base.hex
        else:
            args = _bind(positional, named, ("red", "green", "blue", "transp"), set(), line)
            channels = [_bounded_int(_static(args.get(channel)), 0, 255, line, channel.title())
                        for channel in ("red", "green", "blue")]
            hex_color = "#" + "".join(format(channel, "02x") for channel in channels)
        transparency = _numeric(_static(args.get("transp", 0 if name == "rgb" else None)), line)
        if not 0 <= transparency <= 100:
            raise PineError(line, "Color transparency must be between 0 and 100.")
        return _Color(hex_color, 1 - transparency / 100)


class _Compiler:
    def __init__(self, statements, version: int) -> None:
        self.statements = statements
        self.version = version
        self.variables = {}
        self.definitions = {}
        self.initializers = {}
        self.tables = []
        self.plots = []
        self.node_count = 0

    def _expr(self, statement, variables=None):
        return _IndicatorExpression(statement.tokens, self.variables if variables is None else variables, self.version)

    def compile(self) -> dict:
        first = self.statements[0]
        declaration = self._expr(first)
        if first.indent or not declaration.accept("indicator"):
            raise PineError(first.line, "Start with indicator(...). Use Strategy Library for a strategy(...).")
        positional, named = declaration.arguments()
        declaration.finish()
        args = _bind(positional, named, ("title", "shorttitle", "overlay"),
                     {"precision", "format", "timeframe", "timeframe_gaps"}, first.line)
        title = _checked_text(args.get("title"), first.line, "indicator(...)")
        if "shorttitle" in args:
            _checked_text(args["shorttitle"], first.line, "Short title")
        # These hints control label formatting in TradingView.
        if "precision" in args:
            _bounded_int(args["precision"], 0, 16, first.line, "Precision")
        if "format" in args and not (isinstance(args["format"], _Enum) and args["format"].name in _FORMATS):
            raise PineError(first.line, "Only static Pine label formats are supported.")
        if args.get("timeframe", "") != "" or type(args.get("timeframe_gaps", True)) is not bool:
            raise PineError(first.line, "An indicator uses the active Market chart timeframe.")
        overlay = args.get("overlay", False)
        if type(overlay) is not bool:
            raise PineError(first.line, "overlay must be true or false.")
        index = 1
        while index < len(self.statements):
            statement = self.statements[index]
            if statement.indent:
                raise PineError(statement.line, "Unexpected indentation. Use a top-level declaration or a supported if block.")
            expression = self._expr(statement)
            if expression.peek() == "if":
                index = self._if_statement(index)
                continue
            if any(token.text == "=>" for token in statement.tokens):
                index = self._define_function(index, expression)
                continue
            if expression.peek() in ("plot", "hline"):
                self._plot(expression)
            elif expression.peek() == "plotshape":
                self._shape(expression)
            elif expression.peek() == "table.cell":
                self._cell(expression, True)
            else:
                self._assignment(expression)
            index += 1
        if not self.plots and not any(table["cells"] for table in self.tables):
            raise PineError(first.line, "Add at least one plot(), hline(), plotshape(), or visible table cell.")
        if not overlay and any(plot.get("kind") == "shape" for plot in self.plots):
            raise PineError(first.line, "Above-bar and below-bar shapes require overlay=true.")
        if not overlay and self.tables:
            raise PineError(first.line, "Chart tables require overlay=true.")
        result = {"title": title, "overlay": overlay, "plots": self.plots, "version": self.version}
        if self.definitions:
            result["variables"] = self.definitions
        if self.tables:
            result["tables"] = self.tables
        return result

    def _name_available(self, name) -> bool:
        return (_IDENTIFIER.fullmatch(name) is not None and name not in _SOURCES and name not in self.variables
                and name not in self.initializers
                and name not in {"if", "else", "for", "while", "switch", "true", "false", "indicator"})

    def _assign_value(self, name: str, value, line: int):
        if isinstance(value, _Live):
            self._register(value.tree, line)
            self.definitions[name] = value.tree
            value = _Live(value.kind, {"op": "ref", "name": name})
        elif isinstance(value, dict):
            self._count_nodes(value, line)
        self.variables[name] = value

    def _assignment(self, expression: _IndicatorExpression) -> None:
        name = expression.take()
        constant = name.text == "const"
        persistent = name.text == "var"
        if constant or persistent:
            name = expression.take()
        declared = None
        if name.text in {"int", "float", "bool", "string", "color", "table"}:
            declared = name.text
            name = expression.take()
        if not self._name_available(name.text) or not expression.accept("="):
            raise PineError(name.line, f"Unsupported indicator statement near {name.text!r}. Use a unique assignment.")
        value = expression.parse()
        expression.finish()
        static = _static(value)
        if constant and isinstance(value, (dict, _InputNumber, _Live, _Table)):
            raise PineError(name.line, "A const assignment requires a static value.")
        matches = {"int": type(static) is int, "float": _kind(value) == "number", "bool": _kind(value) == "bool",
                   "string": _kind(value) == "string", "color": _kind(value) == "color",
                   "table": isinstance(value, _Table)}
        if declared is not None and not matches[declared]:
            raise PineError(name.line, f"Assignment to {name.text!r} requires {declared} values.")
        if declared == "float" and type(static) is int:
            value = _InputNumber(float(static)) if isinstance(value, _InputNumber) else float(static)
        if isinstance(value, _Table):
            if not persistent or len(self.tables) == _MAX_TABLES:
                raise PineError(name.line, f"Declare tables with var and use at most {_MAX_TABLES} tables.")
            if any(table["position"] == value.definition["position"] for table in self.tables):
                raise PineError(name.line, "Give each table a distinct chart position.")
            self.tables.append(value.definition)
        elif persistent:
            if isinstance(value, (dict, _Live, _InputNumber)) or _kind(value) is None:
                raise PineError(name.line, "A var initializer must be a static value before exhaustive conditional reassignment.")
            self.initializers[name.text] = _kind(value)
            return
        elif isinstance(value, _UserFunction):
            raise PineError(name.line, "A helper name must be called with its argument.")
        self._assign_value(name.text, value, name.line)

    def _define_function(self, index, expression) -> int:
        name = expression.take()
        if not self._name_available(name.text):
            raise PineError(name.line, "Give the helper a unique name.")
        expression.expect("(")
        parameter = expression.take().text
        if not _IDENTIFIER.fullmatch(parameter) or parameter in _SOURCES:
            raise PineError(name.line, "Use one named numeric helper parameter.")
        expression.expect(")")
        expression.expect("=>")
        index += 1
        variables = {**self.variables, parameter: {"op": "arg"}}
        if expression.peek():
            expression.variables = variables
        else:
            if index == len(self.statements) or not self.statements[index].indent:
                raise PineError(name.line, "Provide an indented helper expression.")
            expression = self._expr(self.statements[index], variables)
            index += 1
        body = expression.parse()
        expression.finish()
        kind = _kind(body)
        if kind is None:
            raise PineError(name.line, "A helper needs one expression with a supported result type.")
        self._count_nodes(_tree(body, kind, name.line), name.line)
        self.variables[name.text] = _UserFunction(parameter, body)
        return index

    def _if_statement(self, index: int) -> int:
        first = self.statements[index].line
        branches = []
        while index < len(self.statements):
            statement = self.statements[index]
            expression = self._expr(statement)
            if branches and (statement.indent or not expression.accept("else")):
                break
            has_test = expression.accept("if")
            test = expression.parse() if has_test else None
            expression.finish()
            if has_test:
                _tree(test, "bool", statement.line)
            index += 1
            body = []
            while index < len(self.statements) and self.statements[index].indent:
                item = self.statements[index]
                if body and item.indent != body[0].indent:
                    raise PineError(item.line, "Use consistently indented statements in this if branch.")
                body.append(item)
                index += 1
            if not body:
                raise PineError(statement.line, "Add an indented expression to this if branch.")
            branches.append((test, body))
            if not has_test:
                break
        test, body = branches[0]
        if len(branches) == 1 and all(item.tokens[0].text == "table.cell" for item in body):
            for item in body:
                self._cell(self._expr(item), test)
        else:
            self._conditional_assignment(branches, first)
        return index

    def _conditional_assignment(self, branches, first: int):
        if branches[-1][0] is not None or any(len(body) != 1 for _, body in branches):
            raise PineError(first, "A reassignment needs one assignment per branch and a final else.")
        name = branches[0][1][0].tokens[0].text
        if name not in self.initializers:
            raise PineError(first, "Declare a static var before assigning it in each branch.")
        expected = self.initializers[name]
        values = []
        for test, (statement,) in branches:
            expression = self._expr(statement)
            expression.expect(name)
            expression.expect(":=")
            value = expression.parse()
            expression.finish()
            if _kind(value) != expected:
                raise PineError(statement.line, f"Reassignment to {name!r} needs {expected} values.")
            values.append((test, value))
        result = values[-1][1]
        for test, value in reversed(values[:-1]):
            result = _IndicatorExpression.conditional(test, value, result, first)
        self._assign_value(name, result, first)
        del self.initializers[name]

    def _plot(self, expression: _IndicatorExpression) -> None:
        token = expression.take()
        if len(self.plots) >= _MAX_PLOTS:
            raise PineError(token.line, f"An indicator can contain at most {_MAX_PLOTS} plots.")
        positional, named = expression.arguments()
        expression.finish()
        horizontal = token.text == "hline"
        if horizontal:
            names = ("price", "title", "color", "linestyle", "linewidth")
            extra = set()
        else:
            names = ("series", "title", "color", "linewidth", "style")
            extra = {"linestyle"}
        args = _bind(positional, named, names, extra, token.line)
        style = args.get("style", _Enum("plot.style_line"))
        if not isinstance(style, _Enum) or style.name not in _PLOT_STYLES:
            raise PineError(token.line, "Only line plots are supported.")
        value = args.get("price" if horizontal else "series")
        if horizontal and type(_static(value)) not in (int, float):
            raise PineError(token.line, "hline requires a static numeric price.")
        series = _series(value, token.line)
        width = _bounded_int(_static(args.get("linewidth", 1)), 1, 5, token.line, "Line width")
        color = args.get("color")
        if color is not None and not isinstance(color, _Color):
            raise PineError(token.line, "Plot color must be a static Pine color.")
        dash = args.get("linestyle", _Enum("hline.style_dashed" if horizontal else "plot.linestyle_solid"))
        prefix = "hline.style_" if horizontal else "plot.linestyle_"
        if not isinstance(dash, _Enum) or not dash.name.startswith(prefix) or dash.name not in _LINE_STYLES:
            raise PineError(token.line, "Choose a supported solid, dotted, or dashed line style.")
        title = _checked_text(args.get("title", f"Plot {len(self.plots) + 1}"), token.line, "Plot title")
        self._register(series, token.line)
        self.plots.append({
            "title": title, "expression": series, "color": color.hex if color is not None else None,
            "opacity": color.opacity if color is not None else 1.0, "width": width, "dash": _LINE_STYLES[dash.name],
        })

    def _shape(self, expression: _IndicatorExpression) -> None:
        token = expression.take()
        if len(self.plots) >= _MAX_PLOTS:
            raise PineError(token.line, f"An indicator can contain at most {_MAX_PLOTS} plots.")
        positional, named = expression.arguments()
        expression.finish()
        args = _bind(positional, named, ("series", "title", "style", "location", "color"), {"size"}, token.line)
        series = _tree(args.get("series"), "bool", token.line)
        title = _checked_text(args.get("title", f"Plot {len(self.plots) + 1}"), token.line, "Plot title")
        color = args.get("color", _Color(_COLORS["blue"]))
        if not isinstance(color, _Color):
            raise PineError(token.line, "Plot shape color must be a static Pine color.")
        kind = _enum_suffix(args.get("style", _Enum("shape.circle")), _SHAPES, token.line, "marker shape")
        location = _enum_suffix(args.get("location", _Enum("location.abovebar")), _LOCATIONS, token.line, "marker location")
        size = _enum_suffix(args.get("size", _Enum("size.normal")), _SIZES, token.line, "marker size")
        self._register(series, token.line)
        self.plots.append({"kind": "shape", "title": title, "expression": series, "shape": kind,
                           "location": location, "size": size, "color": color.hex, "opacity": color.opacity})

    def _cell(self, expression: _IndicatorExpression, condition: bool) -> None:
        token = expression.take()
        if type(condition) is not bool:
            raise PineError(token.line, "Use a static Boolean or input.bool() to show or hide a table.")
        positional, named = expression.arguments()
        expression.finish()
        args = _bind(positional, named, ("table_id", "column", "row", "text"),
                     {"text_color", "bgcolor", "text_size"}, token.line)
        table = args.get("table_id")
        if not isinstance(table, _Table):
            raise PineError(token.line, "Use the name of a table created with var table.new().")
        spec = table.definition
        column = _bounded_int(_static(args.get("column")), 0, spec["columns"] - 1, token.line, "Table column")
        row = _bounded_int(_static(args.get("row")), 0, spec["rows"] - 1, token.line, "Table row")
        if any((cell["column"], cell["row"]) == (column, row) for cell in spec["cells"]):
            raise PineError(token.line, "Define each table cell once.")
        size = _enum_suffix(args.get("text_size", _Enum("size.normal")), _SIZES, token.line, "table text size")
        cell = {
            "column": column, "row": row, "text_size": size, "condition": _tree(condition, "bool", token.line),
            "text": _tree(args.get("text", ""), "string", token.line),
            "text_color": _tree(args.get("text_color", _Color(_COLORS["black"])), "color", token.line),
            "bgcolor": _tree(args.get("bgcolor", _Color(_COLORS["gray"], 0.0)), "color", token.line),
        }
        for field in ("condition", "text", "text_color", "bgcolor"):
            self._register(cell[field], token.line)
        spec["cells"].append(cell)

    def _register(self, tree: dict, line: int) -> None:
        self.node_count += self._count_nodes(tree, line)
        if self.node_count > _MAX_TOTAL_NODES:
            raise PineError(line, f"Combined output exceeds {_MAX_TOTAL_NODES} expression nodes.")

    @staticmethod
    def _count_nodes(tree: dict, line: int) -> int:
        size = 0
        pending = [(tree, 1)]
        while pending:
            node, depth = pending.pop()
            size += 1
            if size > _MAX_TREE_NODES or depth > _MAX_TREE_DEPTH:
                raise PineError(line, "Indicator expressions are too complex. Simplify nested operations.")
            pending.extend((child, depth + 1) for child in node.values() if isinstance(child, dict))
        return size


def compile_indicator(source: str) -> dict:
    """Translate supported Pine v5/v6 source into JSON-safe chart expressions."""
    if not isinstance(source, str) or len(source) > CHART_INDICATOR_MAX_BYTES:
        raise PineError(1, "Provide Pine indicator source of at most 16 KiB.")
    try:
        size = len(source.encode("utf-8"))
    except UnicodeEncodeError:
        raise PineError(1, "Pine indicator source must be valid UTF-8 text.") from None
    if size > CHART_INDICATOR_MAX_BYTES:
        raise PineError(1, "Provide Pine indicator source of at most 16 KiB.")
    source = source.removeprefix("\ufeff")
    statements = _statements(_COLOR_LITERAL.sub(_expand_color, source), indicator=True)
    version = next(int(match[1]) for line in source.splitlines()
                   if (match := _DIRECTIVE.fullmatch(line.strip())))
    try:
        return _Compiler(statements, version).compile()
    except (OverflowError, RecursionError):
        raise PineError(1, "Indicator expression exceeds the supported size or numeric range.") from None
