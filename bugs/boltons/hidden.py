import pytest
from boltons.setutils import IndexedSet


def updated(*arguments):
    numbers = IndexedSet([1])
    try:
        assert numbers.update(*arguments) is None
    except TypeError as error:
        return error
    return list(numbers)


@pytest.mark.parametrize("kind", [list, tuple, iter, IndexedSet, dict.fromkeys])
def test_several_arguments(kind):
    assert updated(kind([2, 1]), kind([]), kind([3, 2, 4])) == [1, 2, 3, 4]


def test_items_that_can_be_opened_themselves_stay_whole():
    assert updated([(5, 6)], ["ab", (5, 6)]) == [1, (5, 6), "ab"]


def test_texts_are_opened_like_in_a_normal_set():
    assert updated("ab", "bc") == [1, "a", "b", "c"]


def test_one_argument_and_none_still_work():
    assert updated([3, 2]) == [1, 3, 2]
    assert updated() == [1]
