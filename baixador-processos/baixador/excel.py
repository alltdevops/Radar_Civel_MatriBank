"""Gera a planilha Excel dos processos lidos."""
from __future__ import annotations

import io
import json
import re
from collections import Counter
from datetime import date

import xlsxwriter

from . import lote as LT
from .extrator import brl


def data_br(s) -> str:
    s = str(s or "")
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
    m = re.match(r"(\d{4})-(\d{2})$", s)
    return f"{m.group(2)}/{m.group(1)}" if m else s


def _lista(x) -> str:
    return "; ".join(str(i) for i in x if i) if isinstance(x, (list, tuple)) else str(x or "")


def _cpf_fmt(c) -> str:
    if isinstance(c, dict):
        d = re.sub(r"\D", "", str(c.get("cpf", "")))
        base = f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}" if len(d) == 11 else str(c.get("cpf", ""))
        return f"{base} ({c['nome']})" if c.get("nome") else base
    d = re.sub(r"\D", "", str(c))
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}" if len(d) == 11 else str(c)


COLUNAS = [  # (título, largura, tipo, função)
    ("Nº do processo", 27, "t", lambda f, r: r["numero"]),
    ("Origem", 16, "t", lambda f, r: "Planilha" if r["origem"] == "planilha" else r["origem"].capitalize()),
    ("Tribunal", 9, "t", lambda f, r: f.get("tribunal") or r["tribunal"]),
    ("Sistema", 8, "t", lambda f, r: f.get("sistema") or r["sistema"]),
    ("Foro / comarca", 22, "t", lambda f, r: f.get("foro", "")),
    ("Vara / órgão julgador", 26, "t", lambda f, r: f.get("vara", "")),
    ("Classe", 26, "t", lambda f, r: f.get("classe", "")),
    ("Tipo de ação (natureza)", 28, "t", lambda f, r: f.get("natureza", "")),
    ("Assunto", 32, "t", lambda f, r: f.get("assunto", "")),
    ("Fase", 18, "t", lambda f, r: f.get("fase", "")),
    ("Situação", 14, "t", lambda f, r: f.get("situacao", "")),
    ("Motivo da situação", 38, "t", lambda f, r: f.get("motivo_situacao", "")),
    ("Trânsito em julgado", 26, "t", lambda f, r: f.get("transito", "")),
    ("Data do trânsito", 12, "t", lambda f, r: data_br(f.get("transito_data"))),
    ("Peça do trânsito", 22, "t", lambda f, r: f.get("transito_peca", "")),
    ("Pág. (trânsito)", 8, "t", lambda f, r: f.get("transito_pagina", "")),
    ("Baixa / arquivamento definitivo", 26, "t", lambda f, r: f.get("baixa", "")),
    ("Data da baixa", 12, "t", lambda f, r: data_br(f.get("baixa_data"))),
    ("Peça da baixa", 22, "t", lambda f, r: f.get("baixa_peca", "")),
    ("Pág. (baixa)", 8, "t", lambda f, r: f.get("baixa_pagina", "")),
    ("Última movimentação", 40, "t", lambda f, r: f.get("ultima_movimentacao", "")),
    ("Valor da causa", 16, "m", lambda f, r: f.get("valor_causa")),
    ("ÚLTIMO VALOR ATUALIZADO NOS AUTOS", 20, "m", lambda f, r: f.get("valor_atualizado")),
    ("Data de referência do valor", 14, "t", lambda f, r: data_br(f.get("valor_atualizado_data"))),
    ("Quem indicou o valor", 20, "t", lambda f, r: f.get("valor_atualizado_quem", "")),
    ("Peça do valor", 24, "t", lambda f, r: f.get("valor_atualizado_peca", "")),
    ("Pág. (valor)", 8, "t", lambda f, r: f.get("valor_atualizado_pagina", "")),
    ("Origem do valor", 34, "t", lambda f, r: f.get("valor_atualizado_origem", "")),
    ("Valor fixado pelo juízo (última decisão)", 20, "m", lambda f, r: f.get("valor_fixado")),
    ("Data (fixado)", 12, "t", lambda f, r: data_br(f.get("valor_fixado_data"))),
    ("Peça / pág. (fixado)", 24, "t", lambda f, r: (f.get("valor_fixado_peca", "") + (f" · pág. {f['valor_fixado_pagina']}" if f.get("valor_fixado_pagina") else "")).strip()),
    ("Último depósito / penhora / bloqueio", 20, "m", lambda f, r: f.get("ultimo_deposito")),
    ("Data (depósito)", 12, "t", lambda f, r: data_br(f.get("ultimo_deposito_data"))),
    ("Último levantamento / alvará", 20, "m", lambda f, r: f.get("ultimo_levantamento")),
    ("Data (levantamento)", 12, "t", lambda f, r: data_br(f.get("ultimo_levantamento_data"))),
    ("Condenação na decisão (nominal)", 18, "m", lambda f, r: (f.get("calc") or {}).get("valor_condenacao")),
    ("Condenação atualizada até hoje (calculada)", 20, "m", lambda f, r: (f.get("calc") or {}).get("valor_atualizado")),
    ("Critério da atualização", 40, "t", lambda f, r: (f.get("calc") or {}).get("indice", "")),
    ("Observação do cálculo", 40, "t", lambda f, r: (f.get("calc") or {}).get("obs_valor", "")),
    ("Autor(es) / exequente(s)", 32, "t", lambda f, r: _lista(f.get("autores"))),
    ("CPF do autor (nos autos)", 18, "t", lambda f, r: _lista([_cpf_fmt(c) for c in (f.get("cpfs") or [])][:3])),
    ("Advogado(s) do autor", 40, "t", lambda f, r: _lista(f.get("advogados_oab") or f.get("adv_autor"))),
    ("Réu(s) / executado(s)", 32, "t", lambda f, r: _lista(f.get("reus"))),
    ("Advogado(s) do réu", 32, "t", lambda f, r: _lista(f.get("adv_reu"))),
    ("Processo principal", 27, "t", lambda f, r: _principal(f)),
    ("Páginas dos autos", 9, "n", lambda f, r: f.get("paginas")),
    ("Status da coleta", 18, "t", lambda f, r: r["status"]),
    ("Observação", 40, "t", lambda f, r: r["erro"]),
]


def _principal(f):
    p = re.sub(r"\D", "", f.get("principal") or "")
    return f"{p[:7]}-{p[7:9]}.{p[9:13]}.{p[13]}.{p[14:16]}.{p[16:]}" if len(p) == 20 else ""


def gerar(con, lid: int) -> bytes:
    rows = LT.itens(con, lid)
    colunas_extra = json.loads(con.execute("SELECT colunas FROM lote WHERE id=?", (lid,)).fetchone()[0] or "[]")
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    F = {
        "h": wb.add_format({"bold": True, "bg_color": "#1F3A5F", "font_color": "white", "text_wrap": True, "valign": "vcenter", "border": 1, "font_name": "Arial", "font_size": 10}),
        "hd": wb.add_format({"bold": True, "bg_color": "#8A5A00", "font_color": "white", "text_wrap": True, "valign": "vcenter", "border": 1, "font_name": "Arial", "font_size": 10}),
        "t": wb.add_format({"text_wrap": True, "valign": "top", "font_name": "Arial", "font_size": 9}),
        "m": wb.add_format({"num_format": "R$ #,##0.00", "valign": "top", "font_name": "Arial", "font_size": 9}),
        "n": wb.add_format({"num_format": "0", "valign": "top", "font_name": "Arial", "font_size": 9}),
        "mb": wb.add_format({"num_format": "R$ #,##0.00", "valign": "top", "bold": True, "bg_color": "#FFF2CC", "font_name": "Arial", "font_size": 9}),
        "ok": wb.add_format({"bg_color": "#C6EFCE", "font_name": "Arial", "font_size": 9, "valign": "top"}),
        "enc": wb.add_format({"bg_color": "#D9D9D9", "font_name": "Arial", "font_size": 9, "valign": "top"}),
        "prov": wb.add_format({"bg_color": "#FFEB9C", "font_name": "Arial", "font_size": 9, "valign": "top"}),
        "b": wb.add_format({"bold": True, "font_name": "Arial"}),
        "p": wb.add_format({"font_name": "Arial", "text_wrap": True, "valign": "top"}),
    }
    # ------------------------------------------------------------ Processos
    ws = wb.add_worksheet("Processos")
    cols = COLUNAS
    for j, (tit, larg, _, _) in enumerate(cols):
        ws.write(0, j, tit, F["hd"] if "ÚLTIMO VALOR" in tit else F["h"])
        ws.set_column(j, j, larg)
    for k, c in enumerate(colunas_extra):
        ws.write(0, len(cols) + k, f"Planilha original: {c}", F["h"])
        ws.set_column(len(cols) + k, len(cols) + k, 22)
    ws.set_row(0, 48)
    feitos = [r for r in rows]
    for i, r in enumerate(feitos, 1):
        f = json.loads(r["final"] or r["resultado"] or "{}") if (r["final"] or r["resultado"]) else {}
        extra = json.loads(r["extra"] or "{}")
        for j, (tit, _, tipo, fn) in enumerate(cols):
            try:
                v = fn(f, r)
            except Exception:  # noqa: BLE001
                v = ""
            if tipo == "m":
                if v in (None, ""):
                    ws.write_blank(i, j, None, F["m"])
                else:
                    ws.write_number(i, j, float(v), F["mb"] if "ÚLTIMO VALOR" in tit else F["m"])
            elif tipo == "n":
                ws.write(i, j, v if v not in (None, "") else "", F["n"])
            else:
                fmt = F["t"]
                if tit == "Situação":
                    fmt = F["ok"] if v == "Ativo" else F["enc"] if v == "Encerrado" else F["prov"] if v else F["t"]
                elif tit in ("Trânsito em julgado", "Baixa / arquivamento definitivo") and str(v).startswith("Sim"):
                    fmt = F["ok"]
                ws.write(i, j, v if v is not None else "", fmt)
        for k, c in enumerate(colunas_extra):
            ws.write(i, len(cols) + k, extra.get(c, ""), F["t"])
    ws.freeze_panes(1, 1)
    ws.autofilter(0, 0, max(len(feitos), 1), len(cols) + len(colunas_extra) - 1)

    # ------------------------------------------------------------ Valores encontrados
    wv = wb.add_worksheet("Valores encontrados")
    tit = ["Nº do processo", "Categoria", "Valor", "Data de referência", "Fonte da data", "Quem indicou", "Peça", "Pág.", "Trecho dos autos"]
    larg = [27, 30, 16, 14, 14, 20, 28, 7, 110]
    for j, (t, l) in enumerate(zip(tit, larg)):
        wv.write(0, j, t, F["h"])
        wv.set_column(j, j, l)
    n = 1
    for r in feitos:
        if not r["resultado"]:
            continue
        for v in json.loads(r["resultado"]).get("valores", []):
            wv.write(n, 0, r["numero"], F["t"])
            wv.write(n, 1, v["categoria"], F["t"])
            wv.write_number(n, 2, v["valor"], F["m"])
            wv.write(n, 3, data_br(v.get("data_ref")), F["t"])
            wv.write(n, 4, v.get("fonte_data", ""), F["t"])
            wv.write(n, 5, v.get("autoridade", ""), F["t"])
            wv.write(n, 6, v.get("peca", ""), F["t"])
            wv.write(n, 7, v.get("pagina", ""), F["t"])
            wv.write(n, 8, v.get("trecho", ""), F["t"])
            n += 1
    wv.freeze_panes(1, 1)
    wv.autofilter(0, 0, max(n - 1, 1), len(tit) - 1)

    # ------------------------------------------------------------ Evidências (trânsito/baixa)
    we = wb.add_worksheet("Evidências")
    tit = ["Nº do processo", "Fato", "Nível", "Data", "Peça", "Pág.", "Trecho"]
    for j, (t, l) in enumerate(zip(tit, [27, 20, 24, 12, 28, 7, 120])):
        we.write(0, j, t, F["h"])
        we.set_column(j, j, l)
    n = 1
    for r in feitos:
        if not (r["final"] or r["resultado"]):
            continue
        f = json.loads(r["final"] or r["resultado"])
        for fato, pref in (("Trânsito em julgado", "transito"), ("Baixa / arquivamento", "baixa")):
            if f.get(pref + "_nivel"):
                for j, v in enumerate([r["numero"], fato, f[pref + "_nivel"], data_br(f.get(pref + "_data")), f.get(pref + "_peca", ""),
                                       f.get(pref + "_pagina", ""), f.get(pref + "_trecho", "")]):
                    we.write(n, j, v, F["t"])
                n += 1
    we.freeze_panes(1, 1)

    # ------------------------------------------------------------ Pendências
    wp = wb.add_worksheet("Pendências")
    tit = ["Nº do processo", "Origem", "Tribunal", "Sistema", "Status", "O que fazer / motivo"]
    for j, (t, l) in enumerate(zip(tit, [27, 22, 10, 10, 24, 110])):
        wp.write(0, j, t, F["h"])
        wp.set_column(j, j, l)
    n = 1
    for r in feitos:
        if r["status"] != "lido":
            for j, v in enumerate([r["numero"], r["origem"], r["tribunal"], r["sistema"], r["status"], r["erro"]]):
                wp.write(n, j, v, F["t"])
            n += 1

    # ------------------------------------------------------------ Resumo
    wr = wb.add_worksheet("Resumo")
    wr.set_column(0, 0, 44)
    wr.set_column(1, 1, 14)
    finais = [json.loads(r["final"] or r["resultado"]) for r in feitos if (r["final"] or r["resultado"])]
    wr.write(0, 0, f"Resumo do lote — gerado em {date.today():%d/%m/%Y}", F["b"])
    linhas = [("Processos na planilha / lote", len(feitos)), ("Lidos com sucesso", len(finais))]
    linhas += [("Situação: " + k, v) for k, v in Counter(f["situacao"] for f in finais).most_common()]
    linhas += [("Trânsito: " + k, v) for k, v in Counter(f["transito"] for f in finais).most_common()]
    linhas += [("Baixa: " + k, v) for k, v in Counter(f["baixa"] for f in finais).most_common()]
    linhas += [("Com valor atualizado indicado nos autos", sum(1 for f in finais if f.get("valor_atualizado")))]
    linhas += [("Tribunal: " + k, v) for k, v in Counter(f["tribunal"] for f in finais).most_common()]
    linhas += [("Não lidos — " + k, v) for k, v in Counter(r["status"] for r in feitos if r["status"] != "lido").most_common()]
    for i, (a, b) in enumerate(linhas, 2):
        wr.write(i, 0, a, F["p"])
        wr.write_number(i, 1, b, F["n"])
    soma = sum(f.get("valor_atualizado") or 0 for f in finais)
    wr.write(len(linhas) + 3, 0, "Soma dos últimos valores atualizados (apenas referência; mistura critérios e datas)", F["p"])
    wr.write_number(len(linhas) + 3, 1, soma, F["m"])

    # ------------------------------------------------------------ Critérios
    wc = wb.add_worksheet("Critérios")
    wc.set_column(0, 0, 130)
    txt = [
        "Como cada coluna foi obtida",
        "• Situação — 'Encerrado' quando a capa mostra o processo como Extinto/Cancelado/Arquivado/Baixado ou há baixa/arquivamento definitivo certificado nos autos ou registrado pelo tribunal. "
        "'Provavelmente encerrado' = há decisão de extinção, mas não a certidão de baixa. Caso contrário, 'Ativo'.",
        "• Trânsito em julgado — 'Sim — certificado nos autos' (certidão afirmando o trânsito), 'Sim — movimentação do tribunal' (andamento oficial) ou 'Indício' (só menção sem certidão). "
        "Frases condicionais ('após o trânsito, arquive-se') nunca contam. Em cumprimento de sentença, o trânsito é buscado também no processo principal (baixado junto).",
        "• Baixa / arquivamento definitivo — mesma lógica: certidão/termo nos autos ou movimentação oficial sem desarquivamento posterior.",
        "• ÚLTIMO VALOR ATUALIZADO NOS AUTOS — último valor em reais que os autos apresentam como débito/condenação/execução atualizado (planilha, petição, perícia ou decisão), "
        "com data de referência, quem indicou, peça e página. Preferem-se os totais do débito a abatimentos parciais. Pode ser o cálculo de uma das partes: confira a coluna 'Quem indicou'.",
        "• Valor fixado pelo juízo — último valor total constante de decisão/sentença (quando houver); é o mais seguro para uso.",
        "• Condenação atualizada até hoje (calculada) — valor da condenação lido da sentença/acórdão, atualizado pelo índice indicado na decisão ou, quando não há critério claro, pela Tabela Prática do TJSP "
        "(INPC até 08/2024 e IPCA-15 depois), mais juros do título. É estimativa: confira antes de usar.",
        "• 'Valores encontrados' lista TODOS os valores relevantes (débito, depósito, levantamento, condenação) com o trecho exato, para auditoria.",
        "• CPF do autor aparece como nos autos — arquivo com dados pessoais: guarde com cuidado.",
        "• Leitura automática de texto: PDFs digitalizados sem OCR não são lidos (veja a aba Pendências). Sempre revise os casos relevantes.",
    ]
    for i, t in enumerate(txt):
        wc.write(i, 0, t, F["b"] if i == 0 else F["p"])
    wb.close()
    return buf.getvalue()
