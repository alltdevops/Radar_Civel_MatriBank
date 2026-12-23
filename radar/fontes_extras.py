"""Fontes complementares: CNPJ (BrasilAPI) e DataJud (CNJ)."""
from __future__ import annotations

import logging
import re
import time

import requests

from .texto import normalizar, so_digitos

log = logging.getLogger(__name__)


# ---------------- CNPJ -> nomes ----------------
def nomes_por_cnpj(cnpj: str, timeout: int = 20) -> dict:
    """Consulta razão social e nome fantasia na BrasilAPI (dados da Receita)."""
    d = so_digitos(cnpj)
    if len(d) != 14:
        raise ValueError("CNPJ deve ter 14 dígitos")
    fontes = [
        f"https://brasilapi.com.br/api/cnpj/v1/{d}",
        f"https://publica.cnpj.ws/cnpj/{d}",
    ]
    ultimo_erro = None
    for url in fontes:
        try:
            r = requests.get(url, timeout=timeout, headers={"User-Agent": "RadarCessao/1.0"})
            if r.status_code == 200:
                js = r.json()
                razao = js.get("razao_social") or ""
                fantasia = js.get("nome_fantasia") or (js.get("estabelecimento") or {}).get("nome_fantasia") or ""
                return {"cnpj": d, "razao_social": razao, "nome_fantasia": fantasia}
            ultimo_erro = f"HTTP {r.status_code} em {url}"
        except requests.RequestException as e:
            ultimo_erro = str(e)
    raise RuntimeError(f"Não foi possível consultar o CNPJ: {ultimo_erro}")


def variantes_de_busca(razao_social: str, nome_fantasia: str = "", extras: list[str] | None = None) -> list[str]:
    """Nomes a pesquisar no DJEN: razão social, versão sem sufixo e nome fantasia."""
    nomes: list[str] = []
    for n in [razao_social, nome_fantasia, *(extras or [])]:
        n = (n or "").strip()
        if not n:
            continue
        nomes.append(n)
        sem = re.sub(r"(?i)[\s,.-]*(s\.?/?a\.?|ltda\.?|eireli|me|epp)\s*$", "", n).strip()
        if sem and sem != n and len(sem) >= 6:
            nomes.append(sem)
    vistos, saida = set(), []
    for n in nomes:
        k = normalizar(n)
        if k not in vistos:
            vistos.add(k)
            saida.append(n)
    return saida


# ---------------- DataJud ----------------
URL_DATAJUD = "https://api-publica.datajud.cnj.jus.br/api_publica_{alias}/_search"
RX_MOV = re.compile(r"(altera|retifica|substitu|sucess|exclus|inclus).{0,40}(parte|polo|autua|credor)|habilita[cç][aã]o")


# Disjuntor: depois de várias falhas seguidas, o DataJud é pulado por um tempo, para uma
# instabilidade do CNJ não transformar uma busca de minutos em uma de horas.
_FALHAS_SEGUIDAS = 0
_PAUSADO_ATE = 0.0
LIMITE_FALHAS = 4
PAUSA_DISJUNTOR = 30 * 60


def movimentos_datajud(numero: str, tribunal: str, chave_api: str, timeout: int = 40, tentativas: int = 2) -> dict:
    """Busca o processo no DataJud e devolve movimentos ligados a alteração de partes.

    Testes reais (05/12/2026): respostas de 30 a 60 s, e erros 429 (fila cheia) e 504
    em horários de carga. Por isso há novas tentativas e, se tudo falhar, o retorno
    traz {"erro": ...} — o processo segue sem o sinal do DataJud.
    """
    global _FALHAS_SEGUIDAS, _PAUSADO_ATE
    if not chave_api:
        return {}
    if time.time() < _PAUSADO_ATE:
        return {"erro": "DataJud pausado após falhas seguidas"}
    alias = re.sub(r"[^a-z0-9]", "", tribunal.lower())
    corpo = {"query": {"term": {"numeroProcesso": so_digitos(numero)}}, "size": 5,
             "_source": ["numeroProcesso", "grau", "classe", "assuntos", "orgaoJulgador", "dataAjuizamento",
                         "movimentos.codigo", "movimentos.nome", "movimentos.dataHora", "movimentos.complementosTabelados"]}
    espera, hits, erro = 5, None, ""
    for n in range(1, tentativas + 1):
        try:
            r = requests.post(URL_DATAJUD.format(alias=alias), json=corpo, timeout=timeout,
                              headers={"Authorization": f"APIKey {chave_api}", "Content-Type": "application/json"})
            if r.status_code == 200:
                hits = r.json().get("hits", {}).get("hits", [])
                break
            erro = f"HTTP {r.status_code}"
            if r.status_code not in (429, 500, 502, 503, 504):
                break
        except requests.RequestException as e:
            erro = type(e).__name__
        log.warning("DataJud %s para %s (tentativa %s)", erro, numero, n)
        time.sleep(espera)
        espera *= 2
    if hits is None:
        _FALHAS_SEGUIDAS += 1
        if _FALHAS_SEGUIDAS >= LIMITE_FALHAS:
            _PAUSADO_ATE = time.time() + PAUSA_DISJUNTOR
            _FALHAS_SEGUIDAS = 0
            log.warning("DataJud falhou %s vezes seguidas; pausado por %s min", LIMITE_FALHAS, PAUSA_DISJUNTOR // 60)
        return {"erro": f"DataJud indisponível ({erro})"}
    _FALHAS_SEGUIDAS = 0
    achados, assuntos, classe, graus = [], set(), "", []
    for h in hits:
        src = h.get("_source", {})
        classe = classe or (src.get("classe") or {}).get("nome", "")
        graus.append(src.get("grau", ""))
        for a in src.get("assuntos") or []:
            if isinstance(a, dict) and a.get("nome"):
                assuntos.add(a["nome"])
        for m in src.get("movimentos") or []:
            nome = m.get("nome", "")
            compl = " ".join(str(c.get("nome", "")) + " " + str(c.get("descricao", ""))
                             for c in m.get("complementosTabelados") or [])
            if RX_MOV.search(normalizar(nome + " " + compl)):
                achados.append(f"{str(m.get('dataHora',''))[:10]} {nome} {compl}".strip())
    return {"classe": classe, "graus": graus, "assuntos": sorted(assuntos), "movimentos_partes": achados}
