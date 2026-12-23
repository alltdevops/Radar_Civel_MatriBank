"""Valores finais de uma LISTA de processos, lidos dentro dos autos no e-SAJ (login com certificado A3).

Para cada processo (principal e/ou cumprimento) a plataforma abre a pasta digital, lê as sentenças, acórdãos e
decisões do cumprimento, as planilhas, impugnações, depósitos e levantamentos, e monta:
  - o título judicial (condenação, índice de correção, juros e termos iniciais);
  - o valor final mais confiável (homologado/decidido > reconhecido/depositado pelo executado > planilha do exequente);
  - o valor atualizado até hoje pelo critério do título (índices do Banco Central).
"""
from __future__ import annotations

import io
import json
import logging
import re
import threading
from datetime import date, datetime

import pandas as pd

from . import condenacao as C
from . import esaj
from .advogados_db import BancoAdv

log = logging.getLogger(__name__)

ESQUEMA = """
CREATE TABLE IF NOT EXISTS lista_exec (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT, criado TEXT, itens TEXT,
    status TEXT, params TEXT);
CREATE TABLE IF NOT EXISTS lista_proc (lista_id INTEGER, chave TEXT, status TEXT, dados TEXT, ts TEXT,
    PRIMARY KEY (lista_id, chave));
CREATE TABLE IF NOT EXISTS lista_log (lista_id INTEGER, ts TEXT, msg TEXT);
"""
RX_CNJ = re.compile(r"\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}")
MESES = {m: i for i, m in enumerate(["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
                                     "setembro", "outubro", "novembro", "dezembro"], 1)}
PARAMS_LISTA = {"coletar_titulo": True, "seguir_principal": True, "buscar_antes": False, "max_decisoes": 40,
                "pausa_min": 35, "pausa_max": 75, "ocr": True}


# --------------------------------------------------------------------------- banco
class BancoLista:
    def __init__(self, banco: BancoAdv):
        self.b = banco
        self.con.executescript(ESQUEMA)
        self.con.commit()

    @property
    def con(self):  # uma conexão por thread (a leitura roda em segundo plano)
        return self.b.con

    def nova(self, nome: str, itens: list[dict]) -> int:
        cur = self.con.execute("INSERT INTO lista_exec (nome, criado, itens, status, params) VALUES (?,?,?,?,?)",
                               (nome, datetime.now().isoformat(timespec="seconds"), json.dumps(itens, ensure_ascii=False),
                                "nova", "{}"))
        self.con.commit()
        return cur.lastrowid

    def listas(self) -> list[dict]:
        cur = self.con.execute("SELECT id, nome, criado, itens, status FROM lista_exec ORDER BY id DESC")
        return [{"id": r[0], "nome": r[1], "criado": r[2], "itens": json.loads(r[3]), "status": r[4]} for r in cur]

    def lista(self, lid: int) -> dict:
        return next(x for x in self.listas() if x["id"] == lid)

    def estado(self, lid: int, status: str):
        self.con.execute("UPDATE lista_exec SET status=? WHERE id=?", (status, lid))
        self.con.commit()

    def salvar(self, lid, chave, status, dados):
        self.con.execute("INSERT OR REPLACE INTO lista_proc VALUES (?,?,?,?,?)",
                         (lid, chave, status, json.dumps(dados, ensure_ascii=False, default=str),
                          datetime.now().isoformat(timespec="seconds")))
        self.con.commit()

    def resultados(self, lid) -> dict:
        return {r[0]: (r[1], json.loads(r[2]), r[3]) for r in
                self.con.execute("SELECT chave, status, dados, ts FROM lista_proc WHERE lista_id=?", (lid,))}

    def log(self, lid, msg):
        self.con.execute("INSERT INTO lista_log VALUES (?,?,?)", (lid, datetime.now().isoformat(timespec="seconds"), msg))
        self.con.commit()

    def logs(self, lid, n=12):
        return [f"{t[11:16]} {m}" for t, m in reversed(self.con.execute(
            "SELECT ts, msg FROM lista_log WHERE lista_id=? ORDER BY rowid DESC LIMIT ?", (lid, n)).fetchall())]


# --------------------------------------------------------------------------- planilha de entrada
def ler_planilha(arquivo) -> list[dict]:
    """Aceita qualquer planilha: em cada linha, o 1º número CNJ é o processo principal e o 2º o cumprimento.
    Guarda também o nome (coluna com 'autor'/'nome'/'pessoa') e o restante da linha como referência."""
    xls = pd.ExcelFile(arquivo)
    itens, vistos = [], set()
    for aba in xls.sheet_names:
        df = xls.parse(aba, dtype=str).fillna("")
        col_nome = next((c for c in df.columns if re.search(r"autor|nome|pessoa|cliente", str(c), re.I)), None)
        for _, r in df.iterrows():
            nums = []
            for v in r.values:
                for m in RX_CNJ.finditer(str(v)):
                    d = re.sub(r"\D", "", m.group(0))
                    if len(d) == 20 and d not in nums:
                        nums.append(d)
            if not nums:
                continue
            chave = nums[0]
            if chave in vistos:
                continue
            vistos.add(chave)
            itens.append({"chave": chave, "principal": esaj.cnj_formatado(nums[0]),
                          "cumprimento": esaj.cnj_formatado(nums[1]) if len(nums) > 1 else "",
                          "nome": str(r[col_nome]).strip() if col_nome else "",
                          "linha": {str(k): str(v) for k, v in r.items() if str(v).strip()}, "aba": aba})
    return itens


# --------------------------------------------------------------------------- análise do que foi lido
RX_DATA_EXT = re.compile(r"(\d{1,2})\s+de\s+(janeiro|fevereiro|março|marco|abril|maio|junho|julho|agosto|setembro|outubro|"
                         r"novembro|dezembro)\s+de\s+(\d{4})", re.I)
RX_DATA_NUM = re.compile(r"(?:liberado nos autos em|protocolado em|assinado digitalmente[^\n]{0,80}?em|data:?)\s*(\d{2})/(\d{2})/(\d{4})", re.I)


def data_doc(texto: str) -> str:
    """Data da peça: carimbo do e-SAJ ('liberado nos autos em', 'protocolado em') ou 'cidade, 10 de março de 2026'."""
    m = RX_DATA_NUM.search(texto or "")
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    achados = list(RX_DATA_EXT.finditer(texto or ""))
    if achados:
        m = achados[-1]
        mes = MESES.get(m.group(2).lower().replace("marco", "março"), 0)
        if mes:
            return f"{m.group(3)}-{mes:02d}-{int(m.group(1)):02d}"
    return ""


RX_ACORDAO = re.compile(r"ac[oó]rd[aã]o|v\.\s*u\.|negaram provimento|deram (?:parcial )?provimento|turma recursal", re.I)
RX_SENTENCA = re.compile(r"senten[cç]a|julgo (?:parcialmente )?(?:procedente|improcedente)", re.I)
RX_DECIDIDO = [
    re.compile(r"(?:homolog\w*|fixando|fixo|torno l[ií]quido|mantendo\s+h[ií]gido|chancelad\w*|devido\s+o\s+valor|valor\s+devido\s+(?:é|de))"
               r"[^.;]{0,220}?R\$\s?([\d.]{1,15},\d{2})", re.I),
]
RX_ATE = re.compile(r"(?:atualizad\w*|data[- ]base)[^.;]{0,25}?(?:at[eé]|em|de)\s+(\d{1,2}/\d{1,2}/\d{2,4}|\d{1,2}/\d{4}|\w+\s*(?:/|de)\s*\d{4})", re.I)


def _num(s: str) -> float:
    return float(s.replace(".", "").replace(",", "."))


def _ate(trecho: str) -> date | None:
    m = RX_ATE.search(trecho or "")
    if not m:
        return None
    s = m.group(1).lower()
    m2 = re.match(r"(\d{1,2})/(\d{1,2})/(\d{2,4})$", s)
    if m2:
        a = int(m2.group(3)) + (2000 if len(m2.group(3)) == 2 else 0)
        return date(a, int(m2.group(2)), 1)
    m2 = re.match(r"(\d{1,2})/(\d{4})$", s)
    if m2:
        return date(int(m2.group(2)), int(m2.group(1)), 1)
    m2 = re.match(r"(\w+)\s*(?:/|de)\s*(\d{4})", s)
    if m2:
        for nome, i in MESES.items():
            if m2.group(1).startswith(nome[:3]):
                return date(int(m2.group(2)), i, 1)
    return None


def titulo_dos_autos(titulos: list[dict]) -> dict:
    """Condenação (sentença/acórdão mais recentes) e critérios de atualização."""
    decs = []
    for t in sorted(titulos, key=lambda x: x["ordem"]):
        tipo = "Acórdão" if RX_ACORDAO.search(t["tipo"] + " " + t["texto"][:600]) else (
            "Sentença" if RX_SENTENCA.search(t["tipo"] + " " + t["texto"]) else "")
        if not tipo or re.search(r"cumprimento|execu", t.get("classe", ""), re.I) and tipo == "Sentença" \
                and re.search(r"impugna|satisfa|extin", t["texto"], re.I):
            continue
        decs.append({"data": data_doc(t["texto"]) or "", "tipo": tipo, "texto": t["texto"], "link": t["fls"]})
    c = C.condenacao_do_processo(decs)
    return c


def decidido_no_cumprimento(titulos: list[dict]) -> dict:
    """Valor homologado/decidido em decisão do cumprimento (a mais recente), com a data-base."""
    achados = []
    for t in sorted(titulos, key=lambda x: x["ordem"]):
        txt = re.sub(r"\s+", " ", t["texto"])
        for rx in RX_DECIDIDO:
            for m in rx.finditer(txt):
                v = _num(m.group(1))
                antes = txt[max(0, m.start() - 80):m.start()]
                if v < 50 or re.search(r"honor[aá]rio|custas|multa|perit|taxa judici", txt[m.start():m.end()] + antes[-40:], re.I):
                    continue
                tre = txt[max(0, m.start() - 200):m.end() + 160]
                achados.append({"valor": v, "fls": t["fls"], "trecho": tre, "data_base": _ate(txt[m.start():m.end() + 160]),
                                "data_decisao": data_doc(t["texto"])})
    return achados[-1] if achados else {}


def montar(item: dict, dados: dict, ind: C.Indices | None, hoje: date | None = None) -> dict:
    """Junta o que foi lido em uma linha de resultado."""
    hoje = hoje or date.today()
    titulos = dados.get("_titulos", [])
    out = {"Autor": item.get("nome", ""), "Processo principal": item["principal"], "Cumprimento": item.get("cumprimento", ""),
           "Autos lidos": "; ".join(dados.get("autos_lidos", [])), "Peças lidas": dados.get("pecas_lidas", 0)}
    c = titulo_dos_autos(titulos)
    if c:
        out.update({"Condenação — danos morais (R$)": c.get("moral"), "Condenação — danos materiais (R$)": c.get("material"),
                    "Em dobro sem valor fixado": "sim" if c.get("em_dobro") and c.get("material") is None else "",
                    "Índice de correção": c.get("indice_rotulo") or "não indicado", "Juros": c.get("juros") or "não indicado",
                    "Termo da correção": c.get("termo_correcao", ""), "Termo dos juros": c.get("termo_juros", ""),
                    "Título: decisão (fls.)": f"{c['ultima']['tipo']} — {c['ultima']['link']}",
                    "Trecho do título": (c.get("trecho") or "")[:700]})
        primeira = min((C._data(d) for d in [data_doc(t["texto"]) for t in titulos] if C._data(d)), default=None)
        at = C.atualizar_valor(c, ind, primeira, hoje)
        out["Título atualizado até hoje (R$)"] = at.get("valor_atualizado")
        out["Obs. do título"] = at.get("obs_valor", "")
    dec = decidido_no_cumprimento([t for t in titulos if re.search(r"cumprimento|execu", t.get("classe", ""), re.I)] or titulos)
    final, origem, base, conf = None, "", None, "Baixa"
    if dec:
        final, origem, base, conf = dec["valor"], f"Decidido/homologado pelo juízo ({dec['fls']})", dec.get("data_base"), "Alta"
        out["Trecho da decisão do valor"] = dec["trecho"][:700]
    elif dados.get("valor_homologado") and not re.search(r"levantamento|dep[oó]sit|MLE|satisfa[cç][aã]o parcial",
                                                         dados.get("trecho_homologado") or "", re.I):
        final, origem, conf = dados["valor_homologado"], f"Homologado ({dados.get('fls_homologado', '')})", "Alta"
        base = _ate("atualizado até " + dados.get("homologado_atualizado_ate", "")) if dados.get("homologado_atualizado_ate") else None
        out["Trecho da decisão do valor"] = (dados.get("trecho_homologado") or "")[:700]
    elif dados.get("ultimo_valor"):
        final, origem, conf = dados["ultimo_valor"], f"{dados.get('ultimo_valor_tipo', '')} ({dados.get('ultimo_valor_peca', '')})", "Média"
        base = _ate(dados.get("trecho_ultimo_valor", ""))
        out["Trecho da decisão do valor"] = (dados.get("trecho_ultimo_valor") or "")[:700]
    elif dados.get("valor_cobrado"):
        final, origem, conf = dados["valor_cobrado"], f"Cobrado no cumprimento ({dados.get('fls_cobrado', '')})", "Média"
        base = _ate(dados.get("trecho_cobrado", ""))
    elif c:
        final = round((c.get("moral") or 0) + (c.get("material") or 0), 2) or None
        origem, conf = "Condenação do título (sem valor de cumprimento nos autos)", "Média" if final else "Baixa"
    out.update({"Valor final (R$)": final, "Origem do valor final": origem,
                "Data-base do valor final": base.strftime("%m/%Y") if base else "",
                "Já levantado (R$)": dados.get("valor_levantado"), "Confiança": conf})
    extinto = any(re.search(r"(?:julgo|declaro)\s+extint\w*[^.]{0,160}(?:924|satisfa)|satisfa\w+\s+(?:da\s+obriga|do\s+d[eé]bito)[^.]{0,80}extint",
                            re.sub(r"\s+", " ", t["texto"]), re.I) for t in titulos if re.search(r"cumprimento|execu", t.get("classe", ""), re.I))
    if extinto:
        out["Situação do cumprimento"] = "EXTINTO por satisfação (pago/depositado)"
    # atualização do valor final pelo critério do título (ou padrão TJSP)
    if final and extinto:
        out["Valor final atualizado até hoje (R$)"] = final
        out["Critério usado na atualização"] = "cumprimento extinto por satisfação: valor já depositado/pago (não se atualiza)"
    elif final and base and ind and ind.disponivel():
        idx = (c or {}).get("indice") or "TJSP"
        reg = (c or {}).get("juros") or "taxa legal"
        if idx == "SELIC" or reg == "selic":
            j, _ = ind.juros("selic", base, hoje, None)
            v = final * (1 + j / 100)
        else:
            f, _ = ind.fator(idx, base, hoje)
            j, _ = ind.juros("1%" if reg == "legal" else reg, base, hoje, None)
            v = final * f * (1 + j / 100)
        out["Valor final atualizado até hoje (R$)"] = round(v, 2)
        out["Critério usado na atualização"] = (f"{(c or {}).get('indice_rotulo') or 'Tabela Prática TJSP (padrão)'} + "
                                               f"{'SELIC' if reg == 'selic' else 'juros legais (1% até 29/08/2024, taxa legal depois)'}")
    elif final and not base:
        out["Critério usado na atualização"] = "sem data-base no documento: não atualizado"
    return out


# --------------------------------------------------------------------------- execução
def executar_lista(banco: BancoAdv, lid: int, params=None, progresso=None, parar: threading.Event | None = None) -> None:
    bl = BancoLista(banco)
    p = {**esaj.PARAMS_PADRAO, **PARAMS_LISTA, **(params or {})}
    item_por_chave = {i["chave"]: i for i in bl.lista(lid)["itens"]}
    feitos = bl.resultados(lid)
    fila = [i for k, i in item_por_chave.items() if feitos.get(k, ("",))[0] not in ("ok",)]

    def prog(m):
        bl.log(lid, m)
        if progresso:
            progresso(m)
    bl.estado(lid, "em andamento")
    prog(f"Leitura dos autos: {len(item_por_chave)} processos, {len(fila)} a ler. Ritmo: 1 a cada {p['pausa_min']}-{p['pausa_max']} s.")
    leitor = esaj.LeitorEsaj(p, prog, parar)
    try:
        leitor.conectar()
        erros = 0
        for i, it in enumerate(fila, 1):
            if parar is not None and parar.is_set():
                bl.estado(lid, "interrompida")
                prog("Interrompido. Clique em Iniciar para continuar de onde parou.")
                return
            # começa pelo cumprimento (se estiver no e-SAJ) e segue para o principal; senão, pelo principal
            alvo = it["cumprimento"] if it.get("cumprimento") and not esaj.eh_eproc(it["cumprimento"]) else it["principal"]
            try:
                status, dados = esaj.ler_autos(leitor, alvo, [])
                if status != "ok" and alvo != it["principal"]:
                    status, dados = esaj.ler_autos(leitor, it["principal"], [])
                erros = 0
            except esaj.SessaoEncerrada as e:
                bl.estado(lid, "interrompida")
                prog(f"Parado: {e}. Faça o login de novo na janela do Chrome e clique em Iniciar.")
                return
            except esaj.LimiteEsaj as e:
                bl.estado(lid, "interrompida")
                prog(f"O TJSP limitou as consultas: {e}. Tente mais tarde (Iniciar continua de onde parou).")
                return
            except Exception as e:  # noqa: BLE001
                log.exception("Falha em %s", alvo)
                status, dados = "erro", {"erro": str(e)[:400]}
                erros += 1
            bl.salvar(lid, it["chave"], status, dados)
            prog(f"{i}/{len(fila)} · {it['principal']} · {status}" + (f" · {dados.get('erro', '')[:140]}" if status == "erro" else ""))
            if erros >= 3:
                bl.estado(lid, "interrompida")
                prog("PARADO após 3 erros seguidos — confira o login no Chrome da plataforma e clique em Iniciar.")
                return
            if i < len(fila):
                leitor._espera(p["pausa_min"], p["pausa_max"])
        bl.estado(lid, "concluída")
        prog("Leitura concluída. Gere o Excel.")
    finally:
        leitor.fechar()


def tabela(banco: BancoAdv, lid: int, hoje: date | None = None) -> pd.DataFrame:
    bl = BancoLista(banco)
    ind = C.Indices(banco.con)
    try:
        ind.atualizar()
    except Exception:  # noqa: BLE001
        pass
    res = bl.resultados(lid)
    linhas = []
    for it in bl.lista(lid)["itens"]:
        st, dados, ts = res.get(it["chave"], ("não lido", {}, ""))
        linha = {"Situação da leitura": st, "Lido em": ts[:16].replace("T", " ")}
        if st == "ok":
            linha.update(montar(it, dados, ind, hoje))
        else:
            linha.update({"Autor": it.get("nome", ""), "Processo principal": it["principal"], "Cumprimento": it.get("cumprimento", ""),
                          "Autos lidos": "; ".join(dados.get("autos_lidos", [])) if dados else "",
                          "Obs.": dados.get("erro", "") if dados else ("processo no eproc: leitura ainda não disponível"
                                                                     if esaj.eh_eproc(it["principal"]) else "")})
        linhas.append(linha)
    return pd.DataFrame(linhas)


def exportar(banco: BancoAdv, lid: int) -> bytes:
    df = tabela(banco, lid)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="xlsxwriter") as xw:
        df.to_excel(xw, sheet_name="Valores nos autos", index=False)
        ws = xw.sheets["Valores nos autos"]
        wb = xw.book
        brl = wb.add_format({"num_format": '"R$" #,##0.00', "font_name": "Arial", "font_size": 10})
        txt = wb.add_format({"font_name": "Arial", "font_size": 10, "text_wrap": True, "valign": "top"})
        for j, c in enumerate(df.columns):
            ws.set_column(j, j, 16 if "(R$)" in c else (60 if c.startswith("Trecho") else 22), brl if "(R$)" in c else txt)
        ws.autofilter(0, 0, len(df), len(df.columns) - 1)
        ws.freeze_panes(1, 3)
        pd.DataFrame({"Item": ["Fonte", "Valor final", "Atualização", "Confiança", "Limites"],
                      "Descrição": ["Peças lidas dentro dos autos no e-SAJ do TJSP (login do advogado com certificado A3).",
                                    "Ordem: valor decidido/homologado pelo juízo no cumprimento > valor homologado > último valor nos autos "
                                    "(decisão, planilha, impugnação, depósito) > valor cobrado > condenação do título.",
                                    "Pelo índice e juros do título; sem índice no título, Tabela Prática do TJSP (INPC até ago/2024, IPCA-15 "
                                    "depois) + juros legais (1% a.m. até 29/08/2024, taxa legal depois). Índices do Banco Central.",
                                    "Alta = decidido/homologado pelo juízo; Média = planilha/peça de parte ou título; Baixa = sem valor nos autos lidos.",
                                    "Processos no eproc (numeração 4xxxxxx e cumprimentos migrados) ainda não são lidos. Confira os trechos."]}
                     ).to_excel(xw, sheet_name="Metodologia", index=False)
    return buf.getvalue()
