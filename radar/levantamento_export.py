"""Excel do levantamento de créditos: Resultado (provado), Revisar (dúvida, com o motivo), Resumo e Critérios."""
from __future__ import annotations

import io
import json
import re
from datetime import date

import pandas as pd

from .levantamento import TRIBUNAL_TR, BancoLev

COLUNAS = [
    ("empresa", "Empresa ré"), ("numero", "Número do Processo"), ("principal", "Processo principal (se for cumprimento)"),
    ("tribunal", "Tribunal"), ("partes", "Nomes das Partes"), ("cpf", "CPF do Autor"),
    ("advogado", "Advogado do Autor (nome e OAB)"), ("valor_condenacao", "Último Valor de Condenação (R$)"),
    ("origem_valor", "Peça e data do valor"), ("criterio", "Critério de Atualização"),
    ("valor_atualizado", "Valor Atualizado (R$)"), ("data_atualizacao", "Atualizado até"), ("tipo_acao", "Tipo de Ação"),
    ("fase", "Fase do Processo"), ("data_fase", "Data da publicação que comprova a fase"), ("fonte_fase", "Fonte da fase"),
    ("trecho_fase", "Trecho que comprova a fase"), ("link", "Link"), ("obs_valor", "Observações do valor"),
    ("datajud", "Fontes consultadas"), ("arquivo_autos", "Arquivo dos autos (no seu computador)"),
]


def _linhas(banco: BancoLev, eid: int, status: str, nomes: dict) -> list[dict]:
    out = []
    for r in banco.con.execute("SELECT * FROM lev_proc WHERE exec_id=? AND status=? ORDER BY alvo_id, numero", (eid, status)):
        d = json.loads(r["dados"] or "{}")
        if not d:
            continue
        d["partes"] = f"Autor(es): {d.get('autores', '')} | Réu: {d.get('reu', '')}"
        d["empresa"] = nomes.get(r["alvo_id"], r["alvo_id"])
        d["motivo"] = r["motivo"]
        out.append(d)
    return out


_PECA_NAO_DECISORIA = re.compile(r"pedido|peti[cç][aã]o|planilha|c[aá]lculo|guia|alvar[aá]|manifesta[cç][aã]o|embargos|mandado|of[ií]cio|certid[aã]o", re.I)


def _vazio(v) -> bool:
    return v is None or (isinstance(v, float) and v != v) or str(v).strip() in ("", "nan", "None")


def validar_resultado(d: dict) -> list[str]:
    """Última barreira antes do 'Resultado' (exigência: 100% de certeza). Devolve os problemas; vazio = pode ficar."""
    prob = []
    if _vazio(d.get("valor_condenacao")):
        prob.append("valor da condenação não identificado nos autos")
    if _vazio(d.get("valor_atualizado")):
        prob.append("valor atualizado não pôde ser calculado (falta data ou valor seguro)")
    org = str(d.get("origem_valor") or "")
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})\s*$", org)
    if _vazio(d.get("valor_condenacao")) is False:
        if not m:
            prob.append("data da peça do valor não identificada")
        elif not (2005 <= int(m.group(1)) <= date.today().year):
            prob.append(f"data da peça do valor implausível ({m.group(0).strip()}) — provável erro de leitura")
        tit = org.split("—", 1)[1] if "—" in org else ""
        if _PECA_NAO_DECISORIA.search(tit):
            prob.append("o valor veio de peça que não é sentença/acórdão (petição, pedido, planilha, guia etc.)")
    oabs = re.findall(r"OAB\s*(\d+/[A-Z]{2})", str(d.get("advogado") or ""))
    if len(oabs) != len(set(oabs)):
        prob.append("a mesma OAB aparece para advogados diferentes (leitura da OAB não confiável)")
    return prob


def _arquivo_local(d: dict) -> None:
    a = str(d.get("arquivo_autos") or "")
    if a:
        d["arquivo_autos"] = "dados\\autos_levantamento\\" + re.split(r"[\\/]", a)[-1]


CHANCES = ["Certeza", "Alta", "Média", "Baixa"]

_BAIXA = ("a capa dos autos mostra", "indício de quitação")
_FRACA = ("autos não lidos", "os autos não puderam ser lidos", "não foi possível confirmar que a ação é indenizatória",
          "sem certidão/movimento de trânsito nos autos", "mais de um cpf", "cpfs diferentes", "mesma oab",
          "resultado (condenação) não ficou claro", "sinais de cumprimento provisório e definitivo", "provisório e definitivo")


def chance(status: str, motivo: str) -> str:
    """Chance de o processo ser um crédito válido (indenizatória + fase comprovada):
    Certeza = passou em todas as travas; Alta = fase comprovada nos autos e só faltam detalhes (valor, data, OAB…);
    Média = há indício forte no DJEN, mas os autos não confirmam a fase ou a natureza; Baixa = sinais de encerramento/quitação."""
    if status == "aprovado":
        return "Certeza"
    m = (motivo or "").lower()
    if any(t in m for t in _BAIXA):
        return "Baixa"
    if any(t in m for t in _FRACA):
        return "Média"
    return "Alta"


_TR_CNJ = {t: "8" + c for t, c in TRIBUNAL_TR.items()}   # J.TR do número CNJ (dígitos 14 a 16)


def _do_tribunal(numero: str, tribunais) -> bool:
    if not tribunais:
        return True
    d = re.sub(r"\D", "", numero or "")
    return any(_TR_CNJ.get(t.upper()) == d[13:16] for t in tribunais)


def tabelas(banco: BancoLev, eid: int, alvos, tribunais=None, com_motivo: bool = True, numeros: set | None = None) -> dict[str, pd.DataFrame]:
    if tribunais is None:   # padrão: os tribunais escolhidos no levantamento (TJSP, se nada foi marcado)
        try:
            tribunais = json.loads(banco.execucao(eid)["params"] or "{}").get("autos_tribunais", ["TJSP"])
        except Exception:  # noqa: BLE001
            tribunais = ["TJSP"]
    nomes = {a.id: a.nome for a in alvos}
    cols = [c for c, _ in COLUNAS]
    rot = dict(COLUNAS)
    dig = (lambda n: re.sub(r"\D", "", str(n or "")))
    na_lista = (lambda d: numeros is None or dig(d.get("numero")) in numeros)   # numeros = só dígitos (planilha de um ciclo)
    res_bruto = [d for d in _linhas(banco, eid, "aprovado", nomes) if _do_tribunal(d.get("numero"), tribunais) and na_lista(d)]
    rev = [d for d in _linhas(banco, eid, "revisar", nomes) if _do_tribunal(d.get("numero"), tribunais) and na_lista(d)]
    res = []
    for d in res_bruto:
        prob = [] if d.get("transito_forte") else validar_resultado(d)
        if prob:
            d["motivo"] = "validação final: " + "; ".join(prob)
            rev.append(d)
        else:
            res.append(d)
    for d in res:
        d["chance"], d["ressalvas"] = "Certeza", d.get("alertas", "")
    for d in rev:
        d["chance"], d["ressalvas"] = chance("revisar", d.get("motivo", "")), d.get("motivo", "")
    for d in res + rev:
        _arquivo_local(d)
    df_res = pd.DataFrame(res, columns=cols).rename(columns=rot)
    df_rev = pd.DataFrame(rev, columns=["motivo", *cols]).rename(columns={**rot, "motivo": "Motivo da revisão"})
    filtro = " AND (" + " OR ".join(f"substr(numero,14,3)='{_TR_CNJ[t.upper()]}'" for t in tribunais if t.upper() in _TR_CNJ) + ")" if tribunais else ""
    if numeros is None:
        cont = pd.DataFrame(list(banco.con.execute(
            "SELECT alvo_id, status, COUNT(*) n FROM lev_proc WHERE exec_id=?" + filtro + " GROUP BY alvo_id, status", (eid,))), columns=["alvo", "status", "n"])
    else:
        brutos = pd.DataFrame([(r[0], r[1]) for r in banco.con.execute("SELECT alvo_id, status, numero FROM lev_proc WHERE exec_id=?" + filtro, (eid,))
                               if dig(r[2]) in numeros], columns=["alvo", "status"])
        cont = brutos.groupby(["alvo", "status"]).size().reset_index(name="n") if len(brutos) else pd.DataFrame(columns=["alvo", "status", "n"])
    if len(cont):
        cont["alvo"] = cont["alvo"].map(lambda x: nomes.get(x, x))
        resumo = cont.pivot_table(index="alvo", columns="status", values="n", fill_value=0).reset_index()
        resumo.columns.name = None
        resumo = resumo.rename(columns={"alvo": "Empresa", "aprovado": "No resultado", "revisar": "Para revisar", "descartado": "Descartados"})
    else:
        resumo = pd.DataFrame(columns=["Empresa", "No resultado", "Para revisar", "Descartados"])
    if len(resumo) and len(res_bruto) != len(res):   # itens movidos para Revisar pela validação final
        mv = len(res_bruto) - len(res)
        if "No resultado" in resumo.columns and len(resumo) == 1:
            resumo.loc[:, "No resultado"] = resumo["No resultado"] - mv
            resumo.loc[:, "Para revisar"] = resumo["Para revisar"] + mv
    if len(df_res):
        fases = df_res.groupby(["Empresa ré", "Fase do Processo"]).size().reset_index(name="Processos")
    else:
        fases = pd.DataFrame(columns=["Empresa ré", "Fase do Processo", "Processos"])
    criterios = pd.DataFrame({"Critério": [
        "Escopo", "Fase aceita", "Trânsito em julgado", "Cumprimento de sentença", "Provisório x definitivo", "Tipo de ação",
        "CPF do autor", "Advogado do autor", "Valor e atualização", "O que vai para 'Revisar'", "Fontes"],
        "Como foi aplicado": [
        "Somente ações indenizatórias contra as empresas listadas (como réis).",
        "Apenas: trânsito em julgado certificado; ou cumprimento de sentença provisório; ou cumprimento de sentença definitivo.",
        "A publicação do DJEN precisa atestar o trânsito (certidão, 'transitou em julgado em…'); frases condicionais não contam. "
        "Também vale o movimento de trânsito em julgado registrado no DataJud (a coluna 'Fonte da fase' diz qual).",
        "Pela classe processual oficial (DataJud ou DJEN): 'Cumprimento de Sentença' ou 'Cumprimento Provisório de Sentença'. "
        "Palavras soltas no texto (ex.: Sisbajud) não bastam.",
        "Provisório = classe 'Cumprimento Provisório de Sentença'. Definitivo = classe 'Cumprimento de Sentença'. "
        "Se houver sinais dos dois ou trânsito certificado depois do provisório, o processo vai para Revisar.",
        "Indenizatória quando o DataJud traz assunto de indenização/dano moral/material, ou a sentença/acórdão fixa danos morais ou materiais.",
        "Só quando o CPF aparece (válido) ao lado do nome do autor nas publicações do DJEN. Caso contrário a célula diz que depende dos autos.",
        "Advogado cujo lado (autor) foi confirmado pelo texto da decisão, pelos destinatários da intimação ou pelo perfil já apurado.",
        "Último valor de condenação nas decisões publicadas; atualização pelo índice, juros e termos da própria decisão "
        "(índices oficiais do Banco Central). Sem decisão com valor, o campo fica vazio e a observação explica.",
        "Dúvida sobre a empresa ser ré, sobre o trânsito, sobre provisório/definitivo, sobre ser indenizatória, ou indício de quitação.",
        "DJEN (publicações) e DataJud (classe, assuntos e movimentos). Os resultados indicam; a leitura dos autos confirma."]})
    todos = pd.DataFrame(res + rev, columns=["chance", "ressalvas", *cols]).rename(columns={**rot, "chance": "Chance", "ressalvas": "O que falta confirmar"})
    if len(todos):
        todos["_o"] = todos["Chance"].map(CHANCES.index)
        todos = todos.sort_values(["_o", "Empresa ré", "Número do Processo"]).drop(columns="_o")
    por_chance = (todos.groupby(["Empresa ré", "Chance"]).size().unstack(fill_value=0).reindex(columns=CHANCES, fill_value=0).reset_index()
                  if len(todos) else pd.DataFrame(columns=["Empresa ré", *CHANCES]))
    criterios = pd.concat([criterios, pd.DataFrame({"Critério": ["Chance: Certeza", "Chance: Alta", "Chance: Média", "Chance: Baixa"],
        "Como foi aplicado": [
        "Passou em todas as travas: indenizatória, fase comprovada nos autos, valor em sentença/acórdão, atualização calculada, CPF e advogado do autor.",
        "Fase (trânsito ou cumprimento) comprovada pelos autos e natureza indenizatória confirmada; falta só algum detalhe (valor, data, OAB, atualização). Vale conferir.",
        "O DJEN indica trânsito ou cumprimento, mas os autos não foram lidos (ou não confirmam a fase, a natureza ou o trânsito). Precisa de conferência.",
        "Sinais de que o crédito já foi pago ou encerrado (capa 'Extinto/Cancelado', indício de quitação). Provavelmente sem valor a receber."]})], ignore_index=True)
    if not com_motivo:
        todos = todos.drop(columns=["O que falta confirmar"], errors="ignore")
        df_rev = df_rev.drop(columns=["Motivo da revisão"], errors="ignore")
    return {"Todos por chance": todos, "Resumo por chance": por_chance, "Resultado": df_res, "Revisar": df_rev, "Resumo": resumo, "Fases por empresa": fases, "Critérios": criterios}


def _largura(col) -> int:
    """Largura da coluna pelo tamanho típico do conteúdo (tolerante a vazio/NaN)."""
    try:
        q = col.astype(str).str.len().quantile(0.9)
        return 16 if q != q else min(60, max(12, int(q) + 2))   # q != q: NaN
    except Exception:  # noqa: BLE001
        return 16


def gerar_excel(banco: BancoLev, eid: int, alvos, tribunais=None, com_motivo: bool = True, numeros: set | None = None) -> bytes:
    tabs = tabelas(banco, eid, alvos, tribunais, com_motivo, numeros)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="xlsxwriter") as w:
        wb = w.book
        cab = wb.add_format({"bold": True, "bg_color": "#1F3A5F", "font_color": "#FFFFFF", "text_wrap": True, "valign": "top"})
        brl = wb.add_format({"num_format": "R$ #,##0.00"})
        quebra = wb.add_format({"text_wrap": True, "valign": "top"})
        for nome, df in tabs.items():
            df.to_excel(w, sheet_name=nome, index=False)
            ws = w.sheets[nome]
            for i, c in enumerate(df.columns):
                ws.write(0, i, c, cab)
                larg = _largura(df.iloc[:, i])
                fmt = brl if "(R$)" in c else (quebra if larg >= 40 else None)
                ws.set_column(i, i, larg, fmt)
            ws.freeze_panes(1, 3 if nome == "Todos por chance" else 2 if nome in ("Resultado", "Revisar") else 0)
            if len(df):
                ws.autofilter(0, 0, len(df), len(df.columns) - 1)
        w.sheets["Critérios"].set_column(0, 0, 28)
        w.sheets["Critérios"].set_column(1, 1, 120, quebra)
    return buf.getvalue()


def nome_arquivo(eid: int) -> str:
    return f"Levantamento de creditos {eid} - {date.today():%d-%m-%Y}.xlsx"
