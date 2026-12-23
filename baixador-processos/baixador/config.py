"""Configurações locais (config.json ao lado do app)."""
import json
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARQ = RAIZ / "config.json"
PADRAO = {
    "pasta_autos": str(RAIZ / "dados" / "autos"),
    "banco": str(RAIZ / "dados" / "lotes.db"),
    "central_autos_dir": "",          # vazio = procura ../../central-de-autos
    "baixar_principal": True,         # cumprimento de sentença: baixa também o processo principal (trânsito, sentença, CPF)
    "ocr": True,                      # lê páginas digitalizadas se o Tesseract estiver instalado
    "calcular_atualizacao": True,     # calcula a condenação atualizada (Tabela Prática do TJSP quando a decisão não indica índice)
}


def carregar() -> dict:
    cfg = dict(PADRAO)
    if ARQ.exists():
        cfg.update(json.loads(ARQ.read_text(encoding="utf-8")))
    return cfg


def salvar(cfg: dict) -> None:
    ARQ.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
