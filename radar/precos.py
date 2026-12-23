"""Valor final homologado x preço pago pela cessão do crédito (e deságio).

O contrato de cessão é um documento anexado aos autos: o DJEN não publica anexos. Por isso o preço só
aparece quando uma decisão, despacho ou relatório o menciona (ex.: "a cessão foi ajustada em R$ 8.000,00",
"deságio de aproximadamente 60%"). Tudo aqui é o que está escrito nas publicações — nada é estimado,
exceto o "preço estimado pelo deságio", que vem sempre rotulado como tal.
"""
from __future__ import annotations

import re

from .texto import limpar_html, normalizar_preservando_posicoes

VAL = r"r\$\s*(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)"
RX_VAL = re.compile(VAL)
RX_PCT = re.compile(r"(\d{1,3}(?:,\d{1,2})?)\s*%")

# --- valor homologado / fixado na liquidação ou no cumprimento de sentença
RX_HOMOLOG = re.compile(
    r"homolog\w*\s+(?:\w+\s+){0,6}?(?:calculos?|conta|contas|valor(?:es)?|liquidacao|laudo|planilha|credito|debito|conclusao|pericia|parecer)"
    r"|(?:fixo|fixando|fixar|fixad[oa]|declaro|declarando)\s+(?:\w+\s+){0,4}?(?:valor|quantum|montante|debito|credito)\s+"
    r"(?:\w+\s+){0,4}?(?:execu|devido|exequend|liquid|da condenacao|do debito|do credito)"
    r"|(?:acolho|rejeito|julgo\s+(?:parcialmente\s+)?(?:procedente|improcedente))\s+(?:\w+\s+){0,3}impugnacao"
    r"|(?:sentenca|decisao)\s+de\s+liquidacao"
    r"|(?:liquidad[oa]|liquidacao)\s+(?:\w+\s+){0,3}(?:em|no valor de|no montante de)")
RX_TOTAL = re.compile(r"total|montante|importe|perfaz|valor (?:global|devido|da execucao|do debito|exequendo)")
RX_NAO_HOMOLOG = re.compile(r"honorari|custas|multa|astreinte|valor da causa|deposit\w+ judicial|garantia do juizo")

# --- preço da cessão
RX_CES_CTX = re.compile(r"cess(?:ao|oes|ionari\w*)|cedent\w*|cedid\w*|ced(?:eu|eram)\b|adquir\w*|aquisicao|compra\s+(?:do|de)\s+credito|"
                        r"contrato\s+de\s+cessao|instrumento\s+(?:particular\s+)?de\s+cessao|antecipa\w+")
RX_PRECO = re.compile(
    r"(?:preco|contraprestacao|valor\s+pago|valor\s+recebido|valor\s+da\s+cessao|valor\s+da\s+aquisicao|pag\w+\s+ao\s+cedente|"
    r"ajustad[oa]|pactuad[oa]|avencad[oa]|acordad[oa]|negociad[oa]|celebrad[oa]|"
    r"pelo\s+valor\s+de|pela\s+quantia\s+de|pela\s+importancia\s+de|mediante\s+(?:o\s+)?pagamento\s+de|"
    r"recebeu(?:\s+apenas|\s+somente)?|recebido|pagou(?:\s+apenas|\s+somente)?|adquiri\w*\s+(?:\w+\s+){0,6}?por|cedid\w+\s+(?:\w+\s+){0,6}?por)"
    r"[^.;]{0,60}$")
RX_RECEBEU = re.compile(r"(?:autor\w*|exequente|cedente|reclamante|credor\w*)[^.;]{0,40}recebe\w*(?:\s+apenas|\s+somente)?[^.;]{0,25}$")

RX_CES_PERTO = re.compile(r"cess(?:ao|ionari)|cedeu|cedid[oa]|cedente|adquiri\w*\s+(?:o|os|seu|seus)\s+(?:credito|direito)|aquisicao do credito")
RX_OUTRA_NATUREZA = re.compile(r"honorari|acordo|execucao parcial|condenacao|condenad|deposit|alvara|bloque|penhor|garantia|custas|multa|"
                               r"valor da causa|calculo|atualizad|levantament|precatorio de|rpv")

RX_CREDITO_CITADO = re.compile(r"(?:credito|condenacao)\s+(?:bruto\s+|total\s+|judicial\s+)?(?:\w+\s+){0,4}?"
                               r"(?:e de|era de|de|superior a|de aproximadamente|ultrapassaria|equivalente a|no valor de)\s+$")

# --- deságio
RX_DESAGIO_A = re.compile(r"desagio\s+(?:\w+\s+){0,4}?(?:de\s+)?(?:aproximadamente\s+|cerca\s+de\s+|superior\s+a\s+|em\s+)?(\d{1,3}(?:,\d{1,2})?)\s*%")
RX_DESAGIO_B = re.compile(r"(\d{1,3}(?:,\d{1,2})?)\s*%\s*(?:\([^)]{0,40}\)\s*)?(?:de\s+)?desagio")
RX_PERC_PAGO = re.compile(r"(?:adquirid\w+|cedid\w+|cessao|aquisicao)\s+(?:\w+\s+){0,6}?(?:por|em|de|correspondente\s+a)\s+"
                          r"(\d{1,3}(?:,\d{1,2})?)\s*%\s*(?:\([^)]{0,40}\)\s*)?(?:do|sobre\s+o)\s+(?:valor|credito|montante)")


def _num(v: str) -> float:
    return float(v.replace(".", "").replace(",", "."))


def _trecho(orig: str, ini: int, fim: int, larg: int = 220) -> str:
    a, b = max(0, ini - larg), min(len(orig), fim + larg)
    return ("…" if a else "") + re.sub(r"\s+", " ", orig[a:b]).strip() + ("…" if b < len(orig) else "")


def _textos(pubs):
    for p in pubs:
        orig = limpar_html(p.get("texto") or "")
        yield p, orig, normalizar_preservando_posicoes(orig)


def homologado(pubs: list[dict], janela: int = 420, limite: int = 330) -> dict:
    """Último valor homologado/fixado (liquidação, impugnação ao cumprimento, homologação de cálculos)."""
    achados, janela_n = [], janela
    for p, orig, t in _textos(pubs):
        for m in RX_HOMOLOG.finditer(t):
            janela = t[m.end():m.end() + janela_n]
            vals = [(x, _num(x.group(1))) for x in RX_VAL.finditer(janela)]
            vals = [(x, v) for x, v in vals if 50 <= v <= 5e8 and not RX_NAO_HOMOLOG.search(janela[max(0, x.start() - 60):x.start()])]
            if not vals:
                continue
            # preferir o valor que vem depois de "total", "montante", "valor devido"…
            x, v = vals[0]
            if x.start() > 200:
                tot = [(y, w) for y, w in vals if RX_TOTAL.search(janela[max(0, y.start() - 50):y.start()])]
                x, v = (tot or vals)[0]
            if x.start() > limite:
                continue
            ini = m.end() + x.start()
            atual = re.search(r"atualizad\w*\s+(?:ate|em|para)\s+(\d{1,2}/\d{1,2}/\d{2,4}|\w+\s+de\s+\d{4})", t[ini:ini + 160])
            achados.append({"data": (p.get("data") or "")[:10], "valor": v, "link": p.get("link", ""),
                            "atualizado_ate": atual.group(1) if atual else "",
                            "trecho": _trecho(orig, m.start(), m.end() + x.end(), 160)})
    if not achados:
        return {}
    a = achados[-1]
    return {"valor_homologado": a["valor"], "data_homologado": a["data"], "homologado_atualizado_ate": a["atualizado_ate"],
            "trecho_homologado": a["trecho"], "homologacoes_citadas": len(achados)}


def preco_cessao(pubs: list[dict], nomes_ces: list[str]) -> dict:
    """Preço pago pela cessão, valor recebido pelo cedente e deságio, quando citados nas publicações."""
    precos, recebidos, desagios, pagos_pct, creditos = [], [], [], [], []
    for p, orig, t in _textos(pubs):
        if not RX_CES_CTX.search(t):
            continue
        for x in RX_VAL.finditer(t):
            antes = t[max(0, x.start() - 260):x.start()]
            v = _num(x.group(1))
            if not 50 <= v <= 5e8:
                continue
            depois = t[x.end():x.end() + 200]
            if RX_CREDITO_CITADO.search(antes[-90:]) and not RX_PRECO.search(antes[-60:]) and RX_CES_PERTO.search(antes[-200:] + depois[:140]) \
                    and not RX_OUTRA_NATUREZA.search(antes[-60:]):
                creditos.append({"data": (p.get("data") or "")[:10], "valor": v, "trecho": _trecho(orig, x.start() - 120, x.end(), 160)})
                continue
            if not RX_CES_PERTO.search(antes[-200:]) or RX_OUTRA_NATUREZA.search(antes[-200:]):
                continue
            if re.search(r"honorarios? contratua|^\W{0,3}(?:\([^)]{0,80}\)\W*)?(?:para|aos?|ao|devidos? aos?)\s+(?:os\s+)?(?:patron|advogad)", depois):
                continue
            item = {"data": (p.get("data") or "")[:10], "valor": v, "trecho": _trecho(orig, x.start() - 120, x.end(), 160)}
            if RX_RECEBEU.search(antes[-110:]):
                recebidos.append(item)
            elif RX_PRECO.search(antes[-110:]):
                precos.append(item)
        for rx in (RX_DESAGIO_A, RX_DESAGIO_B):
            for m in rx.finditer(t):
                d = _num(m.group(1))
                perto = t[max(0, m.start() - 350):m.end() + 200]
                if 0 < d < 100 and RX_CES_PERTO.search(perto) and not re.search(r"precatorio|pensao|parcela unica", perto):
                    desagios.append({"data": (p.get("data") or "")[:10], "pct": d, "trecho": _trecho(orig, m.start(), m.end(), 180)})
        for m in RX_PERC_PAGO.finditer(t):
            d = _num(m.group(1))
            if 0 < d < 100 and not re.search(r"honorari|multa|juros|aliquota|taxa|imposto", t[max(0, m.start() - 120):m.end() + 40]):
                pagos_pct.append({"data": (p.get("data") or "")[:10], "pct": d, "trecho": _trecho(orig, m.start(), m.end(), 180)})
    out = {}
    if precos:
        out.update(preco_cessao=precos[0]["valor"], data_preco=precos[0]["data"], trecho_preco=precos[0]["trecho"])
    if recebidos:
        out.update(valor_recebido_cedente=recebidos[0]["valor"], trecho_recebido=recebidos[0]["trecho"])
        if not precos:
            out.update(trecho_preco=recebidos[0]["trecho"])
    if creditos and (precos or recebidos):
        out.update(credito_citado_cessao=creditos[0]["valor"], trecho_credito=creditos[0]["trecho"])
    if desagios:
        out.update(desagio_citado=desagios[0]["pct"], trecho_desagio=desagios[0]["trecho"])
    elif pagos_pct:
        out.update(desagio_citado=round(100 - pagos_pct[0]["pct"], 2), trecho_desagio=pagos_pct[0]["trecho"],
                   desagio_origem="calculado: cessão por % do crédito")
    return out


def comparar(h: dict, c: dict, valor_execucao: float | None = None, valor_condenacao: float | None = None) -> dict:
    """Valor final (homologado ou, na falta, o último valor em execução) x valor pago pela cessão."""
    final, base = h.get("valor_homologado"), "Homologado/fixado pelo juízo" if h.get("valor_homologado") else ""
    if not final and c.get("credito_citado_cessao"):
        final, base = c["credito_citado_cessao"], "Valor do crédito citado junto à cessão"
    if not final and valor_execucao and abs(valor_execucao - (c.get("preco_cessao") or -9)) >= 1:
        final, base = valor_execucao, "Último valor em execução citado (sem homologação identificada)"
    if not final and valor_condenacao and abs(valor_condenacao - (c.get("preco_cessao") or -9)) >= 1:
        final, base = valor_condenacao, "Último valor de condenação citado (DJEN)"
    if not final:
        base = "Não identificado nas publicações — depende da leitura dos autos"
    pago, origem = c.get("preco_cessao"), "Citado na publicação" if c.get("preco_cessao") else ""
    if not pago and c.get("valor_recebido_cedente"):
        pago, origem = c["valor_recebido_cedente"], "Valor recebido pelo cedente (citado)"
    if not pago and final and c.get("desagio_citado"):
        pago, origem = round(final * (1 - c["desagio_citado"] / 100), 2), "Estimado pelo deságio citado"
    r = {"valor_final": final or "", "base_valor_final": base, "valor_pago_cessao": pago or "", "origem_valor_pago": origem,
         "diferenca_valor": "", "diferenca_pct": ""}
    if final and pago and pago < final * 1.5:
        r["diferenca_valor"] = round(final - pago, 2)
        r["diferenca_pct"] = round(100 * (final - pago) / final, 1)
    elif c.get("desagio_citado"):
        r["diferenca_pct"] = c["desagio_citado"]
    return r


def analisar_valores(pubs: list[dict], nomes_ces: list[str], valor_execucao: float | None = None,
                     valor_condenacao: float | None = None) -> dict:
    pubs = sorted(pubs, key=lambda p: p.get("data") or "")
    h, c = homologado(pubs), preco_cessao(pubs, nomes_ces)
    return {**h, **c, **comparar(h, c, valor_execucao, valor_condenacao)}
