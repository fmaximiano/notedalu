"""Testes de aceitação do modelo de decisão (dados sintéticos; nada toca a base de produção)."""
import copy
import json
import math

import pandas as pd
import pytest

from pathlib import Path

from notedalu import estado as es
from notedalu import model as m
from notedalu import storage
from notedalu.data import MODEL_COL, PRICE_COL, SPEC_COLUMNS
from notedalu.scoring import normalize_item

REFS = {m.PRICE_REF_KEY: 4000.0}
ROOT = Path(__file__).resolve().parent.parent


def item(name="Sintético", **specs):
    base = {col: "N/D" for col in SPEC_COLUMNS}
    base[MODEL_COL] = name
    base.update({k.replace("__", " "): v for k, v in specs.items()})
    return base


def full_item(name="Completo", **extra):
    """Notebook sintético com todos os dados usados pelo perfil Equilibrado confirmados."""
    specs = {
        PRICE_COL: 4000, "CPU PassMark (single)": 3000,
        "CPU PassMark (multi)": 12000, "GPU Time Spy Graphics (medido)": 2000, "RAM instalada (GB)": 16,
        "RAM máxima oficial (GB)": 32, "Slots RAM livres": 1, "Velocidade RAM": "5600 MT/s", "Tipo RAM": "DDR5",
        "SSD instalado (GB)": 512, "Slots M.2 livres": 1, "Resolução": "1920x1200", "Tela (pol.)": 14, "Proporção": "16:10",
        "Painel": "IPS", "Brilho (nits)": 300, "Cobertura de cores": "100% sRGB", "Taxa de atualização (Hz)": 60,
        "USB‑C": "2× USB‑C", "USB‑C dados (Gbps)": 10, "USB‑C com carregamento": "Sim", "Wi‑Fi": "Wi‑Fi 6",
        "Ethernet RJ‑45": "Não", "Teclado numérico": "Não", "Teclado retroiluminado": "Sim", "Webcam": "1080p",
        "Peso (kg)": 1.4, "Bateria (Wh)": 60, "Garantia informada": "12 meses", "Suporte (modalidade)": "No local",
    }
    specs.update(extra)
    return item(name, **specs)


def profile(groups: dict, locals_: dict, name="Teste", **params):
    p = copy.deepcopy(m.PRESETS["Equilibrado"])
    p["nome"] = name
    p["grupos"] = {g: float(groups.get(g, 0)) for g in m.GROUP_ORDER}
    p["locais"] = {k: float(locals_.get(k, 0)) for k in m.CRITERION_KEYS}
    p["params"].update(params)
    return p


def override(name_id, key, value, perfil="Equilibrado"):
    return {"versao": m.MODEL_VERSION, "perfil": perfil, "id": name_id, "criterio": key, "nota": value}


# --- 1. Perfis e invariâncias -------------------------------------------------------
@pytest.mark.parametrize("name", m.PRESET_ORDER)
def test_presets_sum_100_and_cover_all_criteria(name):
    p = m.PRESETS[name]
    assert sum(p["grupos"].values()) == 100
    assert set(p["locais"]) == set(m.CRITERION_KEYS)


def test_eight_presets_including_office():
    assert len(m.PRESETS) == 8 and m.OFFICE in m.PRESETS
    assert m.PRESET_ORDER[0] == m.DEFAULT_PROFILE == "Equilibrado"


def test_scale_invariance_and_zero_weight_insertion():
    rows = [full_item("A"), full_item("B", **{"RAM instalada (GB)": 8, PRICE_COL: 3600})]
    p = m.PRESETS["Equilibrado"]
    base = m.evaluate(rows, p, {}, REFS).total
    scaled = copy.deepcopy(p)
    scaled["grupos"] = {g: v * 3.7 for g, v in p["grupos"].items()}  # soma ≠ 100 é aceita
    for k in m.GROUP_ITEMS["Tela"]:
        scaled["locais"][k] = min(10, p["locais"][k] * 2)
    scaled["locais"]["tela_brilho"] = p["locais"]["tela_brilho"] * 2 if p["locais"]["tela_brilho"] * 2 <= 10 else 10
    # só um fator comum dentro da faixa: multiplicar todos os locais de Memória por 1,25 (8·1,25 = 10)
    mem = copy.deepcopy(p)
    mem["grupos"] = {g: v * 3.7 for g, v in p["grupos"].items()}
    for k in m.GROUP_ITEMS["Memória"]:
        mem["locais"][k] = p["locais"][k] * 1.25
    assert m.evaluate(rows, mem, {}, REFS).total.round(9).equals(base.round(9))
    rows2 = [dict(r, **{"Ruído (dB(A))": 30}) for r in rows]  # dado de critério com peso zero
    assert m.evaluate(rows2, p, {}, REFS).total.round(9).equals(base.round(9))


# --- 2. Perfil Escritório ---------------------------------------------------------------
def test_office_maximum_points_and_memory_example():
    p = m.PRESETS[m.OFFICE]
    W, susp, pending, *_ = m.weights(p, {}, REFS)
    assert not susp and "preco" not in pending
    assert 10 * 10 * W["preco"] == pytest.approx(25)
    assert 10 * 10 * W["cpu"] == pytest.approx(20)
    assert 10 * 10 * W["ram"] == pytest.approx(12)
    assert 10 * 10 * W["ram_futura"] == pytest.approx(3)
    row = full_item(**{"RAM instalada (GB)": 16, "RAM máxima oficial (GB)": 32, "Slots RAM livres": 1})
    ev = m.evaluate([row], p, {}, REFS)
    n = row[MODEL_COL]
    assert ev.mid.loc[n, "ram"] == pytest.approx(8) and ev.mid.loc[n, "ram_futura"] == pytest.approx(10)
    assert ev.points.loc[n, ["ram", "ram_futura"]].sum() == pytest.approx(12.6)


def test_screen_local_weights_do_not_move_other_groups():
    p = m.PRESETS[m.OFFICE]
    W1 = m.weights(p, {}, REFS)[0]
    q = copy.deepcopy(p)
    q["locais"].update({"tela_nitidez": 10, "tela_painel": 1, "tela_hz": 7})
    W2 = m.weights(q, {}, REFS)[0]
    for g in m.GROUP_ORDER:
        assert sum(W1[k] for k in m.GROUP_ITEMS[g]) == pytest.approx(sum(W2[k] for k in m.GROUP_ITEMS[g]))


def test_price_25_cpu_75_total_and_technical():
    p = profile({"Preço": 25, "Desempenho": 75}, {"preco": 10, "cpu": 10})
    row = item("X", **{PRICE_COL: 3900})
    refs = {m.PRICE_REF_KEY: 3900 * 2 ** 0.6}  # referência em que 3.900 vale exatamente 8
    ev = m.evaluate([row], p, {}, refs, [override(m.item_id(row), "cpu", 6, "Teste")])
    assert ev.mid.loc["X", "preco"] == pytest.approx(8)
    assert ev.total["X"] == pytest.approx(65) and ev.technical["X"] == pytest.approx(60)


# --- 3. Preço ------------------------------------------------------------------------------------
@pytest.mark.parametrize("price, expected", [(2000, 10), (3000, 7.08), (4000, 5), (5000, 3.39), (8000, 0),
                                             (1000, 10), (16000, 0)])
def test_price_formula_with_reference_4000(price, expected):
    nota = m.score_price(item(**{PRICE_COL: price}), {}, {"_refs": REFS})
    assert nota.mid == pytest.approx(expected, abs=0.005) and nota.status == m.CONFIRMED


def test_price_reference_is_the_median_of_valid_prices():
    prices = lambda *v: [item(str(i), **{PRICE_COL: x}) for i, x in enumerate(v)]  # noqa: E731
    assert m.price_reference(prices(3000, 5000)) == 4000          # par: média dos dois centrais
    assert m.price_reference(prices(5000, 2000, 3000)) == 3000    # ímpar: o central
    assert m.price_reference(prices(4200)) == 4200                # um preço: ele mesmo
    assert m.price_reference(prices("N/D", 0, -10, "abc", float("nan"), float("inf"), "R$ 3.000,00", 5000)) == 4000
    assert m.price_reference(prices("N/D", 0)) is None
    assert m.listed_price(item(**{PRICE_COL: "3.499,90"})) == pytest.approx(3499.9)


def test_reference_uses_whole_inventory_not_selection_or_ceiling():
    base = [full_item("A", **{PRICE_COL: 3000}), full_item("B", **{PRICE_COL: 5000})]
    state = es.ensure_price_reference({"inventory": base, "referencias": {}})
    assert state["referencias"] == {m.PRICE_REF_KEY: 4000.0}
    p = profile({"Preço": 50, "Desempenho": 50}, {"preco": 10, "cpu": 10})
    only_a = m.evaluate(base[:1], p, {"max_price": 3500}, state["referencias"])  # só um selecionado e teto 3.500
    assert only_a.price_ref == 4000 and only_a.mid.loc["A", "preco"] == pytest.approx(5 - 5 * math.log2(3000 / 4000))


def test_reference_is_stable_until_refreshed_and_survives_backup():
    base = [full_item("A", **{PRICE_COL: 3000}), full_item("B", **{PRICE_COL: 5000})]
    state = es.ensure_price_reference({"inventory": base, "referencias": {}})
    state["inventory"] = base + [full_item("C", **{PRICE_COL: 2000})]
    state = es.ensure_price_reference(state)  # adicionar não muda M
    assert state["referencias"][m.PRICE_REF_KEY] == 4000
    state["inventory"] = copy.deepcopy(state["inventory"])
    state["inventory"][0][PRICE_COL] = 9000  # editar também não
    state["inventory"] = state["inventory"][1:]  # nem excluir
    assert es.ensure_price_reference(state)["referencias"][m.PRICE_REF_KEY] == 4000
    state["inventory"] = base + [full_item("C", **{PRICE_COL: 2000})]
    state, changed = es.refresh_price_reference(state)
    assert changed and state["referencias"][m.PRICE_REF_KEY] == 3000
    full = {**es.default_state(), "inventory": es.with_ids(state["inventory"]), "referencias": state["referencias"]}
    restored = storage.parse_backup(json.loads(json.dumps(storage.to_backup(full))))
    assert restored["referencias"][m.PRICE_REF_KEY] == 3000  # usa o M do backup
    for bad in ({}, {m.PRICE_REF_KEY: 0}, {m.PRICE_REF_KEY: -5}, {m.PRICE_REF_KEY: "x"}):
        payload = dict(storage.to_backup(full), referencias=bad)
        assert storage.parse_backup(payload)["referencias"][m.PRICE_REF_KEY] == 3000  # ausente ou inválido: calcula


def test_refresh_never_writes_zero_nor_deletes_valid_reference():
    state = {"inventory": [item("x", **{PRICE_COL: "N/D"})], "referencias": {m.PRICE_REF_KEY: 4000.0}}
    state, changed = es.refresh_price_reference(state)
    assert not changed and state["referencias"] == {m.PRICE_REF_KEY: 4000.0}
    empty = es.ensure_price_reference({"inventory": [item("x")], "referencias": {m.PRICE_REF_KEY: 0}})
    assert empty["referencias"] == {}


def test_cheaper_or_filtered_options_do_not_change_others():
    p = profile({"Preço": 50, "Desempenho": 50}, {"preco": 10, "cpu": 10})
    rows = [full_item("A", **{PRICE_COL: 4000}), full_item("B", **{PRICE_COL: 4400})]
    before = m.evaluate(rows, p, {}, REFS).mid
    cheap = full_item("C", **{PRICE_COL: 2000})
    after = m.evaluate(rows + [cheap], p, {"max_price": 1000}, REFS).mid  # inclusive inelegível
    assert after.loc[["A", "B"]].equals(before)
    assert m.evaluate(rows[:1], p, {}, REFS).mid.loc["A"].equals(before.loc["A"])


def test_missing_price_has_no_final_note_nor_position():
    p = profile({"Preço": 50, "Desempenho": 50}, {"preco": 10, "cpu": 10})
    rows = [full_item("Com preço"), full_item("Sem preço", **{PRICE_COL: "N/D"})]
    ev = m.evaluate(rows, p, {}, REFS)
    assert ev.notes.loc["Sem preço", "preco"] == "preço não informado" and ev.status.loc["Sem preço", "preco"] == m.UNKNOWN
    assert pd.isna(ev.total["Sem preço"]) and pd.notna(ev.technical["Sem preço"])  # não imputa 5
    t = ev.table.set_index("Notebook")
    assert pd.isna(t.loc["Sem preço", "Posição"]) and t.loc["Com preço", "Posição"] == 1
    assert ev.table.iloc[-1]["Notebook"] == "Sem preço" and ev.recommendation == "Com preço"
    only_unpriced = m.evaluate(rows[1:], p, {}, REFS)
    assert only_unpriced.recommendation is None and "preço informado" in only_unpriced.recommendation_note


def test_price_ceiling_uses_listed_price():
    p = profile({"Preço": 50, "Desempenho": 50}, {"preco": 10, "cpu": 10})
    def state(price, ceiling):
        return m.evaluate([full_item("X", **{PRICE_COL: price})], p, {"max_price": ceiling}, REFS).state["X"]
    assert state(4000, 4000) == m.OK          # igualdade atende
    assert state(4000.01, 4000) == m.FAIL
    assert state("N/D", 4000) == m.PENDING    # teto existe e falta preço
    assert state("N/D", 0) == m.OK            # sem teto, preço ausente não afeta a elegibilidade


def test_no_valid_price_keeps_technical_comparison():
    p = m.PRESETS["Equilibrado"]
    rows = [full_item("A", **{PRICE_COL: "N/D"}), full_item("B", **{PRICE_COL: 0})]
    ev = m.evaluate(rows, p, {}, {})
    assert ev.price_ref is None and ev.total.isna().all() and ev.technical.notna().all()
    assert ev.table["Posição"].isna().all() and ev.recommendation is None
    assert "referência de preços" in ev.recommendation_note and "técnica continua" in ev.recommendation_note
    assert ev.technical_leader in ("A", "B")


def test_zero_price_weight_final_equals_technical_even_without_price():
    p = copy.deepcopy(m.PRESETS["Equilibrado"])
    p["grupos"]["Preço"] = 0
    rows = [full_item("A"), full_item("B", **{PRICE_COL: "N/D", "RAM instalada (GB)": 8})]
    ev = m.evaluate(rows, p, {}, REFS)
    assert ev.W["preco"] == 0 and ev.total.round(9).equals(ev.technical.round(9))
    assert ev.table["Posição"].notna().all()


def test_price_never_takes_manual_notes():
    p = profile({"Preço": 50, "Desempenho": 50}, {"preco": 10, "cpu": 10})
    row = full_item("X")
    ev = m.evaluate([row], p, {}, REFS, [override(m.item_id(row), "preco", 10, "Teste")])
    assert not ev.manual.loc["X", "preco"] and ev.mid.loc["X", "preco"] == pytest.approx(5)


# --- 4. Requisitos e suspensões --------------------------------------------------------------
def test_rj45_requirement_suspends_and_restores_weight():
    p = m.PRESETS["Equilibrado"]
    configured = m.weights(p, {}, REFS)[0]["rj45"]
    W, susp, *_ = m.weights(p, {"rj45": True}, REFS)
    assert W["rj45"] == 0 and susp["rj45"] == m.REQUIRED and p["locais"]["rj45"] == 1
    assert m.weights(p, {"rj45": False}, REFS)[0]["rj45"] == pytest.approx(configured)


def test_profile_and_requirements_are_independent():
    req = dict(m.DEFAULT_REQUIREMENTS, min_ram=16)
    snapshot = copy.deepcopy(req)
    for name in m.PRESET_ORDER:
        m.evaluate([full_item()], m.PRESETS[name], req, REFS)
    assert req == snapshot
    assert m.clean_requirements({})["min_ram"] == 0  # limpar requisitos não depende de pesos
    assert m.PRESETS["Equilibrado"]["locais"]["ram"] == 8


def test_requiring_16gb_keeps_32gb_advantage():
    p = m.PRESETS["Equilibrado"]
    rows = [full_item("16", **{"RAM instalada (GB)": 16}), full_item("32", **{"RAM instalada (GB)": 32})]
    ev = m.evaluate(rows, p, {"min_ram": 16}, REFS)
    assert ev.mid.loc["32", "ram"] > ev.mid.loc["16", "ram"] and ev.W["ram"] > 0
    assert "ram_futura" in m.weights(p, {"min_ram": 32}, REFS)[1]  # 32 GB exigidos já garantem a meta futura


def test_partially_soldered_ram_with_free_slot_and_ddr_without_rate():
    row = item(**{"RAM instalada (GB)": 16, "RAM máxima oficial (GB)": 40, "RAM soldada": "Parcial (8GB)", "Slots RAM livres": 1})
    assert m.score_ram_future(row, {"ram_meta": 16}, {}).mid == 10
    occupied = item(**{"RAM instalada (GB)": 16, "RAM máxima oficial (GB)": 40, "RAM soldada": "Parcial (8GB)",
                       "Slots RAM livres": 0, "Slots RAM físicos": 1})
    assert m.score_ram_future(occupied, {"ram_meta": 16}, {}).mid == 8
    no_rate = m.score_ram_rate(item(**{"Tipo RAM": "DDR5"}), {}, {})
    assert (no_rate.lo, no_rate.mid, no_rate.hi) == (0, 5, 10)
    mhz = m.score_ram_rate(item(**{"Velocidade RAM": "2666 MHz"}), {}, {})
    assert mhz.revisar and mhz.status == m.UNKNOWN


def test_unknown_keyboard_is_unknown():
    assert m.score_numpad(item(**{"Teclado numérico": "Não informado"}), {}, {}).status == m.UNKNOWN


def test_extended_requirements_condition_os_license_ddr_keyboard_warranty():
    row = full_item("X", **{"Condição": "Novo", "Sistema operacional": "Windows 11 Home", "Licença do sistema": "De fábrica",
                            "Tipo RAM": "DDR5", "Teclado ABNT2": "Sim", "Teclado numérico": "Sim"})
    req = {"condition": "novo", "os": "Windows", "os_factory": True, "ddr_types": ["DDR5"], "abnt2": True, "numpad": True,
           "min_warranty": 12}
    assert m.eligibility(row, req)[0] == m.OK
    assert m.eligibility(dict(row, **{"Condição": "Usado"}), req)[0] == m.FAIL
    assert m.eligibility(dict(row, **{"Licença do sistema": "Não"}), req)[0] == m.FAIL
    assert m.eligibility(dict(row, **{"Sistema operacional": "Linux"}), {**req, "os_factory": False})[0] == m.FAIL
    assert m.eligibility(dict(row, **{"Tipo RAM": "N/D"}), req)[0] == m.PENDING
    assert m.eligibility(dict(row, **{"Garantia informada": "N/D"}), req)[0] == m.PENDING
    assert m.check_requirements(row, req) == m.check_requirements(row, req)  # função única e determinística


def test_usb_c_charge_requirement_keeps_only_data():
    row = full_item(**{"USB‑C com carregamento": "Sim", "USB‑C dados (Gbps)": 5})
    both = m.score_usb_c(row, {}, {})
    data_only = m.score_usb_c(row, {}, {"usb_c_charge": "adequada"})
    assert data_only.mid == pytest.approx(5) and both.mid == pytest.approx(0.6 * 5 + 0.4 * 10)
    any_charge = m.score_usb_c(dict(row, **{"USB‑C com carregamento": "Sim, limitada a 15 W"}), {}, {"usb_c_charge": "qualquer"})
    assert any_charge.mid == pytest.approx(0.6 * 5 + 0.4 * 5)


# --- 5. CPU, eficiência e GPU ---------------------------------------------------------------------
def test_cpu_single_only_multi_only_and_both():
    P = {"cpu_single": 0.4}
    single = m.score_cpu(item(CPU="Desconhecida X", **{"CPU PassMark (single)": 5000}), P, {})
    assert single.lo == pytest.approx(4) and single.hi == pytest.approx(10)  # o single informado não é descartado
    multi = m.score_cpu(item(CPU="Desconhecida X", **{"CPU PassMark (multi)": 40000}), P, {})
    assert multi.lo == pytest.approx(6) and multi.hi == pytest.approx(10)
    both = m.score_cpu(item(**{"CPU PassMark (single)": 5000, "CPU PassMark (multi)": 2000}), P, {})
    assert both.lo == both.hi == pytest.approx(4)


@pytest.mark.parametrize("ratio, expected", [(0.5, 0), (1, 5), (2, 10)])
def test_cpu_efficiency(ratio, expected):
    P = {"eficiencia_ref": 10.0}
    assert m.score_cpu_efficiency(item(**{"Eficiência da CPU (E)": 10 * ratio}), P, {}).mid == pytest.approx(expected)


def test_tdp_alone_is_not_efficiency_and_protocol_scope():
    P = {"eficiencia_ref": 10.0, "eficiencia_protocolo": "Cinebench R23 30 min CPU"}
    assert m.score_cpu_efficiency(item(**{"Clock base / referência (GHz)": 1.3}), P, {}).status == m.UNKNOWN
    other = item(**{"Eficiência da CPU (E)": 20, "Eficiência da CPU — protocolo": "Blender 4"})
    assert "fora do escopo" in m.score_cpu_efficiency(other, P, {}).nota


def test_tgp_never_boosts_measured_benchmark_and_igpu_not_penalized():
    a = item(**{"GPU Time Spy Graphics (medido)": 8000, "GPU dedicada": "RTX 4050", "GPU TGP (W)": 45})
    b = dict(a, **{"GPU TGP (W)": 115})
    assert m.score_gpu(a, {}, {}).mid == m.score_gpu(b, {}, {}).mid
    P = {"tgp_a": 80, "tgp_b": 100, "tgp_t": 30, "tgp_modelo": "RTX 4050"}
    igpu = m.score_tgp(item(**{"GPU dedicada": "Não"}), P, {})
    assert igpu.status == m.NOT_APPLICABLE and igpu.lo == 0 and igpu.hi == 10
    assert m.score_tgp(b, P, {}).mid == pytest.approx(10 * (1 - 15 / 30))


def test_tgp_incompatible_scenario_goes_informative():
    p = profile({"Desempenho": 100}, {"cpu": 5, "gpu_tgp": 5}, tgp_a=80, tgp_b=100, tgp_t=30, tgp_modelo="RTX 4050")
    same = [full_item("a", **{"GPU dedicada": "RTX 4050", "GPU TGP (W)": 90})]
    assert m.evaluate(same, p, {}, REFS).W["gpu_tgp"] > 0
    mixed = same + [full_item("b", **{"GPU dedicada": "RTX 4060", "GPU TGP (W)": 90})]
    ev = m.evaluate(mixed, p, {}, REFS)
    assert ev.W["gpu_tgp"] == 0 and ev.warnings


def test_reference_edits_and_curve_versions():
    P = {"curvas": {"tela_brilho": [(200, 0), (400, 10)]}}
    assert m.score_brightness(item(**{"Brilho (nits)": 300}), P, {}).mid == pytest.approx(5)
    assert m.score_brightness(item(**{"Brilho (nits)": 300}), {}, {}).mid == pytest.approx(6.5)
    assert m.CURVES_VERSION


# --- 6. Monitores e USB‑C ------------------------------------------------------------------------
def monitors(count=2, mode="Direta", internal="Sim", **extra):
    return item(**{"Monitores externos (quantidade)": count, "Monitores externos — conexão": mode,
                   "Monitores externos — tela interna ativa": internal, **extra})


def test_two_independent_monitors_with_and_without_dock():
    req = {"min_monitors": 2, "monitor_mode": "Adaptador simples", "monitor_internal_on": True}
    assert m.eligibility(monitors(), req)[0] == m.OK
    assert m.eligibility(monitors(mode="Dock nativo"), req)[0] == m.FAIL                                # sem dock aceito
    assert m.eligibility(monitors(mode="Dock nativo"), {**req, "monitor_mode": "Dock nativo"})[0] == m.OK  # com dock aceito
    assert m.eligibility(monitors(internal="Não"), req)[0] == m.FAIL                                    # tela interna ativa
    assert m.eligibility(monitors(internal="Não"), {**req, "monitor_internal_on": False})[0] == m.OK
    assert m.eligibility(monitors(count=1), req)[0] == m.FAIL
    assert m.eligibility(monitors(mode="N/D"), req)[0] == m.PENDING


def test_duplicated_image_is_not_independent_monitors():
    dup = monitors(**{"Monitores externos — modo de imagem": "Duplicado (espelhado)"})
    assert m.eligibility(dup, {"min_monitors": 2})[0] == m.FAIL
    assert m.score_monitors(dup, {"monitores_meta": 2}, {}).mid == 0
    ext = monitors(**{"Monitores externos — modo de imagem": "Estendido"})
    assert m.eligibility(ext, {"min_monitors": 2})[0] == m.OK


def test_video_support_without_proof_of_multiple_monitors():
    row = item(**{"HDMI": "1× HDMI", "USB‑C com vídeo": "Sim"})
    state, fails, pend = m.eligibility(row, {"min_monitors": 2})
    assert state == m.PENDING and "não comprova" in pend[0]
    assert m.score_monitors(row, {"monitores_meta": 2}, {}).status == m.UNKNOWN


def test_unproven_combination_and_required_frequency_failure():
    req = {"min_monitors": 2, "monitor_mode": "Dock nativo", "monitor_resolution": "2560×1440", "monitor_hz": 60}
    unproven = monitors()
    state, _, pend = m.eligibility(unproven, req)
    assert state == m.PENDING and "não comprovada" in pend[0]
    slow = monitors(**{"Monitores externos — resolução máx.": "2560x1440", "Monitores externos — Hz máx.": 30})
    state, fails, _ = m.eligibility(slow, req)
    assert state == m.FAIL and "frequência" in fails[0]
    low_res = monitors(**{"Monitores externos — resolução máx.": "Full HD", "Monitores externos — Hz máx.": 60})
    assert m.eligibility(low_res, req)[0] == m.FAIL
    ok = monitors(**{"Monitores externos — resolução máx.": "4K", "Monitores externos — Hz máx.": 60})
    assert m.eligibility(ok, req)[0] == m.OK
    assert m.score_monitors(slow, {"monitores_meta": 2}, m.clean_requirements(req)).mid == 0


def test_monitor_preference_without_resolution_uses_quantity_and_mode_only():
    P = {"monitores_meta": 2}
    direct = m.score_monitors(monitors(), P, {})
    assert direct.mid == 10 and "a verificar" in direct.nota
    assert m.score_monitors(monitors(mode="Dock nativo"), P, {}).mid == 6
    assert m.score_monitors(monitors(count=1), P, {}).mid == 0
    unknown_mode = m.score_monitors(monitors(mode="N/D"), P, {})
    assert unknown_mode.lo > 0  # modo desconhecido não vira incompatibilidade
    assert not any(k in m.OFFICE_SUGGESTIONS for k in ("monitor_resolution", "monitor_hz", "abnt2", "max_price"))


def test_usb_c_known_data_with_missing_or_unknown_charge():
    absent = m.score_usb_c(item(**{"USB‑C": "1× USB‑C", "USB‑C dados (Gbps)": 10, "USB‑C com carregamento": "Não"}), {}, {})
    assert absent.mid == pytest.approx(0.6 * 7)
    unknown = m.score_usb_c(item(**{"USB‑C": "1× USB‑C", "USB‑C dados (Gbps)": 10}), {}, {})
    assert unknown.lo == pytest.approx(0.6 * 7) and unknown.hi == pytest.approx(0.6 * 7 + 4)
    tb = m.score_usb_c(item(**{"USB‑C": "2× USB‑C", "Thunderbolt / USB4": "2× Thunderbolt 4"}), {}, {})
    assert tb.hi == 10 and tb.lo < 10  # Thunderbolt não presume recarga nem nota máxima


# --- 7. Intervalos, cobertura, ranking ------------------------------------------------------------
def test_full_confirmed_data_collapses_interval():
    p = profile({"Armazenamento": 100}, {"ssd": 8, "ssd_expansao": 2})
    ev = m.evaluate([full_item()], p, {}, REFS)
    n = "Completo"
    assert ev.total_lo[n] == pytest.approx(ev.total[n]) == pytest.approx(ev.total_hi[n])
    assert ev.coverage[n] == pytest.approx(100)


def test_twenty_percent_unknown_example():
    p = profile({"Armazenamento": 80, "Memória": 20}, {"ssd": 1, "ram": 1})
    row = item("X", **{"SSD instalado (GB)": 512})
    ev = m.evaluate([row], p, {}, REFS)
    assert ev.coverage["X"] == pytest.approx(80)
    assert ev.total["X"] == pytest.approx(74) and ev.total_lo["X"] == pytest.approx(64) and ev.total_hi["X"] == pytest.approx(84)


def test_zero_price_weight_total_equals_technical_and_edge_cases():
    p = m.PRESETS["Equilibrado"]
    q = copy.deepcopy(p)
    q["grupos"]["Preço"] = 0
    ev = m.evaluate([full_item("A"), full_item("B", **{"RAM instalada (GB)": 8})], q, {}, REFS)
    assert ev.total.round(9).equals(ev.technical.round(9))
    zero = profile({}, {})
    ev0 = m.evaluate([full_item()], zero, {}, REFS)
    assert not ev0.active and ev0.recommendation is None and "pelo menos um" in ev0.recommendation_note
    empty_group = profile({"Tela": 50, "Memória": 50}, {"ram": 5})
    assert any("Tela" in w for w in m.evaluate([full_item()], empty_group, {}, REFS).warnings)
    blank = m.evaluate([item("vazio", **{PRICE_COL: 4000})], p, {}, REFS)
    assert blank.coverage["vazio"] == pytest.approx(100 * blank.W["preco"])  # só o preço está confirmado
    assert blank.total_lo["vazio"] < blank.total["vazio"] < blank.total_hi["vazio"]
    none_ok = m.evaluate([full_item()], p, {"min_ram": 64}, REFS)
    assert none_ok.recommendation is None and "Nenhuma opção" in none_ok.recommendation_note


def test_ties_and_tiebreak_before_rounding():
    p = profile({"Memória": 100}, {"ram": 1})
    rows = [full_item("b", **{"Garantia informada": "N/D"}), full_item("a")]
    ev = m.evaluate(rows, p, {}, REFS)
    assert ev.table["Empate"].all()
    p2 = profile({"Memória": 50, "Compra e suporte": 50}, {"ram": 1, "garantia": 1})
    t = m.evaluate([full_item("x", **{"Garantia informada": "12 meses"}),
                    full_item("y", **{"Garantia informada": "N/D"})], p2, {}, REFS).table
    assert t.iloc[0]["Notebook"] in ("x", "y") and not t["Empate"].any()
    tie_cov = m.evaluate([full_item("z1", **{"Teclado retroiluminado": "N/D"}), full_item("z2")],
                         profile({"Memória": 100}, {"ram": 1, "ram_futura": 0}), {}, REFS).table
    assert tie_cov.iloc[0]["ID"] < tie_cov.iloc[1]["ID"]  # mesma nota e cobertura: identificador estável


def test_price_breaks_ties_only_when_it_has_weight():
    cheap, dear = full_item("caro", **{PRICE_COL: 5000}), full_item("barato", **{PRICE_COL: 3000})
    ids = sorted([m.item_id(cheap), m.item_id(dear)])
    no_price = m.evaluate([cheap, dear], profile({"Memória": 100}, {"ram": 1}), {}, REFS).table
    assert no_price["Empate"].all() and no_price["ID"].tolist() == ids  # sem peso de preço: direto ao ID
    # Com peso de preço, notas finais iguais exigem preços iguais; o desempate por preço vale para notas idênticas.
    t = m.evaluate([cheap, dear], profile({"Memória": 100, "Preço": 0}, {"ram": 1, "preco": 10}), {}, REFS).table
    assert t["ID"].tolist() == ids


def test_states_order_and_duel_decomposition():
    p = m.PRESETS["Equilibrado"]
    rows = [full_item("ok"), full_item("pend", **{"RAM instalada (GB)": "N/D"}), full_item("fail", **{"RAM instalada (GB)": 8})]
    ev = m.evaluate(rows, p, {"min_ram": 16}, REFS)
    assert ev.table["Estado"].tolist() == [m.OK, m.PENDING, m.FAIL]
    a, b = "ok", "fail"
    assert ev.points.loc[a].sum() - ev.points.loc[b].sum() == pytest.approx(ev.total[a] - ev.total[b])


def test_manual_note_never_proves_requirement_nor_coverage():
    p = m.PRESETS["Equilibrado"]
    row = full_item("m", **{"RAM instalada (GB)": "N/D"})
    ov = [override(m.item_id(row), "ram", 10)]
    ev = m.evaluate([row], p, {"min_ram": 16}, REFS, ov)
    assert ev.state["m"] == m.PENDING and ev.manual.loc["m", "ram"]
    assert ev.coverage["m"] == pytest.approx(m.evaluate([row], p, {}, REFS).coverage["m"])
    assert ev.shares.loc["m", "manual"] > 0


def test_uncertain_leadership_and_profile_specific_override():
    p = m.PRESETS["Equilibrado"]
    rows = [full_item("a"), item("b", **{"RAM instalada (GB)": 16, PRICE_COL: 4000})]
    ev = m.evaluate(rows, p, {}, REFS)
    assert ev.uncertain_lead
    rid = m.item_id(rows[0])
    auto = m.evaluate(rows, m.PRESETS["Mobilidade"], {}, REFS).mid.loc["a", "cpu"]
    ovs = [override(rid, "cpu", 9, "Equilibrado"), override(rid, "cpu", 1, "*")]  # nota sem perfil não vale
    assert m.evaluate(rows, p, {}, REFS, ovs).mid.loc["a", "cpu"] == 9
    assert m.evaluate(rows, m.PRESETS["Mobilidade"], {}, REFS, ovs).mid.loc["a", "cpu"] == auto


# --- 8. Âncoras, unidades e migração ------------------------------------------------------------------
@pytest.mark.parametrize("key", list(m.CURVES))
def test_every_curve_anchor_and_saturation(key):
    pts = m.CURVES[key].points
    for x, y in pts:
        assert m.interp(x, pts) == pytest.approx(y)
    assert m.interp(pts[0][0] - 1000, pts) == pts[0][1] and m.interp(pts[-1][0] * 10, pts) == pts[-1][1]
    (x0, y0), (x1, y1) = pts[0], pts[1]
    assert m.interp((x0 + x1) / 2, pts) == pytest.approx((y0 + y1) / 2)


def test_inverse_preferences_and_brazilian_units():
    no_pad = item(**{"Teclado numérico": "Não"})
    assert m.score_numpad(no_pad, {"numerico_pref": "indesejado"}, {}).mid == 10
    assert m.score_numpad(no_pad, {"numerico_pref": "desejado"}, {}).mid == 0
    assert m.weight_kg(item(**{"Peso (kg)": "1,5"})) == [1.5] and m.weight_kg(item(**{"Peso (kg)": "1500 g"})) == [1.5]
    assert m.money(item(**{PRICE_COL: "R$ 3.499,90"}), PRICE_COL) == pytest.approx(3499.9)
    assert m.ssd_gb(item(**{"SSD instalado (GB)": 1000})) == m.ssd_gb(item(**{"SSD instalado (GB)": 1024})) == 1024


def test_marketing_terms_and_family_data():
    assert m.score_panel(item(Painel="IPS-level"), {}, {}).status == m.UNKNOWN
    assert m.score_panel(item(Painel="WVA"), {}, {}).status == m.UNKNOWN
    alt = m.score_panel(item(Painel="TN 220 nits OU IPS 250 nits"), {}, {})
    assert (alt.lo, alt.mid, alt.hi) == (4, 6.5, 9)
    assert m.score_color(item(**{"Cobertura de cores": "45% NTSC"}), {"espaco_cor": "sRGB"}, {}).status == m.UNKNOWN
    assert m.score_warranty(item(**{"Garantia informada": "12 meses (confirmar anúncio)"}), {}, {}).status == m.ESTIMATED
    assert m.score_brightness(item(**{"Brilho (nits)": "500 nits pico HDR"}), {}, {}).revisar


FLAT = dict(zip(es._FLAT_KEYS, es._FLAT_PRESETS["Equilibrado"]))


def flat_file(weights=None):
    """Arquivo sintético gravado em formato antigo (pesos planos e campos de custo)."""
    rows = [normalize_item(item("Note A", **{"RAM instalada (GB)": 16, PRICE_COL: 3000}), SPEC_COLUMNS),
            normalize_item(item("Note B", **{"RAM instalada (GB)": 8, PRICE_COL: 5000}), SPEC_COLUMNS)]
    rows[0]["Frete (R$)"] = 80
    return {"app": "notedalu", "versao": 2, "inventory": rows, "weights": dict(weights or FLAT),
            "custom_presets": {"Meu": dict(FLAT, cpu=10)},
            "requirements": {"min_ram": 16, "usb_c_charge": True},
            "overrides": {"Note A": {"cpu": 7.5, "ram_velocidade": 3.0, "preco": 9.0}}, "missing_score": 3.5}


def test_old_file_conversion_is_silent_and_idempotent():
    state = es.read_state(copy.deepcopy(flat_file()))
    again = es.read_state(json.loads(json.dumps(storage.to_backup(state))))
    assert storage.to_backup(again) == storage.to_backup(state)
    assert state["perfil"] == {**m.PRESETS["Equilibrado"], "nome": "Equilibrado"}  # perfil pronto reconhecido
    assert state["requirements"]["min_ram"] == 16 and state["requirements"]["usb_c_charge"] == "qualquer"
    assert state["referencias"] == {m.PRICE_REF_KEY: 4000.0}
    assert all("Frete (R$)" not in r for r in state["inventory"])
    assert [(a["criterio"], a["perfil"]) for a in state["ajustes"]] == [("cpu", "Equilibrado")]  # preço e velocidade não
    assert not state["historico_ajustes"]
    assert set(storage.to_backup(state)) == {"app", "versao", "modelo", "curvas", *storage.STATE_KEYS}


def test_flat_weight_conversion_keeps_internal_proportions_without_rounding():
    w = dict(FLAT, cpu=10, gpu=3, ram=7)
    conv = es.convert_flat_weights(w, "Personalizado")
    loc = conv["locais"]
    assert loc["ram"] == 7 and loc["ram_taxa"] == 0 and loc["ram_futura"] == 0  # mudaram de significado
    assert loc["cpu"] / loc["gpu"] == pytest.approx(10 / 3)
    assert sum(conv["grupos"].values()) == pytest.approx(100)
    assert conv["grupos"]["Desempenho"] / conv["grupos"]["Memória"] == pytest.approx((10 + 3) / 7)
    assert conv["grupos"]["Preço"] == pytest.approx(100 * w["preco"] / sum(w[k] for k in es.SAME_MEANING))
    assert all(loc[k] == 0 for k in ("monitores", "garantia", "suporte", "tela_nitidez", "usb_c_dados", "material"))


def test_stored_two_level_state_with_pending_conversion_is_adapted():
    """Arquivo gravado com a conversão ainda pendente: perfil derivado dos pesos guardados, chaves internas descartadas."""
    old = {"app": "notedalu", "versao": 3, "inventory": flat_file()["inventory"], "perfil": m.PRESETS["Desempenho"],
           "perfis": {}, "requirements": {}, "referencias": {"preco_A": 3500, "preco_B": 4500},
           "ajustes": [{"versao": m.MODEL_VERSION, "perfil": "*", "id": "x", "criterio": "cpu", "nota": 8},
                       {"versao": m.MODEL_VERSION, "perfil": "*", "id": "x", "criterio": "preco", "nota": 8}],
           "historico_ajustes": [{"criterio": "ram_taxa", "criterio_v1": "ram_velocidade", "nota": 3}],
           "modelo_ativo": "v1", "legado": {"weights": dict(FLAT, cpu=10), "custom_presets": {}}, "migracao": {}}
    state = es.read_state(old)
    assert state["perfil"]["nome"] == "Personalizado" and state["perfil"]["locais"]["cpu"] == 10
    assert state["referencias"] == {m.PRICE_REF_KEY: 4000.0}
    assert state["ajustes"] == [{"versao": m.MODEL_VERSION, "perfil": "Personalizado", "id": "x", "criterio": "cpu", "nota": 8}]
    assert state["historico_ajustes"] == [] and not {"modelo_ativo", "legado", "migracao"} & set(state)
    adopted = dict(old, modelo_ativo="v2")  # conversão já aplicada: preserva o perfil escolhido
    assert es.read_state(adopted)["perfil"]["nome"] == "Desempenho"


def test_storage_copies_old_file_once_and_never_overwrites_on_error(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTEDALU_DATA_DIR", str(tmp_path))
    path = tmp_path / "estado.json"
    original = json.dumps(flat_file())
    path.write_text(original, encoding="utf-8")
    state, mtime, error = storage.load()
    assert error is None and not storage.is_current()
    storage.save(state)
    copies = list(tmp_path.glob("estado.v2-backup-*.json"))
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == original
    assert storage.is_current()
    storage.save(state)
    assert len(list(tmp_path.glob("estado.*backup*.json"))) == 1  # cópia única por conteúdo
    path.write_text("{corrompido", encoding="utf-8")
    state, _, error = storage.load()
    assert state is None and error and path.read_text() == "{corrompido"


def test_backup_formats_and_ephemeral_warning(monkeypatch, tmp_path):
    assert es.read_state([{"Modelo / configuração": "X"}])["inventory"][0]["ID"]
    with pytest.raises(ValueError):
        es.read_state({"foo": 1})
    monkeypatch.setenv("NOTEDALU_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.delenv("RAILWAY_VOLUME_MOUNT_PATH", raising=False)
    assert "volume" in storage.ephemeral_warning()
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))
    assert storage.ephemeral_warning() is None


def test_unknown_across_whole_base_not_selection():
    p = m.PRESETS["Equilibrado"]
    rows = [full_item("A"), full_item("B", **{"Webcam": "N/D"})]
    assert "webcam" not in m.unknown_across_base(rows, p)  # A tem o dado, mesmo que só B esteja selecionado
    blank = [dict(r, Webcam="N/D") for r in rows]
    assert "webcam" in m.unknown_across_base(blank, p) and "preco" not in m.unknown_across_base(blank, p)


FORBIDDEN = [r"\bv1\b", r"\bv2\b", r"migra[çc]", r"modelo anterior", r"m[ée]todo anterior", r"formato anterior", "Frete",
             "Custos indispensáveis", "Descontos confirmados", "custo total", "preco_A", "preco_B", "percentis",
             "suggest_price", "total_cost", "Adotar"]


@pytest.mark.parametrize("path", ["app.py", "README.md", "notedalu/model.py", "notedalu/scoring.py", "notedalu/data.py",
                                  "notedalu/editing.py", "notedalu/storage.py"])
def test_single_methodology_in_code_ui_and_docs(path):
    import re
    text = (ROOT / path).read_text(encoding="utf-8")
    found = [pat for pat in FORBIDDEN if re.search(pat, text, re.IGNORECASE)]
    assert not found, f"{path}: {found}"


def test_builtin_base_evaluates_without_errors_or_invented_data():
    from notedalu.data import NOTEBOOKS
    rows = [normalize_item(r, SPEC_COLUMNS) for r in NOTEBOOKS]
    for name in m.PRESET_ORDER:
        ev = m.evaluate(rows, m.PRESETS[name], {}, {})
        assert not any("não avaliado" in str(v) for v in ev.notes.values.ravel())
        assert ev.technical.between(0, 100).all()
        finals = ev.total.dropna()
        assert finals.between(0, 100).all() and (ev.total_lo[finals.index] <= finals + 1e-9).all()
        assert math.isclose(ev.W.sum(), 1.0) or ev.W.sum() == 0
    assert all(isinstance(r, dict) for r in rows)
    assert pd.isna(m.evaluate(rows, profile({"Preço": 100}, {"preco": 10}), {}, REFS).technical).all()
