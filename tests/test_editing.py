import copy

from notedalu import editing
from notedalu.data import MODEL_COL, NOTEBOOKS


def setup():
    inventory = copy.deepcopy(NOTEBOOKS)
    return inventory, [r[MODEL_COL] for r in inventory]


def test_checkbox_toggles_analysis():
    inv, names = setup()
    excluded, errors, deleted = editing.apply_table_changes(inv, {}, set(), names, {"edited_rows": {1: {"Em análise": False}}})
    assert excluded == {names[1]} and not errors and not deleted
    excluded, *_ = editing.apply_table_changes(inv, {}, excluded, names, {"edited_rows": {1: {"Em análise": True}}})
    assert excluded == set()


def test_edits_write_fields_and_drop_dependent_overrides():
    inv, names = setup()
    overrides = {names[0]: {"cpu": 9.0, "ram": 7.0}}
    editing.apply_table_changes(inv, overrides, set(), names, {"edited_rows": {0: {
        "PassMark multi": 15000.0, "PassMark single": 3500.0, "Preço (R$)": "3.499,90", "Peso (kg)": None}}})
    assert inv[0]["CPU PassMark (multi)"] == 15000 and inv[0]["CPU PassMark (single)"] == 3500
    assert inv[0]["Preço atual (R$)"] == 3499.9 and inv[0]["Peso (kg)"] == "N/D"
    assert overrides == {names[0]: {"ram": 7.0}}  # a nota manual de CPU dependia do PassMark


def test_invalid_price_is_reported_and_not_written():
    inv, names = setup()
    before = inv[0]["Preço atual (R$)"]
    _, errors, _ = editing.apply_table_changes(inv, {}, set(), names, {"edited_rows": {0: {"Preço (R$)": "abc"}}})
    assert errors and inv[0]["Preço atual (R$)"] == before


def test_deleted_rows_are_only_marked():
    inv, names = setup()
    _, _, deleted = editing.apply_table_changes(inv, {}, set(), names, {"deleted_rows": [2, 5]})
    assert deleted == [names[2], names[5]] and len(inv) == len(NOTEBOOKS)
