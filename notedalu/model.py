"""Modelo de decisão: definições versionadas, notas com intervalo, elegibilidade e ranking.

Independente do Streamlit. Toda a ajuda exibida na interface é gerada a partir das estruturas
deste módulo (curvas, tabelas de preferência, grupos e perfis), para que regra e cálculo não divirjam.

Princípios (ver README, "Como a nota é calculada"):
- Notas de 0 a 10 por curvas ABSOLUTAS (pares valor→nota com interpolação linear, limitadas aos
  extremos). Nenhuma nota depende de mínimo, máximo, média ou posição da seleção atual: acrescentar
  ou filtrar notebooks não muda a nota dos demais.
- Pesos em dois níveis: importância do grupo (G) e peso local do item (p).
  W_i = (G_g / ΣG ativos) × (p_i / Σp do grupo); pontos_i = 10 × W_i × nota_i.
- Cada nota é um intervalo [mín, máx] com projeção central. Dado ausente: [0, 10], centro 5.
- Elegibilidade em três estados: Atende, A confirmar, Não atende.
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

import pandas as pd

from .data import ID_COL, MODEL_COL, PRICE_COL
from .scoring import (CPU_ESTIMATES, CPU_REFERENCE, GPU_ESTIMATES, _amd_igpu, _cpu_key, _intel_igpu, fmt_brl, fmt_num,
                      is_unknown, norm, numbers, parse_number, yes_no)

MODEL_VERSION = "2.0"
CURVES_VERSION = "2.0-2026.12"

# ---------------------------------------------------------------------------
# Estados de origem de cada parcela de uma nota
# ---------------------------------------------------------------------------
CONFIRMED, REFERENCE, ESTIMATED, UNKNOWN, NOT_APPLICABLE = "confirmado", "referência", "estimado", "desconhecido", "não aplicável"
ORIGINS = (CONFIRMED, REFERENCE, ESTIMATED, UNKNOWN, NOT_APPLICABLE)


@dataclass(frozen=True)
class Nota:
    """Nota de um critério para um notebook: intervalo [lo, hi], projeção central mid e origem por fração."""
    lo: float
    mid: float
    hi: float
    origem: tuple[tuple[str, float], ...] = ((CONFIRMED, 1.0),)
    nota: str = ""
    revisar: bool = False

    def frac(self, status: str) -> float:
        return sum(f for s, f in self.origem if s == status)

    @property
    def status(self) -> str:
        """Origem predominante (para rótulos)."""
        return max(self.origem, key=lambda x: x[1])[0] if self.origem else UNKNOWN


def _clip(v: float) -> float:
    return float(min(10.0, max(0.0, v)))


def exact(v: float, status: str = CONFIRMED, note: str = "") -> Nota:
    v = _clip(v)
    return Nota(v, v, v, ((status, 1.0),), note)


def unknown(note: str = "", revisar: bool = False) -> Nota:
    return Nota(0.0, 5.0, 10.0, ((UNKNOWN, 1.0),), note, revisar)


def estimate(mid: float, lo: float = 0.0, hi: float = 10.0, note: str = "", status: str = ESTIMATED) -> Nota:
    lo, mid, hi = _clip(lo), _clip(mid), _clip(hi)
    return Nota(min(lo, mid), mid, max(hi, mid), ((status, 1.0),), note)


def alternatives(values: list[float], note: str = "alternativas na ficha: intervalo entre a pior e a melhor") -> Nota:
    """Ficha com alternativas documentadas: [menor, maior] e ponto médio."""
    lo, hi = _clip(min(values)), _clip(max(values))
    if lo == hi:
        return exact(lo)
    return Nota(lo, (lo + hi) / 2, hi, ((ESTIMATED, 1.0),), note)


def combine(parts: list[tuple[float, Nota]], note: str = "") -> Nota:
    """Média ponderada de parcelas (cada uma com seu intervalo e origem)."""
    total = sum(w for w, _ in parts)
    if total <= 0:
        return unknown(note)
    lo = sum(w * n.lo for w, n in parts) / total
    mid = sum(w * n.mid for w, n in parts) / total
    hi = sum(w * n.hi for w, n in parts) / total
    origem: dict[str, float] = {}
    for w, n in parts:
        for s, f in n.origem:
            origem[s] = origem.get(s, 0.0) + f * w / total
    notes = [n.nota for _, n in parts if n.nota]
    return Nota(lo, mid, hi, tuple(origem.items()), note or "; ".join(notes), any(n.revisar for _, n in parts))


# ---------------------------------------------------------------------------
# Curvas (pares valor→nota), versionadas e editáveis por perfil
# ---------------------------------------------------------------------------
def interp(x: float, points: list[tuple[float, float]]) -> float:
    pts = sorted((float(a), float(b)) for a, b in points)
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 != x0 else y1
    return pts[-1][1]


def log_scale(x: float, a: float, b: float) -> float:
    """L(x,a,b) = 10·clip(ln(x/a)/ln(b/a), 0, 1)."""
    if x <= 0:
        return 0.0
    return 10 * min(1.0, max(0.0, math.log(x / a) / math.log(b / a)))


def band(x: float, a: float, b: float, t: float) -> float:
    """Faixa ideal [a,b] com distância t até zero: 10·max(0, 1 − d/t), d = max(a−x, 0, x−b)."""
    d = max(a - x, 0.0, x - b)
    return 10 * max(0.0, 1 - d / t)


@dataclass(frozen=True)
class Curve:
    points: tuple[tuple[float, float], ...]
    unit: str
    decimals: int = 0


CURVES: dict[str, Curve] = {
    "ram": Curve(((0, 0), (0.25, 1), (0.5, 4), (0.75, 6), (1, 8), (1.5, 9), (2, 9.6), (4, 10)), "× meta", 2),
    "ram_taxa": Curve(((1600, 1), (2400, 3), (3200, 5), (4800, 7), (5600, 8), (6400, 9), (8000, 10)), "MT/s"),
    "ssd": Curve(((0, 0), (0.25, 2), (0.5, 5), (1, 8), (2, 9.5), (4, 10)), "× meta", 2),
    "tela_nitidez": Curve(((90, 2), (110, 5), (140, 8), (170, 9), (220, 10)), "PPI"),
    "tela_brilho": Curve(((200, 2), (250, 4.5), (300, 6.5), (350, 7.5), (400, 8.5), (500, 9.5), (600, 10)), "nits"),
    "tela_cores": Curve(((40, 1), (60, 4), (75, 6), (90, 8), (100, 10)), "% do espaço alvo"),
    "tela_hz": Curve(((30, 1), (60, 7), (90, 8.5), (120, 9.5), (144, 10)), "Hz"),
    "tela_hz_desempenho": Curve(((30, 1), (60, 4), (90, 6), (120, 7.5), (144, 8.5), (165, 9), (240, 10)), "Hz"),
    "usb_dados": Curve(((0, 0), (0.48, 1), (5, 5), (10, 7), (20, 8.5), (40, 10)), "Gbps", 2),
    "peso": Curve(((1, 10), (1.2, 9.3), (1.4, 8.3), (1.6, 7), (1.8, 5.6), (2, 4.3), (2.3, 2.5), (2.6, 1), (3, 0)), "kg", 1),
    "bateria_wh": Curve(((30, 1.5), (40, 3.5), (50, 5.5), (60, 7.3), (70, 8.5), (80, 9.4), (100, 10)), "Wh"),
    "bateria_h": Curve(((2, 1), (4, 4), (6, 6), (8, 8), (12, 10)), "h"),
    "ruido": Curve(((25, 10), (30, 9), (35, 7), (40, 4), (45, 2), (50, 0)), "dB(A)"),
    "garantia": Curve(((0, 0), (6, 3), (12, 6), (24, 9), (36, 10)), "meses"),
}

# Tabelas de preferência (categoria → nota), editáveis por perfil.
TABLES: dict[str, dict[str, float]] = {
    "painel": {"IPS": 9, "OLED": 9, "VA": 7, "TN": 4},
    "proporcao_escritorio": {"16:10": 10, "3:2": 10, "16:9": 7, "outros": 5},
    "proporcao_multimidia": {"16:9": 10, "16:10": 8, "outros": 5},
    "webcam": {"ausente": 0, "480p": 2, "720p": 5, "1080p": 9, "1440p ou mais": 10},
    "wifi": {"Wi‑Fi 4": 3, "Wi‑Fi 5": 6, "Wi‑Fi 6": 8, "Wi‑Fi 6E": 9, "Wi‑Fi 7": 10},
    "ssd_expansao": {"sem expansão ou troca confirmada": 0, "apenas troca": 4, "baia SATA livre": 6,
                     "1 M.2 livre": 9, "2 ou mais M.2 livres": 10},
    "monitores_conexao": {"Direta": 10, "Adaptador simples": 8, "Dock nativo": 6, "Driver USB (DisplayLink)": 3},
    "usb_carga": {"adequada": 10, "limitada": 5, "ausente": 0},
    "suporte": {"No local": 10, "Assistência autorizada": 8, "Envio": 5, "Sem suporte confirmado": 0},
    "ram_futura": {"já chega à meta futura": 10, "chega com slot livre": 10, "exige troca de módulo": 8,
                   "via de upgrade incerta": 9, "teto abaixo da meta futura": 0},
}

DDR_TYPES = ["DDR3", "DDR4", "DDR5", "LPDDR4", "LPDDR4X", "LPDDR5", "LPDDR5X"]
# Faixas JEDEC de cada padrão (MT/s), usadas só para delimitar o intervalo quando a ficha diz "até X".
DDR_RANGES = {"DDR3": (800, 2133), "DDR4": (1600, 3200), "DDR5": (4000, 8800), "LPDDR4": (1600, 4266),
              "LPDDR4X": (1600, 4266), "LPDDR5": (4800, 6400), "LPDDR5X": (6400, 10700)}
MONITOR_METHODS = list(TABLES["monitores_conexao"])
SUPPORT_MODES = list(TABLES["suporte"])


def curve_points(params: dict, key: str) -> list[tuple[float, float]]:
    custom = (params.get("curvas") or {}).get(key)
    return [tuple(p) for p in custom] if custom else list(CURVES[key].points)


def table(params: dict, key: str) -> dict[str, float]:
    return {**TABLES[key], **((params.get("tabelas") or {}).get(key) or {})}


def describe_curve(points, unit: str, decimals: int = 0) -> str:
    return " · ".join(f"{fmt_num(x, decimals)} {unit} → {fmt_num(y, 1).replace(',0', '')}" for x, y in points)


def describe_table(values: dict[str, float]) -> str:
    return " · ".join(f"{k} = {fmt_num(v, 1).replace(',0', '')}" for k, v in values.items())


# ---------------------------------------------------------------------------
# Leitura de campos (unidades brasileiras, gramas → kg, TB comercial)
# ---------------------------------------------------------------------------
def num(row: dict, col: str) -> Optional[float]:
    value = row.get(col)
    parsed = parse_number(value, money=col in MONEYISH)
    if parsed is not None:
        return parsed
    found = numbers(value)
    return found[0] if len(found) == 1 else None


MONEYISH = {PRICE_COL}


def money(row: dict, col: str) -> Optional[float]:
    return parse_number(row.get(col), money=True)


def weight_kg(row: dict) -> list[float]:
    vals = numbers(row.get("Peso (kg)"))
    return [v / 1000 if v > 20 else v for v in vals]  # gramas → kg


COMMERCIAL_TB = [(1, 950, 1100), (2, 1900, 2150), (4, 3800, 4300), (8, 7600, 8600)]


def ssd_gb(row: dict) -> Optional[float]:
    """Capacidade em GB pela convenção comercial: 1 TB = 1000 ou 1024 GB conforme o anúncio, tratados como 1024."""
    v = num(row, "SSD instalado (GB)")
    if v is None:
        return None
    for tb, low, high in COMMERCIAL_TB:
        if low <= v <= high:
            return 1024.0 * tb
    return v


def family_hint(value) -> bool:
    """Dado de família ou pedido de confirmação não comprova a configuração específica."""
    s = norm(value)
    return bool(re.search(r"famíl|famil|confirmar|provável|provavel|assumido|configuração correspondente|conforme", s))


# ---------------------------------------------------------------------------
# Critérios
# ---------------------------------------------------------------------------
Scorer = Callable[[dict, dict, dict], Nota]


@dataclass(frozen=True)
class Criterion:
    key: str
    label: str
    group: str
    sources: tuple[str, ...]
    scorer: Scorer
    rule: Callable[[dict], str]          # texto da regra, gerado das curvas/tabelas do perfil
    example: Optional[tuple[str, str, dict, dict]] = None  # (rótulo A, rótulo B, ficha A, ficha B) para mostrar ganho
    needs: Callable[[dict], Optional[str]] = lambda p: None  # parâmetro ausente que impede a ativação
    fonte: str = ""                       # de onde vem a regra


# --- Preço ------------------------------------------------------------------
def listed_price(row: dict) -> Optional[float]:
    """Preço anunciado (único valor monetário de compra). Só valores finitos maiores que zero contam."""
    value = parse_number(row.get(PRICE_COL), money=True)
    if value is None or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def price_reference(rows: list[dict]) -> Optional[float]:
    """Mediana dos preços válidos de toda a base (par: média dos dois centrais; um preço: ele mesmo)."""
    prices = sorted(p for p in (listed_price(r) for r in rows) if p is not None)
    if not prices:
        return None
    mid = len(prices) // 2
    return prices[mid] if len(prices) % 2 else (prices[mid - 1] + prices[mid]) / 2


def valid_reference(value) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


PRICE_REF_KEY = "preco_M"


def reference_of(refs: dict | None) -> Optional[float]:
    return valid_reference((refs or {}).get(PRICE_REF_KEY))


def price_score(price: float, M: float) -> float:
    """nota = 5 − 5·log2(P/M), limitada a 0–10: metade da referência = 10, a referência = 5, o dobro = 0."""
    return _clip(5 - 5 * math.log2(price / M))


def score_price(row: dict, P: dict, R: dict) -> Nota:
    M = reference_of(R.get("_refs"))
    price = listed_price(row)
    if M is None:
        return unknown("sem referência de preços (nenhum preço válido na base)")
    if price is None:
        return unknown("preço não informado")
    return exact(price_score(price, M), note=f"{fmt_brl(price)} · referência {fmt_brl(M)}")


# --- CPU ----------------------------------------------------------------------
def cpu_part(row: dict, which: str) -> tuple[Optional[float], str, float]:
    """(valor PassMark, origem, tolerância relativa). which = 'single' ou 'multi'."""
    col = "CPU PassMark (single)" if which == "single" else "CPU PassMark (multi)"
    v = num(row, col)
    if v:
        return v, CONFIRMED, 0.0
    key = _cpu_key(row.get("CPU"))
    idx = 1 if which == "single" else 0
    if key in CPU_REFERENCE:
        return float(CPU_REFERENCE[key][idx]), REFERENCE, 0.0
    for pattern, m, s in CPU_ESTIMATES:
        if re.search(pattern, key):
            return float(s if which == "single" else m), ESTIMATED, 0.15
    return None, UNKNOWN, 0.0


CPU_RANGES = {"single": (1500, 5000), "multi": (2000, 40000)}


def score_cpu(row: dict, P: dict, R: dict) -> Nota:
    share_single = float(P.get("cpu_single", 0.4))
    parts, notes = [], []
    for which, share in (("single", share_single), ("multi", 1 - share_single)):
        value, origin, tol = cpu_part(row, which)
        a, b = CPU_RANGES[which]
        if value is None:
            parts.append((share, unknown()))
            notes.append(f"{which} ausente")
        elif origin == ESTIMATED:
            parts.append((share, estimate(log_scale(value, a, b), log_scale(value * (1 - tol), a, b),
                                          log_scale(value * (1 + tol), a, b))))
            notes.append(f"{which} estimado pelo nome (±{tol:.0%})")
        else:
            parts.append((share, exact(log_scale(value, a, b), origin)))
            if origin == REFERENCE:
                notes.append(f"{which} de referência do modelo")
    return combine(parts, "; ".join(notes))


# --- GPU ----------------------------------------------------------------------
GPU_EST_TOLERANCE = 0.30  # tolerância declarada das estimativas de GPU por modelo (tabela interna)


def gpu_value(row: dict) -> tuple[Optional[float], str, str]:
    measured = num(row, "GPU Time Spy Graphics (medido)")
    if measured:
        return measured, CONFIRMED, "Time Spy Graphics medido"
    gpu = norm(row.get("GPU"))
    if is_unknown(gpu):
        return None, UNKNOWN, "GPU não informada"
    for pattern, value in GPU_ESTIMATES:
        if re.search(pattern, gpu):
            return float(value), ESTIMATED, "estimativa pelo modelo da GPU"
    cpu = _cpu_key(row.get("CPU"))
    dual = yes_no(row.get("Dual-channel de fábrica"))  # não se deduz canais só por ser LPDDR
    if "intel" in gpu or "iris" in gpu or "uhd" in gpu:
        found = _intel_igpu(gpu, cpu, dual)
        if found:
            mem = {True: "RAM em dual-channel", False: "RAM em single-channel", None: "canais da RAM não confirmados"}[dual]
            return float(found[0]), ESTIMATED, f"estimativa: {found[1]}; {mem}"
    if "radeon" in gpu or "amd" in gpu:
        found = _amd_igpu(cpu)
        if found:
            return float(found[0] if dual is not False else found[0] * 0.6), ESTIMATED, f"estimativa: {found[1]}"
    return None, UNKNOWN, "GPU sem referência compatível"


def score_gpu(row: dict, P: dict, R: dict) -> Nota:
    value, origin, note = gpu_value(row)
    if value is None:
        return unknown(note)
    if origin == CONFIRMED:
        return exact(log_scale(value, 300, 20000), note=note)
    t = GPU_EST_TOLERANCE
    return estimate(log_scale(value, 300, 20000), log_scale(value * (1 - t), 300, 20000),
                    log_scale(value * (1 + t), 300, 20000), f"{note} (±{t:.0%})")


def dedicated_gpu(row: dict) -> Optional[str]:
    d = row.get("GPU dedicada")
    if is_unknown(d) or yes_no(d) is False:
        return None
    return norm(d)


def score_tgp(row: dict, P: dict, R: dict) -> Nota:
    model = norm(P.get("tgp_modelo"))
    gpu = dedicated_gpu(row)
    if not gpu:
        return Nota(0, 5, 10, ((NOT_APPLICABLE, 1.0),), "GPU integrada: TGP não se aplica (sem penalidade)")
    if model and model not in gpu:
        return unknown(f"fora do escopo: GPU diferente de {P.get('tgp_modelo')}")
    w = num(row, "GPU TGP (W)")
    if w is None:
        return unknown("TGP não informado")
    return exact(band(w, P["tgp_a"], P["tgp_b"], P["tgp_t"]), note=f"{fmt_num(w)} W")


# --- Eficiência da CPU ------------------------------------------------------------
def score_cpu_efficiency(row: dict, P: dict, R: dict) -> Nota:
    e = num(row, "Eficiência da CPU (E)")
    protocol = norm(row.get("Eficiência da CPU — protocolo"))
    if e is None or e <= 0:
        return unknown("sem medição de eficiência")
    if norm(P.get("eficiencia_protocolo")) and protocol != norm(P.get("eficiencia_protocolo")):
        return unknown("fora do escopo: protocolo diferente do de referência")
    return exact(5 + 5 * math.log2(e / float(P["eficiencia_ref"])))


# --- Memória ------------------------------------------------------------------
def ram_meta(P: dict) -> float:
    return float(P.get("ram_meta", 16))


def ram_future(P: dict) -> float:
    return float(P.get("ram_futura") or 2 * ram_meta(P))


def score_ram(row: dict, P: dict, R: dict) -> Nota:
    gb = num(row, "RAM instalada (GB)")
    if not gb:
        return unknown()
    return exact(interp(gb / ram_meta(P), curve_points(P, "ram")), note=f"{fmt_num(gb)} GB ÷ meta {fmt_num(ram_meta(P))} GB")


def ram_upgrade_path(row: dict) -> tuple[Optional[str], str]:
    """('slot', 'troca', 'incerta' ou None) e observação."""
    free = num(row, "Slots RAM livres")
    physical = num(row, "Slots RAM físicos")
    soldered = norm(row.get("RAM soldada"))
    if free is not None and free >= 1:
        return "slot", "slot livre"
    if physical is not None and physical >= 1:
        return "troca", "troca de módulo"
    if physical == 0 or (soldered.startswith("sim") and physical is None):
        return None, "sem slot (soldada)"
    return "incerta", "via de upgrade não confirmada"


def score_ram_future(row: dict, P: dict, R: dict) -> Nota:
    F = ram_future(P)
    T = table(P, "ram_futura")
    installed = num(row, "RAM instalada (GB)")
    if installed and installed >= F:
        return exact(T["já chega à meta futura"], note=f"já vem com {fmt_num(installed)} GB")
    ceiling = num(row, "RAM máxima oficial (GB)")
    if ceiling is None:
        return unknown("teto oficial não informado")
    if family_hint(row.get("RAM máxima oficial (GB)")):
        return unknown("teto de família, não da configuração", revisar=True)
    if ceiling < F:
        return exact(T["teto abaixo da meta futura"], note=f"teto oficial {fmt_num(ceiling)} GB < {fmt_num(F)} GB")
    path, note = ram_upgrade_path(row)
    if path == "slot":
        return exact(T["chega com slot livre"], note=note)
    if path == "troca":
        return exact(T["exige troca de módulo"], note=note)
    if path is None:
        return exact(T["teto abaixo da meta futura"], note=note)
    return estimate(T["via de upgrade incerta"], T["exige troca de módulo"], T["chega com slot livre"], note)


def ddr_type(row: dict) -> Optional[str]:
    s = norm(row.get("Tipo RAM")).replace(" ", "").upper()
    for t in sorted(DDR_TYPES, key=len, reverse=True):
        if t in s:
            return t
    return None


def score_ddr(row: dict, P: dict, R: dict) -> Nota:
    pref = P.get("ddr_pref") or {}
    t = ddr_type(row)
    if t is None:
        return unknown("padrão DDR não informado")
    return exact(float(pref.get(t, 5)), note=t)


def ram_rate(row: dict) -> tuple[Optional[float], Optional[float], bool, str]:
    """(mín, máx, ambíguo?, observação) da taxa efetiva em MT/s."""
    raw = row.get("Velocidade RAM")
    if is_unknown(raw):
        return None, None, False, "taxa não informada"
    s = norm(raw)
    vals = numbers(raw)
    if not vals:
        return None, None, False, "taxa não informada"
    if "mhz" in s and "mt/s" not in s:
        return None, None, True, "valor em MHz: confira se é MT/s (não convertido automaticamente)"
    if "gb/s" in s:
        return None, None, True, "largura de banda agregada não é taxa MT/s"
    if s.startswith("até") or s.startswith("ate ") or "até" in s:
        top = max(vals)
        low = DDR_RANGES.get(ddr_type(row) or "", (None, None))[0]
        return (low or None), top, False, f"“até {fmt_num(top)}”: taxa efetiva entre o mínimo do padrão e esse teto"
    if len(vals) > 1:
        return min(vals), max(vals), False, "alternativas"
    return vals[0], vals[0], False, ""


def score_ram_rate(row: dict, P: dict, R: dict) -> Nota:
    lo, hi, ambiguous, note = ram_rate(row)
    pts = curve_points(P, "ram_taxa")
    if ambiguous:
        return unknown(note, revisar=True)
    if hi is None:
        return unknown(note)
    if lo is None:
        return estimate(interp(hi, pts) / 2, 0, interp(hi, pts), note)
    if lo == hi:
        return exact(interp(hi, pts), note=f"{fmt_num(hi)} MT/s")
    return estimate((interp(lo, pts) + interp(hi, pts)) / 2, interp(lo, pts), interp(hi, pts), note)


# --- Armazenamento --------------------------------------------------------------
def score_ssd(row: dict, P: dict, R: dict) -> Nota:
    gb = ssd_gb(row)
    if not gb:
        return unknown()
    meta = float(P.get("ssd_meta", 512))
    return exact(interp(gb / meta, curve_points(P, "ssd")), note=f"{fmt_num(gb)} GB ÷ meta {fmt_num(meta)} GB")


def score_storage_expansion(row: dict, P: dict, R: dict) -> Nota:
    T = table(P, "ssd_expansao")
    free = num(row, "Slots M.2 livres")
    obs = norm(row.get("Armazenamento máx./observação"))
    if free is not None and free >= 2:
        return exact(T["2 ou mais M.2 livres"])
    if free is not None and free >= 1:
        return exact(T["1 M.2 livre"])
    swap = bool(re.search(r"substitu|troca|trocar|substituir", obs))
    base = T["apenas troca"] if swap else T["sem expansão ou troca confirmada"]
    bay_explicit = re.search(r"baia[^.;]*livre", obs)
    bay_mention = re.search(r"2[,.]5|sata", obs)
    if bay_explicit:
        return exact(T["baia SATA livre"], note="baia livre informada")
    if bay_mention:
        return alternatives([base, T["baia SATA livre"]], "menção a baia/SATA sem confirmar que está livre")
    if free is None and not swap:
        return unknown("slots M.2 livres não informados")
    return exact(base, note="troca do SSD" if swap else "sem expansão ou troca confirmada")


# --- Tela -----------------------------------------------------------------------------
def score_screen_size(row: dict, P: dict, R: dict) -> Nota:
    d = num(row, "Tela (pol.)")
    if not d:
        return unknown()
    return exact(band(d, P["tela_a"], P["tela_b"], P["tela_t"]), note=f"{fmt_num(d, 1)} pol.")


def resolutions(value) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for a, b in re.findall(r"(\d{3,4})\s*x\s*(\d{3,4})", norm(value))]


def ppi(row: dict) -> tuple[Optional[float], str]:
    res = resolutions(row.get("Resolução"))
    d = num(row, "Tela (pol.)")
    if not res:
        return None, ("resolução sem dimensões em pixels" if not is_unknown(row.get("Resolução")) else "")
    if not d:
        return None, "diagonal não informada"
    w, h = res[0]
    return math.hypot(w, h) / d, f"{w}×{h} em {fmt_num(d, 1)} pol."


def score_sharpness(row: dict, P: dict, R: dict) -> Nota:
    value, note = ppi(row)
    if value is None:
        return unknown(note, revisar=bool(note))
    return exact(interp(value, curve_points(P, "tela_nitidez")), note=f"{fmt_num(value)} PPI ({note})")


def aspect_of(row: dict) -> Optional[str]:
    s = norm(row.get("Proporção"))
    for label in ("16:10", "16:9", "3:2", "4:3", "21:9"):
        if label in s:
            return label
    res = resolutions(row.get("Resolução"))
    if res:
        w, h = res[0]
        ratio = max(w, h) / min(w, h)
        for label, r in (("16:10", 1.6), ("16:9", 16 / 9), ("3:2", 1.5), ("4:3", 4 / 3)):
            if abs(ratio - r) / r <= 0.01:
                return label
        return "outros"
    return None


def score_aspect(row: dict, P: dict, R: dict) -> Nota:
    T = table(P, "proporcao_" + P.get("proporcao_pref", "escritorio"))
    label = aspect_of(row)
    if label is None:
        return unknown()
    return exact(float(T.get(label, T["outros"])), note=label)


def panel_kind(text: str) -> Optional[str]:
    s = norm(text)
    if "oled" in s:
        return "OLED"
    if re.search(r"ips[- ]?(level|like|type)", s):
        return None  # termo de marketing: não identifica a tecnologia
    if re.search(r"\bips\b", s):
        return "IPS"
    if re.search(r"\bva\b", s) and "wva" not in s and "uwva" not in s:
        return "VA"
    if re.search(r"\btn\b", s):
        return "TN"
    return None


def score_panel(row: dict, P: dict, R: dict) -> Nota:
    raw = row.get("Painel")
    if is_unknown(raw):
        return unknown()
    T = table(P, "painel")
    kinds = [panel_kind(part) for part in re.split(r"\bou\b", norm(raw))]
    known = [k for k in kinds if k]
    if not known:
        return unknown(f"“{raw}” não identifica a tecnologia de forma inequívoca", revisar=True)
    if len(kinds) > 1:
        if len(known) < len(kinds):
            return unknown("alternativas com tecnologia não identificada")
        return alternatives([T[k] for k in known])
    return exact(T[known[0]], note=known[0])


def score_brightness(row: dict, P: dict, R: dict) -> Nota:
    raw = row.get("Brilho (nits)")
    if re.search(r"hdr|pico|peak", norm(raw)):
        return unknown("pico HDR não é brilho SDR sustentado", revisar=True)
    vals = numbers(raw)
    if not vals:
        return unknown()
    pts = curve_points(P, "tela_brilho")
    return alternatives([interp(v, pts) for v in vals]) if len(vals) > 1 else exact(interp(vals[0], pts), note=f"{fmt_num(vals[0])} nits")


def score_color(row: dict, P: dict, R: dict) -> Nota:
    space = norm(P.get("espaco_cor", "sRGB"))
    raw = norm(row.get("Cobertura de cores"))
    if is_unknown(raw):
        return unknown()
    found = [(float(n.replace(",", ".")), (sp or "").strip()) for n, sp in
             re.findall(r"(\d+(?:[.,]\d+)?)\s*%\s*(srgb|ntsc|dci-p3|p3|adobe(?: rgb)?)?", raw)]
    same = [v for v, sp in found if sp and sp.replace(" ", "") == space.replace(" ", "")]
    if not same:
        return unknown(f"cobertura informada em outro espaço; o alvo é {P.get('espaco_cor', 'sRGB')} (não convertido)")
    if "volume" in raw:
        return unknown("volume de cor não é cobertura", revisar=True)
    pts = curve_points(P, "tela_cores")
    return alternatives([interp(v, pts) for v in same]) if len(same) > 1 else exact(interp(same[0], pts), note=f"{fmt_num(same[0], 1)}%")


def score_refresh(row: dict, P: dict, R: dict) -> Nota:
    vals = numbers(row.get("Taxa de atualização (Hz)"))
    if not vals:
        return unknown()
    pts = curve_points(P, "tela_hz_desempenho" if P.get("hz_curva") == "desempenho" else "tela_hz")
    return alternatives([interp(v, pts) for v in vals]) if len(vals) > 1 else exact(interp(vals[0], pts))


# --- Conectividade ----------------------------------------------------------------------
def monitor_method(row: dict) -> Optional[str]:
    s = norm(row.get("Monitores externos — conexão"))
    if is_unknown(s):
        return None
    for method, pattern in (("Driver USB (DisplayLink)", r"displaylink|driver"), ("Dock nativo", r"dock"),
                            ("Adaptador simples", r"adapt|hub"), ("Direta", r"diret|nativ|hdmi|thunderbolt|usb-?c")):
        if re.search(pattern, s):
            return method
    return None


def monitors_scenario(P: dict, R: dict) -> tuple[int, bool]:
    """(quantidade alvo, tela interna ativa?) — herdado do requisito, se houver; senão a meta desejada."""
    if R.get("min_monitors"):
        return int(R["min_monitors"]), bool(R.get("monitor_internal_on"))
    return int(P.get("monitores_meta") or 0), bool(P.get("monitores_interna", False))


RESOLUTION_ALIASES = {"8k": (7680, 4320), "5k": (5120, 2880), "4k": (3840, 2160), "uhd": (3840, 2160), "qhd": (2560, 1440),
                      "2k": (2560, 1440), "wuxga": (1920, 1200), "fhd": (1920, 1080), "full hd": (1920, 1080), "hd": (1366, 768)}


def resolution_pixels(value) -> Optional[int]:
    """'1920×1080', '2560 x 1440' ou apelidos (Full HD, QHD, 4K) → total de pixels."""
    s = norm(value)
    if is_unknown(s):
        return None
    m = re.search(r"(\d{3,5})\s*[x×*]\s*(\d{3,5})", s)
    if m:
        return int(m.group(1)) * int(m.group(2))
    for alias, (w, h) in RESOLUTION_ALIASES.items():
        if re.search(rf"\b{alias}\b", s):
            return w * h
    return None


def monitors_duplicated(row: dict) -> Optional[bool]:
    """True se a fonte só comprova imagem duplicada (espelhada); False se comprova telas independentes (estendido)."""
    s = norm(row.get("Monitores externos — modo de imagem"))
    if is_unknown(s):
        return None
    if re.search(r"duplic|espelh|mirror|clon", s):
        return True
    if re.search(r"estend|extend|independ", s):
        return False
    return None


def monitors_combination(row: dict, R: dict) -> tuple[Optional[bool], str]:
    """Resolução e Hz exigidos em Requisitos mínimos contra o máximo comprovado para a combinação de telas.
    (True, '') comprovado · (False, motivo) falha comprovada · (None, motivo) não comprovado · (True, '') sem exigência."""
    want_res = resolution_pixels(R.get("monitor_resolution"))
    want_hz = float(R.get("monitor_hz") or 0)
    if not want_res and not want_hz:
        return True, ""
    got_res = resolution_pixels(row.get("Monitores externos — resolução máx."))
    got_hz = num(row, "Monitores externos — Hz máx.")
    if want_res and got_res is not None and got_res < want_res:
        return False, f"resolução máxima {row.get('Monitores externos — resolução máx.')} abaixo da exigida"
    if want_hz and got_hz is not None and got_hz < want_hz:
        return False, f"frequência máxima {fmt_num(got_hz)} Hz abaixo da exigida ({fmt_num(want_hz)} Hz)"
    if (want_res and got_res is None) or (want_hz and got_hz is None):
        return None, "combinação de resolução e frequência não comprovada"
    return True, ""


def video_output_hint(row: dict) -> bool:
    """Há saída de vídeo, mas isso não comprova quantos monitores independentes funcionam ao mesmo tempo."""
    return bool(yes_no(row.get("USB‑C com vídeo")) or yes_no(row.get("HDMI"))
                or re.search(r"thunderbolt|usb4", norm(row.get("Thunderbolt / USB4"))))


def score_monitors(row: dict, P: dict, R: dict) -> Nota:
    T = table(P, "monitores_conexao")
    target, internal = monitors_scenario(P, R)
    count = num(row, "Monitores externos (quantidade)")
    if monitors_duplicated(row):
        return exact(0.0, note="a fonte só comprova imagem duplicada, não telas independentes")
    if count is None:
        return unknown("saída de vídeo não comprova monitores independentes simultâneos" if video_output_hint(row)
                       else "suporte a monitores externos não confirmado (portas não bastam)")
    internal_ok = yes_no(row.get("Monitores externos — tela interna ativa"))
    if count < target:
        return exact(0.0, note=f"{fmt_num(count)} tela(s) externa(s) < {target}")
    if internal and internal_ok is False:
        return exact(0.0, note="a quantidade só vale com a tela interna desligada")
    combo, why = monitors_combination(row, R)
    if combo is False:
        return exact(0.0, note=why)
    method = monitor_method(row)
    if method is None:
        return estimate(sum(T.values()) / len(T), min(T.values()), max(T.values()),
                        "quantidade confirmada; modo de conexão desconhecido (sem presumir incompatibilidade)")
    note = f"{fmt_num(count)} tela(s), {method.lower()}"
    if combo is None:
        note += "; " + why
    elif not (R.get("monitor_resolution") or R.get("monitor_hz")):
        note += "; resolução e Hz dos seus monitores ainda a verificar"
    if internal and internal_ok is None:
        return estimate(T[method], 0, T[method], note + "; tela interna ativa não confirmada")
    return exact(T[method], note=note)


def usb_c_absent(row: dict) -> bool:
    s = norm(row.get("USB‑C"))
    return s.startswith(("não", "nao", "0", "nenhum", "sem "))


def usb_c_gbps(row: dict) -> Optional[float]:
    v = num(row, "USB‑C dados (Gbps)")
    if v is not None:
        return v
    s = norm(row.get("USB‑C")) + " " + norm(row.get("Thunderbolt / USB4"))
    s = s.replace("não informado", "")
    if re.search(r"thunderbolt ?[345]|usb4", s) and not norm(row.get("Thunderbolt / USB4")).startswith("não"):
        return 40.0
    m = re.search(r"(\d+(?:[.,]\d+)?) ?gbps", s)
    if m:
        return float(m.group(1).replace(",", "."))
    if re.search(r"gen ?2x2", s):
        return 20.0
    if re.search(r"gen ?2", s):
        return 10.0
    if re.search(r"gen ?1|3\.0\b", s):
        return 5.0
    if re.search(r"usb ?2\.0", s):
        return 0.48
    return None


def usb_c_charge(row: dict) -> Optional[str]:
    s = norm(row.get("USB‑C com carregamento"))
    if is_unknown(s):
        return None
    if re.search(r"limitad|lent|baixa pot", s):
        return "limitada"
    flag = yes_no(s)
    if flag is True or "power delivery" in s:
        return "adequada"
    if flag is False:
        return "ausente"
    return None


def score_usb_c(row: dict, P: dict, R: dict) -> Nota:
    if usb_c_absent(row):
        return exact(0.0, note="sem USB‑C")
    pts = curve_points(P, "usb_dados")
    gbps = usb_c_gbps(row)
    data = exact(interp(gbps, pts), note=f"{fmt_num(gbps, 2).rstrip('0').rstrip(',')} Gbps") if gbps is not None else unknown("taxa de dados desconhecida")
    if R.get("usb_c_charge") == "adequada":  # a recarga adequada já é exigida: só os dados contam
        return data
    T = table(P, "usb_carga")
    charge = usb_c_charge(row)
    charge_n = exact(T[charge], note=f"recarga {charge}") if charge else unknown("recarga desconhecida")
    return combine([(0.6, data), (0.4, charge_n)])


WIFI_KEYS = {"7": "Wi‑Fi 7", "6e": "Wi‑Fi 6E", "6": "Wi‑Fi 6", "5": "Wi‑Fi 5", "4": "Wi‑Fi 4"}
WIFI_80211 = {"be": "7", "ax": "6", "ac": "5", "n": "4"}


def score_wifi(row: dict, P: dict, R: dict) -> Nota:
    s = norm(row.get("Wi‑Fi"))
    gens = re.findall(r"wi-?fi ?(7|6e|6|5|4)\b", s) or [WIFI_80211[g] for g in re.findall(r"802\.11 ?(be|ax|ac|n)\b", s)]
    if not gens:
        return unknown()
    T = table(P, "wifi")
    values = [T[WIFI_KEYS[g]] for g in gens]
    return alternatives(values) if len(set(values)) > 1 else exact(values[0], note=WIFI_KEYS[gens[0]])


def score_rj45(row: dict, P: dict, R: dict) -> Nota:
    flag = yes_no(row.get("Ethernet RJ‑45"))
    return unknown() if flag is None else exact(10.0 if flag else 0.0)


# --- Teclado e reuniões ----------------------------------------------------------------
def score_layout(row: dict, P: dict, R: dict) -> Nota:
    pref = P.get("layout_pref")
    raw = row.get("Teclado ABNT2")
    flag = yes_no(raw)
    if flag is None:
        return unknown()
    is_pref = flag if norm(pref) == "abnt2" else (not flag if pref else None)
    value = 10.0 if is_pref else 0.0
    return estimate(value, note="layout provável; confirmar unidade") if family_hint(raw) else exact(value)


def _presence(row: dict, col: str, pref: str) -> Nota:
    raw = row.get(col)
    flag = yes_no(raw)
    if flag is None:
        return unknown()
    want = pref != "indesejado"
    value = 10.0 if flag == want else 0.0
    return estimate(value) if family_hint(raw) else exact(value)


def score_numpad(row: dict, P: dict, R: dict) -> Nota:
    return _presence(row, "Teclado numérico", P.get("numerico_pref", "desejado"))


def score_backlight(row: dict, P: dict, R: dict) -> Nota:
    return _presence(row, "Teclado retroiluminado", P.get("luz_pref", "desejado"))


def webcam_class(value) -> Optional[str]:
    s = norm(value)
    if is_unknown(s):
        return None
    if s.startswith(("não", "sem ")):
        return "ausente"
    if re.search(r"2160|4k|1440|qhd|5 ?mp", s):
        return "1440p ou mais"
    if re.search(r"1080|fhd|full hd|2 ?mp", s):
        return "1080p"
    if re.search(r"720|\bhd\b|1 ?mp|0[,.]9 ?mp", s):
        return "720p"
    if re.search(r"480|vga|0[,.]3 ?mp", s):
        return "480p"
    return None


def score_webcam(row: dict, P: dict, R: dict) -> Nota:
    raw = row.get("Webcam")
    cls = webcam_class(raw)
    if cls is None:
        return unknown()
    T = table(P, "webcam")
    if family_hint(raw):
        return estimate(T[cls], note=f"{cls} (dado de família ou a confirmar)")
    return exact(T[cls], note=cls)


# --- Mobilidade e conforto ------------------------------------------------------------
def score_weight(row: dict, P: dict, R: dict) -> Nota:
    vals = weight_kg(row)
    if not vals:
        return unknown()
    pts = curve_points(P, "peso")
    return alternatives([interp(v, pts) for v in vals]) if len(vals) > 1 else exact(interp(vals[0], pts), note=f"{fmt_num(vals[0], 2)} kg")


def score_battery(row: dict, P: dict, R: dict) -> Nota:
    if P.get("bateria_modo") == "autonomia":
        h = num(row, "Autonomia medida (h)")
        protocol = norm(row.get("Autonomia — protocolo"))
        if h is None:
            return unknown("sem autonomia medida")
        if norm(P.get("bateria_protocolo")) and protocol != norm(P.get("bateria_protocolo")):
            return unknown("fora do escopo: protocolo de autonomia diferente")
        return exact(interp(h, curve_points(P, "bateria_h")), note=f"{fmt_num(h, 1)} h medidas")
    vals = numbers(row.get("Bateria (Wh)"))
    if not vals:
        return unknown()
    pts = curve_points(P, "bateria_wh")
    return alternatives([interp(v, pts) for v in vals]) if len(vals) > 1 else exact(interp(vals[0], pts), note=f"{fmt_num(vals[0])} Wh")


def score_noise(row: dict, P: dict, R: dict) -> Nota:
    db = num(row, "Ruído (dB(A))")
    if db is None:
        return unknown("sem medição comparável")
    if norm(P.get("ruido_protocolo")) and norm(row.get("Ruído — protocolo")) != norm(P.get("ruido_protocolo")):
        return unknown("fora do escopo: protocolo de ruído diferente")
    return exact(interp(db, curve_points(P, "ruido")), note=f"{fmt_num(db)} dB(A)")


def material_kind(value) -> list[str]:
    s = norm(value)
    metal = bool(re.search(r"alum|metál|metal|magnés|magnes", s))
    plastic = bool(re.search(r"plást|plast|\babs\b|pc\+abs|policarbonato", s))
    varies = bool(re.search(r"\bvaria|\bou\b|opcional", s))
    if metal and plastic:
        return ["metal", "plástico"] if varies else ["misto"]
    return ["metal"] if metal else ["plástico"] if plastic else []


def score_material(row: dict, P: dict, R: dict) -> Nota:
    pref = P.get("material_pref") or {}
    kinds = material_kind(row.get("Material / construção"))
    if not kinds:
        return unknown()
    values = [float(pref.get(k, 5)) for k in kinds]
    return alternatives(values) if len(values) > 1 else exact(values[0], note=kinds[0])


# --- Compra e suporte ------------------------------------------------------------------
def os_family(value) -> Optional[str]:
    s = norm(value)
    if is_unknown(s):
        return None
    if "windows" in s:
        return "Windows"
    if "macos" in s or "mac os" in s:
        return "macOS"
    if re.search(r"linux|ubuntu|fedora|debian", s):
        return "Linux"
    if re.search(r"chrome", s):
        return "ChromeOS"
    if re.search(r"sem sistema|free ?dos|sem so\b", s):
        return "Sem sistema"
    return None


def os_license(row: dict) -> Optional[str]:
    s = norm(row.get("Licença do sistema"))
    if "fábrica" in s or "fabrica" in s:
        return "fábrica"
    if s.startswith(("não", "nao")) or re.search(r"orçad|orcad|separad|à parte|a parte", s):
        return "não"
    fam = os_family(row.get("Sistema operacional"))
    if fam in ("Windows", "macOS", "ChromeOS") and not family_hint(row.get("Sistema operacional")):
        return "fábrica"  # sistema comercial instalado de fábrica no SKU
    return None


def score_os(row: dict, P: dict, R: dict) -> Nota:
    preferred = P.get("so_pref")
    accepted = set(P.get("so_aceitos") or [])
    fam = os_family(row.get("Sistema operacional"))
    lic = os_license(row)
    if fam is None:
        return unknown()
    if fam == preferred:
        return exact(10.0 if lic == "fábrica" else 5.0 if lic is None else 0.0, note=f"{fam}, licença {lic or 'não confirmada'}")
    return exact(5.0 if fam in accepted else 0.0, note=fam)


def warranty_months(row: dict) -> tuple[Optional[float], bool]:
    raw = row.get("Garantia informada")
    if is_unknown(raw):
        return None, False
    s = norm(raw)
    m = re.search(r"(\d+)\s*(mes|meses|m\b)", s)
    y = re.search(r"(\d+)\s*ano", s)
    months = float(m.group(1)) if m else float(y.group(1)) * 12 if y else None
    return months, family_hint(raw)


def score_warranty(row: dict, P: dict, R: dict) -> Nota:
    months, uncertain = warranty_months(row)
    if months is None:
        return unknown("prazo não informado (não significa zero)")
    v = interp(months, curve_points(P, "garantia"))
    return estimate(v, note=f"{fmt_num(months)} meses a confirmar") if uncertain else exact(v, note=f"{fmt_num(months)} meses")


def score_support(row: dict, P: dict, R: dict) -> Nota:
    s = norm(row.get("Suporte (modalidade)"))
    if is_unknown(s):
        return unknown("modalidade não comprovada")
    T = table(P, "suporte")
    for mode, pattern in (("No local", r"local|on-?site|domic"), ("Assistência autorizada", r"autoriz|balcão|balcao"),
                          ("Envio", r"envio|correio|coleta"), ("Sem suporte confirmado", r"^sem")):
        if re.search(pattern, s):
            return exact(T[mode], note=mode)
    return unknown("modalidade não reconhecida", revisar=True)


# --- Textos das regras (gerados das definições) ----------------------------------------
def _c(key: str, decimals: Optional[int] = None):
    return lambda P: describe_curve(curve_points(P, key), CURVES[key].unit, CURVES[key].decimals if decimals is None else decimals)


def _t(key: str, prefix: str = "", suffix: str = ""):
    return lambda P: f"{prefix}{describe_table(table(P, key))}{suffix}"


def _needs(*params: str, label: str = ""):
    return lambda P: None if all(P.get(p) not in (None, "", {}, []) for p in params) else label


def rule_cpu(P: dict) -> str:
    s = float(P.get("cpu_single", 0.4))
    return (f"PassMark em escala logarítmica L(x,a,b) = 10·clip(ln(x/a)/ln(b/a), 0, 1): single core de 1.500 a 5.000 e "
            f"multicore de 2.000 a 40.000; combinação {s:.0%} single + {1 - s:.0%} multi. Cada parte vem do cadastro, da "
            "referência do modelo exato ou, por último, de estimativa identificada (±15%). Parte ausente fica no intervalo 0 a 10.")


CRITERIA: list[Criterion] = [
    Criterion("preco", "Preço", "Preço", (PRICE_COL,), score_price,
              lambda P: "Nota = 5 − 5·log2(P/M), limitada a 0–10. P é o preço anunciado e M a referência de preços da base "
              "(mediana de todos os preços cadastrados, guardada e estável). Metade da referência = 10, a referência = 5, "
              "o dobro = 0. Sem preço, a nota fica N/D (não vira 5).",
              fonte="Preço anunciado e referência de preços da base"),
    Criterion("cpu", "Processador (CPU)", "Desempenho", ("CPU", "CPU PassMark (multi)", "CPU PassMark (single)"), score_cpu, rule_cpu,
              ("PassMark 2.200/6.300", "PassMark 3.400/14.800", {"CPU PassMark (single)": 2200, "CPU PassMark (multi)": 6300},
               {"CPU PassMark (single)": 3400, "CPU PassMark (multi)": 14800}), fonte="cpubenchmark.net (PassMark)"),
    Criterion("gpu", "Gráficos (GPU)", "Desempenho", ("GPU", "GPU Time Spy Graphics (medido)", "CPU", "Dual-channel de fábrica"),
              score_gpu, lambda P: "3DMark Time Spy Graphics Score em escala logarítmica L(x, 300, 20.000). Prioridade: medido neste "
              "notebook; depois estimativa identificada pelo modelo da GPU (±30%). Integrada: estimativa considera a configuração da "
              "RAM informada (dual-channel), sem deduzir canais por ser LPDDR. TGP não multiplica desempenho.",
              ("integrada ~1.500", "RTX 4050 ~8.700", {"GPU Time Spy Graphics (medido)": 1500}, {"GPU Time Spy Graphics (medido)": 8700}),
              fonte="3DMark Time Spy (Graphics Score)"),
    Criterion("cpu_eficiencia", "Eficiência da CPU", "Desempenho", ("Eficiência da CPU (E)", "Eficiência da CPU — protocolo"),
              score_cpu_efficiency, lambda P: "Trabalho por energia da CPU no mesmo ensaio. Nota = clip(5 + 5·log2(E/E_ref), 0, 10): "
              "metade da referência = 0, igual = 5, dobro = 10. Nunca PassMark ÷ TDP; dado do aparelho inteiro não vale para a CPU. "
              "Use só se poupar energia for uma preferência independente de rapidez.",
              needs=_needs("eficiencia_ref", label="defina a referência E_ref e o protocolo"), fonte="Ensaio do usuário"),
    Criterion("gpu_tgp", "Potência da GPU (TGP)", "Desempenho", ("GPU dedicada", "GPU TGP (W)"), score_tgp,
              lambda P: "Preferência por faixa de TGP declarada [a, b] com tolerância t, só para o mesmo modelo de GPU dedicada em "
              "condições equivalentes. Não dá bônus de desempenho; GPU integrada não é penalizada.",
              needs=_needs("tgp_a", "tgp_b", "tgp_t", "tgp_modelo", label="defina o modelo de GPU e a faixa de TGP"),
              fonte="Ficha do fabricante"),
    Criterion("ram", "RAM instalada", "Memória", ("RAM instalada (GB)",), score_ram,
              lambda P: f"x = GB ÷ meta de conforto ({fmt_num(ram_meta(P))} GB). " + _c("ram", 2)(P),
              ("8 GB", "16 GB", {"RAM instalada (GB)": 8}, {"RAM instalada (GB)": 16})),
    Criterion("ram_futura", "Prontidão para a RAM futura", "Memória",
              ("RAM instalada (GB)", "RAM máxima oficial (GB)", "Slots RAM livres", "Slots RAM físicos", "RAM soldada"),
              score_ram_future, lambda P: f"Chegar à meta futura de {fmt_num(ram_future(P))} GB: "
              + describe_table(table(P, "ram_futura")) + ". Também dá crédito a quem já vem com a meta futura (por isso o peso "
              "padrão é baixo). RAM parcialmente soldada não prova que todos os módulos são soldados.",
              needs=lambda P: None if ram_future(P) > ram_meta(P) else "a meta futura deve ser maior que a meta de conforto"),
    Criterion("ram_ddr", "Padrão DDR", "Memória", ("Tipo RAM",), score_ddr,
              lambda P: "Preferência explícita: 10 para o conjunto preferido, 5 para indiferentes, 0 para indesejados. "
              "Sem vantagem automática para LPDDR ou DDR mais novo.",
              needs=_needs("ddr_pref", label="escolha os padrões DDR preferidos e indesejados")),
    Criterion("ram_taxa", "Taxa da RAM (MT/s)", "Memória", ("Velocidade RAM", "Tipo RAM"), score_ram_rate,
              lambda P: "Taxa efetiva da configuração instalada. " + _c("ram_taxa")(P) + ". MHz e GB/s não são convertidos "
              "automaticamente; “até X” vira intervalo entre o mínimo do padrão e X.",
              ("3200 MT/s", "5600 MT/s", {"Velocidade RAM": "3200 MT/s"}, {"Velocidade RAM": "5600 MT/s"})),
    Criterion("ssd", "SSD instalado", "Armazenamento", ("SSD instalado (GB)",), score_ssd,
              lambda P: f"x = GB ÷ meta ({fmt_num(float(P.get('ssd_meta', 512)))} GB). " + _c("ssd", 2)(P)
              + ". Convenção: 1 TB comercial (1000 ou 1024 GB) = 1024 GB.",
              ("256 GB", "512 GB", {"SSD instalado (GB)": 256}, {"SSD instalado (GB)": 512})),
    Criterion("ssd_expansao", "Expansão de armazenamento", "Armazenamento", ("Slots M.2 livres", "Armazenamento máx./observação"),
              score_storage_expansion, _t("ssd_expansao", suffix=". Vale a melhor opção comprovada; zero slots livres não comprova "
                                          "troca e menção genérica a SATA não comprova baia livre.")),
    Criterion("tela_tamanho", "Tamanho da tela", "Tela", ("Tela (pol.)",), score_screen_size,
              lambda P: (f"Faixa ideal de {fmt_num(P['tela_a'], 1)} a {fmt_num(P['tela_b'], 1)} pol.; a nota cai a zero a "
                         f"{fmt_num(P['tela_t'], 1)} pol. da faixa." if P.get("tela_a") else "Faixa ideal [a, b] e distância t até zero.")
              + " Limites obrigatórios ficam só em Requisitos mínimos.",
              needs=_needs("tela_a", "tela_b", "tela_t", label="defina a faixa ideal de tamanho e a tolerância")),
    Criterion("tela_nitidez", "Nitidez (PPI)", "Tela", ("Resolução", "Tela (pol.)"), score_sharpness,
              lambda P: "PPI = √(largura² + altura²) ÷ diagonal. " + _c("tela_nitidez")(P) + ". Rótulos como “FHD” sem pixels não são adivinhados.",
              ("1366×768 em 15,6\"", "1920×1080 em 15,6\"", {"Resolução": "1366x768", "Tela (pol.)": 15.6},
               {"Resolução": "1920x1080", "Tela (pol.)": 15.6})),
    Criterion("tela_proporcao", "Proporção", "Tela", ("Proporção", "Resolução"), score_aspect,
              lambda P: describe_table(table(P, "proporcao_" + P.get("proporcao_pref", "escritorio")))
              + ". Sem campo, deduzida dos pixels com tolerância de 1%."),
    Criterion("tela_painel", "Tipo de painel", "Tela", ("Painel",), score_panel,
              _t("painel", suffix=". Termos de marketing (IPS-level, WVA) não identificam a tecnologia: N/D. Brilho e cores têm critérios próprios.")),
    Criterion("tela_brilho", "Brilho", "Tela", ("Brilho (nits)",), score_brightness,
              lambda P: "Nits SDR. " + _c("tela_brilho")(P) + ". Pico HDR não conta.",
              ("250 nits", "300 nits", {"Brilho (nits)": 250}, {"Brilho (nits)": 300})),
    Criterion("tela_cores", "Cobertura de cores", "Tela", ("Cobertura de cores",), score_color,
              lambda P: f"Cobertura do espaço {P.get('espaco_cor', 'sRGB')}. " + _c("tela_cores")(P)
              + ". NTSC ou P3 não são convertidos; volume não é cobertura."),
    Criterion("tela_hz", "Taxa de atualização", "Tela", ("Taxa de atualização (Hz)",), score_refresh,
              lambda P: _c("tela_hz_desempenho" if P.get("hz_curva") == "desempenho" else "tela_hz")(P)),
    Criterion("monitores", "Monitores externos", "Conectividade",
              ("Monitores externos (quantidade)", "Monitores externos — conexão", "Monitores externos — tela interna ativa"),
              score_monitors, lambda P: "Telas externas independentes simultâneas, em modo estendido, na forma mais simples que "
              "atende ao cenário: " + describe_table(table(P, "monitores_conexao")) + "; impossibilidade comprovada = 0. "
              "Contar portas não prova suporte. Resolução e Hz ainda não avaliados: confirme a compatibilidade completa.",
              needs=lambda P: None if P.get("monitores_meta") else "defina quantas telas externas deseja"),
    Criterion("usb_c_dados", "USB‑C (dados e recarga)", "Conectividade",
              ("USB‑C", "USB‑C dados (Gbps)", "Thunderbolt / USB4", "USB‑C com carregamento"), score_usb_c,
              lambda P: "Porta ausente = 0. Senão 60% dados + 40% recarga do próprio notebook. Dados: " + _c("usb_dados", 2)(P)
              + ". Recarga: " + describe_table(table(P, "usb_carga")) + ". Vídeo conta só em Monitores externos."),
    Criterion("wifi", "Wi‑Fi", "Conectividade", ("Wi‑Fi",), score_wifi, _t("wifi", suffix=".")),
    Criterion("rj45", "Rede cabeada (RJ‑45)", "Conectividade", ("Ethernet RJ‑45",), score_rj45,
              lambda P: "Integrado = 10 · ausência confirmada = 0."),
    Criterion("teclado_layout", "Layout do teclado", "Teclado e reuniões", ("Teclado ABNT2",), score_layout,
              lambda P: f"Layout preferido ({P.get('layout_pref') or 'a definir'}) = 10 · outro conhecido = 0. Idioma do sistema não é teclado físico.",
              needs=_needs("layout_pref", label="defina o layout preferido")),
    Criterion("teclado_numerico", "Teclado numérico", "Teclado e reuniões", ("Teclado numérico",), score_numpad,
              lambda P: ("Presença = 10 · ausência = 0" if P.get("numerico_pref", "desejado") != "indesejado"
                         else "Preferência inversa: ausência = 10 · presença = 0") + ". Sem informação = N/D."),
    Criterion("teclado_luz", "Teclado retroiluminado", "Teclado e reuniões", ("Teclado retroiluminado",), score_backlight,
              lambda P: ("Presença = 10 · ausência = 0" if P.get("luz_pref", "desejado") != "indesejado"
                         else "Preferência inversa: ausência = 10 · presença = 0") + ". Sem informação = N/D."),
    Criterion("webcam", "Webcam (resolução)", "Teclado e reuniões", ("Webcam",), score_webcam,
              _t("webcam", suffix=". Mede só a resolução de vídeo, não a qualidade em pouca luz."),
              ("720p", "1080p", {"Webcam": "720p"}, {"Webcam": "1080p"})),
    Criterion("peso", "Peso físico", "Mobilidade e conforto", ("Peso (kg)",), score_weight,
              lambda P: _c("peso", 1)(P) + ". Gramas convertidos para kg.",
              ("1,8 kg", "1,4 kg", {"Peso (kg)": 1.8}, {"Peso (kg)": 1.4})),
    Criterion("bateria", "Bateria / autonomia", "Mobilidade e conforto", ("Bateria (Wh)", "Autonomia medida (h)"), score_battery,
              lambda P: ("Modo Autonomia medida (protocolo comum): " + _c("bateria_h", 1)(P)) if P.get("bateria_modo") == "autonomia"
              else ("Modo Capacidade: " + _c("bateria_wh")(P) + ". Wh, autonomia declarada e ensaios não se misturam."),
              ("41 Wh", "54 Wh", {"Bateria (Wh)": 41}, {"Bateria (Wh)": 54})),
    Criterion("ruido", "Ruído", "Mobilidade e conforto", ("Ruído (dB(A))", "Ruído — protocolo"), score_noise,
              lambda P: "dB(A) medidos com distância, ruído de fundo, perfil de energia e tarefa iguais. " + _c("ruido")(P) + "."),
    Criterion("material", "Material preferido", "Mobilidade e conforto", ("Material / construção",), score_material,
              lambda P: "Tabela do usuário: " + (describe_table(P["material_pref"]) if P.get("material_pref") else "a definir")
              + ". Não infere durabilidade pelo material.",
              needs=_needs("material_pref", label="defina a nota de metal, misto e plástico")),
    Criterion("so", "Sistema operacional", "Compra e suporte", ("Sistema operacional", "Licença do sistema"), score_os,
              lambda P: f"Preferido ({P.get('so_pref') or 'a definir'}) com licença adequada = 10 · alternativa aceita = 5 · "
              "indesejado = 0. Vale o estado em que o notebook é vendido.",
              needs=_needs("so_pref", label="defina o sistema preferido")),
    Criterion("garantia", "Prazo de garantia", "Compra e suporte", ("Garantia informada",), score_warranty,
              lambda P: _c("garantia")(P) + ". Prazo não informado não vale zero.",
              ("12 meses", "24 meses", {"Garantia informada": "12 meses"}, {"Garantia informada": "24 meses"})),
    Criterion("suporte", "Modalidade de suporte", "Compra e suporte", ("Suporte (modalidade)",), score_support,
              _t("suporte", suffix=". Sem comprovação = N/D. Reputação da marca não conta.")),
]
CRITERIA_BY_KEY = {c.key: c for c in CRITERIA}
CRITERION_KEYS = [c.key for c in CRITERIA]
GROUP_ORDER = ["Preço", "Desempenho", "Memória", "Armazenamento", "Tela", "Conectividade", "Teclado e reuniões",
               "Mobilidade e conforto", "Compra e suporte"]
GROUP_ITEMS: dict[str, list[str]] = {g: [c.key for c in CRITERIA if c.group == g] for g in GROUP_ORDER}

# ---------------------------------------------------------------------------
# Perfis prontos (preferências iniciais, editáveis). Os pesos são propostas de utilidade, não resultados empíricos.
# ---------------------------------------------------------------------------
OFFICE = "Escritório com dois monitores"
PRESET_ORDER = ["Equilibrado", OFFICE, "Custo-benefício", "Mobilidade", "Trabalho / produtividade", "Desempenho",
                "Tela e multimídia", "Expansão / longevidade"]
_GROUPS_TABLE = {
    "Equilibrado": [20, 20, 13, 8, 14, 8, 5, 8, 4],
    OFFICE: [25, 20, 15, 7, 8, 10, 7, 4, 4],
    "Custo-benefício": [35, 18, 13, 8, 9, 6, 4, 4, 3],
    "Mobilidade": [15, 14, 10, 6, 12, 9, 5, 25, 4],
    "Trabalho / produtividade": [20, 22, 16, 8, 10, 8, 7, 5, 4],
    "Desempenho": [12, 38, 18, 10, 9, 5, 2, 3, 3],
    "Tela e multimídia": [15, 20, 10, 8, 28, 6, 4, 6, 3],
    "Expansão / longevidade": [18, 17, 23, 15, 8, 7, 3, 4, 5],
}
_BASE_LOCAL = {
    "Preço": [10], "Desempenho": [8, 4, 0, 0], "Memória": [8, 3, 0, 1], "Armazenamento": [8, 2],
    "Tela": [0, 5, 2, 3, 5, 3, 2], "Conectividade": [0, 5, 4, 1], "Teclado e reuniões": [0, 1, 2, 5],
    "Mobilidade e conforto": [5, 5, 0, 0], "Compra e suporte": [0, 8, 2],
}
_LOCAL_EXCEPTIONS = {
    OFFICE: {"Desempenho": [10, 0, 0, 0], "Memória": [8, 2, 0, 0], "Armazenamento": [8, 2], "Tela": [0, 4, 2, 3, 4, 1, 0],
             "Conectividade": [5, 2, 2, 1], "Teclado e reuniões": [0, 3, 1, 6], "Mobilidade e conforto": [6, 4, 0, 0],
             "Compra e suporte": [0, 7, 3]},
    "Desempenho": {"Desempenho": [5, 5, 0, 0], "Memória": [7, 3, 0, 2]},
    "Expansão / longevidade": {"Memória": [4, 6, 0, 0], "Armazenamento": [4, 6]},
    "Tela e multimídia": {"Tela": [0, 5, 1, 4, 4, 5, 3]},
    "Mobilidade": {"Mobilidade e conforto": [5, 5, 0, 0]},
}
BASE_PARAMS = {
    "cpu_single": 0.40, "ram_meta": 16, "ram_futura": None, "ssd_meta": 512, "proporcao_pref": "escritorio",
    "hz_curva": "geral", "espaco_cor": "sRGB", "bateria_modo": "capacidade", "numerico_pref": "desejado",
    "luz_pref": "desejado", "monitores_meta": None, "monitores_interna": False,
}
_PARAM_EXCEPTIONS = {
    OFFICE: {"cpu_single": 0.65, "monitores_meta": 2},
    "Trabalho / produtividade": {"cpu_single": 0.65},
    "Desempenho": {"cpu_single": 0.30, "ram_meta": 32, "hz_curva": "desempenho"},
    "Tela e multimídia": {"proporcao_pref": "multimidia"},
}

# Sugestões do perfil Escritório para Requisitos mínimos: exibidas, nunca ativadas sem confirmação.
OFFICE_SUGGESTIONS = {"min_monitors": 2, "min_ram": 16, "min_ssd": 512, "os": "Windows"}
OFFICE_TO_CONFIRM = ["configuração dos monitores (resolução e Hz de cada um)", "tela interna ligada ou desligada",
                     "acessórios aceitáveis (adaptador, dock)", "layout do teclado", "condição novo ou usado"]


def preset(name: str) -> dict:
    groups = dict(zip(GROUP_ORDER, _GROUPS_TABLE[name]))
    local_lists = {**_BASE_LOCAL, **_LOCAL_EXCEPTIONS.get(name, {})}
    local = {k: float(v) for g in GROUP_ORDER for k, v in zip(GROUP_ITEMS[g], local_lists[g])}
    params = {**BASE_PARAMS, **_PARAM_EXCEPTIONS.get(name, {})}
    return {"nome": name, "base": name, "grupos": {g: float(v) for g, v in groups.items()}, "locais": local, "params": params}


PRESETS = {name: preset(name) for name in PRESET_ORDER}
DEFAULT_PROFILE = "Equilibrado"

LOCAL_LABELS = {0: "ignorar", 1: "pouca importância", 3: "desejável", 5: "importante", 8: "muito importante", 10: "prioridade máxima"}


def local_label(v: float) -> str:
    v = int(round(v))
    best = max(k for k in LOCAL_LABELS if k <= v)
    return f"{v} · {LOCAL_LABELS[best]}" if best == v else f"{v}"


RETIRED_PARAMS = {"so_modo"}  # parâmetro que não existe mais: descartado ao ler perfis salvos


def clean_profile(raw: dict | None, fallback: str = DEFAULT_PROFILE) -> dict:
    base = PRESETS.get((raw or {}).get("base"), PRESETS[fallback])
    out = {"nome": str((raw or {}).get("nome") or base["nome"]), "base": base["base"],
           "grupos": dict(base["grupos"]), "locais": dict(base["locais"]), "params": dict(base["params"])}
    for g, v in ((raw or {}).get("grupos") or {}).items():
        if g in out["grupos"]:
            try:
                out["grupos"][g] = float(min(100.0, max(0.0, float(v))))
            except (TypeError, ValueError):
                pass
    for k, v in ((raw or {}).get("locais") or {}).items():
        if k in out["locais"]:
            try:
                out["locais"][k] = float(min(10.0, max(0.0, float(v))))
            except (TypeError, ValueError):
                pass
    out["params"].update({k: v for k, v in ((raw or {}).get("params") or {}).items() if k not in RETIRED_PARAMS})
    return out


def same_weights(a: dict, b: dict) -> bool:
    return (all(abs(a["grupos"][g] - b["grupos"][g]) < 1e-9 for g in GROUP_ORDER)
            and all(abs(a["locais"][k] - b["locais"][k]) < 1e-9 for k in CRITERION_KEYS)
            and {k: v for k, v in a["params"].items()} == {k: v for k, v in b["params"].items()})


# ---------------------------------------------------------------------------
# Requisitos mínimos (eliminatórios; só na barra lateral)
# ---------------------------------------------------------------------------
DEFAULT_REQUIREMENTS = {
    "max_price": 0.0, "min_ram": 0, "min_ram_ceiling": 0, "min_ssd": 0, "max_weight": 0.0,
    "min_screen": 0.0, "max_screen": 0.0, "usb_c_charge": "", "rj45": False,
    "condition": "", "os": "", "os_factory": True, "ddr_types": [], "min_monitors": 0,
    "monitor_mode": "Dock nativo", "monitor_internal_on": False, "monitor_resolution": "", "monitor_hz": 0, "abnt2": False, "numpad": False, "min_warranty": 0,
}
OK, PENDING, FAIL = "Atende", "A confirmar", "Não atende"
STATE_ORDER = {OK: 0, PENDING: 1, FAIL: 2}


def clean_requirements(raw: dict | None) -> dict:
    req = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_REQUIREMENTS.items()}
    for key, default in DEFAULT_REQUIREMENTS.items():
        if key not in (raw or {}):
            continue
        value = raw[key]
        try:
            if key == "usb_c_charge" and isinstance(value, bool):  # valor booleano: True = carga via USB‑C confirmada
                req[key] = "qualquer" if value else ""
            elif isinstance(default, bool):
                req[key] = bool(value)
            elif isinstance(default, list):
                req[key] = [str(x) for x in (value or []) if str(x) in DDR_TYPES]
            elif isinstance(default, str):
                req[key] = str(value or "")
            else:
                req[key] = type(default)(value or 0)
        except (TypeError, ValueError):
            pass
    return req


def check_requirements(row: dict, req: dict) -> tuple[list[str], list[str]]:
    """(falhas comprovadas, pendências de comprovação). Nota manual nunca comprova requisito."""
    req = clean_requirements(req)
    fails, pend = [], []

    def need(limit, value, ok_fn, label, fmt=lambda v: fmt_num(v)):
        if not limit:
            return
        if value is None:
            pend.append(f"{label}: não informado")
        elif not ok_fn(value, limit):
            fails.append(f"{label} {fmt(value)}")

    if req["max_price"]:
        price = listed_price(row)
        if price is None:
            pend.append("preço não informado")
        elif price > req["max_price"]:
            fails.append(f"preço {fmt_brl(price)} acima do máximo")
    need(req["min_ram"], num(row, "RAM instalada (GB)"), lambda v, l: v >= l, "RAM", lambda v: f"{fmt_num(v)} GB")
    ceiling = num(row, "RAM máxima oficial (GB)")
    installed = num(row, "RAM instalada (GB)")
    if req["min_ram_ceiling"]:
        if installed and installed >= req["min_ram_ceiling"]:
            pass
        else:
            need(req["min_ram_ceiling"], ceiling, lambda v, l: v >= l, "teto de RAM", lambda v: f"{fmt_num(v)} GB")
    need(req["min_ssd"], ssd_gb(row), lambda v, l: v >= l, "SSD", lambda v: f"{fmt_num(v)} GB")
    weights = weight_kg(row)
    if req["max_weight"]:
        if not weights:
            pend.append("peso: não informado")
        elif min(weights) > req["max_weight"]:
            fails.append(f"peso {fmt_num(min(weights), 2)} kg")
        elif max(weights) > req["max_weight"]:
            pend.append("peso varia por configuração")
    screen = num(row, "Tela (pol.)")
    need(req["min_screen"], screen, lambda v, l: v >= l, "tela", lambda v: f"{fmt_num(v, 1)} pol.")
    need(req["max_screen"], screen, lambda v, l: v <= l, "tela", lambda v: f"{fmt_num(v, 1)} pol.")
    if req["usb_c_charge"]:
        charge = usb_c_charge(row)
        if charge is None:
            pend.append("recarga pelo USB‑C não confirmada")
        elif charge == "ausente" or (req["usb_c_charge"] == "adequada" and charge == "limitada"):
            fails.append("sem recarga adequada pelo USB‑C" if req["usb_c_charge"] == "adequada" else "sem recarga pelo USB‑C")
    if req["rj45"]:
        flag = yes_no(row.get("Ethernet RJ‑45"))
        (pend if flag is None else fails if not flag else []).append("RJ‑45 não confirmado" if flag is None else "sem RJ‑45")
    if req["condition"] == "novo":
        cond = norm(row.get("Condição"))
        if is_unknown(cond):
            pend.append("condição (novo/usado) não informada")
        elif not cond.startswith("novo"):
            fails.append(f"condição: {row.get('Condição')}")
    if req["os"]:
        fam, lic = os_family(row.get("Sistema operacional")), os_license(row)
        if fam is None:
            pend.append("sistema operacional não confirmado")
        elif fam != req["os"]:
            fails.append(f"sistema {fam}")
        elif req["os_factory"] and lic != "fábrica":
            (pend if lic is None else fails).append("licença de fábrica não confirmada" if lic is None else "licença não é de fábrica")
    if req["ddr_types"]:
        t = ddr_type(row)
        if t is None:
            pend.append("padrão DDR não informado")
        elif t not in req["ddr_types"]:
            fails.append(f"memória {t}")
    if req["min_monitors"]:
        count = num(row, "Monitores externos (quantidade)")
        method = monitor_method(row)
        internal = yes_no(row.get("Monitores externos — tela interna ativa"))
        allowed = MONITOR_METHODS[:MONITOR_METHODS.index(req["monitor_mode"]) + 1] if req["monitor_mode"] in MONITOR_METHODS else MONITOR_METHODS
        combo, why = monitors_combination(row, req)
        if monitors_duplicated(row):
            fails.append("monitores só com imagem duplicada")
        elif count is None:
            pend.append("saída de vídeo não comprova monitores independentes" if video_output_hint(row)
                        else "monitores externos não confirmados")
        elif count < req["min_monitors"]:
            fails.append(f"{fmt_num(count)} tela(s) externa(s)")
        elif method is None:
            pend.append("modo de conexão dos monitores não confirmado")
        elif method not in allowed:
            fails.append(f"monitores só via {method.lower()}")
        elif req["monitor_internal_on"] and internal is not True:
            (pend if internal is None else fails).append("tela interna ativa não confirmada" if internal is None else "exige desligar a tela interna")
        elif combo is False:
            fails.append(why)
        elif combo is None:
            pend.append(why)
    if req["abnt2"]:
        flag = yes_no(row.get("Teclado ABNT2"))
        if flag is None or family_hint(row.get("Teclado ABNT2")):
            pend.append("teclado ABNT2 não confirmado")
        elif not flag:
            fails.append("teclado não é ABNT2")
    if req["numpad"]:
        flag = yes_no(row.get("Teclado numérico"))
        (pend if flag is None else fails if not flag else []).append("teclado numérico não confirmado" if flag is None else "sem teclado numérico")
    if req["min_warranty"]:
        months, uncertain = warranty_months(row)
        if months is None or uncertain:
            pend.append("prazo de garantia não confirmado")
        elif months < req["min_warranty"]:
            fails.append(f"garantia de {fmt_num(months)} meses")
    return fails, pend


def eligibility(row: dict, req: dict) -> tuple[str, list[str], list[str]]:
    fails, pend = check_requirements(row, req)
    return (FAIL if fails else PENDING if pend else OK), fails, pend


def requirement_labels(req: dict) -> list[str]:
    req = clean_requirements(req)
    out = []
    n = lambda v, d=0: fmt_num(float(v), d)  # noqa: E731
    if req["max_price"]:
        out.append(f"preço até {fmt_brl(req['max_price'])}")
    if req["min_ram"]:
        out.append(f"RAM de {n(req['min_ram'])} GB ou mais")
    if req["min_ram_ceiling"]:
        out.append(f"teto de RAM de {n(req['min_ram_ceiling'])} GB ou mais")
    if req["min_ssd"]:
        out.append(f"SSD de {n(req['min_ssd'])} GB ou mais")
    if req["max_weight"]:
        out.append(f"peso até {n(req['max_weight'], 2)} kg")
    if req["min_screen"] or req["max_screen"]:
        lo, hi = req["min_screen"], req["max_screen"]
        out.append(f"tela de {n(lo, 1)} a {n(hi, 1)} pol." if lo and hi else f"tela de {n(lo, 1)} pol. ou mais" if lo else f"tela até {n(hi, 1)} pol.")
    if req["usb_c_charge"]:
        out.append("recarga adequada pelo USB‑C" if req["usb_c_charge"] == "adequada" else "aceita carga pelo USB‑C")
    if req["rj45"]:
        out.append("rede cabeada (RJ‑45)")
    if req["condition"] == "novo":
        out.append("somente novo")
    if req["os"]:
        out.append(f"{req['os']}" + (" com licença de fábrica" if req["os_factory"] else ""))
    if req["ddr_types"]:
        out.append("memória " + ", ".join(req["ddr_types"]))
    if req["min_monitors"]:
        out.append(f"{req['min_monitors']} monitor(es) externo(s) até {req['monitor_mode'].lower()}"
                   + (" com a tela interna ligada" if req["monitor_internal_on"] else "")
                   + (f", {req['monitor_resolution']}" if req["monitor_resolution"] else "")
                   + (f" a {fmt_num(req['monitor_hz'])} Hz" if req["monitor_hz"] else ""))
    if req["abnt2"]:
        out.append("teclado ABNT2")
    if req["numpad"]:
        out.append("teclado numérico")
    if req["min_warranty"]:
        out.append(f"garantia de {req['min_warranty']} meses ou mais")
    return out


# ---------------------------------------------------------------------------
# Suspensões por redundância com requisitos (decididas pelas regras, nunca pela amostra)
# ---------------------------------------------------------------------------
REQUIRED = "Já exigido em Requisitos mínimos"


def suspensions(P: dict, req: dict) -> dict[str, str]:
    req = clean_requirements(req)
    out = {}
    if req["rj45"]:
        out["rj45"] = REQUIRED
    if req["min_ram"] and req["min_ram"] >= ram_future(P):
        out["ram_futura"] = REQUIRED + " (a RAM mínima exigida já garante a meta futura)"
    if req["abnt2"] and norm(P.get("layout_pref")) == "abnt2":
        out["teclado_layout"] = REQUIRED
    if req["numpad"] and P.get("numerico_pref", "desejado") == "desejado":
        out["teclado_numerico"] = REQUIRED
    if req["ddr_types"] and P.get("ddr_pref"):
        prefs = {float(P["ddr_pref"].get(t, 5)) for t in req["ddr_types"]}
        if len(prefs) == 1:
            out["ram_ddr"] = REQUIRED + " (todos os padrões aceitos têm a mesma preferência)"
    if req["os"] and req["os_factory"] and P.get("so_pref") == req["os"]:
        out["so"] = REQUIRED
    if P.get("tela_a") and (req["min_screen"] or req["max_screen"]):
        lo, hi = req["min_screen"] or 0.0, req["max_screen"] or 99.0
        if P["tela_a"] <= lo and P["tela_b"] >= hi:
            out["tela_tamanho"] = REQUIRED + " (a faixa ideal contém todo o intervalo permitido)"
    if req["min_monitors"] and req["monitor_mode"] == "Direta" and (P.get("monitores_meta") or 0) <= req["min_monitors"]:
        out["monitores"] = REQUIRED + " (só conexão direta é aceita)"
    return out


def conflicts(P: dict, req: dict) -> list[str]:
    req = clean_requirements(req)
    out = []
    if P.get("tela_a") and (req["min_screen"] or req["max_screen"]):
        lo, hi = req["min_screen"] or 0.0, req["max_screen"] or 99.0
        if P["tela_b"] < lo or P["tela_a"] > hi:
            out.append("A faixa ideal de tela não tem interseção com o intervalo permitido em Requisitos mínimos.")
    return out


# ---------------------------------------------------------------------------
# Avaliação
# ---------------------------------------------------------------------------
@dataclass
class Evaluation:
    profile: dict
    names: list[str]
    ids: dict[str, str]
    W: pd.Series                 # participação final de cada critério (soma 1 nos ativos)
    configured: pd.Series        # peso local configurado
    effective_groups: dict       # grupo → participação efetiva (0–1)
    lo: pd.DataFrame
    mid: pd.DataFrame
    hi: pd.DataFrame
    auto_mid: pd.DataFrame       # nota automática (antes de ajustes manuais)
    notes: pd.DataFrame
    status: pd.DataFrame         # origem predominante
    confirmed: pd.DataFrame      # fração confirmada de cada nota
    manual: pd.DataFrame
    review: pd.DataFrame
    points: pd.DataFrame         # 10·W·mid
    total: pd.Series
    total_lo: pd.Series
    total_hi: pd.Series
    technical: pd.Series         # NaN quando indisponível
    coverage: pd.Series          # cobertura confirmada (0–100)
    shares: pd.DataFrame         # participação por origem (0–100): confirmado, referência, estimado, manual, lacuna
    state: pd.Series
    fails: dict
    pend: dict
    price: pd.Series             # preço anunciado (NaN quando ausente ou inválido)
    has_final: pd.Series         # tem nota final (com preço pesando, exige preço e referência)
    price_ref: Optional[float]   # referência de preços M usada
    suspended: dict
    pending_params: dict
    warnings: list
    table: pd.DataFrame = field(default_factory=pd.DataFrame)
    recommendation: Optional[str] = None
    recommendation_note: str = ""
    technical_leader: Optional[str] = None
    uncertain_lead: bool = False

    @property
    def active(self) -> list[str]:
        return [k for k in CRITERION_KEYS if self.W.get(k, 0) > 0]

    def group_points(self) -> pd.DataFrame:
        groups = {k: CRITERIA_BY_KEY[k].group for k in self.points.columns}
        return self.points.T.groupby(groups, sort=False).sum().T

    def swing(self, name: str) -> pd.Series:
        """Amplitude de contribuição 10·W·(máx − mín): o que mais pode mudar a disputa ao ser confirmado."""
        return (10 * self.W * (self.hi.loc[name] - self.lo.loc[name])).sort_values(ascending=False)


def item_id(row: dict) -> str:
    rid = str(row.get(ID_COL) or "").strip()
    return rid or "nb-" + hashlib.sha1(str(row.get(MODEL_COL, "")).encode("utf-8")).hexdigest()[:10]


def tgp_scope_issue(rows: list[dict], P: dict) -> Optional[str]:
    model = norm(P.get("tgp_modelo"))
    if not model:
        return None
    out = [str(r.get(MODEL_COL)) for r in rows if (dedicated_gpu(r) or "") and model not in (dedicated_gpu(r) or "")]
    return (f"{len(out)} notebook(s) têm GPU dedicada diferente de {P['tgp_modelo']}: a preferência de TGP ficou informativa "
            "(peso efetivo 0). Mantenha o cenário anterior tirando essas opções da análise, ou aceite a comparação ampla.") if out else None


def weights(profile: dict, req: dict, refs: dict, rows: list[dict] | None = None):
    """(W, suspensões, parâmetros pendentes, participação efetiva por grupo, avisos). Normalização única para todo o conjunto."""
    P = profile["params"]
    susp = suspensions(P, req)
    pending = {}
    for c in CRITERIA:
        if profile["locais"].get(c.key, 0) > 0:
            missing = c.needs(P)
            if missing:
                pending[c.key] = missing
    warnings = []
    if rows is not None and profile["locais"].get("gpu_tgp", 0) > 0 and "gpu_tgp" not in pending:
        issue = tgp_scope_issue(rows, P)
        if issue:
            pending["gpu_tgp"] = "cenário de TGP incompatível com as opções em análise"
            warnings.append(issue)
    eff = {k: (0.0 if (k in susp or k in pending) else float(profile["locais"].get(k, 0))) for k in CRITERION_KEYS}
    groups_active = {}
    for g in GROUP_ORDER:
        G = float(profile["grupos"].get(g, 0))
        configured = sum(profile["locais"].get(k, 0) for k in GROUP_ITEMS[g])
        local = sum(eff[k] for k in GROUP_ITEMS[g])
        if G > 0 and configured == 0:
            warnings.append(f"O grupo {g} tem importância {fmt_num(G)}, mas todos os itens estão com peso 0: ficou fora da conta.")
        elif G > 0 and local == 0:
            warnings.append(f"O grupo {g} ficou sem itens efetivos (suspensos ou com configuração pendente): ficou fora da conta.")
        if G > 0 and local > 0:
            groups_active[g] = G
    total_G = sum(groups_active.values())
    W = pd.Series(0.0, index=CRITERION_KEYS)
    for g, G in groups_active.items():
        local = sum(eff[k] for k in GROUP_ITEMS[g])
        for k in GROUP_ITEMS[g]:
            W[k] = (G / total_G) * (eff[k] / local)
    share = {g: (groups_active.get(g, 0.0) / total_G if total_G else 0.0) for g in GROUP_ORDER}
    warnings += conflicts(P, req)
    return W, susp, pending, share, warnings


def score_item(row: dict, c: Criterion, P: dict, req: dict, refs: dict) -> Nota:
    R = {**clean_requirements(req), "_refs": refs}
    missing = c.needs(P)
    if missing:
        return Nota(0.0, 5.0, 10.0, ((UNKNOWN, 1.0),), f"a configurar: {missing}")
    try:
        return c.scorer(row, P, R)
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:  # parâmetro inválido: revisão, não nota inventada
        return unknown(f"não avaliado: {exc}", revisar=True)


def active_overrides(overrides: list[dict] | None, profile_name: str) -> dict[tuple[str, str], float]:
    out = {}
    for o in overrides or []:
        if str(o.get("versao")) != MODEL_VERSION or o.get("perfil") != profile_name or o.get("criterio") == "preco":
            continue
        key = (str(o.get("id")), str(o.get("criterio")))
        try:
            out[key] = _clip(float(o["nota"]))
        except (KeyError, TypeError, ValueError):
            pass
    return out


def evaluate(rows: list[dict], profile: dict, req: dict | None = None, refs: dict | None = None,
             overrides: list[dict] | None = None) -> Evaluation:
    req, refs = clean_requirements(req), dict(refs or {})
    profile = clean_profile(profile) if "params" not in (profile or {}) else profile
    P = profile["params"]
    names = [str(r.get(MODEL_COL)) for r in rows]
    ids = {n: item_id(r) for n, r in zip(names, rows)}
    W, susp, pending, share, warnings = weights(profile, req, refs, rows)
    frames = {k: pd.DataFrame(index=names, columns=CRITERION_KEYS, dtype=float) for k in ("lo", "mid", "hi", "conf")}
    notes = pd.DataFrame("", index=names, columns=CRITERION_KEYS)
    status = pd.DataFrame(UNKNOWN, index=names, columns=CRITERION_KEYS)
    review = pd.DataFrame(False, index=names, columns=CRITERION_KEYS)
    origin_shares = {n: {s: 0.0 for s in (CONFIRMED, REFERENCE, ESTIMATED, UNKNOWN)} for n in names}
    for name, row in zip(names, rows):
        for c in CRITERIA:
            n = score_item(row, c, P, req, refs)
            if n.status == NOT_APPLICABLE:
                n = Nota(n.lo, n.mid, n.hi, ((NOT_APPLICABLE, 1.0),), n.nota)
            frames["lo"].loc[name, c.key], frames["mid"].loc[name, c.key], frames["hi"].loc[name, c.key] = n.lo, n.mid, n.hi
            frames["conf"].loc[name, c.key] = n.frac(CONFIRMED)
            notes.loc[name, c.key] = n.nota
            status.loc[name, c.key] = n.status
            review.loc[name, c.key] = n.revisar
            for s in origin_shares[name]:
                origin_shares[name][s] += W[c.key] * n.frac(s)
    auto_mid = frames["mid"].copy()
    lo, mid, hi = frames["lo"].copy(), frames["mid"].copy(), frames["hi"].copy()
    manual = pd.DataFrame(False, index=names, columns=CRITERION_KEYS)
    for (iid, key), value in active_overrides(overrides, profile["nome"]).items():
        for name in names:
            if ids[name] == iid and key in CRITERION_KEYS:
                lo.loc[name, key] = mid.loc[name, key] = hi.loc[name, key] = value
                manual.loc[name, key] = True
    points = mid.mul(W, axis=1) * 10
    total = points.sum(axis=1)
    total_lo = lo.mul(W, axis=1).sum(axis=1) * 10
    total_hi = hi.mul(W, axis=1).sum(axis=1) * 10
    wp = float(W.get("preco", 0.0))
    price = pd.Series({n: listed_price(r) for n, r in zip(names, rows)}, dtype=float)
    M = reference_of(refs)
    has_final = pd.Series(True, index=names, dtype=bool)
    if wp > 0:  # sem preço (ou sem referência) não há nota final nem posição de compra; a nota técnica segue disponível
        has_final = price.notna() & (M is not None)
        for series in (total, total_lo, total_hi):
            series[~has_final] = float("nan")
        points.loc[~has_final, "preco"] = float("nan")
    active = W[W > 0]
    if active.drop("preco", errors="ignore").sum() <= 0:
        technical = pd.Series(float("nan"), index=names)
    else:
        technical = points.drop(columns="preco").sum(axis=1) / (1 - wp)
    coverage = frames["conf"].mul(W, axis=1).sum(axis=1) * 100
    shares = pd.DataFrame({
        "confirmado": [origin_shares[n][CONFIRMED] * 100 for n in names],
        "referência": [origin_shares[n][REFERENCE] * 100 for n in names],
        "estimado": [origin_shares[n][ESTIMATED] * 100 for n in names],
        "lacuna": [origin_shares[n][UNKNOWN] * 100 for n in names],
        "manual": [float((manual.loc[n] * W).sum() * 100) for n in names],
    }, index=names)
    by_name = dict(zip(names, rows))
    elig = {n: eligibility(by_name[n], req) for n in names}
    ev = Evaluation(profile, names, ids, W, pd.Series(profile["locais"]), share, lo, mid, hi, auto_mid, notes, status,
                    frames["conf"], manual, review, points, total, total_lo, total_hi, technical, coverage, shares,
                    pd.Series({n: elig[n][0] for n in names}, dtype=object), {n: elig[n][1] for n in names},
                    {n: elig[n][2] for n in names}, price, has_final, M, susp, pending, warnings)
    _rank(ev)
    return ev


def _rank(ev: Evaluation) -> None:
    """Ordem de compra: estado, nota final, cobertura, menor preço (só se o preço pesa) e ID estável.
    Itens sem nota final ficam visíveis, depois dos demais, sem posição."""
    names = ev.names
    has_score = bool(ev.active)
    price_weighted = ev.W.get("preco", 0) > 0
    data = []
    for n in names:
        final = has_score and bool(ev.has_final[n])
        data.append({
            "Notebook": n, "ID": ev.ids[n], "Estado": ev.state[n], "Nota": float(ev.total[n]) if final else float("nan"),
            "Mín": float(ev.total_lo[n]) if final else float("nan"), "Máx": float(ev.total_hi[n]) if final else float("nan"),
            "Nota técnica": float(ev.technical[n]), "Preço": ev.price[n],
            "Cobertura": float(ev.coverage[n]), "Falhas": "; ".join(ev.fails[n]), "Pendências": "; ".join(ev.pend[n]),
        })
    t = pd.DataFrame(data, columns=["Notebook", "ID", "Estado", "Nota", "Mín", "Máx", "Nota técnica", "Preço", "Cobertura",
                                    "Falhas", "Pendências"])
    if t.empty:
        t["Empate"] = pd.Series(dtype=bool)
        t.insert(0, "Posição", pd.Series(dtype="Int64"))
        ev.table = t
        return
    t["_final"] = t["Nota"].notna()
    t["_ord"] = t["Estado"].map(STATE_ORDER)
    t["_score"] = (-t["Nota"]).where(t["_final"], -t["Nota técnica"].fillna(0.0))
    t["_price"] = t["Preço"].fillna(float("inf")) if price_weighted else 0.0
    # Empate real: mesmo estado e mesma nota final sem arredondamento (antes do desempate).
    t["Empate"] = False
    for _, grp in t[t["_final"]].groupby("_ord"):
        for idx, r in grp.iterrows():
            if ((grp["Nota"] - r["Nota"]).abs() < 1e-9).sum() > 1:
                t.loc[idx, "Empate"] = True
    t = t.sort_values(["_final", "_ord", "_score", "Cobertura", "_price", "ID"],
                      ascending=[False, True, True, False, True, True]).reset_index(drop=True)
    counter = iter(range(1, len(t) + 1))
    t.insert(0, "Posição", pd.array([next(counter) if f else pd.NA for f in t["_final"]], dtype="Int64"))
    ev.table = t.drop(columns=["_final", "_ord", "_score", "_price"])
    if not has_score:
        ev.recommendation_note = "Nenhum critério ativo: dê peso a pelo menos um item para ordenar por nota."
        return
    apt = ev.table[ev.table["Estado"] == OK]
    tech = apt.dropna(subset=["Nota técnica"])
    ev.technical_leader = tech.sort_values(["Nota técnica", "ID"], ascending=[False, True]).iloc[0]["Notebook"] if not tech.empty else None
    pool = apt[apt["Nota"].notna()]
    if not pool.empty:
        others = pool.iloc[1:]
        ev.uncertain_lead = bool(len(others) and pool.iloc[0]["Mín"] <= others["Máx"].max())
    if price_weighted and ev.price_ref is None:
        ev.recommendation_note = ("Nenhum notebook da base tem preço válido, então não há referência de preços: a ordem de "
                                  "compra fica indisponível. A comparação técnica continua disponível.")
    elif apt.empty:
        ev.recommendation_note = "Nenhuma opção atende a todos os requisitos: não há recomendação de compra."
    elif pool.empty:
        ev.recommendation_note = "Nenhuma opção apta tem preço informado: não há recomendação de compra."
    else:
        ev.recommendation = pool.iloc[0]["Notebook"]
        if len(pool) < len(apt):
            ev.recommendation_note = "Opções aptas sem preço informado ficam fora da recomendação até o preço ser cadastrado."


# ---------------------------------------------------------------------------
# Apoio à interface
# ---------------------------------------------------------------------------
def criterion_gain(c: Criterion, profile: dict, W: pd.Series, refs: dict | None = None) -> Optional[tuple[str, str, float, float, float]]:
    """Ganho entre duas situações concretas: (A, B, nota A, nota B, pontos de diferença no total)."""
    if not c.example:
        return None
    la, lb, a, b = c.example
    P = profile["params"]
    na, nb = score_item(a, c, P, {}, refs or {}), score_item(b, c, P, {}, refs or {})
    return la, lb, na.mid, nb.mid, 10 * float(W.get(c.key, 0.0)) * (nb.mid - na.mid)


def unknown_across_base(rows: list[dict], profile: dict, req: dict | None = None, refs: dict | None = None) -> list[str]:
    """Critérios com peso cujo dado é desconhecido em TODA a base (nunca só na seleção filtrada)."""
    if not rows:
        return []
    profile = clean_profile(profile) if "params" not in (profile or {}) else profile
    P = profile["params"]
    out = []
    for c in CRITERIA:
        if c.key == "preco" or profile["locais"].get(c.key, 0) <= 0 or profile["grupos"].get(c.group, 0) <= 0 or c.needs(P):
            continue
        if all(score_item(r, c, P, req or {}, refs or {}).frac(UNKNOWN) >= 1.0 for r in rows):
            out.append(c.key)
    return out


def strengths_weaknesses(ev: Evaluation, name: str, limit: int = 3) -> tuple[list[str], list[str]]:
    """Explicação relativa (só para leitura): critérios em que o item se afasta da média dos demais, ponderados por W."""
    if len(ev.names) < 2:
        return [], []
    diffs = []
    for key in ev.active:
        if ev.status.loc[name, key] == UNKNOWN and not ev.manual.loc[name, key]:
            continue
        others = [n for n in ev.names if n != name]
        delta = ev.mid.loc[name, key] - ev.mid.loc[others, key].mean()
        if abs(delta) >= 1.0:
            diffs.append((delta * ev.W[key], key))
    diffs.sort(reverse=True)
    good = [CRITERIA_BY_KEY[k].label for d, k in diffs if d > 0][:limit]
    bad = [CRITERIA_BY_KEY[k].label for d, k in sorted(diffs) if d < 0][:limit]
    return good, bad


def spec_text(row: dict, key: str) -> str:
    parts = []
    for col in CRITERIA_BY_KEY[key].sources:
        v = row.get(col, "N/D")
        if not is_unknown(v):
            parts.append(f"{col}: {fmt_brl(money(row, col)) if col in MONEYISH and money(row, col) is not None else v}")
    return " · ".join(parts) or "N/D"
