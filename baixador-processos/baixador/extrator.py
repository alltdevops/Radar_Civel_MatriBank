"""Lê um processo baixado (PDF integral + capa + movimentações) e extrai: situação (ativo/encerrado), trânsito em julgado,
baixa definitiva, último valor atualizado indicado nos autos, partes, tribunal, vara, classe/tipo de ação e demais dados.
Cada achado traz a peça e a página de onde saiu."""
from __future__ import annotations

import re
from datetime import date

from . import autos_leitura as L
from .texto import limpar_html, normalizar, normalizar_preservando_posicoes as norm_pos

RX_CNJ = re.compile(r"(?<!\d)(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})(?!\d)")
RX_VALOR = re.compile(r"R\$\s*(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)")
RX_DATA_NUM = re.compile(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)")
RX_MESANO = re.compile(r"(?<!\d)(\d{1,2})/(\d{4})(?!\d)")
RX_MESEXT = re.compile(r"(janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)\s+(?:de\s+)?(\d{4})")
MESES = ["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]

# ---------------------------------------------------------------- valores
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


def brl(v) -> str:
    if v is None or v == "":
        return ""
    return f"R$ {float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def formatar_cnj(txt: str) -> str:
    m = RX_CNJ.search(txt or "")
    return f"{m.group(1)}-{m.group(2)}.{m.group(3)}.{m.group(4)}.{m.group(5)}.{m.group(6)}" if m else ""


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


# ---------------------------------------------------------------- capa, partes, tribunal
def info_capa(capa: str, paginas: list[str]) -> dict:
    c = limpar_html(capa) if "<" in (capa or "")[:2000] else (capa or "")
    c = c.replace("\xa0", " ")
    linhas = [x.strip() for x in c.splitlines() if x.strip()]
    out = {"classe": "", "assunto": "", "foro": "", "vara": "", "area": "", "situacao_capa": "", "distribuicao": "", "juiz": ""}

    def seguinte(rot: str) -> str:
        for i, l in enumerate(linhas):
            if re.fullmatch(rot, l, re.I) and i + 1 < len(linhas):
                return linhas[i + 1]
            m = re.match(rot + r"\s*[:\t]\s*(.+)", l, re.I)
            if m:
                return m.group(m.lastindex).strip()
        return ""
    out["assunto"] = seguinte(r"Assuntos?")
    out["foro"] = seguinte(r"Foro")
    out["vara"] = seguinte(r"Vara|[ÓO]rg[ãa]o julgador")
    out["juiz"] = seguinte(r"Ju[ií]z(?:a)?")
    out["area"] = seguinte(r"[ÁA]rea")
    m = re.search(r"Distribu[ií]d[oa]\s*(?:em)?\s*[:\t ]*(\d{2}/\d{2}/\d{4})", c, re.I)
    out["distribuicao"] = m.group(1) if m else ""
    for l in linhas[:6]:                         # e-SAJ: "Cumprimento de sentença (0000092-70.2026.8.26.0291) Cancelado"
        mm = re.match(r"(.+?)\s*\(\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}\)\s*(\w+)?", l)
        if mm:
            out["classe"] = mm.group(1).strip()
            out["situacao_capa"] = (mm.group(2) or "").strip()
            break
    if not out["classe"]:
        out["classe"] = L._classe_da_capa(capa)[0] or seguinte(r"Classe(?: judicial| da a[çc][ãa]o)?")
    # PJe / sem capa: procura rótulos na 1ª página do PDF
    pg = "\n".join(paginas[:2])[:6000]
    if not out["classe"]:
        m = re.search(r"Classe(?: judicial)?\s*[:\n]\s*([^\n]{3,100})", pg, re.I)
        out["classe"] = m.group(1).strip() if m else ""
    if not out["vara"]:
        m = re.search(r"(?:[ÓO]rg[ãa]o julgador|Vara)\s*[:\n]\s*([^\n]{3,90})", pg, re.I) or re.search(r"(\d+ª?\s*Vara[^\n]{0,60})", pg)
        out["vara"] = m.group(1).strip() if m else ""
    if not out["assunto"]:
        m = re.search(r"Assuntos?\s*[:\n]\s*([^\n]{3,200})", pg, re.I)
        out["assunto"] = m.group(1).strip() if m else ""
    return out


TRIBUNAIS_J8 = {"01": "TJAC", "02": "TJAL", "03": "TJAP", "04": "TJAM", "05": "TJBA", "06": "TJCE", "07": "TJDFT", "08": "TJES", "09": "TJGO",
                "10": "TJMA", "11": "TJMT", "12": "TJMS", "13": "TJMG", "14": "TJPA", "15": "TJPB", "16": "TJPR", "17": "TJPE", "18": "TJPI",
                "19": "TJRJ", "20": "TJRN", "21": "TJRS", "22": "TJRO", "23": "TJRR", "24": "TJSC", "25": "TJSE", "26": "TJSP", "27": "TJTO"}


def tribunal_do_cnj(numero: str) -> str:
    d = re.sub(r"\D", "", numero)
    if len(d) != 20:
        return ""
    j, tr = d[13], d[14:16]
    if j == "8":
        return TRIBUNAIS_J8.get(tr, f"TJ{tr}")
    if j == "5":
        return "TST" if tr == "00" else f"TRT{int(tr)}"
    if j == "4":
        return f"TRF{int(tr)}"
    return {"1": "STF", "3": "STJ", "2": "CNJ", "6": "TRE", "7": "STM", "9": "TJM"}.get(j, f"J{j}")


def natureza(classe: str, assunto: str, inicio: str) -> str:
    t = normalizar(f"{classe} {assunto} {inicio[:1500]}")
    if "reclamacao trabalhista" in t or "trabalh" in t[:200]:
        return "Trabalhista"
    if re.search(r"danos? morais?|indeniza|responsabilidade civil", t):
        return "Indenizatória (responsabilidade civil)"
    if re.search(r"execucao de titulo extrajudicial|cheque|duplicata|cedula", t):
        return "Execução de título extrajudicial"
    if re.search(r"cobranca|monitoria", t):
        return "Cobrança / monitória"
    if re.search(r"revisao|revisional|abusiv|juros", t):
        return "Revisional / contratos bancários"
    if re.search(r"tributar|fiscal|icms|iptu|\biss\b", t):
        return "Tributária / fiscal"
    if re.search(r"alimentos|divorcio|guarda|uniao estavel|inventario", t):
        return "Família / sucessões"
    if re.search(r"consumidor|plano de saude|seguro", t):
        return "Consumidor"
    return ""


def _fmt_enc(e: dict | None) -> dict:
    if not e:
        return {"nivel": "", "data": "", "peca": "", "pagina": "", "trecho": "", "fonte": ""}
    return {"nivel": e.get("nivel", ""), "data": str(e.get("data") or ""), "peca": e.get("peca", ""), "pagina": e.get("pagina") or "",
            "trecho": re.sub(r"\s+", " ", e.get("trecho") or "")[:350], "fonte": e.get("fonte", "")}


def _rotulo(e: dict) -> str:
    n = e["nivel"]
    if n == "confirmado nos autos":
        return "Sim — certificado nos autos"
    if n == "confirmado pelo tribunal":
        return "Sim — movimentação do tribunal"
    if n == "indício":
        return "Indício (sem certidão)"
    return "Não identificado"


RX_EXTINCAO = re.compile(r"julgo extint[oa]|declaro extint[oa]|extingo o (?:processo|cumprimento|feito)|extinto o cumprimento|satisfacao (?:da obrigacao|do credito)")


def analisar(meta: dict, central_raiz: str | None = None, ocr: bool = True) -> dict:
    """Devolve um dicionário plano com tudo que vai para o Excel, mais 'valores' (lista) e 'decisoes' (para a condenação)."""
    numero = meta.get("numero", "")
    base = {"numero": numero, "tribunal": tribunal_do_cnj(numero), "sistema": meta.get("sistema", ""), "ok": False}
    r = L.ler(meta, central_raiz, ocr)
    if not r.get("ok"):
        base["erro"] = r.get("erro", "")
        return base
    ps, enc, paginas, movs = r.pop("_ps"), r.pop("_enc"), r.pop("_paginas"), r.pop("_movs")
    capa = meta.get("capa") or ""
    ic = info_capa(capa, paginas)
    pc = r["partes"] or {}
    inicio = " ".join(p["texto"][:1500] for p in ps[:3])
    valores = varrer_valores(ps)

    # situação
    arq, tr = enc.get("arquivamento"), enc.get("transito")
    arq_n, tr_n = _fmt_enc(arq), _fmt_enc(tr)
    sit_capa = (ic["situacao_capa"] or r.get("situacao") or "").strip()
    sit_n = normalizar(sit_capa)
    ult_mov = ""
    movs_ord = [m for m in movs if m.get("data")]
    if movs_ord:
        m0 = max(movs_ord, key=lambda m: m["data"])
        ult_mov = f"{m0['data'].strftime('%d/%m/%Y')} — {m0['nome'][:120]}"
    t_dec = normalizar(" ".join(p["texto"][-2500:] for p in ps if p["tipo"] in ("sentença", "decisão", "acórdão")))
    extinto_dec = bool(RX_EXTINCAO.search(t_dec))
    if re.match(r"(cancelad|extint|arquivad|baixad)", sit_n):
        situacao, motivo = "Encerrado", f"capa do processo: {sit_capa}"
    elif arq_n["nivel"] in ("confirmado nos autos", "confirmado pelo tribunal"):
        situacao, motivo = "Encerrado", "baixa/arquivamento definitivo " + ("certificado nos autos" if arq_n["nivel"] == "confirmado nos autos" else "registrado pelo tribunal")
    elif extinto_dec:
        situacao, motivo = "Provavelmente encerrado", "há decisão de extinção, sem certidão de baixa/arquivamento"
    elif sit_n.startswith("suspens"):
        situacao, motivo = "Ativo", "suspenso (capa)"
    else:
        situacao, motivo = "Ativo", "sem baixa, arquivamento ou extinção nos autos"

    prov = bool(r.get("cumprimento") and r["cumprimento"].get("provisorio"))
    classe_n = normalizar(ic["classe"])
    if r.get("cumprimento"):
        fase = "Cumprimento provisório de sentença" if prov else "Cumprimento / execução"
    elif re.search(r"execu", classe_n):
        fase = "Execução"
    elif re.search(r"recurso|apelacao|agravo", classe_n):
        fase = "Recursal"
    else:
        fase = "Conhecimento"

    # último valor atualizado
    fortes = [v for v in valores if v["categoria"] == "Valor atualizado"]
    fracos = [v for v in valores if v["categoria"].startswith("Débito")]
    escolhido, origem_valor = None, ""
    if fortes:
        totais = [v for v in fortes if v["total"]] or fortes   # prefere o total do débito a abatimentos e saldos parciais
        escolhido, origem_valor = max(totais, key=lambda v: v["ordem"]), "Valor atualizado indicado nos autos (último)"
    elif fracos:
        escolhido, origem_valor = max(fracos, key=lambda v: v["ordem"]), "Débito/valor da execução indicado nos autos (sem data de atualização expressa)"

    jud = [v for v in valores if v["autoridade"] == "Decisão judicial" and v["total"]
           and v["categoria"] in ("Valor atualizado", "Condenação (decisão)", "Débito / execução (sem data de atualização)")]
    fixado = max(jud, key=lambda v: v["ordem"]) if jud else None

    def ultimo(cat):
        xs = [v for v in valores if v["categoria"] == cat]
        return max(xs, key=lambda v: v["ordem"]) if xs else None
    dep, lev = ultimo("Depósito / penhora / bloqueio"), ultimo("Levantamento / alvará")

    pcs_adv, vistos = [], set()
    for a in (r.get("advogados") or []):
        oab = a.get("oab") or ""
        if oab and oab in vistos:
            pcs_adv.append(f"{a.get('nome', '')} (OAB não confirmada)")
        else:
            pcs_adv.append(f"{a['nome']} (OAB {oab})" if oab else a.get("nome", ""))
            vistos.add(oab)
    return {
        **base, "ok": True,
        "classe": ic["classe"], "assunto": ic["assunto"], "natureza": natureza(ic["classe"], ic["assunto"], inicio), "fase": fase,
        "foro": ic["foro"], "vara": ic["vara"], "juiz": ic["juiz"], "distribuicao": ic["distribuicao"],
        "situacao": situacao, "motivo_situacao": motivo, "situacao_capa": sit_capa, "ultima_movimentacao": ult_mov,
        "transito": _rotulo(tr_n), "transito_data": tr_n["data"], "transito_peca": tr_n["peca"], "transito_pagina": tr_n["pagina"],
        "transito_trecho": tr_n["trecho"], "transito_nivel": tr_n["nivel"],
        "baixa": _rotulo(arq_n), "baixa_data": arq_n["data"], "baixa_peca": arq_n["peca"], "baixa_pagina": arq_n["pagina"],
        "baixa_trecho": arq_n["trecho"], "baixa_nivel": arq_n["nivel"],
        "valor_causa": valor_da_causa(capa, ps),
        "valor_atualizado": escolhido["valor"] if escolhido else None, "valor_atualizado_data": escolhido["data_ref"] if escolhido else "",
        "valor_atualizado_origem": origem_valor, "valor_atualizado_peca": escolhido["peca"] if escolhido else "",
        "valor_atualizado_pagina": escolhido["pagina"] if escolhido else "", "valor_atualizado_trecho": escolhido["trecho"][:400] if escolhido else "",
        "valor_fixado": fixado["valor"] if fixado else None, "valor_fixado_data": fixado["data_ref"] if fixado else "",
        "valor_fixado_peca": fixado["peca"] if fixado else "", "valor_fixado_pagina": fixado["pagina"] if fixado else "",
        "valor_fixado_trecho": fixado["trecho"][:400] if fixado else "",
        "valor_atualizado_quem": escolhido["autoridade"] if escolhido else "",
        "ultimo_deposito": dep["valor"] if dep else None, "ultimo_deposito_data": dep["data_ref"] if dep else "",
        "ultimo_levantamento": lev["valor"] if lev else None, "ultimo_levantamento_data": lev["data_ref"] if lev else "",
        "autores": pc.get("autores", []), "reus": pc.get("reus", []), "adv_autor": pc.get("adv_autor", []), "adv_reu": pc.get("adv_reu", []),
        "advogados_oab": pcs_adv, "cpfs": r.get("cpfs", []),
        "principal": r.get("principal", ""), "paginas": r.get("paginas"), "pecas": r.get("pecas"), "tipos_pecas": r.get("tipos", []),
        "cumprimento": bool(r.get("cumprimento")), "decisoes": r.get("decisoes", []),
        "valores": [{k: v for k, v in x.items() if k != "ordem"} | {"ordem": list(x["ordem"])} for x in valores],
    }


def consolidar(info: dict, principal: dict | None) -> dict:
    """Cumprimento de sentença: se o trânsito/sentença/partes não estão no próprio processo, completa com o processo principal."""
    if not principal or not principal.get("ok") or not info.get("ok"):
        return info
    m = dict(info)
    for pref in ("transito", "baixa"):
        if m[pref + "_nivel"] not in ("confirmado nos autos", "confirmado pelo tribunal") and \
                principal.get(pref + "_nivel") in ("confirmado nos autos", "confirmado pelo tribunal"):
            for k in ("", "_data", "_peca", "_pagina", "_trecho", "_nivel"):
                m[pref + k] = principal[pref + k]
            if pref == "transito":
                m["transito"] += " (no processo principal)"
            else:
                m["baixa"] += " (no processo principal)"
    m["decisoes"] = sorted(principal.get("decisoes", []) + info.get("decisoes", []), key=lambda d: d.get("data") or "")
    for k in ("autores", "reus", "adv_autor", "adv_reu", "advogados_oab", "cpfs"):
        if not m.get(k):
            m[k] = principal.get(k, [])
    for k in ("natureza", "assunto", "valor_causa"):
        if not m.get(k):
            m[k] = principal.get(k)
    m["classe_principal"] = principal.get("classe", "")
    return m
