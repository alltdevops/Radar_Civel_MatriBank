"""Cliente da API pública de comunicações do DJEN (comunicaapi.pje.jus.br).

A API não tem documentação oficial detalhada; os nomes de campos são lidos de
forma tolerante (vários nomes possíveis para o mesmo dado). Use o comando
`python cli.py diagnostico "NOME"` para ver a resposta crua e conferir.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Iterator

import requests

from .texto import so_digitos

log = logging.getLogger(__name__)

URL_PADRAO = "https://comunicaapi.pje.jus.br/api/v1/comunicacao"
# Teto observado em 05/12/2026: o campo "count" não passa de 10.000 por consulta.
LIMITE_API = 10000


def _pega(d: dict, *chaves, padrao=None):
    for c in chaves:
        if c in d and d[c] not in (None, ""):
            return d[c]
    return padrao


@dataclass
class Comunicacao:
    id: str
    numero_processo: str
    tribunal: str
    data: str
    tipo_comunicacao: str
    tipo_documento: str
    orgao: str
    classe: str
    texto: str
    link: str
    destinatarios: list[dict]  # [{"nome":..., "polo": "A"|"P"|""}]
    advogados: list[str]
    bruto: dict

    @classmethod
    def de_json(cls, it: dict) -> "Comunicacao":
        dest = []
        for d in it.get("destinatarios") or []:
            polo = str(_pega(d, "polo", "tipoPolo", padrao="")).upper()[:1]
            dest.append({"nome": _pega(d, "nome", "nomeParte", padrao=""), "polo": polo})
        advs = []
        for a in it.get("destinatarioadvogados") or it.get("advogados") or []:
            adv = a.get("advogado", a) if isinstance(a, dict) else {}
            nome = adv.get("nome", "")
            oab = f"{adv.get('numero_oab', '')}/{adv.get('uf_oab', '')}".strip("/")
            advs.append(f"{nome} (OAB {oab})" if oab else nome)
        return cls(
            id=str(_pega(it, "id", "hash", padrao="")),
            numero_processo=so_digitos(_pega(it, "numero_processo", "numeroProcesso", "numeroprocessocommascara", padrao="")),
            tribunal=str(_pega(it, "siglaTribunal", "sigla_tribunal", padrao="")).upper(),
            data=str(_pega(it, "data_disponibilizacao", "dataDisponibilizacao", "datadisponibilizacao", padrao=""))[:10],
            tipo_comunicacao=_pega(it, "tipoComunicacao", "tipo_comunicacao", padrao=""),
            tipo_documento=_pega(it, "tipoDocumento", "tipo_documento", padrao=""),
            orgao=_pega(it, "nomeOrgao", "nome_orgao", padrao=""),
            classe=_pega(it, "nomeClasse", "nome_classe", padrao=""),
            texto=_pega(it, "texto", padrao=""),
            link=_pega(it, "link", padrao=""),
            destinatarios=dest,
            advogados=advs,
            bruto=it,
        )


class ClienteDJEN:
    def __init__(
        self,
        url: str = URL_PADRAO,
        itens_por_pagina: int = 100,
        pausa: float = 0.6,
        tentativas: int = 3,
        timeout: int = 40,
        max_por_janela: int = 9000,
    ):
        self.url = url
        self.itens = itens_por_pagina
        self.pausa = pausa
        self.tentativas = tentativas
        self.timeout = timeout
        self.max_por_janela = max_por_janela
        self.s = requests.Session()
        self.s.headers.update({
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) RadarCessao/1.0",
        })

    def _get(self, params: dict) -> dict:
        espera = 2.0
        for n in range(1, self.tentativas + 1):
            try:
                r = self.s.get(self.url, params=params, timeout=self.timeout)
                if r.status_code == 200:
                    time.sleep(self.pausa)
                    return r.json()
                if r.status_code in (429, 500, 502, 503, 504):
                    log.warning("DJEN HTTP %s (tentativa %s); aguardando %.0fs", r.status_code, n, espera)
                else:
                    raise RuntimeError(f"DJEN respondeu HTTP {r.status_code}: {r.text[:300]}")
            except requests.RequestException as e:
                log.warning("Falha de rede no DJEN (tentativa %s): %s", n, e)
            time.sleep(espera)
            espera = min(espera * 2, 60)
        raise RuntimeError("DJEN indisponível após várias tentativas")

    def sonda(self, filtros: dict, pagina: int) -> bool:
        """A página existe? Além do fim dos resultados, páginas acima de 100 voltam HTTP 500
        ("O sistema está muito ocupado") em vez de lista vazia — aqui isso conta como 'não existe'."""
        params = {**filtros, "pagina": pagina, "itensPorPagina": self.itens}
        for n in range(3):
            try:
                r = self.s.get(self.url, params=params, timeout=self.timeout)
            except requests.RequestException:
                time.sleep(2 * (n + 1))
                continue
            time.sleep(self.pausa)
            if r.status_code == 200:
                return bool((r.json().get("items") or []))
            if r.status_code == 500 and pagina > 100:
                return False
            time.sleep(2 * (n + 1))
        return False

    def pagina(self, filtros: dict, pagina: int) -> tuple[int, list[dict]]:
        params = {**filtros, "pagina": pagina, "itensPorPagina": self.itens}
        js = self._get(params)
        itens = js.get("items") or js.get("itens") or []
        total = int(js.get("count") or js.get("total") or len(itens))
        return total, itens

    def buscar(
        self,
        filtros: dict,
        inicio: date | None = None,
        fim: date | None = None,
        dias_por_janela: int = 7,
        progresso: Callable[[str], None] | None = None,
    ) -> Iterator[Comunicacao]:
        """Percorre todas as páginas, quebrando o período em janelas de datas.

        Se uma janela trouxer mais resultados que `max_por_janela`, ela é
        dividida ao meio automaticamente.
        """
        if inicio is None or fim is None:
            yield from self._percorrer(filtros, progresso)
            return
        janelas = []
        d = inicio
        while d <= fim:
            f = min(fim, d + timedelta(days=dias_por_janela - 1))
            janelas.append((d, f))
            d = f + timedelta(days=1)
        while janelas:
            a, b = janelas.pop(0)
            fj = {**filtros, "dataDisponibilizacaoInicio": a.isoformat(), "dataDisponibilizacaoFim": b.isoformat()}
            total, itens = self.pagina(fj, 1)
            if total > self.max_por_janela and a < b:
                meio = a + (b - a) // 2
                janelas[0:0] = [(a, meio), (meio + timedelta(days=1), b)]
                continue
            if total >= LIMITE_API:
                log.warning("Dia %s atingiu o teto de %s resultados da API; parte pode ter ficado de fora. "
                            "Filtre por tribunal ou use a busca direcionada.", a, LIMITE_API)
                if progresso:
                    progresso(f"Atenção: {a:%d/%m/%Y} bateu o teto de {LIMITE_API} resultados da API")
            if progresso:
                progresso(f"{a:%d/%m/%Y}–{b:%d/%m/%Y}: {total} comunicações")
            if total and not itens:
                log.warning("Janela %s–%s: count=%s mas sem itens; tente itensPorPagina menor", a, b, total)
            yield from (Comunicacao.de_json(i) for i in itens)
            yield from self._percorrer(fj, None, inicio_pagina=2, total=total)

    def _percorrer(self, filtros, progresso, inicio_pagina=1, total=None) -> Iterator[Comunicacao]:
        pag = inicio_pagina
        while True:
            if total is not None and (pag - 1) * self.itens >= total:
                return
            t, itens = self.pagina(filtros, pag)
            total = t if total is None else total
            if progresso and pag == 1:
                progresso(f"{total} comunicações")
            if not itens:
                return
            for i in itens:
                yield Comunicacao.de_json(i)
            if len(itens) < self.itens:
                return
            pag += 1

    def por_processo(self, numero: str) -> list[Comunicacao]:
        return list(self._percorrer({"numeroProcesso": so_digitos(numero)}, None))
