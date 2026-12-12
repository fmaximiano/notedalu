"""Leitura de especificações (texto, números brasileiros, nomes) e persistência básica. Dados sintéticos."""
import json

import pytest

from notedalu import estado
from notedalu import model as m
from notedalu import scoring as sc
from notedalu import storage
from notedalu.data import GROUPS, MODEL_COL, MONEY_FIELDS, NOTEBOOKS, PRICE_COL, SPEC_COLUMNS


def item(**specs):
    base = {col: "N/D" for col in SPEC_COLUMNS}
    base.update({MODEL_COL: specs.pop("name", "Teste"), "Marca": "Marca"})
    base.update({k.replace("__", " "): v for k, v in specs.items()})
    return base


def rows():
    return [sc.normalize_item(r, SPEC_COLUMNS) for r in NOTEBOOKS]


@pytest.mark.parametrize("text, money, expected", [
    ("3.499,90", True, 3499.90), ("3499.90", True, 3499.90), ("R$ 3.499", True, 3499.0),
    ("3,499.90", True, 3499.90), ("1,69", False, 1.69), ("1.69", False, 1.69), ("abc", False, None), ("", True, None),
])
def test_parse_number(text, money, expected):
    assert sc.parse_number(text, money=money) == (pytest.approx(expected) if expected is not None else None)


def test_unknown_is_not_no():
    for value in ("Não informado", "Não confirmado", "N/D", "Não determinável (família…)", "", None):
        assert sc.is_unknown(value)
        assert sc.yes_no(value) is None
    assert sc.yes_no("Não") is False
    assert sc.yes_no("Sim, Gigabit") is True


def test_wifi_handles_non_breaking_hyphen_and_alternatives():
    assert m.score_wifi(item(**{"Wi‑Fi": "Wi‑Fi 6"}), {}, {}).mid == m.score_wifi(item(**{"Wi‑Fi": "Wi-Fi 6"}), {}, {}).mid
    alt = m.score_wifi(item(**{"Wi‑Fi": "Wi-Fi 5 ou Wi-Fi 6"}), {}, {})
    assert alt.lo < alt.hi


def test_dataset_integrity_and_single_money_field():
    names = [r[MODEL_COL] for r in NOTEBOOKS]
    assert len(names) == len(set(names))
    assert set(NOTEBOOKS[0]) <= set(SPEC_COLUMNS) == {c for cols in GROUPS.values() for c in cols}
    for c in m.CRITERIA:
        assert all(src in SPEC_COLUMNS for src in c.sources), c.key
    assert MONEY_FIELDS == {PRICE_COL}  # o preço anunciado é o único valor monetário do cadastro
    assert m.CRITERIA_BY_KEY["preco"].sources == (PRICE_COL,)


def test_short_names_are_unique():
    names = sc.short_names(rows())
    assert len(set(names.values())) == len(names)


def test_backup_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTEDALU_DATA_DIR", str(tmp_path))
    state = estado.default_state()
    assert storage.save(state) > 0
    loaded, mtime, error = storage.load()
    assert error is None and storage.is_current()
    assert loaded["inventory"][0][MODEL_COL] == state["inventory"][0][MODEL_COL] and mtime > 0


def test_list_backup_and_invalid_files():
    assert storage.parse_backup([{"Marca": "X"}])["inventory"][0]["Marca"] == "X"
    with pytest.raises(ValueError):
        storage.parse_backup({"foo": 1})
    with pytest.raises(ValueError):
        storage.parse_backup(json.loads("[]"))


def test_persistence_can_be_disabled(monkeypatch):
    monkeypatch.setenv("NOTEDALU_PERSIST", "0")
    assert storage.data_file() is None and storage.save({"inventory": []}) == 0.0
