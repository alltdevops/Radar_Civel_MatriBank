"""Valores em reais citados nos autos (débito atualizado, condenação, depósito, levantamento, acordo), com peça, página e data.
Usado para o fallback de valor quando a decisão não traz condenação em valor (o valor é então atualizado pela Tabela Prática do TJSP)."""
from __future__ import annotations

import re
from datetime import date

from . import autos_leitura as L
from .texto import limpar_html, normalizar, normalizar_preservando_posicoes as norm_pos

RX_VALOR = re.compile(r"R\$\s*(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)")
RX_DATA_NUM = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)")
RX_MESANO = re.compile(r"(?<!\d)(\d{1,2})/(\d{4})(?!\d)")
RX_MESEXT = re.compile(r"(janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)\s+(?:de\s+)?(\d{4})")
MESES = ["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]

RX_FORTE = re.compile(
    r"(?:valor|debito|credito|montante|total|saldo|quantia|importancia)[^.;:\n]{0,45}?(?:atualizad|corrigid|execucao|exequend|devid|liquid|cobrad|condena|cumprimento|divida)"
    r"|(?:execucao|cumprimento|divida|debito)[^.;:\n]{0,30}?(?:no valor|valor de|totaliz|importa|monta)"
    r"|atualizad[oa]s?[^.;\n]{0,60}$|planilha[^.;\n]{0,70}$|demonstrativo[^.;\n]{0,70}$|calculos?[^.;\n]{0,55}$"
    r"|(?:no valor|importa|totaliza|perfaz|monta)[^.;\n]{0,20}(?:de|em)?\s*$")
RX_ATUALIZ = re.compile(r"atualizad|corrigid|posicao|ate\s+\d{1,2}/\d{2,4}|ate\s+\d{1,2}\s+de|em\s+\d{1,2}/\d{1,2}/\d{4}|data base|data-base")
RX_EXCL = re.compile(r"custas|taxa judiciari|porte de|diligencia|honorarios|multa|salario|beneficio|parcela|prestac|fatura|cartao|limite|emprestimo|"
                     r"financiamento|contrato n|cedula|tarifa|mensalidade|aluguel|da causa|valor da acao|astreinte|renda|vencimento|desconto")
RX_DEPOSITO = re.compile(r"depos|bloqueio|bloqueado|penhora|sisbajud|bacenjud|transferencia|garantia do juizo|constric|seguro garantia|conta judicial|conta vinculada|saldo (?:integral )?disponivel")
RX_LEVANT = re.compile(r"levantament|alvara|\bmle\b|mandado de levantamento|em favor d[aeo]")
RX_TOTAL = re.compile(r"total|debito|montante|saldo devedor|valor devido|valor da execucao|valor executado|execucao|condenacao|exequend|perfaz|divida|credito")
RX_SEMVALOR = re.compile(r"excesso|diferenca|perit|honorario|saldo capital|multa|custas|taxa")
RX_ACORDO = re.compile(r"acordo|transacao|parcelamento")
RX_CAUSA = re.compile(r"(?:valor da causa|valor da acao|da-se a causa|da causa o valor|atribu\w+ a causa o valor|valor atribuido)[^R]{0,40}")


def _num(s: str) -> float:
    s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _data_perto(t: str, a: int, b: int) -> tuple[str, str]:
    """Data (AAAA-MM-DD ou AAAA-MM) mais próxima do valor, no texto normalizado t[a:b]. Devolve (data, rótulo)."""
    ini, fim = max(0, a - 200), min(len(t), b + 160)
    cand = []
    for m in RX_DATA_NUM.finditer(t, ini, fim):
        try:
            d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            continue
        if 2000 <= d.year <= date.today().year + 1 and not re.search(r"lei|11\.?419|2\.?200|mp\b", t[max(0, m.start() - 30):m.start()]):
            cand.append((abs(m.start() - a), d.isoformat()))
    if not cand:
        for m in RX_MESEXT.finditer(t, ini, fim):
            cand.append((abs(m.start() - a), f"{m.group(2)}-{MESES.index(m.group(1)) + 1:02d}"))
        for m in RX_MESANO.finditer(t, ini, fim):
            mm, aa = int(m.group(1)), int(m.group(2))
            if 1 <= mm <= 12 and 2000 <= aa <= date.today().year + 1:
                cand.append((abs(m.start() - a), f"{aa}-{mm:02d}"))
    if not cand:
        return "", ""
    return min(cand)[1], "no texto"


def _classificar(pre: str, pos: str, tipo_peca: str) -> tuple[str, bool] | None:
    """(categoria, forte) ou None se o valor não interessa. pre/pos: texto normalizado antes/depois do valor."""
    p = pre[-120:]
    q = pos[:80]
    if RX_EXCL.search(pre[-55:]) and not re.search(r"atualizad|execucao|cumprimento|debito|total", pre[-55:]):
        return None
    if re.search(r"excesso|diferenca|honorario|da causa|valor da acao", pre[-45:]):
        return None
    if re.search(r"taxa judici|custas|honorarios pericia|perito", q[:90]):
        return None
    if re.search(r"valores? ate\s*$|limite de|a partir de\s*$", pre[-25:]) or re.search(r"^\W{0,3}isento", q):
        return None   # texto padrão dos formulários de levantamento ("valores até R$ 5.000,00 – isento de tarifa")
    if RX_LEVANT.search(pre[-110:] + " " + q[:30]):
        return ("Levantamento / alvará", True)
    if RX_DEPOSITO.search(pre[-80:] + " " + q[:30]):
        return ("Depósito / penhora / bloqueio", True)
    if RX_ACORDO.search(pre[-60:]):
        return ("Acordo", True)
    if tipo_peca in ("sentença", "acórdão") and re.search(r"conden|indeniz|danos? (?:morais|materiais)|arbitr|restitu", p):
        return ("Condenação (decisão)", True)
    if RX_FORTE.search(p):
        forte = bool(RX_ATUALIZ.search(p + " " + q))
        return ("Valor atualizado" if forte else "Débito / execução (sem data de atualização)", forte)
    return None


def varrer_valores(ps: list[dict]) -> list[dict]:
    """Todos os valores em reais com relevância (débito, depósito, levantamento, condenação…), na ordem dos autos."""
    out = []
    for p in ps:
        orig = p["texto"]
        if not orig or p["tipo"] in ("documento pessoal", "procuração"):
            continue
        if re.search(r"certid[ãa]o de publica", p["titulo"] or "", re.I):   # só republica uma decisão que já está nos autos
            continue
        tit = normalizar(p["titulo"] or "")
        autoridade = ("Decisão judicial" if p["tipo"] in ("sentença", "acórdão", "decisão") or re.match(r"(sentenca|decisao|despacho|acordao)", tit)
                      else "Perícia / laudo" if re.search(r"pericia|laudo|contador", tit) else "Manifestação de parte")
        t = norm_pos(orig)
        data_peca = L._data_do_texto(orig)
        for m in RX_VALOR.finditer(orig):
            v = _num(m.group(1))
            if v < 10 or v > 5e8:
                continue
            c = _classificar(t[max(0, m.start() - 160):m.start()], t[m.end():m.end() + 90], p["tipo"])
            if not c:
                continue
            cat, forte = c
            pre_t = t[max(0, m.start() - 160):m.start()]
            d, fonte = _data_perto(t, m.start(), m.end())
            if not d and data_peca:
                d, fonte = data_peca, "data da peça"
            out.append({"categoria": cat, "forte": forte, "autoridade": autoridade, "total": bool(RX_TOTAL.search(pre_t[-90:])), "valor": round(v, 2), "data_ref": d, "fonte_data": fonte,
                        "peca": p["titulo"], "pagina": L.pagina_em(p, m.start()), "ordem": (p["ordem"], m.start()),
                        "trecho": re.sub(r"\s+", " ", orig[max(0, m.start() - 170):m.end() + 130]).strip()})
    return out


def valor_da_causa(capa: str, ps: list[dict]) -> float | None:
    c = limpar_html(capa) if "<" in (capa or "")[:2000] else (capa or "")
    m = re.search(r"Valor da (?:a[çc][ãa]o|causa)\s*[:\n\t ]*R?\$?\s*([\d.]+,\d{2})", c, re.I)
    if m:
        return _num(m.group(1))
    for p in ps[:6]:
        t = norm_pos(p["texto"])
        m = RX_CAUSA.search(t)
        if m:
            mv = RX_VALOR.search(p["texto"], m.end() - 5, m.end() + 80)
            if mv:
                v = _num(mv.group(1))
                if v >= 10:
                    return v
    return None




def compactar(ps: list[dict], capa: str = "") -> dict:
    """{'valores': [...], 'valor_causa': float|None} prontos para gravar junto da leitura (JSON)."""
    vs = varrer_valores(ps)
    out = []
    for v in vs:
        w = {k: v[k] for k in ("categoria", "forte", "autoridade", "total", "valor", "data_ref", "peca", "pagina") if k in v}
        w["ordem"] = list(v["ordem"])
        w["trecho"] = v["trecho"][:300]
        out.append(w)
    return {"valores": out[-60:], "valor_causa": valor_da_causa(capa, ps)}
