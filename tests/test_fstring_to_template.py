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
    assert [r["span"] for r in rows] == [50]
    assert rows[0]["interpolations"] == 1 and rows[0]["trailing_nl"] is False
