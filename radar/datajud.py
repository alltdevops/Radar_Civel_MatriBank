"""DataJud (CNJ) como fonte complementar ao DJEN: classe, assuntos, movimentos e marcos de fase.

O que o DataJud traz (e o DJEN não): classe processual oficial, assuntos (ex.: "Indenização por Dano Moral"),
órgão julgador e a lista de movimentos com data (sentença, trânsito em julgado, baixa...). O que NÃO traz: nome das
partes, advogados, CPF e valores — esses vêm do DJEN e dos autos.

Instabilidade conhecida do CNJ (dez/2026): 504 (o balanceador desiste de esperar o banco) e 429 (fila cheia).
Por isso: consulta leve (term + _source), até 4 tentativas com espera crescente (5 s, 20 s, 60 s), pausa só do
tribunal que está falhando (um tribunal ruim não trava os outros) e cache em disco (não repete o que já respondeu).
"""
from __future__ import annotations

import json
import logging
import random
import re
import sqlite3
import threading
import time
from pathlib import Path

import requests

from .texto import normalizar, so_digitos

log = logging.getLogger(__name__)

URL = "https://api-publica.datajud.cnj.jus.br/api_publica_{alias}/_search"
ESPERAS = (5, 20, 60)               # entre as tentativas
STATUS_REPETIR = (429, 500, 502, 503, 504)

# J.TR do número CNJ -> alias da API
_ESTADUAIS = ["tjac", "tjal", "tjap", "tjam", "tjba", "tjce", "tjdft", "tjes", "tjgo", "tjma", "tjmt", "tjms", "tjmg",
              "tjpa", "tjpb", "tjpr", "tjpe", "tjpi", "tjrj", "tjrn", "tjrs", "tjro", "tjrr", "tjsc", "tjse", "tjsp", "tjto"]


def alias_do_numero(numero: str) -> str:
    """Alias do DataJud a partir do número CNJ (J = ramo, TR = tribunal). '' se não for possível."""
    d = so_digitos(numero)
    if len(d) != 20:
        return ""
    ramo, tr = d[13], int(d[14:16])
    if ramo == "8" and 1 <= tr <= 27:
        return _ESTADUAIS[tr - 1]
    if ramo == "5" and 1 <= tr <= 24:
        return f"trt{tr}"
    if ramo == "4" and 1 <= tr <= 6:
        return f"trf{tr}"
    return ""


_CAMPOS = ["numeroProcesso", "grau", "classe", "assuntos", "orgaoJulgador", "dataAjuizamento", "nivelSigilo",
           "formato", "sistema", "tribunal", "dataHoraUltimaAtualizacao",
           "movimentos.codigo", "movimentos.nome", "movimentos.dataHora", "movimentos.complementosTabelados"]

# ---------------------------------------------------------------- limitador por tribunal (disjuntor)
_trava = threading.Lock()
_falhas: dict[str, int] = {}
_pausado_ate: dict[str, float] = {}
_ultima: dict[str, float] = {}
LIMITE_FALHAS = 3          # falhas seguidas (já com as novas tentativas) que pausam aquele tribunal
PAUSA_TRIBUNAL = 10 * 60   # segundos
INTERVALO = 1.2            # segundos entre chamadas ao mesmo tribunal


def _esperar_vez(alias: str) -> None:
    with _trava:
        agora = time.time()
        pronto = max(_ultima.get(alias, 0) + INTERVALO, agora)
        _ultima[alias] = pronto
    if pronto > agora:
        time.sleep(pronto - agora)


def tribunal_pausado(alias: str) -> float:
    """Segundos restantes de pausa do tribunal (0 = livre)."""
    return max(0.0, _pausado_ate.get(alias, 0) - time.time())


def _registrar(alias: str, ok: bool) -> None:
    with _trava:
        if ok:
            _falhas[alias] = 0
            return
        _falhas[alias] = _falhas.get(alias, 0) + 1
        if _falhas[alias] >= LIMITE_FALHAS:
            _pausado_ate[alias] = time.time() + PAUSA_TRIBUNAL
            _falhas[alias] = 0
            log.warning("DataJud: %s falhou %s vezes seguidas; pausado por %s min", alias, LIMITE_FALHAS, PAUSA_TRIBUNAL // 60)


class CacheDataJud:
    """Guarda as respostas para não repetir consultas (válidas por 'dias' dias)."""

    def __init__(self, caminho: str | Path, dias: int = 7):
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        self.caminho, self.dias = str(caminho), dias
        self._l = threading.local()
        self.con.execute("CREATE TABLE IF NOT EXISTS datajud_cache (numero TEXT PRIMARY KEY, ts REAL, resposta TEXT)")
        self.con.commit()

    @property
    def con(self):
        c = getattr(self._l, "c", None)
        if c is None:
            c = sqlite3.connect(self.caminho, timeout=30)
            c.execute("PRAGMA busy_timeout=30000")
            self._l.c = c
        return c

    def ler(self, numero: str):
        r = self.con.execute("SELECT ts, resposta FROM datajud_cache WHERE numero=?", (numero,)).fetchone()
        if r and time.time() - r[0] < self.dias * 86400:
            return json.loads(r[1])
        return None

    def gravar(self, numero: str, resposta: dict) -> None:
        self.con.execute("INSERT OR REPLACE INTO datajud_cache VALUES (?,?,?)", (numero, time.time(), json.dumps(resposta, ensure_ascii=False)))
        self.con.commit()


def _post(alias: str, corpo: dict, chave: str, timeout: int):
    """POST com novas tentativas. Devolve (resposta_json | None, mensagem_de_erro)."""
    erro = ""
    for n in range(len(ESPERAS) + 1):
        _esperar_vez(alias)
        try:
            r = requests.post(URL.format(alias=alias), json=corpo, timeout=(15, timeout),
                              headers={"Authorization": f"APIKey {chave}", "Content-Type": "application/json"})
            if r.status_code == 200:
                return r.json(), ""
            erro = f"HTTP {r.status_code}"
            if r.status_code in (401, 403):
                return None, f"{erro} (chave recusada: confira a chave pública na página 'API Pública' do CNJ)"
            if r.status_code not in STATUS_REPETIR:
                return None, erro
        except requests.RequestException as e:
            erro = type(e).__name__
        if n < len(ESPERAS):
            espera = ESPERAS[n] * (1.5 if erro == "HTTP 429" else 1) * random.uniform(0.9, 1.2)
            log.info("DataJud %s em %s; nova tentativa em %.0fs", erro, alias, espera)
            time.sleep(espera)
    return None, erro


RX_TRANSITO_MOV = re.compile(r"transit\w*\s+em\s+julgado")
RX_BAIXA_MOV = re.compile(r"baixa definitiva|arquivamento definitivo|arquivado definitivamente")
RX_CUMPR_CLASSE = re.compile(r"cumprimento (?:provisorio )?de sentenca|execucao de titulo judicial|liquidacao")
RX_INDENIZ = re.compile(r"indeniz|dano (?:moral|material|estetico)|danos (?:morais|materiais)|responsabilidade civil|"
                        r"responsabilidade do fornecedor|inscricao indevida|negativacao|cadastro de inadimplente")


def resumir(hits: list[dict]) -> dict:
    """Junta os graus do processo e extrai classe, assuntos e marcos de fase (todos com a data do movimento)."""
    if not hits:
        return {"encontrado": False}
    hits = sorted(hits, key=lambda h: {"G1": 0, "JE": 0, "G2": 1, "TR": 1, "SUP": 2}.get(h.get("grau", ""), 3))
    base = hits[0]
    assuntos, movs, classes = [], [], []
    for h in hits:
        for a in h.get("assuntos") or []:
            for nome in ([a.get("nome", "")] if isinstance(a, dict) else []):
                if nome and nome not in assuntos:
                    assuntos.append(nome)
        classes.append(((h.get("classe") or {}).get("nome", ""), h.get("grau", ""), h.get("dataHoraUltimaAtualizacao", "")))
        for m in h.get("movimentos") or []:
            compl = "; ".join(f"{c.get('nome', '')}: {c.get('descricao', '')}".strip(": ") for c in (m.get("complementosTabelados") or []))
            movs.append({"data": (m.get("dataHora") or "")[:10], "codigo": m.get("codigo"), "nome": m.get("nome", ""),
                         "complemento": compl, "grau": h.get("grau", "")})
    movs.sort(key=lambda m: m["data"])
    transito = [m for m in movs if RX_TRANSITO_MOV.search(normalizar(m["nome"]))]
    baixa = [m for m in movs if RX_BAIXA_MOV.search(normalizar(m["nome"]))]
    classe_atual = (classes[-1][0] if classes else "") or (base.get("classe") or {}).get("nome", "")
    todas_classes = list(dict.fromkeys(c[0] for c in classes if c[0]))
    cumpr = [c for c in todas_classes if RX_CUMPR_CLASSE.search(normalizar(c))]
    prov = any("provisorio" in normalizar(c) for c in cumpr)
    definitivo = any("provisorio" not in normalizar(c) for c in cumpr)
    return {
        "encontrado": True, "classe": (base.get("classe") or {}).get("nome", ""), "classes": todas_classes,
        "grau": "/".join(sorted({h.get("grau", "") for h in hits})), "assuntos": assuntos,
        "orgao": (base.get("orgaoJulgador") or {}).get("nome", ""), "data_ajuizamento": (base.get("dataAjuizamento") or "")[:10],
        "sigilo": int(base.get("nivelSigilo") or 0), "sistema": (base.get("sistema") or {}).get("nome", ""),
        "atualizado_em": (base.get("dataHoraUltimaAtualizacao") or "")[:19],
        "indenizatoria": bool(RX_INDENIZ.search(normalizar(" ".join(assuntos) + " " + " ".join(todas_classes)))),
        "transito": {"data": transito[-1]["data"], "movimento": transito[-1]["nome"], "grau": transito[-1]["grau"]} if transito else None,
        "baixa": {"data": baixa[-1]["data"], "movimento": baixa[-1]["nome"]} if baixa else None,
        "cumprimento": ({"classe": cumpr[-1], "provisorio": prov and not definitivo, "ambiguo": prov and definitivo} if cumpr else None),
        "movimentos": movs,
    }


def consultar(numero: str, chave: str, cache: CacheDataJud | None = None, timeout: int = 180) -> dict:
    """Consulta um processo. Sempre devolve um dict: {'encontrado': bool, ...} ou {'erro': '...'}."""
    d = so_digitos(numero)
    alias = alias_do_numero(d)
    if not chave:
        return {"erro": "sem chave do DataJud"}
    if not alias:
        return {"erro": "tribunal sem índice no DataJud (número fora do padrão ou justiça sem API)"}
    if cache:
        c = cache.ler(d)
        if c is not None:
            return c
    resta = tribunal_pausado(alias)
    if resta:
        return {"erro": f"{alias} em pausa por instabilidade (volta em {resta / 60:.0f} min)", "pausado": True}
    corpo = {"query": {"term": {"numeroProcesso": d}}, "size": 10, "_source": _CAMPOS}
    js, erro = _post(alias, corpo, chave, timeout)
    if js is None:
        _registrar(alias, False)
        return {"erro": f"DataJud indisponível ({erro})"}
    _registrar(alias, True)
    res = resumir([h.get("_source", {}) for h in js.get("hits", {}).get("hits", [])])
    if cache:
        cache.gravar(d, res)
    return res
