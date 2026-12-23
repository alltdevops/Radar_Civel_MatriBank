"""Configurações locais (arquivo config.json ao lado do app)."""
import json
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARQ = RAIZ / "config.json"
PADRAO = {
    # Chave PÚBLICA divulgada pelo CNJ em https://datajud-wiki.cnj.jus.br/api-publica/acesso
    # (a chave anterior foi trocada pelo CNJ; atualizada em 21/12/2026). O CNJ pode trocá-la: se o DataJud responder 401/403, atualize.
    "chave_datajud": "TXpyMllLSUJIOW84aDU4bldtY2M6ZnQxaTN0WkxRcENaanQzWU9aRGw2dw==",
    "djen_url": "https://comunicaapi.pje.jus.br/api/v1/comunicacao",
    # DataJud desligado por padrão: em produção (05/12/2026) respondeu 429/504 na maioria das
    # consultas e cada falha custava minutos. Ligue em Configurações se quiser tentar.
    "usar_datajud": False,
    "itens_por_pagina": 100,
    "pausa_segundos": 0.4,
    "dias_por_janela": 7,
    "banco": str(RAIZ / "dados" / "radar.db"),
    "banco_advogados": str(RAIZ / "dados" / "advogados.db"),
    "banco_levantamento": str(RAIZ / "dados" / "levantamento.db"),
    "regras": str(RAIZ / "regras.yaml"),
}


def carregar() -> dict:
    cfg = dict(PADRAO)
    if ARQ.exists():
        cfg.update(json.loads(ARQ.read_text(encoding="utf-8")))
    return cfg


def salvar(cfg: dict) -> None:
    ARQ.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def chave_datajud_ativa(cfg: dict) -> str:
    """Chave do DataJud só se o uso estiver ligado; senão "" (o DataJud é pulado)."""
    return cfg.get("chave_datajud", "") if cfg.get("usar_datajud") else ""
