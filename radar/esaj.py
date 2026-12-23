"""Leitura dos autos no e-SAJ (TJSP) com o login do próprio advogado.

Para cada processo da cessionária no TJSP, abre a pasta digital do processo e do processo principal
(e de cumprimentos de sentença vinculados) e lê só as peças relevantes:
  - contrato / instrumento de cessão  -> preço pago pelo crédito, nº do contrato
  - pedido de cumprimento de sentença -> valor cobrado
  - decisões e sentenças              -> valor homologado/fixado pelo juízo
  - mandados de levantamento / alvarás -> valores levantados

Como funciona o acesso: o advogado abre o Chrome pelo atalho `abrir_chrome_esaj.bat` (perfil próprio,
porta de depuração local 9222) e faz o login no e-SAJ ele mesmo (token A3 ou CPF/senha). A plataforma
se conecta a esse Chrome e usa a mesma sessão. Nunca digita senha/PIN nem resolve CAPTCHA: se a sessão
cair ou aparecer um CAPTCHA, pausa e espera.

Ritmo: um processo a cada `pausa_min`-`pausa_max` segundos e no máximo `limite_dia` processos por dia,
para respeitar o limitador de consultas à pasta digital do TJSP. Nada é baixado para o disco: o texto
das peças é lido no próprio visualizador. Só contratos digitalizados (imagem) são convertidos em imagem
em memória para OCR local (Tesseract).
"""
from __future__ import annotations

import base64
import io
import json
import logging
import random
import re
import shutil
import threading
import time
from datetime import date, datetime
from pathlib import Path

from .advogados_db import BancoAdv
from .precos import homologado as achar_homologado
from .texto import normalizar

log = logging.getLogger(__name__)

URL_CDP = "http://localhost:9222"
URL_LOGIN = "https://esaj.tjsp.jus.br/sajcas/login?service=https%3A%2F%2Fesaj.tjsp.jus.br%2Fesaj%2Fj_spring_cas_security_check"
PARAMS_PADRAO = {"pausa_min": 35, "pausa_max": 75, "limite_dia": 0, "pastas_dia": 0, "retomar_auto": True, "max_decisoes": 14, "max_diversos": 6,
                 "ocr": True, "seguir_principal": True, "buscar_antes": True, "max_antes": 12}

ESQUEMA = """
CREATE TABLE IF NOT EXISTS esaj_proc (
    exec_id INTEGER, numero TEXT, status TEXT, dados TEXT, ts TEXT, PRIMARY KEY (exec_id, numero)
);
CREATE TABLE IF NOT EXISTS esaj_log (exec_id INTEGER, ts TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS esaj_estado (exec_id INTEGER PRIMARY KEY, status TEXT, params TEXT, atualizado TEXT);
CREATE TABLE IF NOT EXISTS esaj_pastas (ts TEXT, numero TEXT);
CREATE TABLE IF NOT EXISTS esaj_download (
    exec_id INTEGER, numero TEXT, status TEXT, dados TEXT, ts TEXT, PRIMARY KEY (exec_id, numero)
);
"""

# --------------------------------------------------------------------------- JavaScript da pasta digital
JS_LISTAR = r"""() => [...document.querySelectorAll('a.jstree-anchor[id^=pasta_]')].map((a, i) => ({
  i, tipo: a.textContent.trim(),
  paginas: [...a.closest('li').querySelectorAll('a[id^=pagina_]')].map(x => x.textContent.trim())
}))"""

JS_LER = r"""async (rotulo) => {
  const fr0 = document.querySelector('iframe');
  const app0 = fr0 && fr0.contentWindow.PDFViewerApplication;
  const antes = app0 ? app0.pdfDocument : null;
  const a = [...document.querySelectorAll('a[id^=pagina_]')].find(x => x.textContent.trim() === rotulo);
  if (!a) return {erro: 'peça não encontrada'};
  a.click();
  let doc = null;
  for (let k = 0; k < 60; k++) {
    await new Promise(s => setTimeout(s, 500));
    const fr = document.querySelector('iframe');
    const app = fr && fr.contentWindow.PDFViewerApplication;
    if (app && app.pdfDocument && (app.pdfDocument !== antes || k > 8)) { doc = app.pdfDocument; break; }
  }
  if (!doc) return {erro: 'tempo esgotado ao abrir a peça'};
  window.__docAtual = doc;
  const paginas = [];
  for (let i = 1; i <= doc.numPages; i++) {
    const p = await doc.getPage(i);
    paginas.push((await p.getTextContent()).items.map(x => x.str).join(' '));
  }
  return {paginas};
}"""

JS_IMAGEM = r"""async ([n, escala]) => {
  const doc = window.__docAtual; if (!doc) return null;
  const p = await doc.getPage(n); const vp = p.getViewport({scale: escala});
  const c = document.createElement('canvas'); c.width = vp.width; c.height = vp.height;
  await p.render({canvasContext: c.getContext('2d'), viewport: vp}).promise;
  return c.toDataURL('image/png');
}"""

JS_CLICAR = r"""(txt) => {
  const norm = x => (x || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const ok = e => e.offsetParent !== null && [e.innerText, e.value, e.getAttribute('aria-label'), e.getAttribute('title')]
      .some(x => norm(x) === norm(txt));
  let el = null;
  for (const sel of ['button', 'input[type=button],input[type=submit]', 'a', 'label', 'span', 'div']) {
    el = [...document.querySelectorAll(sel)].find(ok);
    if (el) break;
  }
  if (!el) return false; el.click(); return true;
}"""
JS_CLICAR_SEL = r"""(sels) => {
  for (const sel of sels) {
    const el = [...document.querySelectorAll(sel)].find(e => e.offsetParent !== null && !e.disabled);
    if (el) { el.click(); return sel; }
  }
  return '';
}"""
JS_URL_PDF = r"""() => { const i = document.querySelector('#urlAcessoArquivo'); return i ? (i.value || '') : ''; }"""
JS_LIMPAR_URL = r"""() => { const i = document.querySelector('#urlAcessoArquivo'); if (i) i.value = ''; return !!i; }"""
JS_AVISO = r"""() => [...document.querySelectorAll('.alert,.erro,.mensagemErro,[role=alert],#spanMensagemErro,.ui-dialog')]
  .filter(e => e.offsetParent !== null).map(e => e.innerText.trim()).filter(t => /erro|limite|excedid|n[aã]o foi poss/i.test(t)).join(' | ')"""

# --------------------------------------------------------------------------- regras de extração
CARIMBO = re.compile(r"(Este documento é cópia do original|Para conferir o original|Digitalizado com|Di gi t al i zado)"
                     r".{0,400}?(código\s+\w+\.?|CamScanner|$)", re.I | re.S)
TIPO_CONTRATO = re.compile(r"contrato|cess[aã]o|instrumento particular|termo de cess", re.I)
TIPO_DECISAO = re.compile(r"^(decis|senten|ac[oó]rd)", re.I)
TIPO_INICIAL = re.compile(r"cumprimento|execu[cç][aã]o|peti[cç][aã]o inicial", re.I)
TIPO_LEVANT = re.compile(r"levantamento|alvar|mandado de pagamento", re.I)
TIPO_DIVERSOS = re.compile(r"documentos diversos|outros documentos|documento", re.I)
TIPO_CALCULO = re.compile(r"c[aá]lculo|planilha|demonstrativo|laudo", re.I)
TIPO_IMPUGNACAO = re.compile(r"impugna[cç][aã]o|embargos [aà] execu|exce[cç][aã]o de pr[eé]", re.I)
TIPO_DEPOSITO = re.compile(r"dep[oó]sito|guia de dep|comprovante de pagamento", re.I)
VERSAO_LEITURA = 3

V = r"R\$\s*([\d]{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2})"
RX_PRECO_CONTRATO = [
    re.compile(r"pelo\s+(?:valor|pre[cç]o)\s+(?:total\s+|global\s+|certo\s+|l[ií]quido\s+)?(?:e\s+certo\s+)?de\s+" + V, re.I),
    re.compile(r"pre[cç]o\s+(?:da\s+cess[aã]o\s+|ajustado\s+|total\s+)?(?:de|é\s+de|ser[aá]\s+de|equivalente\s+a|:)\s*" + V, re.I),
    re.compile(r"(?:pela\s+quantia|pela\s+import[aâ]ncia|mediante\s+o\s+pagamento)\s+de\s+" + V, re.I),
    re.compile(r"valor\s+da\s+cess[aã]o[^R]{0,40}" + V, re.I),
]
RX_NUM_CONTRATO = re.compile(r"CESS[ÃA]O\s+DE\s+CR[ÉE]DITO[^\n]{0,40}?N[º°o]\.?\s*(\d{3,8})", re.I)
RX_PERC_PAGO = re.compile(r"(\d{1,3}(?:,\d{1,2})?)\s*%\s*(?:\([^)]{0,40}\)\s*)?(?:do|sobre\s+o)\s+(?:valor|cr[eé]dito)", re.I)
RX_COBRADO = [
    re.compile(r"pagamento\s+(?:espont[aâ]neo\s+|volunt[aá]rio\s+)?(?:d[oa]\s+)?(?:valor|quantia|import[aâ]ncia|montante|d[eé]bito)\s+"
               r"(?:atualizad[oa]\s+|total\s+|devid[oa]\s+)*(?:de|em|no\s+importe\s+de)\s+" + V, re.I),
    re.compile(r"(?:valor|cr[eé]dito|d[eé]bito)\s+(?:atualizad[oa]\s+|total\s+|exequendo\s+)+(?:de|em|no\s+importe\s+de|perfaz)\s+" + V, re.I),
    re.compile(r"d[aá](?:-se)?\s+(?:[àa]\s+)?causa\s+o\s+valor\s+de\s+" + V, re.I),
]
RX_LEVANT = re.compile(r"(?:valor|quantia|import[aâ]ncia|total)\s+(?:de\s+|levantad[oa]\s+de\s+)?" + V, re.I)


def _num(v: str) -> float:
    return float(v.replace(".", "").replace(",", "."))


def _limpo(t: str) -> str:
    return re.sub(r"\s+", " ", CARIMBO.sub(" ", t or "")).strip()


def _fls(pag_label: str) -> str:
    m = re.findall(r"\d+", pag_label or "")
    return f"fls. {m[0]}" + (f"-{m[1]}" if len(m) > 1 else "") if m else ""


def _trecho(t: str, m: re.Match, larg: int = 220) -> str:
    a, b = max(0, m.start() - larg), min(len(t), m.end() + 80)
    return ("…" if a else "") + t[a:b].strip() + ("…" if b < len(t) else "")


def cnj_formatado(n: str) -> str:
    d = re.sub(r"\D", "", n)
    return f"{d[:7]}-{d[7:9]}.{d[9:13]}.{d[13]}.{d[14:16]}.{d[16:]}"


def eh_eproc(n: str) -> bool:
    """Processos novos do TJSP no eproc têm numeração iniciada por 4 (ex.: 4001110-83.2025.8.26.0100)."""
    d = re.sub(r"\D", "", n)
    return eh_tjsp(n) and d[0] == "4"


def eh_tjsp(n: str) -> bool:
    d = re.sub(r"\D", "", n)
    return len(d) == 20 and d[13] == "8" and d[14:16] == "26"


def extrair_contrato(texto: str, nomes_ces: list[str]) -> dict:
    t = _limpo(texto)
    if not re.search(r"cess[aã]o\s+de\s+(?:cr[eé]dito|direitos)|direitos\s+credit[oó]rios|cedente|cession[aá]ri", t, re.I):
        return {}
    if re.search(r"junta comercial|contrato social|altera[cç][aã]o contratual|consolida[cç][aã]o", t[:600], re.I):
        return {}
    for rx in RX_PRECO_CONTRATO:
        m = rx.search(t)
        if m:
            v = _num(m.group(1))
            if v >= 50:
                so_hon = bool(re.search(r"honor[aá]rios", t[max(0, m.start() - 600):m.start()], re.I)) and \
                    not re.search(r"cr[eé]dito\s+principal|direitos\s+credit[oó]rios|totalidade", t, re.I)
                num = RX_NUM_CONTRATO.search(t)
                pct = RX_PERC_PAGO.search(t)
                return {"preco": v, "trecho_preco": _trecho(t, m), "num_contrato": num.group(1) if num else "",
                        "so_honorarios": so_hon, "perc_citado": _num(pct.group(1)) if pct else None,
                        "cita_cessionaria": any(re.search(r"\W+".join(map(re.escape, normalizar(n).split()[:2])), normalizar(t))
                                                for n in nomes_ces)}
    return {}


def extrair_cobrado(texto: str) -> dict:
    t = _limpo(texto)
    for rx in RX_COBRADO:
        m = rx.search(t)
        if m and _num(m.group(1)) >= 50:
            return {"valor_cobrado": _num(m.group(1)), "trecho_cobrado": _trecho(t, m)}
    return {}


def extrair_homologado(docs: list[dict]) -> dict:
    """docs: [{'texto', 'fls', 'tipo'}] em ordem dos autos. Usa a mesma regra do DJEN, com janela maior."""
    pubs = [{"texto": _limpo(d["texto"]), "data": f"{i:05d}", "link": d["fls"]} for i, d in enumerate(docs)]
    h = achar_homologado(pubs, janela=520, limite=440)
    if not h:
        return {}
    idx = int(h["data_homologado"])
    return {"valor_homologado": h["valor_homologado"], "trecho_homologado": h["trecho_homologado"],
            "fls_homologado": docs[idx]["fls"], "homologado_atualizado_ate": h.get("homologado_atualizado_ate", "")}


RX_FORA = re.compile(r"honor[aá]rio|custas|multa\b|astreinte|valor da causa|taxa judici|despesas", re.I)
RX_ULTIMO = {
    "decisao": re.compile(r"(?:saldo\s+devedor|d[eé]bito|valor\s+devido|valor\s+da\s+execu[cç][aã]o|valor\s+exequendo|cr[eé]dito\s+exequendo|"
                          r"valor\s+da\s+condena[cç][aã]o|conden\w*|montante|import[aâ]ncia\s+devida|quantum)"
                          r"[^.;]{0,90}?" + V, re.I),
    "calculo": re.compile(r"(?:total\s+(?:geral|devido|da\s+execu[cç][aã]o|do\s+d[eé]bito|atualizado|a\s+pagar|l[ií]quido)?|valor\s+devido|"
                          r"valor\s+atualizado|saldo\s+devedor|total)\s*[:=]?\s*" + V, re.I),
    "impugnacao": re.compile(r"(?:entende\s+devid[oa]|valor\s+correto|efetivamente\s+devido|reconhece\s+como\s+devid[oa]|"
                             r"valor\s+incontroverso|excesso\s+de\s+execu[cç][aã]o)[^.;]{0,90}?" + V, re.I),
    "deposito": re.compile(r"(?:dep[oó]sit\w*|pagamento|pago|recolhid\w*)[^.;]{0,60}?" + V, re.I),
}
NOME_ULTIMO = {"decisao": "valor citado em decisão/sentença", "calculo": "planilha de cálculo", "inicial": "valor cobrado no cumprimento",
               "impugnacao": "valor reconhecido pela executada (impugnação)", "deposito": "depósito/pagamento da executada"}


def candidato_valor(texto: str, tipo: str) -> dict:
    """Último valor de condenação/débito dentro de uma peça (o mais adiante no texto)."""
    t = _limpo(texto)
    if tipo == "inicial":
        c = extrair_cobrado(texto)
        return {"valor": c["valor_cobrado"], "trecho": c["trecho_cobrado"]} if c else {}
    rx = RX_ULTIMO[tipo]
    achados = []
    for m in rx.finditer(t):
        v = _num(m.group(1))
        if v < 50 or v > 5e8 or RX_FORA.search(t[max(0, m.start(1) - 45):m.start(1)]):
            continue
        achados.append((m, v))
    if not achados:
        return {}
    if tipo == "calculo":  # na planilha vale o maior total (o total geral)
        m, v = max(achados, key=lambda x: x[1])
    else:
        m, v = achados[-1]
    return {"valor": v, "trecho": _trecho(t, m)}


def extrair_ultimo_valor(pecas: list[dict]) -> dict:
    """pecas: [{'texto','tipo_regra','ordem','fls','tipo'}]. Devolve o valor da peça mais recente que tenha um.
    Em caso de empate de ordem, prefere decisão > cálculo > impugnação > inicial > depósito."""
    pref = {"decisao": 0, "calculo": 1, "impugnacao": 2, "inicial": 3, "deposito": 4}
    melhores = []
    for pc in pecas:
        c = candidato_valor(pc["texto"], pc["tipo_regra"])
        if c:
            melhores.append((pc["ordem"], -pref[pc["tipo_regra"]], c, pc))
    if not melhores:
        return {}
    ordem, _, c, pc = max(melhores, key=lambda x: (x[0], x[1]))
    return {"ultimo_valor": c["valor"], "ultimo_valor_tipo": NOME_ULTIMO[pc["tipo_regra"]],
            "ultimo_valor_peca": f"{pc['tipo']} — {pc['fls']}", "trecho_ultimo_valor": c["trecho"]}


def extrair_levantado(texto: str) -> float:
    t = _limpo(texto)
    vals = [_num(m.group(1)) for m in RX_LEVANT.finditer(t)]
    return max(vals) if vals else 0.0


# --------------------------------------------------------------------------- último valor antes do contrato
TIPO_ATO = re.compile(r"^(despacho|decis|senten|ac[oó]rd|ato ordinat|certid|intima|publica|termo|of[ií]cio|mandado|carta|aviso|conclus|remessa)", re.I)
TIPO_PETICAO = re.compile(r"peti[cç]|manifesta|requeri|cumprimento|execu[cç]|contrarraz|embargos|r[eé]plica", re.I)
NAO_LER_ANTES = re.compile(r"procura|substabelec|contrato social|ato constitutivo|identifica|resid[eê]ncia|endere[cç]o|custas|"
                           r"guia de recolh|preparo|\bdare\b|aviso de receb|e-?mail|foto|print|extrato|hipossufic|carteira|cnh|rg\b|cpf\b", re.I)
RX_MENCAO_CESSAO = re.compile(r"cess[aã]o\s+de\s+(?:cr[eé]dito|direitos)|cession[aá]ri|direitos\s+credit[oó]rios|\bcedente", re.I)
RX_DEC_ANTES = re.compile(r"(?:saldo\s+devedor|d[eé]bito|valor\s+devido|execu[cç][aã]o|exequendo|conden\w*|indeniza\w*|danos?\s+mora\w*|"
                          r"danos?\s+materia\w*|montante|import[aâ]ncia|quantia|quantum|arbitr\w*|fix\w*|majora\w*|reduz\w*|homolog\w*|"
                          r"atualizad\w*|devolu[cç][aã]o|restitui\w*)[^.;]{0,90}?" + V, re.I)
RX_FORA_ANTES = re.compile(RX_FORA.pattern + r"|limit|di[aá]ri|por\s+dia|por\s+desconto|capital\s+social|al[cç]ada|sal[aá]rios?\s+m[ií]nimo|"
                           r"teto|preparo|porte\s+de|parcelas?\s+de|presta[cç][aã]o\s+de|por\s+m[eê]s", re.I)
RX_CITACAO = re.compile(r"\(TJ\w*;|Rel\.|Relator|j\.\s*\d|DJe|Apela[cç][aã]o\s+C[ií]vel\s+n?º?\s*\d|REsp\s|AgInt", re.I)
RX_NOMINAL = re.compile(r"conden|indeniza|danos?\s|arbitr|fix|majora|reduz|quantum", re.I)
RX_NAO_NOMINAL = re.compile(r"homolog|c[aá]lculo|atualizad|devido|saldo|dep[oó]sit|execu[cç]", re.I)
NOME_ANTES = {"decisao": "valor indicado em decisão/sentença/acórdão", "nominal": "condenação nominal (sentença/acórdão), sem correção",
              "calculo": "planilha de cálculo", "deposito": "depósito/pagamento da devedora", "impugnacao": "valor reconhecido pela devedora (impugnação)",
              "peticao": "valor cobrado/indicado em petição (antes da cessão)"}


def _regra_antes(tipo: str) -> str:
    if NAO_LER_ANTES.search(tipo) or (TIPO_CONTRATO.search(tipo) and not TIPO_PETICAO.search(tipo)):
        return ""
    if TIPO_DECISAO.search(tipo):
        return "decisao"
    if TIPO_IMPUGNACAO.search(tipo):
        return "impugnacao"
    if TIPO_DEPOSITO.search(tipo):
        return "deposito"
    if TIPO_CALCULO.search(tipo):
        return "calculo"
    if TIPO_PETICAO.search(tipo):
        return "peticao"
    return ""


def menciona_cessao(texto: str, nomes_ces: list[str]) -> bool:
    t = _limpo(texto)
    if RX_MENCAO_CESSAO.search(t):
        return True
    nt = normalizar(t)
    return any(re.search(r"\W+".join(map(re.escape, normalizar(n).split()[:2])), nt) for n in nomes_ces if n.strip())


def valor_da_peca_antes(texto: str, regra: str, tipo_peca: str = "") -> dict:
    """Valor da dívida indicado numa peça anterior ao contrato. {} se não houver."""
    t = _limpo(texto)
    if regra == "peticao":
        rxs = RX_COBRADO if re.search(r"cumprimento|execu", tipo_peca + " " + t[:300], re.I) else RX_COBRADO[:2]
        for rx in rxs:
            m = rx.search(t)
            if m and _num(m.group(1)) >= 300:
                return {"valor": _num(m.group(1)), "tipo": "peticao", "trecho": _trecho(t, m)}
        return {}
    if regra == "calculo" and re.search(r"atualiza[cç][aã]o\s+das\s+custas|c[aá]lculo\s+de\s+custas", t, re.I):
        return {}
    if regra in ("calculo", "deposito", "impugnacao"):
        c = candidato_valor(texto, regra)
        if c and c["valor"] >= 300:
            return {"valor": c["valor"], "tipo": regra, "trecho": c["trecho"]}
        return {}
    t = re.sub(r"\b(fls?|n[º°o]|arts?|inc|p[áa]g|item|cl)\.", r"\1", t, flags=re.I)
    achados = []
    for m in RX_DEC_ANTES.finditer(t):
        v = _num(m.group(1))
        antes = t[max(0, m.start(1) - 60):m.start(1)]
        if v < 300 or v > 5e8 or RX_FORA_ANTES.search(antes) or RX_CITACAO.search(t[m.end(1):m.end(1) + 220]):
            continue
        achados.append((m, v))
    if not achados:
        return {}
    m, v = achados[-1]
    mp = re.match(r"\s*(?:\([^)]{0,80}\)\s*)?para\s+(?:a\s+quantia\s+de\s+|o\s+valor\s+de\s+|o\s+importe\s+de\s+)?R\$\s?([\d.]+,\d{2})", t[m.end(1):m.end(1) + 140])
    if mp:  # "majorada de R$ 2.000,00 para R$ 10.000,00": vale o valor novo
        v = _num(mp.group(1))
    ctx = t[max(0, m.start() - 40):m.end(1) + 80]
    nominal = bool(RX_NOMINAL.search(ctx)) and not RX_NAO_NOMINAL.search(t[max(0, m.start() - 40):m.end(1)])
    soma, rotulo = v, ""
    if nominal and re.search(r"mora", ctx, re.I):  # danos materiais + morais no mesmo dispositivo
        for m2, v2 in reversed(achados[:-1]):
            if m.start() - m2.end() > 700:
                break
            if re.search(r"materia", t[max(0, m2.start() - 60):m2.end(1) + 80], re.I) and \
                    not re.search(r"mora", t[m2.end(1):m2.end(1) + 80].split(".")[0], re.I):
                soma, rotulo = v + v2, f" (danos materiais {_brl(v2)} + morais {_brl(v)})"
                break
    return {"valor": round(soma, 2), "tipo": "nominal" if nominal else "decisao", "trecho": _trecho(t, m), "detalhe": rotulo}


def _brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _inicio_fls(rotulo: str) -> int:
    m = re.findall(r"\d+", rotulo or "")
    return int(m[0]) if m else 0


def valor_antes_contrato(leitor: "LeitorEsaj", processo_contrato: str, fls_contrato: str, nomes_ces: list[str]) -> dict:
    """Último valor da dívida indicado nos autos ANTES da juntada do contrato de cessão.
    Anda para trás a partir do contrato (no processo onde ele está e, depois, no processo principal). A petição em que a
    própria cessionária junta o contrato (e o que vem com ela) não conta: peças que mencionam a cessão zeram o que foi
    achado depois delas. Para no primeiro valor válido antes de um ato do juízo (ou numa decisão)."""
    p = leitor.p
    pc = cnj_formatado(processo_contrato)
    alvo_fls = _inicio_fls(fls_contrato)
    info = leitor.abrir_processo(pc)
    if info["status"] != "ok":
        return {"valor_antes_busca": f"processo do contrato: {info['status']}"}
    procs = [(pc, info)]
    lidas = 0
    pend: list[dict] = []

    def resultado(c):
        return {"valor_antes": c["valor"], "valor_antes_tipo": NOME_ANTES[c["tipo"]] + c.get("detalhe", ""),
                "valor_antes_nominal": c["tipo"] == "nominal", "valor_antes_peca": c["peca"],
                "trecho_valor_antes": c["trecho"], "valor_antes_busca": f"ok ({lidas} peças lidas)"}
    k = 0
    while k < len(procs):
        n, inf = procs[k]
        k += 1
        docs = leitor.abrir_pasta(inf["pasta"])
        if n == pc:
            idx = next((i for i, d in enumerate(docs) if d["paginas"] and _inicio_fls(d["paginas"][0]) >= alvo_fls), len(docs))
            docs = docs[:idx]
        for d in reversed(docs):
            if not d["paginas"]:
                continue
            regra = _regra_antes(d["tipo"])
            if TIPO_ATO.search(d["tipo"]) and regra != "decisao":
                if pend:
                    return resultado(pend[0])
                continue
            if not regra:
                continue
            if lidas >= p.get("max_antes", 12):
                break
            texto, _ = leitor.ler(d["paginas"][0])
            lidas += 1
            if menciona_cessao(texto, nomes_ces):
                pend = []
                continue
            c = valor_da_peca_antes(texto, regra, d["tipo"])
            if c:
                c["peca"] = f"{d['tipo']} — {n} {_fls(d['paginas'][0])}"
                pend.append(c)
            if regra == "decisao" and pend:
                return resultado(pend[0])
        if pend:
            return resultado(pend[0])
        if lidas >= p.get("max_antes", 12):
            break
        if k == 1 and inf.get("principal") and cnj_formatado(inf["principal"]) != pc:
            pr = cnj_formatado(inf["principal"])
            ip = leitor.abrir_processo(pr)
            if ip["status"] == "ok":
                procs.append((pr, ip))
    return {"valor_antes_busca": f"não encontrado ({lidas} peças lidas)"}


# --------------------------------------------------------------------------- banco
class BancoEsaj:
    def __init__(self, banco: BancoAdv):
        self.b = banco
        self.b.con.executescript(ESQUEMA)

    @property
    def con(self):
        return self.b.con

    def log(self, eid, msg):
        self.con.execute("INSERT INTO esaj_log VALUES (?,?,?)", (eid, datetime.now().isoformat(timespec="seconds"), msg))
        self.con.commit()

    def logs(self, eid, n=12):
        return [r[0] for r in self.con.execute("SELECT msg FROM esaj_log WHERE exec_id=? ORDER BY rowid DESC LIMIT ?", (eid, n))][::-1]

    def salvar(self, eid, numero, status, dados):
        self.con.execute("INSERT OR REPLACE INTO esaj_proc VALUES (?,?,?,?,?)",
                         (eid, numero, status, json.dumps(dados, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")))
        self.con.commit()

    def feitos(self, eid) -> dict:
        return {r[0]: r[1] for r in self.con.execute("SELECT numero, status FROM esaj_proc WHERE exec_id=?", (eid,))}

    def resultados(self, eid):
        return self.con.execute("SELECT numero, status, dados, ts FROM esaj_proc WHERE exec_id=?", (eid,)).fetchall()

    def hoje(self, eid) -> int:
        return self.con.execute("SELECT count(*) FROM esaj_proc WHERE exec_id=? AND status='ok' AND ts LIKE ?",
                                (eid, date.today().isoformat() + "%")).fetchone()[0]

    def pastas_hoje(self) -> int:
        hoje = date.today().isoformat() + "%"
        n = self.con.execute("SELECT count(*) FROM esaj_pastas WHERE ts LIKE ?", (hoje,)).fetchone()[0]
        for (d,) in self.con.execute("SELECT dados FROM esaj_proc WHERE ts LIKE ?", (hoje,)):  # leituras de versões antigas
            d = json.loads(d)
            if not d.get("pastas_registradas"):
                n += sum(1 for a in d.get("autos_lidos", []) if "peças" in a)
        return n

    def registrar_pasta(self, numero: str = ""):
        self.con.execute("INSERT INTO esaj_pastas VALUES (?,?)", (datetime.now().isoformat(timespec="seconds"), numero))
        self.con.commit()

    def estado(self, eid, status=None, params=None):
        if status is None:
            r = self.con.execute("SELECT status, params FROM esaj_estado WHERE exec_id=?", (eid,)).fetchone()
            return (r[0], json.loads(r[1] or "{}")) if r else ("", {})
        self.con.execute("INSERT OR REPLACE INTO esaj_estado VALUES (?,?,?,?)",
                         (eid, status, json.dumps(params or {}), datetime.now().isoformat(timespec="seconds")))
        self.con.commit()


# --------------------------------------------------------------------------- OCR
def tesseract_disponivel() -> str:
    for c in (shutil.which("tesseract"), r"C:\Program Files\Tesseract-OCR\tesseract.exe",
              r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
              str(Path.home() / r"AppData\Local\Programs\Tesseract-OCR\tesseract.exe")):
        if c and Path(c).exists():
            return c
    return ""


def ocr_png(data_url: str) -> str:
    try:
        import pytesseract
        from PIL import Image
    except ImportError:
        return ""
    exe = tesseract_disponivel()
    if not exe:
        return ""
    pytesseract.pytesseract.tesseract_cmd = exe
    img = Image.open(io.BytesIO(base64.b64decode(data_url.split(",", 1)[1])))
    try:
        return pytesseract.image_to_string(img, lang="por")
    except Exception:  # noqa: BLE001 — sem o pacote de idioma português
        return pytesseract.image_to_string(img)


# --------------------------------------------------------------------------- navegação
class SessaoEncerrada(Exception):
    pass


class LimiteEsaj(Exception):
    """O e-SAJ avisou que o limite de consultas à pasta digital foi atingido."""


class LeitorEsaj:
    def __init__(self, params: dict, prog, parar: threading.Event | None):
        self.p = {**PARAMS_PADRAO, **(params or {})}
        self.prog, self.parar = prog, parar
        self._pw = self._browser = self.page = None
        self.registrar = None  # chamado a cada pasta digital aberta (contagem do limite diário)

    # conexão
    def conectar(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.connect_over_cdp(URL_CDP)
        except Exception as e:  # noqa: BLE001
            self._pw.stop()
            raise RuntimeError("Não encontrei o Chrome do e-SAJ. Abra-o pelo botão 'Abrir Chrome para login' "
                               "(ou abrir_chrome_esaj.bat) e faça o login antes de iniciar.") from e
        ctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        self.page = ctx.new_page()

    def fechar(self):
        try:
            if self.page:
                self.page.close()
            if self._pw:
                self._pw.stop()
        except Exception:  # noqa: BLE001
            pass

    def _espera(self, a, b):
        fim = time.time() + random.uniform(a, b)
        while time.time() < fim:
            if self.parar is not None and self.parar.is_set():
                return
            time.sleep(0.5)

    URL_PORTAL = "https://esaj.tjsp.jus.br/esaj/portal.do?servico=740000"

    def _pagina_viva(self):
        """Se a aba da plataforma foi fechada (ou o Chrome reaberto), abre outra / reconecta."""
        try:
            if self.page is not None and not self.page.is_closed() and self._browser.is_connected():
                return
        except Exception:  # noqa: BLE001
            pass
        self.prog("A aba da plataforma no Chrome foi fechada; abrindo outra (não feche as abas que a plataforma abre).")
        try:
            if self._browser is None or not self._browser.is_connected():
                self._browser = self._pw.chromium.connect_over_cdp(URL_CDP)
            ctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
            self.page = ctx.new_page()
        except Exception as e:  # noqa: BLE001
            raise SessaoEncerrada("o Chrome da plataforma foi fechado — abra-o de novo pelo botão e clique em Iniciar") from e

    def _estado_pagina(self) -> tuple[bool, bool]:
        """(sem_login, captcha) olhando só a URL e o texto visível — não o HTML, que traz modelos escondidos."""
        url = self.page.url
        try:
            vis = self.page.inner_text("body", timeout=15000).lower()
        except Exception:  # noqa: BLE001
            vis = ""
        sem_login = "sajcas/login" in url or ("identificar-se" in vis and "sair" not in vis and "minha conta" not in vis)
        captcha = bool(self.page.query_selector("iframe[src*='recaptcha'], .g-recaptcha, #captcha"))
        return sem_login, captcha

    def _goto(self, url: str, timeout: int = 60000):
        """Navega e garante a sessão. Se precisar esperar login/CAPTCHA, volta ao endereço pedido depois."""
        self._pagina_viva()
        self.page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        if self._checar():
            self.page.goto(url, wait_until="domcontentloaded", timeout=timeout)

    def _checar(self) -> bool:
        """Sessão caiu ou CAPTCHA? Pausa até o advogado resolver no Chrome da plataforma (no máximo 30 min).
        Devolve True se precisou esperar."""
        sem_login, captcha = self._estado_pagina()
        if not sem_login and not captcha:
            return False
        self.prog("PAUSADO: " + ("faça o login no e-SAJ na janela do Chrome aberta pela plataforma (perfil próprio, "
                                 "não o seu Chrome de sempre)." if sem_login
                                 else "resolva a verificação (CAPTCHA) na janela do Chrome da plataforma.") +
                  " A leitura continua sozinha depois.")
        for k in range(120):
            if self.parar is not None and self.parar.is_set():
                raise SessaoEncerrada("interrompido")
            time.sleep(15)
            try:
                self._pagina_viva()
                if sem_login:  # confere a sessão no portal (o login pode ter sido feito em outra aba)
                    self.page.goto(self.URL_PORTAL, wait_until="domcontentloaded", timeout=60000)
                sem_login, captcha = self._estado_pagina()
            except SessaoEncerrada:
                raise
            except Exception:  # noqa: BLE001
                continue
            if not sem_login and not captcha:
                self.prog("Sessão retomada; continuando a leitura.")
                return True
        raise SessaoEncerrada("sessão do e-SAJ não foi retomada em 30 minutos")

    def abrir_processo(self, numero: str) -> dict:
        n = cnj_formatado(numero)
        url = ("https://esaj.tjsp.jus.br/cpopg/search.do?conversationId=&cbPesquisa=NUMPROC"
               f"&numeroDigitoAnoUnificado={n[:15]}&foroNumeroUnificado={n[-4:]}"
               f"&dadosConsulta.valorConsultaNuUnificado={n}&dadosConsulta.valorConsultaNuUnificado=UNIFICADO"
               "&dadosConsulta.tipoNuProcesso=UNIFICADO")
        self._goto(url)
        if "search.do" in self.page.url:  # lista de resultados: abre o primeiro
            link = self.page.query_selector("a.linkProcesso, a[href*='show.do']")
            if not link:
                return {"status": "não encontrado no e-SAJ 1º grau"}
            link.click()
            self.page.wait_for_load_state("domcontentloaded")
        texto = self.page.inner_text("body")
        if re.search(r"segredo de justi|sigilo", texto, re.I) and not self.page.query_selector("#linkPasta"):
            return {"status": "sigiloso"}
        pasta = self.page.eval_on_selector("#linkPasta", "a => a.href") if self.page.query_selector("#linkPasta") else ""
        principal, principal_href = "", ""
        m = re.search(r"Processo principal\s*\n?\s*(\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})", texto)
        if m:
            principal = m.group(1)
            principal_href = self.page.evaluate(
                "(n) => { const a = [...document.querySelectorAll('a')].find(x => (x.innerText || '').trim() === n); return a ? a.href : ''; }",
                principal) or ""
        incid = re.findall(r"(?:Cumprimento|Execu[cç][aã]o)\s+(?:Provis[oó]ri[oa]\s+)?de\s+senten\S*\s*\((\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4})\)",
                           texto, re.I)
        classe = (re.search(r"\n(Cumprimento de senten[^\n]*|Procedimento [^\n]*|Execu[^\n]*)\n", texto) or [None, ""])[1]
        return {"status": "ok" if pasta else "sem pasta digital", "pasta": pasta, "principal": principal, "principal_href": principal_href,
                "cumprimentos": [x for x in incid if x != n][:2], "classe": classe.strip()}

    def abrir_processo_por_link(self, href: str) -> dict:
        self._goto(href)
        texto = self.page.inner_text("body")
        if re.search(r"segredo de justi|sigilo", texto, re.I) and not self.page.query_selector("#linkPasta"):
            return {"status": "sigiloso"}
        pasta = self.page.eval_on_selector("#linkPasta", "a => a.href") if self.page.query_selector("#linkPasta") else ""
        return {"status": "ok" if pasta else "sem pasta digital", "pasta": pasta, "principal": "", "cumprimentos": []}

    def abrir_pasta(self, href: str) -> list[dict]:
        try:
            self._goto(href)  # o e-SAJ responde com o endereço da pasta digital em texto
        except SessaoEncerrada:
            raise
        except Exception as e:  # noqa: BLE001
            if "ERR_HTTP_RESPONSE_CODE_FAILURE" not in str(e):
                raise
            codigo, texto = "?", ""
            try:
                r = self.page.request.get(href, timeout=30000)
                codigo, texto = r.status, re.sub(r"<[^>]+>|\s+", " ", r.text())[:160].strip()
            except Exception:  # noqa: BLE001
                pass
            raise LimiteEsaj(f"o e-SAJ recusou abrir a pasta digital (HTTP {codigo}{': ' + texto if texto else ''})") from e
        alvo = self.page.inner_text("body").strip()
        if not alvo.startswith("http"):
            resposta = re.sub(r"\s+", " ", alvo)[:220] or "(página vazia)"
            # sessão expirada sem redirecionar para o login? confere no portal e espera, se for o caso
            self.page.goto(self.URL_PORTAL, wait_until="domcontentloaded", timeout=60000)
            if self._checar():
                return self.abrir_pasta(href)
            if re.search(r"limite|excedid|bloquead|muitas requisi|tente novamente mais tarde", resposta, re.I):
                raise LimiteEsaj(resposta)
            raise RuntimeError(f"o e-SAJ não abriu a pasta digital — resposta: {resposta}")
        if self.registrar:
            self.registrar()
        self._goto(alvo, timeout=90000)
        self.page.wait_for_selector("a.jstree-anchor[id^=pasta_]", timeout=60000)
        return self.page.evaluate(JS_LISTAR)

    def baixar_pdf(self, href: str, destino: Path, espera_max: int = 600) -> dict:
        """Abre a pasta digital, marca todas as peças, gera um PDF único no e-SAJ e grava em `destino`.
        O link do PDF gerado vale uma vez só: é lido direto, sem consulta prévia."""
        docs = self.abrir_pasta(href)
        pg = self.page
        pg.evaluate(JS_LIMPAR_URL)
        if not (pg.evaluate(JS_CLICAR_SEL, ["#selecionarButton"]) or pg.evaluate(JS_CLICAR, "Selecionar todas")
                or pg.evaluate(JS_CLICAR, "Todas")):
            raise RuntimeError("não achei o botão 'Todas' na pasta digital")
        time.sleep(1.5)
        if not (pg.evaluate(JS_CLICAR_SEL, ["#salvarButton"]) or pg.evaluate(JS_CLICAR, "Baixar PDF")):
            raise RuntimeError("não achei o botão 'Baixar PDF' na pasta digital")
        continuou = False
        for _ in range(40):  # janelas de opções (arquivo único; tarja/QR code) → Continuar
            time.sleep(1)
            if pg.evaluate(JS_URL_PDF):
                break
            pg.evaluate(JS_CLICAR, "Arquivo único")
            if pg.evaluate(JS_CLICAR_SEL, ["#botaoContinuar", "#botaoDocTarjaEQrcodeContinuar"]) or pg.evaluate(JS_CLICAR, "Continuar"):
                continuou = True
                time.sleep(1.5)
                if not pg.evaluate(JS_CLICAR_SEL, ["#botaoContinuar", "#botaoDocTarjaEQrcodeContinuar"]):
                    break
            elif continuou:
                break
        if not continuou and not pg.evaluate(JS_URL_PDF):
            raise RuntimeError("não achei o botão 'Continuar' na janela de geração do PDF")
        url, ini = "", time.time()
        while time.time() - ini < espera_max:
            if self.parar is not None and self.parar.is_set():
                raise SessaoEncerrada("interrompido")
            time.sleep(3)
            url = pg.evaluate(JS_URL_PDF)
            if url:
                break
            aviso = pg.evaluate(JS_AVISO)
            if aviso:
                raise RuntimeError(f"o e-SAJ não gerou o PDF: {aviso[:200]}")
        if not url:
            raise RuntimeError(f"o PDF não ficou pronto em {espera_max // 60} minutos (processo grande — baixe pelo e-mail do e-SAJ)")
        from urllib.parse import urljoin
        r = pg.context.request.get(urljoin(pg.url, url), timeout=600000)
        corpo = r.body()
        if r.status != 200 or not corpo.startswith(b"%PDF"):
            raise RuntimeError(f"o download do PDF falhou (HTTP {r.status})")
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp = destino.with_suffix(".parcial")
        tmp.write_bytes(corpo)
        tmp.replace(destino)
        return {"arquivo": destino.name, "bytes": len(corpo), "pecas": len(docs),
                "paginas": sum(len(d["paginas"]) for d in docs), "segundos": round(time.time() - ini)}

    def ler(self, rotulo: str, ocr: bool = False) -> tuple[str, bool]:
        r = self.page.evaluate(JS_LER, rotulo)
        if r.get("erro"):
            return "", False
        paginas = r["paginas"]
        texto = "\n".join(paginas)
        imagem = len(_limpo(texto)) < 60 * max(1, len(paginas))
        if imagem and ocr and self.p.get("ocr"):
            partes = []
            for i in range(1, min(len(paginas), 6) + 1):
                url = self.page.evaluate(JS_IMAGEM, [i, 2.2])
                if url:
                    partes.append(ocr_png(url))
            if any(partes):
                texto = "\n".join(partes)
        self._espera(1.5, 3.5)
        return texto, imagem


def _escolher(docs: list[dict], p: dict) -> dict:
    """Separa as peças que interessam, em ordem dos autos."""
    contratos, decisoes, iniciais, levant, diversos, calculos, impugnacoes, depositos = [], [], [], [], [], [], [], []
    for d in docs:
        if not d["paginas"]:
            continue
        tipo = d["tipo"]
        if TIPO_CONTRATO.search(tipo) and not re.search(r"honor|procura", tipo, re.I):
            contratos.append(d)
        elif re.search(r"habilita", tipo, re.I):
            diversos.insert(0, d)
        elif TIPO_DECISAO.search(tipo):
            decisoes.append(d)
        elif TIPO_LEVANT.search(tipo):
            levant.append(d)
        elif TIPO_IMPUGNACAO.search(tipo):
            impugnacoes.append(d)
        elif TIPO_DEPOSITO.search(tipo):
            depositos.append(d)
        elif TIPO_CALCULO.search(tipo):
            calculos.append(d)
        elif TIPO_INICIAL.search(tipo) and not iniciais:
            iniciais.append(d)
        elif TIPO_DIVERSOS.search(tipo):
            diversos.append(d)
    return {"contratos": contratos, "decisoes": decisoes[-p["max_decisoes"]:], "iniciais": iniciais,
            "levant": levant[-6:], "diversos": diversos[:p["max_diversos"]],
            "calculos": calculos[-3:], "impugnacoes": impugnacoes[-2:], "depositos": depositos[-2:]}


def ler_autos(leitor: LeitorEsaj, numero: str, nomes_ces: list[str]) -> tuple[str, dict]:
    """Lê um processo (e o principal/cumprimentos ligados). Devolve (status, dados)."""
    p = leitor.p
    fila, vistos = [cnj_formatado(numero)], set()
    res = {"autos_lidos": [], "pecas_lidas": 0}
    contrato, cobrado, levantado, homolog_docs, pecas_valor = {}, {}, 0.0, [], []
    titulos = []  # sentenças/acórdãos e decisões lidos (modo lista: título judicial e critérios de atualização)
    while fila and len(vistos) < 4:
        n = fila.pop(0)
        if n in vistos or not eh_tjsp(n):
            continue
        vistos.add(n)
        if eh_eproc(n):
            res["autos_lidos"].append(f"{n} (eproc)")
            if n == cnj_formatado(numero) and not fila:
                return "eproc (ainda não lido)", res
            continue
        info = leitor.abrir_processo(n)
        if info["status"] != "ok":
            res["autos_lidos"].append(f"{n} ({info['status']})")
            if n == cnj_formatado(numero) and info["status"] != "ok" and not fila:
                return info["status"], res
            continue
        docs = leitor.abrir_pasta(info["pasta"])
        esc = _escolher(docs, p)
        rank = 1 if re.search(r"cumprimento|execu", info.get("classe", ""), re.I) else 0

        def ordem(d, rank=rank):
            m = re.findall(r"\d+", d["paginas"][0])
            return (rank, int(m[0]) if m else 0)
        res["autos_lidos"].append(f"{n} ({len(docs)} peças)")
        for d in esc["contratos"] + esc["diversos"]:
            if contrato or p.get("coletar_titulo"):  # modo lista: não procura contrato de cessão
                break
            eh_contrato = d in esc["contratos"]
            texto, imagem = leitor.ler(d["paginas"][0], ocr=True if eh_contrato else False)
            res["pecas_lidas"] += 1
            if imagem and not eh_contrato and p.get("ocr"):
                continue  # 'Documentos diversos' digitalizado: só vale o OCR para contratos identificados
            c = extrair_contrato(texto, nomes_ces)
            if c:
                contrato = {**c, "fls_contrato": _fls(d["paginas"][0]), "processo_contrato": n,
                            "contrato_ocr": imagem, "tipo_peca_contrato": d["tipo"]}
            elif eh_contrato and imagem and not tesseract_disponivel():
                res["contrato_imagem_sem_ocr"] = f"{n} {_fls(d['paginas'][0])}"
        for d in esc["iniciais"]:
            if cobrado:
                break
            texto, _ = leitor.ler(d["paginas"][0])
            res["pecas_lidas"] += 1
            c = extrair_cobrado(texto)
            if c:
                cobrado = {**c, "fls_cobrado": _fls(d["paginas"][0]), "processo_cobrado": n}
            pecas_valor.append({"texto": texto, "tipo_regra": "inicial", "ordem": ordem(d), "tipo": d["tipo"],
                                "fls": f"{n} {_fls(d['paginas'][0])}"})
        for d in esc["decisoes"]:
            texto, _ = leitor.ler(d["paginas"][0])
            res["pecas_lidas"] += 1
            if p.get("coletar_titulo"):
                titulos.append({"texto": texto, "tipo": d["tipo"], "fls": f"{n} {_fls(d['paginas'][0])}",
                                "ordem": ordem(d), "processo": n, "classe": info.get("classe", "")})
            homolog_docs.append({"texto": texto, "fls": f"{n} {_fls(d['paginas'][0])}", "tipo": d["tipo"]})
            pecas_valor.append({"texto": texto, "tipo_regra": "decisao", "ordem": ordem(d), "tipo": d["tipo"],
                                "fls": f"{n} {_fls(d['paginas'][0])}"})
        for regra in ("calculos", "impugnacoes", "depositos"):
            for d in esc[regra]:
                texto, imagem = leitor.ler(d["paginas"][0])
                res["pecas_lidas"] += 1
                if not imagem:
                    pecas_valor.append({"texto": texto, "tipo_regra": {"calculos": "calculo", "impugnacoes": "impugnacao",
                                                                        "depositos": "deposito"}[regra],
                                        "ordem": ordem(d), "tipo": d["tipo"], "fls": f"{n} {_fls(d['paginas'][0])}"})
        for d in esc["levant"]:
            texto, _ = leitor.ler(d["paginas"][0])
            res["pecas_lidas"] += 1
            levantado += extrair_levantado(texto)
            if p.get("coletar_titulo"):
                res.setdefault("_levantamentos", []).append({"fls": f"{n} {_fls(d['paginas'][0])}", "valor": extrair_levantado(texto)})
        tem_tudo = (not p.get("coletar_titulo")) and bool(contrato) and bool(homolog_docs and extrair_homologado(homolog_docs) or extrair_ultimo_valor(pecas_valor))
        if p.get("seguir_principal") and not tem_tudo:
            for extra in ([info["principal"]] if info.get("principal") else []) + info.get("cumprimentos", []):
                if extra and extra not in vistos:
                    fila.append(extra)
        if leitor.parar is not None and leitor.parar.is_set():
            break
        if fila:
            leitor._espera(8, 15)
    res.update(contrato)
    res.update(cobrado)
    res.update(extrair_homologado(homolog_docs))
    res.update(extrair_ultimo_valor(pecas_valor))
    if p.get("buscar_antes") and contrato and not contrato.get("so_honorarios"):
        try:
            res.update(valor_antes_contrato(leitor, contrato["processo_contrato"], contrato["fls_contrato"], nomes_ces))
        except (SessaoEncerrada, LimiteEsaj):
            raise
        except Exception as e:  # noqa: BLE001
            res["valor_antes_busca"] = f"erro: {str(e)[:160]}"
    if p.get("coletar_titulo"):
        res["_titulos"] = titulos
    res["versao_leitura"] = VERSAO_LEITURA
    res["pastas_registradas"] = True
    if levantado:
        res["valor_levantado"] = round(levantado, 2)
    return "ok", res


# --------------------------------------------------------------------------- execução
def alvos(banco: BancoAdv, eid: int) -> list[str]:
    """Processos da cessionária no TJSP, os que atendem aos critérios primeiro."""
    ordem = {"Atende a todos os critérios": 0, "Atende parcialmente": 1}
    lin = []
    for n, d in banco.con.execute("SELECT numero_processo, dados FROM ces_proc WHERE exec_id=?", (eid,)):
        d = json.loads(d)
        if "Cession" in d.get("origem", "") and eh_tjsp(n):
            lin.append((ordem.get(d.get("situacao"), 2), n))
    return [n for _, n in sorted(lin)]


def executar(banco: BancoAdv, eid: int, params=None, progresso=None, parar: threading.Event | None = None,
             so_numeros: list[str] | None = None) -> None:
    from .cessionaria import BancoCes
    be = BancoEsaj(banco)
    p = {**PARAMS_PADRAO, **(params or {})}
    nomes = json.loads(BancoCes(banco).execucao(eid)["nomes"])

    def prog(m):
        be.log(eid, m)
        if progresso:
            progresso(m)

    so_antes = bool(p.get("so_antes"))
    anteriores = {}
    if so_antes:  # só busca o último valor antes do contrato nos processos já lidos que têm contrato
        for numero, status, dados, _ in be.resultados(eid):
            d = json.loads(dados)
            if status == "ok" and d.get("processo_contrato") and not d.get("so_honorarios") and \
                    (not d.get("valor_antes_busca") or d["valor_antes_busca"].startswith("erro")):
                anteriores[numero] = d
        pri = {n: i for i, n in enumerate(alvos(banco, eid))}
        lista = sorted(anteriores, key=lambda n: pri.get(n, 10**6))
        if so_numeros:
            quer = {re.sub(r"\D", "", n) for n in so_numeros}
            lista = [n for n in lista if n in quer]
    else:
        lista = [re.sub(r"\D", "", n) for n in so_numeros] if so_numeros else alvos(banco, eid)
    feitos = be.feitos(eid)
    antigos = set()
    if p.get("reler_antigos"):
        for numero, status, dados, _ in be.resultados(eid):
            if status == "ok" and json.loads(dados).get("versao_leitura", 1) < VERSAO_LEITURA:
                antigos.add(numero)
    fila = [n for n in lista if so_antes or so_numeros or n in antigos or feitos.get(n) not in ("ok", "sigiloso", "não encontrado no e-SAJ 1º grau",
                                                                  "eproc (ainda não lido)", "sem pasta digital")]
    be.estado(eid, "em andamento", p)
    prog(("Busca do último valor antes do contrato: " if so_antes else "Leitura dos autos no e-SAJ: ") +
         f"{len(lista)} processos no TJSP, {len(fila)} a ler. "
         f"Ritmo: 1 processo a cada {p['pausa_min']}-{p['pausa_max']} s; "
         + (f"até {p['limite_dia'] or 'sem limite de'} processos e {p['pastas_dia'] or 'sem limite de'} pastas digitais por dia"
            if (p['limite_dia'] or p['pastas_dia']) else "sem limite diário da plataforma")
         + f" (hoje já foram {be.pastas_hoje()} pastas).")
    if not tesseract_disponivel():
        prog("Aviso: Tesseract (OCR) não encontrado — contratos digitalizados ficam marcados para conferência manual.")
    leitor = LeitorEsaj(p, prog, parar)
    leitor.registrar = be.registrar_pasta
    try:
        leitor.conectar()
        erros_seguidos = 0

        def amanha(motivo: str) -> bool:
            """Espera até as 07:00 do dia seguinte (se configurado). Devolve False se deve parar."""
            if not p.get("retomar_auto"):
                be.estado(eid, "limite diário", p)
                prog(f"{motivo} Continue amanhã (botão Iniciar).")
                return False
            alvo = datetime.combine(date.fromordinal(date.today().toordinal() + 1), datetime.min.time()).replace(hour=7)
            be.estado(eid, "aguardando o dia seguinte", p)
            prog(f"{motivo} A leitura retoma sozinha amanhã às 07:00 — deixe a plataforma e a janela do Chrome abertas "
                 "(e o computador sem hibernar).")
            while datetime.now() < alvo:
                if parar is not None and parar.is_set():
                    be.estado(eid, "interrompida", p)
                    prog("Interrompido. Clique em Iniciar para continuar de onde parou.")
                    return False
                time.sleep(30)
            be.estado(eid, "em andamento", p)
            prog("Retomando a leitura.")
            return True

        i = 0
        while i < len(fila):
            n = fila[i]
            i += 1
            if parar is not None and parar.is_set():
                be.estado(eid, "interrompida", p)
                prog("Interrompido. Clique em Iniciar para continuar de onde parou.")
                return
            if (not so_numeros or so_antes) and ((p["limite_dia"] and be.hoje(eid) >= p["limite_dia"])
                                                  or (p["pastas_dia"] and be.pastas_hoje() >= p["pastas_dia"])):
                if not amanha(f"Limite diário atingido ({be.hoje(eid)} processos, {be.pastas_hoje()} pastas digitais hoje)."):
                    return
            def ler_um():
                if not so_antes:
                    return ler_autos(leitor, n, nomes)
                ant = anteriores[n]
                novo = valor_antes_contrato(leitor, ant["processo_contrato"], ant.get("fls_contrato", ""), nomes)
                return "ok", {**ant, **novo, "pastas_registradas": True, "versao_leitura": VERSAO_LEITURA}
            try:
                try:
                    status, dados = ler_um()
                except (SessaoEncerrada, LimiteEsaj):
                    raise
                except Exception as e1:  # noqa: BLE001
                    if "closed" not in str(e1).lower() and "target" not in str(e1).lower():
                        raise
                    leitor._pagina_viva()
                    status, dados = ler_um()
            except SessaoEncerrada as e:
                be.estado(eid, "interrompida", p)
                prog(f"Parado: {e}.")
                return
            except LimiteEsaj as e:
                i -= 1  # o processo não foi lido; volta para a fila
                if not amanha(f"O TJSP limitou as consultas à pasta digital: {e}."):
                    return
                continue
            except Exception as e:  # noqa: BLE001
                log.exception("Falha em %s", n)
                status, dados = "erro", {"erro": str(e)[:400]}
            if so_antes and status == "erro":
                dados = {**anteriores[n], "valor_antes_busca": "erro: " + dados.get("erro", "")[:160]}
                status = "ok"
                erros_seguidos += 1
                if erros_seguidos >= 3:
                    be.salvar(eid, n, status, dados)
                    be.estado(eid, "interrompida", p)
                    prog(f"PARADO após 3 erros seguidos. Último erro: {dados['valor_antes_busca']} — confira o login no Chrome "
                         "da plataforma e clique em Iniciar.")
                    return
            elif status == "erro":
                erros_seguidos += 1
                if erros_seguidos >= 3:
                    be.salvar(eid, n, status, dados)
                    be.estado(eid, "interrompida", p)
                    prog(f"PARADO após 3 erros seguidos. Último erro: {dados.get('erro', '')} — confira se está logado na "
                         "janela do Chrome da plataforma e se o e-SAJ mostra algum aviso; depois clique em Iniciar.")
                    return
            else:
                erros_seguidos = 0
            be.salvar(eid, n, status, dados)
            achado = ", ".join(x for x in (
                f"preço R$ {dados['preco']:,.2f}" if dados.get("preco") else "",
                f"homologado R$ {dados['valor_homologado']:,.2f}" if dados.get("valor_homologado") else "",
                f"cobrado R$ {dados['valor_cobrado']:,.2f}" if dados.get("valor_cobrado") and not so_antes else "",
                f"antes do contrato R$ {dados['valor_antes']:,.2f} ({dados.get('valor_antes_tipo', '')})" if dados.get("valor_antes")
                else (f"antes do contrato: {dados['valor_antes_busca']}" if so_antes and dados.get("valor_antes_busca") else "")) if x)
            prog(f"{i}/{len(fila)} · {cnj_formatado(n)} · {status}" + (f" · {achado}" if achado else "")
                 + (f" · {dados.get('erro', '')[:160]}" if status == "erro" else ""))
            if i < len(fila):
                leitor._espera(p["pausa_min"], p["pausa_max"])
        be.estado(eid, "concluída", p)
        n_ok = sum(1 for s in be.feitos(eid).values() if s == "ok")
        prog(f"Leitura concluída ({n_ok} processos lidos). Clique em 'Aplicar aos resultados' e gere o Excel.")
    except Exception as e:  # noqa: BLE001
        be.estado(eid, "erro", p)
        prog(f"Erro: {e}")
        raise
    finally:
        leitor.fechar()


# --------------------------------------------------------------------------- cópia integral (principal + cumprimento)
PASTA_AUTOS = Path("dados") / "autos"


def baixar_par(leitor: LeitorEsaj, numero: str, pasta: Path = PASTA_AUTOS) -> tuple[str, dict]:
    """Baixa a cópia integral do processo principal e do cumprimento/execução de sentença ligados a `numero`."""
    n = cnj_formatado(numero)
    if eh_eproc(n):
        return "eproc (não baixado)", {}
    info = leitor.abrir_processo(n)
    if info["status"] != "ok":
        return info["status"], {}
    if info.get("principal"):
        par = [(cnj_formatado(info["principal"]), "principal", None), (n, "cumprimento", info)]
    else:
        par = [(n, "principal", info)] + [(cnj_formatado(c), "cumprimento", None) for c in info.get("cumprimentos", [])[:2]]
    res = {"arquivos": [], "faltou": []}
    for proc, papel, inf in par:
        destino = pasta / f"{proc}.pdf"
        if destino.exists() and destino.stat().st_size > 10_000:
            res["arquivos"].append({"processo": proc, "papel": papel, "arquivo": destino.name, "bytes": destino.stat().st_size, "ja_existia": True})
            continue
        if eh_eproc(proc):
            res["faltou"].append(f"{proc} ({papel}, eproc)")
            continue
        if not inf:
            inf = leitor.abrir_processo(proc)
            if inf["status"] != "ok" and papel == "principal":
                time.sleep(5)  # o e-SAJ às vezes devolve a lista de resultados vazia: tenta de novo
                inf = leitor.abrir_processo(proc)
                href = (par[1][2] or {}).get("principal_href") if len(par) > 1 else ""
                if inf["status"] != "ok" and href:  # último recurso: o link "Processo principal" da página do cumprimento
                    inf = leitor.abrir_processo_por_link(href)
        if inf["status"] != "ok":
            res["faltou"].append(f"{proc} ({papel}, {inf['status']})")
            continue
        r = leitor.baixar_pdf(inf["pasta"], destino)
        res["arquivos"].append({"processo": proc, "papel": papel, **r})
        leitor._espera(5, 12)
    if not any(a["papel"] == "cumprimento" for a in res["arquivos"]):
        res["faltou"].append("cumprimento/execução de sentença não localizado no e-SAJ")
    status = "ok" if len(res["arquivos"]) >= 2 else ("parcial" if res["arquivos"] else "sem arquivo")
    return status, res


def alvos_download(banco: BancoAdv, eid: int) -> list[str]:
    """Processos já lidos que têm contrato de cessão nos autos (os que atendem aos critérios primeiro)."""
    be = BancoEsaj(banco)
    com_contrato = {n for n, st, d, _ in be.resultados(eid) if st == "ok" and json.loads(d).get("processo_contrato")}
    return [n for n in alvos(banco, eid) if n in com_contrato]


def executar_download(banco: BancoAdv, eid: int, params=None, progresso=None, parar: threading.Event | None = None,
                      so_numeros: list[str] | None = None, pasta: Path = PASTA_AUTOS) -> None:
    be = BancoEsaj(banco)
    p = {**PARAMS_PADRAO, **(params or {})}

    def prog(m):
        be.log(eid, m)
        if progresso:
            progresso(m)
    lista = [re.sub(r"\D", "", n) for n in so_numeros] if so_numeros else alvos_download(banco, eid)
    feitos = {r[0]: r[1] for r in be.con.execute("SELECT numero, status FROM esaj_download WHERE exec_id=?", (eid,))}
    fila = [n for n in lista if so_numeros or feitos.get(n) not in ("ok", "eproc (não baixado)", "sigiloso")]
    hoje = lambda: be.con.execute("SELECT count(*) FROM esaj_download WHERE exec_id=? AND ts LIKE ?",  # noqa: E731
                                  (eid, date.today().isoformat() + "%")).fetchone()[0]
    be.estado(eid, "baixando cópias", p)
    prog(f"Download da cópia integral (principal + cumprimento): {len(lista)} processos, {len(fila)} a baixar, "
         f"para a pasta {pasta.resolve()}. "
         + (f"Até {p['pastas_dia']} pastas digitais por dia" if p["pastas_dia"] else "Sem limite diário da plataforma")
         + f" (hoje já foram {be.pastas_hoje()}).")
    leitor = LeitorEsaj(p, prog, parar)
    leitor.registrar = be.registrar_pasta
    try:
        leitor.conectar()
        erros, i = 0, 0
        while i < len(fila):
            n = fila[i]
            i += 1
            if parar is not None and parar.is_set():
                be.estado(eid, "interrompida", p)
                prog("Interrompido. Clique em Iniciar para continuar de onde parou.")
                return
            bloqueio_tjsp = False
            if (p["limite_dia"] and hoje() >= p["limite_dia"]) or (p["pastas_dia"] and be.pastas_hoje() + 2 > p["pastas_dia"]):
                if not p.get("retomar_auto"):
                    be.estado(eid, "limite diário", p)
                    prog("Limite diário atingido. Continue amanhã (botão Iniciar).")
                    return
                alvo = datetime.combine(date.fromordinal(date.today().toordinal() + 1), datetime.min.time()).replace(hour=7)
                be.estado(eid, "aguardando o dia seguinte", p)
                prog("Limite diário atingido. O download retoma sozinho amanhã às 07:00 (deixe a plataforma e o Chrome abertos).")
                while datetime.now() < alvo:
                    if parar is not None and parar.is_set():
                        be.estado(eid, "interrompida", p)
                        return
                    time.sleep(30)
                be.estado(eid, "baixando cópias", p)
            try:
                try:
                    status, dados = baixar_par(leitor, n, pasta)
                except (SessaoEncerrada, LimiteEsaj):
                    raise
                except Exception as e1:  # noqa: BLE001
                    if "closed" not in str(e1).lower() and "target" not in str(e1).lower():
                        raise
                    leitor._pagina_viva()
                    status, dados = baixar_par(leitor, n, pasta)
            except SessaoEncerrada as e:
                be.estado(eid, "interrompida", p)
                prog(f"Parado: {e}.")
                return
            except LimiteEsaj as e:
                i -= 1  # o processo não foi baixado; volta para a fila
                if not p.get("retomar_auto"):
                    be.estado(eid, "bloqueio do TJSP", p)
                    prog(f"O TJSP bloqueou a pasta digital: {e}. Clique em Iniciar mais tarde.")
                    return
                be.estado(eid, "aguardando liberação do TJSP", p)
                prog(f"O TJSP bloqueou a pasta digital ({e}). A plataforma tenta de novo a cada 30 minutos "
                     "(deixe a plataforma e o Chrome abertos).")
                fim = time.time() + 1800
                while time.time() < fim:
                    if parar is not None and parar.is_set():
                        be.estado(eid, "interrompida", p)
                        return
                    time.sleep(15)
                be.estado(eid, "baixando cópias", p)
                continue
            except Exception as e:  # noqa: BLE001
                log.exception("Falha no download de %s", n)
                status, dados = "erro", {"erro": str(e)[:400]}
            erros = erros + 1 if status == "erro" else 0
            be.con.execute("INSERT OR REPLACE INTO esaj_download VALUES (?,?,?,?,?)",
                           (eid, n, status, json.dumps(dados, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")))
            be.con.commit()
            arqs = ", ".join(f"{a['papel']} {a['bytes'] / 1e6:.1f} MB" for a in dados.get("arquivos", []))
            prog(f"{i}/{len(fila)} · {cnj_formatado(n)} · {status}" + (f" · {arqs}" if arqs else "")
                 + (f" · falta: {'; '.join(dados['faltou'])}" if dados.get("faltou") else "")
                 + (f" · {dados.get('erro', '')[:160]}" if status == "erro" else ""))
            if erros >= 3:
                be.estado(eid, "interrompida", p)
                prog("PARADO após 3 erros seguidos — confira o login no Chrome da plataforma e clique em Iniciar.")
                return
            if i < len(fila):
                leitor._espera(p["pausa_min"], p["pausa_max"])
        be.estado(eid, "concluída", p)
        prog(f"Download concluído. Arquivos em {pasta.resolve()}.")
    finally:
        leitor.fechar()


def downloads(banco: BancoAdv, eid: int):
    BancoEsaj(banco)
    return banco.con.execute("SELECT numero, status, dados, ts FROM esaj_download WHERE exec_id=?", (eid,)).fetchall()


# --------------------------------------------------------------------------- aplicar aos resultados
def aplicar(banco: BancoAdv, eid: int) -> int:
    """Grava os valores lidos nos autos em cada processo da busca e refaz a comparação.
    Prioridade do valor final: homologado nos autos > homologado no DJEN > valor cobrado no cumprimento (autos) >
    o que já havia. Valor pago: preço do contrato nos autos > o que já havia."""
    be = BancoEsaj(banco)
    n = 0
    for numero, status, dados, _ in be.resultados(eid):
        if status != "ok":
            continue
        e = json.loads(dados)
        r = banco.con.execute("SELECT alvo_id, dados FROM ces_proc WHERE exec_id=? AND numero_processo=?", (eid, numero)).fetchone()
        if not r:
            continue
        d = json.loads(r[1])
        for k in [k for k in d if k.startswith("autos_")]:
            d.pop(k)
        d.update({"autos_" + k: v for k, v in e.items()})
        final, base = None, ""
        if e.get("valor_homologado"):
            final, base = e["valor_homologado"], f"Homologado pelo juízo — autos ({e.get('fls_homologado', '')})"
        elif d.get("valor_homologado"):
            final, base = d["valor_homologado"], "Homologado pelo juízo (DJEN)"
        elif e.get("ultimo_valor"):
            final, base = e["ultimo_valor"], f"Último valor indicado nos autos — {e['ultimo_valor_tipo']} ({e.get('ultimo_valor_peca', '')})"
        elif e.get("valor_cobrado"):
            final, base = e["valor_cobrado"], f"Valor cobrado no cumprimento — autos ({e.get('fls_cobrado', '')})"
        pago, origem = None, ""
        if e.get("preco") and not e.get("so_honorarios"):
            pago, origem = e["preco"], f"Contrato de cessão nos autos ({e.get('processo_contrato', '')} {e.get('fls_contrato', '')})"
        if final:
            d["valor_final"], d["base_valor_final"] = final, base
        if pago:
            d["valor_pago_cessao"], d["origem_valor_pago"] = pago, origem
        vf, vp = d.get("valor_final"), d.get("valor_pago_cessao")
        if isinstance(vf, (int, float)) and isinstance(vp, (int, float)) and vf and vp:
            d["diferenca_valor"] = round(vf - vp, 2)
            d["diferenca_pct"] = round(100 * (vf - vp) / vf, 1)
        banco.con.execute("UPDATE ces_proc SET dados=? WHERE exec_id=? AND numero_processo=? AND alvo_id=?",
                          (json.dumps(d, ensure_ascii=False), eid, numero, r[0]))
        n += 1
    banco.con.commit()
    return n


def abrir_chrome() -> str:
    """Abre o Chrome com o perfil do e-SAJ e a porta de depuração local (só Windows)."""
    import os
    import subprocess
    pasta = Path(__file__).resolve().parent.parent
    bat = pasta / "abrir_chrome_esaj.bat"
    if os.name == "nt" and bat.exists():
        subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(pasta))
        return "Chrome aberto. Faça o login no e-SAJ (certificado ou CPF/senha) e volte aqui."
    return "Rode o arquivo abrir_chrome_esaj.bat na pasta da plataforma."


def chrome_conectado() -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(URL_CDP + "/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False
