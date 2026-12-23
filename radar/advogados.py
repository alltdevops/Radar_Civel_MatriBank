"""Top advogados de autores contra as empresas mapeadas (alvos.yaml) e o resultado dos processos.

Etapas (todas com dados reais do DJEN; nada é inventado):

1. Amostra: para cada empresa, alguns dias recentes do DJEN (páginas sorteadas em cada dia).
   Cada publicação traz os advogados intimados. Separa o lado de cada advogado:
     - publicação endereçada só a pessoas jurídicas (a empresa)  -> advogado da defesa;
     - publicação endereçada só a pessoas físicas               -> advogado do autor;
     - texto da decisão com "AUTOR: Fulano  ADVOGADO(A): Beltrano" -> lado declarado.
2. Verificação: para os candidatos mais frequentes sem lado claro, lê as publicações do próprio
   advogado (consulta por OAB) e conta as endereçadas só a pessoas físicas × só a empresas.
3. Dimensionamento: para os advogados de autor, conta no DJEN as publicações de cada um contra
   cada empresa no período (filtro OAB + nome da parte).
4. Carteira: para os mais volumosos, traz TODAS as publicações (OAB + empresa) do período,
   agrupa por processo, confere se a empresa é ré e classifica fase e resultado.
5. Top 3 = mais processos distintos contra as empresas mapeadas.
"""
from __future__ import annotations

import logging
import random
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable

from .djen import ClienteDJEN, Comunicacao
from .texto import limpar_html, normalizar, normalizar_preservando_posicoes

log = logging.getLogger(__name__)
Progresso = Callable[[str], None]
LIMITE_API = 10000

# ----------------------------------------------------------------- advogados e partes

RX_PJ = re.compile(
    r"\b(s\s?/?\s?a|ltda|banco|eireli|segur\w*|companhia|cia|linhas|aereas?|fundo|associa\w*|minist\w*|"
    r"estado|municipio|uniao|instituto|fazenda|empresa|servic\w*|participa\w*|comercio|tele\w*|energia|"
    r"condominio|cooperativ\w*|federa\w*|sindicato|agencia|constru\w*|incorpora\w*|distribui\w*|industria\w*|"
    r"hospital|universidade|faculdade|sociedade|educacional|limitada|me|epp|pagamentos|financeira|credito|"
    r"investimentos?|capitaliza\w*|consorcio|holding|bradesco|itau|santander|facebook|meta|gol|latam|tam|azul|"
    r"inss|detran|prefeitura|defensoria|caixa)\b")


def eh_pj(nome: str) -> bool:
    return bool(RX_PJ.search(normalizar(nome)))


def chave_adv(nome: str) -> str:
    n = normalizar(nome)
    n = re.sub(r".*registrad[oa]\s*\(a\)\s*civilmente\s+como\s+", "", n)
    n = re.sub(r".*registrad[oa]\s+civilmente\s+como\s+", "", n)
    n = re.sub(r"\b(dr|dra)\.?\s+", "", n)
    return re.sub(r"[^a-z ]", "", n).strip()


def advogados_da(c: Comunicacao) -> list[dict]:
    out = []
    for a in (c.bruto.get("destinatarioadvogados") or []):
        adv = a.get("advogado", a) if isinstance(a, dict) else {}
        nome = adv.get("nome") or ""
        if not nome:
            continue
        oab = f"{(adv.get('numero_oab') or '').strip()}/{(adv.get('uf_oab') or '').strip()}".strip("/")
        out.append({"chave": chave_adv(nome), "nome": nome.split(" REGISTRAD")[0].strip(), "oab": oab})
    return out


def lado_destinatarios(dest: list[dict]) -> str:
    """'PJ' se só empresas/órgãos foram intimados, 'PF' se só pessoas físicas, senão 'misto'."""
    if not dest:
        return "?"
    pj = [eh_pj(d.get("nome", "")) for d in dest]
    if all(pj):
        return "PJ"
    if not any(pj):
        return "PF"
    return "misto"


# Blocos "PAPEL: Parte ... ADVOGADO(A): Nome (OAB ...)" (eproc, TST, PJe)
RX_PAPEL = re.compile(
    r"\b(autor(?:a|es|as)?|requerentes?|reclamantes?|exequentes?|promoventes?|impetrantes?|"
    r"reu|re|reus|requerid[oa]s?|reclamad[oa]s?|executad[oa]s?|promovid[oa]s?|demandad[oa]s?|"
    r"apelantes?|apelad[oa]s?|recorrentes?|recorrid[oa]s?|agravantes?|agravad[oa]s?|embargantes?|embargad[oa]s?)"
    r"\s*:\s*")
RX_ADV_TXT = re.compile(r"\badvogad[oa]s?(?:\s*\(a\))?\s*:\s*(?:dra?\.?\s+)?([a-z][a-z .'-]{4,80}?)\s*(?=\(oab|\-|advogad|$|\b[a-z]+\s*:)")
RX_ADV_DO = re.compile(r"\badvogad[oa]s?\s+do\(a\)\s+([a-z]+)\s*:\s*([a-z0-9 .,'/-]{4,300}?)(?=\s+advogad|\s+[a-z()]+\s*:|$)")


def lados_no_texto(texto: str, nomes_empresa: list[str]) -> dict[str, str]:
    """{chave_advogado: 'autor'|'empresa'} quando o texto diz quem cada advogado representa."""
    t = normalizar(limpar_html(texto))
    if "advogad" not in t:
        return {}
    emp = [normalizar(n) for n in nomes_empresa]
    out: dict[str, str] = {}

    def lado_da_parte(parte: str) -> str:
        p = parte.strip()
        if any(e and e in p for e in emp) or eh_pj(p):
            return "empresa"
        return "autor"

    marcas = [(m.start(), "papel", m) for m in RX_PAPEL.finditer(t)] + \
             [(m.start(), "adv", m) for m in RX_ADV_TXT.finditer(t)]
    marcas.sort(key=lambda x: x[0])
    parte_atual = None
    for i, (pos, tipo, m) in enumerate(marcas):
        if tipo == "papel":
            fim = marcas[i + 1][0] if i + 1 < len(marcas) else min(len(t), m.end() + 150)
            parte_atual = t[m.end():min(fim, m.end() + 150)]
        elif parte_atual is not None:
            k = chave_adv(m.group(1))
            if len(k.split()) >= 2:
                out.setdefault(k, lado_da_parte(parte_atual))
    for m in RX_ADV_DO.finditer(t):
        papel = m.group(1)
        lado = "autor" if re.match(r"(autor|requerente|reclamante|exequente|promovente|impetrante)", papel) else (
            "empresa" if re.match(r"(reu|re|requerid|reclamad|executad|promovid|demandad)", papel) else "")
        if not lado:
            continue
        for nome in re.split(r",|\be\b", m.group(2)):
            nome = re.split(r"\s+-\s+|\s+oab|\s+[a-z]{2}\d", nome)[0]
            k = chave_adv(nome)
            if len(k.split()) >= 2:
                out.setdefault(k, lado)
    return out


def casa_chave(k: str, chaves: set[str]) -> str | None:
    """Liga o nome lido no texto ao nome do cadastro do DJEN (às vezes vem abreviado)."""
    if k in chaves:
        return k
    for c in chaves:
        if c.startswith(k) or k.startswith(c):
            return c
    return None


# ----------------------------------------------------------------- estatísticas por advogado

@dataclass
class Estat:
    nome: str = ""
    oabs: Counter = field(default_factory=Counter)
    processos: dict = field(default_factory=lambda: defaultdict(set))  # alvo_id -> {processos}
    ev: Counter = field(default_factory=Counter)  # pf_excl, pj_excl, txt_autor, txt_empresa

    def n_proc(self) -> int:
        return sum(len(v) for v in self.processos.values())


def acumular(est: dict[str, Estat], c: Comunicacao, alvo_id: str | None, nomes_empresa: list[str]) -> None:
    advs = advogados_da(c)
    if not advs:
        return
    lado = lado_destinatarios(c.destinatarios)
    txt = lados_no_texto(c.texto, nomes_empresa) if c.texto else {}
    chaves = {a["chave"] for a in advs}
    lados_txt = {}
    for k, v in txt.items():
        kk = casa_chave(k, chaves)
        if kk:
            lados_txt[kk] = v
    for a in advs:
        e = est.setdefault(a["chave"], Estat(nome=a["nome"]))
        if a["oab"]:
            e.oabs[a["oab"]] += 1
        if alvo_id:
            e.processos[alvo_id].add(c.numero_processo)
        if lado == "PF":
            e.ev["pf_excl"] += 1
        elif lado == "PJ":
            e.ev["pj_excl"] += 1
        if a["chave"] in lados_txt:
            e.ev["txt_" + lados_txt[a["chave"]]] += 1


def decidir_lado(ev: Counter) -> tuple[str, str]:
    """('autor'|'empresa'|'indefinido', motivo)."""
    pf, pj, ta, te = ev["pf_excl"], ev["pj_excl"], ev["txt_autor"], ev["txt_empresa"]
    motivo = (f"{pf} publicação(ões) endereçada(s) só a pessoas físicas; {pj} só a empresas; "
              f"texto das decisões: {ta}× pelo autor, {te}× pela empresa")
    if ta >= 2 and te == 0 and pj <= pf + ta:
        return "autor", motivo
    if te >= 2 and ta == 0:
        return "empresa", motivo
    if pf >= 5 and pf >= 2 * pj and te <= ta:
        return "autor", motivo
    if pf >= 3 and pj == 0 and te == 0:  # intimado sozinho com pessoas físicas e nunca só com empresas
        return "autor", motivo
    if pj >= 3 and pj >= 2 * pf:
        return "empresa", motivo
    if pj >= 1 and pf == 0 and ta == 0:
        return "empresa", motivo
    return "indefinido", motivo


# ----------------------------------------------------------------- DJEN: amostra e contagens

def dias_uteis_espalhados(fim: date, n: int, janela: int) -> list[date]:
    dias = [fim - timedelta(days=i) for i in range(janela)]
    dias = [d for d in dias if d.weekday() < 5]
    if len(dias) <= n:
        return dias
    passo = len(dias) / n
    return [dias[int(i * passo)] for i in range(n)]


def ultima_pagina(cli: ClienteDJEN, filtros: dict, total: int) -> int:
    """Nº de páginas do filtro. Acima de 10.000 o 'count' para no teto, então sonda as páginas."""
    por = cli.itens
    if total < LIMITE_API:
        return max(1, -(-total // por))
    lo, hi = LIMITE_API // por, LIMITE_API // por * 2
    while hi <= 2000:  # dobra até achar página que não existe
        if not cli.sonda(filtros, hi):
            break
        lo, hi = hi, hi * 2
    while hi - lo > 1:
        meio = (lo + hi) // 2
        if cli.sonda(filtros, meio):
            lo = meio
        else:
            hi = meio
    return lo


def amostrar(cli: ClienteDJEN, alvos, dias: int, paginas_por_dia: int, janela_dias: int,
             fim: date, progresso: Progresso, parar: threading.Event | None = None,
             semente: int = 7) -> tuple[dict[str, Estat], dict]:
    rnd = random.Random(semente)
    est: dict[str, Estat] = {}
    resumo = {}
    for a in alvos:
        n_com = 0
        for d in dias_uteis_espalhados(fim, dias, janela_dias):
            for nome in a.nomes_djen:
                if parar is not None and parar.is_set():
                    return est, resumo
                f = {"nomeParte": nome, "dataDisponibilizacaoInicio": d.isoformat(), "dataDisponibilizacaoFim": d.isoformat()}
                try:
                    total, itens = cli.pagina(f, 1)
                    if not total:
                        continue
                    npag = ultima_pagina(cli, f, total)
                    quota = max(1, paginas_por_dia // len(a.nomes_djen))
                    escolhidas = sorted(rnd.sample(range(1, npag + 1), min(quota, npag)))
                    for p in escolhidas:
                        its = itens if p == 1 else cli.pagina(f, p)[1]
                        for it in its:
                            acumular(est, Comunicacao.de_json(it), a.id, a.nomes_polo)
                            n_com += 1
                except RuntimeError as e:  # DJEN ocupado num dia: segue com os demais
                    progresso(f"Amostra · {a.nome} · {d:%d/%m/%Y}: DJEN não respondeu ({e}); dia pulado")
                    continue
                progresso(f"Amostra · {a.nome} · {d:%d/%m/%Y}: {len(escolhidas)} de ~{npag} página(s)")
        resumo[a.id] = n_com
    return est, resumo


def verificar_por_oab(cli: ClienteDJEN, e: Estat, inicio: date, fim: date, paginas: int, nomes_empresa: list[str]) -> Counter:
    """Lê as publicações do próprio advogado (consulta por OAB) e soma as evidências de lado."""
    ev = Counter()
    for oab, _ in e.oabs.most_common(2):
        num, _, uf = oab.partition("/")
        if not num or not uf:
            continue
        f = {"numeroOab": re.sub(r"\D", "", num) or num, "ufOab": uf,
             "dataDisponibilizacaoInicio": inicio.isoformat(), "dataDisponibilizacaoFim": fim.isoformat()}
        for p in range(1, paginas + 1):
            _, its = cli.pagina(f, p)
            tmp: dict[str, Estat] = {}
            for it in its:
                acumular(tmp, Comunicacao.de_json(it), None, nomes_empresa)
            k = chave_adv(e.nome)
            alvo = tmp.get(k) or next((v for kk, v in tmp.items() if casa_chave(kk, {k})), None)
            if alvo:
                ev.update(alvo.ev)
            if len(its) < cli.itens:
                break
    return ev


def contar(cli: ClienteDJEN, filtros: dict, ini: date, fim: date) -> int:
    f = {**filtros, "dataDisponibilizacaoInicio": ini.isoformat(), "dataDisponibilizacaoFim": fim.isoformat(),
         "pagina": 1, "itensPorPagina": 1}
    js = cli._get(f)
    total = int(js.get("count") or 0)
    if total >= LIMITE_API and ini < fim:
        meio = ini + (fim - ini) // 2
        return contar(cli, filtros, ini, meio) + contar(cli, filtros, meio + timedelta(days=1), fim)
    return total


def janelas_mensais(ini: date, fim: date) -> list[tuple[date, date]]:
    out, d = [], ini
    while d <= fim:
        prox = (d.replace(day=1) + timedelta(days=32)).replace(day=1)
        f = min(fim, prox - timedelta(days=1))
        out.append((d, f))
        d = f + timedelta(days=1)
    return out


def percorrer(cli: ClienteDJEN, filtros: dict, ini: date, fim: date, parar=None):
    """Todas as publicações do filtro no período (divide a janela se passar de 9.000)."""
    f = {**filtros, "dataDisponibilizacaoInicio": ini.isoformat(), "dataDisponibilizacaoFim": fim.isoformat()}
    total, itens = cli.pagina(f, 1)
    if total > 9000 and ini < fim:
        meio = ini + (fim - ini) // 2
        yield from percorrer(cli, filtros, ini, meio, parar)
        yield from percorrer(cli, filtros, meio + timedelta(days=1), fim, parar)
        return
    yield from itens
    p = 2
    while len(itens) == cli.itens:
        if parar is not None and parar.is_set():
            return
        _, itens = cli.pagina(f, p)
        yield from itens
        p += 1


# ----------------------------------------------------------------- fase e resultado do processo

FASES = ["Sem sentença identificada", "Sentença", "Acórdão (recurso julgado)", "Trânsito em julgado",
         "Cumprimento de sentença", "Pagamento / alvará"]
FAV, PARC, DESF, ACORDO, SEM_MERITO, INDET = ("Favorável ao autor", "Parcialmente favorável ao autor",
                                              "Desfavorável ao autor", "Acordo homologado",
                                              "Extinto sem resolução do mérito", "Indeterminado")

_OUTRO_PEDIDO = r"(?!.{0,80}?(pedido contraposto|reconvenc|embargos|impugnac|excecao de pre|incidente))"
RX_SENT_PARC = re.compile(r"\bjulg(?:o|a|ar)\s+(?:(?:parcialmente|em parte)\s+procedentes?|procedentes?\s+em\s+parte)" + _OUTRO_PEDIDO)
RX_SENT_PROC = re.compile(r"\bjulg(?:o|a|ar)\s+(?:(?:totalmente|integralmente)\s+)?procedentes?\b(?!\s+em\s+parte)" + _OUTRO_PEDIDO)
RX_SENT_IMPROC = re.compile(r"\bjulg(?:o|a|ar)\s+(?:totalmente\s+|integralmente\s+)?improcedentes?\b" + _OUTRO_PEDIDO)
RX_SEM_MERITO = re.compile(r"\b(?:extingo|julgo extint[oa]|declaro extint[oa]|extinto)\b.{0,80}sem (?:resolucao|julgamento|exame) d[oe] merito"
                           r"|\bindefiro a peticao inicial|\bhomologo\b.{0,40}\bdesistencia")
RX_ACORDO = re.compile(r"\bhomolog\w*[\s,]+(?:por sentenca[\s,]+)?(?:\w+[\s,]+){0,3}?(?:acordo|transacao)\b")
RX_PROV_NEG = re.compile(r"\b(?:negaram|nego|negou|negar|nega-se|negando)\s+(?:\w+\s+){0,2}?provimento"
                         r"|\brecursos?\s+(?:\w+\s+){0,3}?(?:nao provid[oa]s?|desprovid[oa]s?|improvid[oa]s?)")
RX_PROV_SIM = re.compile(r"\b(?:deram|dou|deu|dar|da-se|dando)\s+(?:\w+\s+){0,2}?provimento"
                         r"|\brecursos?\s+(?:\w+\s+){0,3}?(?:parcialmente\s+)?provid[oa]s?\b")
RX_PARCIAL_PROV = re.compile(r"parcial provimento|provimento parcial|provimento em parte|parcialmente provid")
RX_CONTEXTO_ACORDAO = re.compile(r"acordam|acordao|por unanimidade|v\.\s?u\.|turma|camara|relator|magistrado\(a\)|sessao de julgamento|decisao monocratica")
# ementas citadas como jurisprudência terminam com a referência do julgado
RX_REFERENCIA = re.compile(r"\((?:stj|stf|tj\w*|trf\w*|tst|trt\w*|resp|agint|aresp|ac|apl|ri|rese?)\b|data de julgamento|"
                           r"relator\(?a?\)?\s*\.?:|\brel\.\s|\bdje\b|julgado em \d|publicad\w* em \d")
RX_CITACAO_STF = re.compile(r"(repercussao geral|tema \d+|recurso extraordinario|recurso especial repetitivo).{0,200}$")
RX_APELANTE = re.compile(r"\b(?:apelantes?|recorrentes?|agravantes?|embargantes?)\s*:\s*(.{3,160}?)\s*(?:-\s*|\s)(?:apelad|recorrid|agravad|embargad|advogad|magistrad|relator|\(|$)")
RX_REC_EMPRESA = re.compile(r"recurso\w*\s+(?:\w+\s+){0,3}?(?:interposto\w*\s+)?(?:pel[ao]|d[ao])\s+(?:parte\s+)?(?:re|reu|requerid\w*|reclamad\w*|demandad\w*|promovid\w*|executad\w*|empresa|companhia)\b"
                            r"|(?:apela|recorre|inconformad\w*)\s+(?:\w+\s+){0,2}?(?:a|o)\s+(?:re|reu|requerid\w*|companhia|empresa)\b")
RX_REC_AUTOR = re.compile(r"recurso\w*\s+(?:\w+\s+){0,3}?(?:interposto\w*\s+)?(?:pel[ao]|d[ao])\s+(?:parte\s+)?(?:autor\w*|requerente|reclamante|consumidor\w*|passageir\w*|exequente)\b"
                          r"|(?:apela|recorre|inconformad\w*)\s+(?:\w+\s+){0,2}?(?:a|o)s?\s+(?:autor\w*|requerente|consumidor\w*|passageir\w*)\b")
RX_INTERPOSTO = re.compile(r"(?:apelacao|recurso\w*)\s+(?:\w+\s+){0,3}?interpost\w*\s+(?:por|pel[ao]s?)\s+(?:\w+\s+){0,2}?"
                           r"(passageir\w*|consumidor\w*|autor\w*|requerente\w*|reclamante\w*|companhia\w*|empresa\w*|re|reu|requerid\w*|reclamad\w*|transportador\w*)")
RX_EMENTA_FAV = re.compile(r"danos? mora(?:l|is) configurad|procedencia mantida|condenacao mantida|dever de indenizar (?:configurado|reconhecido)|"
                           r"indenizacao devida|quantum (?:indenizatorio )?(?:mantido|adequado|razoavel)")
RX_EMENTA_DESF = re.compile(r"improcedencia mantida|danos? mora(?:l|is) nao configurad|mero aborrecimento|ausencia de danos? mora|"
                            r"nao (?:configura|caracteriza) danos? mora|dano moral nao presumido")
# Trânsito em julgado só quando a publicação ATESTA que ele ocorreu (certidão, "transitou", "transitada em julgado em
# dd/mm/aaaa"...). Frases condicionais ou futuras ("após o trânsito em julgado, arquive-se", "transitada em julgado,
# intime-se", "certifique-se o trânsito") não contam.
RX_TRANSITO = re.compile(
    r"certific(?:o|ou|ado|ada|amos|ou-se|a-se|a)\b\s+(?:\w+\s+){0,10}?(?:o\s+)?transit\w*\s+em\s+julgado"
    r"|certidao\s+de\s+transito\s+em\s+julgado"
    r"|transitou\s+em\s+julgado"
    r"|transitad[oa]s?\s+em\s+julgado\s+(?:em|no dia|desde)\s+\d"
    r"|transito\s+em\s+julgado\s+(?:ocorrid[oa]\s+|operad[oa]\s+|certificad[oa]\s+)?(?:em|no dia)\s+\d{1,2}[/.]\d{1,2}[/.]\d{2,4}"
    r"|(?:ocorreu|operou-se|operou|verificou-se|houve|ocorrido|certificado|consumado|ja\s+ocorreu|ja\s+houve)\s+o\s+transito\s+em\s+julgado"
    r"|(?:ja|devidamente)\s+transitad[oa]s?\s+em\s+julgado"
    r"|transito\s+em\s+julgado\s+(?:ja\s+)?(?:certificado|ocorrido|operado|ocorreu)"
    r"|(?:tendo em vista|considerando|diante d[oa]|em razao d[oa]|em face d[oa]|em vista d[oa]|haja vista)\s+(?:o\s+)?transito\s+em\s+julgado")
RX_TRANSITO_NEG = re.compile(r"(?:apos|com|quando|oportunamente|ate|independentemente|aguarde\w*|aguardando|antes|nao|sem|caso|se|"
                             r"ainda|pendente|junt\w*|apresent\w*|instru\w*|providenci\w*|expe\w+|emit\w*|requer\w*|traga|"
                             r"acompanhad\w*|mediante|ausencia|falta|exig\w*|necessari\w*|eventual|futur\w*)\s+(?:\w+\s+){0,3}$")
RX_BAIXA = re.compile(r"baixa definitiva|arquivamento definitivo|arquivem-se\s+(?:os autos\s+)?definitivamente|"
                      r"(?:remetam|retornem|devolvam)-se\s+os\s+autos\s+(?:a|ao)\s+(?:origem|juizo de origem|vara de origem)")
RX_PROVISORIO = re.compile(r"cumprimento provisorio|execucao provisoria")
RX_CUMPRIMENTO = re.compile(r"cumprimento (?:provisorio )?de sentenca|execucao de titulo judicial|art\.?\s*523|"
                            r"intime-se\s+(?:a\s+parte\s+)?(?:executad\w*|devedor\w*|re|requerid\w*)\s+para\s+(?:\w+\s+){0,3}?pagamento|"
                            r"sisbajud|bacenjud|penhora on\s?-?line|bloqueio de (?:valores|ativos)")
RX_PAGAMENTO = re.compile(r"\balvara\b|levantamento d[oe]s?\s+(?:valor|deposito|quantia|montante)|mandado de levantamento|"
                          r"expeca-se\s+(?:o\s+)?(?:alvara|mandado)|transferencia\s+(?:eletronica\s+)?d[oe]s?\s+(?:valor|quantia)|"
                          r"satisfacao (?:integral )?da obrigacao|pagamento integral|extingo a execucao")


def _trecho(t_orig: str, t_norm: str, m, largura=260) -> str:
    a, b = max(0, m.start() - largura), min(len(t_orig), m.end() + largura)
    return ("…" if a else "") + t_orig[a:b].strip() + ("…" if b < len(t_orig) else "")


def _lado_recorrente(t: str, nomes_empresa: list[str]) -> str:
    m = RX_APELANTE.search(t)
    if m:
        p = m.group(1)
        if any(normalizar(n) in p for n in nomes_empresa) or eh_pj(p):
            return "empresa"
        return "autor"
    m = RX_INTERPOSTO.search(t)
    if m:
        return "autor" if re.match(r"passageir|consumidor|autor|requerente|reclamante", m.group(1)) else "empresa"
    e, a = bool(RX_REC_EMPRESA.search(t)), bool(RX_REC_AUTOR.search(t))
    if e and not a:
        return "empresa"
    if a and not e:
        return "autor"
    return ""


def eventos(c: dict, nomes_empresa: list[str]) -> list[dict]:
    """Eventos decisórios de UMA publicação (dict com texto, data, tipo_documento, classe, link, destinatarios)."""
    orig = limpar_html(c.get("texto") or "")
    t = normalizar_preservando_posicoes(orig)
    tipo = normalizar(c.get("tipo_documento") or "")
    classe = normalizar(c.get("classe") or "")
    out = []

    def ev(nome, m, **kw):
        out.append({"evento": nome, "data": c.get("data", ""), "trecho": _trecho(orig, t, m) if m else "",
                    "link": c.get("link", ""), **kw})

    m_dec = None
    # 1º o dispositivo da sentença ("julgo procedente…"), que é sempre em 1ª pessoa
    for rx, res in ((RX_SENT_PARC, PARC), (RX_SENT_PROC, FAV), (RX_SENT_IMPROC, DESF)):
        m = rx.search(t)
        if m:
            ev("sentenca", m, resultado=res)
            m_dec = m
            break
    # 2º acórdão / decisão de recurso — ignorando ementas citadas como jurisprudência
    eh_acordao = (bool(re.search(r"acordao|ementa|julgamento|voto|decisao monocratica", tipo))
                  or bool(RX_CONTEXTO_ACORDAO.search(t))) and "sentenca" not in tipo
    if not m_dec and eh_acordao:
        cands = sorted(list(RX_PROV_NEG.finditer(t)) + list(RX_PROV_SIM.finditer(t)), key=lambda x: x.start())
        for m in cands:
            if RX_REFERENCIA.search(t[m.end():m.end() + 300]) or RX_CITACAO_STF.search(t[max(0, m.start() - 250):m.start()]):
                continue
            provido = bool(RX_PROV_SIM.fullmatch(m.group(0)))
            lado = _lado_recorrente(t, nomes_empresa)
            parcial = bool(RX_PARCIAL_PROV.search(t[m.start():m.end() + 40])) if provido else False
            pista = "fav" if RX_EMENTA_FAV.search(t) else ("desf" if RX_EMENTA_DESF.search(t) else "")
            ev("acordao", m, recorrente=lado, provido=provido, parcial=parcial, pista=pista)
            m_dec = m
            break
    if not m_dec:
        m = RX_ACORDO.search(t)
        if m:
            ev("acordo", m)
        else:
            m = RX_SEM_MERITO.search(t)
            if m:
                ev("sem_merito", m)
    for m in RX_TRANSITO.finditer(t):
        if RX_TRANSITO_NEG.search(t[max(0, m.start() - 45):m.start()]) or RX_REFERENCIA.search(t[m.end():m.end() + 120]):
            continue
        ev("transito", m)
        break
    m = RX_BAIXA.search(t)
    if m:
        ev("baixa", m)
    m = RX_CUMPRIMENTO.search(t)
    if m or re.search(r"cumprimento (provisorio )?de sentenca|execucao de titulo judicial", classe):
        emp_polo = {d.get("polo") for d in c.get("destinatarios") or []
                    if any(normalizar(n) in normalizar(d.get("nome", "")) for n in nomes_empresa)}
        if "A" not in emp_polo or "P" in emp_polo:  # empresa executada (não é ela quem cobra)
            ev("cumprimento", m, provisorio=bool(RX_PROVISORIO.search(t) or RX_PROVISORIO.search(classe)))
    m = RX_PAGAMENTO.search(t)
    if m:
        ev("pagamento", m)
    return out


def classificar_processo(pubs: list[dict], nomes_empresa: list[str]) -> dict:
    """Fase atual e resultado a partir de todas as publicações do processo (em ordem de data)."""
    pubs = sorted(pubs, key=lambda p: p.get("data") or "")
    fase = 0
    resultado, base, data_dec, trecho, link, obs = INDET, "", "", "", "", []
    transito, data_transito, trecho_transito = "", "", ""
    for p in pubs:
        for e in eventos(p, nomes_empresa):
            k = e["evento"]
            if k == "sentenca":
                fase = max(fase, 1)
                resultado, base = e["resultado"], "Sentença"
                data_dec, trecho, link = e["data"], e["trecho"], e["link"]
            elif k == "acordo":
                fase = max(fase, 1)
                resultado, base, data_dec, trecho, link = ACORDO, "Acordo homologado", e["data"], e["trecho"], e["link"]
            elif k == "sem_merito":
                fase = max(fase, 1)
                if resultado in (INDET,):
                    resultado, base, data_dec, trecho, link = SEM_MERITO, "Sentença terminativa", e["data"], e["trecho"], e["link"]
            elif k == "acordao":
                fase = max(fase, 2)
                rec, prov, parc = e["recorrente"], e["provido"], e["parcial"]
                antes = resultado
                if rec == "empresa":
                    if not prov:
                        resultado = antes if antes in (FAV, PARC) else FAV
                        obs.append("recurso da empresa negado (condenação mantida)")
                    elif parc:
                        resultado = PARC
                        obs.append("recurso da empresa provido em parte")
                    else:
                        resultado = DESF
                        obs.append("recurso da empresa provido (sentença reformada)")
                elif rec == "autor":
                    if prov:
                        resultado = PARC if (parc and antes != FAV) else (FAV if not parc else antes if antes in (FAV, PARC) else PARC)
                        obs.append("recurso do autor provido" + (" em parte" if parc else ""))
                    else:
                        resultado = antes if antes in (FAV, PARC, DESF) else (
                            DESF if e.get("pista") == "desf" else PARC if e.get("pista") == "fav" else INDET)
                        obs.append("recurso do autor negado (sentença mantida)")
                else:
                    if not prov and antes != INDET:
                        resultado = antes
                        obs.append("recurso negado (sentença mantida)")
                    elif e.get("pista") == "fav":
                        resultado = FAV
                        obs.append("acórdão reconhece o dano/condenação")
                    elif e.get("pista") == "desf":
                        resultado = DESF
                        obs.append("acórdão afasta o dano/condenação")
                    else:
                        obs.append("acórdão sem identificação de quem recorreu")
                if resultado != antes or base == "":
                    base, data_dec, trecho, link = "Acórdão", e["data"], e["trecho"], e["link"]
            elif k == "transito":
                fase = max(fase, 3)
                if transito != "Confirmado":
                    transito, data_transito, trecho_transito = "Confirmado", e["data"], e["trecho"]
            elif k == "baixa":
                if fase >= 1 and not transito:
                    transito, data_transito, trecho_transito = "Presumido (baixa/arquivamento definitivo após a decisão)", e["data"], e["trecho"]
            elif k == "cumprimento":
                fase = max(fase, 4)
                if not e.get("provisorio") and transito != "Confirmado" and not transito.startswith("Presumido (cumprimento"):
                    transito, data_transito, trecho_transito = ("Presumido (cumprimento definitivo de sentença contra a empresa)",
                                                                e["data"], e["trecho"])
                if resultado in (INDET, SEM_MERITO):
                    resultado = FAV
                    base, data_dec, trecho, link = "Cumprimento de sentença contra a empresa", e["data"], e["trecho"] or trecho, e["link"]
                    obs.append("execução/cumprimento contra a empresa (indica condenação)")
            elif k == "pagamento":
                if fase >= 1:
                    fase = max(fase, 5)
    favoravel = resultado in (FAV, PARC)
    if favoravel and fase == 0:
        fase = 1
    conf = "Alta" if base in ("Sentença", "Acórdão") and resultado != INDET else (
        "Média" if resultado != INDET else "Baixa")
    if favoravel and transito and fase < 3:
        fase = 3
    return {"fase": FASES[fase], "fase_n": fase, "resultado": resultado, "favoravel": favoravel,
            "transito": transito, "data_transito": data_transito, "trecho_transito": trecho_transito,
            "favoravel_transitado": bool(favoravel and transito == "Confirmado"),
            "base": base, "data_decisao": data_dec, "trecho": trecho, "link_decisao": link,
            "confianca": conf, "observacao": "; ".join(dict.fromkeys(obs))}


def empresa_no_polo(pubs: list[dict], nomes_empresa: list[str]) -> str:
    """'ré' / 'autora' / '?' — a empresa precisa ser ré para o processo contar."""
    rx_rec = re.compile(r"recurso|apela|agravo|embargos|revista|extraordin|especial")
    voto = Counter()
    emp = [normalizar(n) for n in nomes_empresa]
    for p in pubs:
        t = normalizar(limpar_html(p.get("texto") or ""))[:3000]
        if any(re.search(r"(?:reu|re|requerid\w*|reclamad\w*|executad\w*|promovid\w*|demandad\w*)\s*:\s*[^:]{0,120}" + re.escape(e), t) or
               re.search(r"em face de\s+[^.;:]{0,80}" + re.escape(e), t) for e in emp if e):
            voto["ré"] += 2
        if any(re.search(r"(?:autor\w*|requerente\w*|reclamante\w*|exequente\w*)\s*:\s*[^:]{0,120}" + re.escape(e), t) for e in emp if e):
            voto["autora"] += 2
        recursal = bool(rx_rec.search(normalizar(p.get("classe") or "")))
        for d in p.get("destinatarios") or []:
            if any(e and e in normalizar(d.get("nome", "")) for e in emp):
                if d.get("polo") == "P":
                    voto["ré"] += 1 if not recursal else 0.5
                elif d.get("polo") == "A" and not recursal:
                    voto["autora"] += 1
    if not voto:
        return "?"
    return "ré" if voto["ré"] >= voto["autora"] else "autora"


def partes_autoras(pubs: list[dict], nomes_empresa: list[str]) -> str:
    emp = [normalizar(n) for n in nomes_empresa]
    nomes = []
    for p in pubs:
        for d in p.get("destinatarios") or []:
            n = d.get("nome", "")
            if d.get("polo") == "A" and not any(e and e in normalizar(n) for e in emp) and n not in nomes:
                nomes.append(n)
    return "; ".join(nomes[:5]) + (" e outros" if len(nomes) > 5 else "")
