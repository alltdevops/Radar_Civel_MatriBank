"""Execução do levantamento de top advogados (etapas retomáveis)."""
from __future__ import annotations

import json
import logging
import threading
from collections import Counter, defaultdict
from datetime import date

from . import advogados as A
from . import condenacao as C
from .advogados_db import BancoAdv
from .carteira import Alvo
from .djen import ClienteDJEN, Comunicacao
from .texto import normalizar

log = logging.getLogger(__name__)

PARAMS_PADRAO = {
    "dias_amostra": 6,            # dias recentes lidos por empresa
    "janela_amostra_dias": 60,    # espalhados nos últimos N dias
    "paginas_por_dia": 8,         # páginas de 100 publicações sorteadas por dia
    "candidatos_verificar": 20,   # advogados conferidos pela própria OAB
    "advogados_contar": 8,        # advogados de autor dimensionados no período
    "advogados_aprofundar": 4,    # advogados com a carteira inteira levantada (top 3 + 1 de folga)
    "verificar_por_empresa": 6,   # por empresa: mais frequentes conferidos pela OAB
    "contar_por_empresa": 6,      # por empresa: advogados de autor dimensionados contra ela
    "aprofundar_por_empresa": 4,  # por empresa: carteiras completas (top 3 + 1 de folga)
    "completar_processos": True,  # busca as demais publicações dos processos sem decisão identificada
    "max_completar_por_par": 50,
    "completar_transito": True,   # busca no DJEN todas as publicações dos processos favoráveis sem trânsito atestado
    "max_completar_transito_por_par": 0,  # 0 = sem limite
    "top": 3,
}


def _rows_para_dict(r) -> dict:
    d = dict(r)
    d["destinatarios"] = json.loads(d.get("destinatarios") or "[]")
    return d


def _oabs(c) -> list[str]:
    o = json.loads(c["oabs"] or "{}")
    return [k for k, _ in sorted(o.items(), key=lambda x: -x[1]) if "/" in k][:3]


def _decisoes(ps: list[dict], nomes) -> list[dict]:
    out = []
    for p in sorted(ps, key=lambda p: p.get("data") or ""):
        evs = {e["evento"] for e in A.eventos(p, nomes)}
        if "sentenca" in evs or "acordao" in evs:
            out.append({"data": p.get("data") or "", "tipo": "Sentença" if "sentenca" in evs else "Acórdão",
                        "texto": p.get("texto") or "", "link": p.get("link") or ""})
    return out


def _valor(ps: list[dict], nomes, ind, vc=None, numero: str = "", consultar_tjsp: bool = False) -> dict:
    """Valor do processo: condenação da última sentença/acórdão; se não houver, cumprimento, levantamento,
    acordo, outra decisão e, por último, o valor da causa (DJEN ou consulta pública do TJSP)."""
    vazio = {"valor_condenacao": None, "valor_morais": None, "valor_materiais": None, "base_valor": "", "data_valor": "",
             "link_valor": "", "trecho_valor": "", "indice": "", "juros": "", "termo_correcao": "", "termo_juros": "",
             "valor_atualizado": None, "data_atualizacao": "", "obs_valor": "", "origem_valor": "", "valor_causa": None}
    try:
        datas = sorted(p["data"][:10] for p in ps if p.get("data"))
        prim = date.fromisoformat(datas[0]) if datas else None
        causa = C.valor_causa_djen(ps)
        vazio["valor_causa"] = causa["valor"] if causa else None
        c = C.condenacao_do_processo(_decisoes(ps, nomes))
        if c:
            return {**vazio, **C.atualizar_valor(c, ind, prim), "origem_valor": C.ROTULO_ORIGEM["condenacao"]}
        alt = C.valor_alternativo(ps)
        if alt:
            return {**vazio, **C.atualizar_alternativo(alt, None, ind, prim)}
        if not causa and consultar_tjsp and vc is not None:
            v = vc.obter(numero)
            if v:
                causa = {"origem": "causa", "valor": v, "data": datas[0] if datas else "", "link": "",
                         "trecho": "", "fonte": "consulta pública do TJSP"}
                vazio["valor_causa"] = v
        if causa:
            return {**vazio, **C.atualizar_alternativo(causa, None, ind, prim)}
        return {**vazio, "obs_valor": "nenhum valor encontrado nas publicações (nem valor da causa)"}
    except Exception as e:  # noqa: BLE001
        log.warning("Falha no valor da condenação: %s", e)
        return {**vazio, "obs_valor": f"erro ao calcular: {str(e)[:120]}"}


def _linha_processo(n: str, ps: list[dict], chave: str, a: Alvo, ind=None, vc=None) -> dict:
    r = A.classificar_processo(ps, a.nomes_polo)
    polo = A.empresa_no_polo(ps, a.nomes_polo)
    lados = {}
    for p in ps:
        lados.update(A.lados_no_texto(p.get("texto") or "", a.nomes_polo))
    k = A.casa_chave(chave, set(lados)) if lados else None
    lado_adv = lados.get(k, "") if k else ""
    datas = sorted(p["data"] for p in ps if p.get("data"))
    return {
        "numero_processo": n, "tribunal": ps[-1].get("tribunal", ""),
        "classe": next((p["classe"] for p in reversed(ps) if p.get("classe")), ""),
        "autores": A.partes_autoras(ps, a.nomes_polo), "polo_empresa": polo,
        "lado_advogado": lado_adv or "autor (pelo perfil do advogado)",
        "fase": r["fase"], "fase_n": r["fase_n"], "resultado": r["resultado"],
        "favoravel": int(r["favoravel"]), "base": r["base"], "data_decisao": r["data_decisao"],
        "trecho": r["trecho"], "link_decisao": r["link_decisao"], "confianca": r["confianca"],
        "observacao": r["observacao"], "n_pub": len(ps), "primeira": datas[0] if datas else "",
        "ultima": datas[-1] if datas else "", "link": next((p["link"] for p in reversed(ps) if p.get("link")), ""),
        "conta": int(polo != "autora" and lado_adv != "empresa"),
        "transito": r["transito"], "data_transito": r["data_transito"], "trecho_transito": r["trecho_transito"],
        **(_valor(ps, a.nomes_polo, ind, vc, n, consultar_tjsp=r.get("transito") == "Confirmado") if r["favoravel"] else {})}


def executar(banco: BancoAdv, cfg: dict, eid: int, alvos: list[Alvo], progresso=None,
             parar: threading.Event | None = None) -> None:
    ex = banco.execucao(eid)
    params = {**PARAMS_PADRAO, **json.loads(ex["params"] or "{}")}
    inicio, fim = date.fromisoformat(ex["inicio"]), date.fromisoformat(ex["fim"])
    cli = ClienteDJEN(cfg["djen_url"], int(cfg["itens_por_pagina"]), float(cfg["pausa_segundos"]))
    nomes_todos = [n for a in alvos for n in a.nomes_polo]

    def prog(msg):
        banco.log(eid, msg)
        if progresso:
            progresso(msg)

    def parou() -> bool:
        if parar is not None and parar.is_set():
            banco.atualizar(eid, status="interrompida")
            prog("Interrompido — use Continuar para retomar de onde parou.")
            return True
        return False

    banco.atualizar(eid, status="em andamento", observacao="")
    try:
        # 1. amostra + verificação de lado ------------------------------------------------
        if not banco.candidatos(eid):
            banco.atualizar(eid, etapa="amostra", status="em andamento")
            prog(f"Etapa 1/4 · amostra de {params['dias_amostra']} dia(s) por empresa ({len(alvos)} empresas)")
            est, _ = A.amostrar(cli, alvos, params["dias_amostra"], params["paginas_por_dia"],
                                params["janela_amostra_dias"], min(fim, date.today()), prog, parar)
            if parou():
                return
            ordem = sorted(est.items(), key=lambda kv: -kv[1].n_proc())[:200]
            for k, e in ordem:
                lado, motivo = A.decidir_lado(e.ev)
                banco.salvar_candidato(
                    eid, k, nome=e.nome, oabs=json.dumps(dict(e.oabs)),
                    proc_amostra=json.dumps({a: len(v) for a, v in e.processos.items()}),
                    n_amostra=e.n_proc(), ev=json.dumps(dict(e.ev)), lado=lado, motivo="Amostra: " + motivo)
            prog(f"Amostra concluída: {len(est)} advogados; verificando os mais frequentes pela OAB…")
            fila = [c for c in banco.candidatos(eid)
                    if not (c["lado"] == "empresa" and json.loads(c["ev"]).get("pj_excl", 0) >= 3)]
            for c in fila[:params["candidatos_verificar"]]:
                if parou():
                    return
                e = A.Estat(nome=c["nome"], oabs=Counter(json.loads(c["oabs"])))
                try:
                    extra = A.verificar_por_oab(cli, e, inicio, fim, 3, nomes_todos)
                except RuntimeError as erro:
                    prog(f"Não consegui conferir {c['nome']} pela OAB agora ({erro}); fica com a evidência da amostra")
                    extra = Counter()
                ev = Counter(json.loads(c["ev"])) + extra
                lado, motivo = A.decidir_lado(ev)
                banco.atualizar_candidato(eid, c["chave"], ev=json.dumps(dict(ev)), lado=lado, verificado=1,
                                          motivo="Amostra + publicações da própria OAB: " + motivo)
                prog(f"Lado de {c['nome']}: {lado}")

        # 1b. top por empresa: confere o lado dos mais frequentes de CADA empresa -----------
        def amostra_alvo(c, aid):
            return json.loads(c["proc_amostra"] or "{}").get(aid, 0)

        for c in banco.candidatos(eid):  # regra de lado atualizada: reavalia a evidência já coletada
            lado, _ = A.decidir_lado(Counter(json.loads(c["ev"] or "{}")))
            if lado != c["lado"]:
                banco.atualizar_candidato(eid, c["chave"], lado=lado)
        for a in alvos:
            fila = sorted([c for c in banco.candidatos(eid) if amostra_alvo(c, a.id) > 0
                           and not (c["lado"] == "empresa" and json.loads(c["ev"]).get("pj_excl", 0) >= 3)],
                          key=lambda c: -amostra_alvo(c, a.id))[:params["verificar_por_empresa"]]
            for c in fila:
                if c["verificado"]:
                    continue
                if parou():
                    return
                e = A.Estat(nome=c["nome"], oabs=Counter(json.loads(c["oabs"])))
                try:
                    extra = A.verificar_por_oab(cli, e, inicio, fim, 3, nomes_todos)
                except RuntimeError as erro:
                    prog(f"Não consegui conferir {c['nome']} pela OAB agora ({erro}); fica com a evidência da amostra")
                    extra = Counter()
                ev = Counter(json.loads(c["ev"])) + extra
                lado, motivo = A.decidir_lado(ev)
                banco.atualizar_candidato(eid, c["chave"], ev=json.dumps(dict(ev)), lado=lado, verificado=1,
                                          motivo="Amostra + publicações da própria OAB: " + motivo)
                prog(f"Lado de {c['nome']} ({a.nome}): {lado}")

        autores = [c for c in banco.candidatos(eid) if c["lado"] == "autor"]
        if not autores:
            banco.atualizar(eid, status="concluída", etapa="fim",
                            observacao="Nenhum advogado de autor identificado com segurança na amostra.")
            prog("Nenhum advogado de autor identificado com segurança. Aumente a amostra e rode de novo.")
            return

        # 2. dimensionar no período (publicações do advogado contra cada empresa) ------------
        banco.atualizar(eid, etapa="contagem")

        def contar_par(c, a) -> int:
            n = 0
            for oab in _oabs(c):
                num, _, uf = oab.partition("/")
                for nome in a.nomes_djen:
                    n += A.contar(cli, {"numeroOab": num, "ufOab": uf, "nomeParte": nome}, inicio, fim)
            return n

        def garantir_contagem(c, lista_alvos) -> dict:
            cp = json.loads(c["com_periodo"]) if c["com_periodo"] else {}
            faltam = [a for a in lista_alvos if a.id not in cp]
            for a in faltam:
                cp[a.id] = contar_par(c, a)
            if faltam:
                tudo = len(cp) == len(alvos)
                banco.atualizar_candidato(eid, c["chave"], com_periodo=json.dumps(cp),
                                          total_com=sum(cp.values()) if tudo else c["total_com"])
            return cp

        # geral: os mais frequentes, contra todas as empresas
        for c in autores[:params["advogados_contar"]]:
            if parou():
                return
            if c["total_com"] is None:
                cp = garantir_contagem(c, alvos)
                prog(f"Etapa 2/4 · {c['nome']}: {sum(cp.values()):,} publicações contra as empresas".replace(",", "."))
        # por empresa: os mais frequentes daquela empresa, só contra ela
        for a in alvos:
            ranking = sorted([c for c in banco.candidatos(eid) if c["lado"] == "autor" and amostra_alvo(c, a.id) > 0],
                             key=lambda c: -amostra_alvo(c, a.id))[:params["contar_por_empresa"]]
            for c in ranking:
                if parou():
                    return
                cp = garantir_contagem(c, [a])
                prog(f"Etapa 2/4 · {a.nome} · {c['nome']}: {cp.get(a.id, 0):,} publicações".replace(",", "."))

        # 3. carteiras: pares (advogado, empresa) ------------------------------------------
        banco.atualizar(eid, etapa="carteira")
        cand = {c["chave"]: c for c in banco.candidatos(eid) if c["lado"] == "autor"}
        geral = sorted([c for c in cand.values() if c["total_com"] is not None], key=lambda c: -c["total_com"])
        geral = [c["chave"] for c in geral[:params["advogados_aprofundar"]]]
        pares = {(k, a.id) for k in geral for a in alvos}
        por_empresa = {}
        for a in alvos:
            ok = [(k, json.loads(c["com_periodo"]).get(a.id, 0)) for k, c in cand.items()
                  if c["com_periodo"] and a.id in json.loads(c["com_periodo"])]
            ok = [k for k, n in sorted(ok, key=lambda x: -x[1]) if n > 0][:params["aprofundar_por_empresa"]]
            por_empresa[a.id] = ok
            pares |= {(k, a.id) for k in ok}
        alvo_de = {a.id: a for a in alvos}
        for k, aid in sorted(pares):
            c, a = cand[k], alvo_de[aid]
            for oab in _oabs(c):
                num, _, uf = oab.partition("/")
                for nome in a.nomes_djen:
                    if banco.janela_feita(eid, k, aid, oab, nome, inicio):
                        continue
                    if parou():
                        return
                    n = 0
                    for it in A.percorrer(cli, {"numeroOab": num, "ufOab": uf, "nomeParte": nome}, inicio, fim, parar):
                        banco.salvar_com(eid, k, aid, Comunicacao.de_json(it))
                        n += 1
                        if n % 1000 == 0:
                            banco.commit()
                            prog(f"Etapa 3/4 · {c['nome']} × {a.nome}: {n} publicações lidas…")
                    if parar is not None and parar.is_set():
                        banco.commit()
                        parou()
                        return
                    banco.commit()
                    banco.marcar_janela(eid, k, aid, oab, nome, inicio, fim)
                    prog(f"Etapa 3/4 · {c['nome']} × {a.nome} (OAB {oab}): {n} publicações")
        for k in {k for k, _ in pares}:
            banco.atualizar_candidato(eid, k, aprofundado=1)

        # 4. classificar processos de cada par (pares já classificados não são refeitos) ----
        banco.atualizar(eid, etapa="classificação")
        ind = C.Indices(banco.con)
        falhas = ind.atualizar(progresso=prog)
        vc = C.ValorCausaTJSP(banco.con) if params.get("valor_causa_tjsp", True) else None
        if falhas:
            prog("Atenção: não consegui baixar alguns índices do Banco Central (" + "; ".join(falhas)[:300] +
                 "). Os valores ficam sem atualização onde faltar índice.")
        prog(f"Etapa 4/4 · classificando fase, resultado, trânsito e valor ({len(pares)} pares advogado × empresa)…")
        for k, aid in sorted(pares):
            if banco.par_classificado(eid, k, aid):
                continue
            c, a = cand[k], alvo_de[aid]
            banco.limpar_par(eid, k, aid)
            pubs = defaultdict(list)
            for r in banco.publicacoes(eid, k, aid):
                pubs[r["numero_processo"]].append(_rows_para_dict(r))
            if params["completar_processos"] and params["max_completar_por_par"] > 0:
                sem = [(n, min(p["data"] for p in ps)) for n, ps in pubs.items()
                       if A.classificar_processo(ps, a.nomes_polo)["fase_n"] == 0]
                feitos = 0
                for n, _ in sorted(sem, key=lambda x: x[1])[:params["max_completar_por_par"]]:
                    if parou():
                        return
                    if not banco.publicacoes_processo_completas(n):
                        try:
                            for cm in cli.por_processo(n):
                                banco.salvar_com(eid, "_processo", aid, cm)
                            banco.marcar_processo_completo(n)
                        except Exception as e:  # noqa: BLE001
                            log.warning("Falha ao completar %s: %s", n, e)
                        banco.commit()
                    feitos += 1
                    if feitos % 50 == 0:
                        prog(f"Etapa 4/4 · {c['nome']} × {a.nome}: {feitos} processo(s) completados")
            for n in list(pubs):
                todas = [_rows_para_dict(r) for r in banco.publicacoes_processo(n)]
                if len(todas) > len(pubs[n]):
                    pubs[n] = todas
            if params.get("completar_transito"):
                # favoráveis sem trânsito atestado: traz do DJEN todas as publicações do processo (uma vez só)
                sem_tr = [n for n, ps in pubs.items() if not banco.publicacoes_processo_completas(n)
                          and (lambda r: r["favoravel"] and r["transito"] != "Confirmado")(A.classificar_processo(ps, a.nomes_polo))]
                lim = params.get("max_completar_transito_por_par") or len(sem_tr)
                for i, n in enumerate(sem_tr[:lim], 1):
                    if parou():
                        banco.commit()
                        return
                    try:
                        for cm in cli.por_processo(n):
                            banco.salvar_com(eid, "_processo", aid, cm)
                        banco.marcar_processo_completo(n)
                    except Exception as e:  # noqa: BLE001
                        log.warning("Falha ao completar %s: %s", n, e)
                    if i % 25 == 0:
                        banco.commit()
                        prog(f"Etapa 4/4 · {c['nome']} × {a.nome}: conferindo o trânsito no DJEN — {i} de {min(lim, len(sem_tr))} processos")
                banco.commit()
                for n in sem_tr[:lim]:
                    todas = [_rows_para_dict(r) for r in banco.publicacoes_processo(n)]
                    if len(todas) > len(pubs[n]):
                        pubs[n] = todas
            prog(f"Etapa 4/4 · {c['nome']} × {a.nome}: classificando {len(pubs)} processo(s)…")
            for i, (n, ps) in enumerate(pubs.items(), 1):
                if i % 500 == 0:
                    banco.commit()
                    prog(f"Etapa 4/4 · {c['nome']} × {a.nome}: {i} de {len(pubs)} processos classificados")
                if parou():
                    banco.commit()
                    return
                banco.salvar_processo(eid, k, aid, _linha_processo(n, ps, k, a, ind, vc))
            banco.marcar_par(eid, k, aid)
            banco.commit()

        # 5. rankings: geral e por empresa ---------------------------------------------------
        banco.limpar_ranking(eid)
        cont = banco.contagem_processos(eid)  # {(chave, alvo): (processos, favoráveis)}
        tot = Counter()
        for k in geral:
            tot[k] = banco.processos_distintos(eid, k)
        for pos, (k, n) in enumerate(tot.most_common(), 1):
            fav = banco.processos_distintos(eid, k, so_favoraveis=True)
            banco.salvar_ranking(eid, "*", pos, k, n, fav, cand[k]["total_com"] or 0)
            banco.atualizar_candidato(eid, k, posicao=pos)
        for a in alvos:
            ks = set(por_empresa[a.id]) | set(geral)
            ordem = sorted(ks, key=lambda k: -cont.get((k, a.id), (0, 0))[0])
            pos = 0
            for k in ordem:
                n, fav = cont.get((k, a.id), (0, 0))
                if not n:
                    continue
                pos += 1
                banco.salvar_ranking(eid, a.id, pos, k, n, fav, json.loads(cand[k]["com_periodo"] or "{}").get(a.id, 0))
        banco.atualizar(eid, status="concluída", etapa="fim")
        prog("Concluído (top geral e top por empresa). Gere o Excel.")
    except Exception as e:  # noqa: BLE001
        log.exception("Falha no levantamento %s", eid)
        banco.atualizar(eid, status="erro", observacao=str(e)[:500])
        prog(f"Erro: {e}. Use Continuar para retomar.")
        raise


SETORES = {"aereo": "companhias aéreas", "banco": "bancos", "plataforma": "plataformas", "telecom": "telecomunicações", "dados": "bureaus de dados"}


def setores_excluidos(ex) -> list[str]:
    return list(json.loads(ex["params"] or "{}").get("excluir_setores", []))


def excluir_setores(banco: BancoAdv, eid: int, setores: list[str]) -> None:
    """Grava no levantamento os setores que ficam fora (contagem, ranking, Excel e etapas seguintes)."""
    ex = banco.execucao(eid)
    params = json.loads(ex["params"] or "{}")
    params["excluir_setores"] = sorted(set(setores))
    banco.atualizar(eid, params=json.dumps(params))


def alvos_ativos(ex, todos: list[Alvo]) -> list[Alvo]:
    """Empresas do levantamento, sem as dos setores excluídos."""
    ids = json.loads(ex["alvos"])
    fora = set(setores_excluidos(ex))
    return [a for a in todos if a.id in ids and a.setor not in fora]


def nome_empresa(alvos: list[Alvo], alvo_id: str) -> str:
    return next((a.nome for a in alvos if a.id == alvo_id), alvo_id)


def normalizar_nome_adv(n: str) -> str:
    return normalizar(n).title()
