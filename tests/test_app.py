"""Testes de fumaça e de fluxo da interface (dados sintéticos ou a base embutida; nada é gravado fora de tmp_path)."""
import copy
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from notedalu import estado
from notedalu import model as m
from notedalu.data import PRICE_COL

APP = str(Path(__file__).resolve().parent.parent / "app.py")

PAGE_SLUGS = ["inicio", "comparativo", "pesos", "notas", "ranking", "resumo", "itens"]


@pytest.fixture(autouse=True)
def no_disk(monkeypatch):
    monkeypatch.setenv("NOTEDALU_PERSIST", "0")


def run_page(page: str) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=120)
    at.query_params["page"] = page
    return at.run()


def html_text(at) -> str:
    return " ".join(str(h.proto.body) for h in at.get("html"))


def all_text(at) -> str:
    parts = [html_text(at)]
    for kind in ("markdown", "caption", "info", "warning", "error", "success"):
        parts += [str(getattr(e, "value", "")) for e in at.get(kind)]
    parts += [w.label for kind in ("button", "slider", "select_slider", "selectbox", "number_input", "text_input", "checkbox")
              for w in at.get(kind)]
    return " ".join(parts)


def priced(at, prices):
    """Base sintética: os notebooks embutidos com preços fictícios (None = sem preço). Sem referência guardada."""
    inv = copy.deepcopy(at.session_state.inventory)
    for row, price in zip(inv, prices):
        row[PRICE_COL] = price if price is not None else "N/D"
    at.session_state.inventory = inv[:len(prices)]
    at.session_state.referencias = {}
    return at


@pytest.mark.parametrize("page", PAGE_SLUGS)
def test_pages_render(page):
    at = run_page(page)
    assert not at.exception, [e.value for e in at.exception]


@pytest.mark.parametrize("page", PAGE_SLUGS)
def test_pages_render_with_prices_and_one_unpriced(page):
    at = AppTest.from_file(APP, default_timeout=120).run()
    priced(at, [3000, 5000, None, 4200])
    at.query_params["page"] = page
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_opens_directly_in_comparison_experience():
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception
    assert "Qual notebook comprar?" in html_text(at)
    text = all_text(at)
    for word in ("Migração", "modelo anterior", "formato anterior", "Adotar"):
        assert word not in text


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
    req = at.session_state.requirements
    assert req["min_monitors"] == 2 and req["os"] == "Windows" and req["min_ram"] == 16 and req["min_ssd"] == 512
    assert not req["monitor_resolution"] and not req["monitor_hz"] and not req["abnt2"] and not req["max_price"]


def test_group_and_local_sliders_update_profile():
    at = run_page("pesos")
    at.slider(key="w_g_1").set_value(60).run()
    assert not at.exception and at.session_state.perfil["grupos"]["Desempenho"] == 60
    at.select_slider(key="w_l_gpu").set_value(10).run()
    assert not at.exception and at.session_state.perfil["locais"]["gpu"] == 10
    assert any("Alterações ainda não salvas" in c.value for c in at.caption)


def test_weights_page_has_single_price_question_and_no_money_inputs():
    at = run_page("pesos")
    assert not at.exception
    price_slider = at.slider(key="w_g_0")
    assert price_slider.label == "Quanto você valoriza a economia na compra do notebook?"
    assert not [w for w in at.main.number_input if "R$" in w.label]  # o teto opcional fica só na barra lateral
    assert not [w for w in at.main.text_input if "R$" in w.label]
    assert [w.label for w in at.sidebar.number_input if "R$" in w.label] == ["Preço máximo (R$)"]
    price_slider.set_value(0).run()
    ev = m.evaluate(at.session_state.inventory, at.session_state.perfil, at.session_state.requirements, at.session_state.referencias)
    assert ev.W["preco"] == 0 and (ev.total - ev.technical).abs().max() < 1e-9


def test_registration_asks_a_single_money_value():
    at = run_page("itens")
    assert not at.exception
    money_inputs = [w.label for w in at.text_input if "R$" in w.label]
    assert money_inputs == [PRICE_COL]
    for word in ("Frete", "Custos", "Descontos", "Custo total"):
        assert word not in all_text(at)


def test_price_reference_is_set_once_and_refreshed_only_on_request():
    at = AppTest.from_file(APP, default_timeout=120).run()
    priced(at, [3000, 5000])
    at.query_params["page"] = "notas"
    at.run()
    assert at.session_state.referencias == {m.PRICE_REF_KEY: 4000.0}
    inv = copy.deepcopy(at.session_state.inventory)
    extra = copy.deepcopy(inv[0])
    extra.update({"ID": "sint-2000", "Modelo / configuração": "Sintético 2000", PRICE_COL: 2000})
    at.session_state.inventory = inv + [extra]
    at.session_state.excluidos = [inv[1]["ID"]]  # filtro não muda a referência
    at.selectbox(key="req_min_ram").set_value(64).run()  # requisitos também não
    assert at.session_state.referencias[m.PRICE_REF_KEY] == 4000.0
    next(b for b in at.button if b.label == "Atualizar referência de preços").click().run()
    assert not at.exception
    assert at.session_state.referencias[m.PRICE_REF_KEY] == 3000.0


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


def flat_file(prices=(3000, 5000)):
    """Arquivo sintético no formato de pesos planos, com campos de custo que não existem mais."""
    inv = [{k: v for k, v in r.items() if k != "ID"} for r in estado.default_state()["inventory"][:len(prices)]]
    for r, p in zip(inv, prices):
        r.update({PRICE_COL: p, "Frete (R$)": 50, "Custos indispensáveis (R$)": 200})
    weights = dict(zip(estado._FLAT_KEYS, estado._FLAT_PRESETS["Equilibrado"]))
    weights["cpu"] = 10
    return {"app": "notedalu", "versao": 2, "inventory": inv, "weights": weights, "custom_presets": {},
            "requirements": {"min_ram": 8}, "overrides": {inv[0]["Modelo / configuração"]: {"cpu": 7, "preco": 9,
                                                                                            "tela_resolucao": 3}},
            "missing_score": 4}


def test_old_file_is_converted_silently_with_internal_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTEDALU_PERSIST", "1")
    monkeypatch.setenv("NOTEDALU_DATA_DIR", str(tmp_path))
    original = json.dumps(flat_file(), ensure_ascii=False)
    (tmp_path / "estado.json").write_text(original, encoding="utf-8")
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    assert "Qual notebook comprar?" in html_text(at)  # abre direto, sem confirmação
    saved = json.loads((tmp_path / "estado.json").read_text(encoding="utf-8"))
    assert saved["versao"] == estado.STATE_VERSION
    assert saved["referencias"] == {m.PRICE_REF_KEY: 4000.0}
    assert not any(k in saved for k in ("weights", "modelo_ativo", "legado", "migracao"))
    assert all("Frete (R$)" not in r for r in saved["inventory"])
    copies = list(tmp_path.glob("estado.v2-backup-*.json"))
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == original
    # Reabrir: idempotente, nada muda e nenhuma cópia nova.
    before = (tmp_path / "estado.json").read_text(encoding="utf-8")
    at2 = AppTest.from_file(APP, default_timeout=120).run()
    assert not at2.exception
    assert (tmp_path / "estado.json").read_text(encoding="utf-8") == before
    assert len(list(tmp_path.glob("estado.*backup*.json"))) == 1


def test_unreadable_file_is_not_overwritten(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTEDALU_PERSIST", "1")
    monkeypatch.setenv("NOTEDALU_DATA_DIR", str(tmp_path))
    (tmp_path / "estado.json").write_text("{corrompido", encoding="utf-8")
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception
    at.selectbox(key="req_min_ram").set_value(16).run()
    assert (tmp_path / "estado.json").read_text(encoding="utf-8") == "{corrompido"


@pytest.mark.parametrize("scenario", ["nenhum_selecionado", "cadastro_vazio", "ninguem_atende", "sem_precos_com_peso"])
@pytest.mark.parametrize("page", ["inicio", "comparativo", "pesos", "notas", "ranking", "resumo"])
def test_edge_cases_render(scenario, page):
    at = AppTest.from_file(APP, default_timeout=120).run()
    ids = [r["ID"] for r in at.session_state.inventory]
    if scenario == "nenhum_selecionado":
        at.session_state.excluidos = ids
    elif scenario == "cadastro_vazio":
        at.session_state.inventory = []
    elif scenario == "ninguem_atende":
        at.session_state.requirements = dict(at.session_state.requirements, min_ram=64, max_price=100.0)
    at.query_params["page"] = page
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_no_prices_keeps_technical_comparison_and_explains():
    at = run_page("ranking")  # a base embutida não tem preços
    assert not at.exception
    assert "Ordem de compra indisponível" in html_text(at)
    assert at.session_state.referencias == {}


def test_preferences_without_changes_show_no_preview():
    at = run_page("pesos")
    assert not any(b.label == "Aplicar" for b in at.button)


def test_unknown_everywhere_offers_zero_weight():
    at = run_page("pesos")
    keys = m.unknown_across_base(at.session_state.inventory, at.session_state.perfil, at.session_state.requirements)
    assert keys, "a base embutida tem critérios sem dado em nenhum notebook"
    key = keys[0]
    at.button(key=f"w_zero_{key}").click().run()
    assert not at.exception
    assert at.session_state.perfil["locais"][key] == 0
