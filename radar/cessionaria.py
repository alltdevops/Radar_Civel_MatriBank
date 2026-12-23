"""Cessionária no polo ativo após o trânsito em julgado + carteira de advogados.

Pergunta: em quais processos uma compradora de créditos judiciais (ex.: PBL COMPRA DE CRÉDITOS JUDICIAIS
LTDA) passou a figurar como credora, por cessão do crédito do autor, depois de uma decisão desfavorável
à parte contrária já transitada em julgado? E, para advogados indicados, todos os processos deles.

Para cada processo: polos e parte contrária, fase, andamento atual, situação (em andamento/encerrado),
valores citados nas publicações (condenação, execução, alvarás, valor da causa) e os critérios da cessão.

Fonte: DJEN (consulta pública oficial do CNJ). Nada é estimado: valores são os citados nos textos.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections import defaultdict
from datetime import date, datetime

from . import advogados as A
from .advogados_db import BancoAdv
from .djen import ClienteDJEN, Comunicacao
from .precos import analisar_valores
from .texto import formatar_cnj, limpar_html, normalizar, normalizar_preservando_posicoes

log = logging.getLogger(__name__)

ESQUEMA = """
CREATE TABLE IF NOT EXISTS ces_exec (
    id INTEGER PRIMARY KEY AUTOINCREMENT, criada_em TEXT, cessionaria TEXT, nomes TEXT, alvos TEXT,
    inicio TEXT, fim TEXT, status TEXT, etapa TEXT, observacao TEXT DEFAULT '', atualizada_em TEXT
);
CREATE TABLE IF NOT EXISTS ces_log (exec_id INTEGER, ts TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS ces_proc (
    exec_id INTEGER, numero_processo TEXT, alvo_id TEXT, dados TEXT, completo INTEGER DEFAULT 0,
    PRIMARY KEY (exec_id, numero_processo, alvo_id)
);
"""

# ---------------------------------------------------------------- padrões de texto

RX_CESSAO = re.compile(
    r"cess(?:ao|oes)\s+(?:de\s+|do\s+|dos\s+)?(?:credito|direitos?|creditos)"
    r"|cessionari[oa]s?"
    r"|habilita\w*\s+(?:d[ao]s?\s+)?(?:cessionari|credor\w*\s+cessionari|adquirente)"
    r"|substitu\w*\s+(?:d?o\s+)?polo\s+ativo|substitui\w*\s+processual"
    r"|sucessao\s+processual|sucessor\w*\s+processual"
    r"|art\.?\s*778,?\s*(?:§|par\w*)\s*1|art\.?\s*109\s*,?\s*(?:§|do\s+c)")
RX_DEFERE = re.compile(r"\b(?:defiro|deferid[oa]|homologo|homologad[oa]|admito|admitid[oa]|reconhe\w+)\b")
# cessão SÓ dos honorários do advogado (não do crédito do autor) — frases restritivas
RX_HONORARIOS = re.compile(r"(?:adstrit\w*|restrit\w*|limitad\w*|exclusivamente|apenas|somente)\W+(?:\w+\W+){0,4}honorari"
                           r"|cess\w+\s+(?:\w+\s+){0,3}honorari|honorari\w+\s+(?:\w+\s+){0,3}(?:cedid|objeto da cessao)")
RX_PRINCIPAL = re.compile(r"(?:processo|autos)\s+(?:principal|principais|de origem|originari\w+|n[ºo.]*\s*de origem)\D{0,25}"
                          r"(\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4})")
RX_PAPEL = re.compile(r"\b(autor(?:a|es|as)?|requerentes?|reclamantes?|exequentes?|impetrantes?|credor(?:a|es)?|"
                      r"reu|re|reus|requerid[oa]s?|reclamad[oa]s?|executad[oa]s?|demandad[oa]s?|devedor(?:a|es)?)\s*:\s*")
ATIVOS = re.compile(r"^(autor|requerente|reclamante|exequente|impetrante|credor)")

# valores: R$ 1.234,56
RX_VALOR = re.compile(r"r\$\s*(\d{1,3}(?:\.\d{3})*(?:,\d{2})?|\d+(?:,\d{2})?)")
CONTEXTOS = [  # (rótulo, padrão procurado até ~180 caracteres antes do valor)
    ("Valor da causa", re.compile(r"valor da causa")),
    ("Alvará / levantamento", re.compile(r"alvara|levantamento|transferencia|mandado de pagamento|liberacao")),
    ("Execução / cálculo", re.compile(r"execucao|executad\w*|pagar|cumprimento|debito|calculo|atualizad|penhora|bloqueio|sisbajud|"
                                      r"art\.?\s*523|pagamento|deposit|saldo|requisicao|precatorio|rpv")),
    ("Condenação", re.compile(r"conden\w+|indeniza\w+|danos? mora|danos? materia|restitui\w+|repeticao|a titulo de")),
]
RX_ENCERRADO = re.compile(r"arquivamento definitivo|arquivem-se\s+(?:os autos\s+)?(?:definitivamente)?|baixa definitiva|"
                          r"extingo\s+(?:a|o)\s+(?:execucao|cumprimento|processo|feito)|julgo extinta a (?:execucao|obrigacao)|"
                          r"satisfacao (?:integral )?da obrigacao|remetam-se os autos ao arquivo")


def _dig(cnj: str) -> str:
    return re.sub(r"\D", "", cnj or "")


def _n(x: str) -> str:
    """Normaliza ignorando pontuação: 'PBL - COMPRA' == 'PBL COMPRA'."""
    return re.sub(r"[^a-z0-9]+", " ", normalizar(x or "")).strip()


def _rx_nome(nome: str):
    pal = _n(nome).split()[:2]
    return re.compile(r"\b" + r"\W+".join(map(re.escape, pal)) + r"\b") if pal else re.compile(r"(?!)")


def _num_br(v) -> float | None:
    """Primeiro valor em R$ de um texto como 'R$ 10.000,00 + R$ 5.000,00'."""
    m = re.search(r"\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}|\d+", str(v or ""))
    v = m.group(0).replace(".", "") if m else ""
    try:
        return float(v.replace(",", ".")) if v else None
    except ValueError:
        return None


def _casa(nome: str, nomes: list[str]) -> bool:
    n = _n(nome)
    return any(x and _n(x) in n for x in nomes)


def _num(v: str) -> float:
    return float(v.replace(".", "").replace(",", "."))


def _br(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def valores(pubs: list[dict]) -> dict:
    """Valores em R$ citados nas publicações, classificados pelo contexto em que aparecem."""
    achados = []
    for p in pubs:
        orig = limpar_html(p.get("texto") or "")
        t = normalizar_preservando_posicoes(orig)
        for m in RX_VALOR.finditer(t):
            try:
                v = _num(m.group(1))
            except ValueError:
                continue
            if v < 1 or v > 5e8:
                continue
            antes = t[max(0, m.start() - 180):m.start()]
            pos = {r: max((x.end() for x in rx.finditer(antes)), default=-1) for r, rx in CONTEXTOS}
            rot = max(pos, key=pos.get) if max(pos.values()) >= 0 else "Outros"  # palavra-chave mais próxima
            # "condenar … ao pagamento de R$ X": a condenação manda, salvo se o texto fala de alvará ou valor da causa
            if rot == "Execução / cálculo" and re.search(r"conden\w+|indeniza\w+|danos? mora", antes[-120:]) \
                    and not re.search(r"atualizad|calculo|liquidacao|homolog", antes[-120:]):
                rot = "Condenação"
            achados.append({"data": p.get("data") or "", "valor": v, "rotulo": rot,
                            "contexto": orig[max(0, m.start() - 110):m.end() + 40].strip()})
    def ult(rot):
        xs = [a for a in achados if a["rotulo"] == rot]
        return xs[-1] if xs else None
    cond = [a for a in achados if a["rotulo"] == "Condenação"]
    alv = [a for a in achados if a["rotulo"] == "Alvará / levantamento"]
    exe, causa = ult("Execução / cálculo"), ult("Valor da causa")
    lista = "; ".join(f"{a['data'][:10]} {a['rotulo']}: {_br(a['valor'])}" for a in achados[-12:])
    return {
        "valor_causa": _br(causa["valor"]) if causa else "",
        "valor_condenacao": " + ".join(_br(a["valor"]) for a in cond[:4]) if cond else "",
        "valor_execucao": _br(exe["valor"]) if exe else "",
        "valor_execucao_data": exe["data"][:10] if exe else "",
        "valor_alvaras": _br(sum({a["valor"] for a in alv})) if alv else "",
        "maior_valor": _br(max(a["valor"] for a in achados)) if achados else "",
        "valores_citados": lista,
        "contexto_valor": (exe or (cond[-1] if cond else None) or {}).get("contexto", ""),
    }


def partes(pubs: list[dict]) -> dict:
    """Polo ativo / passivo / terceiros, pelos destinatários das intimações e pelos papéis no texto."""
    pol = {"A": [], "P": [], "T": []}
    def add(polo, nome):
        nome = re.sub(r"\s+", " ", nome or "").strip(" -,;.")
        if nome and nome not in pol[polo] and len(nome) > 3:
            pol[polo].append(nome)
    for p in pubs:
        for d in p.get("destinatarios") or []:
            add({"A": "A", "P": "P"}.get(d.get("polo"), "T"), d.get("nome"))
    if not pol["A"] or not pol["P"]:  # completa pelo texto (eproc/PJe trazem "AUTOR: … RÉU: …")
        for p in pubs[:15]:
            t = limpar_html(p.get("texto") or "")[:2500]
            tn = normalizar_preservando_posicoes(t)
            ms = list(RX_PAPEL.finditer(tn))
            for i, m in enumerate(ms):
                fim = ms[i + 1].start() if i + 1 < len(ms) else min(len(t), m.end() + 120)
                nome = re.split(r"\s+(?:ADVOGAD|Advogad|DESPACHO|DECIS|SENTEN|ATO ORD|Processo|CERTID)", t[m.end():fim])[0][:120]
                add("A" if ATIVOS.match(m.group(1)) else "P", nome)
    return pol


def andamento(pubs: list[dict]) -> dict:
    ult = pubs[-1] if pubs else {}
    t = limpar_html(ult.get("texto") or "")
    recentes = " ".join(normalizar(limpar_html(p.get("texto") or ""))[:4000] for p in pubs[-4:])
    encerrado = bool(RX_ENCERRADO.search(recentes))
    return {"ultima_data": (ult.get("data") or "")[:10], "ultimo_tipo": ult.get("tipo_documento") or "",
            "ultimo_resumo": (t[:260] + ("…" if len(t) > 260 else "")),
            "situacao_processo": "Encerrado/arquivado (pelas últimas publicações)" if encerrado else "Em andamento",
            "ultimo_link": ult.get("link") or ""}


def analisar(pubs: list[dict], nomes_ces: list[str], nomes_adv: list[str] | None = None) -> dict:
    pubs = sorted(pubs, key=lambda p: p.get("data") or "")
    pol = partes(pubs)
    ces_em = {k for k, v in pol.items() if any(_casa(n, nomes_ces) for n in v)}
    tem_ces = bool(ces_em) or any(any(_n(n) in _n(limpar_html(p.get("texto") or "")) for n in nomes_ces) for p in pubs)
    # parte contrária: o lado oposto ao da cessionária (ou do cliente do advogado)
    if ces_em & {"A", "T"}:
        lado = "P"
    elif "P" in ces_em:
        lado = "A"
    else:
        lados = {}
        for p in pubs:
            lados.update(A.lados_no_texto(p.get("texto") or "", pol["P"]))
        lado_adv = next((v for k, v in lados.items() if any(A.casa_chave(A.chave_adv(n), {k}) for n in (nomes_adv or []))), "")
        lado = "A" if lado_adv == "empresa" else "P"
    contraria = [n for n in pol[lado] if not _casa(n, nomes_ces)]
    nomes_contra = [re.sub(r"\b(s/?a|ltda|me|epp|eireli)\b\.?", "", normalizar(n)).strip()[:40] for n in contraria] or ["@@"]

    primeira_ces, cessao, exequente = "", [], None
    for p in pubs:
        dest = p.get("destinatarios") or []
        orig = limpar_html(p.get("texto") or "")
        t = normalizar_preservando_posicoes(orig)
        tn = _n(orig)
        nesta = any(_casa(d.get("nome", ""), nomes_ces) for d in dest) or any(_n(n) in tn for n in nomes_ces)
        if nesta and not primeira_ces:
            primeira_ces = p.get("data") or ""
        if not cessao:
            for m in RX_CESSAO.finditer(t):
                janela = t[max(0, m.start() - 250): m.end() + 250]
                if not any(_rx_nome(n).search(janela) for n in nomes_ces) and "cessionari" not in m.group(0):
                    continue
                cessao.append({"data": p.get("data") or "", "trecho": A._trecho(orig, t, m, 300),
                               "deferida": bool(RX_DEFERE.search(janela)), "honorarios": bool(RX_HONORARIOS.search(janela)),
                               "link": p.get("link", ""), "presumida": False})
                break
        if nesta and not exequente:
            cl = normalizar(p.get("classe") or "")
            na_execucao = bool(re.search(r"cumprimento|execucao|liquidacao|precatorio|requisicao", cl)) or \
                bool(re.search(r"cumprimento (?:provisorio )?de sentenca", t[:600]))
            ces_ativa = any(_casa(d.get("nome", ""), nomes_ces) and d.get("polo") in ("A", "T") for d in dest) or \
                any(re.search(r"(?:exequente|requerente|credor\w*|cessionari\w*)\s*:\s*[^:]{0,40}?" + re.escape(_n(n)), tn)
                    for n in nomes_ces)
            if na_execucao and ces_ativa:
                exequente = {"data": p.get("data") or "", "link": p.get("link", ""),
                             "trecho": orig[:420].strip() + ("…" if len(orig) > 420 else "")}
    so_honorarios = bool(cessao) and all(c["honorarios"] for c in cessao)
    if not cessao and exequente:
        cessao.append({**exequente, "deferida": False, "honorarios": False, "presumida": True})
    expressa = any(not c["presumida"] for c in cessao)

    r = A.classificar_processo(pubs, nomes_contra)
    data_ces = (cessao[0]["data"] if cessao else "") or primeira_ces
    if r["transito"].startswith("Confirmado") and r["data_transito"] and data_ces:
        momento = "Depois do trânsito" if r["data_transito"] <= data_ces else "Antes do trânsito"
    elif r["transito"].startswith("Presumido (cumprimento"):
        momento = "Depois do trânsito (na fase de cumprimento definitivo)"
    elif r["transito"]:
        momento = "Depois do trânsito (presumido)" if (not r["data_transito"] or r["data_transito"] <= (data_ces or "9")) else "Antes do trânsito"
    else:
        momento = "Trânsito não identificado"
    if "A" in ces_em:
        posicao = "Polo ativo"
    elif "T" in ces_em:
        posicao = "Terceiro interessado (habilitada como credora)"
    elif "P" in ces_em:
        posicao = "Polo passivo (recorrida/credora em recurso da parte contrária)"
    elif tem_ces:
        posicao = "Citada no texto"
    else:
        posicao = "Não participa"
    criterios = {
        "cessionária credora": posicao.startswith(("Polo ativo", "Terceiro", "Polo passivo (recorrida")),
        "cessão identificada (no texto ou cessionária exequente)": bool(cessao),
        "cessão do crédito do autor (não só honorários)": bool(cessao) and not so_honorarios,
        "decisão desfavorável à parte contrária": r["favoravel"],
        "trânsito em julgado": bool(r["transito"]),
        "cessionária entrou depois do trânsito": momento.startswith("Depois"),
    }
    faltam = [k for k, v in criterios.items() if not v]
    situacao = ("Atende a todos os critérios" if not faltam else
                "Atende parcialmente" if len(faltam) <= 2 else "Não atende")
    if posicao == "Não participa":
        situacao = "Cessionária não participa"
    c0 = cessao[0] if cessao else {}
    vals = valores(pubs)
    return {
        "situacao": situacao, "faltam": "; ".join(faltam) if posicao != "Não participa" else "",
        "posicao_cessionaria": posicao, "polo_ativo": "; ".join(pol["A"][:5]), "polo_passivo": "; ".join(pol["P"][:5]),
        "terceiros": "; ".join(pol["T"][:4]), "parte_contraria": "; ".join(contraria[:4]),
        "tipo_cessao": ("Só honorários advocatícios" if so_honorarios else
                        "Crédito do autor (cessão expressa no texto)" if expressa else
                        "Crédito do autor (presumida: cessionária é exequente)" if cessao else "Não identificada"),
        "cessao_deferida": "Sim" if any(c["deferida"] for c in cessao) else ("Não consta" if cessao else ""),
        "data_cessao": c0.get("data", "")[:10], "trecho_cessao": c0.get("trecho", ""),
        "primeira_publicacao_cessionaria": primeira_ces[:10], "momento": momento if tem_ces else "",
        "resultado": r["resultado"], "fase": r["fase"], "data_decisao": r["data_decisao"][:10], "trecho_decisao": r["trecho"],
        "transito": r["transito"], "data_transito": r["data_transito"][:10], "trecho_transito": r["trecho_transito"],
        "n_pub": len(pubs), "primeira_publicacao": (pubs[0].get("data") or "")[:10] if pubs else "",
        "classe": next((p.get("classe") for p in reversed(pubs) if p.get("classe")), ""),
        "tribunal": next((p.get("tribunal") for p in reversed(pubs) if p.get("tribunal")), ""),
        "orgao": next((p.get("orgao") for p in reversed(pubs) if p.get("orgao")), ""),
        **vals, **andamento(pubs),
        **(analisar_valores(pubs, nomes_ces, _num_br(vals.get("valor_execucao")), _num_br(vals.get("valor_condenacao"))) if tem_ces else {}),
    }


# ---------------------------------------------------------------- banco

class BancoCes:
    def __init__(self, banco: BancoAdv):
        self.b = banco
        self.b.con.executescript(ESQUEMA)
        cols = {r[1] for r in self.b.con.execute("PRAGMA table_info(ces_exec)")}
        if "advogados" not in cols:
            self.b.con.execute("ALTER TABLE ces_exec ADD COLUMN advogados TEXT DEFAULT '[]'")
            self.b.con.commit()

    @property
    def con(self):
        return self.b.con

    def nova(self, cessionaria, nomes, advogados, inicio, fim) -> int:
        agora = datetime.now().isoformat(timespec="seconds")
        cur = self.con.execute("INSERT INTO ces_exec (criada_em,cessionaria,nomes,alvos,inicio,fim,status,etapa,atualizada_em,advogados)"
                               " VALUES (?,?,?,'[]',?,?, 'em andamento','publicações',?,?)",
                               (agora, cessionaria, json.dumps(nomes), str(inicio), str(fim), agora, json.dumps(advogados)))
        self.con.commit()
        return cur.lastrowid

    def execucao(self, eid):
        return self.con.execute("SELECT * FROM ces_exec WHERE id=?", (eid,)).fetchone()

    def execucoes(self):
        return self.con.execute("SELECT * FROM ces_exec ORDER BY id DESC").fetchall()

    def atualizar(self, eid, **c):
        c["atualizada_em"] = datetime.now().isoformat(timespec="seconds")
        self.con.execute(f"UPDATE ces_exec SET {', '.join(f'{k}=?' for k in c)} WHERE id=?", (*c.values(), eid))
        self.con.commit()

    def log(self, eid, msg):
        self.con.execute("INSERT INTO ces_log VALUES (?,?,?)", (eid, datetime.now().isoformat(timespec="seconds"), msg))
        self.con.commit()

    def logs(self, eid, n=10):
        return [r["msg"] for r in self.con.execute("SELECT msg FROM ces_log WHERE exec_id=? ORDER BY rowid DESC LIMIT ?", (eid, n))][::-1]

    def processos(self, eid):
        return self.con.execute("SELECT * FROM ces_proc WHERE exec_id=?", (eid,)).fetchall()


def ler_advogado(txt: str) -> dict:
    """'ELISANGELA BERNARDI TABORDA (483310/SP)' -> {'nome':…, 'oab':'483310', 'uf':'SP'}."""
    m = re.search(r"(\d{3,7})\s*[-/]?\s*([A-Za-z]{2})", txt or "")
    nome = re.sub(r"\(.*?\)|OAB.*$", "", txt or "", flags=re.I).strip(" -,;")
    return {"nome": nome.upper(), "oab": m.group(1) if m else "", "uf": m.group(2).upper() if m else ""}


# ---------------------------------------------------------------- execução

def _analisar_guardado(banco: BancoAdv, numeros: list[str], nomes, nomes_adv) -> dict:
    """Analisa um processo (e o principal citado) só com as publicações já guardadas no banco."""
    todas, vistos = [], set()
    for num in numeros:
        for r in banco.publicacoes_processo(num):
            if r["id"] not in vistos:
                vistos.add(r["id"])
                d = dict(r)
                d["destinatarios"] = json.loads(d.get("destinatarios") or "[]")
                todas.append(d)
    res = analisar(todas, nomes, nomes_adv)
    res["principal"] = numeros[1] if len(numeros) > 1 else ""
    return res


def reprocessar(banco: BancoAdv, eid: int, progresso=None, parar: threading.Event | None = None) -> int:
    """Refaz a análise de todos os processos de uma busca concluída, sem consultar o DJEN
    (usa as publicações já guardadas). Serve para aplicar regras novas — ex.: valor homologado e preço da cessão."""
    bc = BancoCes(banco)
    ex = bc.execucao(eid)
    nomes = json.loads(ex["nomes"])
    nomes_adv = [ler_advogado(a)["nome"] for a in json.loads(ex["advogados"] or "[]")]
    linhas = bc.processos(eid)
    status_antes = ex["status"]
    bc.atualizar(eid, status="reprocessando", etapa="valores")
    def prog(m):
        bc.log(eid, m)
        if progresso:
            progresso(m)
    prog(f"Reprocessando {len(linhas)} processos com as publicações já guardadas (sem consultar o DJEN)…")
    try:
        for i, r in enumerate(linhas, 1):
            if parar is not None and parar.is_set():
                bc.atualizar(eid, status=status_antes, etapa="fim")
                prog(f"Reprocessamento interrompido em {i - 1} de {len(linhas)}. Pode rodar de novo.")
                return i - 1
            antigo = json.loads(r["dados"])
            n = r["numero_processo"]
            numeros = [n] + ([antigo["principal"]] if antigo.get("principal") else [])
            res = _analisar_guardado(banco, numeros, nomes, nomes_adv)
            res["origem"] = antigo.get("origem", "")
            bc.con.execute("UPDATE ces_proc SET dados=? WHERE exec_id=? AND numero_processo=? AND alvo_id=?",
                           (json.dumps(res, ensure_ascii=False), eid, n, r["alvo_id"]))
            if i % 100 == 0:
                bc.con.commit()
                prog(f"Reprocessando · {i} de {len(linhas)}")
        bc.con.commit()
    finally:
        if bc.execucao(eid)["status"] == "reprocessando":
            bc.atualizar(eid, status=status_antes, etapa="fim")
    prog(f"Reprocessamento concluído: {len(linhas)} processos. Gere o Excel.")
    return len(linhas)


def executar(banco: BancoAdv, cfg: dict, eid: int, alvos=None, progresso=None,
             parar: threading.Event | None = None) -> None:
    bc = BancoCes(banco)
    ex = bc.execucao(eid)
    nomes = json.loads(ex["nomes"])
    advs = [ler_advogado(a) for a in json.loads(ex["advogados"] or "[]")]
    inicio, fim = date.fromisoformat(ex["inicio"]), date.fromisoformat(ex["fim"])
    cli = ClienteDJEN(cfg["djen_url"], int(cfg["itens_por_pagina"]), float(cfg["pausa_segundos"]))
    chave = f"ces:{eid}"

    def prog(m):
        bc.log(eid, m)
        if progresso:
            progresso(m)

    def parou():
        if parar is not None and parar.is_set():
            bc.atualizar(eid, status="interrompida")
            prog("Interrompido — use Continuar para retomar.")
            return True
        return False

    bc.atualizar(eid, status="em andamento", observacao="")
    try:
        # 1. publicações da cessionária e dos advogados
        fontes = [("cessionaria", n, {"nomeParte": n}) for n in nomes]
        for a in advs:
            f = {"numeroOab": a["oab"], "ufOab": a["uf"]} if a["oab"] else {"nomeAdvogado": a["nome"]}
            fontes.append(("advogado:" + a["nome"], a["nome"], f))
        for origem, rotulo, filtro in fontes:
            if banco.janela_feita(eid, chave, origem, "", rotulo, inicio):
                continue
            n = 0
            for it in A.percorrer(cli, filtro, inicio, fim, parar):
                banco.salvar_com(eid, chave, origem, Comunicacao.de_json(it))
                n += 1
                if n % 1000 == 0:
                    banco.commit()
                    prog(f"Etapa 1/3 · {rotulo}: {n} publicações lidas…")
            if parou():
                banco.commit()
                return
            banco.commit()
            banco.marcar_janela(eid, chave, origem, "", rotulo, inicio, fim)
            prog(f"Etapa 1/3 · {rotulo}: {n} publicações")
        bc.atualizar(eid, etapa="análise")

        # 2. processos (origem: cessionária e/ou advogado)
        origem_de = defaultdict(set)
        for origem, _, _ in fontes:
            for r in banco.publicacoes(eid, chave, origem):
                origem_de[r["numero_processo"]].add("Cessionária" if origem == "cessionaria" else
                                                    "Advogado(a) " + origem.split(":", 1)[1].title())
        feitos = {r["numero_processo"] for r in bc.processos(eid)}
        fila = [n for n in sorted(origem_de) if n not in feitos]
        prog(f"Etapa 2/3 · {len(origem_de)} processos ({len(fila)} a analisar)")

        # 3. histórico completo (+ principal citado) e análise de cada processo
        nomes_adv = [a["nome"] for a in advs]
        for i, n in enumerate(fila, 1):
            if parou():
                return
            numeros = [n]
            if not banco.publicacoes_processo_completas(n):
                try:
                    for cm in cli.por_processo(n):
                        banco.salvar_com(eid, chave + ":proc", "*", cm)
                    banco.marcar_processo_completo(n)
                except Exception as e:  # noqa: BLE001
                    log.warning("Falha ao buscar %s: %s", n, e)
            pubs_n = banco.publicacoes_processo(n)
            textos = " ".join(normalizar(limpar_html(r["texto"] or ""))[:3000] for r in pubs_n[:40])
            for m in RX_PRINCIPAL.finditer(textos):
                d = _dig(m.group(1))
                if len(d) == 20 and d != n:
                    numeros.append(d)
                    if not banco.publicacoes_processo_completas(d):
                        try:
                            for cm in cli.por_processo(d):
                                banco.salvar_com(eid, chave + ":proc", "*", cm)
                            banco.marcar_processo_completo(d)
                        except Exception as e:  # noqa: BLE001
                            log.warning("Falha ao buscar principal %s: %s", d, e)
                    break
            banco.commit()
            res = _analisar_guardado(banco, numeros, nomes, nomes_adv)
            res["origem"] = " + ".join(sorted(origem_de[n]))
            bc.con.execute("INSERT OR REPLACE INTO ces_proc VALUES (?,?,?,?,1)", (eid, n, "*", json.dumps(res, ensure_ascii=False)))
            bc.con.commit()
            if i % 25 == 0:
                prog(f"Etapa 3/3 · {i} de {len(fila)} processos analisados")
        bc.atualizar(eid, status="concluída", etapa="fim")
        prog("Concluído. Gere o Excel.")
    except Exception as e:  # noqa: BLE001
        log.exception("Falha na busca %s", eid)
        bc.atualizar(eid, status="erro", observacao=str(e)[:500])
        prog(f"Erro: {e}. Use Continuar para retomar.")
        raise


# ---------------------------------------------------------------- tabelas e Excel

COLUNAS = [
    ("Situação", "situacao"), ("O que falta", "faltam"), ("Origem", "origem"), ("Processo", None),
    ("Processo principal", None), ("Tribunal", "tribunal"), ("Órgão", "orgao"), ("Classe", "classe"),
    ("Polo ativo", "polo_ativo"), ("Polo passivo", "polo_passivo"), ("Terceiros", "terceiros"),
    ("Parte contrária", "parte_contraria"), ("Posição da cessionária", "posicao_cessionaria"),
    ("Tipo de cessão", "tipo_cessao"), ("Cessão deferida pelo juízo", "cessao_deferida"),
    ("Data da cessão (publicação)", "data_cessao"), ("Entrada da cessionária", "momento"),
    ("Fase", "fase"), ("Resultado para o autor", "resultado"), ("Data da decisão", "data_decisao"),
    ("Trânsito em julgado", "transito"), ("Data do trânsito", "data_transito"),
    ("Situação do processo", "situacao_processo"), ("Último andamento (data)", "ultima_data"),
    ("Último andamento (tipo)", "ultimo_tipo"), ("Último andamento (resumo)", "ultimo_resumo"),
    ("Valor da causa", "valor_causa"), ("Valor da condenação (citado)", "valor_condenacao"),
    ("Valor em execução (último citado)", "valor_execucao"), ("Data do valor em execução", "valor_execucao_data"),
    ("Alvarás / levantamentos (soma citada)", "valor_alvaras"), ("Maior valor citado", "maior_valor"),
    ("Valor final homologado / de referência (R$)", "valor_final"), ("Base do valor final", "base_valor_final"),
    ("Data da homologação", "data_homologado"), ("Homologado atualizado até", "homologado_atualizado_ate"),
    ("Valor pago pelo crédito (R$)", "valor_pago_cessao"), ("Origem do valor pago", "origem_valor_pago"),
    ("Deságio citado (%)", "desagio_citado"), ("Diferença (R$)", "diferenca_valor"), ("Diferença (%)", "diferenca_pct"),
    ("Valor recebido pelo cedente, se citado (R$)", "valor_recebido_cedente"),
    ("Preço no contrato — autos e-SAJ (R$)", "autos_preco"), ("Nº do contrato", "autos_num_contrato"),
    ("Fls. do contrato", "autos_fls_contrato"), ("Valor homologado — autos e-SAJ (R$)", "autos_valor_homologado"),
    ("Fls. da homologação", "autos_fls_homologado"), ("Valor cobrado no cumprimento — autos (R$)", "autos_valor_cobrado"),
    ("Fls. do valor cobrado", "autos_fls_cobrado"),
    ("Último valor da condenação nos autos (R$)", "autos_ultimo_valor"), ("Origem do último valor", "autos_ultimo_valor_tipo"),
    ("Peça do último valor", "autos_ultimo_valor_peca"), ("Trecho do último valor", "autos_trecho_ultimo_valor"), ("Valor levantado — autos (R$)", "autos_valor_levantado"),
    ("Último valor da dívida antes do contrato — autos (R$)", "autos_valor_antes"), ("O que é esse valor", "autos_valor_antes_tipo"),
    ("Peça desse valor", "autos_valor_antes_peca"), ("Trecho desse valor", "autos_trecho_valor_antes"),
    ("Busca do valor antes do contrato", "autos_valor_antes_busca"),
    ("Autos lidos no e-SAJ", "autos_autos_lidos"),
    ("Trecho do contrato (autos)", "autos_trecho_preco"), ("Trecho da homologação (autos)", "autos_trecho_homologado"),
    ("Trecho da homologação", "trecho_homologado"), ("Trecho do preço da cessão", "trecho_preco"),
    ("Trecho do deságio", "trecho_desagio"), ("Trecho do valor do crédito", "trecho_credito"),
    ("Valores citados (últimos)", "valores_citados"), ("Trecho do valor", "contexto_valor"),
    ("Trecho da cessão", "trecho_cessao"), ("Trecho da decisão", "trecho_decisao"), ("Trecho do trânsito", "trecho_transito"),
    ("Publicações lidas", "n_pub"), ("Primeira publicação", "primeira_publicacao"), ("Consulta DJEN", None),
]


def tabelas(banco: BancoAdv, eid: int, alvos=None) -> dict:
    import pandas as pd
    bc = BancoCes(banco)
    ex = bc.execucao(eid)
    ordem = {"Atende a todos os critérios": 0, "Atende parcialmente": 1, "Não atende": 2, "Cessionária não participa": 3}
    linhas = []
    for r in bc.processos(eid):
        d = json.loads(r["dados"])
        n = r["numero_processo"]
        lin = {}
        for rot, k in COLUNAS:
            if rot == "Processo":
                lin[rot] = formatar_cnj(n)
            elif rot == "Processo principal":
                lin[rot] = formatar_cnj(d.get("principal", "")) if d.get("principal") else ""
            elif rot == "Consulta DJEN":
                lin[rot] = f"https://comunica.pje.jus.br/consulta?numeroProcesso={_dig(n)}"
            else:
                v = d.get(k, "")
                lin[rot] = "; ".join(v) if isinstance(v, list) else v
        lin["_o"] = ordem.get(d.get("situacao"), 4)
        linhas.append(lin)
    df = pd.DataFrame(linhas, columns=[c for c, _ in COLUNAS] + ["_o"])
    if not df.empty:
        df = df.sort_values(["_o", "Data do trânsito"], ascending=[True, False]).drop(columns="_o")
    else:
        df = df.drop(columns="_o")
    ces = df[df["Origem"].str.contains("Cessionária", na=False)]
    atende = ces[ces["Situação"] == "Atende a todos os critérios"]
    adv = df[df["Origem"].str.contains("Advogad", na=False)]
    resumo = []
    for nome, sub in (("Processos da cessionária", ces), ("Processos do(s) advogado(s)", adv)):
        for sit, q in sub["Situação"].value_counts().items():
            resumo.append({"Conjunto": nome, "Situação": sit, "Processos": int(q)})
    if not ces.empty:
        for pc, q in ces[ces["Situação"] == "Atende a todos os critérios"]["Parte contrária"].replace("", "(não identificada)") \
                .value_counts().head(30).items():
            resumo.append({"Conjunto": "Atendem — por parte contrária", "Situação": pc, "Processos": int(q)})
    tem_val = ces[(ces["Valor pago pelo crédito (R$)"] != "") | (ces["Base do valor final"].str.startswith("Homologado"))
                  | (ces["Deságio citado (%)"] != "")]
    metodo = pd.DataFrame({"Item": ["Cessionária", "Nomes buscados no DJEN", "Advogados", "Período", "Situação",
                                    "Critérios", "Trânsito presumido", "Valor homologado e preço da cessão", "Valores", "Situação do processo", "Limites"], "Descrição": [
        ex["cessionaria"], ", ".join(json.loads(ex["nomes"])), ", ".join(json.loads(ex["advogados"] or "[]")) or "—",
        f"{ex['inicio']} a {ex['fim']}", ex["status"],
        "Atende a todos os critérios quando: (1) a cessionária aparece como credora (polo ativo, terceira habilitada ou "
        "recorrida em recurso da parte contrária); (2) há cessão — expressa no texto (cessão de crédito, cessionária, "
        "habilitação, substituição do polo ativo, sucessão processual, art. 778 §1º III, art. 109 do CPC) ou presumida, "
        "quando a cessionária é a exequente; (3) a cessão é do crédito do autor, não só dos honorários; (4) há decisão "
        "desfavorável à parte contrária; (5) há trânsito em julgado; (6) a cessionária entrou depois do trânsito. "
        "'Atende parcialmente' = faltam até 2 critérios ('O que falta' diz quais).",
        "Cumprimento DEFINITIVO de sentença, ou baixa/arquivamento definitivo após a decisão, só ocorrem depois do trânsito.",
        "Valor final: o último valor homologado/fixado pelo juízo (homologação de cálculos, impugnação ao cumprimento, "
        "liquidação); na falta, o valor do crédito citado junto à cessão; na falta, o último valor em execução citado — a "
        "coluna 'Base do valor final' diz qual. Valor pago pelo crédito: preço da cessão citado numa publicação; na falta, "
        "o valor que o cedente diz ter recebido; na falta, estimado pelo deságio citado (rotulado). ATENÇÃO: o contrato de "
        "cessão é um anexo dos autos e o DJEN não publica anexos — o preço só aparece quando uma decisão o menciona.",
        "Valores em R$ citados nas publicações, classificados pelo texto que os antecede (valor da causa, condenação, "
        "execução/cálculo, alvará/levantamento). São os números escritos nas decisões, não cálculos da plataforma; "
        "confira no trecho e na consulta antes de usar.",
        "'Encerrado/arquivado' quando as últimas publicações falam em arquivamento definitivo, baixa definitiva, extinção "
        "da execução ou satisfação da obrigação; senão 'Em andamento'.",
        "Fonte: DJEN (comunicaapi.pje.jus.br). Só o que foi publicado aparece. Quando o texto cita o processo principal, "
        "as publicações dele também foram lidas."]})
    return {"Cessionária — atendem": atende, "Valor homologado x preço": tem_val, "Cessionária — todos": ces, "Advogado(s) — todos": adv,
            "Resumo": pd.DataFrame(resumo), "Metodologia": metodo}


def gerar_excel(banco: BancoAdv, eid: int, alvos=None) -> bytes:
    from .advogados_export import escrever
    return escrever(tabelas(banco, eid, alvos))
