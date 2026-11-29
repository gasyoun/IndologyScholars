#!/usr/bin/env python3
"""fstring_to_template.py — move ONE f-string of a generator into a Jinja2 template.

H7242 template-extraction programme (slices 1-2 did this by hand; slice 3 onward
uses this tool). The mechanism is byte-identical by construction:

* every `{expr}` of the f-string is precomputed, in the same left-to-right order
  the f-string itself evaluates them, into keyword arguments `v000=…, v001=…`
  (`str(expr)` for a bare interpolation, `format(expr, spec)` when the f-string
  carries a format spec — exactly the call the f-string makes);
* the literal text between the interpolations is taken from the parsed f-string
  (AST constants), never retyped, and written to the template verbatim;
* the template renders each value as `{{ vNNN|safe }}` — an f-string inserts
  raw, so no escaping is introduced even under `autoescape=True`.

The tool REFUSES (exit 2, nothing written) whenever verbatim cannot be promised:

* the literal text contains `{{`, `{%` or `{#` (Jinja would read it as syntax; a lone
  `}}` is plain text for Jinja and is kept);
* the literal text carries a CR or ends with a newline (the environment strips a
  trailing newline, `keep_trailing_newline` is False for `_JINJA_ENV`);
* an interpolation's source is not single-line (multi-line expressions), or its
  format spec is itself dynamic (`{w}`).

The proof that matters is NOT this tool but the run comparison: sha256 every file
a generator run writes before and after (PYTHONHASHSEED=0) — docs/TEMPLATE_EXTRACTION_H7242.md.

Usage (dry-run by default; --apply writes):

    python tools/fstring_to_template.py --census generate_publication_pages.py
    python tools/fstring_to_template.py generate_publication_pages.py \
        --at 4504 --template templates/findings_body.html --apply

--at LINE selects the f-string that STARTS on that line (AST line, 1-based).
--largest-in FUNCTION selects the longest f-string of that function.
--const-at LINE selects a PLAIN string constant (no interpolation) that starts on that
line: static HTML/JS/CSS blocks. Its template has no values; the call is
`_JINJA_ENV.get_template(…).render()`. A docstring is refused.
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

MIN_LITERAL_LINES = 40  # census threshold: smaller f-strings are not worth a template
JINJA_SYNTAX = ("{{", "{%", "{#")  # a lone `}}` is plain text for Jinja
CONVERSIONS = {-1: "str", ord("s"): "str", ord("r"): "repr", ord("a"): "ascii"}


class Refused(Exception):
    """The f-string cannot be moved verbatim."""


def _line_starts(source_bytes):
    starts = [0]
    pos = source_bytes.find(b"\n")
    while pos != -1:
        starts.append(pos + 1)
        pos = source_bytes.find(b"\n", pos + 1)
    return starts


def _abs_offset(line_starts, lineno, col_offset):
    # AST columns are UTF-8 BYTE offsets into the line.
    return line_starts[lineno - 1] + col_offset


def write_lf(path, text):
    """Write UTF-8 text with no newline translation (Python 3.9 has no Path.write_text(newline=))."""
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _segment(source, node):
    return ast.get_source_segment(source, node) or ""


def iter_fstrings(tree):
    """Yield (node, enclosing_function_name) for every JoinedStr in the tree."""
    stack = [(tree, None)]
    while stack:
        node, func = stack.pop()
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            if isinstance(child, ast.JoinedStr):
                yield child, name
            stack.append((child, name))


def _docstring_constants(tree):
    """ids of the constants that are docstrings (module / class / function)."""
    found = set()

    def visit(node):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body:
            first = body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                found.add(id(first.value))
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    return found


def iter_constants(tree):
    """Yield (node, enclosing_function_name) for every long PLAIN string constant."""
    docstrings = _docstring_constants(tree)
    # literal parts of an f-string belong to the f-string path
    docstrings.update(id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values)
    stack = [(tree, None)]
    while stack:
        node, func = stack.pop()
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else func
            if (
                isinstance(child, ast.Constant)
                and isinstance(child.value, str)
                and child.end_lineno - child.lineno + 1 >= MIN_LITERAL_LINES
                and id(child) not in docstrings
            ):
                yield child, name
            stack.append((child, name))


def literal_text(node):
    if isinstance(node, ast.Constant):  # a plain string constant
        return node.value
    return "".join(v.value for v in node.values if isinstance(v, ast.Constant))


def fstring_census(source):
    """Every f-string and every plain string constant at or above the threshold."""
    tree = ast.parse(source)
    rows = []
    for kind, items in (("f-string", iter_fstrings(tree)), ("const", iter_constants(tree))):
        for node, func in items:
            if node.end_lineno - node.lineno + 1 < MIN_LITERAL_LINES:
                continue
            text = literal_text(node)
            rows.append(
                {
                    "kind": kind,
                    "function": func,
                    "line": node.lineno,
                    "end": node.end_lineno,
                    "span": node.end_lineno - node.lineno + 1,
                    "interpolations": sum(isinstance(v, ast.FormattedValue) for v in getattr(node, "values", [])),
                    "literal_bytes": len(text.encode("utf-8")),
                    "jinja_syntax": any(tok in text for tok in JINJA_SYNTAX),
                    "cr": "\r" in text,
                    "trailing_nl": text.endswith("\n"),
                }
            )
    rows.sort(key=lambda r: (-r["span"], r["line"]))
    return rows


def build_template(node, source):
    """Return (template_text, [(name, replacement_expr)]) or raise Refused."""
    text = literal_text(node)
    if any(tok in text for tok in JINJA_SYNTAX):
        raise Refused("literal text contains a Jinja delimiter ({{, {% or {#)")
    if "\r" in text:
        raise Refused("literal text carries a CR")
    if text.endswith("\n"):
        raise Refused("literal text ends with a newline (the environment strips it)")
    if isinstance(node, ast.Constant):  # a plain constant: no values to interpolate
        return text, []
    parts = []
    args = []
    constants = iter(v.value for v in node.values if isinstance(v, ast.Constant))
    index = 0
    for value in node.values:
        if isinstance(value, ast.Constant):
            parts.append(next(constants))
            continue
        expr = _segment(source, value.value)
        if not expr or "\n" in expr:
            raise Refused(f"interpolation #{index} has no single-line source")
        conv = CONVERSIONS[value.conversion]
        if value.format_spec is None:
            rendered = f"{conv}({expr})"
        elif value.conversion == -1:
            # no `!s/!r/!a`: the f-string formats the VALUE itself (a float keeps `.1f`)
            rendered = f"format({expr}, {format_spec_source(value.format_spec, index)})"
        else:
            rendered = f"format({conv}({expr}), {format_spec_source(value.format_spec, index)})"
        name = f"v{index:03d}"
        parts.append("{{ " + name + "|safe }}")
        args.append((name, rendered))
        index += 1
    return "".join(parts), args


def format_spec_source(spec, index):
    """Python source of a CONSTANT format spec (`.1f` -> `'.1f'`).

    The AST gives no source segment for the spec's text, so it is rebuilt from
    the constants. A spec that is itself an f-string (`{w}`) is refused: the
    tool promises verbatim, and a rebuilt dynamic spec is not.
    """
    values = spec.values if isinstance(spec, ast.JoinedStr) else [spec]
    if any(not isinstance(v, ast.Constant) or not isinstance(v.value, str) for v in values):
        raise Refused(f"interpolation #{index} has a dynamic format spec")
    return repr("".join(v.value for v in values))


def render_call(template_rel, args, indent):
    """Python source of the render call that replaces the literal."""
    if not args:  # a plain constant: one line, valid anywhere an expression is
        return f"_JINJA_ENV.get_template({template_rel!r}).render()"
    pad = " " * (indent + 4)
    lines = ['_JINJA_ENV.get_template(', pad + repr(template_rel), pad[:-4] + ").render("]
    for i, (name, rendered) in enumerate(args):
        comma = "," if i < len(args) - 1 else ""
        lines.append(f"{pad}{name}=({rendered}){comma}")
    lines.append(" " * indent + ")")
    return "\n".join(lines)


def convert(source, node, template_rel):
    """Return (new_source, template_text) or raise Refused."""
    template_text, args = build_template(node, source)
    if isinstance(node, ast.Constant):
        # the replaced source must evaluate to exactly this constant (implicit
        # concatenation and prefixes included) — else the splice range is wrong
        segment = _segment(source, node)
        try:
            same = segment[:1] in "\"'" and ast.literal_eval(segment) == node.value
        except (ValueError, SyntaxError):
            same = False
        if not same:
            raise Refused("the literal's source does not evaluate to the constant")
    raw = source.encode("utf-8")
    starts = _line_starts(raw)
    begin = _abs_offset(starts, node.lineno, node.col_offset)
    end = _abs_offset(starts, node.end_lineno, node.end_col_offset)
    stmt_line = raw[starts[node.lineno - 1]:].split(b"\n", 1)[0]
    indent = len(stmt_line) - len(stmt_line.lstrip(b" "))
    call = render_call(template_rel, args, indent)
    new_source = (raw[:begin] + call.encode("utf-8") + raw[end:]).decode("utf-8")
    ast.parse(new_source)  # must still parse
    return new_source, template_text


def select_node(tree, source, at=None, largest_in=None, const_at=None):
    if const_at is not None:
        hits = [n for n, _ in iter_constants(tree) if n.lineno == const_at]
        if len(hits) != 1:
            sys.exit(f"REFUSED: no unique plain string constant starting on line {const_at} (found {len(hits)})")
        return hits[0]
    candidates = list(iter_fstrings(tree))
    if at is not None:
        hits = [n for n, _ in candidates if n.lineno == at]
    elif largest_in is not None:
        hits = sorted((n for n, f in candidates if f == largest_in), key=lambda n: n.end_lineno - n.lineno, reverse=True)[:1]
    else:
        hits = []
    if len(hits) != 1:
        sys.exit(f"REFUSED: no unique f-string for the selector (found {len(hits)})")
    return hits[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("src", type=Path)
    parser.add_argument("--census", action="store_true", help="list f-strings >= the threshold and exit")
    parser.add_argument("--at", type=int, help="line the f-string starts on")
    parser.add_argument("--const-at", type=int, help="line a plain string constant starts on")
    parser.add_argument("--largest-in", help="function to pick the longest f-string from")
    parser.add_argument("--template", help="template path relative to the repo root, e.g. templates/x_body.html")
    parser.add_argument("--apply", action="store_true", help="write the template and rewrite the source")
    args = parser.parse_args(argv)
    source = args.src.read_text(encoding="utf-8")
    if args.census:
        print("kind\tspan\tinterp\tlit_bytes\tfn\tline-end\tflags")
        for r in fstring_census(source):
            flags = ",".join(k for k in ("jinja_syntax", "cr", "trailing_nl") if r[k])
            print(f"{r['kind']}\t{r['span']}\t{r['interpolations']}\t{r['literal_bytes']}\t{r['function']}\t{r['line']}-{r['end']}\t{flags}")
        return 0
    if not args.template or (args.at is None and not args.largest_in and args.const_at is None):
        parser.error("need --template and a selector (--at LINE, --const-at LINE or --largest-in FUNCTION)")
    tree = ast.parse(source)
    node = select_node(tree, source, args.at, args.largest_in, args.const_at)
    template_path = Path(args.template)
    try:
        new_source, template_text = convert(source, node, str(template_path.relative_to("templates")))
    except Refused as exc:
        sys.exit(f"REFUSED: {exc}")
    func = next((f for n, f in iter_fstrings(tree) if n is node), None)
    n_interp = template_text.count("|safe")
    kind = "plain string constant" if isinstance(node, ast.Constant) else "f-string"
    print(f"{'APPLIED' if args.apply else 'DRY-RUN'}: {func} {kind} lines {node.lineno}-{node.end_lineno} "
          f"({node.end_lineno - node.lineno + 1} LOC, {n_interp} interpolations) -> {args.template}")
    print(f"source LOC {source.count(chr(10))} -> {new_source.count(chr(10))}")
    if args.apply:
        template_path.parent.mkdir(parents=True, exist_ok=True)
        write_lf(template_path, template_text)
        write_lf(args.src, new_source)
    return 0


if __name__ == "__main__":
    sys.exit(main())
