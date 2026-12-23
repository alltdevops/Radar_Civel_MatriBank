"""Teste com as fontes REAIS (DJEN, BrasilAPI e DataJud). Não usa dados simulados.

Uso:  python testar_conexao.py ["NOME OU CNPJ DA RÉ"]
Padrão: Gol Linhas Aéreas, últimos 30 dias, busca direcionada, sem aprofundamento.
Os dados da busca de teste vão para um banco temporário e são apagados ao final.
"""
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

from radar import config
from radar.db import Banco
from radar.djen import ClienteDJEN
from radar.fontes_extras import movimentos_datajud, nomes_por_cnpj
from radar.pipeline import executar_busca
from radar.regras import Regras

OK, FALHA = "✔", "✘"
resultado = []


def etapa(nome, fn):
    t = time.time()
    try:
        info = fn()
        resultado.append((OK, nome, f"{info} ({time.time() - t:.1f}s)"))
        return True
    except Exception as e:  # noqa: BLE001
        resultado.append((FALHA, nome, f"{type(e).__name__}: {e}"))
        return False


def main():
    alvo = sys.argv[1] if len(sys.argv) > 1 else "GOL LINHAS AEREAS"
    cfg = config.carregar()
    cli = ClienteDJEN(cfg["djen_url"], int(cfg["itens_por_pagina"]), float(cfg["pausa_segundos"]))
    hoje = date.today()
    estado = {}

    def djen_basico():
        total, itens = cli.pagina({"nomeParte": alvo, "dataDisponibilizacaoInicio": (hoje - timedelta(days=3)).isoformat(),
                                   "dataDisponibilizacaoFim": hoje.isoformat()}, 1)
        assert itens, "nenhum item retornado"
        it = itens[0]
        assert "destinatarios" in it and all("polo" in d for d in it["destinatarios"]), "resposta sem polo das partes"
        estado["proc"], estado["trib"] = it.get("numero_processo"), it.get("siglaTribunal")
        return f"{total} publicações em 3 dias; {len(itens)} na página; partes com polo: sim"

    def djen_texto():
        total, _ = cli.pagina({"nomeParte": alvo, "texto": "cessão de crédito",
                               "dataDisponibilizacaoInicio": (hoje - timedelta(days=90)).isoformat(),
                               "dataDisponibilizacaoFim": hoje.isoformat()}, 1)
        return f"filtro 'texto' ativo: {total} publicações com 'cessão de crédito' em 90 dias"

    def djen_processo():
        n = len(cli.por_processo(estado["proc"]))
        assert n > 0
        return f"{n} publicações do processo {estado['proc']}"

    def cnpj():
        info = nomes_por_cnpj("07575651000159")
        return f"{info['razao_social']} / {info['nome_fantasia']}"

    def datajud():
        dj = movimentos_datajud(estado["proc"], estado["trib"], cfg["chave_datajud"])
        if dj.get("erro"):
            raise RuntimeError(dj["erro"] + " — o DataJud é opcional; a busca segue sem ele")
        return f"classe={dj.get('classe')}; graus={dj.get('graus')}"

    def ponta_a_ponta():
        tmp = Path(tempfile.mkdtemp()) / "teste.db"
        banco = Banco(tmp)
        regras = Regras(cfg["regras"])
        bid = executar_busca(banco, regras, cli, alvo, [], hoje - timedelta(days=30), hoje, None, "nenhum",
                             True, "", 7, lambda m: print("   ", m), ("direcionada",))
        resumo = banco.busca(bid)["observacao"]
        banco.con.close()
        tmp.unlink(missing_ok=True)
        return f"busca concluída; resumo: {resumo}"

    def carteira_djen():
        from radar.carteira import carregar
        ontem = (hoje - timedelta(days=1)).isoformat()
        partes = []
        for a in carregar():
            total, _ = cli.pagina({"nomeParte": a.nomes_djen[0], "dataDisponibilizacaoInicio": ontem,
                                   "dataDisponibilizacaoFim": ontem}, 1)
            partes.append(f"{a.id}={total}")
        return "publicações de ontem: " + ", ".join(partes)

    def compradoras():
        from radar.regras import Regras as R
        r = R(cfg["regras"])
        total, _ = cli.pagina({"nomeParte": r.compradoras_djen[0],
                               "dataDisponibilizacaoInicio": (hoje - timedelta(days=30)).isoformat(),
                               "dataDisponibilizacaoFim": hoje.isoformat()}, 1)
        return f"“{r.compradoras_djen[0]}” como parte em {total} publicações nos últimos 30 dias"

    print(f"Testando fontes reais para “{alvo}”…\n")
    if etapa("DJEN: consulta por nome da parte", djen_basico):
        etapa("DJEN: filtro por texto", djen_texto)
        etapa("DJEN: consulta por número do processo", djen_processo)
        etapa("DataJud: consulta do mesmo processo", datajud)
    etapa("BrasilAPI: CNPJ → razão social", cnpj)
    etapa("Carteira: as 9 rés no DJEN", carteira_djen)
    etapa("Compradoras de créditos judiciais no DJEN", compradoras)
    etapa("Busca completa (30 dias, direcionada)", ponta_a_ponta)

    print()
    for s, nome, info in resultado:
        print(f"{s} {nome}: {info}")
    sys.exit(0 if all(s == OK or "DataJud" in n for s, n, _ in resultado) else 1)


if __name__ == "__main__":
    main()
