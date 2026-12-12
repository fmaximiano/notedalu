"""Persistência do estado em disco (JSON) e formato de backup."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from . import estado

SCHEMA_VERSION = estado.STATE_VERSION
STATE_KEYS = ("inventory", "excluidos", "perfil", "perfis", "requirements", "referencias", "ajustes",
              "historico_ajustes")


def data_file() -> Optional[Path]:
    """Arquivo de estado; None quando a persistência está desligada (NOTEDALU_PERSIST=0)."""
    if os.environ.get("NOTEDALU_PERSIST", "1").strip().lower() in {"0", "false", "no", "nao", "não", "off"}:
        return None
    return Path(os.environ.get("NOTEDALU_DATA_DIR", ".data")) / "estado.json"


def ephemeral_warning() -> Optional[str]:
    """Alerta quando o diretório de dados provavelmente some a cada deploy."""
    path = data_file()
    if path is None:
        return "A persistência em disco está desligada (NOTEDALU_PERSIST=0): tudo vale só nesta sessão."
    on_railway = any(os.environ.get(k) for k in ("RAILWAY_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME", "RAILWAY_PROJECT_ID"))
    volume = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
    if volume and str(path.resolve()).startswith(str(Path(volume).resolve())):
        return None
    if on_railway:
        return (f"Os dados ficam em {path.parent}, fora de um volume do Railway: um novo deploy apaga cadastros e "
                "configurações. Monte um volume nesse caminho ou baixe o backup antes de publicar.")
    if str(path.resolve()).startswith(("/tmp", "/var/tmp")):
        return f"Os dados ficam em {path.parent}, um diretório temporário. Mantenha um backup."
    return None


def mtime() -> float:
    path = data_file()
    try:
        return path.stat().st_mtime if path else 0.0
    except OSError:
        return 0.0


def load() -> tuple[Optional[dict], float, Optional[str]]:
    """(estado, mtime, erro). Em erro, o estado é None e o arquivo NÃO deve ser sobrescrito."""
    path = data_file()
    if not path or not path.exists():
        return None, 0.0, None
    try:
        with path.open(encoding="utf-8") as fh:
            raw = json.load(fh)
        state = estado.read_state(raw)
        return state, path.stat().st_mtime, None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, 0.0, f"Não foi possível ler {path}: {exc}. Nada foi sobrescrito."


def is_current() -> bool:
    """O arquivo salvo já está no formato atual e com referência de preços válida? (Senão, regrava na próxima vez.)"""
    path = data_file()
    if not path or not path.exists():
        return True
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True  # ilegível: nunca é regravado automaticamente
    if not isinstance(raw, dict) or int(raw.get("versao", 0) or 0) < SCHEMA_VERSION:
        return False
    state = estado.read_state(raw)
    return (raw.get("referencias") or {}) == state["referencias"]


def _backup_before_upgrade(path: Path) -> Optional[Path]:
    """Guarda cópia intacta de um arquivo gravado em formato antigo antes de regravá-lo (uma cópia por conteúdo)."""
    try:
        raw = path.read_bytes()
        version = json.loads(raw.decode("utf-8")).get("versao", 0) if raw.strip().startswith(b"{") else 0
    except (OSError, ValueError, AttributeError):
        return None
    if int(version or 0) >= SCHEMA_VERSION:
        return None
    digest = hashlib.sha1(raw).hexdigest()[:10]
    target = path.with_name(f"estado.v{version or 1}-backup-{digest}.json")
    if not target.exists():
        shutil.copy2(path, target)
    return target


def save(state: dict) -> float:
    """Grava de forma atômica. Retorna o novo mtime (0 se a persistência estiver desligada)."""
    path = data_file()
    if not path:
        return 0.0
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        _backup_before_upgrade(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".estado-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(to_backup(state), fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return path.stat().st_mtime


def to_backup(state: dict) -> dict:
    from . import model
    return {"app": "notedalu", "versao": SCHEMA_VERSION, "modelo": model.MODEL_VERSION, "curvas": model.CURVES_VERSION,
            **{k: state[k] for k in STATE_KEYS if k in state}}


def parse_backup(obj) -> dict:
    """Aceita qualquer backup do Note da Lu (inclusive formatos antigos) e devolve o estado atual.
    Usa a referência de preços do backup; se faltar ou for inválida, calcula pela base restaurada."""
    return estado.read_state(obj)
