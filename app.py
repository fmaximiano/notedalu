"""Note da Lu — comparador racional de notebooks (interface Streamlit sobre o modelo de decisão v2)."""
from __future__ import annotations

import copy
import hashlib
import html
import json
import re
from types import SimpleNamespace

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from notedalu import editing
from notedalu import migration as mg
from notedalu import model as m
from notedalu import scoring as sc
from notedalu import storage
from notedalu import ui
from notedalu.data import (
    FIELD_HELP, FIELD_LABELS, GROUPS, ID_COL, LONG_TEXT_FIELDS, MODEL_COL, MONEY_FIELDS, NUMERIC_FIELDS, PRICE_COL,
    SPEC_COLUMNS, URL_FIELDS,
)

st.set_page_config(page_title="Note da Lu, comparador de notebooks", page_icon=":material/laptop:", layout="wide",
                   initial_sidebar_state="auto")

esc = html.escape

# Cores: todas vêm de notedalu/ui/tokens.css. Os nove grupos de critérios têm uma paleta fixa (gráficos e legendas).
GROUP_COLORS = {g: ui.color(f"group-{i}") for i, g in enumerate(m.GROUP_ORDER, 1)}
COLOR_A, COLOR_B = ui.color("ink-2"), ui.color("accent")
INK, INK_2, MUTED, GRID = ui.color("ink"), ui.color("ink-2"), ui.color("muted"), ui.color("rule")
PLATE, FONT_BODY = ui.color("plate"), ui.font("body")
MISSING_BG = ui.color("missing")
WIDGET_PREFIXES = ("w_", "req_", "ed_", "f_", "pf_", "nt_")
STATE_KIND = {m.OK: "good", m.PENDING: "warn", m.FAIL: "bad"}

PRIMARY_SOURCE: dict[str, str] = {}
for _c in m.CRITERIA:
    PRIMARY_SOURCE.setdefault(_c.sources[0], _c.key)
ESSENTIAL_COLUMNS = set(PRIMARY_SOURCE) | {
    "Frete (R$)", "Custos indispensáveis (R$)", "Tela (pol.)", "HDMI", "Leitor de cartões", "Sistema operacional",
    "Garantia informada", "Link do anúncio", "Limitações / ressalvas", "NPU", "Condição",
}


# ---------------------------------------------------------------------------
# Estado (sessão + arquivo)
# ---------------------------------------------------------------------------
def apply_state(state: dict) -> None:
    """Carrega um estado v3 (já migrado) na sessão e descarta o estado dos widgets."""
    state = mg.clean_v3(state)
    ss = st.session_state
    for key in storage.STATE_KEYS:
        ss[key] = copy.deepcopy(state[key])
    ss.inventory = [sc.normalize_item(r, SPEC_COLUMNS) for r in ss.inventory]
    for key in list(ss.keys()):
        if isinstance(key, str) and key.startswith(WIDGET_PREFIXES):
            del ss[key]
    ss.epoch = ss.get("epoch", 0) + 1
    ss.pref_epoch = ss.get("pref_epoch", 0) + 1


def current_state() -> dict:
    return {k: st.session_state[k] for k in storage.STATE_KEYS}


def state_fingerprint() -> str:
    return json.dumps(storage.to_backup(current_state()), sort_keys=True, ensure_ascii=False, default=str)


def init_state() -> None:
    ss = st.session_state
    if "inventory" not in ss:
        stored, mtime, error = storage.load()
        ss.read_only = error  # arquivo ilegível: nada é gravado por cima dele
        apply_state(stored or mg.default_state())
        ss.loaded_mtime, ss.saved = mtime, state_fingerprint() if stored else ""
        return
    # Outra sessão gravou depois de nós? Recarrega, a menos que haja mudança local ainda não salva.
    disk = storage.mtime()
    if disk and disk > ss.loaded_mtime + 1e-6 and state_fingerprint() == ss.saved and not ss.get("read_only"):
        stored, mtime, error = storage.load()
        if stored and not error:
            apply_state(stored)
            ss.loaded_mtime, ss.saved = mtime, state_fingerprint()


def autosave() -> None:
    ss = st.session_state
    if "inventory" not in ss or ss.get("read_only"):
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


# ---------------------------------------------------------------------------
# Perfis
# ---------------------------------------------------------------------------
def profile_names() -> list[str]:
    ss = st.session_state
    names = list(m.PRESET_ORDER) + sorted(n for n in ss.perfis if n not in m.PRESETS)
    if ss.perfil["nome"] not in names:
        names.insert(0, ss.perfil["nome"])
    return names


def saved_profile(name: str) -> dict | None:
    return st.session_state.perfis.get(name) or m.PRESETS.get(name)


def profile_modified() -> bool:
    src = saved_profile(st.session_state.perfil["nome"])
    return src is None or not m.same_weights(st.session_state.perfil, src)


def profile_label(name: str) -> str:
    ss = st.session_state
    if name == ss.perfil["nome"]:
        if saved_profile(name) is None:
            return f"{name} (não salvo)"
        if profile_modified():
            return f"{name} (alterado)"
    return name


def cb_select_profile(widget_key: str) -> None:
    ss = st.session_state
    name = ss[widget_key]
    src = saved_profile(name)
    if src is None or name == ss.perfil["nome"]:
        return
    ss.perfil = copy.deepcopy(src)  # trocar de perfil nunca escreve em Requisitos mínimos
    ss.pref_epoch += 1
    toast(f"Perfil “{name}” aplicado.", ":material/tune:")


def cb_group(group: str, key: str) -> None:
    st.session_state.perfil["grupos"][group] = float(st.session_state[key])


def cb_local(crit: str, key: str) -> None:
    st.session_state.perfil["locais"][crit] = float(st.session_state[key])


def cb_restore_profile() -> None:
    ss = st.session_state
    src = saved_profile(ss.perfil["nome"])
    if src is not None:
        ss.perfil = copy.deepcopy(src)
        ss.pref_epoch += 1
        toast("Perfil restaurado para a versão salva.", ":material/restart_alt:")


def cb_save_profile() -> None:
    ss = st.session_state
    name = ss.perfil["nome"]
    if name in m.PRESETS:
        return
    ss.perfis[name] = copy.deepcopy(ss.perfil)
    toast(f"Perfil “{name}” salvo.", ":material/bookmark_added:")


def name_problem(name: str) -> str | None:
    if not name:
        return "Dê um nome ao perfil."
    if name in m.PRESETS or name in st.session_state.perfis:
        return "Já existe um perfil com esse nome."
    return None


def cb_duplicate_profile(key: str) -> None:
    ss = st.session_state
    name = str(ss.get(key) or "").strip()
    if name_problem(name):
        return
    new = copy.deepcopy(ss.perfil)
    new["nome"] = name
    ss.perfis[name] = new
    ss.perfil = copy.deepcopy(new)
    ss[key] = ""
    toast(f"Perfil “{name}” criado.", ":material/content_copy:")


def cb_rename_profile(key: str) -> None:
    ss = st.session_state
    old, name = ss.perfil["nome"], str(ss.get(key) or "").strip()
    if old in m.PRESETS or name_problem(name):
        return
    ss.perfis[name] = copy.deepcopy(ss.perfis.pop(old, ss.perfil))
    ss.perfis[name]["nome"] = name
    ss.perfil["nome"] = name
    for a in ss.ajustes:  # notas manuais específicas do perfil acompanham o novo nome
        if a.get("perfil") == old:
            a["perfil"] = name
    ss[key] = ""
    toast(f"Perfil renomeado para “{name}”.", ":material/edit:")


def cb_delete_profile() -> None:
    ss = st.session_state
    name = ss.perfil["nome"]
    if name in m.PRESETS:
        return
    ss.perfis.pop(name, None)
    ss.ajustes = editing.retire(ss.ajustes, ss.historico_ajustes, lambda a: a.get("perfil") != name, "perfil excluído")
    ss.perfil = copy.deepcopy(m.PRESETS[ss.perfil.get("base") if ss.perfil.get("base") in m.PRESETS else m.DEFAULT_PROFILE])
    ss.pref_epoch += 1
    toast(f"Perfil “{name}” excluído.", ":material/delete:")


# ---------------------------------------------------------------------------
# Callbacks gerais
# ---------------------------------------------------------------------------
def cb_items(id_by_name: dict) -> None:
    chosen = {id_by_name[n] for n in st.session_state.get("sel_items", []) if n in id_by_name}
    st.session_state.excluidos = [r[ID_COL] for r in st.session_state.inventory if r[ID_COL] not in chosen]


def cb_requirement(key: str) -> None:
    value = st.session_state[f"req_{key}"]
    st.session_state.requirements[key] = list(value) if isinstance(value, (list, tuple)) else value


def cb_condition() -> None:
    st.session_state.requirements["condition"] = "novo" if st.session_state.req_condition else ""


def cb_clear_requirements() -> None:
    st.session_state.requirements = m.clean_requirements({})


def cb_office_suggestions() -> None:
    req = st.session_state.requirements
    for key, value in m.OFFICE_SUGGESTIONS.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            req[key] = max(req.get(key) or 0, value)
        else:
            req[key] = value
    toast("Sugestões do perfil Escritório aplicadas aos requisitos.", ":material/rule:")


def cb_items_table(ids: list[str], key: str) -> None:
    """Aplica na hora o que foi editado na tabela de cadastrados; remoções aguardam confirmação."""
    ss = st.session_state
    ss.ajustes, excluded, errors, deleted = editing.apply_table_changes(
        ss.inventory, ss.ajustes, ss.historico_ajustes, set(ss.excluidos), ids, ss.get(key) or {})
    ss.excluidos = [r[ID_COL] for r in ss.inventory if r[ID_COL] in excluded]
    ss.table_error = ("Não reconhecido: " + ", ".join(errors) + ". Use, por exemplo, 3.499,90.") if errors else None
    ss.pending_removal = deleted or ss.get("pending_removal", [])
    ss.epoch += 1  # a tabela renasce a partir do cadastro já atualizado


def cb_confirm_removal(short: dict) -> None:
    ss = st.session_state
    victims = set(ss.pop("pending_removal", []))
    names = [short.get(r[ID_COL], r[MODEL_COL]) for r in ss.inventory if r[ID_COL] in victims]
    ss.inventory = [r for r in ss.inventory if r[ID_COL] not in victims]
    ss.ajustes = editing.retire(ss.ajustes, ss.historico_ajustes, lambda a: a.get("id") not in victims, "notebook removido")
    ss.excluidos = [i for i in ss.excluidos if i not in victims]
    ss.epoch += 1
    toast(", ".join(f"“{n}”" for n in names) + (" removidos." if len(names) > 1 else " removido."), ":material/delete:")


def cb_cancel_removal() -> None:
    st.session_state.pending_removal = []
    st.session_state.epoch += 1


def cb_reset_data() -> None:
    ss = st.session_state
    if not ss.get("confirm_reset"):
        return
    apply_state(mg.default_state())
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


def fmt_score(value, decimals: int = 1) -> str:
    return "—" if value is None or pd.isna(value) else sc.fmt_num(float(value), decimals)


def fmt_range(lo, hi, decimals: int = 1) -> str:
    return fmt_score(lo, decimals) if abs(float(hi) - float(lo)) < 0.05 else f"{fmt_score(lo, decimals)} a {fmt_score(hi, decimals)}"


def fmt_pct(value: float, decimals: int = 0) -> str:
    return f"{sc.fmt_num(float(value), decimals)}%"


def fmt_cost(cost, complete: bool) -> str:
    if cost is None or pd.isna(cost):
        return "não informado"
    return sc.fmt_brl(cost) + ("" if complete else " (provisório)")


def safe_url(value) -> str | None:
    text = str(value or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else None


def blend(hex_a: str, hex_b: str, t: float) -> str:
    a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


def score_tint(score: float) -> str:
    """Divergente: rosa (nota baixa), quase branco (5), verde (nota alta)."""
    t = max(-1.0, min(1.0, (float(score) - 5) / 5))
    mid = ui.color("score-mid")
    return blend(mid, ui.color("score-high"), t) if t >= 0 else blend(mid, ui.color("score-low"), -t)


def header(title: str, lead: str = "") -> None:
    st.html(f'<div class="nd-header"><h1 class="nd-title">{esc(title)}</h1>'
            + (f'<p class="nd-lead">{lead}</p>' if lead else "") + "</div>")


def stat_cards(cards: list[tuple[str, str, str]]) -> None:
    items = "".join(f'<div><dt>{esc(lbl)}</dt><dd>{esc(val)}<small>{esc(sub)}</small></dd></div>' for lbl, val, sub in cards)
    st.html(f'<dl class="nd-stats">{items}</dl>')


def group_legend(groups) -> str:
    return '<div class="nd-legend">' + "".join(
        f'<span><i style="background:{GROUP_COLORS[g]}"></i>{esc(g)}</span>' for g in groups) + "</div>"


def score_key() -> None:
    """Legenda das cores de nota: régua contínua de 0 a 10 com o meio neutro, mais o cinza de dado ausente."""
    st.html('<div class="nd-scale" role="note" aria-label="Como ler as cores das notas">'
            '<span class="ttl">Cor da nota</span>'
            '<span class="rule"><span class="ramp"></span>'
            '<span class="ticks"><span>0 · pior</span><span>5</span><span>10 · melhor</span></span></span>'
            '<ul class="keys"><li><i class="nd-key lo"></i>Rosa: abaixo de 5</li>'
            '<li><i class="nd-key hi"></i>Verde: acima de 5</li>'
            '<li><i class="nd-key na"></i>Cinza (?): dado ausente</li></ul>'
            '<span class="hint">Quanto mais forte a cor, mais longe de 5. Dado ausente vale de 0 a 10, com projeção 5.</span></div>')


def callout(text: str, kind: str = "info") -> None:
    st.html(f'<div class="nd-callout {kind}">{text}</div>')


def chip(text: str, kind: str = "") -> str:
    return f'<span class="nd-chip {kind}">{esc(text)}</span>'


def state_chip(state: str, reasons: str = "") -> str:
    if state == m.OK:
        return chip("Atende", "good")
    return chip(f"{state}: {reasons}" if reasons else state, STATE_KIND[state])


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
    st.html(f"<style>{ui.stylesheet()}</style>")


def wrap_label(text: str, width: int) -> list[str]:
    lines, line, words = [], "", []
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
    c = m.CRITERIA_BY_KEY[key]
    return f"{c.label} ({c.group})"


def safe_rule(c, P: dict) -> str:
    try:
        return c.rule(P)
    except (KeyError, TypeError, ValueError):
        return "Regra ainda não configurada neste perfil."


def mark(ev: m.Evaluation, name: str, key: str) -> str:
    """✎ nota manual · ? dado ausente · ≈ estimativa ou referência · – não se aplica."""
    if ev.manual.loc[name, key]:
        return "✎"
    status = ev.status.loc[name, key]
    return {m.UNKNOWN: "?", m.ESTIMATED: "≈", m.REFERENCE: "≈", m.NOT_APPLICABLE: "–"}.get(status, "")


def origin_text(ev: m.Evaluation, name: str, key: str) -> str:
    if ev.manual.loc[name, key]:
        return "nota manual"
    labels = {m.CONFIRMED: "confirmado", m.REFERENCE: "referência", m.ESTIMATED: "estimado", m.UNKNOWN: "dado ausente",
              m.NOT_APPLICABLE: "não se aplica"}
    return labels.get(ev.status.loc[name, key], ev.status.loc[name, key])


# ---------------------------------------------------------------------------
# Contexto da execução
# ---------------------------------------------------------------------------
def build_context() -> SimpleNamespace:
    ss = st.session_state
    inventory = ss.inventory
    ids = [r[ID_COL] for r in inventory]
    ss.excluidos = [i for i in ss.excluidos if i in ids]
    excluded = set(ss.excluidos)
    rows = [r for r in inventory if r[ID_COL] not in excluded]
    ev = m.evaluate(rows, ss.perfil, ss.requirements, ss.referencias, ss.ajustes)
    names = {r[ID_COL]: str(r[MODEL_COL]) for r in inventory}
    short = sc.short_names(inventory)
    return SimpleNamespace(
        inventory=inventory, ids=ids, rows=rows, names=names, by_name={str(r[MODEL_COL]): r for r in inventory},
        by_id={r[ID_COL]: r for r in inventory}, short=short, short_by_id={i: short.get(n, n) for i, n in names.items()},
        ev=ev, table=ev.table, order=ev.table["Notebook"].tolist() if not ev.table.empty else [],
    )


@st.cache_data(max_entries=24, show_spinner=False)
def _positions(payload: str) -> pd.DataFrame:
    data = json.loads(payload)
    out = {}
    for name, profile in data["profiles"].items():
        ev = m.evaluate(data["rows"], profile, data["req"], data["refs"], data["ajustes"])
        out[name] = ev.table.set_index("Notebook")["Posição"]
    return pd.DataFrame(out)


def preset_positions(ctx, profiles: dict[str, dict]) -> pd.DataFrame:
    ss = st.session_state
    payload = json.dumps({"rows": ctx.rows, "profiles": profiles, "req": ss.requirements, "refs": ss.referencias,
                          "ajustes": ss.ajustes}, sort_keys=True, ensure_ascii=False, default=str)
    return _positions(payload)


def price_pending_callout(ctx, where: str = "") -> None:
    ev = ctx.ev
    if "preco" in ev.pending_params:
        callout("<b>Preço fora da conta.</b> A nota de preço precisa de duas referências suas: o custo que vale 10 (A) e o "
                "que vale 5 (B). Enquanto isso, o grupo Preço não pesa e o ranking é só técnico. "
                f"Defina em <b>Pesos › Preferências</b>{where}.", "warn")


# ---------------------------------------------------------------------------
# Barra lateral
# ---------------------------------------------------------------------------
REQ_CHOICES = [  # (chave, rótulo, opções, unidade, casas decimais, ajuda); 0 = não exigir
    ("min_ram", "RAM mínima", [8, 16, 24, 32, 64], "GB", 0, None),
    ("min_ram_ceiling", "Teto de RAM mínimo", [16, 24, 32, 48, 64], "GB", 0, "RAM alcançável com upgrade oficial."),
    ("min_ssd", "SSD mínimo", [256, 512, 1024, 2048], "GB", 0, None),
    ("max_weight", "Peso máximo", [1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.5], "kg", 1, "Se o peso varia por configuração e só parte "
     "dela passa do limite, o item fica A confirmar."),
    ("min_screen", "Tela mínima", [13.0, 14.0, 15.0, 15.6, 16.0], "pol.", 1, None),
    ("max_screen", "Tela máxima", [14.0, 15.0, 15.6, 16.0, 17.3], "pol.", 1, None),
    ("min_warranty", "Garantia mínima", [12, 24, 36], "meses", 0, "Prazo não informado fica A confirmar."),
]
OS_OPTIONS = ["", "Windows", "macOS", "Linux", "ChromeOS"]
USB_LABELS = {"": "Sem exigência", "qualquer": "Aceitar carga pelo USB‑C", "adequada": "Recarga adequada pelo USB‑C"}


def req_option_label(value, unit: str, decimals: int) -> str:
    if not value:
        return "Sem exigência"
    if unit == "GB" and value >= 1024:
        return f"{sc.fmt_num(value / 1024, 0)} TB"
    return f"{sc.fmt_num(float(value), decimals if not float(value).is_integer() or decimals else 0)} {unit}"


def req_widget(kind, key: str, label: str, **kw) -> None:
    ss = st.session_state
    value = ss.requirements[key]
    ss[f"req_{key}"] = list(value) if isinstance(value, list) else value
    kind(label, key=f"req_{key}", on_change=cb_requirement, args=(key,), **kw)


def render_sidebar(ctx) -> None:
    ss = st.session_state
    with st.sidebar:
        st.html('<div class="nd-brand"><div class="n">Note da Lu</div>'
                '<div class="s">Comparador racional de notebooks</div></div>')
        if ss.modelo_ativo != "v2":
            st.caption(":material/history: Ranking anterior (modelo v1) em vigor até você revisar e adotar o modelo v2.")
        else:
            st.html('<div class="nd-side-h">Perfil de pesos</div>')
            names = profile_names()
            ss.side_profile = ss.perfil["nome"]
            st.selectbox("Perfil de pesos", names, key="side_profile", on_change=cb_select_profile, args=("side_profile",),
                         label_visibility="collapsed",
                         help="O mesmo seletor da página Pesos. Trocar de perfil não altera os Requisitos mínimos.")
            if profile_modified():
                st.caption(":material/edit: " + ("Com alterações não salvas." if saved_profile(ss.perfil["nome"]) else "Perfil não salvo."))

        st.html('<div class="nd-side-h">Notebooks em análise</div>')
        id_by_name = {n: i for i, n in ctx.names.items()}
        all_names = [ctx.names[i] for i in ctx.ids]
        ss.sel_items = [ctx.names[i] for i in ctx.ids if i not in set(ss.excluidos)]
        st.pills("Notebooks em análise", all_names, selection_mode="multi", key="sel_items", on_change=cb_items,
                 args=(id_by_name,), format_func=lambda n: ctx.short.get(n, n), label_visibility="collapsed")
        st.caption(f"{len(ctx.rows)} de {len(ctx.ids)} cadastrados entram nas análises. Clique para incluir ou tirar.")

        render_requirements(ctx)

        st.divider()
        warning = storage.ephemeral_warning()
        if ss.get("read_only"):
            st.caption(f":material/lock: Somente leitura: {ss.read_only}")
        elif ss.get("save_error"):
            st.caption(f":material/warning: Não foi possível salvar: {ss.save_error}")
        elif warning:
            st.caption(f":material/warning: {warning}")
        else:
            st.caption(":material/save: Alterações salvas automaticamente.")


def render_requirements(ctx) -> None:
    ss = st.session_state
    req = ss.requirements
    active = m.requirement_labels(req)
    st.html('<div class="nd-side-h">Requisitos mínimos</div>')
    if not active:
        st.html('<div class="nd-req-status off"><b>Nenhum requisito ativo.</b> Todos os notebooks concorrem. '
                'Escolha abaixo o que for eliminatório.</div>')
    else:
        counts = ctx.ev.state.value_counts() if ctx.rows else pd.Series(dtype=int)
        parts = [f"{int(counts.get(s, 0))} {s.lower()}" for s in (m.OK, m.PENDING, m.FAIL) if counts.get(s, 0)]
        items = "".join(f"<li>{esc(t)}</li>" for t in active)
        st.html(f'<div class="nd-req-status on"><b>{len(active)} {"requisito ativo" if len(active) == 1 else "requisitos ativos"}</b>'
                f'<ul>{items}</ul><p>{esc(" · ".join(parts) or "Nenhum notebook em análise")}.</p></div>')

    if ss.modelo_ativo == "v2" and ss.perfil.get("base") == m.OFFICE:
        missing = [k for k, v in m.OFFICE_SUGGESTIONS.items()
                   if (req.get(k) != v if isinstance(v, str) else (req.get(k) or 0) < v)]
        if missing:
            labels = m.requirement_labels({**m.clean_requirements({}), **{k: m.OFFICE_SUGGESTIONS[k] for k in missing}})
            callout("<b>Sugestões do perfil Escritório</b> (não ativadas): " + esc("; ".join(labels)) + ".", "info")
            st.button("Aplicar sugestões aos requisitos", on_click=cb_office_suggestions, width="stretch",
                      icon=":material/rule:", key="office_apply")
        with st.expander("A confirmar no Escritório", icon=":material/checklist:"):
            st.markdown("\n".join(f"- {t}" for t in m.OFFICE_TO_CONFIRM))

    ss["req_max_price"] = float(req["max_price"])
    st.number_input("Custo total máximo (R$)", key="req_max_price", on_change=cb_requirement, args=("max_price",),
                    min_value=0.0, step=500.0, format="%.0f",
                    help="Preço + frete + custos indispensáveis − descontos confirmados. 0 = sem limite. "
                         "Sem preço, ou com custo incompleto abaixo do limite, o item fica A confirmar.")
    with st.expander("Hardware e tela", icon=":material/memory:", expanded=any(req[k] for k, *_ in REQ_CHOICES[:6])):
        for key, label, choices, unit, decimals, help_text in REQ_CHOICES[:6]:
            current = req[key]
            options = [0] + sorted(set(choices) | ({current} if current else set()))
            if current not in options:
                req[key] = 0
            req_widget(st.selectbox, key, label, options=options, help=help_text,
                       format_func=lambda v, u=unit, d=decimals: req_option_label(v, u, d))
        req_widget(st.multiselect, "ddr_types", "Padrões de memória aceitos", options=m.DDR_TYPES,
                   placeholder="Qualquer padrão", help="Vazio = sem exigência. Padrão não informado fica A confirmar.")
    with st.expander("Portas, monitores e teclado", icon=":material/cable:",
                     expanded=bool(req["usb_c_charge"] or req["rj45"] or req["min_monitors"] or req["abnt2"] or req["numpad"])):
        req_widget(st.selectbox, "usb_c_charge", "Recarga pelo USB‑C", options=list(USB_LABELS), format_func=USB_LABELS.get)
        req_widget(st.checkbox, "rj45", "Exigir rede cabeada (RJ‑45)")
        req_widget(st.selectbox, "min_monitors", "Monitores externos simultâneos", options=[0, 1, 2, 3],
                   format_func=lambda v: "Sem exigência" if not v else f"{v} ou mais",
                   help="Conta só o suporte confirmado pelo fabricante; portas, por si, não bastam.")
        if req["min_monitors"]:
            req_widget(st.selectbox, "monitor_mode", "Conexão aceita até", options=m.MONITOR_METHODS,
                       help="Em ordem de preferência: aceitar Dock nativo aceita também Direta e Adaptador simples.")
            req_widget(st.checkbox, "monitor_internal_on", "Com a tela do notebook ligada")
        req_widget(st.checkbox, "abnt2", "Exigir teclado ABNT2")
        req_widget(st.checkbox, "numpad", "Exigir teclado numérico")
    with st.expander("Compra, sistema e garantia", icon=":material/receipt_long:",
                     expanded=bool(req["condition"] or req["os"] or req["min_warranty"])):
        ss["req_condition"] = req["condition"] == "novo"
        st.checkbox("Somente novo", key="req_condition", on_change=cb_condition,
                    help="Condição não informada fica A confirmar.")
        req_widget(st.selectbox, "os", "Sistema operacional", options=OS_OPTIONS,
                   format_func=lambda v: v or "Sem exigência")
        if req["os"]:
            req_widget(st.checkbox, "os_factory", "Licença de fábrica",
                       help="Desmarcado: aceita outro sistema se a licença do sistema exigido estiver orçada no custo.")
        key, label, choices, unit, decimals, help_text = REQ_CHOICES[6]
        req_widget(st.selectbox, key, label, options=[0] + choices, help=help_text,
                   format_func=lambda v: req_option_label(v, unit, decimals))
    if active:
        st.button("Limpar requisitos", on_click=cb_clear_requirements, width="stretch", icon=":material/close:")


# ---------------------------------------------------------------------------
# Início
# ---------------------------------------------------------------------------
def leader_band(ctx) -> str:
    ev, t = ctx.ev, ctx.table
    n = len(ctx.rows)
    counts = ev.state.value_counts() if n else pd.Series(dtype=int)
    complete = int(ev.cost_complete.sum()) if n else 0
    facts = [("Em análise", f"{n} de {len(ctx.ids)}"), ("Custo completo", f"{complete} de {n}"),
             ("Atendem", f"{int(counts.get(m.OK, 0))} de {n}")]
    if counts.get(m.PENDING, 0):
        facts.append(("A confirmar", str(int(counts.get(m.PENDING, 0)))))
    facts_html = '<dl class="nd-facts">' + "".join(f"<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>" for k, v in facts) + "</dl>"
    name = ev.recommendation
    if not name:
        why = ev.recommendation_note or "Nenhum notebook em análise."
        return (f'<section class="nd-band empty"><div><p class="who">Recomendação</p>'
                f'<p class="name">Sem recomendação por enquanto</p><p class="cfg">{esc(why)}</p></div>{facts_html}</section>')
    r = t.set_index("Notebook").loc[name]
    extra = " · liderança incerta" if ev.uncertain_lead else ""
    return (f'<section class="nd-band"><div><p class="who">Recomendação{esc(extra)}</p>'
            f'<p class="name">{esc(ctx.short.get(name, name))}</p><p class="cfg">{esc(config_of(ctx.by_name[name]))}</p>'
            f'<p class="fig">{fmt_score(r["Nota"])}<small>de 100 (de {fmt_score(r["Mín"])} a {fmt_score(r["Máx"])})</small></p>'
            f'</div>{facts_html}</section>')


def ranking_list(ctx) -> str:
    rows = []
    for _, r in ctx.table.iterrows():
        name = r["Notebook"]
        reasons = r["Falhas"] if r["Estado"] == m.FAIL else r["Pendências"]
        flag = "" if r["Estado"] == m.OK else " " + state_chip(r["Estado"], reasons)
        rows.append(
            f'<li class="{"out" if r["Estado"] == m.FAIL else ""}"><span class="pos">{r["Posição"]}º</span>'
            f'<span class="who"><b>{esc(ctx.short[name])}</b> <span class="cfg">{esc(config_of(ctx.by_name[name]))}</span>{flag}</span>'
            f'<span class="bar" aria-hidden="true"><i style="width:{max(0.0, min(100.0, float(r["Nota"] or 0))):.1f}%"></i></span>'
            f'<span class="val">{fmt_score(r["Nota"])}</span></li>')
    return f'<ol class="nd-ranklist">{"".join(rows)}</ol>'


def page_home(ctx) -> None:
    header("Qual notebook comprar?",
           "Compare as fichas técnicas, diga o que importa para você e deixe o ranking organizar a decisão, "
           "com cada nota explicada, cada incerteza à vista e tudo ajustável.")
    st.html(leader_band(ctx))
    price_pending_callout(ctx)
    incomplete = [n for n in ctx.ev.names if not ctx.ev.cost_complete[n]]
    if ctx.rows and incomplete and "preco" not in ctx.ev.pending_params:
        callout(f"<b>{len(incomplete)} notebook(s) com custo provisório</b> (falta preço, frete ou custos indispensáveis). "
                "Eles concorrem, mas não podem ser recomendados até completar o custo.", "warn")
        st.page_link(PAGES["items"], label="Completar custos em Equipamentos", icon=":material/sell:")

    st.subheader("Como decidir em 5 passos")
    steps = [
        ("compare", "1", "Compare as fichas", "Lado a lado, só o essencial ou a ficha completa, com a nota de cada linha."),
        (None, "2", "Defina o inegociável", "Custo máximo, RAM, monitores, sistema, garantia. Quem não atende vai para o fim; "
                                            "quem tem dado faltando fica A confirmar."),
        ("weights", "3", "Diga o que importa", "Escolha um perfil e ajuste primeiro os grupos; depois, se quiser, cada item."),
        ("scores", "4", "Confira as notas", "Cada nota tem regra, intervalo e origem. Simule e corrija o que discordar."),
        ("ranking", "5", "Decida", "Recomendação, intervalo de cada total, robustez entre perfis e custo-benefício."),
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
        c2.page_link(PAGES["summary"], label="Ler o detalhe de cada notebook", icon=":material/description:")


# ---------------------------------------------------------------------------
# Comparar
# ---------------------------------------------------------------------------
def spec_table_html(ctx, columns: list[str]) -> str:
    names = ctx.order
    ev, table = ctx.ev, ctx.table.set_index("Notebook")
    head = ['<th class="corner" scope="col">Especificação</th>']
    for name in names:
        r = table.loc[name]
        status = "" if r["Estado"] == m.OK else f'<div>{chip(r["Estado"].lower(), STATE_KIND[r["Estado"]])}</div>'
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
            crit_label = m.CRITERIA_BY_KEY[key].label if key else ""
            shown_crit = key and sc.norm(crit_label) not in sc.norm(col)
            label = esc(FIELD_LABELS.get(col, col)) + (f'<span class="nd-crit">critério {esc(crit_label)}</span>' if shown_crit else "")
            cells = [f'<th class="rowh" scope="row">{label}</th>']
            for name in names:
                row = ctx.by_name[name]
                value = row.get(col, "N/D")
                if col in URL_FIELDS:
                    url = safe_url(value)
                    text = f'<a href="{esc(url)}" target="_blank" rel="noopener">abrir</a>' if url else "—"
                elif col in MONEY_FIELDS and m.money(row, col) is not None and not sc.is_unknown(value):
                    text = esc(sc.fmt_brl(m.money(row, col)))
                else:
                    text = esc(fmt_value(value))
                style = ""
                if key:
                    score, sign = ev.mid.loc[name, key], mark(ev, name, key)
                    gray = sign == "?"
                    style = f' style="background:{MISSING_BG if gray else score_tint(score)}"'
                    badge = "?" if gray else f"{fmt_score(score)}{(' ' + sign) if sign else ''}"
                    tip = (f"Nota {fmt_range(ev.lo.loc[name, key], ev.hi.loc[name, key])} no critério {crit_label} "
                           f"({origin_text(ev, name, key)})")
                    text = f'<div class="nd-cell"><span>{text}</span><span class="nd-badge" title="{esc(tip)}">{badge}</span></div>'
                cells.append(f"<td{style}>{text}</td>")
            body.append("<tr>" + "".join(cells) + "</tr>")
    return (f'<div class="nd-table-wrap"><table class="nd-spec"><thead><tr>{"".join(head)}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def page_compare(ctx) -> None:
    header("Fichas lado a lado",
           "Colunas em ordem de ranking. Nas linhas que contam para a nota, cada valor traz ao lado a sua nota "
           "de 0 a 10, com a cor correspondente.")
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
            st.caption("✎ nota manual (página Notas) · ≈ estimativa ou valor de referência, com intervalo · "
                       "? dado ausente · – não se aplica. Passe o mouse sobre a nota para ver o intervalo e a origem.")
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
    rows = []
    for key in ev.active:
        rows.append({"key": key, "Critério": m.CRITERIA_BY_KEY[key].label,
                     "pts": float(ev.points.loc[a, key] - ev.points.loc[b, key]),
                     "A": m.spec_text(ctx.by_name[a], key), "nota A": float(ev.mid.loc[a, key]), "orig A": origin_text(ev, a, key),
                     "B": m.spec_text(ctx.by_name[b], key), "nota B": float(ev.mid.loc[b, key]), "orig B": origin_text(ev, b, key)})
    df = pd.DataFrame(rows, columns=["key", "Critério", "pts", "A", "nota A", "orig A", "B", "nota B", "orig B"])
    wins_a, wins_b = int((df["pts"] > 0.05).sum()), int((df["pts"] < -0.05).sum())
    diff = float(ev.total[a] - ev.total[b])
    winner = a if diff >= 0 else b
    plural = lambda k: f"melhor em {k} critério" + ("" if k == 1 else "s")  # noqa: E731
    stat_cards([
        (f"A: {ctx.short[a]}", fmt_score(ev.total[a]), plural(wins_a)),
        (f"B: {ctx.short[b]}", fmt_score(ev.total[b]), plural(wins_b)),
        ("Diferença", f"{fmt_score(abs(diff))} pts", f"a favor de {ctx.short[winner]}" if abs(diff) >= 0.05 else "empate"),
    ])
    shown = df[df["pts"].abs() > 0.05].sort_values("pts")
    if shown.empty:
        st.info("Os dois somam os mesmos pontos em todos os critérios ativos.")
        return
    colors = [COLOR_A if v > 0 else COLOR_B for v in shown["pts"]]
    fig = go.Figure(go.Bar(
        x=shown["pts"], y=shown["Critério"], orientation="h", marker=dict(color=colors, line=dict(color=ui.color("paper"), width=2)),
        customdata=shown[["A", "B", "nota A", "nota B"]].values,
        hovertemplate="<b>%{y}</b><br>A: %{customdata[0]} → %{customdata[2]:.1f}<br>B: %{customdata[1]} → %{customdata[3]:.1f}"
                      "<br>Diferença no total: %{x:+.2f} pts<extra></extra>"))
    st.html(f'<div class="nd-legend"><span><i style="background:{COLOR_A}"></i>vantagem de A</span>'
            f'<span><i style="background:{COLOR_B}"></i>vantagem de B</span><span class="muted">em pontos no total de 100</span></div>')
    fig.update_layout(height=max(240, 30 * len(shown) + 60), margin=dict(l=10, r=20, t=10, b=30), showlegend=False,
                      xaxis=dict(zeroline=True, zerolinecolor=INK, gridcolor=GRID, ticksuffix=" pts"), yaxis=dict(automargin=True))
    plot(fig, key="duel_chart")
    st.caption("Cada barra é 10 × peso final × (nota de A − nota de B). A soma das barras é exatamente a diferença entre os totais.")
    table = df.assign(**{"Vantagem": df["pts"].map(lambda v: f"A, +{fmt_score(v, 2)} pts" if v > 0.005 else
                                                   f"B, +{fmt_score(-v, 2)} pts" if v < -0.005 else "empate"),
                         "nota A": df["nota A"].map(fmt_score), "nota B": df["nota B"].map(fmt_score)})
    st.dataframe(table[["Critério", "A", "nota A", "orig A", "B", "nota B", "orig B", "Vantagem"]], hide_index=True, width="stretch",
                 column_config={"A": st.column_config.TextColumn(f"A: {ctx.short[a]}", width="large"),
                                "B": st.column_config.TextColumn(f"B: {ctx.short[b]}", width="large"),
                                "nota A": st.column_config.TextColumn("Nota A"), "nota B": st.column_config.TextColumn("Nota B"),
                                "orig A": st.column_config.TextColumn("Origem A"), "orig B": st.column_config.TextColumn("Origem B")})


# ---------------------------------------------------------------------------
# Pesos
# ---------------------------------------------------------------------------
def composition_bar(share: dict) -> str:
    segments = "".join(
        f'<div title="{esc(g)}: {v * 100:.0f}%" style="flex:{v:.4f} 0 0;background:{GROUP_COLORS[g]};'
        f'color:var(--color-{ui.text_on(GROUP_COLORS[g])})">{f"{v * 100:.0f}%" if v >= 0.06 else ""}</div>'
        for g, v in share.items() if v > 0)
    return (f'<div class="nd-share-t">Participação efetiva de cada grupo no total</div><div class="nd-share">{segments}</div>'
            + group_legend([g for g, v in share.items() if v > 0]))


def group_status(ev: m.Evaluation, group: str) -> str:
    keys = m.GROUP_ITEMS[group]
    G = ev.profile["grupos"].get(group, 0)
    if not G:
        return "fora da conta (importância 0)"
    if ev.effective_groups.get(group, 0) > 0:
        return ""
    if not any(ev.profile["locais"].get(k, 0) for k in keys):
        return "fora da conta: todos os itens com peso 0"
    return "fora da conta: itens suspensos ou com configuração pendente"


def page_weights(ctx) -> None:
    ss = st.session_state
    header("O que importa na sua compra",
           "Primeiro, a importância de cada grupo; depois, se quiser, o peso de cada item dentro do grupo e as preferências "
           "que definem as notas. O que for eliminatório vai em <b>Requisitos mínimos</b>, no menu lateral.")
    render_profile_bar(ctx)
    t_groups, t_fine, t_prefs, t_profiles = st.tabs([":material/donut_large: O que importa", ":material/tune: Ajuste fino",
                                                     ":material/settings: Preferências", ":material/compare: Comparar perfis"])
    with t_groups:
        render_groups(ctx)
    with t_fine:
        render_fine_tuning(ctx)
    with t_prefs:
        render_preferences(ctx)
    with t_profiles:
        render_profile_compare(ctx)


def render_profile_bar(ctx) -> None:
    ss = st.session_state
    name = ss.perfil["nome"]
    preset = name in m.PRESETS
    modified = profile_modified()
    c1, c2, c3, c4, c5 = st.columns([2.2, 1, 1, 1, 1], vertical_alignment="bottom")
    ss.w_profile = name
    c1.selectbox("Perfil", profile_names(), key="w_profile", on_change=cb_select_profile, args=("w_profile",),
                 help="O mesmo seletor do menu lateral. Trocar de perfil não altera os Requisitos mínimos.")
    c2.button("Salvar", icon=":material/save:", width="stretch", on_click=cb_save_profile,
              disabled=preset or not modified, key="w_save",
              help="Perfis prontos não são sobrescritos: use Duplicar para guardar a sua versão." if preset else None)
    c3.button("Restaurar", icon=":material/restart_alt:", width="stretch", on_click=cb_restore_profile,
              disabled=not modified or saved_profile(name) is None, key="w_restore", help="Volta à versão salva deste perfil.")
    with c4.popover("Duplicar", icon=":material/content_copy:", width="stretch"):
        typed = str(ss.get("w_dup_name") or "").strip()
        st.text_input("Nome do novo perfil", key="w_dup_name", placeholder="Ex.: Trabalho remoto da Lu")
        problem = name_problem(typed)
        if typed and problem:
            st.caption(problem)
        st.button("Criar cópia", type="primary", disabled=bool(problem), on_click=cb_duplicate_profile, args=("w_dup_name",),
                  key="w_dup_go")
    with c5.popover("Mais", icon=":material/more_horiz:", width="stretch"):
        if preset:
            st.caption("Perfis prontos não podem ser renomeados nem excluídos. Duplique para personalizar.")
        else:
            typed = str(ss.get("w_ren_name") or "").strip()
            st.text_input("Novo nome", key="w_ren_name")
            problem = name_problem(typed)
            st.button("Renomear", disabled=bool(problem), on_click=cb_rename_profile, args=("w_ren_name",), key="w_ren_go")
            st.divider()
            st.button("Excluir este perfil", icon=":material/delete:", on_click=cb_delete_profile, key="w_del_go")
    if modified:
        base = saved_profile(name)
        st.caption(":material/edit: Alterações ainda não salvas neste perfil." if base else
                   ":material/edit: Perfil ainda não salvo: use Duplicar para guardar com um nome.")
    if "preco" in ctx.ev.pending_params:
        price_pending_callout(ctx)
    for text in ctx.ev.warnings:
        if not ("preco" in ctx.ev.pending_params and text.startswith("O grupo Preço")):
            callout(esc(text), "warn")


def render_groups(ctx) -> None:
    ss = st.session_state
    ev = ctx.ev
    P = ss.perfil
    st.html(composition_bar(ev.effective_groups))
    st.caption("Mova cada grupo de 0 a 100. O que vale é a proporção entre eles: o percentual efetivo e os pontos máximos "
               "(de 100) aparecem ao lado. Grupos sem item efetivo ficam fora da conta.")
    columns = st.columns(3, gap="medium")
    for i, g in enumerate(m.GROUP_ORDER):
        with columns[i % 3].container(key=f"wgroup_{i + 1}"):
            share = ev.effective_groups.get(g, 0.0)
            status = group_status(ev, g)
            st.html(f'<div class="nd-group-h"><span class="nd-swatch" style="background:{GROUP_COLORS[g]}"></span>'
                    f'{esc(g)}<span class="pct">{share * 100:.0f}%</span></div>')
            key = f"w_g_{i}"
            ss[key] = int(round(P["grupos"].get(g, 0)))
            st.slider(g, 0, 100, key=key, on_change=cb_group, args=(g, key), label_visibility="collapsed")
            st.caption(status or f"Vale até {fmt_score(share * 100)} pontos de 100.")
    top = ctx.order[:3]
    if top and ev.active:
        st.subheader("Impacto nos primeiros colocados")
        gp = ev.group_points()
        data = {ctx.short[n]: [fmt_score(gp.loc[n, g]) if g in gp.columns else "0" for g in m.GROUP_ORDER] for n in top}
        frame = pd.DataFrame(data, index=m.GROUP_ORDER)
        frame.loc["Total"] = [fmt_score(ev.total[n]) for n in top]
        st.dataframe(frame, width="stretch")
        st.caption("Pontos que cada grupo rende hoje a cada um dos três primeiros (10 × peso final × nota, somados no grupo).")


def render_fine_tuning(ctx) -> None:
    ss = st.session_state
    ev, P = ctx.ev, ss.perfil
    group = st.segmented_control("Grupo", m.GROUP_ORDER, default=m.GROUP_ORDER[1], required=True, key="w_fine_group")
    keys = m.GROUP_ITEMS[group]
    share = ev.effective_groups.get(group, 0.0)
    st.caption(f"{group}: {fmt_pct(share * 100)} do total. Dentro do grupo, o que conta é a proporção entre os pesos locais "
               "(0 ignorar, 1 pouca importância, 3 desejável, 5 importante, 8 muito importante, 10 prioridade máxima).")
    if len(keys) == 1:
        callout("Este grupo tem um único item: o controle de grupo, em <b>O que importa</b>, basta.", "info")
    for k in keys:
        c = m.CRITERIA_BY_KEY[k]
        with st.container(border=True, key=f"wfine_{k}"):
            left, right = st.columns([1, 1.6], gap="medium")
            key = f"w_l_{k}"
            ss[key] = int(round(P["locais"].get(k, 0)))
            if len(keys) > 1:
                left.select_slider(c.label, options=list(range(11)), key=key, on_change=cb_local, args=(k, key),
                                   format_func=m.local_label)
            else:
                left.markdown(f"**{esc(c.label)}**")
            W = float(ev.W.get(k, 0.0))
            if k in ev.suspended:
                left.html(chip(ev.suspended[k], "warn") + '<div class="nd-note">Contribuição 0: não conta duas vezes.</div>')
            elif k in ev.pending_params:
                left.html(chip("a configurar: " + ev.pending_params[k], "warn"))
            else:
                left.caption(f"Peso final: **{fmt_pct(W * 100, 1)}** do total · até {fmt_score(W * 100)} pts")
            gain = m.criterion_gain(c, P, ev.W)
            lines = [f"**Regra.** {esc(safe_rule(c, P['params']))}"]
            if gain:
                la, lb, na, nb, pts = gain
                lines.append(f"**Exemplo.** De {esc(la)} (nota {fmt_score(na)}) para {esc(lb)} (nota {fmt_score(nb)}): "
                             f"{'+' if pts >= 0 else ''}{fmt_score(pts, 2)} pts no total com o peso atual.")
            if c.fonte:
                lines.append(f"**Fonte.** {esc(c.fonte)}")
            right.markdown("  \n".join(lines))


# --- Preferências -----------------------------------------------------------------
def pf(name: str) -> str:
    return f"pf_{name}_{st.session_state.pref_epoch}"


def cb_use_price_suggestion(a: float, b: float) -> None:
    ss = st.session_state
    ss[pf("preco_A")], ss[pf("preco_B")] = float(round(a)), float(round(b))


def cb_apply_prefs(params: dict, refs: dict) -> None:
    ss = st.session_state
    ss.perfil["params"] = params
    ss.referencias = refs
    ss.pref_epoch += 1
    toast("Preferências aplicadas.", ":material/check:")


def cb_discard_prefs() -> None:
    st.session_state.pref_epoch += 1


def opt_number(container, label: str, value, key: str, step: float = 1.0, fmt: str = "%.0f", help: str | None = None):
    v = container.number_input(label, value=float(value) if value is not None else 0.0, min_value=0.0, step=step, format=fmt,
                               key=pf(key), help=help)
    return float(v) if v else None


def render_preferences(ctx) -> None:
    ss = st.session_state
    P = copy.deepcopy(ss.perfil["params"])
    D = copy.deepcopy(P)
    refs = dict(ss.referencias)
    st.caption("Preferências definem como cada característica vira nota (metas, faixas, tabelas). As mudanças só valem "
               "depois de <b>Aplicar</b>; antes disso, a prévia mostra o efeito no ranking.".replace("<b>", "**").replace("</b>", "**"))

    with st.expander("Preço: referências A e B", icon=":material/sell:", expanded="preco" in ctx.ev.pending_params):
        st.caption("Nota = 10 − 5 × (custo − A) ÷ (B − A), limitada a 0–10: custo A vale 10, custo B vale 5, e o dobro da "
                   "distância vale 0. As referências valem para todos os perfis.")
        c1, c2 = st.columns(2)
        a = opt_number(c1, "A: custo que vale nota 10 (R$)", refs.get("preco_A"), "preco_A", step=100.0)
        b = opt_number(c2, "B: custo que vale nota 5 (R$)", refs.get("preco_B"), "preco_B", step=100.0)
        new_refs = {**refs, "preco_A": a, "preco_B": b}
        if a and b and a >= b:
            st.error("A precisa ser menor que B.")
        sug = m.suggest_price_refs(ctx.inventory)
        if sug:
            st.button(f"Usar sugestão da base: A = {sc.fmt_brl(sug[0])}, B = {sc.fmt_brl(sug[1])} (percentis 25 e 75)",
                      on_click=cb_use_price_suggestion, args=sug, key=pf("price_sug"), icon=":material/auto_fix:")
            st.caption("A sugestão usa os custos completos de todos os notebooks cadastrados e só vale depois de Aplicar.")
        else:
            st.caption("Sem sugestão: são necessários ao menos dois notebooks com custo completo e diferente.")

    with st.expander("Desempenho", icon=":material/speed:"):
        D["cpu_single"] = st.slider("Parcela do single-core na nota de CPU", 0, 100, int(round(P.get("cpu_single", 0.4) * 100)),
                                    step=5, format="%d%%", key=pf("cpu_single"),
                                    help="O resto vai para o multi-core. Escritório e produtividade dependem mais de single-core.") / 100
        use = st.toggle("Usar eficiência da CPU medida (ensaio próprio)", value=bool(P.get("eficiencia_ref")), key=pf("ef_on"))
        if use:
            c1, c2 = st.columns(2)
            D["eficiencia_ref"] = opt_number(c1, "E de referência (nota 5)", P.get("eficiencia_ref"), "ef_ref", step=0.1, fmt="%.2f")
            D["eficiencia_protocolo"] = c2.text_input("Protocolo", value=P.get("eficiencia_protocolo") or "", key=pf("ef_prot")) or None
        else:
            D["eficiencia_ref"], D["eficiencia_protocolo"] = None, None
        use = st.toggle("Avaliar a potência (TGP) de uma GPU dedicada específica", value=bool(P.get("tgp_modelo")), key=pf("tgp_on"))
        if use:
            D["tgp_modelo"] = st.text_input("Modelo da GPU", value=P.get("tgp_modelo") or "", key=pf("tgp_model"),
                                            placeholder="Ex.: RTX 4050") or None
            c1, c2, c3 = st.columns(3)
            D["tgp_a"] = opt_number(c1, "Faixa ideal: de (W)", P.get("tgp_a"), "tgp_a")
            D["tgp_b"] = opt_number(c2, "até (W)", P.get("tgp_b"), "tgp_b")
            D["tgp_t"] = opt_number(c3, "Tolerância até zero (W)", P.get("tgp_t"), "tgp_t")
        else:
            for k in ("tgp_modelo", "tgp_a", "tgp_b", "tgp_t"):
                D[k] = None

    with st.expander("Memória e armazenamento", icon=":material/memory:"):
        c1, c2, c3 = st.columns(3)
        metas = [8, 16, 24, 32, 48, 64]
        D["ram_meta"] = c1.selectbox("Meta de RAM (GB)", metas, index=metas.index(P.get("ram_meta", 16)) if P.get("ram_meta", 16) in metas else 1,
                                     key=pf("ram_meta"), help="Instalada = meta vale 8; o dobro vale 9,6.")
        futures = [None, 16, 24, 32, 48, 64, 96, 128]
        D["ram_futura"] = c2.selectbox("Meta futura de RAM (GB)", futures,
                                       index=futures.index(P.get("ram_futura")) if P.get("ram_futura") in futures else 0,
                                       format_func=lambda v: f"Automática (2 × meta = {2 * D['ram_meta']} GB)" if v is None else f"{v} GB",
                                       key=pf("ram_futura"))
        ssds = [256, 512, 1024, 2048]
        D["ssd_meta"] = c3.selectbox("Meta de SSD (GB)", ssds, index=ssds.index(P.get("ssd_meta", 512)) if P.get("ssd_meta", 512) in ssds else 1,
                                     key=pf("ssd_meta"))
        pref = P.get("ddr_pref") or {}
        c1, c2 = st.columns(2)
        good = c1.multiselect("Padrões DDR preferidos (nota 10)", m.DDR_TYPES, default=[t for t, v in pref.items() if v >= 10],
                              key=pf("ddr_good"))
        bad = c2.multiselect("Padrões DDR indesejados (nota 0)", [t for t in m.DDR_TYPES if t not in good],
                             default=[t for t, v in pref.items() if v <= 0 and t not in good], key=pf("ddr_bad"))
        D["ddr_pref"] = ({**{t: 10.0 for t in good}, **{t: 0.0 for t in bad}}) or None
        st.caption("Demais padrões valem 5. Sem nenhuma escolha, o item Padrão DDR fica a configurar.")

    with st.expander("Tela", icon=":material/desktop_windows:"):
        use = st.toggle("Definir faixa ideal de tamanho", value=bool(P.get("tela_a")), key=pf("tela_on"))
        if use:
            c1, c2, c3 = st.columns(3)
            D["tela_a"] = opt_number(c1, "De (pol.)", P.get("tela_a") or 14.0, "tela_a", step=0.1, fmt="%.1f")
            D["tela_b"] = opt_number(c2, "Até (pol.)", P.get("tela_b") or 15.6, "tela_b", step=0.1, fmt="%.1f")
            D["tela_t"] = opt_number(c3, "Tolerância até zero (pol.)", P.get("tela_t") or 2.0, "tela_t", step=0.1, fmt="%.1f")
        else:
            D["tela_a"] = D["tela_b"] = D["tela_t"] = None
        c1, c2, c3 = st.columns(3)
        D["proporcao_pref"] = c1.radio("Proporção preferida", ["escritorio", "multimidia"],
                                       index=0 if P.get("proporcao_pref", "escritorio") == "escritorio" else 1,
                                       format_func=lambda v: "Escritório (16:10, 3:2)" if v == "escritorio" else "Multimídia (16:9)",
                                       key=pf("prop"))
        D["hz_curva"] = c2.radio("Taxa de atualização", ["geral", "desempenho"], index=0 if P.get("hz_curva", "geral") == "geral" else 1,
                                 format_func=lambda v: "Uso geral (60 Hz já é bom)" if v == "geral" else "Jogos (exige mais Hz)",
                                 key=pf("hz"))
        spaces = ["sRGB", "DCI-P3", "Adobe RGB", "NTSC"]
        D["espaco_cor"] = c3.selectbox("Espaço de cor de referência", spaces,
                                       index=spaces.index(P.get("espaco_cor", "sRGB")) if P.get("espaco_cor", "sRGB") in spaces else 0,
                                       key=pf("color"), help="Coberturas informadas em outro espaço não são convertidas: ficam N/D.")

    with st.expander("Conectividade e teclado", icon=":material/cable:"):
        c1, c2 = st.columns(2)
        metas = [None, 1, 2, 3]
        D["monitores_meta"] = c1.selectbox("Monitores externos desejados", metas,
                                           index=metas.index(P.get("monitores_meta")) if P.get("monitores_meta") in metas else 0,
                                           format_func=lambda v: "Nenhum em especial" if v is None else str(v), key=pf("mon"),
                                           help="Se houver requisito de monitores, ele define o cenário.")
        D["monitores_interna"] = c2.toggle("Com a tela do notebook ligada", value=bool(P.get("monitores_interna")), key=pf("mon_int"))
        c1, c2, c3 = st.columns(3)
        layouts = ["", "ABNT2", "US / internacional"]
        D["layout_pref"] = c1.selectbox("Layout de teclado preferido", layouts,
                                        index=layouts.index(P.get("layout_pref")) if P.get("layout_pref") in layouts else 0,
                                        format_func=lambda v: v or "A definir", key=pf("layout")) or None
        yn = ["desejado", "indesejado"]
        D["numerico_pref"] = c2.selectbox("Teclado numérico", yn, index=yn.index(P.get("numerico_pref", "desejado")), key=pf("numpad"))
        D["luz_pref"] = c3.selectbox("Teclado iluminado", yn, index=yn.index(P.get("luz_pref", "desejado")), key=pf("light"))

    with st.expander("Mobilidade e conforto", icon=":material/luggage:"):
        c1, c2 = st.columns(2)
        D["bateria_modo"] = c1.radio("Bateria", ["capacidade", "autonomia"], index=0 if P.get("bateria_modo", "capacidade") == "capacidade" else 1,
                                     format_func=lambda v: "Capacidade (Wh)" if v == "capacidade" else "Autonomia medida (h), mesmo protocolo",
                                     key=pf("bat"))
        if D["bateria_modo"] == "autonomia":
            D["bateria_protocolo"] = c2.text_input("Protocolo de autonomia", value=P.get("bateria_protocolo") or "", key=pf("bat_p")) or None
        D["ruido_protocolo"] = c2.text_input("Protocolo de ruído (vazio = aceitar qualquer)", value=P.get("ruido_protocolo") or "",
                                             key=pf("noise_p")) or None
        use = st.toggle("Definir preferência de material", value=bool(P.get("material_pref")), key=pf("mat_on"))
        if use:
            mp = P.get("material_pref") or {"metal": 10, "misto": 7, "plástico": 4}
            c1, c2, c3 = st.columns(3)
            D["material_pref"] = {k: float(col.slider(k.capitalize(), 0, 10, int(mp.get(k, 5)), key=pf(f"mat_{k}")))
                                  for col, k in zip((c1, c2, c3), ("metal", "misto", "plástico"))}
        else:
            D["material_pref"] = None

    with st.expander("Sistema operacional", icon=":material/terminal:"):
        c1, c2, c3 = st.columns(3)
        D["so_pref"] = c1.selectbox("Sistema preferido", OS_OPTIONS, index=OS_OPTIONS.index(P.get("so_pref") or ""),
                                    format_func=lambda v: v or "A definir", key=pf("os")) or None
        D["so_aceitos"] = c2.multiselect("Alternativas aceitas (nota 5)", [o for o in OS_OPTIONS[1:] if o != D["so_pref"]],
                                         default=[o for o in (P.get("so_aceitos") or []) if o != D["so_pref"]], key=pf("os_ok"))
        D["so_modo"] = c3.radio("Avaliar", ["original", "adaptado"], index=0 if P.get("so_modo", "original") == "original" else 1,
                                format_func=lambda v: "Estado original" if v == "original" else "Pacote adaptado (licença orçada)",
                                key=pf("os_mode"))

    with st.expander("Curvas e tabelas de nota", icon=":material/show_chart:"):
        render_curve_editor(P, D)

    related = m.requirement_labels(ss.requirements)
    if related:
        st.markdown("**Metas já definidas em Requisitos mínimos** (somente leitura; altere no menu lateral): "
                    + esc("; ".join(related)) + ".")
    susp = m.suspensions(D, ss.requirements)
    if susp:
        st.caption("Itens suspensos por redundância: " + "; ".join(f"{m.CRITERIA_BY_KEY[k].label} ({v})" for k, v in susp.items()))

    def meaningful(d: dict) -> dict:  # None, [] e {} equivalem a "não definido"
        return {k: v for k, v in d.items() if v not in (None, [], {})}
    D = {k: v for k, v in D.items() if not (v in (None, [], {}) and k not in P and k not in m.BASE_PARAMS)}
    changed = meaningful(D) != meaningful(P) or {k: v for k, v in new_refs.items() if v} != {k: v for k, v in refs.items() if v}
    if not changed:
        return
    st.subheader("Prévia antes de aplicar")
    candidate = {**ss.perfil, "params": D}
    refs_ok = {k: v for k, v in new_refs.items() if v}
    preview = m.evaluate(ctx.rows, candidate, ss.requirements, refs_ok, ss.ajustes)
    render_diff(ctx, ctx.ev, preview)
    c1, c2, _ = st.columns([1, 1, 3])
    c1.button("Aplicar", type="primary", icon=":material/check:", on_click=cb_apply_prefs, args=(D, refs_ok), key=pf("apply"),
              disabled=bool(a and b and a >= b))
    c2.button("Descartar", icon=":material/undo:", on_click=cb_discard_prefs, key=pf("discard"))


def render_curve_editor(P: dict, D: dict) -> None:
    kind = st.radio("Editar", ["Curva", "Tabela"], horizontal=True, key=pf("ce_kind"))
    if kind == "Curva":
        key = st.selectbox("Curva", list(m.CURVES), key=pf("ce_curve"),
                           format_func=lambda k: f"{k} ({m.CURVES[k].unit})")
        pts = m.curve_points(P, key)
        frame = pd.DataFrame(pts, columns=["valor", "nota"])
        edited = st.data_editor(frame, num_rows="dynamic", key=pf(f"ce_c_{key}"), hide_index=True,
                                column_config={"nota": st.column_config.NumberColumn(min_value=0.0, max_value=10.0)})
        new = sorted((float(x), float(y)) for x, y in edited.dropna().values)
        default = [tuple(map(float, p)) for p in m.CURVES[key].points]
        curves = dict(D.get("curvas") or {})
        if len(new) >= 2 and new != default:
            curves[key] = [list(p) for p in new]
        elif new == default:
            curves.pop(key, None)
        D["curvas"] = curves or None
        st.caption("Interpolação linear entre os pontos, limitada às pontas. Padrão: "
                   + m.describe_curve(m.CURVES[key].points, m.CURVES[key].unit, m.CURVES[key].decimals) + ".")
    else:
        key = st.selectbox("Tabela", list(m.TABLES), key=pf("ce_table"))
        values = m.table(P, key)
        frame = pd.DataFrame({"categoria": list(values), "nota": list(values.values())})
        edited = st.data_editor(frame, key=pf(f"ce_t_{key}"), hide_index=True, disabled=["categoria"],
                                column_config={"nota": st.column_config.NumberColumn(min_value=0.0, max_value=10.0)})
        new = {r["categoria"]: float(r["nota"]) for _, r in edited.iterrows() if pd.notna(r["nota"])}
        tables = dict(D.get("tabelas") or {})
        diff = {k: v for k, v in new.items() if abs(v - m.TABLES[key].get(k, -1)) > 1e-9}
        if diff:
            tables[key] = diff
        else:
            tables.pop(key, None)
        D["tabelas"] = tables or None
        st.caption("Padrão: " + m.describe_table(m.TABLES[key]) + ".")


def render_diff(ctx, before: m.Evaluation, after: m.Evaluation) -> None:
    if before.table.empty:
        st.caption("Sem notebooks em análise para comparar.")
        return
    b, a = before.table.set_index("Notebook"), after.table.set_index("Notebook")
    rows = []
    for name in a.index:
        rows.append({"Notebook": ctx.short.get(name, name), "Posição": f"{b.loc[name, 'Posição']}º → {a.loc[name, 'Posição']}º",
                     "Nota": f"{fmt_score(b.loc[name, 'Nota'])} → {fmt_score(a.loc[name, 'Nota'])}",
                     "Δ": a.loc[name, "Nota"] - b.loc[name, "Nota"] if pd.notna(a.loc[name, "Nota"]) and pd.notna(b.loc[name, "Nota"]) else None,
                     "Estado": a.loc[name, "Estado"]})
    frame = pd.DataFrame(rows)
    st.dataframe(frame, hide_index=True, width="stretch",
                 column_config={"Δ": st.column_config.NumberColumn("Variação", format="%+.1f")})
    if before.recommendation != after.recommendation:
        st.caption(f"Recomendação: {ctx.short.get(before.recommendation, before.recommendation or 'nenhuma')} → "
                   f"{ctx.short.get(after.recommendation, after.recommendation or 'nenhuma')}.")


def render_profile_compare(ctx) -> None:
    ss = st.session_state
    others = [n for n in profile_names() if n != ss.perfil["nome"]]
    other = st.selectbox("Comparar o perfil atual com", others, key="w_cmp_other")
    src = saved_profile(other)
    if src is None or not ctx.rows:
        st.info("Escolha ao menos um notebook em Notebooks em análise.")
        return
    ev_b = m.evaluate(ctx.rows, src, ss.requirements, ss.referencias, ss.ajustes)
    ev_a = ctx.ev
    groups = pd.DataFrame({
        f"{ss.perfil['nome']} (atual)": [fmt_pct(ev_a.effective_groups.get(g, 0) * 100) for g in m.GROUP_ORDER],
        other: [fmt_pct(ev_b.effective_groups.get(g, 0) * 100) for g in m.GROUP_ORDER],
    }, index=m.GROUP_ORDER)
    c1, c2 = st.columns([1, 1.4], gap="large")
    c1.markdown("**Participação efetiva dos grupos**")
    c1.dataframe(groups, width="stretch")
    c2.markdown("**Ranking em cada perfil**")
    with c2:
        render_diff(ctx, ev_a, ev_b)
    st.caption("A comparação usa os mesmos requisitos, referências de preço e notas manuais. Na coluna de variação, "
               "o primeiro valor é o do perfil atual; o segundo, o do outro perfil.")


# ---------------------------------------------------------------------------
# Notas
# ---------------------------------------------------------------------------
def scores_heatmap(ctx) -> go.Figure:
    ev, names = ctx.ev, ctx.order
    keys = list(reversed(m.CRITERION_KEYS))
    known_z, missing_z, text, hover = [], [], [], []
    for key in keys:
        known_row, missing_row, text_row, hover_row = [], [], [], []
        for n in names:
            sign = mark(ev, n, key)
            value = float(ev.mid.loc[n, key])
            gray = sign == "?"
            known_row.append(None if gray else value)
            missing_row.append(value if gray else None)
            text_row.append("?" if gray else fmt_score(value) + (f" {sign}" if sign else ""))
            note = ev.notes.loc[n, key]
            hover_row.append(f"{esc(m.spec_text(ctx.by_name[n], key))}<br>Intervalo: {fmt_range(ev.lo.loc[n, key], ev.hi.loc[n, key])}"
                             f" · {esc(origin_text(ev, n, key))}" + (f"<br><i>{esc(note)}</i>" if note else ""))
        known_z.append(known_row)
        missing_z.append(missing_row)
        text.append(text_row)
        hover.append(hover_row)
    x = ["<br>".join(wrap_label(ctx.short[n], max(8, min(16, 64 // max(len(names), 1))))) for n in names]
    y = [m.CRITERIA_BY_KEY[k].label + ("" if ev.W[k] > 0 else " (fora)") for k in keys]
    common = dict(x=x, y=y, text=text, customdata=hover, texttemplate="%{text}", textfont=dict(size=12, color=INK),
                  xgap=2, ygap=2, hovertemplate="<b>%{y}</b><br>%{x}<br>%{customdata}<br>Projeção: <b>%{z:.1f}</b><extra></extra>")
    fig = go.Figure()
    fig.add_heatmap(z=known_z, zmin=0, zmax=10, colorscale=[[0, ui.color("score-low")], [0.5, ui.color("score-mid")], [1, ui.color("score-high")]],
                    showscale=False, **common)
    fig.add_heatmap(z=missing_z, zmin=0, zmax=10, colorscale=[[0, MISSING_BG], [1, MISSING_BG]], showscale=False, **common)
    fig.update_layout(height=24 * len(keys) + 150, margin=dict(l=10, r=10, t=10, b=10),
                      xaxis=dict(side="top", tickangle=0, automargin=True, tickfont=dict(size=11)), yaxis=dict(automargin=True))
    return fig


def parse_note(text) -> float | None:
    s = str(text or "").strip().replace(",", ".")
    if not s:
        return None
    try:
        return float(min(10.0, max(0.0, float(s))))
    except ValueError:
        return None


def page_scores(ctx) -> None:
    ss = st.session_state
    header("Como cada característica foi avaliada",
           "Notas de 0 a 10 por curvas absolutas: acrescentar ou tirar um notebook não muda a nota dos outros. "
           "Passe o mouse (ou toque) sobre uma célula para ver a especificação, o intervalo e a origem.")
    if not ctx.rows:
        st.info("Escolha ao menos um notebook em Notebooks em análise, no menu lateral.")
        return
    score_key()
    plot(scores_heatmap(ctx), key="scores_heatmap")
    st.caption("✎ nota manual · ≈ estimativa ou referência (com intervalo) · ? dado ausente (0 a 10, projeção 5) · "
               "– não se aplica. “(fora)” marca itens sem peso efetivo neste perfil.")

    st.subheader("Revisar, simular ou ajustar um critério")
    ev = ctx.ev
    key = st.selectbox("Critério", m.CRITERION_KEYS, key="score_crit", format_func=criterion_option)
    crit = m.CRITERIA_BY_KEY[key]
    status = (f" · {chip(ev.suspended[key], 'warn')}" if key in ev.suspended else
              f" · {chip('a configurar: ' + ev.pending_params[key], 'warn')}" if key in ev.pending_params else
              f" · peso final {fmt_pct(ev.W[key] * 100, 1)}")
    callout(f"<b>Regra:</b> {esc(safe_rule(crit, ss.perfil['params']))}{status}", "info")
    profile = ss.perfil["nome"]
    scope_labels = {"*": "todos os perfis", profile: f"só o perfil “{profile}”"}
    scope = st.radio("Valer para", list(scope_labels), format_func=scope_labels.get, horizontal=True, key="nt_scope",
                     help="Uma nota manual do perfil prevalece sobre a geral.")
    current = {a["id"]: a["nota"] for a in ss.ajustes if a.get("criterio") == key and a.get("perfil") == scope
               and str(a.get("versao")) == m.MODEL_VERSION}
    data = []
    for name in ctx.order:
        iid = ev.ids[name]
        data.append({
            "_id": iid, "Notebook": ctx.short[name], "Especificação": m.spec_text(ctx.by_name[name], key),
            "Automática": fmt_range(ev.lo.loc[name, key], ev.hi.loc[name, key]) if not ev.manual.loc[name, key]
            else fmt_range(ev.auto_mid.loc[name, key], ev.auto_mid.loc[name, key]),
            "Origem": ("dado ausente" if ev.status.loc[name, key] == m.UNKNOWN else origin_text(ev, name, key)) +
                      (f" · {ev.notes.loc[name, key]}" if ev.notes.loc[name, key] else ""),
            "Nota manual": "" if iid not in current else sc.fmt_num(float(current[iid]), 1),
        })
    frame = pd.DataFrame(data)
    st.caption("Automática: intervalo da regra antes de qualquer ajuste (quando há incerteza, de mín. a máx.). "
               "Digite uma nota de 0 a 10 na coluna Nota manual para simular; apague para voltar à regra automática.")
    edited = st.data_editor(
        frame, hide_index=True, width="stretch", key=f"ed_scores_{key}_{scope}_{ss.epoch}",
        column_order=["Notebook", "Especificação", "Automática", "Origem", "Nota manual"],
        disabled=["Notebook", "Especificação", "Automática", "Origem"],
        column_config={"Especificação": st.column_config.TextColumn(width="large"),
                       "Origem": st.column_config.TextColumn(width="medium"),
                       "Nota manual": st.column_config.TextColumn(validate=r"^\s*(10([,.]0+)?|\d([,.]\d+)?)?\s*$")})
    proposal = copy.deepcopy(ss.ajustes)
    history: list[dict] = []
    changes = 0
    for _, r in edited.iterrows():
        new = parse_note(r["Nota manual"])
        old = current.get(r["_id"])
        if (new is None and old is None) or (new is not None and old is not None and abs(new - float(old)) < 1e-9):
            continue
        proposal = editing.set_override(proposal, history, r["_id"], key, scope, new)
        changes += 1
    if changes:
        st.markdown(f"**Simulação: {changes} nota(s) alterada(s).** Nada foi gravado ainda.")
        sim = m.evaluate(ctx.rows, ss.perfil, ss.requirements, ss.referencias, proposal)
        render_diff(ctx, ev, sim)
        c1, c2, _ = st.columns([1, 1, 3])
        if c1.button("Aplicar notas", type="primary", icon=":material/check:", key="nt_apply"):
            ss.historico_ajustes.extend(history)
            ss.ajustes = proposal
            ss.epoch += 1
            toast(f"{changes} nota(s) atualizada(s).", ":material/grading:")
            st.rerun()
        if c2.button("Descartar", icon=":material/undo:", key="nt_discard"):
            ss.epoch += 1
            st.rerun()
    in_scope = [a for a in ss.ajustes if a.get("criterio") == key and a.get("perfil") == scope]
    if in_scope and not changes:
        if st.button(f"Voltar à regra automática neste critério ({len(in_scope)} nota(s), {scope_labels[scope]})",
                     icon=":material/undo:", key="nt_revert"):
            ss.ajustes = editing.retire(ss.ajustes, ss.historico_ajustes,
                                        lambda a: not (a.get("criterio") == key and a.get("perfil") == scope), "voltou à regra automática")
            ss.epoch += 1
            st.rerun()
    if ss.historico_ajustes or ss.ajustes:
        with st.expander(f"Notas manuais ativas ({len(ss.ajustes)}) e histórico ({len(ss.historico_ajustes)})", icon=":material/history:"):
            def describe(a):
                return {"Notebook": ctx.short_by_id.get(a.get("id"), a.get("id")),
                        "Critério": m.CRITERIA_BY_KEY[a["criterio"]].label if a.get("criterio") in m.CRITERIA_BY_KEY else a.get("criterio_v1", a.get("criterio")),
                        "Escopo": "todos os perfis" if a.get("perfil") == "*" else a.get("perfil"),
                        "Nota": a.get("nota"), "Quando": a.get("quando", ""), "Motivo": a.get("motivo", "")}
            if ss.ajustes:
                st.markdown("**Ativas**")
                st.dataframe(pd.DataFrame([describe(a) for a in ss.ajustes]).drop(columns="Motivo"), hide_index=True, width="stretch")
            if ss.historico_ajustes:
                st.markdown("**Histórico** (substituídas, revertidas ou não migradas)")
                st.dataframe(pd.DataFrame([describe(a) for a in reversed(ss.historico_ajustes)]), hide_index=True, width="stretch")


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------
def render_group_chart(ctx, height_per_item: int = 48) -> None:
    gp = ctx.ev.group_points()
    shown = [g for g in m.GROUP_ORDER if g in gp.columns and gp[g].abs().sum() > 0]
    st.html(group_legend(shown))
    order = list(reversed(ctx.order))
    t = ctx.table.set_index("Notebook")
    prefix = {m.OK: "", m.PENDING: "? ", m.FAIL: "✕ "}
    labels = ["<br>".join(wrap_label(prefix[t.loc[n, "Estado"]] + ctx.short[n], 18)) for n in order]
    fig = go.Figure()
    for group in shown:
        fig.add_bar(x=[gp.loc[n, group] for n in order], y=labels, orientation="h", name=group,
                    marker=dict(color=GROUP_COLORS[group], line=dict(color=ui.color("paper"), width=2)),
                    hovertemplate=f"<b>%{{y}}</b><br>{group}: %{{x:.1f}} pts<extra></extra>")
    totals = [float(ctx.ev.total[n]) for n in order]
    lo = [float(ctx.ev.total_lo[n]) for n in order]
    hi = [float(ctx.ev.total_hi[n]) for n in order]
    fig.add_scatter(x=totals, y=labels, mode="markers", marker=dict(size=1, color=INK), showlegend=False,
                    error_x=dict(type="data", symmetric=False, array=[h - t_ for h, t_ in zip(hi, totals)],
                                 arrayminus=[t_ - l for l, t_ in zip(lo, totals)], color=INK, thickness=1.2, width=4),
                    hovertemplate="Intervalo do total: %{customdata}<extra></extra>",
                    customdata=[fmt_range(l, h) for l, h in zip(lo, hi)])
    fig.add_scatter(x=hi, y=labels, mode="text", text=[fmt_score(v) for v in totals], textposition="middle right",
                    textfont=dict(size=13, color=INK, family=ui.font("outlier")), showlegend=False, hoverinfo="skip")
    fig.update_layout(barmode="stack", height=max(200, height_per_item * len(order) + 60), margin=dict(l=10, r=10, t=10, b=10),
                      showlegend=False, xaxis=dict(range=[0, max(100, max(hi or [0]) + 8)], gridcolor=GRID, title=None),
                      yaxis=dict(automargin=True))
    plot(fig, key="contrib_chart")


def ranking_table_html(ctx) -> str:
    t, ev = ctx.table, ctx.ev
    price_on = ev.W.get("preco", 0) > 0
    head = ["#", "Notebook", "Estado", "Nota", "Intervalo", "Técnica", "Custo", "Cobertura"]
    tips = {"Técnica": "Mesma conta sem o item Preço, renormalizada.",
            "Intervalo": "Do pior ao melhor caso para os dados incertos ou ausentes.",
            "Cobertura": "Parcela do peso apoiada em dados confirmados. Abaixo, a origem do restante: ref. = referência, "
                         "est. = estimado, man. = nota manual, lac. = lacuna (dado ausente)."}
    ths = "".join((f'<th scope="col" title="{tips[h]}">' if h in tips else '<th scope="col">') + f"{h}</th>" for h in head)
    body = []
    for _, r in t.iterrows():
        name = r["Notebook"]
        s = ev.shares.loc[name]
        rest = " · ".join(f"{lbl} {s[col]:.0f}%" for col, lbl in (("referência", "ref."), ("estimado", "est."),
                                                                 ("manual", "man."), ("lacuna", "lac.")) if s[col] >= 0.5)
        reasons = r["Falhas"] if r["Estado"] == m.FAIL else r["Pendências"]
        cost = fmt_cost(r["Custo"], r["Custo completo"]) + (" · econômico provisório" if r["Econômico provisório"] else "")
        cells = [f'<td class="num">{r["Posição"]}º{" =" if r["Empate"] else ""}</td>',
                 f'<th scope="row">{esc(ctx.short[name])}<span class="sub">{esc(config_of(ctx.by_name[name]))}</span></th>',
                 f'<td>{state_chip(r["Estado"])}' + (f'<span class="sub">{esc(reasons)}</span>' if reasons else "") + "</td>",
                 f'<td class="num score"><span class="bar"><i style="width:{max(0.0, min(100.0, float(r["Nota"] or 0))):.1f}%"></i></span>'
                 f'{fmt_score(r["Nota"])}</td>',
                 f'<td class="num">{fmt_range(r["Mín"], r["Máx"])}</td>',
                 f'<td class="num">{fmt_score(r["Nota técnica"])}</td>',
                 f'<td class="num">{esc(cost)}</td>' if price_on or pd.notna(r["Custo"]) else '<td class="num">—</td>',
                 f'<td class="num">{fmt_pct(r["Cobertura"])}<span class="sub">{esc(rest)}</span></td>']
        body.append(f'<tr class="{"out" if r["Estado"] == m.FAIL else ""}">{"".join(cells)}</tr>')
    return (f'<div class="nd-table-wrap short"><table class="nd-rt"><thead><tr>{ths}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def page_ranking(ctx) -> None:
    ss = st.session_state
    ev, t = ctx.ev, ctx.table
    header("Resultado da sua ponderação",
           f"Perfil: <b>{esc(profile_label(ss.perfil['nome']))}</b>. O total de 0 a 100 soma 10 × peso final × nota de cada item. "
           "A ordem é: quem atende, quem está a confirmar, quem não atende; dentro de cada estado, a nota.")
    if t.empty:
        st.info("Escolha ao menos um notebook em Notebooks em análise, no menu lateral.")
        return
    price_pending_callout(ctx)
    if ev.recommendation:
        name = ev.recommendation
        text = f"<b>Recomendação: {esc(ctx.short[name])}.</b> "
        if ev.uncertain_lead:
            text += ("<b>Liderança incerta:</b> o pior caso do 1º apto fica abaixo do melhor caso de outro apto. "
                     "Confirme os dados com mais influência (página Resumo) antes de decidir. ")
        if ev.technical_leader and ev.technical_leader != name:
            text += f"O líder técnico (sem preço) é <b>{esc(ctx.short[ev.technical_leader])}</b>. "
        if ev.recommendation_note:
            text += esc(ev.recommendation_note)
        callout(text, "warn" if ev.uncertain_lead else "good")
    else:
        callout(f"<b>Sem recomendação.</b> {esc(ev.recommendation_note)}", "warn")
    if t["Empate"].any():
        callout("<b>Empate exato</b> (marcado com =): a ordem segue cobertura confirmada, depois menor custo completo e, por fim, "
                "o identificador estável do cadastro.", "info")

    podium = t.head(3)
    cards = []
    for i, (_, r) in enumerate(podium.iterrows()):
        name = r["Notebook"]
        good, bad = m.strengths_weaknesses(ev, name, 2)
        meta = (f'<dl class="nd-meta"><div><dt>Custo</dt><dd>{esc(fmt_cost(r["Custo"], r["Custo completo"]))}</dd></div>'
                f'<div><dt>Intervalo</dt><dd>{fmt_range(r["Mín"], r["Máx"])}</dd></div>'
                f'<div><dt>Técnica</dt><dd>{fmt_score(r["Nota técnica"])}</dd></div>'
                f'<div><dt>Cobertura</dt><dd>{fmt_pct(r["Cobertura"])}</dd></div></dl>')
        state = "" if r["Estado"] == m.OK else state_chip(r["Estado"])
        cards.append(
            f'<div class="nd-pod{" first" if i == 0 else ""}"><div class="pos">{r["Posição"]}º lugar {state}</div>'
            f'<div class="name">{esc(ctx.short[name])}</div><div class="cfg">{esc(config_of(ctx.by_name[name]))}</div>'
            f'<div class="sc">{fmt_score(r["Nota"])} <span>de 100</span></div>{meta}'
            + '<div class="nd-chips">' + "".join(chip("+ " + g, "good") for g in good)
            + "".join(chip("− " + b, "bad") for b in bad) + "</div></div>")
    rest = f'<div class="nd-rest">{"".join(cards[1:])}</div>' if len(cards) > 1 else ""
    st.html(f'<div class="nd-podium">{cards[0]}{rest}</div>')

    st.subheader("De onde vem cada nota")
    st.caption("Cada barra soma os pontos de cada grupo; o traço mostra o intervalo do total (pior e melhor caso dos dados incertos).")
    render_group_chart(ctx)

    st.subheader("Tabela completa")
    st.html(ranking_table_html(ctx))
    table = t.copy()
    table["Notebook"] = table["Notebook"].map(ctx.short)
    st.download_button("Baixar ranking (CSV)", table.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       "ranking_notebooks.csv", "text/csv", icon=":material/download:")

    st.subheader("A decisão é robusta?")
    positions = preset_positions(ctx, {n: m.PRESETS[n] for n in m.PRESET_ORDER})
    first = t.iloc[0]["Notebook"]
    wins = int((positions.loc[first] == 1).sum())
    kind = "good" if wins >= len(m.PRESETS) * 0.7 else "warn"
    callout(f"<b>{esc(ctx.short[first])}</b> fica em 1º lugar em <b>{wins} de {len(m.PRESETS)}</b> perfis prontos. "
            + ("Escolha consistente: não depende de ajuste fino dos pesos." if kind == "good"
               else "O primeiro lugar muda conforme o perfil: vale pensar bem no que pesa mais para você."), kind)
    st.html(robustness_html(ctx, positions))
    st.caption("Mesmos requisitos, referências de preço e notas manuais; muda só o perfil.")
    with st.expander("Ver a posição em cada perfil", icon=":material/table_chart:"):
        st.html(robustness_html(ctx, positions, detail=True))

    st.subheader("Custo-benefício")
    priced = t[t["Custo completo"] & t["Custo"].notna() & t["Nota técnica"].notna()]
    if len(priced) < 2:
        callout("O gráfico precisa de ao menos dois notebooks com <b>custo completo</b> (preço, frete e custos indispensáveis). "
                "Custos provisórios não entram.", "info")
        st.page_link(PAGES["items"], label="Completar custos em Equipamentos", icon=":material/sell:")
    else:
        render_value_chart(ctx, priced)


def robustness_html(ctx, positions: pd.DataFrame, detail: bool = False) -> str:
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
    pts = priced.sort_values("Custo")
    frontier, best = [], -1.0
    for _, r in pts.iterrows():
        if r["Nota técnica"] > best + 1e-9:
            frontier.append(r["Notebook"])
            best = r["Nota técnica"]
    on = pts["Notebook"].isin(frontier)
    fig = go.Figure()
    fr = pts[on]
    fig.add_scatter(x=fr["Custo"], y=fr["Nota técnica"], mode="lines", line=dict(color=ui.color("accent"), width=2),
                    hoverinfo="skip", showlegend=False)
    for flag, name, color in ((True, "Melhor opção para o custo", ui.color("accent")), (False, "Existe opção melhor e mais barata", MUTED)):
        sub = pts[on == flag]
        if sub.empty:
            continue
        fig.add_scatter(x=sub["Custo"], y=sub["Nota técnica"], mode="markers+text", name=name,
                        text=[ctx.short[n] for n in sub["Notebook"]], textposition="top center", textfont=dict(size=12, color=INK_2),
                        marker=dict(size=13, color=color, line=dict(color=PLATE, width=2)),
                        customdata=[[sc.fmt_brl(p), t / (p / 1000)] for p, t in zip(sub["Custo"], sub["Nota técnica"])],
                        hovertemplate="<b>%{text}</b><br>%{customdata[0]}<br>Nota técnica %{y:.1f}"
                                      "<br>%{customdata[1]:.2f} pts por R$ 1.000<extra></extra>")
    span_x = float(pts["Custo"].max() - pts["Custo"].min()) or float(pts["Custo"].max()) * 0.1
    span_y = float(pts["Nota técnica"].max() - pts["Nota técnica"].min()) or 5.0
    fig.update_layout(height=460, margin=dict(l=10, r=10, t=30, b=10), legend=dict(orientation="h", y=-0.2, x=0),
                      xaxis=dict(title="Custo total (R$)", gridcolor=GRID, tickprefix="R$ ", separatethousands=True, automargin=True,
                                 range=[pts["Custo"].min() - span_x * 0.18, pts["Custo"].max() + span_x * 0.18]),
                      yaxis=dict(title="Nota técnica (sem preço)", gridcolor=GRID, automargin=True,
                                 range=[pts["Nota técnica"].min() - span_y * 0.15, pts["Nota técnica"].max() + span_y * 0.2]))
    plot(fig, key="value_chart")
    st.caption("A linha liga as opções que nenhuma outra supera custando menos (fronteira de Pareto). Só entram custos completos.")


# ---------------------------------------------------------------------------
# Resumo (detalhe por notebook)
# ---------------------------------------------------------------------------
def known(value) -> str:
    return "" if sc.is_unknown(value) else fmt_value(value)


def with_unit(value, unit: str) -> str:
    return "N/D" if sc.is_unknown(value) else f"{fmt_value(value)} {unit}"


def detail_frame(ctx, name: str) -> pd.DataFrame:
    ev = ctx.ev
    rows = []
    for k in m.CRITERION_KEYS:
        c = m.CRITERIA_BY_KEY[k]
        state = ("suspenso" if k in ev.suspended else "a configurar" if k in ev.pending_params else "") if ev.W[k] == 0 else ""
        rows.append({"Grupo": c.group, "Critério": c.label, "Peso local": ev.configured.get(k, 0.0), "Peso final (%)": ev.W[k] * 100,
                     "Nota": float(ev.mid.loc[name, k]), "Intervalo": fmt_range(ev.lo.loc[name, k], ev.hi.loc[name, k]),
                     "Pontos": float(ev.points.loc[name, k]), "Origem": origin_text(ev, name, k),
                     "Observação": "; ".join(x for x in (state, ev.notes.loc[name, k], m.spec_text(ctx.by_name[name], k)) if x)})
    return pd.DataFrame(rows)


def page_summary(ctx) -> None:
    header("Cada notebook em detalhe",
           "Na ordem do ranking. Estado, total com intervalo, cobertura e, item a item, peso, nota, origem e pontos. "
           "Pontos fortes e fracos comparam com os demais em análise (explicação, não cálculo).")
    if not ctx.rows:
        st.info("Escolha ao menos um notebook em Notebooks em análise, no menu lateral.")
        return
    ev = ctx.ev
    t = ctx.table.set_index("Notebook")
    for name in ctx.order:
        row, r = ctx.by_name[name], t.loc[name]
        good, bad = m.strengths_weaknesses(ev, name)
        summary = row.get("Resumo")
        if sc.is_unknown(summary):
            hi, lo = row.get("Destaques objetivos"), row.get("Limitações / ressalvas")
            summary = " ".join(x for x in (None if sc.is_unknown(hi) else f"{hi}.", None if sc.is_unknown(lo) else f"Atenção: {lo}.") if x) \
                or "Sem resumo cadastrado."
        s = ev.shares.loc[name]
        specs = [("Estado", r["Estado"]), ("Custo", fmt_cost(r["Custo"], r["Custo completo"])),
                 ("Intervalo", fmt_range(r["Mín"], r["Máx"])), ("Técnica", fmt_score(r["Nota técnica"])),
                 ("Cobertura", fmt_pct(r["Cobertura"])),
                 ("Origem do peso", f"{s['confirmado']:.0f}% conf. · {s['referência'] + s['estimado']:.0f}% ref./est. · "
                                    f"{s['manual']:.0f}% manual · {s['lacuna']:.0f}% lacuna"),
                 ("CPU", known(row.get("CPU")) or "N/D"), ("GPU", known(row.get("GPU")) or "N/D"),
                 ("Tela", " ".join(x for x in (with_unit(row.get("Tela (pol.)"), "pol."), known(row.get("Proporção")),
                                               known(row.get("Painel"))) if x)),
                 ("Peso", with_unit(row.get("Peso (kg)"), "kg"))]
        swing = ev.swing(name)
        swing = swing[swing > 0.05].head(3)
        links = [(lbl, safe_url(row.get(col))) for lbl, col in (("Ver anúncio", "Link do anúncio"), ("Ver ficha técnica", "Fonte técnica principal"))]
        reasons = r["Falhas"] if r["Estado"] == m.FAIL else r["Pendências"]
        card = (
            f'<div class="nd-card{" out" if r["Estado"] == m.FAIL else ""}"><div class="nd-card-head"><div class="nd-rank">{r["Posição"]}º</div>'
            f'<div><div class="nd-card-title">{esc(ctx.short[name])}</div><div class="nd-card-sub">{esc(config_of(row))}</div></div>'
            f'<div class="nd-score">{fmt_score(r["Nota"])}<small>de 100</small></div></div>'
            + (f'<div>{state_chip(r["Estado"], reasons)}</div>' if r["Estado"] != m.OK else "")
            + f'<p>{esc(str(summary))}</p>'
            '<dl class="nd-specs">' + "".join(f'<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>' for k, v in specs) + "</dl>"
            '<div class="nd-pc"><div class="pro"><div class="h">Pontos fortes</div><ul>'
            + ("".join(f"<li>{esc(g)}</li>" for g in good) or "<li>—</li>") + '</ul></div><div class="con"><div class="h">Pontos fracos</div><ul>'
            + ("".join(f"<li>{esc(b)}</li>" for b in bad) or "<li>—</li>") + "</ul></div></div>"
            + ('<p class="nd-note"><b>Confirmar primeiro</b> (o que mais pode mudar o total): '
               + esc("; ".join(f"{m.CRITERIA_BY_KEY[k].label} (até {fmt_score(v)} pts)" for k, v in swing.items())) + ".</p>"
               if not swing.empty else "")
            + ('<div class="nd-links">' + "".join(f'<a href="{esc(u)}" target="_blank" rel="noopener">{lbl}</a>' for lbl, u in links if u) + "</div>"
               if any(u for _, u in links) else "")
            + "</div>")
        st.html(card)
        with st.expander(f"Item a item: {ctx.short[name]}", icon=":material/list_alt:"):
            frame = detail_frame(ctx, name)
            st.dataframe(frame, hide_index=True, width="stretch",
                         column_config={"Peso local": st.column_config.NumberColumn(format="%.0f"),
                                        "Peso final (%)": st.column_config.NumberColumn(format="%.1f"),
                                        "Nota": st.column_config.NumberColumn(format="%.1f"),
                                        "Pontos": st.column_config.NumberColumn(format="%.2f"),
                                        "Observação": st.column_config.TextColumn(width="large")})
            st.caption(f"Soma dos pontos: {fmt_score(frame['Pontos'].sum(), 2)} = total {fmt_score(ev.total[name], 2)}.")
    with st.expander("Como interpretar", icon=":material/info:"):
        st.markdown(
            "1. **Requisitos mínimos** separam três estados: *Atende*, *A confirmar* (falta comprovar) e *Não atende*.\n"
            "2. **Peso final** = importância do grupo ÷ soma dos grupos ativos × peso local ÷ soma do grupo. "
            "**Pontos** = 10 × peso final × nota.\n"
            "3. **Intervalo**: dados ausentes valem de 0 a 10 (projeção 5); estimativas têm a sua faixa. "
            "**Cobertura** é a parcela do peso apoiada em dados confirmados.\n"
            "4. O ranking organiza a decisão, mas não substitui preço atualizado, garantia, reputação do vendedor e a leitura do anúncio.")


# ---------------------------------------------------------------------------
# Equipamentos
# ---------------------------------------------------------------------------
def save_item(original_id: str | None) -> None:
    """Callback do formulário: valida e grava o item (novo ou editado). O ID nunca muda numa edição."""
    ss = st.session_state
    prefix = ss.get("_form_prefix", "")
    parsed = {}
    for col in SPEC_COLUMNS:
        text = str(ss.get(f"{prefix}{col}", "")).strip()
        if not text:
            parsed[col] = "N/D"
        elif col in NUMERIC_FIELDS:
            number = sc.parse_number(text, money=(col in MONEY_FIELDS))
            parsed[col] = (int(number) if float(number).is_integer() else number) if number is not None else text
        else:
            parsed[col] = text
    if sc.is_unknown(parsed.get("GPU")):
        parsed["GPU"] = sc.resolved_gpu(parsed)
    new_name = str(parsed[MODEL_COL]).strip()
    if sc.is_unknown(new_name):
        ss.form_error = "Preencha **Modelo / configuração**: é o nome do notebook."
        return
    by_id = {r[ID_COL]: r for r in ss.inventory}
    if any(str(r[MODEL_COL]) == new_name and r[ID_COL] != original_id for r in ss.inventory):
        ss.form_error = "Já existe um notebook com esse Modelo / configuração."
        return
    ss.form_error = None
    item = sc.normalize_item(parsed, SPEC_COLUMNS)
    if original_id and original_id in by_id:
        old = by_id[original_id]
        item[ID_COL] = original_id
        for col in SPEC_COLUMNS:
            if sc.norm(old.get(col)) != sc.norm(item.get(col)):
                ss.ajustes = editing.drop_dependent(ss.ajustes, ss.historico_ajustes, original_id, col)
        ss.inventory = [item if r[ID_COL] == original_id else r for r in ss.inventory]
        toast(f"“{new_name}” atualizado.")
    else:
        rid = m.item_id({MODEL_COL: new_name})
        while rid in by_id:
            rid += "x"
        item[ID_COL] = rid
        ss.inventory.append(item)
        original_id = rid
        toast(f"“{new_name}” cadastrado.")
    ss.edit_choice = original_id
    ss.epoch += 1


def page_items(ctx) -> None:
    ss = st.session_state
    header("Cadastro de notebooks",
           "Cadastre, edite, atualize preços e custos e faça backup. Campos vazios viram N/D; números aceitam vírgula decimal.")
    if ss.get("read_only"):
        callout(f"<b>Somente leitura.</b> {esc(ss.read_only)} Corrija ou restaure o arquivo antes de editar: nada será gravado por cima.", "bad")
    t_list, t_prices, t_form, t_backup = st.tabs([":material/list: Cadastrados", ":material/sell: Preços e custos",
                                                  ":material/edit: Cadastrar / editar", ":material/save: Backup"])
    with t_list:
        excluded = set(ss.excluidos)
        overview = pd.DataFrame([{
            "Em análise": r[ID_COL] not in excluded,
            "Notebook": ctx.short_by_id[r[ID_COL]], "Configuração": config_of(r),
            "Preço (R$)": sc.fmt_num(m.money(r, PRICE_COL), 2) if m.money(r, PRICE_COL) else "",
            "CPU": "" if sc.is_unknown(r.get("CPU")) else str(r.get("CPU")),
            **{label: sc.number_field(r, field) for label, field in editing.TABLE_NUMBERS.items()},
        } for r in ctx.inventory])
        key = f"ed_items_{ss.epoch}"
        st.data_editor(
            overview, hide_index=True, width="stretch", key=key, num_rows="delete",
            on_change=cb_items_table, args=(ctx.ids, key), disabled=["Notebook", "Configuração"],
            column_config={
                "Em análise": st.column_config.CheckboxColumn(help="Marque ou desmarque quem entra nas análises."),
                "Notebook": st.column_config.TextColumn(pinned=True),
                "Configuração": st.column_config.TextColumn(help="Montada a partir de CPU, RAM, SSD e GPU dedicada cadastradas."),
                "Preço (R$)": st.column_config.TextColumn(help="Ex.: 3.499,90 ou 3499. Vazio = sem preço."),
                "CPU": st.column_config.TextColumn(help="Ex.: Intel Core i5-1335U."),
                "PassMark multi": st.column_config.NumberColumn(format="%d", min_value=0, step=1, help=FIELD_HELP["CPU PassMark (multi)"]),
                "PassMark single": st.column_config.NumberColumn(format="%d", min_value=0, step=1, help=FIELD_HELP["CPU PassMark (single)"]),
                "RAM (GB)": st.column_config.NumberColumn(format="%d", min_value=0, step=1),
                "SSD (GB)": st.column_config.NumberColumn(format="%d", min_value=0, step=1),
                "Tela (pol.)": st.column_config.NumberColumn(format="%.1f", min_value=0),
                "Peso (kg)": st.column_config.NumberColumn(format="%.2f", min_value=0),
            })
        st.caption("Dê dois cliques numa célula para editar; a mudança vale na hora e descarta as notas manuais que dependiam "
                   "do campo. Para remover, marque a linha pela borda esquerda e use a lixeira. Demais campos: aba Cadastrar / editar.")
        if ss.get("table_error"):
            st.error(ss.table_error)
        pending = [i for i in ss.get("pending_removal", []) if i in ctx.by_id]
        if pending:
            listed = ", ".join(f"“{ctx.short_by_id[i]}”" for i in pending)
            callout(f"<b>Remover {esc(listed)}?</b> Não dá para desfazer, exceto restaurando um backup.", "warn")
            c1, c2, _ = st.columns([1, 1, 3])
            c1.button("Remover", type="primary", icon=":material/delete:", on_click=cb_confirm_removal, args=(ctx.short_by_id,),
                      key="confirm_removal")
            c2.button("Cancelar", on_click=cb_cancel_removal, key="cancel_removal")

    with t_prices:
        st.caption("Custo total = preço + frete + custos indispensáveis − descontos confirmados. Frete ou custos em branco deixam o "
                   "custo provisório: o item concorre, mas não pode ser recomendado. Aceita “incluso” ou “grátis” (vale 0).")
        cols = [PRICE_COL, "Frete (R$)", "Custos indispensáveis (R$)", "Descontos confirmados (R$)"]
        labels = {PRICE_COL: "Preço (R$)", "Frete (R$)": "Frete (R$)", "Custos indispensáveis (R$)": "Custos indisp. (R$)",
                  "Descontos confirmados (R$)": "Descontos (R$)"}
        def money_text(r, col):
            v = r.get(col, "N/D")
            if sc.is_unknown(v):
                return ""
            n = m.money(r, col)
            return sc.fmt_num(n, 2) if isinstance(v, (int, float)) and n is not None else str(v)
        frame = pd.DataFrame([{"_id": r[ID_COL], "Notebook": ctx.short_by_id[r[ID_COL]],
                               **{labels[c]: money_text(r, c) for c in cols},
                               "Custo total": fmt_cost(*m.total_cost(r)[:2]),
                               "Link do anúncio": safe_url(r.get("Link do anúncio")) or ""} for r in ctx.inventory])
        form = st.form(f"form_prices_{ss.epoch}", border=False)
        edited = form.data_editor(frame, hide_index=True, width="stretch", key=f"ed_prices_{ss.epoch}",
                                  column_order=["Notebook"] + [labels[c] for c in cols] + ["Custo total", "Link do anúncio"],
                                  disabled=["Notebook", "Custo total"],
                                  column_config={
                                      "Custo total": st.column_config.TextColumn(help="Calculado. Atualiza ao salvar."),
                                      "Link do anúncio": st.column_config.LinkColumn(width="medium", validate=r"^https?://.*",
                                                                                     display_text=r"https?://(?:www\.)?([^/]+)"),
                                  })
        if form.form_submit_button("Salvar preços, custos e links", type="primary", icon=":material/check:"):
            invalid = []
            for _, r in edited.iterrows():
                item = ctx.by_id.get(r["_id"])
                if item is None:
                    continue
                for col in cols:
                    text = str(r[labels[col]] or "").strip()
                    if not text:
                        value = "N/D"
                    elif sc.norm(text) in ("incluso", "incluído", "incluido", "grátis", "gratis"):
                        value = text
                    else:
                        number = sc.parse_number(text, money=True)
                        if number is None:
                            invalid.append(f"{r['Notebook']} ({labels[col]})")
                            continue
                        value = int(number) if float(number).is_integer() else round(number, 2)
                    ss.ajustes = editing.set_field(item, ss.ajustes, ss.historico_ajustes, col, value)
                link = str(r["Link do anúncio"] or "").strip()
                item["Link do anúncio"] = link if safe_url(link) else "N/D"
            if invalid:
                st.error("Valor não reconhecido em: " + ", ".join(invalid) + ". Use, por exemplo, 3.499,90.")
            else:
                ss.epoch += 1
                toast("Preços, custos e links salvos.", ":material/sell:")
                st.rerun()

    with t_form:
        new_blank, new_copy = "__novo__", "__copia__"
        options = [new_blank, new_copy] + ctx.ids
        if ss.get("edit_choice") not in options:
            ss.edit_choice = new_blank
        c1, c2 = st.columns(2)
        choice = c1.selectbox("O que deseja fazer?", options, key="edit_choice",
                              format_func=lambda i: "Novo (em branco)" if i == new_blank else "Novo a partir de outro"
                              if i == new_copy else f"Editar: {ctx.short_by_id.get(i, i)}")
        base_id = None
        if choice == new_copy:
            base_id = c2.selectbox("Copiar dados de", ctx.ids, format_func=lambda i: ctx.short_by_id[i], key="copy_from")
        elif choice != new_blank:
            base_id = choice
        base = ctx.by_id.get(base_id) if base_id else None
        original = choice if choice not in (new_blank, new_copy) else None
        prefix = f"f_{ss.epoch}_{hashlib.md5(f'{choice}|{base_id}'.encode()).hexdigest()[:8]}_"
        ss._form_prefix = prefix
        if ss.get("form_error"):
            st.error(ss.form_error)
        st.caption("Dica: **GPU** é o campo usado na pontuação; se ficar vazio, usa a dedicada (se houver) ou a integrada. "
                   "Informe o **PassMark** da CPU (cpubenchmark.net) para uma nota de processador precisa. Campos de ensaio "
                   "(eficiência, autonomia, ruído) só valem com o protocolo informado.")
        with st.form(f"item_form_{prefix}", border=False):
            for group, cols in GROUPS.items():
                with st.expander(group, expanded=group in {"Identificação", "Compra", "Processador e gráficos"}):
                    grid = st.columns(2)
                    for i, col in enumerate(cols):
                        value = "" if base is None else form_value(base.get(col, "N/D"))
                        if value == "N/D":
                            value = ""
                        if base is not None and col == MODEL_COL and choice == new_copy:
                            value = f"{value} (cópia)"
                        if col in LONG_TEXT_FIELDS:
                            st.text_area(col, value=value, key=f"{prefix}{col}", help=FIELD_HELP.get(col), height=90)
                        else:
                            grid[i % 2].text_input(FIELD_LABELS.get(col, col), value=value, key=f"{prefix}{col}", help=FIELD_HELP.get(col))
            st.form_submit_button("Salvar notebook", type="primary", icon=":material/save:", width="stretch",
                                  on_click=save_item, args=(original,))

    with t_backup:
        render_backup(ctx)


def render_backup(ctx) -> None:
    ss = st.session_state
    st.markdown("**Backup completo** (formato 3): notebooks, perfis, requisitos, referências, notas manuais e histórico.")
    payload = json.dumps(storage.to_backup(current_state()), ensure_ascii=False, indent=1)
    c1, c2 = st.columns(2)
    c1.download_button("Baixar backup (JSON)", payload.encode("utf-8"), "notedalu_backup.json", "application/json",
                       icon=":material/download:")
    old = json.dumps(mg.to_v2(current_state()), ensure_ascii=False, indent=1)
    c2.download_button("Exportar no formato anterior (v2)", old.encode("utf-8"), "notedalu_backup_v2.json", "application/json",
                       icon=":material/history:", help="Para voltar à versão anterior do app sem perder cadastros. Perfis, "
                       "requisitos novos e notas manuais por perfil não existem no formato antigo.")
    uploaded = st.file_uploader("Restaurar backup", type=["json"],
                                help="Aceita o formato atual, o anterior (que é migrado) e a lista antiga de notebooks.")
    if uploaded is not None:
        try:
            state, report = mg.migrate(json.load(uploaded))
            st.info(f"Arquivo válido: {len(state['inventory'])} notebook(s). " + " ".join(report))
            if st.button("Substituir dados atuais pelo backup", type="primary", icon=":material/upload:"):
                apply_state(state)
                toast("Backup restaurado.", ":material/upload:")
                st.rerun()
        except (ValueError, UnicodeDecodeError, KeyError, TypeError) as exc:
            st.error(f"Não foi possível ler o arquivo: {exc}")
    st.divider()
    st.markdown("**Recomeçar do zero:** volta à base original de notebooks e às configurações padrão.")
    sure = st.checkbox("Entendo que cadastros, perfis e notas manuais atuais serão descartados.", key="confirm_reset")
    st.button("Restaurar dados originais", disabled=not sure, icon=":material/restart_alt:", on_click=cb_reset_data)
    path = storage.data_file()
    if path is None:
        st.caption("A persistência em disco está desligada (NOTEDALU_PERSIST=0): faça backup para não perder alterações.")
    else:
        st.caption(f"Os dados também são salvos automaticamente em `{path}` no servidor. Antes da primeira gravação no formato "
                   "novo, o arquivo antigo é copiado ao lado (estado.v2-backup-….json).")
        warning = storage.ephemeral_warning()
        if warning:
            callout(esc(warning), "warn")


# ---------------------------------------------------------------------------
# Migração (modelo v1 → v2)
# ---------------------------------------------------------------------------
def page_migration(ctx) -> None:
    ss = st.session_state
    info = ss.migracao or {}
    header("Novo modelo de decisão: revisar antes de adotar",
           "Seus dados foram convertidos para o formato novo, mas o ranking anterior continua valendo até você revisar a "
           "conversão e escolher adotar o modelo v2. Nada muda sem essa escolha.")
    state = current_state()
    rows = ctx.rows
    st.subheader("Ranking anterior (modelo v1), reproduzido")
    old = mg.legacy_ranking(state, rows)
    if not old.empty:
        view = old.copy()
        view["Notebook"] = view["Notebook"].map(lambda n: ctx.short.get(n, n))
        view["Atende"] = view["Atende"].map({True: "atende", False: "não atende"})
        for col in ("Nota", "Nota técnica"):
            if col in view.columns:
                view[col] = view[col].map(fmt_score)
        st.dataframe(view[[c for c in ("Posição", "Notebook", "Nota", "Nota técnica", "Dados conhecidos", "Atende", "Pendências")
                           if c in view.columns]], hide_index=True, width="stretch",
                     column_config={"Dados conhecidos": st.column_config.NumberColumn(format="%d%%")})
    st.subheader("Conversão dos pesos")
    report = mg.mapping_report(info.get("pesos_v1") or {})
    accepted = set(info.get("aceitos") or [])
    choose = []
    frame = pd.DataFrame([{"Critério antigo": r["antigo"], "Critério novo": r["novo"], "Peso antigo": r["peso"],
                           "Situação": "mantido" if r["tipo"] == "mantido" else "mudou de significado", "Observação": r["obs"]}
                          for r in report])
    st.dataframe(frame, hide_index=True, width="stretch", column_config={"Observação": st.column_config.TextColumn(width="large")})
    st.markdown("**Critérios que mudaram de significado:** marque os que devem herdar o peso antigo. Desmarcados entram com peso 0.")
    for r in report:
        if r["tipo"] != "mantido":
            if st.checkbox(f"{r['antigo']} → {r['novo']} (peso {sc.fmt_num(r['peso'], 0)})", value=r["chave"] in accepted,
                           key=f"mg_{r['chave']}"):
                choose.append(r["chave"])
    adopted = mg.adopt(state, set(choose))
    ev_new = m.evaluate(rows, adopted["perfil"], adopted["requirements"], adopted["referencias"], adopted["ajustes"])
    st.subheader("Prévia no modelo v2")
    share = {g: v for g, v in ev_new.effective_groups.items()}
    st.html(composition_bar(share))
    if not ev_new.table.empty:
        pos_old = dict(zip(old["Notebook"], old["Posição"])) if not old.empty else {}
        prev = ev_new.table.copy()
        prev["Antes"] = prev["Notebook"].map(pos_old)
        prev["Notebook"] = prev["Notebook"].map(lambda n: ctx.short.get(n, n))
        for col in ("Nota", "Mín", "Máx"):
            prev[col] = prev[col].map(fmt_score)
        prev["Cobertura"] = prev["Cobertura"].map(fmt_pct)
        st.dataframe(prev[["Posição", "Antes", "Notebook", "Estado", "Nota", "Mín", "Máx", "Cobertura"]], hide_index=True, width="stretch",
                     column_config={"Posição": "Posição (v2)", "Antes": "Posição (v1)"})
    notes = []
    if "preco" in ev_new.pending_params:
        notes.append("O preço fica fora da conta até você definir as referências A e B (Pesos › Preferências).")
    if ss.historico_ajustes:
        notes.append(f"{len(ss.historico_ajustes)} nota(s) manual(is) não migraram (preço ou critério que mudou de significado); "
                     "ficam no histórico da página Notas.")
    pending = [m.CRITERIA_BY_KEY[k].label for k in ev_new.pending_params if k != "preco"]
    if pending:
        notes.append("Itens que pedem configuração antes de pesar: " + ", ".join(pending) + ".")
    for n in notes:
        callout(esc(n), "info")
    c1, c2 = st.columns(2)
    if c1.button("Adotar o modelo v2", type="primary", icon=":material/check_circle:", key="mg_adopt"):
        new = mg.adopt(state, set(choose))
        if new["perfil"]["nome"] not in m.PRESETS:
            new["perfis"][new["perfil"]["nome"]] = copy.deepcopy(new["perfil"])
        apply_state(new)
        toast("Modelo v2 adotado. O formato anterior continua exportável em Equipamentos › Backup.", ":material/check_circle:")
        st.rerun()
    old_payload = json.dumps(mg.to_v2(state), ensure_ascii=False, indent=1)
    c2.download_button("Exportar no formato anterior (v2)", old_payload.encode("utf-8"), "notedalu_backup_v2.json",
                       "application/json", icon=":material/history:")
    st.caption("Ao gravar pela primeira vez no formato novo, o arquivo antigo é copiado no servidor (estado.v2-backup-….json). "
               "Para reverter, restaure essa cópia ou o arquivo exportado acima numa versão anterior do app.")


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

if st.session_state.get("read_only"):
    st.error(f"Os dados salvos não puderam ser lidos: {st.session_state.read_only} O app abriu com a base padrão em "
             "modo somente leitura; nada será gravado.", icon=":material/lock:")

if st.session_state.modelo_ativo == "v1":
    # Portão da migração: o ranking v1 vale até a adoção expressa; o cadastro e o backup continuam acessíveis.
    MIGRATION = st.Page(lambda: page_migration(CTX), title="Migração", icon=":material/sync_alt:", default=True)
    PAGES = {"migration": MIGRATION, "items": PAGES["items"]}
    pages = list(PAGES.values())
else:
    # "/inicio" (links antigos e favoritos) leva à página inicial, sem aparecer na navegação.
    HOME_ALIAS = st.Page(lambda: st.switch_page(PAGES["home"]), title="Início", url_path="inicio", visibility="hidden")
    pages = list(PAGES.values()) + [HOME_ALIAS]

render_sidebar(CTX)
navigation = st.navigation(pages, position="top")
legacy = st.query_params.get("page")
if legacy in LEGACY_PAGES and LEGACY_PAGES[legacy] in PAGES:
    del st.query_params["page"]
    st.switch_page(PAGES[LEGACY_PAGES[legacy]])
try:
    navigation.run()
finally:
    autosave()
