"""Edição do cadastro pela tabela de notebooks e registro de notas manuais (lógica pura, sem Streamlit)."""
from __future__ import annotations

import math
import time

from notedalu import model as m
from notedalu import scoring as sc
from notedalu.data import ID_COL, NUMERIC_FIELDS, PRICE_COL

TABLE_NUMBERS = {  # coluna numérica da tabela -> campo do cadastro
    "PassMark multi": "CPU PassMark (multi)", "PassMark single": "CPU PassMark (single)",
    "RAM (GB)": "RAM instalada (GB)", "SSD (GB)": "SSD instalado (GB)", "Tela (pol.)": "Tela (pol.)", "Peso (kg)": "Peso (kg)",
}
TABLE_FIELDS = {"Preço (R$)": PRICE_COL, "CPU": "CPU", **TABLE_NUMBERS}
IN_ANALYSIS = "Em análise"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def retire(ajustes: list[dict], historico: list[dict], keep, motivo: str) -> list[dict]:
    """Tira de `ajustes` o que `keep` rejeita e registra no histórico com o motivo. Devolve a nova lista."""
    kept = []
    for a in ajustes:
        if keep(a):
            kept.append(a)
        else:
            historico.append({**a, "removido_em": now(), "motivo": motivo})
    return kept


def set_override(ajustes: list[dict], historico: list[dict], item_id: str, criterio: str, perfil: str,
                 nota: float | None) -> list[dict]:
    """Grava (ou, com nota None, remove) a nota manual de um critério do perfil indicado."""
    same = lambda a: a.get("id") == item_id and a.get("criterio") == criterio and a.get("perfil") == perfil  # noqa: E731
    ajustes = retire(ajustes, historico, lambda a: not same(a) or str(a.get("versao")) != m.MODEL_VERSION,
                     "voltou à regra automática" if nota is None else "substituída por nova nota manual")
    if nota is not None:
        ajustes.append({"versao": m.MODEL_VERSION, "perfil": perfil, "id": item_id, "criterio": criterio,
                        "nota": round(float(min(10.0, max(0.0, nota))), 2), "quando": now(), "origem": "manual"})
    return ajustes


def drop_dependent(ajustes: list[dict], historico: list[dict], item_id: str, field: str) -> list[dict]:
    """Descarta as notas manuais do item que dependiam do campo alterado (a especificação de origem mudou)."""
    def keep(a):
        c = m.CRITERIA_BY_KEY.get(a.get("criterio"))
        return not (a.get("id") == item_id and c is not None and field in c.sources)
    return retire(ajustes, historico, keep, f"especificação alterada ({field})")


def set_field(item: dict, ajustes: list[dict], historico: list[dict], field: str, value) -> list[dict]:
    """Grava um campo; devolve a lista de ajustes sem as notas manuais que dependiam dele."""
    if sc.norm(item.get(field)) == sc.norm(value):
        return ajustes
    item[field] = value
    return drop_dependent(ajustes, historico, item[ID_COL], field)


def cell_value(field: str, value):
    """Valor da célula convertido para o formato do cadastro. Levanta ValueError se o preço não for reconhecido."""
    if value is None or (isinstance(value, float) and math.isnan(value)) or not str(value).strip():
        return "N/D"
    if field == PRICE_COL:
        number = sc.parse_number(str(value).strip(), money=True)
        if number is None or number <= 0:  # só preço positivo vale; vazio = sem preço
            raise ValueError(str(value).strip())
        value = number
    elif field in NUMERIC_FIELDS:
        value = float(value)
    else:
        return str(value).strip()
    return int(value) if float(value).is_integer() else round(float(value), 2)


def apply_table_changes(inventory: list[dict], ajustes: list[dict], historico: list[dict], excluded: set, ids: list[str],
                        changes: dict) -> tuple[list[dict], set, list[str], list[str]]:
    """Aplica as edições do data_editor (linhas identificadas por ID, na ordem de `ids`).

    Devolve (ajustes, excluídos, textos não reconhecidos, IDs marcados para remoção).
    """
    by_id = {r[ID_COL]: r for r in inventory}
    excluded, errors = set(excluded), []
    for idx, cols in changes.get("edited_rows", {}).items():
        rid = ids[int(idx)]
        item = by_id.get(rid)
        if item is None:
            continue
        for col, value in cols.items():
            if col == IN_ANALYSIS:
                excluded = (excluded - {rid}) if value else (excluded | {rid})
            elif col in TABLE_FIELDS:
                try:
                    ajustes = set_field(item, ajustes, historico, TABLE_FIELDS[col], cell_value(TABLE_FIELDS[col], value))
                except ValueError as exc:
                    errors.append(f"preço “{exc}”")
    deleted = [ids[i] for i in changes.get("deleted_rows", []) if 0 <= i < len(ids)]
    return ajustes, excluded, errors, deleted
