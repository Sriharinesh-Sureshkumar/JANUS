"""The right code must be picked, within the size limit, and nothing hidden silently."""

import time

import pytest

from janus_agents import context
from janus_agents.context import Picked, pick


def project(**files: str) -> dict[str, bytes]:
    """Some files that have nothing to do with the bugs in these tests."""
    others = {
        f"shop/other_{n}.py": f"def paint_{n}(wall):\n    return wall.colour + {n}\n"
        for n in range(30)
    }
    named = {name.replace("__", "/") + ".py": text for name, text in files.items()}
    return {path: text.encode() for path, text in (others | named).items()}


def paths(picked: Picked) -> list[str]:
    return [shown.path for shown in picked.files]


CART = "def total_price(cart):\n    return sum(item.price for item in cart)\n"


@pytest.mark.parametrize(
    "report",
    [
        "total_price returns 0",
        "TotalPrice is wrong",
        "The total price of my cart is wrong",
        "the PRICES are wrong",
        "Something is wrong in shop/cart.py",
        r"C:\Users\me\shop\cart.py:2 is broken",
        'File "/home/me/work/shop/cart.py", line 2, in <genexpr>',
    ],
)
def test_the_right_file_comes_first(report):
    picked = pick(project(shop__cart=CART), report)
    assert paths(picked)[0] == "shop/cart.py"
    assert picked.files[0].text == CART and picked.files[0].whole


def test_a_file_named_in_a_traceback_beats_one_with_similar_words():
    files = project(shop__cart=CART, shop__tax="def tax(x):\n    return x\n")
    report = 'total price of the cart\nFile "/x/shop/tax.py", line 2\nKeyError'
    assert paths(pick(files, report))[:2] == ["shop/tax.py", "shop/cart.py"]


def test_the_longest_matching_path_is_meant():
    files = project(utils="a = 1\n", shop__utils="b = 2\n")
    picked = pick(files, 'File "/x/shop/utils.py", line 1')
    assert paths(picked)[0] == "shop/utils.py"
    both = paths(pick(files, "see utils.py"))  # equally good
    assert sorted(both) == ["shop/utils.py", "utils.py"]


def test_a_file_with_the_function_beats_one_that_only_calls_it():
    for name in ("total_price", "_total_price", "totalPrice", "_total"):
        calls = f"from shop.cart import {name}\n" + f"{name}(cart)\n" * 9
        code = CART.replace("total_price", name)
        picked = pick(project(shop__cart=code, shop__app=calls), f"{name} is wrong")
        assert paths(picked) == ["shop/cart.py", "shop/app.py"]


def test_common_words_do_not_count():
    files = project(shop__cart=CART, shop__a="# this is not what we expected when\n")
    picked = pick(files, "This is not what we expected when I look at the price")
    assert paths(picked) == ["shop/cart.py"]


def test_a_name_with_capitals_is_split():
    files = project(shop__a="class HTTPServer:\n    pass\n")
    assert paths(pick(files, "the http server hangs")) == ["shop/a.py"]


@pytest.mark.parametrize(
    "imports",
    [
        "from . import (\n    db,\n)",
        "from shop.db import load",
        "from . import db",
        "import shop.db as d",
        "import db",
    ],
)
def test_the_cause_can_be_one_step_away(imports):
    app = f"{imports}\n\ndef show_invoice():\n    return 1\n"
    files = project(shop__app=app, shop__db="def load(key):\n    return key\n")
    picked = pick(files, "The invoice is empty")
    assert paths(picked) == ["shop/app.py", "shop/db.py"]


@pytest.mark.parametrize(
    "place",
    [
        'File "/v/lib/python3.12/site-packages/shop/cart.py", line 605',
        'File "/app/shop/cart.py", line 605',
        "src/shop/cart.py:605",
        "WARNING:src/shop/cart.py:605",
        "src/shop/cart.py:605:shop.cart:boom",
        r"C:\Users\me\shop\cart.py:605",
        "./cart.py:605",
        'File "/home/me/python3/shop-app/src/shop/cart.py", line 605',
        "SRC/Shop/Cart.py#L605",
        "cart.py(605)",
        '\x1b[35m"/x/src/shop/cart.py"\x1b[0m, line \x1b[35m605\x1b[0m, in f',
        "文件src/shop/cart.py:605中",
    ],
)
def test_a_line_is_found_in_a_src_project(place):
    text = large()
    code = text.split("\n")[604]
    assert code.startswith("    return ")
    [shown, *_] = pick(project(src__shop__cart=text), place, 2000).files
    assert shown.path == "src/shop/cart.py"
    assert f"{code}\n" in shown.text


def test_a_file_of_another_package_is_not_mixed_up():
    files = project(utils="def f():\n    return 1\n", shop__cart=CART)
    for folder in (
        "site-packages/requests",
        "lib/python3.12/json",
        "Python312/Lib/json",
    ):
        report = f'the price\nFile "/x/{folder}/utils.py", line 1'
        assert paths(pick(files, report))[0] == "shop/cart.py"


def test_a_similar_path_in_another_package_is_not_mixed_up():
    files = project(shop__api__views="def f():\n    return 1\n")
    report = "/x/site-packages/other/api/views.py:2"
    assert context._named(files, report.replace("site-packages/", "")).lines
    named = context._named(files, report)
    assert named.lines == {} and named.last is None


def test_the_right_one_of_many_files_with_the_same_name_is_found():
    files = {f"d{n}/api/views.py": b"def total():\n    pass\n" for n in range(300)}
    report = 'File "/x/d299/api/views.py", line 2 total'
    for order in (files, dict(reversed(files.items()))):
        assert context._named(order, report).lines == {"d299/api/views.py": {2}}
    assert context._named(files, "api/views.py:2 and views.py:3").lines == {}
    few = dict(list(files.items())[:5])
    assert len(context._named(few, "api/views.py:2 and views.py:3").lines) == 5


def test_a_file_name_can_mix_alphabets():
    files = project(shop__cart=CART)
    for path in ("lib/注文cart.py", "lib/注文.py"):
        report = f'the total price\nFile "/x/{path}", line 1'
        assert paths(pick(files | {path: b"x = 1\n"}, report))[0] == path


def test_a_file_in_the_top_folder_is_found_by_its_full_path():
    files = project(app="x = 1\n", shop__app="y = 1\n")
    named = context._named(files, 'File "/home/me/project/app.py", line 1')
    assert named.lines == {"app.py": {1}}


def test_the_last_frame_of_a_traceback_counts_most():
    files = project(
        **{f"shop__step{n}": f"def go_{n}():\n    return {n}\n" for n in range(9)}
    )
    report = "".join(
        f'  File "/x/shop/step{n}.py", line 2, in f\n' for n in (3, 1, 8, 5)
    )
    assert paths(pick(files, report))[0] == "shop/step5.py"


@pytest.mark.parametrize("report", ["调用total返回错误", "total이 틀리게", "ค่าtotalผิด"])
def test_a_name_inside_text_without_spaces(report):
    assert paths(pick(project(shop__cart=CART), report)) == ["shop/cart.py"]


def test_the_end_of_a_very_long_report_is_read():
    files = project(shop__cart=CART)
    assert not pick(files, "x" * 50_000).report_cut
    for report in ("total price " + "x " * 50_000, "x " * 50_000 + " total price"):
        picked = pick(files, report)
        assert paths(picked) == ["shop/cart.py"] and picked.report_cut


def test_an_everyday_word_is_not_taken_for_a_function():
    files = project(
        shop__cart=CART, shop__a="def total():\n    pass\n" + "x = colour\n" * 99
    )
    assert paths(pick(files, "the total price of a cart"))[0] == "shop/cart.py"
    for report in ("`total` is wrong", "total() is wrong"):
        assert paths(pick(files, report))[0] == "shop/a.py"


def test_a_word_that_is_everywhere_says_little():
    files = {f"a/{n}.py": b"shop = 1\n" * 50 for n in range(50)}
    files["cart.py"] = CART.encode() + b"# shop\n"
    assert paths(pick(files, "shop shop shop shop price")) == ["cart.py"]


def test_tests_come_after_the_code():
    test = "def test_total_price():\n    assert total_price([]) == 0 # cart price\n"
    files = project(shop__cart=CART, tests__test_cart=test)
    assert paths(pick(files, "total price of the cart")) == [
        "shop/cart.py",
        "tests/test_cart.py",
    ]


def test_other_files_are_shown_only_if_named():
    files = project(shop__cart=CART) | {"rules.toml": b"price = 1\n"}
    assert "rules.toml" not in paths(pick(files, "total price"))
    assert paths(pick(files, "total price, see rules.toml"))[0] == "rules.toml"


def test_nothing_matches():
    files = project(shop__cart=CART)
    for report in ("", "it does not work", "नमस्ते", "?!"):
        assert pick(files, report) == Picked((), (), (), False)
    assert pick({}, "total price") == Picked((), (), (), False)


# Large files


def large(functions: int = 200) -> str:
    parts = ["import os\n\n"]
    for n in range(functions):
        parts.append(f"def paint_{n}(wall):\n    # {'x' * 200}\n    return {n}\n\n")
    parts[150] = "@cached\ndef refund(order):\n    return order.money\n\n"
    return "".join(parts)


def test_a_large_file_is_shown_in_pieces():
    text = large()
    picked = pick(project(shop__big=text), "the refund of an order is wrong", 2000)
    [shown] = picked.files
    assert not shown.whole and len(shown.text) <= 1000
    assert shown.text.startswith("import os\n")
    assert "@cached\ndef refund(order):\n    return order.money\n" in shown.text
    line = text[: text.index("@cached")].count("\n")
    assert f" to {line} are not shown]\n@cached\n" in shown.text


def test_every_line_of_a_large_file_is_shown_or_counted_as_left_out():
    text = large()
    rows = text.splitlines()
    shown, *_ = pick(project(shop__big=text), "refund paint wall", 20_000).files
    seen = []
    for row in shown.text.removesuffix("\n").split("\n"):
        if row.startswith("# [lines "):
            _, _, first, _, last, *_ = row.split(" ")
            assert int(first) == len(seen) + 1
            seen += rows[int(first) - 1 : int(last)]
        else:
            seen.append(row)
    assert seen == rows


def test_the_line_of_a_traceback_decides_which_piece_is_shown():
    text = large()
    line = text[: text.index("return 77\n")].count("\n") + 1
    report = f'the refund\nFile "/x/shop/big.py", line {line}, in f'
    [shown] = pick(project(shop__big=text), report, 1200).files
    assert "return 77\n" in shown.text


def test_the_notes_count_towards_the_limit():
    text = "".join(f"def {'refund' if n % 2 else 'x'}():1\n" for n in range(3000))
    for size in (1000, 20_000):
        [shown] = pick(project(shop__big=text), "refund", size).files
        assert len(shown.text) <= size and shown.text.count("not shown") > 5


def test_sharing_out_the_rest_never_takes_anything_away(monkeypatch):
    first, fit = {}, context._fit

    def watch(file, *rest):
        text = fit(file, *rest)
        first.setdefault(file.path, len(text))
        return text

    monkeypatch.setattr(context, "_fit", watch)
    files = project(
        **{f"shop__cart{n}": large(150 + n) + CART + "#" * n * 40 for n in range(10)}
    )
    for size in range(1000, 9000, 250):
        first.clear()
        picked = pick(files, "total price of the cart, refund wall", size)
        assert all(len(s.text) >= first[s.path] > 0 for s in picked.files)
        assert sum(len(shown.text) for shown in picked.files) <= size


def test_a_method_is_shown_without_the_rest_of_its_class():
    text = "class Shop:\n" + "".join(
        f"    def paint_{n}(self):\n        return {n}\n\n" for n in range(100)
    )
    text += "    def refund(self):\n        # Pay\n\n    @param x\n        return 1\n"
    [shown] = pick(project(shop__big=text), "refund", 1000).files
    assert "    def refund(self):\n        # Pay\n\n    @param x\n" in shown.text
    assert "paint_90" not in shown.text


def test_a_single_large_file_gets_all_the_room():
    text = large()
    [shown] = pick(project(shop__big=text), "refund", len(text) + 100).files
    assert shown.whole and shown.text == text


def test_the_end_of_a_large_file_is_exact():
    for end in ("", "\n", "\n\n"):
        text = large() + "def last():\n    return refund" + end
        [shown] = pick(project(shop__big=text), "refund", 2000).files
        assert shown.text.endswith(f"\ndef last():\n    return refund{end}")
        beginning = pick(project(shop__big=text), "os.import", 0)
        assert beginning.files == ()
        shown = pick(project(shop__big=text), "shop/big.py", 2000).files[0]
        count = len(text.splitlines())
        assert shown.text.endswith(f" to {count} are not shown]\n")


def test_a_piece_keeps_its_decorator_and_its_first_line():
    long = "@route(\n    '/x',\n)\ndef pay(order):\n" + "    a = 1\n" * 300
    long += "    return money\n"
    [shown] = pick(project(shop__big=large() + long), "money", 6000).files
    assert "@route(\n    '/x',\n)\ndef pay(order):\n" in shown.text
    assert "    return money\n" in shown.text


def test_a_named_large_file_without_a_match_shows_its_beginning():
    [shown] = pick(project(shop__big=large()), "see shop/big.py", 2000).files
    assert shown.text.startswith("import os\n") and not shown.whole


def test_a_named_text_file_does_not_take_the_place_of_code():
    readme = {"README.md": b"total price cart\n" * 5000}
    files = project(shop__cart=large() + CART) | readme
    report = "total price of the cart on the wall, see README.md"
    picked = pick(files, report, 10_000)
    size = {shown.path: len(shown.text) for shown in picked.files}
    assert size["README.md"] < 4000 < 5000 < size["shop/cart.py"]


def test_the_size_limit_holds_and_what_did_not_fit_is_listed():
    same = {f"shop__cart{n}": CART + "#" * 400 for n in range(40)}
    for size in (0, 100, 1000, 5000, 9999):
        picked = pick(project(**same), "total price cart", size)
        assert sum(len(shown.text) for shown in picked.files) <= size
        both = paths(picked) + list(picked.left_out)
        assert sorted(both) == sorted(f"shop/cart{n}.py" for n in range(40))


def test_one_large_file_leaves_room_for_others():
    files = project(shop__big=large(), shop__cart=CART)
    picked = pick(files, "shop/big.py paint wall, total price", 10_000)
    assert paths(picked)[:2] == ["shop/big.py", "shop/cart.py"]


# Untrusted input


def test_files_that_cannot_be_read_as_text_are_listed():
    files = project(shop__cart=CART) | {
        "a/price.py": b"\xff\xfe total price cart",
        "b/price.py": b"total price\0cart",
        "c/price.py": b"",
        "d/price.py": b"total price cart\n" * 200_000,
    }
    files["data.bin"] = b"\0"
    picked = pick(files, "total price cart")
    assert paths(picked)[0] == "shop/cart.py"
    assert picked.unreadable == ("a/price.py", "b/price.py", "d/price.py")
    assert "data.bin" in pick(files, "see data.bin").unreadable


def test_windows_line_ends_do_not_change_what_is_picked():
    files = project(shop__cart=CART)
    files["shop/cart.py"] = b"\xef\xbb\xbf" + CART.replace("\n", "\r\n").encode()
    [shown] = pick(files, "total price").files
    assert shown.text == CART


@pytest.mark.parametrize(
    ("files", "report"),
    [
        ({f"d{n}/a.py": b"import a\n" * 50 for n in range(20_000)}, "a.py is wrong"),
        (
            {f"d{n}/__init__.py": b"x = 1\n" for n in range(20_000)},
            "__init__.py " * 9999,
        ),
        (
            {f"d{n}/b/a.py": b"x = 1\n" for n in range(20_000)},
            " ".join(f"{n}/b/a.py" for n in range(5000)),
        ),
    ],
)
def test_many_files_with_the_same_name(files, report):
    began = time.monotonic()
    pick(files, report)
    assert time.monotonic() - began < 20


@pytest.mark.parametrize(
    "nasty",
    [
        "a" * 1_000_000, "aA" * 500_000, "a." * 500_000, "a/" * 500_000,
        " " * 1_000_000, "\n" * 1_000_000, "import " * 150_000, "@\n" * 500_000,
        "from " + "." * 1_000_000, "(" * 1_000_000, "def " * 250_000,
        "\\" * 1_000_000, "1:" * 500_000, "from a import (" * 70_000,
        "from a import (\n" * 70_000, "`" * 1_000_000, "a_" * 500_000,
        "site-packages/" * 70_000,
    ],
)  # fmt: skip
def test_nasty_text_takes_no_long_time(nasty):
    files = project(shop__cart=CART, shop__nasty=nasty)
    began = time.monotonic()
    pick(files, f"total price {nasty}")
    pick(files, "total price shop/nasty.py")
    assert time.monotonic() - began < 10


def test_many_named_lines_take_no_long_time():
    files = {"m0.py": b"def total():\n" * 150_000}
    began = time.monotonic()
    pick(files, " ".join(f"m0.py:{n}" for n in range(4999)))
    assert time.monotonic() - began < 30


def test_the_order_of_the_files_does_not_matter():
    files = project(shop__cart=CART, shop__cart2=CART, shop__big=large())
    turned = dict(reversed(files.items()))
    assert pick(files, "cart refund price") == pick(turned, "cart refund price")
