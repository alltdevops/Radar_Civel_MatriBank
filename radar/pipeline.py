"""Fluxo da busca: coletar no DJEN → analisar → aprofundar candidatos → analisar de novo."""
from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from datetime import date
from typing import Callable

from .db import Banco
from .djen import ClienteDJEN
from .fontes_extras import movimentos_datajud, nomes_por_cnpj, variantes_de_busca
from .regras import Regras
from .texto import formatar_cnj, normalizar_nome, so_digitos

log = logging.getLogger(__name__)
Progresso = Callable[[str], None]


def _nada(msg: str) -> None:
    log.info(msg)


def resolver_alvo(alvo: str, apelidos: list[str] | None = None) -> tuple[str, str, list[str], list[str], str]:
    """Recebe id/nome de ré pré-cadastrada, nome livre ou CNPJ.

    Devolve (rótulo, cnpj, nomes para pesquisar no DJEN, nomes que identificam a ré no polo, setor).
    """
    from .carteira import carregar, localizar
    apelidos = [a for a in (apelidos or []) if a.strip()]
    pre = localizar(alvo, carregar())
    if pre:
        return (pre.nome, ",".join(so_digitos(c) for c in pre.cnpjs), pre.nomes_djen + apelidos,
                pre.nomes_polo + apelidos, pre.setor)
    digitos = so_digitos(alvo)
    if len(digitos) == 14:
        info = nomes_por_cnpj(digitos)
        nomes = variantes_de_busca(info["razao_social"], info["nome_fantasia"], apelidos)
        return info["razao_social"] or digitos, digitos, nomes, nomes, ""
    nomes = variantes_de_busca(alvo, "", apelidos)
    return alvo.strip(), "", nomes, nomes, ""


def _contem_palavras(maior: str, menor: str) -> bool:
    return bool(menor) and re.search(rf"(?<![a-z0-9]){re.escape(menor)}(?![a-z0-9])", maior) is not None


def _eh_alvo(nome: str, alvos_norm: list[str]) -> bool:
    """Compara por palavras inteiras ("ITAU" não casa com "ITAUNA")."""
    n = normalizar_nome(nome)
    if not n:
        return False
    return any(_contem_palavras(n, a) or (len(n) >= 6 and _contem_palavras(a, n)) for a in alvos_norm)


# ------------------------------------------------------------------ coleta
def coletar(
    banco: Banco,
    cliente: ClienteDJEN,
    busca_id: int,
    nomes: list[str],
    inicio: date | None,
    fim: date | None,
    tribunais: list[str] | None,
    dias_por_janela: int = 7,
    progresso: Progresso = _nada,
    termos: list[str] | None = None,
    falhas: list[str] | None = None,
) -> int:
    """termos=None: varredura completa. Com termos: busca direcionada (filtro `texto` do DJEN).
    Consultas que falham são anotadas em `falhas` e a coleta continua."""
    total = 0
    falhas = falhas if falhas is not None else []
    for nome in nomes:
        for trib in (tribunais or [None]):
            for termo in (termos or [None]):
                filtros = {"nomeParte": nome}
                if trib:
                    filtros["siglaTribunal"] = trib
                if termo:
                    filtros["texto"] = termo
                progresso(f"Buscando “{nome}”" + (f" + “{termo}”" if termo else "") + (f" no {trib}" if trib else "") + "…")
                try:
                    for c in cliente.buscar(filtros, inicio, fim, dias_por_janela, progresso):
                        if not c.id or not c.numero_processo:
                            continue
                        banco.salvar_comunicacao(busca_id, c)
                        total += 1
                        if total % 200 == 0:
                            banco.commit()
                            progresso(f"{total} comunicações coletadas")
                except RuntimeError as e:
                    # Ex.: o DJEN devolve erro 500 para alguns termos (visto com "FIDC").
                    log.warning("Consulta %s falhou: %s", filtros, e)
                    progresso(f"⚠ Consulta ignorada ({termo or nome}): {e}")
                    falhas.append(f"{termo or nome}: {e}")
    banco.commit()
    return total


def aprofundar(banco: Banco, cliente: ClienteDJEN, busca_id: int, numeros: list[str], progresso: Progresso = _nada) -> int:
    """Traz TODAS as comunicações de cada processo (não só as endereçadas à ré)."""
    n = 0
    for i, num in enumerate(numeros, 1):
        try:
            for c in cliente.por_processo(num):
                if c.id:
                    banco.salvar_comunicacao(busca_id, c)
                    n += 1
        except RuntimeError as e:
            log.warning("Aprofundamento falhou em %s: %s", num, e)
        if i % 10 == 0:
            banco.commit()
            progresso(f"Aprofundando processos: {i}/{len(numeros)}")
    banco.commit()
    return n


# ------------------------------------------------------------------ análise
def analisar(
    banco: Banco,
    regras: Regras,
    busca_id: int,
    incluir_polo_desconhecido: bool = True,
    chave_datajud: str = "",
    progresso: Progresso = _nada,
) -> dict:
    b = banco.busca(busca_id)
    setor = b["setor"] if "setor" in b.keys() else ""
    alvos_norm = [normalizar_nome(n) for n in json.loads(b["nomes"] or "[]")]
    linhas = banco.comunicacoes_da_busca(busca_id)
    por_proc: dict[str, list] = defaultdict(list)
    for r in linhas:
        por_proc[r["numero_processo"]].append(r)

    # 1) partes de cada processo
    info: dict[str, dict] = {}
    for num, coms in por_proc.items():
        coms = sorted(coms, key=lambda r: r["data"] or "")
        alvo_polos, ativo, passivo, outras, primeira_vez = set(), [], [], [], {}
        for r in coms:
            for d in json.loads(r["destinatarios"] or "[]"):
                nome, polo = d.get("nome", ""), d.get("polo", "")
                if _eh_alvo(nome, alvos_norm):
                    alvo_polos.add(polo or "?")
                    if nome not in passivo and polo != "A":
                        passivo.append(nome)
                    continue
                if polo == "A":
                    if nome not in ativo:
                        ativo.append(nome)
                        primeira_vez[nome] = r["data"] or ""
                elif polo == "P":
                    if nome not in passivo:
                        passivo.append(nome)
                elif nome not in outras:  # terceiro interessado (T) ou polo não informado
                    outras.append(nome)
        if "P" in alvo_polos:
            situacao = "passivo"
        elif alvo_polos == {"A"}:
            situacao = "ativo"
        elif alvo_polos:
            situacao = "desconhecido"
        else:
            situacao = "não destinatária"  # veio só pelo aprofundamento ou por homônimo
        data_inicial = coms[0]["data"] or ""
        novos = [n for n, d in primeira_vez.items() if d > data_inicial and any(v == data_inicial for v in primeira_vez.values())]
        info[num] = {"coms": coms, "ativo": ativo, "passivo": passivo, "outras": outras,
                     "situacao": situacao, "novos": novos}

    # 2) PJs autoras recorrentes
    contagem = Counter()
    for v in info.values():
        for n in {x for x in v["ativo"] if regras.eh_pj(x) and not regras.ignorar_parte(x)}:
            contagem[n] += 1
    minimo = (regras.sinais.get("autor_pj_recorrente") or {}).get("minimo_processos", 3)
    recorrentes = {n for n, k in contagem.items() if k >= minimo}

    # 3) pontuação
    revisoes = banco.limpar_resultado(busca_id)
    resumo = Counter()
    for i, (num, v) in enumerate(info.items(), 1):
        if v["situacao"] == "ativo":
            resumo["ignorado: ré-alvo no polo ativo"] += 1
            continue
        if v["situacao"] == "não destinatária":
            # A ré não aparece em nenhuma publicação do processo (ex.: veio da busca por compradoras
            # e é processo contra outra empresa).
            resumo["ignorado: ré-alvo não é parte"] += 1
            continue
        if v["situacao"] == "desconhecido" and not incluir_polo_desconhecido:
            resumo["ignorado: polo da ré não identificado"] += 1
            continue
        res_txt = []
        for r in v["coms"]:
            rt = regras.avaliar_texto(r["texto"], r["tipo_documento"], setor)
            res_txt.append(rt)
            for a in rt.achados:
                banco.salvar_evidencia(busca_id, {
                    "numero_processo": num, "comunicacao_id": r["id"], "data": r["data"],
                    "tipo_documento": r["tipo_documento"], "grupo": a.grupo, "termo": a.termo,
                    "peso": a.peso, "trecho": a.trecho, "link": r["link"]})

        dj, mov = None, None
        candidato = any(rt.pontos > 0 for rt in res_txt) or any(
            regras.eh_pj(n) and not regras.ignorar_parte(n) for n in v["ativo"])
        if chave_datajud and candidato:
            dj = banco.datajud_get(num)
            if dj is None:
                dj = movimentos_datajud(num, v["coms"][0]["tribunal"], chave_datajud)
                if not dj.get("erro"):
                    banco.datajud_set(num, dj)
            if dj and dj.get("movimentos_partes"):
                mov = dj["movimentos_partes"][0]

        rp = regras.avaliar_processo(res_txt, v["ativo"], v["novos"], recorrentes, mov,
                                     [n for n in v["passivo"] if not _eh_alvo(n, alvos_norm)], v["outras"])
        ult = v["coms"][-1]
        rev = revisoes.get(num, ("", ""))
        banco.salvar_processo(busca_id, {
            "numero_processo": num, "tribunal": ult["tribunal"], "classe": ult["classe"], "orgao": ult["orgao"],
            "polo_ativo": "; ".join(v["ativo"]), "polo_passivo": "; ".join(v["passivo"]),
            "primeira_data": v["coms"][0]["data"], "ultima_data": ult["data"],
            "n_comunicacoes": len(v["coms"]), "pontos": rp.pontos, "classificacao": rp.classificacao,
            "categoria": rp.categoria, "termos": " | ".join(rp.termos), "motivo": " · ".join(rp.motivos)
            + ("" if v["situacao"] == "passivo" else f" · Polo da ré: {v['situacao']}"),
            "melhor_trecho": rp.melhor_trecho, "datajud": json.dumps(dj, ensure_ascii=False) if dj else "",
            "link": ult["link"], "revisao": rev[0], "motivo_revisao": rev[1]})
        resumo[rp.classificacao] += 1
        if i % 500 == 0:
            progresso(f"Analisados {i}/{len(info)} processos")
    banco.commit()
    return dict(resumo)


def candidatos(banco: Banco, busca_id: int) -> list[str]:
    q = ("SELECT numero_processo FROM processos WHERE busca_id=? AND "
         "(pontos > 0 OR motivo LIKE '%PJ no polo ativo%' OR motivo LIKE '%Compradora%' OR motivo LIKE '%FIDC%')")
    return [r[0] for r in banco.con.execute(q, (busca_id,))]


MODOS_PADRAO = ("direcionada", "compradoras")


def _coletar_modos(banco, regras, cliente, busca_id, nomes, inicio, fim, tribunais, dias_por_janela,
                   progresso, modos, falhas, pular_compradoras=False) -> int:
    n = 0
    if "direcionada" in modos:
        n += coletar(banco, cliente, busca_id, nomes, inicio, fim, tribunais, max(dias_por_janela, 92),
                     progresso, regras.termos_busca, falhas)
    if "completa" in modos:
        n += coletar(banco, cliente, busca_id, nomes, inicio, fim, tribunais, dias_por_janela, progresso,
                     None, falhas)
    if "compradoras" in modos and not pular_compradoras:
        progresso("Buscando compradoras de créditos judiciais como parte…")
        n += coletar(banco, cliente, busca_id, regras.compradoras_djen, inicio, fim, tribunais,
                     max(dias_por_janela, 30), progresso, None, falhas)
    return n


def _finalizar(banco, regras, cliente, busca_id, modo_aprofundar, incluir_polo_desconhecido,
               chave_datajud, progresso, falhas) -> dict:
    analisar(banco, regras, busca_id, incluir_polo_desconhecido, "", progresso)
    if modo_aprofundar != "nenhum":
        alvo_proc = candidatos(banco, busca_id) if modo_aprofundar == "candidatos" else \
            [r[0] for r in banco.con.execute("SELECT numero_processo FROM processos WHERE busca_id=?", (busca_id,))]
        progresso(f"Aprofundando {len(alvo_proc)} processos (todas as comunicações de cada um)…")
        aprofundar(banco, cliente, busca_id, alvo_proc, progresso)
    resumo = analisar(banco, regras, busca_id, incluir_polo_desconhecido, chave_datajud, progresso)
    if falhas:
        resumo["consultas com erro"] = falhas
    banco.finalizar_busca(busca_id, "concluída", json.dumps(resumo, ensure_ascii=False))
    return resumo


def executar_busca(
    banco: Banco,
    regras: Regras,
    cliente: ClienteDJEN,
    alvo: str,
    apelidos: list[str] | None = None,
    inicio: date | None = None,
    fim: date | None = None,
    tribunais: list[str] | None = None,
    modo_aprofundar: str = "candidatos",  # "candidatos" | "todos" | "nenhum"
    incluir_polo_desconhecido: bool = True,
    chave_datajud: str = "",
    dias_por_janela: int = 7,
    progresso: Progresso = _nada,
    modos: tuple[str, ...] | list[str] | str = MODOS_PADRAO,  # "direcionada", "compradoras", "completa"
) -> int:
    if isinstance(modos, str):
        modos = (modos,)
    rotulo, cnpj, nomes, nomes_polo, setor = resolver_alvo(alvo, apelidos)
    # A busca por nome no DJEN ignora acento e caixa; variações que só diferem nisso são redundantes.
    nomes = list(dict.fromkeys(nomes))
    progresso(f"Ré-alvo: {rotulo} · nomes pesquisados: {', '.join(nomes)} · modos: {', '.join(modos)}")
    busca_id = banco.nova_busca(rotulo, cnpj, nomes_polo, inicio, fim, tribunais, regras.versao, setor)
    try:
        falhas: list[str] = []
        n = _coletar_modos(banco, regras, cliente, busca_id, nomes, inicio, fim, tribunais, dias_por_janela,
                           progresso, modos, falhas)
        progresso(f"{n} comunicações coletadas. Analisando…")
        resumo = _finalizar(banco, regras, cliente, busca_id, modo_aprofundar, incluir_polo_desconhecido,
                            chave_datajud, progresso, falhas)
        progresso(f"Concluída: {resumo}")
    except Exception as e:
        banco.finalizar_busca(busca_id, "erro", str(e))
        raise
    return busca_id


def executar_carteira(
    banco: Banco,
    regras: Regras,
    cliente: ClienteDJEN,
    ids_alvos: list[str],
    inicio: date | None = None,
    fim: date | None = None,
    tribunais: list[str] | None = None,
    modo_aprofundar: str = "candidatos",
    chave_datajud: str = "",
    dias_por_janela: int = 7,
    progresso: Progresso = _nada,
    modos: tuple[str, ...] | list[str] = MODOS_PADRAO,
) -> list[int]:
    """Roda várias rés pré-cadastradas. A busca por compradoras é feita UMA vez e compartilhada."""
    ids_buscas: list[int] = []
    compartilhadas: list[str] | None = None
    falhas_comp: list[str] = []
    for k, alvo_id in enumerate(ids_alvos, 1):
        rotulo, cnpj, nomes, nomes_polo, setor = resolver_alvo(alvo_id)
        progresso(f"[{k}/{len(ids_alvos)}] {rotulo}")
        bid = banco.nova_busca(rotulo, cnpj, nomes_polo, inicio, fim, tribunais, regras.versao, setor)
        ids_buscas.append(bid)
        try:
            falhas: list[str] = []
            _coletar_modos(banco, regras, cliente, bid, list(dict.fromkeys(nomes)), inicio, fim, tribunais,
                           dias_por_janela, progresso, modos, falhas, pular_compradoras=True)
            if "compradoras" in modos:
                if compartilhadas is None:
                    progresso("Buscando compradoras de créditos judiciais (uma vez para toda a carteira)…")
                    tmp = banco.nova_busca("(compradoras)", "", [], inicio, fim, tribunais, regras.versao)
                    coletar(banco, cliente, tmp, regras.compradoras_djen, inicio, fim, tribunais,
                            max(dias_por_janela, 30), progresso, None, falhas_comp)
                    compartilhadas = [r[0] for r in banco.con.execute(
                        "SELECT comunicacao_id FROM busca_comunicacoes WHERE busca_id=?", (tmp,))]
                    banco.con.execute("DELETE FROM busca_comunicacoes WHERE busca_id=?", (tmp,))
                    banco.con.execute("DELETE FROM buscas WHERE id=?", (tmp,))
                banco.con.executemany("INSERT OR IGNORE INTO busca_comunicacoes VALUES (?,?)",
                                      [(bid, c) for c in compartilhadas])
                banco.commit()
            resumo = _finalizar(banco, regras, cliente, bid, modo_aprofundar, True, chave_datajud, progresso,
                                falhas + falhas_comp)
            progresso(f"{rotulo}: {resumo}")
        except Exception as e:  # uma ré com erro não derruba a carteira
            banco.finalizar_busca(bid, "erro", str(e))
            progresso(f"⚠ {rotulo}: erro — {e}")
    return ids_buscas


__all__ = ["executar_busca", "executar_carteira", "analisar", "resolver_alvo", "formatar_cnj"]
