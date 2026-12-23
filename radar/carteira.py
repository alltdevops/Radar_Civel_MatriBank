"""Rés pré-cadastradas (alvos.yaml)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .texto import so_digitos

ARQ_PADRAO = Path(__file__).resolve().parent.parent / "alvos.yaml"


@dataclass
class Alvo:
    id: str
    nome: str
    setor: str
    cnpjs: list[str]
    nomes_djen: list[str]
    nomes_extra_polo: list[str] = field(default_factory=list)

    @property
    def nomes_polo(self) -> list[str]:
        """Nomes que identificam a ré ao checar o polo passivo."""
        return list(dict.fromkeys(self.nomes_djen + self.nomes_extra_polo))


def carregar(caminho: str | Path = ARQ_PADRAO) -> list[Alvo]:
    with open(caminho, encoding="utf-8") as f:
        dados = yaml.safe_load(f) or {}
    return [Alvo(**a) for a in dados.get("alvos", [])]


def localizar(texto: str, alvos: list[Alvo]) -> Alvo | None:
    """Acha um alvo pré-cadastrado pelo id, nome ou CNPJ."""
    t = texto.strip().lower()
    d = so_digitos(texto)
    for a in alvos:
        if t in (a.id.lower(), a.nome.lower()):
            return a
        if len(d) == 14 and any(so_digitos(c) == d for c in a.cnpjs):
            return a
    return None
