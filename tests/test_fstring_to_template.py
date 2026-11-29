"""H7242 — tools/fstring_to_template.py moves an f-string into a Jinja2 template verbatim.

The programme's contract is byte-identical output, so the test renders the
converted call next to the original f-string and compares, then checks that
every refusal the tool promises really refuses.
"""
import ast
import sys
from pathlib import Path

import jinja2
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import fstring_to_template as f2t  # noqa: E402

NAME = "x_body.html"


def _convert(source):
    tree = ast.parse(source)
    node = next(n for n, _ in f2t.iter_fstrings(tree))
    return f2t.convert(source, node, NAME)


def _render(source, namespace):
    new_source, template = _convert(source)
    env = jinja2.Environment(loader=jinja2.DictLoader({NAME: template}), autoescape=True)
    exec(source, namespace)  # the original f-string
    expected = namespace["body"]
    namespace["_JINJA_ENV"] = env
    exec(new_source, namespace)  # the template call
    return namespace["body"], expected, template


def test_render_equals_the_f_string():
    source = 'body = f"""<h1>{esc(title)}</h1>\\n<p>{len(rows)} · {raw!r} · {tag!s}</p>"""'
    namespace = {
        "esc": lambda s: s.replace("&", "&amp;"),
        "title": "A&B — Cyrillic текст",
        "rows": [1, 2, 3],
        "raw": "<x>",
        "tag": "<b>",
    }
    got, expected, template = _render(source, namespace)
    assert got == expected
    # The literal text is verbatim; each interpolation is a safe value, in order.
    assert template == "<h1>{{ v000|safe }}</h1>\n<p>{{ v001|safe }} · {{ v002|safe }} · {{ v003|safe }}</p>"


def test_format_spec_is_the_call_the_f_string_makes():
    source = 'body = f"""{pct:.1f} {n:,} {tag!s:>6} {raw!r}"""'
    namespace = {"pct": 12.456, "n": 1234567, "tag": "<b>", "raw": "<x>"}
    got, expected, _ = _render(source, namespace)
    assert got == expected
    assert expected.startswith("12.5 1,234,567") and expected.endswith("<b> '<x>'")


def test_evaluates_interpolations_left_to_right():
    calls = []

    def step(name):
        calls.append(name)
        return name

    source = 'body = f"""[{step("a")}{step("b")}{step("c")}]"""'
    got, expected, _ = _render(source, {"step": step})
    assert got == expected == "[abc]"
    assert calls == ["a", "b", "c", "a", "b", "c"]


def test_source_still_parses_and_names_the_template():
    source = "def page():\n    body = f'''<p>{x}</p>'''\n    return body"
    new_source, _ = _convert(source)
    ast.parse(new_source)
    assert "'x_body.html'" in new_source
    assert "v000=(str(x))" in new_source


@pytest.mark.parametrize(
    "source, reason",
    [
        ('body = f"""<i>{{{{ not for jinja }}}}"""', "Jinja delimiter"),
        ('body = f"""{{% if 1 %}}"""', "Jinja delimiter"),
        ('body = f"""{{# comment }}"""', "Jinja delimiter"),
        ('body = f"""<p>{x}</p>\\n"""', "ends with a newline"),
        ('body = f"""<p>{x}</p>\\r\\n"""', "carries a CR"),
        ('body = f"""<p>{x:{w}}</p>"""', "dynamic format spec"),
    ],
)
def test_refuses_what_cannot_be_verbatim(source, reason):
    with pytest.raises(f2t.Refused, match=reason):
        _convert(source)


def test_census_counts_physical_source_lines():
    long_body = "<p>line</p>\n" * 49 + "<p>last</p>"  # real newlines inside the literal
    source = f'body = f"""{{x}}{long_body}"""\nshort = f"<b>{{x}}</b>"\n'
    rows = f2t.fstring_census(source)
    assert [(r["kind"], r["span"]) for r in rows] == [("f-string", 50)]
    assert rows[0]["interpolations"] == 1 and rows[0]["trailing_nl"] is False


_LINES = ["<p>line " + str(i) + ("}</p>" if i % 7 == 0 else "</p>") for i in range(1, 44)]
LONG_CONST = "\n".join(_LINES) + "\n<p>last</p>"  # 44 lines; every 7th carries a stray `}`


def _convert_const(source):
    tree = ast.parse(source)
    node = next(n for n, _ in f2t.iter_constants(tree))
    return f2t.convert(source, node, NAME)


def test_plain_constant_keeps_a_stray_close_brace_and_its_value():
    source = 'js = """<h1>T</h1>""" + data + """' + LONG_CONST + '"""'
    new_source, template = _convert_const(source)
    assert template == LONG_CONST  # a stray `}` is text for Jinja: kept, not refused
    assert new_source == "js = \"\"\"<h1>T</h1>\"\"\" + data + _JINJA_ENV.get_template('%s').render()" % NAME
    env = jinja2.Environment(loader=jinja2.DictLoader({NAME: template}), autoescape=True)
    original, converted = {"data": "x"}, {"data": "x", "_JINJA_ENV": env}
    exec(source, original)
    exec(new_source, converted)
    assert converted["js"] == original["js"]


def test_plain_constant_with_an_open_expression_is_refused():
    source = 'js = """' + LONG_CONST + '{{ value }}"""'
    with pytest.raises(f2t.Refused, match="Jinja delimiter"):
        _convert_const(source)


def test_a_docstring_is_never_a_template():
    source = 'def page():\n    """' + LONG_CONST + '"""\n    return 1\n'
    assert [n for n, _ in f2t.iter_constants(ast.parse(source))] == []
    with pytest.raises(SystemExit, match="no unique plain string constant"):
        f2t.select_node(ast.parse(source), source, const_at=2)


def test_census_lists_plain_constants_too():
    source = 'js = """' + LONG_CONST + '"""\n'
    rows = f2t.fstring_census(source)
    assert [(r["kind"], r["span"], r["interpolations"]) for r in rows] == [("const", 44, 0)]
