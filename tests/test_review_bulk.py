import pytest
from scripts import review_bulk as bulk


def issue(title, groups, priority=2, previous=""):
    return {"title": title, "groups": groups, "priority": priority, "previous": previous}


def test_one_call_for_44_groups_and_priority(tmp_path):
    rows = [{"group": n, "required": n <= 4} for n in range(1, 45)]
    batch = {"id": "2026-12-16-0001", "items": [{} for _ in rows]}
    calls = []
    def chief(root, prompt, shape):
        calls.append(prompt)
        return {"issues": [issue("A", [1, 2]), issue("a", [3]), issue("B", [4], 1, "old")],
                "clear": list(range(5, 45)), "limitations": ""}
    assert bulk.inventory(chief, tmp_path, rows, {"old": {}}, batch, lambda: None, lambda: False)
    assert len(calls) == 1
    urgent, common = batch["issues"]
    assert urgent["previous"] == "old" and urgent["inputs"] == [3]
    assert common["inputs"] == [0, 1, 2]


@pytest.mark.parametrize("groups,clear", [([1], []), ([1], [1,2]), ([2], [1]), ([1,3], [2])])
def test_coverage(groups, clear):
    with pytest.raises(bulk.InventoryError):
        bulk.validate({"issues": [issue("A", groups)], "clear": clear},
                      [{"group": 1, "required": True}, {"group": 2, "required": False}], {})


def test_merge_and_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(bulk, "LIMIT", 1)
    rows = [{"group": n, "required": True} for n in (1,2)]
    batch = {"id": "2026-12-16-0001", "items": [{},{}]}
    calls = []
    def chief(root, prompt, shape):
        calls.append(prompt)
        groups = [1,2] if "merge-1.jsonl" in prompt else [len(calls)]
        return {"issues": [issue("same", groups)], "clear": [], "limitations": ""}
    assert not bulk.inventory(chief, tmp_path, rows, {}, batch, lambda: None, lambda: bool(calls))
    assert bulk.inventory(chief, tmp_path, rows, {}, batch, lambda: None, lambda: False)
    assert len(calls) == 3
    assert batch["issues"][0]["inputs"] == [0,1]
