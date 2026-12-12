"""Estado salvo: formato atual, valores padrão e leitura automática de arquivos gravados em formatos antigos.

A leitura é silenciosa e idempotente: ler um estado já no formato atual devolve o mesmo estado. Antes da
primeira gravação de um arquivo em formato antigo, storage guarda uma cópia interna intacta do original.
"""
from __future__ import annotations

import copy

from . import model as m
from .data import ID_COL, MODEL_COL, SPEC_COLUMNS
from .scoring import normalize_item

STATE_VERSION = 4

# Campos monetários que não fazem parte do cadastro: o único valor de compra é o preço anunciado.
DROPPED_FIELDS = ("Frete (R$)", "Custos indispensáveis (R$)", "Detalhe dos custos", "Descontos confirmados (R$)")

# --- Pesos planos gravados em formato antigo (0–10 por critério) ------------------------------------------
_FLAT_KEYS = ["preco", "cpu", "gpu", "ram", "ram_velocidade", "ram_teto", "ssd", "ssd_expansao", "tela_resolucao",
              "tela_proporcao", "tela_painel", "tela_brilho", "tela_cores", "tela_hz", "webcam", "wifi", "usb_c", "rj45",
              "bateria", "peso", "construcao"]
_FLAT_PRESETS = {
    "Equilibrado": [9, 9, 3, 9, 5, 6, 5, 3, 5, 4, 7, 6, 4, 2, 3, 4, 6, 2, 8, 7, 4],
    "Custo-benefício": [10, 8, 1, 8, 3, 4, 4, 2, 4, 3, 6, 5, 2, 1, 2, 3, 4, 1, 6, 5, 2],
    "Mobilidade": [6, 9, 3, 9, 5, 6, 5, 1, 5, 4, 7, 7, 4, 1, 3, 6, 8, 0, 10, 10, 6],
    "Trabalho / produtividade": [7, 9, 3, 10, 5, 8, 5, 3, 6, 7, 8, 6, 4, 2, 6, 6, 7, 3, 7, 7, 4],
    "Desempenho": [5, 10, 8, 10, 8, 6, 7, 3, 5, 4, 7, 6, 4, 6, 3, 4, 6, 2, 5, 4, 4],
    "Tela e multimídia": [5, 9, 5, 9, 5, 6, 5, 3, 9, 4, 10, 9, 10, 7, 3, 4, 6, 2, 8, 7, 4],
    "Expansão / longevidade": [6, 9, 3, 8, 5, 10, 5, 9, 5, 4, 7, 6, 4, 2, 3, 4, 7, 2, 8, 7, 7],
}
# Critérios equivalentes (mesmo significado). Os demais mudaram de significado ou não existiam: entram com peso 0,
# e suas notas manuais não são transferidas. O preço nunca recebe nota manual.
SAME_MEANING = ("preco", "cpu", "gpu", "ram", "ssd", "ssd_expansao", "tela_proporcao", "tela_painel", "tela_brilho",
                "tela_cores", "tela_hz", "webcam", "wifi", "rj45", "bateria", "peso")


def _flat(weights) -> dict[str, float]:
    out = dict(zip(_FLAT_KEYS, map(float, _FLAT_PRESETS["Equilibrado"])))
    for key, value in (weights or {}).items() if isinstance(weights, dict) else ():
        if key in out:
            try:
                out[key] = float(min(10.0, max(0.0, float(value))))
            except (TypeError, ValueError):
                pass
    return out


def flat_preset_name(weights) -> str | None:
    w = _flat(weights)
    for name, values in _FLAT_PRESETS.items():
        if all(abs(w[k] - v) < 1e-9 for k, v in zip(_FLAT_KEYS, values)):
            return name
    return None


def convert_flat_weights(weights, name: str) -> dict:
    """Pesos planos → perfil em dois níveis. Perfil pronto reconhecido vira o perfil pronto de mesmo nome.
    Pesos personalizados: cada grupo recebe a soma dos pesos de seus itens equivalentes (em %, sem arredondar)
    e os pesos locais preservam as proporções internas; os demais itens ficam com peso 0."""
    known = flat_preset_name(weights)
    if known in m.PRESETS:
        return {**copy.deepcopy(m.PRESETS[known]), "nome": name}
    w = _flat(weights)
    local = {k: 0.0 for k in m.CRITERION_KEYS}
    for k in SAME_MEANING:
        local[k] = w[k]
    group_sum = {g: sum(local[k] for k in m.GROUP_ITEMS[g]) for g in m.GROUP_ORDER}
    total = sum(group_sum.values())
    groups = {g: (group_sum[g] / total * 100 if total else 0.0) for g in m.GROUP_ORDER}
    base = m.PRESETS[m.DEFAULT_PROFILE]
    return {"nome": name, "base": base["base"], "grupos": groups, "locais": local, "params": dict(base["params"])}


# --- Estado -----------------------------------------------------------------------------------------------
def with_ids(inventory: list[dict]) -> list[dict]:
    out, seen = [], set()
    for row in inventory:
        item = {k: v for k, v in row.items() if k not in DROPPED_FIELDS}
        rid = m.item_id(item)
        while rid in seen:  # nomes repetidos (não deveria acontecer) ganham sufixo estável
            rid += "x"
        seen.add(rid)
        item[ID_COL] = rid
        out.append(item)
    return out


def ensure_price_reference(state: dict) -> dict:
    """Garante a referência de preços M da base: usa a guardada se válida; senão calcula pela mediana.
    Nunca grava zero e nunca apaga uma referência válida."""
    refs = {k: v for k, v in dict(state.get("referencias") or {}).items() if k == m.PRICE_REF_KEY}
    if m.reference_of(refs) is None:
        M = m.price_reference(state.get("inventory") or [])
        refs = {m.PRICE_REF_KEY: M} if M else {}
    state["referencias"] = refs
    return state


def refresh_price_reference(state: dict) -> tuple[dict, bool]:
    """Ação explícita "Atualizar referência de preços": recalcula M pela base atual. Sem preço válido, mantém a atual."""
    M = m.price_reference(state.get("inventory") or [])
    if not M:
        return state, False
    state["referencias"] = {m.PRICE_REF_KEY: M}
    return state, True


def default_state() -> dict:
    from .data import NOTEBOOKS
    state = {
        "app": "notedalu", "versao": STATE_VERSION, "modelo": m.MODEL_VERSION, "curvas": m.CURVES_VERSION,
        "inventory": with_ids([normalize_item(r, SPEC_COLUMNS) for r in NOTEBOOKS]),
        "excluidos": [], "perfil": copy.deepcopy(m.PRESETS[m.DEFAULT_PROFILE]), "perfis": {},
        "requirements": dict(m.DEFAULT_REQUIREMENTS), "referencias": {}, "ajustes": [], "historico_ajustes": [],
    }
    return ensure_price_reference(state)


def read_state(obj) -> dict:
    """Qualquer formato salvo (lista de notebooks, pesos planos, estado em dois níveis) → estado atual."""
    if isinstance(obj, list):  # backup só com a lista de notebooks
        items = [x for x in obj if isinstance(x, dict)]
        if not items:
            raise ValueError("A lista não contém notebooks.")
        state = default_state()
        state["inventory"] = with_ids(items)
        state["referencias"] = {}
        return ensure_price_reference(state)
    if not isinstance(obj, dict) or not isinstance(obj.get("inventory"), list):
        raise ValueError("Arquivo não reconhecido: esperado um backup do Note da Lu.")
    if "perfil" not in obj and ("weights" in obj or "overrides" in obj or "custom_presets" in obj):
        return _from_flat(obj)
    return _clean(obj)


def _from_flat(old: dict) -> dict:
    inventory = with_ids([x for x in old["inventory"] if isinstance(x, dict)])
    known = flat_preset_name(old.get("weights"))
    profile = convert_flat_weights(old.get("weights"), name=known or "Personalizado")
    customs = {str(n): convert_flat_weights(w, name=str(n)) for n, w in (old.get("custom_presets") or {}).items()
               if isinstance(w, dict)}
    state = {**default_state(), "inventory": inventory, "perfil": profile, "perfis": customs,
             "requirements": m.clean_requirements(old.get("requirements")), "referencias": {},
             "ajustes": _flat_overrides(old.get("overrides"), inventory, profile["nome"])}
    return _clean(state)


def _flat_overrides(overrides, inventory: list[dict], profile_name: str) -> list[dict]:
    ids = {str(r.get(MODEL_COL)): r[ID_COL] for r in inventory}
    out = []
    for name, values in (overrides or {}).items() if isinstance(overrides, dict) else ():
        if not isinstance(values, dict) or name not in ids:
            continue
        for crit, value in values.items():
            if crit in SAME_MEANING and crit != "preco":
                out.append({"versao": m.MODEL_VERSION, "perfil": profile_name, "id": ids[name], "criterio": crit,
                            "nota": value, "quando": ""})
    return out


def _clean(obj: dict) -> dict:
    base = default_state()
    state = {**base, **{k: copy.deepcopy(v) for k, v in obj.items() if k in base}}
    state["app"], state["versao"], state["modelo"], state["curvas"] = "notedalu", STATE_VERSION, m.MODEL_VERSION, m.CURVES_VERSION
    state["inventory"] = with_ids([x for x in state["inventory"] if isinstance(x, dict)])
    legacy = obj.get("legado") if isinstance(obj.get("legado"), dict) else None
    if obj.get("modelo_ativo") == "v1" and legacy is not None:
        # Conversão ainda não aplicada no arquivo: deriva o perfil dos pesos planos guardados.
        known = flat_preset_name(legacy.get("weights"))
        state["perfil"] = convert_flat_weights(legacy.get("weights"), name=known or "Personalizado")
        state["perfis"] = {str(n): convert_flat_weights(w, name=str(n))
                           for n, w in (legacy.get("custom_presets") or {}).items() if isinstance(w, dict)}
    state["perfil"] = m.clean_profile(state.get("perfil"))
    state["perfis"] = {str(k): m.clean_profile(v) for k, v in (state.get("perfis") or {}).items() if isinstance(v, dict)}
    state["requirements"] = m.clean_requirements(state.get("requirements"))
    state["referencias"] = dict(obj.get("referencias") or {}) if isinstance(obj.get("referencias"), dict) else {}
    active = state["perfil"]["nome"]
    ajustes = []
    for a in state.get("ajustes") or []:
        if not isinstance(a, dict) or a.get("criterio") == "preco":
            continue
        if a.get("perfil") in (None, "*"):  # nota sem perfil: passa a valer para o perfil em uso
            a = {**a, "perfil": active}
        a.pop("origem", None)
        ajustes.append(a)
    state["ajustes"] = ajustes
    state["historico_ajustes"] = [{k: v for k, v in a.items() if k not in ("origem", "criterio_v1")}
                                  for a in (state.get("historico_ajustes") or [])
                                  if isinstance(a, dict) and "criterio_v1" not in a and a.get("criterio") != "preco"]
    ids = {r[ID_COL] for r in state["inventory"]}
    state["excluidos"] = [i for i in (state.get("excluidos") or []) if i in ids]
    return ensure_price_reference(state)
