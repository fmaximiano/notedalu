"""Edição do cadastro pela tabela de notebooks (lógica pura, sem Streamlit)."""
from __future__ import annotations

import math

from notedalu import scoring as sc
from notedalu.data import MODEL_COL, NUMERIC_FIELDS, PRICE_COL

TABLE_NUMBERS = {  # coluna numérica da tabela -> campo do cadastro
    "PassMark multi": "CPU PassMark (multi)", "PassMark single": "CPU PassMark (single)",
    "RAM (GB)": "RAM instalada (GB)", "SSD (GB)": "SSD instalado (GB)", "Tela (pol.)": "Tela (pol.)", "Peso (kg)": "Peso (kg)",
}
TABLE_FIELDS = {"Preço (R$)": PRICE_COL, "CPU": "CPU", **TABLE_NUMBERS}
IN_ANALYSIS = "Em análise"


def set_field(item: dict, overrides: dict, field: str, value) -> None:
    """Grava um campo e descarta as notas manuais que dependiam dele (a especificação de origem mudou)."""
    if sc.norm(item.get(field)) == sc.norm(value):
        return
    item[field] = value
    name = str(item[MODEL_COL])
    manual = overrides.get(name, {})
    for key in [k for k in manual if field in sc.CRITERIA_BY_KEY[k].sources]:
        manual.pop(key)
    if name in overrides and not manual:
        overrides.pop(name)


def cell_value(field: str, value):
    """Valor da célula convertido para o formato do cadastro. Levanta ValueError se o preço não for reconhecido."""
    if value is None or (isinstance(value, float) and math.isnan(value)) or not str(value).strip():
        return "N/D"
    if field == PRICE_COL:
        number = sc.parse_number(str(value).strip(), money=True)
        if not number:
            raise ValueError(str(value).strip())
        value = number
    elif field in NUMERIC_FIELDS:
        value = float(value)
    else:
        return str(value).strip()
    return int(value) if float(value).is_integer() else round(float(value), 2)


def apply_table_changes(inventory: list[dict], overrides: dict, excluded: set, names: list[str],
                        changes: dict) -> tuple[set, list[str], list[str]]:
    """Aplica as edições do data_editor. Devolve (excluídos, textos não reconhecidos, nomes marcados para remoção)."""
    by_name = {str(r[MODEL_COL]): r for r in inventory}
    excluded, errors = set(excluded), []
    for idx, cols in changes.get("edited_rows", {}).items():
        name = names[int(idx)]
        item = by_name.get(name)
        if item is None:
            continue
        for col, value in cols.items():
            if col == IN_ANALYSIS:
                excluded = (excluded - {name}) if value else (excluded | {name})
            elif col in TABLE_FIELDS:
                try:
                    set_field(item, overrides, TABLE_FIELDS[col], cell_value(TABLE_FIELDS[col], value))
                except ValueError as exc:
                    errors.append(f"preço “{exc}”")
    deleted = [names[i] for i in changes.get("deleted_rows", []) if 0 <= i < len(names)]
    return excluded, errors, deleted
