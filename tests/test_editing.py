import copy

from notedalu import editing, estado
from notedalu.data import ID_COL


def setup():
    inventory = estado.default_state()["inventory"]
    return copy.deepcopy(inventory), [r[ID_COL] for r in inventory]


def ajuste(rid, crit, nota, perfil="Equilibrado"):
    return {"versao": "2.0", "perfil": perfil, "id": rid, "criterio": crit, "nota": nota}


def test_checkbox_toggles_analysis():
    inv, ids = setup()
    _, excluded, errors, deleted = editing.apply_table_changes(inv, [], [], set(), ids, {"edited_rows": {1: {"Em análise": False}}})
    assert excluded == {ids[1]} and not errors and not deleted
    _, excluded, *_ = editing.apply_table_changes(inv, [], [], excluded, ids, {"edited_rows": {1: {"Em análise": True}}})
    assert excluded == set()


def test_edits_write_fields_and_drop_dependent_overrides():
    inv, ids = setup()
    ajustes, historico = [ajuste(ids[0], "cpu", 9.0), ajuste(ids[0], "ram", 7.0)], []
    ajustes, *_ = editing.apply_table_changes(inv, ajustes, historico, set(), ids, {"edited_rows": {0: {
        "PassMark multi": 15000.0, "PassMark single": 3500.0, "Preço (R$)": "3.499,90", "Peso (kg)": None}}})
    assert inv[0]["CPU PassMark (multi)"] == 15000 and inv[0]["CPU PassMark (single)"] == 3500
    assert inv[0]["Preço atual (R$)"] == 3499.9 and inv[0]["Peso (kg)"] == "N/D"
    assert [a["criterio"] for a in ajustes] == ["ram"]  # a nota manual de CPU dependia do PassMark
    assert historico and historico[0]["criterio"] == "cpu" and "especificação alterada" in historico[0]["motivo"]


def test_invalid_price_is_reported_and_not_written():
    inv, ids = setup()
    before = inv[0]["Preço atual (R$)"]
    _, _, errors, _ = editing.apply_table_changes(inv, [], [], set(), ids, {"edited_rows": {0: {"Preço (R$)": "abc"}}})
    assert errors and inv[0]["Preço atual (R$)"] == before


def test_deleted_rows_are_only_marked():
    inv, ids = setup()
    n = len(inv)
    *_, deleted = editing.apply_table_changes(inv, [], [], set(), ids, {"deleted_rows": [2, 5]})
    assert deleted == [ids[2], ids[5]] and len(inv) == n


def test_set_override_replaces_and_reverts_with_history():
    historico = []
    ajustes = editing.set_override([], historico, "nb-1", "cpu", "Equilibrado", 8)
    ajustes = editing.set_override(ajustes, historico, "nb-1", "cpu", "Equilibrado", 6)
    assert [a["nota"] for a in ajustes] == [6] and historico[-1]["nota"] == 8
    ajustes = editing.set_override(ajustes, historico, "nb-1", "cpu", "Mobilidade", 9)
    assert len(ajustes) == 2  # perfis diferentes convivem
    ajustes = editing.set_override(ajustes, historico, "nb-1", "cpu", "Equilibrado", None)
    assert [a["perfil"] for a in ajustes] == ["Mobilidade"] and historico[-1]["motivo"] == "voltou à regra automática"


def test_edit_invalidates_only_affected_manual_notes():
    inv, ids = setup()
    ajustes = [ajuste(ids[0], "cpu", 9.0), ajuste(ids[0], "cpu", 4.0, "Mobilidade"), ajuste(ids[1], "cpu", 8.0),
               ajuste(ids[0], "webcam", 6.0)]
    historico = []
    ajustes, *_ = editing.apply_table_changes(inv, ajustes, historico, set(), ids,
                                              {"edited_rows": {0: {"PassMark multi": 15000.0}}})
    assert [(a["id"], a["criterio"]) for a in ajustes] == [(ids[1], "cpu"), (ids[0], "webcam")]
    assert {h["perfil"] for h in historico} == {"Equilibrado", "Mobilidade"}
