"""Testes de fumaça e de fluxo da interface (dados sintéticos ou a base embutida; nada é gravado em disco)."""
import copy
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from notedalu import migration
from notedalu import model as m

APP = str(Path(__file__).resolve().parent.parent / "app.py")

LEGACY_PAGES = ["inicio", "comparativo", "pesos", "notas", "ranking", "resumo", "itens"]


@pytest.fixture(autouse=True)
def no_disk(monkeypatch):
    monkeypatch.setenv("NOTEDALU_PERSIST", "0")


def run_page(page: str) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=120)
    at.query_params["page"] = page
    return at.run()


def html_text(at) -> str:
    return " ".join(str(h.proto.body) for h in at.get("html"))


@pytest.mark.parametrize("page", LEGACY_PAGES)
def test_pages_render(page):
    at = run_page(page)
    assert not at.exception, [e.value for e in at.exception]


def test_requirement_updates_states():
    at = run_page("ranking")
    at.selectbox(key="req_min_ram").set_value(16).run()
    assert not at.exception
    assert at.session_state.requirements["min_ram"] == 16
    status = [str(h.proto.body) for h in at.get("html") if "nd-req-status on" in str(h.proto.body)]
    assert status and "RAM de 16 GB ou mais" in status[0]


def test_profile_change_never_writes_requirements():
    at = run_page("pesos")
    before = copy.deepcopy(at.session_state.requirements)
    at.selectbox(key="side_profile").set_value(m.OFFICE).run()
    assert not at.exception
    assert at.session_state.perfil["nome"] == m.OFFICE
    assert at.session_state.requirements == before  # sugestões aparecem, mas não são aplicadas
    assert at.selectbox(key="w_profile").value == m.OFFICE  # barra lateral e página Pesos sincronizadas
    next(b for b in at.button if b.label == "Aplicar sugestões aos requisitos").click().run()
    assert at.session_state.requirements["min_monitors"] == 2 and at.session_state.requirements["os"] == "Windows"


def test_group_and_local_sliders_update_profile():
    at = run_page("pesos")
    at.slider(key="w_g_1").set_value(60).run()
    assert not at.exception and at.session_state.perfil["grupos"]["Desempenho"] == 60
    at.select_slider(key="w_l_gpu").set_value(10).run()
    assert not at.exception and at.session_state.perfil["locais"]["gpu"] == 10
    assert any("Alterações ainda não salvas" in c.value for c in at.caption)


def test_price_refs_apply_after_preview():
    at = run_page("pesos")
    epoch = at.session_state.pref_epoch
    at.number_input(key=f"pf_preco_A_{epoch}").set_value(3000.0).run()
    at.number_input(key=f"pf_preco_B_{epoch}").set_value(4500.0).run()
    assert not at.exception
    assert not at.session_state.referencias.get("preco_A")  # prévia: nada aplicado ainda
    next(b for b in at.button if b.label == "Aplicar").click().run()
    assert not at.exception
    assert at.session_state.referencias["preco_A"] == 3000.0 and at.session_state.referencias["preco_B"] == 4500.0


def test_remove_item_and_reset_data_do_not_crash():
    at = run_page("itens")
    victim = at.session_state.inventory[0]["ID"]
    at.session_state["pending_removal"] = [victim]
    at.run()
    next(b for b in at.button if b.label == "Remover").click().run()
    assert not at.exception
    assert victim not in [r["ID"] for r in at.session_state.inventory]
    at.checkbox(key="confirm_reset").check().run()
    next(b for b in at.button if b.label == "Restaurar dados originais").click().run()
    assert not at.exception
    assert victim in [r["ID"] for r in at.session_state.inventory]


def test_v2_state_shows_migration_gate_and_adoption(tmp_path, monkeypatch):
    """Estado salvo no formato anterior: o ranking v1 vale até a adoção expressa; há cópia do arquivo antigo."""
    monkeypatch.setenv("NOTEDALU_PERSIST", "1")
    monkeypatch.setenv("NOTEDALU_DATA_DIR", str(tmp_path))
    old = migration.to_v2(migration.default_state())
    old["weights"] = dict(old["weights"], cpu=9)
    (tmp_path / "estado.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state.modelo_ativo == "v1"
    assert "Novo modelo de decisão" in html_text(at)
    next(b for b in at.button if b.label == "Adotar o modelo v2").click().run()
    assert not at.exception
    assert at.session_state.modelo_ativo == "v2"
    saved = json.loads((tmp_path / "estado.json").read_text(encoding="utf-8"))
    assert saved["versao"] == 3 and saved["modelo_ativo"] == "v2"
    assert list(tmp_path.glob("estado.v2-backup-*.json"))


def test_unreadable_file_is_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTEDALU_PERSIST", "1")
    monkeypatch.setenv("NOTEDALU_DATA_DIR", str(tmp_path))
    (tmp_path / "estado.json").write_text("{corrompido", encoding="utf-8")
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception
    at.selectbox(key="req_min_ram").set_value(16).run()
    assert (tmp_path / "estado.json").read_text(encoding="utf-8") == "{corrompido"


@pytest.mark.parametrize("scenario", ["nenhum_selecionado", "cadastro_vazio", "ninguem_atende"])
@pytest.mark.parametrize("page", ["inicio", "comparativo", "pesos", "notas", "ranking", "resumo"])
def test_edge_cases_render(scenario, page):
    at = AppTest.from_file(APP, default_timeout=120).run()
    ids = [r["ID"] for r in at.session_state.inventory]
    if scenario == "nenhum_selecionado":
        at.session_state.excluidos = ids
    elif scenario == "cadastro_vazio":
        at.session_state.inventory = []
    else:
        at.session_state.requirements = dict(at.session_state.requirements, min_ram=64, max_price=100.0)
    at.query_params["page"] = page
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_preferences_without_changes_show_no_preview():
    at = run_page("pesos")
    assert not any(b.label == "Aplicar" for b in at.button)
