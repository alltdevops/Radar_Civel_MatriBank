"""Tabelas e Excel do levantamento de top advogados."""
from __future__ import annotations

import json

import pandas as pd

from .advogados_db import BancoAdv
from .exportar import _limpar
from .texto import formatar_cnj


COL_FAV = "Processos com decisão desfavorável à empresa e trânsito em julgado atestado"


def _nome_alvos(alvos) -> dict:
    return {a.id: a.nome for a in alvos}


def _br(n) -> str:
    return f"{int(n):,}".replace(",", ".")


def tabelas(banco: BancoAdv, eid: int, alvos, completo: bool = False) -> dict[str, pd.DataFrame]:
    """completo=True acrescenta a aba 'Todos os processos levantados' (todos os advogados × empresas classificados)."""
    ex = banco.execucao(eid)
    params = json.loads(ex["params"] or "{}")
    top = int(params.get("top", 3))
    nomes = _nome_alvos(alvos)
    cand = pd.read_sql_query("SELECT * FROM adv_candidatos WHERE exec_id=?", banco.con, params=(eid,))
    proc = pd.read_sql_query("SELECT * FROM adv_proc WHERE exec_id=?", banco.con, params=(eid,))
    ids = set(nomes)
    proc = proc[proc["alvo_id"].isin(ids)].copy()   # empresas excluídas (ex.: companhias aéreas) ficam fora
    if not cand.empty and "com_periodo" in cand.columns:
        def _soma(js):
            d = json.loads(js) if isinstance(js, str) and js else {}
            return sum(v for k, v in d.items() if k in ids) if d else None
        cand["total_com"] = cand["com_periodo"].map(_soma)
    if not proc.empty:
        proc["Empresa"] = proc["alvo_id"].map(lambda a: nomes.get(a, a))
        for col in ("transito", "data_transito", "trecho_transito"):
            proc[col] = proc[col].fillna("") if col in proc.columns else ""
    # Rankings calculados aqui, a partir de todos os pares advogado × empresa já classificados:
    # o top geral considera TODOS os advogados levantados (não só os escolhidos pelo volume de publicações).
    pares_ok = pd.read_sql_query("SELECT chave, alvo_id FROM adv_pares WHERE exec_id=? AND versao>=2",
                                 banco.con, params=(eid,))
    if not proc.empty and not pares_ok.empty:
        ok = proc.merge(pares_ok, on=["chave", "alvo_id"])
    else:
        ok = proc
    ok_conta = ok[ok["conta"] == 1] if not ok.empty else ok
    fav_mask = (ok_conta["favoravel"] == 1) & (ok_conta["transito"] == "Confirmado") if not ok_conta.empty else None
    cobertura = ok.groupby("chave")["alvo_id"].agg(lambda s: sorted(set(s))).to_dict() if not ok.empty else {}
    if not cand.empty:
        cand["posicao"] = None
        if not ok_conta.empty:
            g = ok_conta.groupby("chave")["numero_processo"].nunique().sort_values(ascending=False)
            g = g[g.index.isin(cand.loc[cand["lado"] == "autor", "chave"])]
            cand["posicao"] = cand["chave"].map({k: i for i, k in enumerate(g.index, 1)})
    emp_linhas = []
    if not ok_conta.empty:
        cp = {r["chave"]: json.loads(r["com_periodo"]) if isinstance(r["com_periodo"], str) and r["com_periodo"] else {}
              for _, r in cand.iterrows()}
        n_emp = ok_conta.groupby(["alvo_id", "chave"])["numero_processo"].nunique()
        f_emp = ok_conta[fav_mask].groupby(["alvo_id", "chave"])["numero_processo"].nunique()
        for aid, sub in n_emp.groupby(level=0):
            for pos, ((_, k), n) in enumerate(sub.sort_values(ascending=False).items(), 1):
                emp_linhas.append({"alvo_id": aid, "posicao": pos, "chave": k, "processos": int(n),
                                   "favoraveis": int(f_emp.get((aid, k), 0)), "publicacoes": cp.get(k, {}).get(aid, 0)})
    rank_calc = pd.DataFrame(emp_linhas, columns=["alvo_id", "posicao", "chave", "processos", "favoraveis", "publicacoes"])
    tops = cand[cand["posicao"].notna()].sort_values("posicao") if not cand.empty else cand
    tops_top = tops[tops["posicao"] <= top] if not tops.empty else tops
    nome_adv = dict(zip(cand["chave"], cand["nome"])) if not cand.empty else {}
    emp_rank = rank_calc[rank_calc["posicao"] <= top]
    pos_emp = {(r["chave"], r["alvo_id"]): int(r["posicao"]) for _, r in emp_rank.iterrows()}
    pos_adv = dict(zip(tops["chave"], tops["posicao"].astype(int))) if not tops.empty else {}

    def oabs(js):
        o = json.loads(js if isinstance(js, str) and js else "{}")
        return ", ".join(k for k, _ in sorted(o.items(), key=lambda x: -x[1]) if "/" in k)

    # 1. top advogados
    linhas, matriz = [], []
    for _, c in tops.iterrows():
        p = ok_conta[ok_conta["chave"] == c["chave"]] if not ok_conta.empty else ok_conta
        por_emp = p.groupby("Empresa")["numero_processo"].nunique().sort_values(ascending=False) if not p.empty else pd.Series(dtype=int)
        fav = p[(p["favoravel"] == 1) & (p["transito"] == "Confirmado")]
        soma_at = fav.drop_duplicates("numero_processo")["valor_atualizado"].fillna(0).sum() if "valor_atualizado" in fav else 0
        fav_emp = fav.groupby("Empresa")["numero_processo"].nunique() if not fav.empty else pd.Series(dtype=int)
        n_proc = p["numero_processo"].nunique() if not p.empty else 0
        n_fav = fav["numero_processo"].nunique() if not fav.empty else 0
        linhas.append({
            "Posição": int(c["posicao"]),
            "Advogado": c["nome"],
            "OAB(s)": oabs(c["oabs"]),
            "Processos contra as empresas mapeadas": n_proc,
            COL_FAV: n_fav,
            "% transitados contra a empresa": round(100 * n_fav / n_proc, 1) if n_proc else 0,
            "Soma dos valores transitados, atualizada até hoje (R$)": round(float(soma_at), 2),
            "Empresas com que se relaciona (processos)": " · ".join(f"{e}: {_br(v)}" for e, v in por_emp.items()),
            "Empresa principal": por_emp.index[0] if len(por_emp) else "",
            "Carteira levantada contra": ("todas as empresas" if len(cobertura.get(c["chave"], [])) == len(alvos)
                                          else ", ".join(nomes.get(a, a) for a in cobertura.get(c["chave"], [])) +
                                          " (nas demais empresas ele não está entre os maiores; o total é um mínimo)"),
            "Publicações no período (DJEN)": int(c["total_com"] or 0) if pd.notna(c["total_com"]) else "",
            "Por que é advogado do autor": c["motivo"],
            "Entra no top": "Sim" if c["posicao"] <= top else "Não (próximo da lista)",
        })
        lin = {"Posição": int(c["posicao"]), "Advogado": c["nome"]}
        for a in alvos:
            lin[f"{a.nome} · processos"] = int(por_emp.get(a.nome, 0))
            lin[f"{a.nome} · transitados contra a empresa"] = int(fav_emp.get(a.nome, 0))
        lin["Total · processos"] = n_proc
        lin["Total · transitados contra a empresa"] = n_fav
        matriz.append(lin)
    df_top = pd.DataFrame(linhas)
    df_matriz = pd.DataFrame(matriz)

    # 2. processos
    def fmt_proc(p: pd.DataFrame) -> pd.DataFrame:
        if p.empty:
            return pd.DataFrame()
        p = p.copy()
        for col in ("transito", "data_transito", "trecho_transito"):
            if col not in p.columns:
                p[col] = ""
            p[col] = p[col].fillna("")
        p["transito"] = p["transito"].replace("", "Não identificado").replace(
            {"Presumido (baixa/arquivamento definitivo após a decisão)": "Não atestado (só baixa/arquivamento) — não conta",
             "Presumido (cumprimento definitivo de sentença contra a empresa)": "Não atestado (só cumprimento de sentença) — não conta"})
        for col in ("valor_condenacao", "valor_morais", "valor_materiais", "valor_atualizado", "valor_causa"):
            if col not in p.columns:
                p[col] = None
        for col in ("origem_valor", "base_valor", "data_valor", "indice", "juros", "termo_correcao", "termo_juros", "data_atualizacao", "obs_valor", "trecho_valor", "link_valor"):
            if col not in p.columns:
                p[col] = ""
            p[col] = p[col].fillna("")
        p["Posição do advogado"] = p["chave"].map(pos_adv)
        p["Top geral"] = p["chave"].map(lambda k: f"{pos_adv[k]}º" if k in pos_adv and pos_adv[k] <= top else "")
        p["Top da empresa"] = [f"{pos_emp[(k, a)]}º" if (k, a) in pos_emp else "" for k, a in zip(p["chave"], p["alvo_id"])]
        p["Advogado"] = p["chave"].map(nome_adv)
        p["CNJ"] = p["numero_processo"].map(formatar_cnj)
        p["Entra na contagem"] = p.apply(lambda r: "Sim" if r["conta"] == 1 else (
            "Não: a empresa é autora (o advogado defende a outra parte)" if r["polo_empresa"] == "autora"
            else "Não: o texto indica que o advogado representa a empresa"), axis=1)
        p = p.sort_values(["Empresa", "Top da empresa", "Advogado", "fase_n", "data_decisao"], ascending=[True, True, True, False, False])
        return p.rename(columns={
            "tribunal": "Tribunal", "classe": "Classe", "autores": "Autor(es)", "fase": "Fase atual",
            "resultado": "Resultado para o autor", "base": "Base do resultado", "data_decisao": "Data da decisão",
            "confianca": "Confiança", "observacao": "Observação", "trecho": "Trecho da decisão",
            "n_pub": "Publicações", "primeira": "Primeira publicação", "ultima": "Última publicação",
            "link_decisao": "Link da decisão", "link": "Link do processo", "polo_empresa": "Empresa no processo",
            "transito": "Trânsito em julgado", "data_transito": "Data do trânsito (ou do ato que o pressupõe)",
            "trecho_transito": "Trecho do trânsito",
            "origem_valor": "Origem do valor", "valor_causa": "Valor da causa (R$)",
            "valor_condenacao": "Valor da condenação (R$)", "valor_morais": "Danos morais (R$)", "valor_materiais": "Danos materiais (R$)",
            "base_valor": "Decisão que fixou o valor", "data_valor": "Data da decisão do valor", "indice": "Índice de correção (da decisão)",
            "juros": "Juros (da decisão)", "termo_correcao": "Termo inicial da correção", "termo_juros": "Termo inicial dos juros",
            "valor_atualizado": "Valor atualizado (R$)", "data_atualizacao": "Atualizado até", "obs_valor": "Observação sobre o valor",
            "trecho_valor": "Trecho do valor", "link_valor": "Link da decisão do valor",
            "lado_advogado": "Lado do advogado"})[[
                "Empresa", "Top da empresa", "Top geral", "Advogado", "CNJ", "Tribunal", "Classe", "Autor(es)", "Fase atual",
                "Resultado para o autor", "Trânsito em julgado", "Data do trânsito (ou do ato que o pressupõe)",
                "Origem do valor", "Valor da condenação (R$)", "Danos morais (R$)", "Danos materiais (R$)",
                "Decisão que fixou o valor", "Data da decisão do valor",
                "Índice de correção (da decisão)", "Juros (da decisão)", "Termo inicial da correção", "Termo inicial dos juros",
                "Valor atualizado (R$)", "Atualizado até", "Observação sobre o valor", "Trecho do valor", "Link da decisão do valor", "Valor da causa (R$)",
                "Base do resultado", "Data da decisão", "Confiança", "Observação", "Trecho da decisão", "Trecho do trânsito", "Publicações", "Primeira publicação", "Última publicação", "Empresa no processo",
                "Lado do advogado", "Entra na contagem", "Link da decisão", "Link do processo"]]

    top_chaves = set(tops_top["chave"]) if not tops_top.empty else set()
    if not proc.empty:
        sel = proc["chave"].isin(top_chaves) | pd.Series([(k, a) in pos_emp for k, a in zip(proc["chave"], proc["alvo_id"])], index=proc.index)
        p_top = proc[sel]
    else:
        p_top = proc

    # top 3 por empresa
    linhas_emp = []
    cand_idx = cand.set_index("chave") if not cand.empty else cand
    for a in alvos:
        sub = emp_rank[emp_rank["alvo_id"] == a.id].sort_values("posicao") if not emp_rank.empty else emp_rank
        if sub.empty:
            linhas_emp.append({"Empresa": a.nome, "Posição": "", "Advogado": "(sem advogado de autor identificado com segurança)"})
            continue
        for _, r in sub.iterrows():
            c = cand_idx.loc[r["chave"]]
            linhas_emp.append({
                "Empresa": a.nome, "Posição": f"{int(r['posicao'])}º", "Advogado": c["nome"], "OAB(s)": oabs(c["oabs"]),
                "Processos contra a empresa": int(r["processos"]),
                COL_FAV: int(r["favoraveis"]),
                "% transitados contra a empresa": round(100 * r["favoraveis"] / r["processos"], 1) if r["processos"] else 0,
                "Publicações contra a empresa no período (DJEN)": int(r["publicacoes"] or 0),
                "Também no top geral": f"{pos_adv[r['chave']]}º" if pos_adv.get(r["chave"], 99) <= top else "",
                "Por que é advogado do autor": c["motivo"]})
    df_emp = pd.DataFrame(linhas_emp)
    fav = p_top[(p_top["favoravel"] == 1) & (p_top["conta"] == 1) & (p_top["transito"].fillna("") == "Confirmado")] if not p_top.empty else p_top
    df_fav = fmt_proc(fav)
    df_todos = fmt_proc(p_top)

    # 3. candidatos
    if not cand.empty:
        cc = cand.copy()
        cc["OAB(s)"] = cc["oabs"].map(oabs)
        cc["Processos na amostra"] = cc["proc_amostra"].map(
            lambda js: " · ".join(f"{nomes.get(k, k)}: {v}" for k, v in sorted(json.loads(js if isinstance(js, str) and js else "{}").items(), key=lambda x: -x[1])))
        cc["Publicações no período por empresa"] = cc["com_periodo"].map(
            lambda js: " · ".join(f"{nomes.get(k, k)}: {_br(v)}" for k, v in sorted(json.loads(js).items(), key=lambda x: -x[1]) if v) if isinstance(js, str) and js else "")
        cc["Lado"] = cc["lado"].map({"autor": "Advogado de autor", "empresa": "Advogado de empresa (defesa)",
                                     "indefinido": "Indefinido"})
        cc["Conferido pela OAB"] = cc["verificado"].map({1: "Sim", 0: "Não"})
        cc = cc.sort_values(["posicao", "total_com", "n_amostra"], ascending=[True, False, False], na_position="last")
        df_cand = cc.rename(columns={"nome": "Advogado", "n_amostra": "Processos na amostra (total)",
                                     "total_com": "Publicações no período", "posicao": "Posição", "motivo": "Evidência do lado"})[[
            "Posição", "Advogado", "OAB(s)", "Lado", "Conferido pela OAB", "Evidência do lado", "Processos na amostra (total)",
            "Processos na amostra", "Publicações no período", "Publicações no período por empresa"]]
    else:
        df_cand = pd.DataFrame()

    alvos_txt = ", ".join(nomes.get(a, a) for a in json.loads(ex["alvos"]))
    metodo = pd.DataFrame({"Item": [
        "Empresas mapeadas", "Período dos processos", "Gerado em", "Situação", "Fonte",
        "Como os advogados foram ranqueados", "Como se sabe que o advogado é do autor",
        "Quais processos entram", "Fase, resultado e trânsito", "Valor e atualização", "Limitações"], "Descrição": [
        alvos_txt, f"{ex['inicio']} a {ex['fim']} (data das publicações no DJEN)", ex["criada_em"], ex["status"],
        "DJEN — Diário de Justiça Eletrônico Nacional (comunicaapi.pje.jus.br), consulta pública oficial do CNJ.",
        f"Amostra de {params.get('dias_amostra')} dia(s) por empresa nos últimos {params.get('janela_amostra_dias')} dias "
        f"para achar os candidatos; contagem exata das publicações de cada advogado de autor contra cada empresa no período; "
        f"carteira completa dos {params.get('advogados_aprofundar')} mais volumosos no geral e dos "
        f"{params.get('aprofundar_por_empresa', 4)} mais volumosos de cada empresa. Top {top} geral = mais processos distintos "
        f"contra as empresas somadas; top {top} por empresa = mais processos distintos contra aquela empresa.",
        "Pelas publicações endereçadas só a pessoas físicas (autores) × só a empresas, lidas na amostra e nas publicações "
        "da própria OAB do advogado, e pelo texto das decisões que traz 'AUTOR: … ADVOGADO(A): …'. Advogados sem evidência "
        "clara ficam como 'Indefinido' e não entram no ranking.",
        "Processos em que a empresa é ré. Saem os processos em que a empresa é autora (ex.: banco cobrando o cliente do "
        "advogado) e aqueles em que o texto mostra o advogado representando a empresa.",
        "Lidos no texto das publicações: sentença (julgo procedente / parcialmente procedente / improcedente), acórdão "
        "(quem recorreu e se o recurso foi provido), trânsito em julgado, cumprimento de sentença contra a empresa e "
        "alvará/levantamento. 'Favorável' inclui a procedência parcial. Ementas citadas como jurisprudência são ignoradas. "
        "Só entram na lista principal os processos com decisão desfavorável à empresa e TRÂNSITO EM JULGADO ATESTADO numa "
        "publicação: certidão ou certificação do trânsito, 'transitou em julgado', 'transitada em julgado em dd/mm/aaaa', "
        "'tendo em vista o trânsito em julgado' etc. Frases condicionais ('após o trânsito em julgado, arquive-se', "
        "'com o trânsito em julgado, ao arquivo', 'certifique-se o trânsito') NÃO contam. Cumprimento de sentença ou "
        "baixa/arquivamento sem o trânsito atestado ficam marcados como 'Não atestado' e fora da contagem. Para os "
        "processos favoráveis sem o trânsito atestado, a plataforma busca no DJEN todas as publicações do processo.",
        "Valor da condenação: danos morais e materiais fixados no dispositivo da última sentença ou acórdão publicado "
        "(o acórdão que majora/reduz substitui o valor da sentença). Índice, juros e termos iniciais são os escritos na "
        "decisão. Atualização até hoje com as séries oficiais do Banco Central: Tabela Prática do TJSP = INPC até ago/2024 "
        "e IPCA-15 a partir de set/2024 (Lei 14.905/2024); juros de 1% a.m. até 29/08/2024 e taxa legal (Res. CMN "
        "5.171/2024) depois, salvo decisão posterior à lei com outro critério; SELIC engloba correção e juros. Termos sem "
        "data nas publicações (citação, ajuizamento, evento, desembolso) usam a 1ª publicação do processo no DJEN e ficam "
        "marcados como aproximados. Devolução em dobro sem valor fixado não entra. Quando a sentença/acórdão não traz o "
        "valor, a coluna 'Origem do valor' indica a fonte usada, nesta ordem: 1) cumprimento de sentença (intimação "
        "para pagar, cálculos homologados, impugnação julgada) — corrigido e com juros desde a publicação; 2) "
        "levantamento/pagamento (alvará, MLE, depósito; o maior, se houver vários) — sem atualização; 3) acordo "
        "homologado — sem atualização; 4) valor em outra decisão publicada — critério da decisão; 5) valor da causa "
        "(cabeçalho da publicação no DJEN ou consulta pública do TJSP, só para processos com trânsito atestado) — "
        "é o valor PEDIDO, corrigido pela Tabela Prática desde a 1ª publicação, sem juros. Todos entram na soma. "
        "É uma estimativa para triagem, não substitui o cálculo nos autos.",
        "O DJEN só traz o que foi publicado: decisão não publicada no período não aparece. Advogado registrado com outra "
        "grafia ou OAB não listada pode ter publicações fora da contagem. Os resultados são indícios fortes para conferência "
        "— confira o trecho e o link antes de usar."]})
    return {"Top 3 por empresa": df_emp, "Top advogados (geral)": df_top, "Advogados x Empresas": df_matriz, "Transitados contra a empresa": df_fav,
            "Todos os processos (top)": df_todos,
            **({"Todos os processos levantados": fmt_proc(ok)} if completo else {}),
            "Candidatos avaliados": df_cand, "Metodologia": metodo}




LARGAS = ("Trecho da decisão", "Trecho do trânsito", "Trecho da cessão", "O que falta", "Último andamento (resumo)",
          "Valores citados (últimos)", "Trecho do valor", "Polo ativo", "Polo passivo", "Parte contrária", "Por que é advogado do autor", "Evidência do lado", "Descrição",
          "Carteira levantada contra", "Empresas com que se relaciona (processos)")


def gerar_excel(banco: BancoAdv, eid: int, alvos, caminho: str | None = None) -> bytes | None:
    """Excel com pouco uso de memória (xlsxwriter, linha a linha) — aguenta dezenas de milhares de processos."""
    return escrever(tabelas(banco, eid, alvos), caminho)


def escrever(tabs: dict, caminho: str | None = None) -> bytes | None:
    import os
    import tempfile
    destino = caminho or tempfile.mktemp(suffix=".xlsx")
    try:
        import xlsxwriter  # noqa: F401
    except ImportError:  # sem o pacote: openpyxl em modo de escrita contínua (também leve)
        _excel_openpyxl(tabs, destino)
        if caminho:
            return None
        with open(destino, "rb") as fh:
            dados = fh.read()
        os.remove(destino)
        return dados
    with pd.ExcelWriter(destino, engine="xlsxwriter",
                        engine_kwargs={"options": {"constant_memory": True, "strings_to_urls": False,
                                                   "tmpdir": tempfile.gettempdir()}}) as xw:
        wb = xw.book
        f_cab = wb.add_format({"bold": True, "bg_color": "#DDEBF7", "text_wrap": True, "valign": "top", "border": 1})
        f_top = wb.add_format({"bold": True, "bg_color": "#FFF2CC"})
        f_verde = wb.add_format({"bg_color": "#C6E0B4"})
        f_wrap = wb.add_format({"text_wrap": True, "valign": "top"})
        f_link = wb.add_format({"font_color": "#0563C1", "underline": 1})
        for nome, df in tabs.items():
            df = _limpar(df) if not df.empty else pd.DataFrame({"": ["Sem dados nesta etapa."]})
            ws = wb.add_worksheet(nome[:31])
            cols = list(df.columns)
            for j, col in enumerate(cols):
                ws.write(0, j, str(col), f_cab)
                ws.set_column(j, j, 90 if col in LARGAS else min(max(len(str(col)) * 0.75, 12), 45))
            ws.set_row(0, 45)
            j_res = cols.index("Resultado para o autor") if "Resultado para o autor" in cols else None
            j_top = cols.index("Entra no top") if "Entra no top" in cols else None
            j_sit = cols.index("Situação") if "Situação" in cols else None
            emp_ant, faixa = None, False
            for i, row in enumerate(df.itertuples(index=False), 1):
                destaque = None
                if nome == "Top 3 por empresa":
                    if row[0] != emp_ant:
                        emp_ant, faixa = row[0], not faixa
                    destaque = f_top if faixa else None
                elif j_top is not None and row[j_top] == "Sim":
                    destaque = f_top
                elif j_sit is not None and row[j_sit] == "Atende a todos os critérios":
                    destaque = f_top
                for j, v in enumerate(row):
                    if v is None or (isinstance(v, float) and pd.isna(v)):
                        continue
                    v = v.item() if hasattr(v, "item") else v
                    if isinstance(v, str) and v.startswith("http"):
                        if len(v) < 2000:
                            ws.write_url(i, j, v, f_link, string="abrir")
                        else:
                            ws.write_string(i, j, v)
                    elif j == j_res and str(v).startswith(("Favorável", "Parcialmente")):
                        ws.write(i, j, v, f_verde)
                    elif destaque is not None and j < 4:
                        ws.write(i, j, v, destaque)
                    elif cols[j] in LARGAS:
                        ws.write(i, j, v, f_wrap)
                    else:
                        ws.write(i, j, v)
            ws.freeze_panes(1, 0 if nome == "Metodologia" else 2)
            if len(df) and nome != "Metodologia":
                ws.autofilter(0, 0, len(df), len(cols) - 1)
    if caminho:
        return None
    with open(destino, "rb") as fh:
        dados = fh.read()
    os.remove(destino)
    return dados


def _excel_openpyxl(tabs: dict, destino: str) -> None:
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook(write_only=True)
    cab_fill, cab_font = PatternFill("solid", fgColor="DDEBF7"), Font(bold=True)
    verde = PatternFill("solid", fgColor="C6E0B4")
    for nome, df in tabs.items():
        df = _limpar(df) if not df.empty else pd.DataFrame({"": ["Sem dados nesta etapa."]})
        ws = wb.create_sheet(nome[:31])
        cols = list(df.columns)
        for j, col in enumerate(cols):
            from openpyxl.utils import get_column_letter
            ws.column_dimensions[get_column_letter(j + 1)].width = 90 if col in LARGAS else min(max(len(str(col)) * 0.75, 12), 45)
        ws.freeze_panes = "C2" if nome != "Metodologia" else "A2"
        cab = []
        for col in cols:
            c = WriteOnlyCell(ws, value=str(col))
            c.fill, c.font, c.alignment = cab_fill, cab_font, Alignment(wrap_text=True, vertical="top")
            cab.append(c)
        ws.append(cab)
        j_res = cols.index("Resultado para o autor") if "Resultado para o autor" in cols else None
        for row in df.itertuples(index=False):
            linha = []
            for j, v in enumerate(row):
                if v is None or (isinstance(v, float) and pd.isna(v)):
                    linha.append(None)
                    continue
                v = v.item() if hasattr(v, "item") else v
                c = WriteOnlyCell(ws, value=v)
                if j == j_res and str(v).startswith(("Favorável", "Parcialmente")):
                    c.fill = verde
                linha.append(c)
            ws.append(linha)
        if len(df) and nome != "Metodologia":
            from openpyxl.utils import get_column_letter
            ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{len(df) + 1}"
    wb.save(destino)
