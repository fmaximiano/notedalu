"""Leitura de especificações: texto, números em formato brasileiro e tabelas de referência de CPU e GPU.

Este módulo não depende do Streamlit e não calcula notas: as notas ficam em model.py.
"""
from __future__ import annotations

import math
import re
from typing import Optional

import pandas as pd

from .data import MODEL_COL, PRICE_COL

# ---------------------------------------------------------------------------
# Leitura de texto e números
# ---------------------------------------------------------------------------
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")

_UNKNOWN_EXACT = {
    "", "n/d", "nd", "n/a", "na", "-", "?", "none", "nan", "null", "desconhecido",
    "não informado", "não informada", "não confirmado", "não confirmada",
    "não especificado", "não especificada",
}
_UNKNOWN_PREFIXES = (
    "não informad", "não confirmad", "não especificad", "não determin", "não divulgad",
    "desconhecid", "opcional / não determin",
)


def norm(value) -> str:
    """Texto minúsculo, com hífens/traços e o sinal × padronizados."""
    if value is None:
        return ""
    s = str(value).translate(_DASHES).replace(" ", " ").replace("×", "x")
    return re.sub(r"\s+", " ", s).strip().lower()


def is_unknown(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    s = norm(value)
    return s in _UNKNOWN_EXACT or s.startswith(_UNKNOWN_PREFIXES) or "não determin" in s


def yes_no(value) -> Optional[bool]:
    """'Sim…' → True, 'Não…' → False; dado ausente ou ambíguo → None."""
    if is_unknown(value):
        return None
    s = norm(value)
    if s.startswith("sim"):
        return True
    if s.startswith("não") or s.startswith("nao") or s == "0":
        return False
    return None


_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")


def numbers(value) -> list[float]:
    """Todos os números presentes no valor (vírgula decimal aceita)."""
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [] if (isinstance(value, float) and math.isnan(value)) else [float(value)]
    if is_unknown(value):
        return []
    return [float(n.replace(",", ".")) for n in _NUM_RE.findall(norm(value))]


def conservative_number(value, higher_is_better: bool = True) -> Optional[float]:
    """Número da pior hipótese quando a ficha traz alternativas."""
    nums = numbers(value)
    if not nums:
        return None
    return min(nums) if higher_is_better else max(nums)


def parse_number(text, *, money: bool = False) -> Optional[float]:
    """Converte '3.499,90', '3499.90', 'R$ 3.499' e '1,69' em número."""
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return None if (isinstance(text, float) and math.isnan(text)) else float(text)
    s = str(text or "").strip().lower().replace("r$", "").replace(" ", "").replace(" ", "")
    if not s or not re.fullmatch(r"[\d.,]+", s):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        if s.count(",") > 1:
            return None
        s = s.replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    elif "." in s and money and len(s.split(".")[1]) == 3:
        s = s.replace(".", "")  # 3.499 → milhar
    try:
        return float(s)
    except ValueError:
        return None


def number_field(row: dict, col: str) -> Optional[float]:
    value = row.get(col)
    parsed = parse_number(value, money=(col == PRICE_COL))
    if parsed is not None:
        return parsed
    return conservative_number(value)


def fmt_num(value: float, decimals: int = 0) -> str:
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_brl(value: Optional[float]) -> str:
    return "—" if value is None else f"R$ {fmt_num(value, 2)}"


# ---------------------------------------------------------------------------
# Processador: PassMark de referência e estimativas pelo nome
# ---------------------------------------------------------------------------
# Médias de cpubenchmark.net consultadas em out/2026.
CPU_REFERENCE = {
    "core i5-1335u": (13769, 3242),
    "core ultra 5 115u": (12771, 3421),
    "core i7-10510u": (6335, 2191),
    "core i7-1355u": (13840, 3368),
    "core 5 120u": (14862, 3456),
    "core i5-1334u": (12991, 3229),
}

# Estimativas aproximadas (±15%) para CPUs sem PassMark informado. Primeira regra que casar vale.
CPU_ESTIMATES: list[tuple[str, int, int]] = [
    (r"ultra 9 2\d\dhx", 60000, 4700), (r"ultra 7 2\d\dhx", 50000, 4500), (r"ultra 5 2\d\dhx", 42000, 4300),
    (r"ultra 9 2\d\dh", 34000, 4300), (r"ultra 7 2\d\dh", 31000, 4200), (r"ultra 5 2\d\dh", 26000, 4000),
    (r"ultra 9 2\d\dv", 21000, 4400), (r"ultra 7 2\d\dv", 20000, 4300), (r"ultra 5 2\d\dv", 17500, 4100),
    (r"ultra [579] 2\d\du", 15000, 3700),
    (r"ultra 9 1\d\dh", 29000, 3900), (r"ultra 7 1\d\dh", 25500, 3700), (r"ultra 5 1\d\dh", 21500, 3500),
    (r"ultra 7 1\d\du", 15500, 3600), (r"ultra 5 1\d\du", 13500, 3450),
    (r"core 7 2\d\dh", 26000, 3700), (r"core 5 2\d\dh", 21000, 3500),
    (r"core 7 1\d\du", 15500, 3600), (r"core 5 1\d\du", 14800, 3450), (r"core 3 1\d\du", 10500, 3300),
    (r"i9-1[34]\d{3}hx", 46000, 4300), (r"i7-1[34]\d{3}hx", 34000, 4000), (r"i5-1[34]\d{3}hx", 30000, 3800),
    (r"i9-1[234]\d{3}h", 29000, 3900), (r"i7-1[34]\d{3}h", 25000, 3700), (r"i7-12\d{3}h", 23500, 3500),
    (r"i5-1[234]\d{3}h", 18000, 3350),
    (r"i7-1[23]\d{2}p", 18500, 3300), (r"i5-1[23]\d{2}p", 17000, 3200),
    (r"i7-1[23]\d{2}u", 13500, 3250), (r"i5-1[23]\d{2}u", 13000, 3150), (r"i3-1[23]\d{2}u", 10000, 3000),
    (r"i7-11\d{3}h", 21000, 3200), (r"i5-11\d{3}h", 17000, 3000),
    (r"i7-11\d{2}g7", 10500, 2900), (r"i5-11\d{2}g7", 10000, 2750), (r"i3-11\d{2}g4", 6000, 2500),
    (r"i7-10\d{3}h", 12500, 2700), (r"i5-10\d{3}h", 10000, 2500),
    (r"i7-10\d{2}g7", 8800, 2500), (r"i5-10\d{2}g[14]", 7800, 2300),
    (r"i7-10\d{3}u", 6500, 2200), (r"i5-10\d{3}u", 6100, 2050), (r"i3-10\d{3}u", 3800, 2000),
    (r"i7-8\d{3}u", 6200, 2050), (r"i5-8\d{3}u", 5900, 1950), (r"i3-8\d{3}u", 3500, 1850),
    (r"i3-n3\d\d", 10000, 2050), (r"\bn[12]\d\d\b", 5500, 1950), (r"\bn[456]\d{3}\b", 2300, 1150),
    (r"ryzen ai 9 hx", 35000, 4200), (r"ryzen ai 9", 33000, 4100), (r"ryzen ai 7", 29000, 4050), (r"ryzen ai 5", 24000, 3900),
    (r"ryzen 9 [78]\d{3}hx", 55000, 4200), (r"ryzen [79] [78]\d4[05]hs?", 29000, 3950), (r"ryzen 5 [78]\d4[05]hs?", 23500, 3750),
    (r"ryzen 7 [78]\d40u", 25000, 3800), (r"ryzen 5 [78]\d40u", 20000, 3600), (r"ryzen 5 7540u", 14500, 3550),
    (r"ryzen 7 7735h", 23500, 3400), (r"ryzen 5 7535h", 19000, 3200), (r"ryzen 7 7735u", 20000, 3300),
    (r"ryzen 5 7535u", 17000, 3100), (r"ryzen 7 7730u", 18000, 3100), (r"ryzen 5 7530u", 15500, 3000),
    (r"ryzen 3 7330u", 9500, 2900), (r"ryzen 5 7520u", 9600, 2450), (r"ryzen 3 7320u", 6000, 2300),
    (r"ryzen 7 6\d00h", 23000, 3400), (r"ryzen 5 6\d00h", 19500, 3250), (r"ryzen 7 6\d00u", 18500, 3200), (r"ryzen 5 6\d00u", 15500, 3100),
    (r"ryzen 7 5\d00h", 21000, 3100), (r"ryzen 5 5\d00h", 17000, 2950),
    (r"ryzen 7 5825u", 17500, 3000), (r"ryzen 5 5625u", 14500, 2950), (r"ryzen 7 5700u", 15500, 2600),
    (r"ryzen 5 5500u", 13000, 2550), (r"ryzen 3 5425u", 9500, 2900), (r"ryzen 3 5300u", 10500, 2500),
    (r"ryzen 7 4\d00u", 13500, 2450), (r"ryzen 5 4\d00u", 11000, 2350), (r"ryzen [57] 3\d00u", 7000, 1900),
    (r"apple m4 max", 50000, 5000), (r"apple m4 pro", 38000, 4900), (r"apple m4", 23000, 4800),
    (r"apple m3 max", 40000, 4600), (r"apple m3 pro", 27000, 4500), (r"apple m3", 19000, 4600),
    (r"apple m2", 15500, 4000), (r"apple m1", 14500, 3700),
    (r"snapdragon x elite|x1e", 26000, 4000), (r"snapdragon x plus|x1p", 22000, 3800),
    (r"ryzen 9", 30000, 3800), (r"ryzen 7", 18000, 3200), (r"ryzen 5", 14000, 3000), (r"ryzen 3", 8000, 2600),
    (r"celeron|pentium|athlon", 2500, 1300),
]


def _cpu_key(cpu) -> str:
    s = norm(cpu)
    s = re.sub(r"[®™]|\(r\)|\(tm\)|processador|processor|@ ?\d+(?:[.,]\d+)? ?ghz", "", s)
    s = re.sub(r"^(intel|amd)\s+", "", s.strip())
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------
# GPU: estimativas de 3DMark Time Spy pelo modelo
# ---------------------------------------------------------------------------
GPU_ESTIMATES: list[tuple[str, int]] = [
    (r"rtx 5090", 23000), (r"rtx 5080", 20000), (r"rtx 5070 ti", 16500), (r"rtx 5070", 13500),
    (r"rtx 5060", 12000), (r"rtx 5050", 10000),
    (r"rtx 4090", 20000), (r"rtx 4080", 17500), (r"rtx 4070", 12000), (r"rtx 4060", 10500), (r"rtx 4050", 8700),
    (r"rtx 3080", 12000), (r"rtx 3070", 10500), (r"rtx 3060", 8500), (r"rtx 3050 ti", 5300), (r"rtx 3050", 5000),
    (r"rtx 2050", 3400), (r"rtx 20[678]0", 7000), (r"gtx 1660", 5800), (r"gtx 1650", 3500),
    (r"mx ?5[57]0", 2600), (r"mx ?4[5]0", 2300), (r"mx ?3[35]0", 1300), (r"mx ?[12]\d0", 1000),
    (r"rx 7900m", 18000), (r"rx 7800m", 15000), (r"rx 7700s", 11000), (r"rx 7600m xt", 10500), (r"rx 7600s|rx 7600m", 9000),
    (r"rx 6800m", 12000), (r"rx 6700m", 10000), (r"rx 6600m", 8500), (r"rx 65[05]0m", 5600), (r"rx 5500m", 4500),
    (r"radeon 890m", 3900), (r"radeon 880m", 3300), (r"radeon 780m", 2900), (r"radeon 760m", 2300),
    (r"radeon 740m", 1500), (r"radeon 680m", 2500), (r"radeon 660m", 1800), (r"radeon 610m", 600),
    (r"rx 640", 1300), (r"radeon 625|radeon 6[23]0\b", 900),
    (r"arc 140v", 4000), (r"arc 130v", 3300), (r"arc a7\d0m", 9500), (r"arc a5\d0m", 7000),
    (r"arc a370m", 4500), (r"arc a350m", 3300),
    (r"adreno", 2000),
]


def _dual_channel(row: dict) -> Optional[bool]:
    dual = yes_no(row.get("Dual-channel de fábrica"))
    if dual is None and "lpddr" in norm(row.get("Tipo RAM")):
        return True  # LPDDR soldada opera sempre em múltiplos canais
    return dual


def _intel_igpu(gpu: str, cpu: str, dual: Optional[bool]) -> Optional[tuple[int, str]]:
    if re.search(r"ultra [579] 2\d\dv", cpu):
        return (4000 if re.search(r"ultra [79]", cpu) else 3300), "Arc 130V/140V"
    if re.search(r"ultra [579] 1\d\dh|ultra [579] 2\d\dh", cpu) or ("arc" in gpu and "ultra" in cpu):
        return 3300, "Arc integrada (Meteor/Arrow Lake H)"
    if re.search(r"ultra [579] 1\d\du|ultra [579] 2\d\du", cpu):
        xe3 = re.search(r"ultra 5 115u", cpu) or "3 xe" in gpu
        base = 1750 if xe3 else 2100
        return (base if dual is not False else int(base * 0.6)), "Intel Graphics (Meteor Lake)"
    modern = re.search(r"i[3579]-1[1-4]\d{2,3}|core [357] [12]\d\du", cpu) or "iris xe" in gpu
    if modern:
        eu = 96 if re.search(r"i7-1[1-3]\d{2}[ug]|core 7 1\d\du|i7-1[1-3]65", cpu) else 64 if re.search(r"i3-|core 3 ", cpu) else 80
        if dual is False:
            return int(850 * eu / 80), "Iris Xe limitada a modo UHD (RAM single-channel)"
        base = {96: 1800, 80: 1500, 64: 1100}[eu]
        if dual is None and "iris xe" not in gpu:
            return int(base * 0.8), "Iris Xe (dual-channel não confirmado)"
        return base, f"Iris Xe {eu} EU"
    if "iris plus" in gpu:
        return 1100, "Iris Plus"
    if re.search(r"\bn[12]\d\d\b|i3-n3", cpu):
        return 550, "UHD (Alder Lake-N)"
    if "uhd" in gpu or "hd graphics" in gpu or "intel" in gpu:
        return 500, "UHD 620/630 (geração antiga)"
    return None


def _amd_igpu(cpu: str) -> Optional[tuple[int, str]]:
    table = [
        (r"ryzen ai 9 hx", 3900), (r"ryzen ai 9", 3600), (r"ryzen ai 7", 3300), (r"ryzen ai 5", 2000),
        (r"ryzen [79] [78]\d4[05]", 2900), (r"ryzen 5 [78]\d4[05]", 2300), (r"ryzen [79] 7\d35|ryzen [79] 6\d00", 2500),
        (r"ryzen 5 7\d35|ryzen 5 6\d00", 1800), (r"ryzen [3579] 7\d20", 600), (r"ryzen [3579] [57]\d[23]\d", 1300),
        (r"ryzen [3579] 4\d00", 1100), (r"ryzen [3579] 3\d00", 800),
    ]
    for pattern, value in table:
        if re.search(pattern, cpu):
            return value, "Radeon integrada"
    return None


# ---------------------------------------------------------------------------
# Itens: normalização e nomes curtos
# ---------------------------------------------------------------------------
def resolved_gpu(row: dict) -> str:
    dedicated = row.get("GPU dedicada", "N/D")
    if yes_no(dedicated) is None and not is_unknown(dedicated):
        return str(dedicated).strip()
    return str(row.get("GPU integrada", "N/D")).strip()


def normalize_item(row: dict, columns: list[str]) -> dict:
    item = {}
    for col in columns:
        value = row.get(col, "N/D")
        if value is None or (isinstance(value, float) and math.isnan(value)) or (isinstance(value, str) and not value.strip()):
            value = "N/D"
        item[col] = value
    if is_unknown(item.get("GPU")):
        item["GPU"] = resolved_gpu(item)
    if row.get("ID"):
        item["ID"] = row["ID"]  # identificador estável
    return item


def short_names(rows: list[dict]) -> dict[str, str]:
    """Nome curto (marca + modelo, sem a configuração) para gráficos e colunas."""
    out = {}
    for row in rows:
        full = str(row.get(MODEL_COL, "")).strip()
        base = full.split(" — ")[0].strip()
        brand = str(row.get("Marca", "")).strip()
        label = base if (not brand or is_unknown(brand) or base.lower().startswith(brand.lower())) else f"{brand} {base}"
        out[full] = label
    counts = pd.Series(list(out.values())).value_counts()
    for full, label in list(out.items()):
        if counts.get(label, 0) > 1:
            out[full] = full
    return out
