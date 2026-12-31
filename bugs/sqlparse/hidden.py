import pytest
import sqlparse


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("db.schema.tbl.col", "col"),
        ("schema.tbl.col", "col"),
        ('"a"."b"."c"', "c"),
        ("a.b.c AS other", "c"),
        ("a.b.c other", "c"),
        ("one.two.func(1)", "func"),
        ("one.two.func(x.y)", "func"),
        ("tbl.col", "col"),
        ("tbl.col AS other", "col"),
        ("col", "col"),
    ],
)
def test_the_last_part_is_the_name(text, name):
    assert sqlparse.parse(text)[0].tokens[0].get_real_name() == name


def test_another_name_still_wins():
    named = sqlparse.parse("a.b.c AS other")[0].tokens[0]
    assert (named.get_name(), named.get_alias()) == ("other", "other")
