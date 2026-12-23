"""Linha de comando do Radar de Cessão (útil para agendar buscas).

Exemplos:
  python cli.py carteira --inicio 2026-09-01 --fim 2026-11-30 --saida carteira.xlsx   # as 9 rés
  python cli.py carteira gol azul latam --inicio 2026-11-01
  python cli.py buscar "07.575.651/0001-59" --inicio 2026-01-01 --fim 2026-11-30
  python cli.py buscar "Gol Linhas Aereas" --apelido "GOL LINHAS AEREAS S.A." --tribunais TJSP,TJRJ
  python cli.py reanalisar 3          # aplica de novo o regras.yaml sem recoletar
  python cli.py exportar 3 saida.xlsx
  python cli.py diagnostico "Gol Linhas Aereas"   # mostra a resposta crua do DJEN
  python cli.py advogados --inicio 2025-01-01 --saida top_advogados.xlsx   # top 3 advogados de autores
  python cli.py advogados-continuar 1 --saida top_advogados.xlsx
  python cli.py advogados-exportar 1 top_advogados.xlsx
  python cli.py levantamento-teste --empresa bradesco --processo 0000000-00.2024.8.26.0100   # teste na sua máquina
  python cli.py levantamento --dias 730 --saida levantamento.xlsx   # as 11 empresas
  python cli.py cessionaria "PBL COMPRA" --advogado "ELISANGELA BERNARDI TABORDA (483310/SP)" --saida pbl.xlsx
  python cli.py cessionaria "CREDFACIL COMPRA" --nome "CREDFACIL COMPRA DE CRÉDITOS JUDICIAIS LTDA"
  python cli.py esaj 1 --processos 0004484-39.2024.8.26.0189   (lê os autos no e-SAJ; abra antes o abrir_chrome_esaj.bat)
  python cli.py esaj 1 --antes                                  (só o último valor da dívida antes do contrato, nos já lidos)
  python cli.py cessionaria x --reprocessar 1 --saida pbl_valores.xlsx   (refaz a análise sem consultar o DJEN)
"""
import argparse
from pathlib import Path
import json
import logging
import sys
from datetime import date

from radar import config
from radar.db import Banco
from radar.djen import ClienteDJEN
from radar.carteira import carregar as carregar_carteira
from radar.exportar import gerar_excel, gerar_excel_consolidado
from radar.pipeline import MODOS_PADRAO, analisar, executar_busca, executar_carteira
from radar.regras import Regras


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    cfg = config.carregar()
    p = argparse.ArgumentParser(description="Radar de Cessão de Créditos")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("buscar")
    b.add_argument("alvo", help="Nome da ré ou CNPJ")
    b.add_argument("--apelido", action="append", default=[], help="Outro nome da ré (pode repetir)")
    b.add_argument("--inicio", type=date.fromisoformat)
    b.add_argument("--fim", type=date.fromisoformat)
    b.add_argument("--tribunais", default="", help="Siglas separadas por vírgula, ex.: TJSP,TJRJ")
    b.add_argument("--aprofundar", choices=["candidatos", "todos", "nenhum"], default="candidatos")
    b.add_argument("--so-polo-passivo", action="store_true", help="Descarta processos em que o polo da ré não foi identificado")
    b.add_argument("--modo", action="append", choices=["direcionada", "compradoras", "completa"],
                   help="Pode repetir. Padrão: direcionada + compradoras")
    b.add_argument("--saida", help="Grava o Excel ao final")

    c = sub.add_parser("carteira", help="Busca as rés pré-cadastradas em alvos.yaml")
    c.add_argument("alvos", nargs="*", help="ids (gol, azul, latam, pan, bb, meta, bradesco, santander, itau); vazio = todas")
    c.add_argument("--inicio", type=date.fromisoformat)
    c.add_argument("--fim", type=date.fromisoformat)
    c.add_argument("--tribunais", default="")
    c.add_argument("--aprofundar", choices=["candidatos", "todos", "nenhum"], default="candidatos")
    c.add_argument("--modo", action="append", choices=["direcionada", "compradoras", "completa"])
    c.add_argument("--saida", help="Grava o Excel consolidado (fortíssimos e fortes) ao final")

    r = sub.add_parser("reanalisar")
    r.add_argument("busca_id", type=int)

    e = sub.add_parser("exportar")
    e.add_argument("busca_id", type=int)
    e.add_argument("arquivo")

    d = sub.add_parser("diagnostico")
    d.add_argument("nome")

    ad = sub.add_parser("advogados", help="Top advogados de autores contra as empresas mapeadas")
    ad.add_argument("alvos", nargs="*", help="ids das empresas; vazio = todas do alvos.yaml")
    ad.add_argument("--inicio", type=date.fromisoformat, help="Padrão: 2 anos atrás")
    ad.add_argument("--fim", type=date.fromisoformat)
    ad.add_argument("--dias-amostra", type=int)
    ad.add_argument("--paginas-por-dia", type=int)
    ad.add_argument("--aprofundar", type=int, help="Carteiras completas por empresa (padrão 4)")
    ad.add_argument("--max-completar", type=int)
    ad.add_argument("--saida")
    ad.add_argument("--com-aereas", action="store_true", help="Inclui as companhias aéreas (por padrão ficam fora)")
    ac = sub.add_parser("advogados-continuar")
    ac.add_argument("exec_id", type=int)
    ac.add_argument("--saida")
    ac.add_argument("--sem-aereas", action="store_true", help="Exclui as companhias aéreas deste levantamento")
    ac.add_argument("--com-aereas", action="store_true", help="Volta a incluir as companhias aéreas")
    ae = sub.add_parser("advogados-exportar")
    ae.add_argument("exec_id", type=int)
    ae.add_argument("arquivo")
    ae.add_argument("--sem-aereas", action="store_true", help="Exclui as companhias aéreas deste levantamento")
    ae.add_argument("--com-aereas", action="store_true", help="Volta a incluir as companhias aéreas")

    ce = sub.add_parser("cessionaria", help="Processos da cessionária (cessão após o trânsito) e dos advogados indicados")
    ce.add_argument("busca", help='Trecho do nome no DJEN, ex.: "PBL COMPRA" (vários separados por ;)')
    ce.add_argument("--nome", default="PBL COMPRA DE CRÉDITOS JUDICIAIS LTDA")
    ce.add_argument("--advogado", action="append", default=[], help='Ex.: "ELISANGELA BERNARDI TABORDA (483310/SP)"')
    ce.add_argument("--inicio", type=date.fromisoformat, default=date(2020, 1, 1))
    ce.add_argument("--continuar", type=int, help="Retoma a busca nº N")
    ce.add_argument("--saida")
    ce.add_argument("--reprocessar", type=int, help="Refaz a análise da busca nº N sem consultar o DJEN")

    es = sub.add_parser("esaj", help="Lê os autos no e-SAJ (TJSP) dos processos de uma busca de cessionária")
    es.add_argument("exec_id", type=int)
    es.add_argument("--processos", default="", help="Só estes números (teste), separados por vírgula")
    es.add_argument("--limite-dia", type=int, default=0)
    es.add_argument("--aplicar", action="store_true", help="Só grava nos resultados o que já foi lido")
    es.add_argument("--antes", action="store_true", help="Só busca o último valor da dívida antes do contrato nos processos já lidos")
    es.add_argument("--baixar", action="store_true", help="Baixa a cópia integral (principal + cumprimento) dos processos com contrato")

    lv = sub.add_parser("levantamento", help="Levantamento de créditos: indenizatórias com trânsito/cumprimento contra as 11 empresas")
    lv.add_argument("empresas", nargs="*", help="ids de alvos.yaml (padrão: todas)")
    lv.add_argument("--inicio", type=date.fromisoformat)
    lv.add_argument("--fim", type=date.fromisoformat)
    lv.add_argument("--dias", type=int, default=730)
    lv.add_argument("--tribunais", default="", help="Só baixa autos destes tribunais (ex.: TJSP,TJSC); padrão: todos os suportados")
    lv.add_argument("--continuar", type=int, help="Retoma o levantamento nº N")
    lv.add_argument("--saida")
    lx = sub.add_parser("levantamento-exportar", help="Gera o Excel de um levantamento já feito")
    lx.add_argument("exec_id", type=int)
    lx.add_argument("saida")
    lt = sub.add_parser("levantamento-teste", help="Testa DJEN (filtros texto/classe) e DataJud nesta máquina, antes da execução completa")
    lt.add_argument("--empresa", default="bradesco")
    lt.add_argument("--processo", default="", help="Número CNJ para testar a consulta ao DataJud")
    lt.add_argument("--autos", action="store_true", help="Baixa e lê os autos de --processo (e-SAJ/eproc) pela Central de Autos")
    lt.add_argument("--timeout", type=int, default=180, help="Segundos de espera pela resposta do DataJud (padrão 180)")

    a = p.parse_args(argv)
    if a.cmd.startswith("levantamento"):
        return _levantamento(a, cfg)
    if a.cmd == "esaj":
        from radar.advogados_db import BancoAdv
        from radar import esaj
        banco = BancoAdv(cfg.get("banco_advogados", "dados/advogados.db"))
        if a.baixar:
            nums = [x.strip() for x in a.processos.split(",") if x.strip()] or None
            esaj.executar_download(banco, a.exec_id, {"limite_dia": a.limite_dia}, print, None, nums)
            return 0
        if not a.aplicar:
            nums = [x.strip() for x in a.processos.split(",") if x.strip()] or None
            esaj.executar(banco, a.exec_id, {"limite_dia": a.limite_dia, "so_antes": a.antes}, print, None, nums)
        print(f"{esaj.aplicar(banco, a.exec_id)} processos atualizados com os valores dos autos.")
        return 0
    if a.cmd == "cessionaria":
        from radar.advogados_db import BancoAdv
        from radar.cessionaria import BancoCes, executar as exec_ces, gerar_excel as excel_ces, reprocessar
        banco = BancoAdv(cfg.get("banco_advogados", "dados/advogados.db"))
        bc = BancoCes(banco)
        if a.reprocessar:
            reprocessar(banco, a.reprocessar, print)
            if a.saida:
                open(a.saida, "wb").write(excel_ces(banco, a.reprocessar))
                print(f"Excel gravado em {a.saida}")
            return 0
        eid = a.continuar or bc.nova(a.nome, [n.strip() for n in a.busca.split(";") if n.strip()], a.advogado,
                                     a.inicio, date.today())
        print(f"Busca nº {eid}")
        exec_ces(banco, cfg, eid, None, print)
        if a.saida:
            open(a.saida, "wb").write(excel_ces(banco, eid))
            print(f"Excel gravado em {a.saida}")
        return 0
    if a.cmd.startswith("advogados"):
        return _advogados(a, cfg)
    banco = Banco(cfg["banco"])
    regras = Regras(cfg["regras"])
    cli = ClienteDJEN(cfg["djen_url"], cfg["itens_por_pagina"], cfg["pausa_segundos"])

    if a.cmd == "buscar":
        trib = [t.strip().upper() for t in a.tribunais.split(",") if t.strip()]
        bid = executar_busca(banco, regras, cli, a.alvo, a.apelido, a.inicio, a.fim, trib, a.aprofundar,
                             not a.so_polo_passivo, config.chave_datajud_ativa(cfg), cfg["dias_por_janela"], print,
                             a.modo or MODOS_PADRAO)
        print(f"Busca nº {bid} concluída.")
        if a.saida:
            open(a.saida, "wb").write(gerar_excel(banco, bid))
            print(f"Excel gravado em {a.saida}")
    elif a.cmd == "carteira":
        ids = a.alvos or [x.id for x in carregar_carteira()]
        trib = [t.strip().upper() for t in a.tribunais.split(",") if t.strip()]
        bids = executar_carteira(banco, regras, cli, ids, a.inicio, a.fim, trib, a.aprofundar, config.chave_datajud_ativa(cfg),
                                 cfg["dias_por_janela"], print, a.modo or MODOS_PADRAO)
        print(f"Buscas: {bids}")
        if a.saida:
            open(a.saida, "wb").write(gerar_excel_consolidado(banco, bids))
            print(f"Excel consolidado gravado em {a.saida}")
    elif a.cmd == "reanalisar":
        print(analisar(banco, regras, a.busca_id, True, config.chave_datajud_ativa(cfg), print))
    elif a.cmd == "exportar":
        open(a.arquivo, "wb").write(gerar_excel(banco, a.busca_id))
        print(f"Excel gravado em {a.arquivo}")
    elif a.cmd == "diagnostico":
        total, itens = cli.pagina({"nomeParte": a.nome}, 1)
        print(f"count = {total}; itens nesta página = {len(itens)}")
        if itens:
            print("Campos do 1º item:", sorted(itens[0].keys()))
            print(json.dumps(itens[0], ensure_ascii=False, indent=2)[:4000])


def _advogados(a, cfg):
    from datetime import timedelta

    from radar.advogados_db import BancoAdv
    from radar.advogados_exec import PARAMS_PADRAO, alvos_ativos, excluir_setores, executar, setores_excluidos
    from radar.advogados_export import gerar_excel as excel_adv

    banco = BancoAdv(cfg.get("banco_advogados", "dados/advogados.db"))
    todos = carregar_carteira()
    if a.cmd == "advogados":
        ids = a.alvos or [x.id for x in todos if a.com_aereas or x.setor != "aereo"]
        fim = a.fim or date.today()
        ini = a.inicio or fim - timedelta(days=730)
        params = dict(PARAMS_PADRAO)
        for arg, k in (("dias_amostra", "dias_amostra"), ("paginas_por_dia", "paginas_por_dia"),
                       ("aprofundar", "aprofundar_por_empresa"), ("max_completar", "max_completar_por_par")):
            if getattr(a, arg) is not None:
                params[k] = getattr(a, arg)
        if not a.com_aereas:
            params["excluir_setores"] = ["aereo"]
        eid = banco.nova(ids, ini, fim, params)
        print(f"Levantamento nº {eid}")
    else:
        eid = a.exec_id
        ex = banco.execucao(eid)
        fora = [s for s in setores_excluidos(ex) if s != "aereo"]
        if a.sem_aereas:
            excluir_setores(banco, eid, fora + ["aereo"])
        elif a.com_aereas:
            excluir_setores(banco, eid, fora)
    ex = banco.execucao(eid)
    alvos = alvos_ativos(ex, todos)
    if a.cmd != "advogados-exportar":
        executar(banco, cfg, eid, alvos, print)
    arq = getattr(a, "arquivo", None) or getattr(a, "saida", None)
    if arq:
        open(arq, "wb").write(excel_adv(banco, eid, alvos))
        print(f"Excel gravado em {arq}")


def _levantamento(a, cfg):
    from datetime import timedelta
    from radar import levantamento as LV
    from radar import levantamento_export as LX
    from radar import datajud as DJD
    banco = LV.BancoLev(cfg.get("banco_levantamento", "dados/levantamento.db"))
    todos = carregar_carteira()
    if a.cmd == "levantamento-exportar":
        ex = banco.execucao(a.exec_id)
        ids = json.loads(ex["alvos"])
        open(a.saida, "wb").write(LX.gerar_excel(banco, a.exec_id, [x for x in todos if x.id in ids]))
        print(f"Excel gravado em {a.saida}")
        return 0
    if a.cmd == "levantamento-teste":
        cli = ClienteDJEN(cfg["djen_url"], int(cfg["itens_por_pagina"]), float(cfg["pausa_segundos"]))
        alvo = next((x for x in todos if x.id == a.empresa), None)
        if not alvo:
            print("Empresa não encontrada em alvos.yaml:", a.empresa)
            return 1
        print("DJEN — filtros 'texto' e 'nomeClasse':", LV.sondar_filtros(cli, alvo.nomes_djen[0]))
        if a.processo and a.autos:
            from radar import autos_central as AC
            from radar import autos_leitura as AL
            bx = AC.Baixador(cfg, Path(cfg.get("pasta_autos_levantamento") or AC.PASTA_PADRAO), None, print)
            meta = bx.baixar(a.processo)
            print("Download:", {k: v for k, v in meta.items() if k not in ("pecas", "movimentos", "capa", "nomes_documentos")})
            lei = AL.ler(meta, str(bx.raiz))
            lei.pop("decisoes", None) if not lei.get("ok") else None
            for d in lei.get("decisoes", []):
                d["texto"] = d["texto"][:300] + "…"
            print("Leitura:", json.dumps(lei, ensure_ascii=False, default=str, indent=2))
            return 0
        if a.processo:
            r = DJD.consultar(a.processo, cfg.get("chave_datajud", ""), DJD.CacheDataJud(banco.caminho), a.timeout)
            r.pop("movimentos", None)
            print("DataJud:", json.dumps(r, ensure_ascii=False, default=str, indent=2))
        return 0
    if a.continuar:
        eid = a.continuar
        ex = banco.execucao(eid)
        ids = json.loads(ex["alvos"])
        alvos = [x for x in todos if x.id in ids]
    else:
        alvos = [x for x in todos if not a.empresas or x.id in a.empresas]
        fim = a.fim or date.today()
        ini = a.inicio or (fim - timedelta(days=a.dias))
        eid = banco.nova([x.id for x in alvos], ini, fim,
                         {"autos_tribunais": [t.strip().upper() for t in a.tribunais.split(",") if t.strip()]})
        print(f"Levantamento nº {eid}: {len(alvos)} empresas, {ini} a {fim}")
    LV.executar(banco, cfg, eid, alvos, print)
    ex = banco.execucao(eid)
    print(f"Concluído (levantamento nº {eid}). Use: python cli.py levantamento-exportar {eid} arquivo.xlsx")
    if a.saida:
        open(a.saida, "wb").write(LX.gerar_excel(banco, eid, alvos))
        print(f"Excel gravado em {a.saida}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
