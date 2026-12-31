import pytest
import tools_data

FIRST = {"case_id": "CASE-1", "status": "open", "name": "अमित"}
SECOND = {"case_id": "CASE-2", "status": "open"}


@pytest.fixture(autouse=True)
def cases(tmp_path, monkeypatch):
    monkeypatch.setattr(tools_data, "CASES_PATH", str(tmp_path / "cases.json"))
    tools_data.save_case(FIRST)
    tools_data.save_case(SECOND)


@pytest.mark.parametrize("case", [FIRST, SECOND])
def test_only_the_named_case_changes(case):
    tools_data.update_case(case["case_id"], {"status": "closed", "note": "done"})
    changed = case | {"status": "closed", "note": "done"}
    others = [changed if old is case else old for old in (FIRST, SECOND)]
    assert tools_data.load_cases() == others


def test_an_unknown_case_changes_nothing():
    tools_data.update_case("CASE-3", {"status": "closed"})
    assert tools_data.load_cases() == [FIRST, SECOND]
