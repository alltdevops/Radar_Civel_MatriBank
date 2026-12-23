"""Exportação para Excel no formato de revisão (abas Processos, Evidências, Busca)."""
from __future__ import annotations

import json
from io import BytesIO

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .db import Banco
from .texto import formatar_cnj

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

LIMITE_CELULA = 32000  # o Excel aceita até 32.767 caracteres por célula


def _limpar_celula(v):
    """Remove caracteres de controle que o Excel recusa (vêm de alguns tribunais) e corta textos enormes."""
    if isinstance(v, str):
        v = ILLEGAL_CHARACTERS_RE.sub(" ", v)
        if len(v) > LIMITE_CELULA:
            v = v[:LIMITE_CELULA] + " …[cortado]"
    return v


def _limpar(df: pd.DataFrame) -> pd.DataFrame:
    """Aplica _limpar_celula em todas as células (vale para qualquer tipo de coluna de texto)."""
    df = df.copy()
    for c in df.columns:
        df[c] = df[c].map(_limpar_celula).astype(object)
    df.columns = [_limpar_celula(str(c)) for c in df.columns]
    return df


ORDEM = {"Indício fortíssimo": 0, "Indício forte": 1, "Indício moderado": 2, "Indício fraco": 3}


def tabela_processos(banco: Banco, busca_id: int) -> pd.DataFrame:
    df = pd.read_sql_query("SELECT * FROM processos WHERE busca_id=?", banco.con, params=(busca_id,))
    if df.empty:
        return df
    df["CNJ"] = df["numero_processo"].map(formatar_cnj)
    df["_ord"] = df["classificacao"].map(lambda c: ORDEM.get(c, 9))
    df = df.sort_values(["_ord", "pontos"], ascending=[True, False])
    return df.rename(columns={
        "tribunal": "Tribunal", "classe": "Classe processual", "orgao": "Órgão",
        "polo_ativo": "Polo ativo", "polo_passivo": "Polo passivo",
        "primeira_data": "Primeira comunicação", "ultima_data": "Última comunicação",
        "n_comunicacoes": "Comunicações", "pontos": "Pontos", "classificacao": "Indício de cessão",
        "categoria": "Categoria", "termos": "Termos", "motivo": "Motivo da classificação",
        "melhor_trecho": "Melhor trecho", "link": "Link", "revisao": "Revisão",
        "motivo_revisao": "Motivo da revisão",
    })[["CNJ", "Tribunal", "Classe processual", "Órgão", "Polo ativo", "Polo passivo",
        "Primeira comunicação", "Última comunicação", "Comunicações", "Pontos", "Indício de cessão",
        "Categoria", "Motivo da classificação", "Termos", "Melhor trecho", "Revisão",
        "Motivo da revisão", "Link", "numero_processo"]]


def gerar_excel(banco: Banco, busca_id: int) -> bytes:
    b = banco.busca(busca_id)
    proc = tabela_processos(banco, busca_id).drop(columns=["numero_processo"], errors="ignore")
    ev = pd.read_sql_query(
        "SELECT numero_processo, data, tipo_documento, grupo, termo, peso, trecho, link FROM evidencias"
        " WHERE busca_id=? ORDER BY numero_processo, data", banco.con, params=(busca_id,))
    ev.insert(0, "CNJ", ev.pop("numero_processo").map(formatar_cnj))
    ev.columns = ["CNJ", "Data", "Tipo de documento", "Grupo", "Termo", "Peso", "Trecho", "Link"]
    meta = pd.DataFrame({
        "Campo": ["Ré-alvo", "CNPJ", "Nomes pesquisados", "Período", "Tribunais", "Versão das regras",
                  "Criada em", "Status", "Resumo"],
        "Valor": [b["alvo"], b["cnpj"], ", ".join(json.loads(b["nomes"] or "[]")),
                  f"{b['inicio']} a {b['fim']}", b["tribunais"] or "todos", b["versao_regras"],
                  b["criada_em"], b["status"], b["observacao"]],
    })
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        _limpar(proc).to_excel(xw, sheet_name="Processos", index=False)
        _limpar(ev).to_excel(xw, sheet_name="Evidências", index=False)
        _limpar(meta).to_excel(xw, sheet_name="Busca", index=False)
        larguras = {"Processos": {"CNJ": 27, "Polo ativo": 40, "Polo passivo": 35, "Motivo da classificação": 55,
                                  "Termos": 35, "Melhor trecho": 80, "Link": 40},
                    "Evidências": {"CNJ": 27, "Trecho": 100, "Link": 40, "Grupo": 28},
                    "Busca": {"Campo": 22, "Valor": 90}}
        cores = {"Indício fortíssimo": "E06666", "Indício forte": "F8CBAD", "Indício moderado": "FFE699", "Indício fraco": "DDEBF7"}
        for nome, ws in xw.sheets.items():
            ws.freeze_panes = "B2"
            for cel in ws[1]:
                cel.font = Font(bold=True, color="FFFFFF")
                cel.fill = PatternFill("solid", fgColor="1F3864")
                cel.alignment = Alignment(wrap_text=True, vertical="center")
            for j, cel in enumerate(ws[1], 1):
                ws.column_dimensions[get_column_letter(j)].width = larguras.get(nome, {}).get(cel.value, 16)
            if nome == "Processos" and ws.max_row > 1:
                ws.auto_filter.ref = ws.dimensions
                col_ind = [c.value for c in ws[1]].index("Indício de cessão") + 1
                for row in ws.iter_rows(min_row=2):
                    cor = cores.get(row[col_ind - 1].value)
                    if cor:
                        row[col_ind - 1].fill = PatternFill("solid", fgColor=cor)
    return buf.getvalue()


def gerar_excel_consolidado(banco: Banco, ids_buscas: list[int],
                            faixas: tuple[str, ...] = ("Indício fortíssimo", "Indício forte")) -> bytes:
    """Uma aba só, com os processos das faixas pedidas de várias buscas (uma por ré)."""
    partes = []
    for bid in ids_buscas:
        df = tabela_processos(banco, bid)
        if df.empty:
            continue
        df = df[df["Indício de cessão"].isin(faixas)].copy()
        df.insert(0, "Ré", banco.busca(bid)["alvo"])
        partes.append(df.drop(columns=["numero_processo"]))
    tabela = pd.concat(partes) if partes else pd.DataFrame(columns=["Ré", "CNJ", "Indício de cessão"])
    if not tabela.empty:
        tabela["_o"] = tabela["Indício de cessão"].map(lambda c: ORDEM.get(c, 9))
        tabela = tabela.sort_values(["_o", "Pontos"], ascending=[True, False]).drop(columns="_o")
    resumo = tabela.groupby(["Ré", "Indício de cessão"]).size().unstack(fill_value=0).reset_index() \
        if not tabela.empty else pd.DataFrame({"Ré": []})
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        _limpar(resumo).to_excel(xw, sheet_name="Resumo por ré", index=False)
        _limpar(tabela).to_excel(xw, sheet_name="Processos", index=False)
        for ws in xw.sheets.values():
            ws.freeze_panes = "B2"
            for cel in ws[1]:
                cel.font = Font(bold=True, color="FFFFFF")
                cel.fill = PatternFill("solid", fgColor="1F3864")
            for j, cel in enumerate(ws[1], 1):
                ws.column_dimensions[get_column_letter(j)].width = {"Ré": 26, "CNJ": 27, "Polo ativo": 40,
                    "Motivo da classificação": 60, "Melhor trecho": 80}.get(cel.value, 16)
            if ws.max_row > 1:
                ws.auto_filter.ref = ws.dimensions
    return buf.getvalue()
