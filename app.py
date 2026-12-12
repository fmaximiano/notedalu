"""Note da Lu — comparador racional de notebooks (interface Streamlit)."""
from __future__ import annotations

import hashlib
import html
import json
import re
from types import SimpleNamespace

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from notedalu import editing
from notedalu import scoring as sc
from notedalu import storage
from notedalu import ui
from notedalu.data import (
    FIELD_HELP, FIELD_LABELS, GROUPS, LONG_TEXT_FIELDS, MODEL_COL, NOTEBOOKS, NUMERIC_FIELDS, PRICE_COL, SPEC_COLUMNS, URL_FIELDS,
)

st.set_page_config(page_title="Note da Lu, comparador de notebooks", page_icon=":material/laptop:", layout="wide",
                   initial_sidebar_state="auto")

esc = html.escape

# Cores: todas vêm de notedalu/ui/tokens.css. Os sete grupos de critérios têm uma paleta terrosa fixa
# (só nos gráficos e legendas); fora deles, a ferrugem (accent) é o único sinal.
GROUP_COLORS = {g: ui.color(f"group-{i}") for i, g in enumerate(sc.CRITERIA_GROUPS, 1)}
COLOR_A, COLOR_B = ui.color("ink-2"), ui.color("accent")
INK, INK_2, MUTED, GRID = ui.color("ink"), ui.color("ink-2"), ui.color("muted"), ui.color("rule")
PLATE, FONT_BODY = ui.color("plate"), ui.font("body")
CUSTOM_LABEL = "Personalizado"
MISSING_BG = ui.color("missing")
WIDGET_PREFIXES = ("w_", "req_", "ed_", "f_")

ESSENTIAL_COLUMNS = {src for c in sc.CRITERIA for src in c.sources} | {
    "Tela (pol.)", "HDMI", "Leitor de cartões", "Teclado numérico", "Teclado retroiluminado", "Sistema operacional",
    "Garantia informada", "Link do anúncio", "Limitações / ressalvas", "NPU",
}
PRIMARY_SOURCE = {c.sources[0]: c.key for c in sc.CRITERIA}


# ---------------------------------------------------------------------------
# Estado (sessão + arquivo)
# ---------------------------------------------------------------------------
def default_state() -> dict:
    return {
        "inventory": [dict(r) for r in NOTEBOOKS],
        "weights": dict(sc.DEFAULT_WEIGHTS),
        "custom_presets": {},
        "requirements": dict(sc.DEFAULT_REQUIREMENTS),
        "overrides": {},
        "missing_score": sc.DEFAULT_MISSING_SCORE,
    }


def clean_requirements(raw: dict | None) -> dict:
    req = dict(sc.DEFAULT_REQUIREMENTS)
    for key, default in sc.DEFAULT_REQUIREMENTS.items():
        if key in (raw or {}):
            try:
                req[key] = bool(raw[key]) if isinstance(default, bool) else type(default)(raw[key])
            except (TypeError, ValueError):
                pass
    return req


def apply_state(state: dict) -> None:
    base = default_state()
    inventory = state.get("inventory")
    inventory = base["inventory"] if inventory is None else inventory
    ss = st.session_state
    ss.inventory = [sc.normalize_item(r, SPEC_COLUMNS) for r in inventory]
    names = {str(r[MODEL_COL]) for r in ss.inventory}
    ss.weights = sc.clean_weights(state.get("weights"))
    ss.custom_presets = {str(k): sc.clean_weights(v) for k, v in (state.get("custom_presets") or {}).items() if isinstance(v, dict)}
    ss.requirements = clean_requirements(state.get("requirements"))
    ss.overrides = {
        str(name): {k: float(v) for k, v in values.items() if k in sc.CRITERIA_BY_KEY and isinstance(v, (int, float))}
        for name, values in (state.get("overrides") or {}).items() if isinstance(values, dict) and str(name) in names
    }
    try:
        ss.missing_score = float(min(10.0, max(0.0, float(state.get("missing_score", sc.DEFAULT_MISSING_SCORE)))))
    except (TypeError, ValueError):
        ss.missing_score = sc.DEFAULT_MISSING_SCORE
    for key in list(ss.keys()):
        if isinstance(key, str) and key.startswith(WIDGET_PREFIXES):
            del ss[key]
    ss.epoch = ss.get("epoch", 0) + 1


def current_state() -> dict:
    return {k: st.session_state[k] for k in storage.STATE_KEYS}


def state_fingerprint() -> str:
    return json.dumps(storage.to_backup(current_state()), sort_keys=True, ensure_ascii=False, default=str)


def init_state() -> None:
    ss = st.session_state
    if "inventory" not in ss:
        stored, mtime = storage.load()
        apply_state(stored or default_state())
        ss.loaded_mtime, ss.saved = mtime, state_fingerprint() if stored else ""
        ss.excluded = set()
        return
    # Outra sessão gravou depois de nós? Recarrega, a menos que haja mudança local ainda não salva.
    disk = storage.mtime()
    if disk and disk > ss.loaded_mtime + 1e-6 and state_fingerprint() == ss.saved:
        stored, mtime = storage.load()
        if stored:
            apply_state(stored)
            ss.loaded_mtime, ss.saved = mtime, state_fingerprint()


def autosave() -> None:
    ss = st.session_state
    if "inventory" not in ss:
        return
    fingerprint = state_fingerprint()
    if fingerprint == ss.get("saved"):
        return
    try:
        ss.loaded_mtime = storage.save(current_state())
        ss.saved, ss.save_error = fingerprint, None
    except OSError as exc:
        ss.save_error = str(exc)


def toast(message: str, icon: str = ":material/check:") -> None:
    st.session_state.setdefault("toasts", []).append((icon, message))


def all_presets() -> dict[str, dict]:
    return {**sc.PRESETS, **st.session_state.custom_presets}


def matching_preset(weights: dict) -> str | None:
    for name, preset in all_presets().items():
        if all(abs(preset.get(k, 0) - weights.get(k, 0)) < 1e-6 for k in sc.CRITERION_KEYS):
            return name
    return None


# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------
def cb_preset() -> None:
    name = st.session_state.get("preset_widget")
    presets = all_presets()
    if name in presets:
        st.session_state.weights = dict(presets[name])
        toast(f"Perfil “{name}” aplicado.", ":material/tune:")


def cb_items() -> None:
    chosen = set(st.session_state.get("sel_items", []))
    st.session_state.excluded = {str(r[MODEL_COL]) for r in st.session_state.inventory} - chosen


def cb_requirement(key: str) -> None:
    st.session_state.requirements[key] = st.session_state[f"req_{key}"]


def cb_clear_requirements() -> None:
    st.session_state.requirements = dict(sc.DEFAULT_REQUIREMENTS)


def cb_weight(key: str) -> None:
    st.session_state.weights[key] = float(st.session_state[f"w_{key}"])


def cb_missing() -> None:
    st.session_state.missing_score = float(st.session_state["w__missing"])


def cb_reset_weights() -> None:
    st.session_state.weights = dict(sc.DEFAULT_WEIGHTS)
    toast("Pesos padrão restaurados.", ":material/restart_alt:")


def cb_items_table(names: list[str], key: str) -> None:
    """Aplica na hora o que foi editado na tabela de cadastrados; remoções aguardam confirmação."""
    ss = st.session_state
    ss.excluded, errors, deleted = editing.apply_table_changes(ss.inventory, ss.overrides, ss.excluded, names, ss.get(key) or {})
    ss.table_error = ("Não reconhecido: " + ", ".join(errors) + ". Use, por exemplo, 3.499,90.") if errors else None
    ss.pending_removal = deleted or ss.get("pending_removal", [])
    ss.epoch += 1  # a tabela renasce a partir do cadastro já atualizado


def cb_confirm_removal(short: dict) -> None:
    ss = st.session_state
    victims = set(ss.pop("pending_removal", []))
    ss.inventory = [r for r in ss.inventory if str(r[MODEL_COL]) not in victims]
    for victim in victims:
        ss.overrides.pop(victim, None)
    ss.excluded -= victims
    ss.epoch += 1
    toast(", ".join(f"“{short.get(v, v)}”" for v in victims) + (" removidos." if len(victims) > 1 else " removido."),
          ":material/delete:")


def cb_cancel_removal() -> None:
    st.session_state.pending_removal = []
    st.session_state.epoch += 1


def cb_reset_data() -> None:
    ss = st.session_state
    if not ss.get("confirm_reset"):
        return
    apply_state(default_state())
    ss.excluded = set()
    ss.confirm_reset = False
    toast("Dados originais restaurados.", ":material/restart_alt:")


# ---------------------------------------------------------------------------
# Formatação e componentes
# ---------------------------------------------------------------------------
def fmt_value(value) -> str:
    if isinstance(value, bool):
        return "Sim" if value else "Não"
    if isinstance(value, float):
        return sc.fmt_num(value, 0) if value.is_integer() else str(value).replace(".", ",")
    if isinstance(value, int):
        return sc.fmt_num(value, 0) if abs(value) >= 1000 else str(value)
    return str(value)


def form_value(value) -> str:
    """Valor para o formulário, sem separador de milhar (para não ser relido como decimal)."""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value).replace(".", ",")
    return str(value)


def fmt_score(value: float, decimals: int = 1) -> str:
    return sc.fmt_num(float(value), decimals)


def safe_url(value) -> str | None:
    text = str(value or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else None


def blend(hex_a: str, hex_b: str, t: float) -> str:
    a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


def score_tint(score: float) -> str:
    """Divergente: ferrugem (nota baixa), papel (5), verdete (nota alta)."""
    t = max(-1.0, min(1.0, (float(score) - 5) / 5))
    mid = ui.color("score-mid")
    return blend(mid, ui.color("score-high"), t) if t >= 0 else blend(mid, ui.color("score-low"), -t)


def header(title: str, lead: str = "") -> None:
    st.html(f'<div class="nd-header"><h1 class="nd-title">{esc(title)}</h1>'
            + (f'<p class="nd-lead">{lead}</p>' if lead else "") + "</div>")


def stat_cards(cards: list[tuple[str, str, str]]) -> None:
    """Fatos lado a lado sobre uma régua de tinta: rótulo, valor grande e uma linha de contexto."""
    items = "".join(f'<div><dt>{esc(lbl)}</dt><dd>{esc(val)}<small>{esc(sub)}</small></dd></div>' for lbl, val, sub in cards)
    st.html(f'<dl class="nd-stats">{items}</dl>')


def group_legend(groups) -> str:
    return '<div class="nd-legend">' + "".join(
        f'<span><i style="background:{GROUP_COLORS[g]}"></i>{esc(g)}</span>' for g in groups) + "</div>"


def score_key() -> None:
    """Legenda das cores de nota: uma régua contínua de 0 a 10 com o meio neutro, mais o cinza de dado ausente."""
    st.html('<div class="nd-scale" role="note" aria-label="Como ler as cores das notas">'
            '<span class="ttl">Cor da nota</span>'
            '<span class="rule"><span class="ramp"></span>'
            '<span class="ticks"><span>0 · pior</span><span>5</span><span>10 · melhor</span></span></span>'
            '<span class="txt">Rosa: abaixo de 5. Quase branco: perto de 5. Verde: acima de 5. '
            'Quanto mais forte a cor, mais longe do meio.</span>'
            '<span class="na"><i class="nd-key na"></i>Cinza: dado ausente (recebe a nota padrão)</span></div>')


def callout(text: str, kind: str = "info") -> None:
    st.html(f'<div class="nd-callout {kind}">{text}</div>')


def chip(text: str, kind: str = "") -> str:
    return f'<span class="nd-chip {kind}">{esc(text)}</span>'


def status_chip(ok: bool, pending: str = "") -> str:
    return "" if ok else chip(f"Não atende: {pending}", "bad")


def config_of(row: dict) -> str:
    """Configuração montada a partir dos dados cadastrados: CPU / RAM / SSD / GPU dedicada (se houver)."""
    parts = []
    cpu = str(row.get("CPU") or "").strip()
    if cpu and not sc.is_unknown(cpu):
        cpu = re.sub(r"^(Intel|AMD|Apple|Qualcomm)\s+", "", cpu, flags=re.I)
        cpu = re.sub(r"^Core\s+(?=i\d-)", "", cpu, flags=re.I)  # "Core i5-1335U" -> "i5-1335U"
        parts.append(cpu)
    ram = sc.number_field(row, "RAM instalada (GB)")
    if ram:
        parts.append(f"{fmt_value(float(ram))} GB RAM")
    ssd = sc.number_field(row, "SSD instalado (GB)")
    if ssd:
        tb = ssd / 1024 if ssd % 1024 == 0 else ssd / 1000  # 1024 GB e 1000 GB são ambos "1 TB" no anúncio
        parts.append(f"{fmt_value(float(tb))} TB SSD" if ssd >= 1000 else f"{fmt_value(float(ssd))} GB SSD")
    gpu = str(row.get("GPU dedicada") or "").strip()
    if gpu and not sc.is_unknown(gpu) and not sc.norm(gpu).startswith(("não", "nao")):
        parts.append(re.sub(r"^(NVIDIA|AMD)\s+(GeForce\s+)?", "", gpu, flags=re.I))
    return " / ".join(parts)


def plot(fig: go.Figure, key: str | None = None) -> None:
    fig.update_layout(font=dict(family=FONT_BODY, color=INK, size=13), separators=",.",
                      paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      hoverlabel=dict(bgcolor=PLATE, font_size=13, bordercolor=INK, font_family=FONT_BODY))
    st.plotly_chart(fig, width="stretch", theme=None, key=key, config={"displayModeBar": False})


def inject_css() -> None:
    """O sistema visual inteiro (tokens.css, base.css, app.css) num único <style>."""
    st.html(f"<style>{ui.stylesheet()}</style>")


# ---------------------------------------------------------------------------
# Contexto da execução
# ---------------------------------------------------------------------------
def build_context() -> SimpleNamespace:
    ss = st.session_state
    inventory = ss.inventory
    all_names = [str(r[MODEL_COL]) for r in inventory]
    ss.excluded = {n for n in ss.get("excluded", set()) if n in all_names}
    rows = [r for r in inventory if str(r[MODEL_COL]) not in ss.excluded]
    ev = sc.evaluate(rows, ss.weights, ss.overrides, ss.missing_score)
    rank = sc.ranking_table(rows, ev, ss.requirements)
    return SimpleNamespace(
        inventory=inventory, all_names=all_names, rows=rows, by_name={str(r[MODEL_COL]): r for r in inventory},
        short=sc.short_names(inventory), ev=ev, rank=rank,
        order=rank["Notebook"].tolist() if not rank.empty else [],
    )


def leader_info(ctx) -> dict | None:
    eligible = ctx.rank[ctx.rank["Atende"]] if not ctx.rank.empty else ctx.rank
    if eligible.empty:
        return None
    first = eligible.iloc[0]
    margin = float(first["Nota"] - eligible.iloc[1]["Nota"]) if len(eligible) > 1 else None
    return {"name": first["Notebook"], "score": float(first["Nota"]), "margin": margin, "eligible": len(eligible)}


# ---------------------------------------------------------------------------
# Barra lateral
# ---------------------------------------------------------------------------
REQ_CHOICES = [  # (chave, rótulo, opções, unidade, casas decimais, ajuda); 0 = não exigir
    ("min_ram", "RAM mínima", [8, 16, 24, 32, 64], "GB", 0, None),
    ("min_ram_ceiling", "Teto de RAM mínimo", [16, 24, 32, 48, 64], "GB", 0, "RAM alcançável com upgrade oficial."),
    ("min_ssd", "SSD mínimo", [256, 512, 1024, 2048], "GB", 0, None),
    ("max_weight", "Peso máximo", [1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.5], "kg", 1, None),
    ("min_screen", "Tela mínima", [13.0, 14.0, 15.0, 15.6, 16.0], "pol.", 1, None),
    ("max_screen", "Tela máxima", [14.0, 15.0, 15.6, 16.0, 17.3], "pol.", 1, None),
]


def req_option_label(value, unit: str, decimals: int) -> str:
    if not value:
        return "Sem exigência"
    if unit == "GB" and value >= 1024:
        return f"{sc.fmt_num(value / 1024, 0)} TB"
    return f"{sc.fmt_num(float(value), decimals if not float(value).is_integer() or decimals else 0)} {unit}"


def requirement_labels(req: dict) -> list[str]:
    """Os requisitos ativos em linguagem curta, para o resumo no menu lateral."""
    num = lambda v, d=0: sc.fmt_num(float(v), d)  # noqa: E731
    out = []
    if req["max_price"]:
        out.append(f"preço até {sc.fmt_brl(req['max_price'])}")
    if req["min_ram"]:
        out.append(f"RAM de {num(req['min_ram'])} GB ou mais")
    if req["min_ram_ceiling"]:
        out.append(f"teto de RAM de {num(req['min_ram_ceiling'])} GB ou mais")
    if req["min_ssd"]:
        out.append(f"SSD de {num(req['min_ssd'])} GB ou mais")
    if req["max_weight"]:
        out.append(f"peso até {fmt_value(float(req['max_weight']))} kg")
    if req["min_screen"] and req["max_screen"]:
        out.append(f"tela de {num(req['min_screen'], 1)} a {num(req['max_screen'], 1)} pol.")
    elif req["min_screen"]:
        out.append(f"tela de {num(req['min_screen'], 1)} pol. ou mais")
    elif req["max_screen"]:
        out.append(f"tela até {num(req['max_screen'], 1)} pol.")
    if req["usb_c_charge"]:
        out.append("carga pelo USB‑C")
    if req["rj45"]:
        out.append("rede cabeada (RJ‑45)")
    return out


def render_sidebar(ctx) -> None:
    ss = st.session_state
    with st.sidebar:
        st.html('<div class="nd-brand"><div class="n">Note da Lu</div>'
                '<div class="s">Comparador racional de notebooks</div></div>')

        st.html('<div class="nd-side-h">Perfil de pesos</div>')
        presets = all_presets()
        current = matching_preset(ss.weights)
        options = list(presets) if current else [CUSTOM_LABEL] + list(presets)
        ss.preset_widget = current or CUSTOM_LABEL
        st.selectbox("Perfil de pesos", options, key="preset_widget", on_change=cb_preset, label_visibility="collapsed",
                     help="Conjunto pronto de pesos. O ajuste fino fica na página Pesos.")

        st.html('<div class="nd-side-h">Notebooks em análise</div>')
        ss.sel_items = [n for n in ctx.all_names if n not in ss.excluded]
        st.pills("Notebooks em análise", ctx.all_names, selection_mode="multi", key="sel_items", on_change=cb_items,
                 format_func=lambda n: ctx.short.get(n, n), label_visibility="collapsed")
        st.caption(f"{len(ctx.rows)} de {len(ctx.all_names)} cadastrados entram nas análises. Clique para incluir ou tirar.")

        req = ss.requirements
        active = requirement_labels(req)
        failing = int((~ctx.rank["Atende"]).sum()) if not ctx.rank.empty else 0
        st.html('<div class="nd-side-h">Requisitos mínimos</div>')
        if not active:
            st.html('<div class="nd-req-status off"><b>Nenhum requisito ativo.</b> Todos os notebooks concorrem no ranking. '
                    'Escolha abaixo o que for eliminatório.</div>')
        else:
            fail_txt = ("Todos os notebooks em análise atendem" if not failing else
                        "1 notebook não atende e vai para o fim do ranking" if failing == 1 else
                        f"{failing} notebooks não atendem e vão para o fim do ranking")
            items = "".join(f"<li>{esc(t)}</li>" for t in active)
            st.html(f'<div class="nd-req-status on"><b>{len(active)} {"requisito ativo" if len(active) == 1 else "requisitos ativos"}</b>'
                    f'<ul>{items}</ul><p>{esc(fail_txt)}.</p></div>')
        ss["req_max_price"] = float(req["max_price"])
        st.number_input("Preço máximo (R$)", key="req_max_price", on_change=cb_requirement, args=("max_price",),
                        min_value=0.0, step=500.0, format="%.0f", help="0 = sem limite. Itens sem preço cadastrado não atendem.")
        for key, label, choices, unit, decimals, help_text in REQ_CHOICES:
            current = req[key]
            options = [0] + sorted(set(choices) | ({current} if current else set()))
            ss[f"req_{key}"] = current if current in options else 0
            st.selectbox(label, options, key=f"req_{key}", on_change=cb_requirement, args=(key,), help=help_text,
                         format_func=lambda v, u=unit, d=decimals: req_option_label(v, u, d))
        for key, label in (("usb_c_charge", "Exigir carga pelo USB‑C"), ("rj45", "Exigir rede cabeada (RJ‑45)")):
            ss[f"req_{key}"] = bool(req[key])
            st.checkbox(label, key=f"req_{key}", on_change=cb_requirement, args=(key,))
        if active:
            st.button("Limpar requisitos", on_click=cb_clear_requirements, width="stretch", icon=":material/close:")

        st.divider()
        if storage.data_file() is None:
            st.caption(":material/save: Alterações valem só nesta sessão. Faça backup em Equipamentos.")
        elif ss.get("save_error"):
            st.caption(f":material/warning: Não foi possível salvar: {ss.save_error}")
        else:
            st.caption(":material/save: Alterações salvas automaticamente.")


# ---------------------------------------------------------------------------
# Páginas
# ---------------------------------------------------------------------------
def leader_band(ctx, leader: dict | None, n: int, priced: int) -> str:
    """A faixa de tinta: o líder e sua nota em destaque, com os quatro fatos da decisão numa lista com réguas."""
    facts = [("Em análise", f"{n} de {len(ctx.all_names)}"), ("Preços cadastrados", f"{priced} de {n}"),
             ("Atendem aos requisitos", f"{leader['eligible'] if leader else 0} de {n}")]
    if leader and leader["margin"] is not None:
        facts.append(("Vantagem sobre o 2º", f"{fmt_score(leader['margin'])} pts"))
    facts_html = '<dl class="nd-facts">' + "".join(f"<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>" for k, v in facts) + "</dl>"
    if not leader:
        return (f'<section class="nd-band empty"><div><p class="who">Líder atual</p>'
                f'<p class="name">Ninguém atende aos requisitos</p>'
                f'<p class="cfg">Revise os requisitos mínimos no menu lateral.</p></div>{facts_html}</section>')
    name = leader["name"]
    return (f'<section class="nd-band"><div><p class="who">Líder atual</p>'
            f'<p class="name">{esc(ctx.short.get(name, name))}</p><p class="cfg">{esc(config_of(ctx.by_name[name]))}</p>'
            f'<p class="fig">{fmt_score(leader["score"])}<small>de 100</small></p></div>{facts_html}</section>')


def page_home(ctx) -> None:
    header("Qual notebook comprar?",
           "Compare as fichas técnicas, diga o que importa para você e deixe o ranking organizar a decisão, "
           "com cada nota explicada e ajustável.")
    leader = leader_info(ctx)
    n = len(ctx.rows)
    priced = sum(1 for r in ctx.rows if sc.number_field(r, PRICE_COL))
    st.html(leader_band(ctx, leader, n, priced))
    if n and priced < n:
        missing = n - priced
        callout(f"<b>{'Falta o preço de 1 notebook' if missing == 1 else f'Faltam os preços de {missing} notebooks'}.</b> "
                "Sem preço, o critério Preço recebe a nota padrão de dado ausente e o ranking não mede custo-benefício.", "warn")
        st.page_link(PAGES["items"], label="Cadastrar preços em Equipamentos", icon=":material/sell:")

    st.subheader("Como decidir em 5 passos")
    steps = [
        ("compare", "1", "Compare as fichas", "Lado a lado, só o essencial ou a ficha completa, com cores indicando onde cada um vai bem."),
        (None, "2", "Defina o inegociável", "Preço máximo, RAM, peso, tamanho de tela, carga pelo USB‑C. Quem não atende vai para o fim do ranking."),
        ("weights", "3", "Diga o que importa", "Escolha um perfil pronto ou ajuste o peso de cada critério de 0 a 10."),
        ("scores", "4", "Confira as notas", "Veja a regra por trás de cada nota e corrija o que não fizer sentido para você."),
        ("ranking", "5", "Decida", "Ranking explicado, teste de robustez entre perfis e análise de custo-benefício."),
    ]
    with st.container(key="steps"):
        for page, num, title, text in steps:
            with st.container(key=f"step_{num}"):
                c1, c2 = st.columns([5, 1.2], vertical_alignment="center")
                c1.html(f'<div class="nd-step"><div class="num">{num}</div><div><div class="t">{esc(title)}</div>'
                        f'<div class="d">{esc(text)}</div></div></div>')
                if page:
                    c2.page_link(PAGES[page], label=f"Ir para {PAGES[page].title}", icon=":material/arrow_forward:")
                else:
                    c2.html('<div class="nd-step-where">No menu lateral, em <b>Requisitos mínimos</b></div>')

    if ctx.rows:
        st.subheader("Ranking atual")
        st.html(ranking_list(ctx))
        c1, c2 = st.columns(2)
        c1.page_link(PAGES["ranking"], label="Ver o ranking explicado", icon=":material/leaderboard:")
        c2.page_link(PAGES["summary"], label="Ler o resumo de cada notebook", icon=":material/description:")


def ranking_list(ctx) -> str:
    """O ranking em uma lista enxuta: posição, nome, configuração e a nota numa barra de 0 a 100."""
    rows = []
    for _, r in ctx.rank.iterrows():
        name = r["Notebook"]
        flag = "" if r["Atende"] else f' <span class="nd-chip bad">não atende: {esc(r["Pendências"])}</span>'
        rows.append(
            f'<li class="{"" if r["Atende"] else "out"}"><span class="pos">{r["Posição"]}º</span>'
            f'<span class="who"><b>{esc(ctx.short[name])}</b> <span class="cfg">{esc(config_of(ctx.by_name[name]))}</span>{flag}</span>'
            f'<span class="bar" aria-hidden="true"><i style="width:{max(0.0, min(100.0, float(r["Nota"]))):.1f}%"></i></span>'
            f'<span class="val">{fmt_score(r["Nota"])}</span></li>')
    return f'<ol class="nd-ranklist">{"".join(rows)}</ol>'


def spec_table_html(ctx, columns: list[str]) -> str:
    names = ctx.order
    ev, rank = ctx.ev, ctx.rank.set_index("Notebook")
    head = ['<th class="corner" scope="col">Especificação</th>']
    for name in names:
        r = rank.loc[name]
        status = "" if r["Atende"] else '<div><span class="nd-chip bad">não atende</span></div>'
        head.append(f'<th scope="col"><div class="nd-h-name">{esc(ctx.short[name])}</div><div class="nd-h-sub">{esc(config_of(ctx.by_name[name]))}</div>'
                    f'<div class="nd-h-score"><b>{r["Posição"]}º</b> lugar, nota <b>{fmt_score(r["Nota"])}</b></div>{status}</th>')
    body = []
    wanted = set(columns)
    for group, cols in GROUPS.items():
        group_cols = [c for c in cols if c in wanted]
        if not group_cols:
            continue
        body.append(f'<tr class="grp"><td colspan="{len(names) + 1}"><span>{esc(group)}</span></td></tr>')
        for col in group_cols:
            key = PRIMARY_SOURCE.get(col)
            crit_label = sc.CRITERIA_BY_KEY[key].label if key else ""
            shown_crit = key and sc.norm(crit_label) not in sc.norm(col)
            label = esc(col) + (f'<span class="nd-crit">critério {esc(crit_label)}</span>' if shown_crit else "")
            cells = [f'<th class="rowh" scope="row">{label}</th>']
            for name in names:
                value = ctx.by_name[name].get(col, "N/D")
                if col in URL_FIELDS:
                    url = safe_url(value)
                    text = f'<a href="{esc(url)}" target="_blank" rel="noopener">abrir anúncio</a>' if url else "—"
                elif col == PRICE_COL:
                    text = esc(sc.fmt_brl(sc.number_field(ctx.by_name[name], col))) if not sc.is_unknown(value) else "N/D"
                else:
                    text = esc(fmt_value(value))
                style = ""
                if key:
                    score = ev.final.loc[name, key]
                    mark = " ✎" if ev.manual.loc[name, key] else " ?" if pd.isna(ev.auto.loc[name, key]) else ""
                    style = f' style="background:{MISSING_BG if mark == " ?" else score_tint(score)}"'
                    text = (f'<div class="nd-cell"><span>{text}</span><span class="nd-badge" title="Nota no critério '
                            f'{esc(crit_label)}">{fmt_score(score)}{mark}</span></div>')
                cells.append(f"<td{style}>{text}</td>")
            body.append("<tr>" + "".join(cells) + "</tr>")
    return (f'<div class="nd-table-wrap"><table class="nd-spec"><thead><tr>{"".join(head)}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def page_compare(ctx) -> None:
    header("Fichas lado a lado",
           "Colunas em ordem de ranking. Nas linhas que contam para a nota, cada valor traz ao lado "
           "a sua nota de 0 a 10, com a cor correspondente.")
    if not ctx.rows:
        st.info("Escolha ao menos um notebook em Notebooks em análise, no menu lateral.")
        return
    tab_specs, tab_duel = st.tabs([":material/table_chart: Especificações", ":material/swords: Duelo entre dois"])
    with tab_specs:
        c1, c2, c3 = st.columns([1.1, 1.4, 1], vertical_alignment="bottom", gap="medium")
        view = c1.segmented_control("Ficha", ["Essencial", "Completa"], default="Essencial", required=True, key="cmp_view")
        group = c2.selectbox("Grupo", ["Todos os grupos"] + list(GROUPS), key="cmp_group")
        only_diff = c3.toggle("Só o que muda", value=False, key="cmp_diff", help="Esconde linhas iguais em todos os itens.")
        columns = [c for c in SPEC_COLUMNS if view == "Completa" or c in ESSENTIAL_COLUMNS]
        if group != "Todos os grupos":
            columns = [c for c in columns if c in GROUPS[group]]
        columns = [c for c in columns if c != MODEL_COL]
        if only_diff and len(ctx.rows) > 1:
            columns = [c for c in columns if len({sc.norm(ctx.by_name[n].get(c)) for n in ctx.order}) > 1]
        if not columns:
            st.info("Nenhuma diferença neste grupo.")
        else:
            score_key()
            st.html(spec_table_html(ctx, columns))
            st.caption("✎ marca nota ajustada manualmente (página Notas); ? marca dado ausente, "
                       "que recebe a nota padrão definida em Pesos.")
            table = pd.DataFrame({ctx.short[n]: [fmt_value(ctx.by_name[n].get(c, "N/D")) for c in columns] for n in ctx.order}, index=columns)
            st.download_button("Baixar tabela (CSV)", table.to_csv().encode("utf-8-sig"), "comparativo.csv", "text/csv",
                               icon=":material/download:")
    with tab_duel:
        render_duel(ctx)


def render_duel(ctx) -> None:
    if len(ctx.order) < 2:
        st.info("Escolha ao menos dois notebooks em Notebooks em análise, no menu lateral.")
        return
    c1, c2 = st.columns(2)
    a = c1.selectbox("Notebook A", ctx.order, index=0, format_func=lambda n: ctx.short[n], key="duel_a")
    b = c2.selectbox("Notebook B", ctx.order, index=1, format_func=lambda n: ctx.short[n], key="duel_b")
    if a == b:
        st.info("Escolha dois notebooks diferentes.")
        return
    ev = ctx.ev
    active = ev.active
    total_w = ev.weights[active].sum() if active else 1
    rows = []
    for key in active:
        sa, sb = ev.final.loc[a, key], ev.final.loc[b, key]
        rows.append({"key": key, "Critério": sc.CRITERIA_BY_KEY[key].label, "pts": (sa - sb) * ev.weights[key] / total_w * 10,
                     "A": sc.spec_text(ctx.by_name[a], key, compact=True), "nota A": sa,
                     "B": sc.spec_text(ctx.by_name[b], key, compact=True), "nota B": sb})
    df = pd.DataFrame(rows)
    wins_a, wins_b = int((df["pts"] > 0.05).sum()), int((df["pts"] < -0.05).sum())
    diff = float(ev.total[a] - ev.total[b])
    winner, loser = (a, b) if diff >= 0 else (b, a)
    plural = lambda k: f"melhor em {k} critério" + ("" if k == 1 else "s")  # noqa: E731
    stat_cards([
        (f"A: {ctx.short[a]}", fmt_score(ev.total[a]), plural(wins_a)),
        (f"B: {ctx.short[b]}", fmt_score(ev.total[b]), plural(wins_b)),
        ("Diferença", f"{fmt_score(abs(diff))} pts", f"a favor de {ctx.short[winner]}" if abs(diff) >= 0.05 else "empate"),
    ])
    shown = df[df["pts"].abs() > 0.05].sort_values("pts")
    if shown.empty:
        st.info("Os dois têm as mesmas notas em todos os critérios ativos.")
        return
    colors = [COLOR_A if v > 0 else COLOR_B for v in shown["pts"]]
    fig = go.Figure(go.Bar(
        x=shown["pts"], y=shown["Critério"], orientation="h", marker=dict(color=colors, line=dict(color=ui.color("paper"), width=2)),
        customdata=shown[["A", "B", "nota A", "nota B"]].values,
        hovertemplate="<b>%{y}</b><br>A: %{customdata[0]} → %{customdata[2]:.1f}<br>B: %{customdata[1]} → %{customdata[3]:.1f}"
                      "<br>Diferença no total: %{x:+.1f} pts<extra></extra>"))
    st.html(f'<div class="nd-legend"><span><i style="background:{COLOR_A}"></i>vantagem de A</span>'
            f'<span><i style="background:{COLOR_B}"></i>vantagem de B</span><span class="muted">em pontos no total de 100</span></div>')
    fig.update_layout(height=max(240, 30 * len(shown) + 60), margin=dict(l=10, r=20, t=10, b=30), showlegend=False,
                      xaxis=dict(zeroline=True, zerolinecolor=INK, gridcolor=GRID, ticksuffix=" pts"),
                      yaxis=dict(automargin=True))
    plot(fig, key="duel_chart")
    table = df.assign(**{"Vantagem": df["pts"].map(lambda v: f"A, +{fmt_score(v)} pts" if v > 0.05 else f"B, +{fmt_score(-v)} pts" if v < -0.05 else "empate"),
                         "nota A": df["nota A"].map(fmt_score), "nota B": df["nota B"].map(fmt_score)})
    st.dataframe(table[["Critério", "A", "nota A", "B", "nota B", "Vantagem"]], hide_index=True, width="stretch",
                 column_config={"A": st.column_config.TextColumn(f"A: {ctx.short[a]}", width="large"),
                                "B": st.column_config.TextColumn(f"B: {ctx.short[b]}", width="large"),
                                "nota A": st.column_config.TextColumn("Nota A"),
                                "nota B": st.column_config.TextColumn("Nota B")})


def page_weights(ctx) -> None:
    ss = st.session_state
    header("O que importa na sua compra",
           "De 0 (ignora o critério) a 10 (importância máxima). As mudanças valem na hora. O que for eliminatório, "
           "como um preço máximo, vai em <b>Requisitos mínimos</b>, no menu lateral.")
    weights = ss.weights
    total = sum(weights.values())
    shares = {g: sum(weights[k] for k in keys) / total * 100 if total else 0 for g, keys in sc.CRITERIA_GROUPS.items()}
    segments = "".join(
        f'<div title="{esc(g)}: {v:.0f}%" style="flex:{v:.3f} 0 0;background:{GROUP_COLORS[g]};'
        f'color:var(--color-{ui.text_on(GROUP_COLORS[g])})">{f"{v:.0f}%" if v >= 6 else ""}</div>'
        for g, v in shares.items() if v > 0)
    st.html(f'<div class="nd-share-t">Distribuição da importância por grupo</div><div class="nd-share">{segments}</div>'
            + group_legend(shares))

    current = matching_preset(weights)
    c1, c2, c3 = st.columns([1.4, 1, 1], vertical_alignment="bottom")
    c1.html(f'<div class="nd-current">Perfil atual<b>{esc(current or "Personalizado")}</b></div>')
    c2.button("Restaurar pesos padrão", icon=":material/restart_alt:", width="stretch", disabled=current == "Equilibrado",
              on_click=cb_reset_weights)
    with c3.popover("Salvar como perfil", icon=":material/bookmark_add:", width="stretch"):
        name = st.text_input("Nome do perfil", placeholder="Ex.: Trabalho remoto da Lu", key="new_preset_name").strip()
        if st.button("Salvar", type="primary", disabled=not name):
            if name in sc.PRESETS or name == CUSTOM_LABEL:
                st.error("Esse nome é reservado.")
            else:
                ss.custom_presets[name] = dict(weights)
                toast(f"Perfil “{name}” salvo.", ":material/bookmark_add:")
                st.rerun()
        if ss.custom_presets:
            st.divider()
            victim = st.selectbox("Excluir perfil personalizado", list(ss.custom_presets), key="del_preset")
            if st.button("Excluir", icon=":material/delete:"):
                del ss.custom_presets[victim]
                toast(f"Perfil “{victim}” excluído.", ":material/delete:")
                st.rerun()

    st.write("")
    columns = st.columns(3, gap="small")
    load = [0, 0, 0]
    for group, keys in sc.CRITERIA_GROUPS.items():
        target = load.index(min(load))
        load[target] += len(keys) + 1
        index = list(sc.CRITERIA_GROUPS).index(group) + 1
        with columns[target].container(key=f"wgroup_{index}"):
            st.html(f'<div class="nd-group-h"><span class="nd-swatch" style="background:var(--color-group-{index})"></span>'
                    f'{esc(group)}<span class="pct">{shares[group]:.0f}%</span></div>')
            for key in keys:
                c = sc.CRITERIA_BY_KEY[key]
                ss[f"w_{key}"] = int(round(weights[key]))
                st.slider(c.label, 0, 10, key=f"w_{key}", on_change=cb_weight, args=(key,), help=c.rule)

    with st.expander(f"Nota para dado ausente: {fmt_score(ss.missing_score)} de 10", icon=":material/help:"):
        ss["w__missing"] = float(ss.missing_score)
        st.slider("Nota atribuída quando a ficha não informa o dado", 0.0, 10.0, step=0.5, key="w__missing", on_change=cb_missing,
                  help="Padrão 4: levemente conservador, porque fabricantes costumam omitir números que não favorecem o produto.")
        st.caption("Vale para todo critério cuja ficha não informa o dado (marcado com ? em Comparar e Notas). "
                   "A página Ranking mostra quanto do peso de cada notebook está apoiado em dados conhecidos.")


def scores_heatmap(ctx) -> go.Figure:
    ev, names = ctx.ev, ctx.order
    keys = list(reversed(sc.CRITERION_KEYS))
    known_z, missing_z, text, hover = [], [], [], []
    for key in keys:
        known_row, missing_row, text_row, hover_row = [], [], [], []
        for n in names:
            manual, missing = bool(ev.manual.loc[n, key]), bool(pd.isna(ev.auto.loc[n, key]))
            value = float(ev.final.loc[n, key])
            gray = missing and not manual
            known_row.append(None if gray else value)
            missing_row.append(value if gray else None)
            text_row.append(fmt_score(value) + (" ✎" if manual else " ?" if gray else ""))
            origin = "nota manual" if manual else "dado ausente, nota padrão" if gray else (ev.notes.loc[n, key] or "regra automática")
            hover_row.append(f"{esc(sc.spec_text(ctx.by_name[n], key))}<br><i>{esc(origin)}</i>")
        known_z.append(known_row)
        missing_z.append(missing_row)
        text.append(text_row)
        hover.append(hover_row)
    # Quebra mais curta quanto mais colunas: em telas de 1366 px com o menu lateral aberto, cada coluna tem ~80 px (e ~55 px com zoom de 125%).
    x = ["<br>".join(wrap_label(ctx.short[n], max(8, min(16, 64 // max(len(names), 1))))) for n in names]
    y = [sc.CRITERIA_BY_KEY[k].label + (" (peso 0)" if ev.weights[k] == 0 else "") for k in keys]
    common = dict(x=x, y=y, text=text, customdata=hover, texttemplate="%{text}", textfont=dict(size=12, color=INK),
                  xgap=2, ygap=2, hovertemplate="<b>%{y}</b><br>%{x}<br>%{customdata}<br>Nota: <b>%{z:.1f}</b><extra></extra>")
    fig = go.Figure()
    fig.add_heatmap(z=known_z, zmin=0, zmax=10, colorscale=[[0, ui.color("score-low")], [0.5, ui.color("score-mid")], [1, ui.color("score-high")]],
                    showscale=False, **common)  # a legenda é a régua de score_key(), igual à da página Comparar
    fig.add_heatmap(z=missing_z, zmin=0, zmax=10, colorscale=[[0, MISSING_BG], [1, MISSING_BG]], showscale=False, **common)
    fig.update_layout(height=27 * len(keys) + 150, margin=dict(l=10, r=10, t=10, b=10),
                      xaxis=dict(side="top", tickangle=0, automargin=True, tickfont=dict(size=11)), yaxis=dict(automargin=True))
    return fig


def wrap_label(text: str, width: int) -> list[str]:
    lines, line = [], ""
    words = []
    for word in text.split():  # códigos longos (X1605VA-MB763W) quebram nos hífens
        while len(word) > width and "-" in word[1:]:
            cut = word.rfind("-", 1, width) if word.rfind("-", 1, width) > 0 else word.find("-", 1)
            words.append(word[:cut + 1])
            word = word[cut + 1:]
        words.append(word)
    for word in words:
        if line and len(line) + len(word) + 1 > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return lines + ([line] if line else [])


def criterion_option(key: str) -> str:
    c = sc.CRITERIA_BY_KEY[key]
    return c.label if sc.norm(c.group) == sc.norm(c.label) else f"{c.label} ({c.group})"


def page_scores(ctx) -> None:
    ss = st.session_state
    header("Como cada característica foi avaliada",
           "Notas de 0 a 10 em escala absoluta, com regras explícitas. Passe o mouse (ou toque) sobre uma célula para ver "
           "a especificação e a origem da nota; ajuste o que discordar logo abaixo.")
    if not ctx.rows:
        st.info("Escolha ao menos um notebook em Notebooks em análise, no menu lateral.")
        return
    score_key()
    plot(scores_heatmap(ctx), key="scores_heatmap")
    st.caption("✎ marca nota manual. ? marca dado ausente, que recebe a nota padrão. "
               "Critérios com peso 0 aparecem, mas não entram no ranking.")

    st.subheader("Revisar ou ajustar um critério")
    key = st.selectbox("Critério", sc.CRITERION_KEYS, key="score_crit",
                       format_func=criterion_option)
    crit = sc.CRITERIA_BY_KEY[key]
    callout(f"<b>Regra:</b> {esc(crit.rule)}", "info")
    ev = ctx.ev
    data = []
    for name in ctx.order:
        auto = ev.auto.loc[name, key]
        data.append({
            "Notebook": ctx.short[name], "_name": name,
            "Especificação": sc.spec_text(ctx.by_name[name], key),
            "Automática": "N/D" if pd.isna(auto) else fmt_score(auto),
            "Sua nota": fmt_score(ev.final.loc[name, key]),
            "Origem": "manual" if ev.manual.loc[name, key] else "dado ausente" if pd.isna(auto) else (ev.notes.loc[name, key] or "regra"),
        })
    frame = pd.DataFrame(data)
    form = st.form(f"form_scores_{key}_{ss.epoch}", border=False)
    edited = form.data_editor(
        frame, hide_index=True, width="stretch", key=f"ed_scores_{key}_{ss.epoch}",
        column_order=["Notebook", "Especificação", "Automática", "Sua nota", "Origem"],
        disabled=["Notebook", "Especificação", "Automática", "Origem"],
        column_config={
            "Especificação": st.column_config.TextColumn(width="large"),
            "Automática": st.column_config.TextColumn(help="Nota calculada pela regra. N/D = dado ausente, que recebe a nota padrão."),
            "Sua nota": st.column_config.TextColumn(validate=r"^\s*(10([,.]0+)?|\d([,.]\d+)?)\s*$",
                                                  help="Dê dois cliques para editar (0 a 10, vírgula decimal) e depois clique em Aplicar notas."),
        })
    apply = form.form_submit_button("Aplicar notas", type="primary", icon=":material/check:")
    n_manual = sum(len(v) for v in ss.overrides.values())
    b2, b3 = st.columns(2)
    if apply:
        changed = 0
        for idx, r in edited.iterrows():
            if str(r["Sua nota"] or "").strip() == frame.loc[idx, "Sua nota"]:
                continue  # inalterada: a nota exibida é arredondada e não deve virar nota manual
            name, text = r["_name"], str(r["Sua nota"] or "").strip().replace(",", ".")
            try:
                value = min(10.0, max(0.0, float(text)))
            except ValueError:
                continue
            base = ss.missing_score if pd.isna(ev.auto.loc[name, key]) else float(ev.auto.loc[name, key])
            item = ss.overrides.setdefault(name, {})
            if abs(float(value) - base) < 0.05:
                changed += item.pop(key, None) is not None
            elif abs(item.get(key, -1) - float(value)) >= 1e-9:
                item[key] = round(float(value), 2)
                changed += 1
            if not item:
                ss.overrides.pop(name, None)
        ss.epoch += 1
        toast(f"{changed} nota(s) atualizada(s)." if changed else "Nenhuma nota mudou.", ":material/grading:")
        st.rerun()
    if b2.button("Restaurar automáticas deste critério", icon=":material/undo:", width="stretch",
                 disabled=not any(key in v for v in ss.overrides.values())):
        for name in list(ss.overrides):
            ss.overrides[name].pop(key, None)
            if not ss.overrides[name]:
                del ss.overrides[name]
        ss.epoch += 1
        st.rerun()
    label_all = ("Nenhuma nota manual" if not n_manual else
                 "Restaurar a nota manual" if n_manual == 1 else f"Restaurar as {n_manual} notas manuais")
    if b3.button(label_all, icon=":material/restart_alt:", width="stretch", disabled=not n_manual):
        ss.overrides = {}
        ss.epoch += 1
        st.rerun()


def render_contrib_chart(ctx, height_per_item: int = 48) -> None:
    groups = ctx.ev.group_contrib()
    shown = [g for g in sc.CRITERIA_GROUPS if g in groups.columns and groups[g].abs().sum() > 0]
    st.html(group_legend(shown))
    order = list(reversed(ctx.order))
    rank = ctx.rank.set_index("Notebook")
    labels = ["<br>".join(wrap_label(("✕ " if not rank.loc[n, "Atende"] else "") + ctx.short[n], 18)) for n in order]
    fig = go.Figure()
    for group in shown:
        fig.add_bar(x=[groups.loc[n, group] for n in order], y=labels, orientation="h", name=group,
                    marker=dict(color=GROUP_COLORS[group], line=dict(color=ui.color("paper"), width=2)),
                    hovertemplate=f"<b>%{{y}}</b><br>{group}: %{{x:.1f}} pts<extra></extra>")
    totals = [ctx.ev.total[n] for n in order]
    fig.add_scatter(x=totals, y=labels, mode="text", text=[fmt_score(t) for t in totals], textposition="middle right",
                    textfont=dict(size=13, color=INK, family=ui.font("outlier")), showlegend=False, hoverinfo="skip")
    fig.update_layout(barmode="stack", height=max(200, height_per_item * len(order) + 60), margin=dict(l=10, r=10, t=10, b=10),
                      showlegend=False,
                      xaxis=dict(range=[0, max(100, max(totals) + 8)], gridcolor=GRID, ticksuffix="", title=None),
                      yaxis=dict(automargin=True))
    plot(fig, key="contrib_chart")


def page_ranking(ctx) -> None:
    ss = st.session_state
    header("Resultado da sua ponderação",
           f"Perfil de pesos: <b>{esc(matching_preset(ss.weights) or 'personalizado')}</b>. A nota de 0 a 100 é a média das notas "
           "ponderada pelos pesos. Quem não atende aos requisitos fica no fim, marcado com ✕.")
    rank = ctx.rank
    if rank.empty:
        st.info("Escolha ao menos um notebook em Notebooks em análise, no menu lateral.")
        return
    eligible = rank[rank["Atende"]]
    podium = eligible.head(3) if not eligible.empty else rank.head(3)
    if eligible.empty:
        callout("<b>Nenhum notebook atende a todos os requisitos.</b> O pódio abaixo ignora os requisitos; revise-os no menu lateral.", "warn")
    cards = []
    medals = ["1º lugar", "2º lugar", "3º lugar"]
    for i, (_, r) in enumerate(podium.iterrows()):
        name = r["Notebook"]
        good, bad = sc.strengths_weaknesses(ctx.ev, name, 2)
        price = sc.fmt_brl(r["Preço"]) if pd.notna(r["Preço"]) else "não informado"
        meta = (f'<dl class="nd-meta"><div><dt>Preço</dt><dd>{esc(price)}</dd></div>'
                f'<div><dt>Nota técnica</dt><dd>{fmt_score(r["Nota técnica"])}</dd></div>'
                f'<div><dt>Dados conhecidos</dt><dd>{r["Dados conhecidos"]}%</dd></div></dl>')
        cards.append(
            f'<div class="nd-pod{" first" if i == 0 else ""}"><div class="pos">{medals[i]}</div>'
            f'<div class="name">{esc(ctx.short[name])}</div><div class="cfg">{esc(config_of(ctx.by_name[name]))}</div>'
            f'<div class="sc">{fmt_score(r["Nota"])} <span>de 100</span></div>{meta}'
            + '<div class="nd-chips">' + "".join(chip("+ " + g, "good") for g in good)
            + "".join(chip("− " + b, "bad") for b in bad) + "</div></div>")
    rest = f'<div class="nd-rest">{"".join(cards[1:])}</div>' if len(cards) > 1 else ""
    st.html(f'<div class="nd-podium">{cards[0]}{rest}</div>')

    notes = []
    if len(eligible) > 1:
        margin = float(eligible.iloc[0]["Nota"] - eligible.iloc[1]["Nota"])
        if margin < 2:
            notes.append(("warn", f"<b>Empate técnico:</b> só {fmt_score(margin)} ponto(s) separam os dois primeiros. "
                                  "Para desempatar, use preço, garantia, reputação do vendedor e o Duelo, na página Comparar."))
    if not rank["Preço"].notna().any():
        notes.append(("info", "<b>Sem preços cadastrados:</b> o critério Preço dá a mesma nota a todos. "
                              "A coluna <b>Nota técnica</b> já desconsidera o preço."))
    low = rank[rank["Dados conhecidos"] < 85]
    if not low.empty:
        verb = "tem" if len(low) == 1 else "têm"
        notes.append(("info", f"<b>Ficha incompleta:</b> {', '.join(esc(ctx.short[n]) for n in low['Notebook'])} "
                              f"{verb} parte relevante do peso apoiada em dados ausentes (nota padrão)."))
    for kind, text in notes:
        callout(text, kind)

    st.subheader("De onde vem cada nota")
    st.caption("Cada barra soma os pontos que cada grupo de critérios rende ao total (peso × nota).")
    render_contrib_chart(ctx)

    st.subheader("Tabela completa")
    st.html(ranking_table_html(ctx))
    table = rank.copy()
    table["Notebook"] = table["Notebook"].map(ctx.short)
    table["Situação"] = table["Atende"].map({True: "Atende", False: "Não atende"})
    table["Preço"] = table["Preço"].map(lambda v: sc.fmt_brl(v) if pd.notna(v) else "")
    for col in ("Nota", "Nota técnica"):
        table[col] = table[col].map(fmt_score)
    st.download_button("Baixar ranking (CSV)", table.drop(columns=["Atende"]).to_csv(index=False, sep=";").encode("utf-8-sig"),
                       "ranking_notebooks.csv", "text/csv", icon=":material/download:")

    st.subheader("A decisão é robusta?")
    presets = all_presets()
    positions = sc.preset_positions(ctx.rows, presets, ss.overrides, ss.missing_score, ss.requirements)
    leader = leader_info(ctx)
    if leader:
        wins = int((positions.loc[leader["name"]] == 1).sum())
        kind = "good" if wins >= len(presets) * 0.7 else "warn"
        callout(f"<b>{esc(ctx.short[leader['name']])}</b> fica em 1º lugar em <b>{wins} de {len(presets)}</b> perfis de pesos. "
                + ("Escolha consistente: o resultado não depende de um ajuste fino dos pesos." if kind == "good"
                   else "O vencedor muda conforme o perfil: vale pensar bem no que pesa mais para você."), kind)
    stable = bool((positions.nunique(axis=1) == 1).all())
    if stable:
        st.caption(f"A ordem do ranking é a mesma nos {positions.shape[1]} perfis prontos, mantendo seus requisitos e notas manuais.")
    else:
        st.html(robustness_html(ctx, positions))
        st.caption("Quantas vezes cada notebook fica em 1º e a faixa de posições que ocupa nos perfis prontos, "
                   "mantendo seus requisitos e notas manuais.")
    with st.expander("Ver a posição em cada perfil", icon=":material/table_chart:"):
        st.html(robustness_html(ctx, positions, detail=True))

    st.subheader("Custo-benefício")
    priced = rank[rank["Preço"].notna() & (rank["Preço"] > 0)]
    if len(priced) < 2:
        callout("Cadastre o preço de pelo menos dois notebooks para ver a relação entre nota técnica e preço.", "info")
        st.page_link(PAGES["items"], label="Cadastrar preços em Equipamentos", icon=":material/sell:")
    else:
        render_value_chart(ctx, priced)


def ranking_table_html(ctx) -> str:
    """Ranking completo como tabela de régua (decimais com vírgula; colunas vazias somem)."""
    rank = ctx.rank
    has_price = rank["Preço"].notna().any()
    has_fail = not rank["Atende"].all()
    head = ["#", "Notebook", "Nota", "Nota técnica"] + (["Preço"] if has_price else []) + ["Dados conhecidos"] \
        + (["Requisitos"] if has_fail else [])
    tips = {"Nota técnica": "Mesma conta, sem o critério Preço.",
            "Dados conhecidos": "Parcela do peso apoiada em dados informados ou notas manuais."}
    ths = "".join((f'<th scope="col" title="{tips[h]}">' if h in tips else '<th scope="col">') + f"{h}</th>" for h in head)
    body = []
    for _, r in rank.iterrows():
        name = r["Notebook"]
        cells = [f'<td class="num">{r["Posição"]}º</td>',
                 f'<th scope="row">{"✕ " if not r["Atende"] else ""}{esc(ctx.short[name])}<span class="sub">{esc(config_of(ctx.by_name[name]))}</span></th>',
                 f'<td class="num score"><span class="bar"><i style="width:{max(0.0, min(100.0, float(r["Nota"]))):.1f}%"></i></span>'
                 f'{fmt_score(r["Nota"])}</td>',
                 f'<td class="num">{fmt_score(r["Nota técnica"])}</td>']
        if has_price:
            cells.append(f'<td class="num">{esc(sc.fmt_brl(r["Preço"])) if pd.notna(r["Preço"]) else "N/D"}</td>')
        cells.append(f'<td class="num">{r["Dados conhecidos"]}%</td>')
        if has_fail:
            cells.append(f'<td>{"atende" if r["Atende"] else esc("não atende: " + r["Pendências"])}</td>')
        body.append(f'<tr class="{"" if r["Atende"] else "out"}">{"".join(cells)}</tr>')
    return (f'<div class="nd-table-wrap short"><table class="nd-rt"><thead><tr>{ths}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def robustness_html(ctx, positions: pd.DataFrame, detail: bool = False) -> str:
    """Resumo (vitórias e faixa de posições) ou, com detail, a posição em cada perfil pronto, o 1º lugar em ferrugem."""
    presets = list(positions.columns)
    head = ["Notebook"] + (presets if detail else ["1º lugar em", "Melhor posição", "Pior posição"])
    body = []
    for name in ctx.order:
        row = positions.loc[name]
        if detail:
            cells = "".join(f'<td class="num{" win" if v == 1 else ""}">{int(v)}º</td>' for v in row)
        else:
            cells = (f'<td class="num">{int((row == 1).sum())} de {len(presets)}</td>'
                     f'<td class="num">{int(row.min())}º</td><td class="num">{int(row.max())}º</td>')
        body.append(f'<tr><th scope="row">{esc(ctx.short[name])}</th>{cells}</tr>')
    ths = "".join(f'<th scope="col">{esc(h)}</th>' for h in head)
    return (f'<div class="nd-table-wrap short"><table class="nd-rt{" nd-robust" if detail else ""}"><thead><tr>{ths}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def render_value_chart(ctx, priced: pd.DataFrame) -> None:
    pts = priced.sort_values("Preço")
    frontier, best = [], -1.0
    for _, r in pts.iterrows():
        if r["Nota técnica"] > best + 1e-9:
            frontier.append(r["Notebook"])
            best = r["Nota técnica"]
    on = pts["Notebook"].isin(frontier)
    fig = go.Figure()
    fr = pts[on]
    fig.add_scatter(x=fr["Preço"], y=fr["Nota técnica"], mode="lines", line=dict(color=ui.color("accent"), width=2),
                    hoverinfo="skip", showlegend=False)
    for flag, name, color in ((True, "Melhor opção para o preço", ui.color("accent")), (False, "Existe opção melhor e mais barata", MUTED)):
        sub = pts[on == flag]
        if sub.empty:
            continue
        fig.add_scatter(x=sub["Preço"], y=sub["Nota técnica"], mode="markers+text", name=name,
                        text=[ctx.short[n] for n in sub["Notebook"]], textposition="top center", textfont=dict(size=12, color=INK_2),
                        marker=dict(size=13, color=color, line=dict(color=PLATE, width=2)),
                        customdata=[[sc.fmt_brl(p), t / (p / 1000)] for p, t in zip(sub["Preço"], sub["Nota técnica"])],
                        hovertemplate="<b>%{text}</b><br>%{customdata[0]}<br>Nota técnica %{y:.1f}"
                                      "<br>%{customdata[1]:.2f} pts por R$ 1.000<extra></extra>")
    span_x = float(pts["Preço"].max() - pts["Preço"].min()) or float(pts["Preço"].max()) * 0.1
    span_y = float(pts["Nota técnica"].max() - pts["Nota técnica"].min()) or 5.0
    fig.update_layout(height=460, margin=dict(l=10, r=10, t=30, b=10), legend=dict(orientation="h", y=-0.2, x=0),
                      xaxis=dict(title="Preço (R$)", gridcolor=GRID, tickprefix="R$ ", separatethousands=True, automargin=True,
                                 range=[pts["Preço"].min() - span_x * 0.18, pts["Preço"].max() + span_x * 0.18]),
                      yaxis=dict(title="Nota técnica (sem preço)", gridcolor=GRID, automargin=True,
                                 range=[pts["Nota técnica"].min() - span_y * 0.15, pts["Nota técnica"].max() + span_y * 0.2]))
    plot(fig, key="value_chart")
    st.caption("A linha liga as opções que nenhum outro notebook supera sendo mais barato (fronteira de Pareto). "
               "Fora dela, há alternativa melhor por menos.")


def known(value) -> str:
    return "" if sc.is_unknown(value) else fmt_value(value)


def with_unit(value, unit: str) -> str:
    return "N/D" if sc.is_unknown(value) else f"{fmt_value(value)} {unit}"


def page_summary(ctx) -> None:
    header("Cada notebook em um cartão",
           "Na ordem do ranking atual. Pontos fortes e fracos comparam cada notebook com os demais em análise, "
           "considerando o peso de cada critério.")
    if not ctx.rows:
        st.info("Escolha ao menos um notebook em Notebooks em análise, no menu lateral.")
        return
    rank = ctx.rank.set_index("Notebook")
    cards = []
    for name in ctx.order:
        row, r = ctx.by_name[name], rank.loc[name]
        good, bad = sc.strengths_weaknesses(ctx.ev, name)
        summary = row.get("Resumo")
        if sc.is_unknown(summary):
            hi, lo = row.get("Destaques objetivos"), row.get("Limitações / ressalvas")
            summary = " ".join(x for x in (None if sc.is_unknown(hi) else f"{hi}.", None if sc.is_unknown(lo) else f"Atenção: {lo}.") if x) \
                or "Sem resumo cadastrado."
        ram = sc.number_field(row, "RAM instalada (GB)")
        ssd = sc.number_field(row, "SSD instalado (GB)")
        price = sc.fmt_brl(r["Preço"]) if pd.notna(r["Preço"]) else "não informado"
        specs = [
            ("Preço", price), ("Dados conhecidos", f'{r["Dados conhecidos"]}%'),
            ("CPU", known(row.get("CPU")) or "N/D"), ("GPU", known(row.get("GPU")) or "N/D"),
            ("RAM", f"{fmt_value(ram)} GB {row.get('Tipo RAM', '')}".strip() if ram else "N/D"),
            ("SSD", (f"{fmt_value(ssd / 1024)} TB" if ssd and ssd >= 1000 else f"{fmt_value(ssd)} GB") if ssd else "N/D"),
            ("Tela", " ".join(x for x in (with_unit(row.get("Tela (pol.)"), "pol."), known(row.get("Proporção")),
                                          known(row.get("Painel"))) if x)),
            ("Bateria", with_unit(row.get("Bateria (Wh)"), "Wh")), ("Peso", with_unit(row.get("Peso (kg)"), "kg")),
        ]
        links = [(lbl, safe_url(row.get(col))) for lbl, col in (("Ver anúncio", "Link do anúncio"), ("Ver ficha técnica", "Fonte técnica principal"))]
        cards.append(
            f'<div class="nd-card{"" if r["Atende"] else " out"}"><div class="nd-card-head"><div class="nd-rank">{r["Posição"]}º</div>'
            f'<div><div class="nd-card-title">{esc(ctx.short[name])}</div><div class="nd-card-sub">{esc(config_of(ctx.by_name[name]))}</div></div>'
            f'<div class="nd-score">{fmt_score(r["Nota"])}<small>de 100</small></div></div>'
            + (f'<div>{status_chip(False, r["Pendências"])}</div>' if not r["Atende"] else "") +
            f'<p>{esc(str(summary))}</p>'
            '<dl class="nd-specs">' + "".join(f'<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>' for k, v in specs) + "</dl>"
            '<div class="nd-pc"><div class="pro"><div class="h">Pontos fortes</div><ul>'
            + ("".join(f"<li>{esc(g)}</li>" for g in good) or "<li>—</li>") + '</ul></div><div class="con"><div class="h">Pontos fracos</div><ul>'
            + ("".join(f"<li>{esc(b)}</li>" for b in bad) or "<li>—</li>") + "</ul></div></div>"
            + ('<div class="nd-links">' + "".join(f'<a href="{esc(u)}" target="_blank" rel="noopener">{lbl}</a>' for lbl, u in links if u) + "</div>"
               if any(u for _, u in links) else "")
            + "</div>")
    st.html(f'<div class="nd-cards">{"".join(cards)}</div>')
    with st.expander("Como interpretar", icon=":material/info:"):
        st.markdown(
            "1. **Requisitos mínimos** eliminam opções incompatíveis.\n"
            "2. **Pesos** representam suas prioridades; **notas** medem cada característica em escala absoluta.\n"
            "3. **Dados conhecidos** mostra quanto do peso está apoiado em informação real, e não na nota padrão de dado ausente.\n"
            "4. O ranking organiza a decisão, mas não substitui preço atualizado, garantia, reputação do vendedor e a leitura do anúncio.")


# ---------------------------------------------------------------------------
# Equipamentos
# ---------------------------------------------------------------------------
def save_item(original: str | None) -> None:
    """Callback do formulário: valida e grava o item (novo ou editado)."""
    ss = st.session_state
    prefix = ss.get("_form_prefix", "")
    parsed = {}
    for col in SPEC_COLUMNS:
        text = str(ss.get(f"{prefix}{col}", "")).strip()
        if not text:
            parsed[col] = "N/D"
        elif col in NUMERIC_FIELDS:
            number = sc.parse_number(text, money=(col == PRICE_COL))
            parsed[col] = (int(number) if float(number).is_integer() else number) if number is not None else text
        else:
            parsed[col] = text
    if sc.is_unknown(parsed.get("GPU")):
        parsed["GPU"] = sc.resolved_gpu(parsed)
    new_name = str(parsed[MODEL_COL]).strip()
    if sc.is_unknown(new_name):
        ss.form_error = "Preencha **Modelo / configuração**: é o identificador do notebook."
        return
    names = [str(r[MODEL_COL]) for r in ss.inventory]
    if new_name in names and new_name != original:
        ss.form_error = "Já existe um notebook com esse Modelo / configuração."
        return
    ss.form_error = None
    item = sc.normalize_item(parsed, SPEC_COLUMNS)
    if original and original in names:
        old = ss.inventory[names.index(original)]
        ss.inventory[names.index(original)] = item
        kept = {}
        for key, value in ss.overrides.pop(original, {}).items():
            if all(sc.norm(old.get(src)) == sc.norm(item.get(src)) for src in sc.CRITERIA_BY_KEY[key].sources):
                kept[key] = value  # nota manual só sobrevive se a especificação de origem não mudou
        if kept:
            ss.overrides[new_name] = kept
        if original in ss.excluded:
            ss.excluded = (ss.excluded - {original}) | {new_name}
        toast(f"“{new_name}” atualizado.")
    else:
        ss.inventory.append(item)
        toast(f"“{new_name}” cadastrado.")
    ss.edit_choice = new_name
    ss.epoch += 1


def page_items(ctx) -> None:
    ss = st.session_state
    header("Cadastro de notebooks",
           "Cadastre, edite, atualize preços e faça backup. Campos vazios viram N/D; números aceitam vírgula decimal.")
    t_list, t_prices, t_form, t_backup = st.tabs([":material/list: Cadastrados", ":material/sell: Preços",
                                                  ":material/edit: Cadastrar / editar", ":material/save: Backup"])
    with t_list:
        names = [str(r[MODEL_COL]) for r in ctx.inventory]
        overview = pd.DataFrame([{
            "Em análise": str(r[MODEL_COL]) not in ss.excluded,
            "Notebook": ctx.short[str(r[MODEL_COL])], "Configuração": config_of(r),
            "Preço (R$)": sc.fmt_num(sc.number_field(r, PRICE_COL), 2) if sc.number_field(r, PRICE_COL) else "",
            "CPU": "" if sc.is_unknown(r.get("CPU")) else str(r.get("CPU")),
            **{label: sc.number_field(r, field) for label, field in editing.TABLE_NUMBERS.items()},
        } for r in ctx.inventory])
        key = f"ed_items_{ss.epoch}"
        st.data_editor(
            overview, hide_index=True, width="stretch", key=key, num_rows="delete",
            on_change=cb_items_table, args=(names, key), disabled=["Notebook", "Configuração"],
            column_config={
                "Em análise": st.column_config.CheckboxColumn(help="Marque ou desmarque quem entra nas análises."),
                "Notebook": st.column_config.TextColumn(pinned=True),
                "Configuração": st.column_config.TextColumn(help="Montada a partir de CPU, RAM, SSD e GPU dedicada cadastradas."),
                "Preço (R$)": st.column_config.TextColumn(help="Ex.: 3.499,90 ou 3499. Vazio = sem preço."),
                "CPU": st.column_config.TextColumn(help="Ex.: Intel Core i5-1335U."),
                "PassMark multi": st.column_config.NumberColumn(format="%d", min_value=0, step=1,
                                                                help=FIELD_HELP["CPU PassMark (multi)"]),
                "PassMark single": st.column_config.NumberColumn(format="%d", min_value=0, step=1,
                                                                 help=FIELD_HELP["CPU PassMark (single)"]),
                "RAM (GB)": st.column_config.NumberColumn(format="%d", min_value=0, step=1),
                "SSD (GB)": st.column_config.NumberColumn(format="%d", min_value=0, step=1),
                "Tela (pol.)": st.column_config.NumberColumn(format="%.1f", min_value=0),
                "Peso (kg)": st.column_config.NumberColumn(format="%.2f", min_value=0),
            })
        st.caption("Dê dois cliques numa célula para editar; a mudança vale na hora. Para remover, marque a linha pela "
                   "borda esquerda e use a lixeira no canto da tabela. Demais campos e o nome: aba Cadastrar / editar.")
        if ss.get("table_error"):
            st.error(ss.table_error)
        pending = [n for n in ss.get("pending_removal", []) if n in ctx.by_name]
        if pending:
            listed = ", ".join(f"“{ctx.short[n]}”" for n in pending)
            callout(f"<b>Remover {esc(listed)}?</b> Não dá para desfazer, exceto restaurando um backup.", "warn")
            c1, c2, _ = st.columns([1, 1, 3])
            c1.button("Remover", type="primary", icon=":material/delete:", on_click=cb_confirm_removal, args=(ctx.short,),
                      key="confirm_removal")
            c2.button("Cancelar", on_click=cb_cancel_removal, key="cancel_removal")

    with t_prices:
        st.caption("Atualize preços e links de uma vez. O preço é o único critério relativo: a opção mais barata recebe 10.")
        frame = pd.DataFrame([{"_name": str(r[MODEL_COL]), "Notebook": ctx.short[str(r[MODEL_COL])],
                               "Preço (R$)": sc.fmt_num(sc.number_field(r, PRICE_COL), 2) if sc.number_field(r, PRICE_COL) else "",
                               "Link do anúncio": safe_url(r.get("Link do anúncio")) or ""} for r in ctx.inventory])
        form = st.form(f"form_prices_{ss.epoch}", border=False)
        edited = form.data_editor(frame, hide_index=True, width="stretch", key=f"ed_prices_{ss.epoch}",
                                column_order=["Notebook", "Preço (R$)", "Link do anúncio"], disabled=["Notebook"],
                                column_config={
                                    "Preço (R$)": st.column_config.TextColumn(help="Ex.: 3.499,90 ou 3499. Vazio = sem preço."),
                                    "Link do anúncio": st.column_config.LinkColumn(width="large", validate=r"^https?://.*",
                                                                                   display_text=r"https?://(?:www\.)?([^/]+)"),
                                })
        if form.form_submit_button("Salvar preços e links", type="primary", icon=":material/check:"):
            by_name = {str(r[MODEL_COL]): r for r in ss.inventory}
            invalid = []
            for _, r in edited.iterrows():
                item = by_name.get(r["_name"])
                if item is None:
                    continue
                text = str(r["Preço (R$)"] or "").strip()
                price = sc.parse_number(text, money=True) if text else None
                if text and not price:
                    invalid.append(r["Notebook"])
                    continue
                item[PRICE_COL] = "N/D" if not price else (int(price) if float(price).is_integer() else round(price, 2))
                link = str(r["Link do anúncio"] or "").strip()
                item["Link do anúncio"] = link if safe_url(link) else "N/D"
            if invalid:
                st.error("Preço não reconhecido em: " + ", ".join(invalid) + ". Use, por exemplo, 3.499,90.")
            else:
                ss.epoch += 1
                toast("Preços e links salvos.", ":material/sell:")
                st.rerun()

    with t_form:
        new_blank, new_copy = "Novo (em branco)", "Novo a partir de outro"
        options = [new_blank, new_copy] + ctx.all_names
        if ss.get("edit_choice") not in options:
            ss.edit_choice = new_blank
        c1, c2 = st.columns(2)
        choice = c1.selectbox("O que deseja fazer?", options, key="edit_choice",
                              format_func=lambda n: n if n in (new_blank, new_copy) else f"Editar: {ctx.short.get(n, n)}")
        base_name = None
        if choice == new_copy:
            base_name = c2.selectbox("Copiar dados de", ctx.all_names, format_func=lambda n: ctx.short[n], key="copy_from")
        elif choice != new_blank:
            base_name = choice
        base = ctx.by_name.get(base_name) if base_name else None
        original = choice if choice not in (new_blank, new_copy) else None
        prefix = f"f_{ss.epoch}_{hashlib.md5(f'{choice}|{base_name}'.encode()).hexdigest()[:8]}_"
        ss._form_prefix = prefix
        if ss.get("form_error"):
            st.error(ss.form_error)
        st.caption("Dica: **GPU** é o campo usado na pontuação; se ficar vazio, usa a dedicada (se houver) ou a integrada. "
                   "Informe o **PassMark** da CPU (cpubenchmark.net) para uma nota de processador precisa.")
        with st.form(f"item_form_{prefix}", border=False):
            for group, cols in GROUPS.items():
                with st.expander(group, expanded=group in {"Identificação", "Compra", "Processador e gráficos"}):
                    grid = st.columns(2)
                    for i, col in enumerate(cols):
                        value = "" if base is None else form_value(base.get(col, "N/D"))
                        if base is not None and col == MODEL_COL and choice == new_copy:
                            value = f"{value} (cópia)"
                        target = st if col in LONG_TEXT_FIELDS else grid[i % 2]
                        if col in LONG_TEXT_FIELDS:
                            target.text_area(col, value=value, key=f"{prefix}{col}", help=FIELD_HELP.get(col), height=90)
                        else:
                            target.text_input(FIELD_LABELS.get(col, col), value=value, key=f"{prefix}{col}", help=FIELD_HELP.get(col))
            st.form_submit_button("Salvar notebook", type="primary", icon=":material/save:", width="stretch",
                                  on_click=save_item, args=(original,))

    with t_backup:
        st.markdown("**Backup completo:** notebooks, pesos, perfis, requisitos e notas manuais.")
        payload = json.dumps(storage.to_backup(current_state()), ensure_ascii=False, indent=1)
        st.download_button("Baixar backup (JSON)", payload.encode("utf-8"), "notedalu_backup.json", "application/json",
                           icon=":material/download:")
        uploaded = st.file_uploader("Restaurar backup", type=["json"], help="Aceita também o backup antigo (só a lista de notebooks).")
        if uploaded is not None:
            try:
                state = storage.parse_backup(json.load(uploaded))
                n_items = len(state["inventory"])
                st.info(f"Arquivo válido: {n_items} notebook(s)" + (" e configurações de decisão." if len(state) > 1 else "."))
                if st.button("Substituir dados atuais pelo backup", type="primary", icon=":material/upload:"):
                    merged = {**current_state(), **state}
                    if len(state) == 1:  # formato antigo: notas manuais não se aplicam aos novos itens
                        merged["overrides"] = {}
                    apply_state(merged)
                    toast("Backup restaurado.", ":material/upload:")
                    st.rerun()
            except (ValueError, UnicodeDecodeError) as exc:
                st.error(f"Não foi possível ler o arquivo: {exc}")
        st.divider()
        st.markdown("**Recomeçar do zero:** volta à base original de notebooks e às configurações padrão.")
        sure = st.checkbox("Entendo que cadastros, pesos e notas manuais atuais serão descartados.", key="confirm_reset")
        st.button("Restaurar dados originais", disabled=not sure, icon=":material/restart_alt:", on_click=cb_reset_data)
        if storage.data_file() is None:
            st.caption("A persistência em disco está desligada (NOTEDALU_PERSIST=0): faça backup para não perder alterações.")
        else:
            st.caption(f"Os dados também são salvos automaticamente em `{storage.data_file()}` no servidor. "
                       "Em hospedagens com disco efêmero (ex.: Railway sem volume), um redeploy apaga esse arquivo. Mantenha um backup.")


# ---------------------------------------------------------------------------
# Execução
# ---------------------------------------------------------------------------
init_state()
for _icon, _message in st.session_state.pop("toasts", []):
    st.toast(_message, icon=_icon)
inject_css()
CTX = build_context()

PAGES = {
    # A página padrão é servida em "/" (o Streamlit ignora o url_path dela); "/inicio" é a rota oculta abaixo.
    "home": st.Page(lambda: page_home(CTX), title="Início", icon=":material/home:", default=True),
    "compare": st.Page(lambda: page_compare(CTX), title="Comparar", icon=":material/compare_arrows:", url_path="comparar"),
    "weights": st.Page(lambda: page_weights(CTX), title="Pesos", icon=":material/tune:", url_path="pesos"),
    "scores": st.Page(lambda: page_scores(CTX), title="Notas", icon=":material/grading:", url_path="notas"),
    "ranking": st.Page(lambda: page_ranking(CTX), title="Ranking", icon=":material/leaderboard:", url_path="ranking"),
    "summary": st.Page(lambda: page_summary(CTX), title="Resumo", icon=":material/description:", url_path="resumo"),
    "items": st.Page(lambda: page_items(CTX), title="Equipamentos", icon=":material/laptop:", url_path="equipamentos"),
}
LEGACY_PAGES = {"comparativo": "compare", "pesos": "weights", "notas": "scores", "ranking": "ranking",
                "itens": "items", "resumo": "summary", "inicio": "home"}

# "/inicio" (links antigos e favoritos) leva à página inicial, sem aparecer na navegação.
HOME_ALIAS = st.Page(lambda: st.switch_page(PAGES["home"]), title="Início", url_path="inicio", visibility="hidden")

render_sidebar(CTX)
navigation = st.navigation(list(PAGES.values()) + [HOME_ALIAS], position="top")
legacy = st.query_params.get("page")
if legacy in LEGACY_PAGES:
    del st.query_params["page"]
    st.switch_page(PAGES[LEGACY_PAGES[legacy]])
try:
    navigation.run()
finally:
    autosave()
