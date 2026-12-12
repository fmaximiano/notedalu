"""Migração do estado salvo para o modelo de decisão v2 (formato de estado 3).

- Idempotente: migrar um estado já migrado devolve o mesmo estado.
- Reversível: o estado anterior fica guardado em "legado" e pode ser exportado no formato antigo.
- Não troca o ranking salvo pela versão nova sem escolha expressa: o estado migrado começa com
  modelo_ativo = "v1" e a conversão de pesos fica como proposta até ser revisada e adotada.
"""
from __future__ import annotations

import copy
import time

from . import model as m
from . import scoring as legacy
from .data import ID_COL, MODEL_COL, SPEC_COLUMNS

STATE_VERSION = 3

# Critério v1 → critério v2 de mesmo significado (identificador mantido).
KEEP = {k: k for k in ("cpu", "gpu", "ram", "ssd", "ssd_expansao", "tela_proporcao", "tela_painel", "tela_brilho",
                       "tela_cores", "tela_hz", "webcam", "wifi", "rj45", "bateria", "peso")}
KEEP["preco"] = "preco"
# Critério v1 → critério v2 que mudou de significado: só com revisão do usuário.
CHANGED = {
    "ram_velocidade": ("ram_taxa", "Velocidade da RAM (tipo + canais) virou Taxa da RAM em MT/s; canais saem da nota."),
    "ram_teto": ("ram_futura", "Teto de RAM virou Prontidão para a RAM futura (chegar à meta futura e facilidade do upgrade)."),
    "tela_resolucao": ("tela_nitidez", "Resolução (linhas verticais) virou Nitidez em PPI (pixels ÷ diagonal)."),
    "usb_c": ("usb_c_dados", "Recursos do USB‑C perdeu o vídeo (agora em Monitores externos): 60% dados + 40% recarga."),
    "construcao": ("material", "Construção virou Material preferido, por tabela do usuário (exige configurar)."),
}
# Notas manuais que NÃO migram, mesmo com critério mantido: a escala mudou de natureza.
NO_OVERRIDE_TRANSFER = {"preco": "a nota de preço era relativa ao mais barato; agora usa referências A e B",
                        **{old: "critério mudou de significado" for old in CHANGED}}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def convert_flat_weights(weights: dict, accept_changed: set | None = None, name: str = "Convertido do v1",
                         base: str = m.DEFAULT_PROFILE) -> dict:
    """Pesos planos v1 (0–10 por critério) → perfil v2 de dois níveis.

    Cada grupo recebe a soma dos antigos pesos de seus itens (normalizada em %), e os pesos locais
    preservam as proporções internas, sem arredondar. Critérios que mudaram de significado entram só
    se aceitos (accept_changed); critérios inéditos entram zerados.
    """
    accept_changed = set(CHANGED) if accept_changed is None else set(accept_changed)
    w = legacy.clean_weights(weights)
    local = {k: 0.0 for k in m.CRITERION_KEYS}
    for old, new in KEEP.items():
        local[new] = float(w.get(old, 0.0))
    for old, (new, _) in CHANGED.items():
        if old in accept_changed:
            local[new] = float(w.get(old, 0.0))
    group_sum = {g: sum(local[k] for k in m.GROUP_ITEMS[g]) for g in m.GROUP_ORDER}
    total = sum(group_sum.values())
    groups = {g: (group_sum[g] / total * 100 if total else 0.0) for g in m.GROUP_ORDER}
    params = dict(m.PRESETS.get(base, m.PRESETS[m.DEFAULT_PROFILE])["params"])
    return {"nome": name, "base": base if base in m.PRESETS else m.DEFAULT_PROFILE, "grupos": groups, "locais": local,
            "params": params}


def mapping_report(weights: dict) -> list[dict]:
    w = legacy.clean_weights(weights)
    rows = []
    for old in legacy.CRITERION_KEYS:
        if old in KEEP:
            rows.append({"antigo": legacy.CRITERIA_BY_KEY[old].label, "novo": m.CRITERIA_BY_KEY[KEEP[old]].label,
                         "peso": w[old], "tipo": "mantido", "obs": ""})
        else:
            new, why = CHANGED[old]
            rows.append({"antigo": legacy.CRITERIA_BY_KEY[old].label, "novo": m.CRITERIA_BY_KEY[new].label,
                         "peso": w[old], "tipo": "revisar", "obs": why, "chave": old})
    return rows


def _legacy_preset_name(weights: dict) -> str | None:
    w = legacy.clean_weights(weights)
    for name, preset in legacy.PRESETS.items():
        if all(abs(preset[k] - w[k]) < 1e-9 for k in legacy.CRITERION_KEYS):
            return name
    return None


def with_ids(inventory: list[dict]) -> list[dict]:
    out, seen = [], set()
    for row in inventory:
        item = dict(row)
        rid = m.item_id(item)
        while rid in seen:  # nomes repetidos (não deveria acontecer) ganham sufixo estável
            rid += "x"
        seen.add(rid)
        item[ID_COL] = rid
        out.append(item)
    return out


def default_state() -> dict:
    from .data import NOTEBOOKS
    return {
        "app": "notedalu", "versao": STATE_VERSION, "modelo": m.MODEL_VERSION, "curvas": m.CURVES_VERSION,
        "inventory": with_ids([legacy.normalize_item(r, SPEC_COLUMNS) for r in NOTEBOOKS]),
        "excluidos": [], "perfil": copy.deepcopy(m.PRESETS[m.DEFAULT_PROFILE]), "perfis": {},
        "requirements": dict(m.DEFAULT_REQUIREMENTS), "referencias": {}, "ajustes": [], "historico_ajustes": [],
        "modelo_ativo": "v2", "legado": None, "migracao": None,
    }


def migrate(obj) -> tuple[dict, list[str]]:
    """Qualquer formato salvo (lista v0, estado v2, estado v3) → estado v3. Devolve (estado, relatório)."""
    if isinstance(obj, list):  # backup antigo: só a lista de notebooks
        items = [x for x in obj if isinstance(x, dict)]
        if not items:
            raise ValueError("A lista não contém notebooks.")
        state = default_state()
        state["inventory"] = with_ids(items)
        return state, ["Backup antigo (lista de notebooks): demais configurações começam no padrão."]
    if not isinstance(obj, dict) or not isinstance(obj.get("inventory"), list):
        raise ValueError("Arquivo não reconhecido: esperado um backup do Note da Lu.")
    if int(obj.get("versao", 0) or 0) >= STATE_VERSION:
        return clean_v3(obj), []
    return migrate_v2(obj)


def migrate_v2(old: dict) -> tuple[dict, list[str]]:
    report = []
    legado = copy.deepcopy({k: old[k] for k in ("inventory", "weights", "custom_presets", "requirements", "overrides",
                                                "missing_score", "versao") if k in old})
    inventory = with_ids([x for x in old["inventory"] if isinstance(x, dict)])
    ids = {str(r.get(MODEL_COL)): r[ID_COL] for r in inventory}
    weights = old.get("weights") if isinstance(old.get("weights"), dict) else {}
    base_name = _legacy_preset_name(weights)
    proposal = convert_flat_weights(weights, name=f"{base_name or 'Personalizado'} (convertido do v1)",
                                    base=base_name if base_name in m.PRESETS else m.DEFAULT_PROFILE)
    customs = {}
    for name, w in (old.get("custom_presets") or {}).items():
        if isinstance(w, dict):
            customs[f"{name} (convertido do v1)"] = convert_flat_weights(w, name=f"{name} (convertido do v1)")
    ajustes, historico = [], []
    for name, values in (old.get("overrides") or {}).items():
        if not isinstance(values, dict) or name not in ids:
            continue
        for crit, value in values.items():
            record = {"versao": m.MODEL_VERSION, "perfil": "*", "id": ids[name], "criterio": KEEP.get(crit, crit),
                      "nota": value, "quando": _now(), "origem": "migração v1"}
            if crit in KEEP and crit not in NO_OVERRIDE_TRANSFER:
                ajustes.append(record)
            else:
                historico.append({**record, "criterio_v1": crit, "motivo": "não migrada: " + NO_OVERRIDE_TRANSFER.get(crit, "critério removido")})
    if historico:
        report.append(f"{len(historico)} nota(s) manual(is) não migrada(s) (registradas no histórico).")
    state = {
        "app": "notedalu", "versao": STATE_VERSION, "modelo": m.MODEL_VERSION, "curvas": m.CURVES_VERSION,
        "inventory": inventory, "excluidos": [], "perfil": proposal, "perfis": customs,
        "requirements": m.clean_requirements(old.get("requirements")), "referencias": {},
        "ajustes": ajustes, "historico_ajustes": historico, "modelo_ativo": "v1", "legado": legado,
        "migracao": {"pendente": True, "quando": _now(), "pesos_v1": legacy.clean_weights(weights),
                     "perfil_v1": base_name, "aceitos": sorted(CHANGED)},
    }
    report.append("Estado convertido para o formato 3. O ranking anterior continua valendo até você adotar o modelo v2.")
    return state, report


def clean_v3(obj: dict) -> dict:
    base = default_state()
    state = {**base, **{k: copy.deepcopy(v) for k, v in obj.items() if k in base}}
    state["versao"] = STATE_VERSION
    state["inventory"] = with_ids([x for x in state["inventory"] if isinstance(x, dict)])
    state["perfil"] = m.clean_profile(state.get("perfil"))
    state["perfis"] = {str(k): m.clean_profile(v) for k, v in (state.get("perfis") or {}).items() if isinstance(v, dict)}
    state["requirements"] = m.clean_requirements(state.get("requirements"))
    state["referencias"] = dict(state.get("referencias") or {})
    state["ajustes"] = [a for a in (state.get("ajustes") or []) if isinstance(a, dict)]
    state["historico_ajustes"] = [a for a in (state.get("historico_ajustes") or []) if isinstance(a, dict)]
    ids = {r[ID_COL] for r in state["inventory"]}
    state["excluidos"] = [i for i in (state.get("excluidos") or []) if i in ids]
    if state.get("modelo_ativo") not in ("v1", "v2"):
        state["modelo_ativo"] = "v2"
    return state


def adopt(state: dict, accept_changed: set) -> dict:
    """Aplica a conversão revisada e passa a usar o modelo v2 (escolha expressa do usuário)."""
    new = copy.deepcopy(state)
    info = new.get("migracao") or {}
    weights = info.get("pesos_v1") or {}
    base = info.get("perfil_v1")
    name = new["perfil"]["nome"]
    new["perfil"] = convert_flat_weights(weights, accept_changed, name=name, base=base if base in m.PRESETS else m.DEFAULT_PROFILE)
    legacy_customs = (new.get("legado") or {}).get("custom_presets") or {}
    for old_name, w in legacy_customs.items():
        if isinstance(w, dict):
            key = f"{old_name} (convertido do v1)"
            new["perfis"][key] = convert_flat_weights(w, accept_changed, name=key)
    new["modelo_ativo"] = "v2"
    new["migracao"] = {**info, "pendente": False, "aceitos": sorted(accept_changed), "adotado_em": _now()}
    return new


def to_v2(state: dict) -> dict:
    """Exporta no formato anterior (versão 2), para voltar à versão antiga do app sem perder cadastros."""
    legado = state.get("legado") or {}
    by_id = {r[ID_COL]: str(r.get(MODEL_COL)) for r in state["inventory"]}
    overrides = copy.deepcopy(legado.get("overrides") or {})
    names = set(by_id.values())
    overrides = {n: v for n, v in overrides.items() if n in names}
    for a in state.get("ajustes") or []:
        legacy_key = next((old for old, new in KEEP.items() if new == a.get("criterio")), None)
        if legacy_key and legacy_key not in NO_OVERRIDE_TRANSFER and a.get("perfil") == "*" and a.get("id") in by_id:
            overrides.setdefault(by_id[a["id"]], {})[legacy_key] = a["nota"]
    req = m.clean_requirements(state.get("requirements"))
    old_req = {k: req[k] for k in legacy.DEFAULT_REQUIREMENTS if k in req}
    old_req["usb_c_charge"] = bool(req["usb_c_charge"])
    return {
        "app": "notedalu", "versao": 2,
        "inventory": [{k: v for k, v in r.items() if k in SPEC_COLUMNS} for r in state["inventory"]],
        "weights": legado.get("weights") or dict(legacy.DEFAULT_WEIGHTS),
        "custom_presets": legado.get("custom_presets") or {},
        "requirements": old_req, "overrides": overrides,
        "missing_score": legado.get("missing_score", legacy.DEFAULT_MISSING_SCORE),
    }


def legacy_ranking(state: dict, rows: list[dict]):
    """Reproduz o ranking anterior (modelo v1) com os pesos, requisitos, notas manuais e nota de ausentes salvos."""
    legado = state.get("legado") or {}
    req = legado.get("requirements") or {}
    rows = [legacy.normalize_item(r, SPEC_COLUMNS) for r in rows]
    ev = legacy.evaluate(rows, legado.get("weights") or legacy.DEFAULT_WEIGHTS, legado.get("overrides") or {},
                         float(legado.get("missing_score", legacy.DEFAULT_MISSING_SCORE)))
    return legacy.ranking_table(rows, ev, req)
