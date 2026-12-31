import pyparsing as pp
import pytest


def fits(rule, text):
    try:
        rule.parse_string(text, parse_all=True)
    except pp.ParseException:
        return False
    return True


@pytest.mark.parametrize("most", [1, 2, 3])
@pytest.mark.parametrize("repeat", [pp.ZeroOrMore, pp.OneOrMore])
def test_the_limit_holds_wherever_the_other_part_stands(repeat, most):
    rule = repeat("a", max=most) & pp.Literal("b")
    least = 1 if repeat is pp.OneOrMore else 0
    for count in range(most + 2):
        for before in range(count + 1):
            text = "a" * before + "b" + "a" * (count - before)
            assert fits(rule, text) == (least <= count <= most), text


def test_a_slice_and_using_a_rule_again():
    rule = pp.Literal("a")[..., 2] & "b"
    for _ in range(2):
        assert fits(rule, "aba") and not fits(rule, "aaba")


def test_what_is_too_much_is_left_for_the_next_part():
    rule = (pp.Literal("a")[..., 2] & "b") + "a"
    assert fits(rule, "abaa") and not fits(rule, "aba")


def test_names_still_work_with_a_limit():
    rule = pp.ZeroOrMore("a", max=2)("items") & "b"
    assert rule.parse_string("aba", parse_all=True)["items"].as_list() == ["a", "a"]


def test_two_limits_at_once():
    rule = pp.ZeroOrMore("a", max=2) & pp.OneOrMore("b", max=1) & "c"
    texts = ("aabc", "abca", "bc", "aaabc", "abbc", "aac")
    assert [fits(rule, text) for text in texts] == [True] * 3 + [False] * 3


def test_without_a_limit_nothing_changes():
    rule = pp.ZeroOrMore("a")("items") & "b"
    assert rule.parse_string("aaabaa", parse_all=True)["items"].as_list() == ["a"] * 5
