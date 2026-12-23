"""Levantamento de créditos judiciais: ações INDENIZATÓRIAS contra as empresas-alvo (alvos.yaml) cuja fase atual
é certa — trânsito em julgado certificado, ou cumprimento de sentença (provisório ou definitivo).

Fontes: DJEN (publicações: partes, advogados, decisões, valores) + DataJud (classe, assuntos, movimentos).
Regra de ouro: só entra na planilha "Resultado" o que tem prova da fase; dúvida vai para "Revisar" com o motivo.

Etapas (retomáveis): 1 descoberta no DJEN -> 2 publicações de cada processo -> 3 classificação (com DataJud).
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from . import advogados as A
from . import advogados_exec as AX
from . import condenacao as C
from . import datajud as DJ
from .carteira import Alvo
from .djen import ClienteDJEN, Comunicacao
from .texto import formatar_cnj, limpar_html, normalizar, normalizar_preservando_posicoes, so_digitos

log = logging.getLogger(__name__)

PARAMS_PADRAO = {
    "dias": 730,                    # período de busca no DJEN (se não houver início/fim)
    "termos_transito": ["transitou em julgado", "transito em julgado"],
    "classes_cumprimento": ["CUMPRIMENTO DE SENTENÇA", "CUMPRIMENTO PROVISÓRIO DE SENTENÇA"],
    # o DJEN ignora o filtro nomeClasse (confirmado em 21/12/2026); o filtro 'texto' funciona e é usado também para cumprimentos
    "termos_cumprimento": ["cumprimento de sentença", "cumprimento provisório"],
    "max_candidatos_por_alvo": 5000,
    "autos_tribunais": ["TJSP"],    # só estes tribunais têm os autos baixados; lista vazia = todos os que a Central sabe baixar
    "autos_sem_transito": False,    # True = também baixa os autos de quem o DJEN não mostra trânsito/cumprimento (muito mais lento)
    "usar_autos": True,             # fonte principal da fase: autos baixados do e-SAJ/eproc (Central de Autos)
    "usar_datajud": False,          # DataJud: opcional (instável); desligado por padrão
    "datajud_threads": 4,
    "lote_ciclo": 1000,             # processa os candidatos em ciclos de N (publicações → triagem → autos → classificação → planilha); 0 = tudo de uma vez
}

FASE_TRANSITO = "Trânsito em julgado"
FASE_CUMPR_DEF = "Cumprimento de Sentença Definitivo"
FASE_CUMPR_PROV = "Cumprimento de Sentença Provisório"

RX_CUMPR_CLASSE = DJ.RX_CUMPR_CLASSE
RX_SATISFEITO = re.compile(r"satisfacao (?:integral )?da (?:obrigacao|divida|execucao)|extingo a execucao|julgo extint[ao] a execucao|"
                           r"pagamento integral|quitacao integral|extinta a execucao|extinto o cumprimento")
RX_CPF = re.compile(r"(?<!\d)(\d{3}\.?\d{3}\.?\d{3}-?\d{2})(?!\d)")
RX_CPF_MASC = re.compile(r"[\d*xX]{3}\.[\d*xX]{3}\.[\d*xX]{3}-[\d*xX]{2}")
RX_PRINCIPAL = re.compile(r"processo\s+principal\D{0,30}(\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4})")
ESQUEMA = """
CREATE TABLE IF NOT EXISTS lev_exec (id INTEGER PRIMARY KEY AUTOINCREMENT, criada_em TEXT, alvos TEXT, inicio TEXT, fim TEXT,
    params TEXT, status TEXT, etapa TEXT, atualizada_em TEXT);
CREATE TABLE IF NOT EXISTS lev_log (exec_id INTEGER, ts TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS lev_com (id TEXT PRIMARY KEY, numero TEXT, tribunal TEXT, data TEXT, tipo_documento TEXT, classe TEXT,
    orgao TEXT, texto TEXT, link TEXT, destinatarios TEXT, advogados TEXT);
CREATE INDEX IF NOT EXISTS ix_levcom_num ON lev_com(numero);
CREATE TABLE IF NOT EXISTS lev_cand (exec_id INTEGER, alvo_id TEXT, numero TEXT, fonte TEXT, completo INTEGER DEFAULT 0,
    PRIMARY KEY (exec_id, alvo_id, numero));
CREATE TABLE IF NOT EXISTS lev_autos (numero TEXT PRIMARY KEY, status TEXT, sistema TEXT, erro TEXT, arquivo TEXT, leitura TEXT, atualizado TEXT);
CREATE TABLE IF NOT EXISTS lev_proc (exec_id INTEGER, alvo_id TEXT, numero TEXT, status TEXT, motivo TEXT, dados TEXT,
    PRIMARY KEY (exec_id, alvo_id, numero));
CREATE TABLE IF NOT EXISTS lev_flag (chave TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS lev_ciclo (exec_id INTEGER, numero TEXT, ciclo INTEGER, PRIMARY KEY (exec_id, numero));
"""


TRIBUNAL_TR = {"TJAC": "01", "TJAL": "02", "TJAP": "03", "TJAM": "04", "TJBA": "05", "TJCE": "06", "TJDFT": "07", "TJES": "08",
               "TJGO": "09", "TJMA": "10", "TJMT": "11", "TJMS": "12", "TJMG": "13", "TJPA": "14", "TJPB": "15", "TJPR": "16",
               "TJPE": "17", "TJPI": "18", "TJRJ": "19", "TJRN": "20", "TJRS": "21", "TJRO": "22", "TJRR": "23", "TJSC": "24",
               "TJSE": "25", "TJSP": "26", "TJTO": "27"}


def no_escopo(numero: str, params: dict) -> bool:
    """O processo é de um dos tribunais escolhidos para o levantamento? (lista vazia = todos)"""
    sel = [t.upper() for t in (params.get("autos_tribunais") or [])]
    if not sel:
        return True
    d = so_digitos(numero)
    return len(d) == 20 and d[13] == "8" and any(TRIBUNAL_TR.get(t) == d[14:16] for t in sel)


class BancoLev:
    def __init__(self, caminho: str | Path):
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        self.caminho = str(caminho)
        self._l = threading.local()
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(ESQUEMA)
        self.con.commit()

    @property
    def con(self) -> sqlite3.Connection:
        c = getattr(self._l, "c", None)
        if c is None:
            c = sqlite3.connect(self.caminho, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=30000")
            self._l.c = c
        return c

    def nova(self, alvos, inicio, fim, params) -> int:
        ag = datetime.now().isoformat(timespec="seconds")
        cur = self.con.execute("INSERT INTO lev_exec (criada_em, alvos, inicio, fim, params, status, etapa, atualizada_em)"
                               " VALUES (?,?,?,?,?, 'em andamento', 'descoberta', ?)",
                               (ag, json.dumps(alvos), str(inicio), str(fim), json.dumps(params), ag))
        self.con.commit()
        return cur.lastrowid

    def execucao(self, eid):
        return self.con.execute("SELECT * FROM lev_exec WHERE id=?", (eid,)).fetchone()

    def execucoes(self):
        return self.con.execute("SELECT * FROM lev_exec ORDER BY id DESC").fetchall()

    def atualizar(self, eid, **campos):
        campos["atualizada_em"] = datetime.now().isoformat(timespec="seconds")
        self.con.execute(f"UPDATE lev_exec SET {', '.join(f'{k}=?' for k in campos)} WHERE id=?", (*campos.values(), eid))
        self.con.commit()

    def log(self, eid, msg):
        self.con.execute("INSERT INTO lev_log VALUES (?,?,?)", (eid, datetime.now().isoformat(timespec="seconds"), msg))
        self.con.commit()

    def logs(self, eid, n=15):
        return [r["msg"] for r in self.con.execute("SELECT msg FROM lev_log WHERE exec_id=? ORDER BY rowid DESC LIMIT ?", (eid, n))][::-1]

    def autos(self, numero: str):
        return self.con.execute("SELECT * FROM lev_autos WHERE numero=?", (so_digitos(numero),)).fetchone()

    def salvar_autos(self, numero: str, status: str, sistema: str = "", erro: str = "", arquivo: str = "", leitura: dict | None = None):
        self.con.execute("INSERT OR REPLACE INTO lev_autos VALUES (?,?,?,?,?,?,?)",
                         (so_digitos(numero), status, sistema, erro[:500], arquivo, json.dumps(leitura or {}, ensure_ascii=False, default=str),
                          datetime.now().isoformat(timespec="seconds")))
        self.con.commit()

    def leitura(self, numero: str) -> dict | None:
        r = self.autos(numero)
        if not r:
            return None
        d = json.loads(r["leitura"] or "{}")
        if not d:
            d = {"ok": False, "erro": r["erro"] or r["status"]}
        d.setdefault("status_autos", r["status"])
        d["arquivo"] = r["arquivo"]
        return d

    def salvar_pubs(self, comunicacoes: list[Comunicacao]) -> None:
        linhas = []
        for c in comunicacoes:
            linhas.append((c.id, c.numero_processo, c.tribunal, c.data, c.tipo_documento, c.classe, c.orgao, c.texto, c.link,
                           json.dumps(c.destinatarios, ensure_ascii=False), json.dumps(A.advogados_da(c), ensure_ascii=False)))
        self.con.executemany("INSERT OR REPLACE INTO lev_com VALUES (?,?,?,?,?,?,?,?,?,?,?)", linhas)
        self.con.commit()

    def pubs(self, numero: str) -> list[dict]:
        out = []
        for r in self.con.execute("SELECT * FROM lev_com WHERE numero=? ORDER BY data", (numero,)):
            d = dict(r)
            d["destinatarios"] = json.loads(d["destinatarios"] or "[]")
            d["advogados"] = json.loads(d["advogados"] or "[]")
            out.append(d)
        return out


# ====================================================================== 1. DESCOBERTA NO DJEN
def sondar_filtros(cli: ClienteDJEN, nome: str, fim: date | None = None) -> dict:
    """Confere se o DJEN realmente aplica os filtros 'texto' e 'nomeClasse' (compara com a busca sem filtro).
    Se um filtro for ignorado, a contagem não diminui — e usá-lo seria varrer tudo sem perceber."""
    fim = fim or date.today()
    for janela in (3, 10, 30):
        ini = fim - timedelta(days=janela)
        base = {"nomeParte": nome, "dataDisponibilizacaoInicio": ini.isoformat(), "dataDisponibilizacaoFim": fim.isoformat()}
        total, _ = cli.pagina(base, 1)
        if total >= 40:
            break
    if total < 40:
        return {"texto": None, "classe": None, "base": total, "obs": "poucas publicações no período da sonda; filtros não puderam ser conferidos"}
    t, _ = cli.pagina({**base, "texto": "transitou em julgado"}, 1)
    c, _ = cli.pagina({**base, "nomeClasse": "CUMPRIMENTO DE SENTENÇA"}, 1)
    return {"texto": t < total, "classe": c < total, "base": total, "com_texto": t, "com_classe": c}


def descobrir(banco: BancoLev, cli: ClienteDJEN, eid: int, alvos: list[Alvo], ini: date, fim: date, params: dict,
              prog, parar=None) -> None:
    for a in alvos:
        existentes = banco.con.execute("SELECT COUNT(*) FROM lev_cand WHERE exec_id=? AND alvo_id=?", (eid, a.id)).fetchone()[0]
        ja = banco.con.execute("SELECT 1 FROM lev_log WHERE exec_id=? AND msg=?", (eid, f"descoberta concluída: {a.id}")).fetchone()
        if ja:
            continue
        prog(f"{a.nome}: conferindo os filtros do DJEN…")
        filtros = []
        sonda = sondar_filtros(cli, a.nomes_djen[0], fim)
        prog(f"{a.nome}: filtro 'texto' {'funciona' if sonda['texto'] else 'NÃO confirmado'}, "
             f"filtro 'classe' {'funciona' if sonda['classe'] else 'NÃO confirmado'} ({sonda.get('base', '?')} publicações na sonda)")
        if sonda["texto"] is not False:
            filtros += [("texto", {"texto": t}) for t in params["termos_transito"]]
        if sonda["classe"]:
            filtros += [("classe", {"nomeClasse": c}) for c in params["classes_cumprimento"]]
        elif sonda["texto"] is not False:
            filtros += [("texto", {"texto": t}) for t in params.get("termos_cumprimento", [])]
        if not filtros:
            prog(f"{a.nome}: o DJEN não aplicou nenhum dos filtros; empresa pulada para não varrer todas as publicações. "
                 f"Veja 'python cli.py levantamento-teste'.")
            banco.log(eid, f"descoberta concluída: {a.id}")
            continue
        achados: dict[str, str] = {}
        for nome in a.nomes_djen:
            for rotulo, f in filtros:
                if parar is not None and parar.is_set():
                    return
                n0 = len(achados)
                extra = {"siglaTribunal": params["autos_tribunais"][0].upper()} if len(params.get("autos_tribunais") or []) == 1 else {}
                for item in A.percorrer(cli, {"nomeParte": nome, **extra, **f}, ini, fim, parar):
                    c = Comunicacao.de_json(item)
                    if c.numero_processo and c.numero_processo not in achados and no_escopo(c.numero_processo, params):
                        achados[c.numero_processo] = f"{rotulo}:{nome}"
                    if len(achados) >= params["max_candidatos_por_alvo"]:
                        break
                prog(f"{a.nome} · {nome} · {rotulo}={list(f.values())[0]}: +{len(achados) - n0} processos (total {len(achados)})")
        banco.con.executemany("INSERT OR IGNORE INTO lev_cand (exec_id, alvo_id, numero, fonte) VALUES (?,?,?,?)",
                              [(eid, a.id, n, fonte) for n, fonte in achados.items()])
        banco.con.commit()
        banco.log(eid, f"descoberta concluída: {a.id}")
        prog(f"{a.nome}: {len(achados)} processos candidatos")


# ====================================================================== 2. PUBLICAÇÕES DE CADA PROCESSO
def completar(banco: BancoLev, cli: ClienteDJEN, eid: int, prog, parar=None, params: dict | None = None, numeros: set | None = None) -> None:
    pend = [r["numero"] for r in banco.con.execute("SELECT DISTINCT numero FROM lev_cand WHERE exec_id=? AND completo=0", (eid,))
            if no_escopo(r["numero"], params or {}) and (numeros is None or r["numero"] in numeros)]
    prog(f"Buscando as publicações de {len(pend)} processos…")
    for i, n in enumerate(pend, 1):
        if parar is not None and parar.is_set():
            return
        try:
            banco.salvar_pubs(cli.por_processo(n))
        except Exception as e:  # noqa: BLE001
            prog(f"{n}: falha no DJEN ({str(e)[:80]}); fica para a próxima rodada")
            continue
        banco.con.execute("UPDATE lev_cand SET completo=1 WHERE exec_id=? AND numero=?", (eid, n))
        banco.con.commit()
        if i % 25 == 0:
            prog(f"Publicações: {i}/{len(pend)} processos")


# ====================================================================== 3. CLASSIFICAÇÃO
def _cpf_valido(s: str) -> bool:
    d = so_digitos(s)
    if len(d) != 11 or d == d[0] * 11:
        return False
    for n in (9, 10):
        soma = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        if (soma * 10 % 11) % 10 != int(d[n]):
            return False
    return True


def _fmt_cpf(s: str) -> str:
    d = so_digitos(s)
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"


def cpfs_dos_autores(pubs: list[dict], autores: list[str]) -> dict[str, str]:
    """CPF de cada autor, só quando aparece junto ao nome nas publicações (CPF válido). Mascarado = parcial."""
    out: dict[str, str] = {}
    for p in pubs:
        t = limpar_html(p.get("texto") or "")
        tn = normalizar(t)
        for nome in autores:
            nn = normalizar(nome)
            if not nn or nn in out and not out[nn].startswith("(parcial"):
                continue
            for m in re.finditer(re.escape(nn), tn):
                trecho = t[m.end():m.end() + 140]
                for c in RX_CPF.finditer(trecho):
                    if _cpf_valido(c.group(1)):
                        out[nn] = _fmt_cpf(c.group(1))
                        break
                else:
                    mm = RX_CPF_MASC.search(trecho)
                    if mm and nn not in out:
                        out[nn] = f"(parcial) {mm.group(0)}"
                if nn in out and not out[nn].startswith("(parcial"):
                    break
    return {n: out[normalizar(n)] for n in autores if normalizar(n) in out}


def carregar_perfis(caminho_adv: str | Path) -> dict[str, str]:
    """{chave_do_advogado: 'autor'|'empresa'} já apurado no levantamento de top advogados (leitura somente)."""
    perfis: dict[str, str] = {}
    try:
        c = sqlite3.connect(f"file:{caminho_adv}?mode=ro", uri=True, timeout=30)
        for chave, lado in c.execute("SELECT chave, lado FROM adv_candidatos WHERE lado IN ('autor','empresa')"):
            perfis[chave] = lado
        c.close()
    except Exception as e:  # noqa: BLE001
        log.info("Perfis de advogados indisponíveis (%s)", e)
    return perfis


def advogados_do_autor(pubs: list[dict], nomes_empresa: list[str], perfis: dict[str, str] | None = None) -> tuple[list[dict], list[dict]]:
    """(advogados do autor confirmados, advogados intimados cujo lado não foi confirmado)."""
    perfis = perfis or {}
    votos: Counter = Counter()
    info: dict[str, dict] = {}
    for p in pubs:
        advs = p.get("advogados") or []
        if not advs:
            continue
        lados = A.lados_no_texto(p.get("texto") or "", nomes_empresa)
        lado_dest = A.lado_destinatarios(p.get("destinatarios") or [])
        for ad in advs:
            k = ad["chave"]
            info.setdefault(k, ad)
            kk = A.casa_chave(k, set(lados)) if lados else None
            kp = A.casa_chave(k, set(perfis)) if perfis else None
            if kp:
                votos[(k, perfis[kp])] += 2
            if kk:
                votos[(k, lados[kk])] += 3
            elif lado_dest == "PF":
                votos[(k, "autor")] += 1
            elif lado_dest == "PJ":
                votos[(k, "empresa")] += 1
    escolhidos = sorted(((v, k) for (k, l), v in votos.items() if l == "autor" and v > votos.get((k, "empresa"), 0)), reverse=True)
    confirmados = [info[k] for _, k in escolhidos[:3]]
    ok = {x["chave"] for x in confirmados}
    contra = {k for (k, l), v in votos.items() if l == "empresa" and v > votos.get((k, "autor"), 0)}
    duvida = [v for k, v in info.items() if k not in ok and k not in contra]
    return confirmados, duvida[:3]


def _classe_principal(pubs: list[dict], dj: dict) -> str:
    classes = [c for c in (dj.get("classes") or []) if not RX_CUMPR_CLASSE.search(normalizar(c))] if dj.get("encontrado") else []
    if classes:
        return classes[0]
    for p in reversed(pubs):
        if p.get("classe") and not RX_CUMPR_CLASSE.search(normalizar(p["classe"])):
            return p["classe"]
    return ""


def _trecho_cumprimento(p: dict) -> str:
    if not p.get("texto"):
        return ""
    orig = limpar_html(p["texto"])
    t = normalizar_preservando_posicoes(orig)
    m = re.search(r"cumprimento|execucao", t)
    return orig[max(0, m.start() - 80):m.start() + 260] if m else orig[:300]


def _descartar(motivo: str) -> dict:
    return {"status": "descartado", "motivo": motivo}


def _valor_dos_autos(au: dict, ind, primeira_pub: str = "", hoje: date | None = None) -> dict | None:
    """Sem condenação em valor na decisão: usa o último valor identificado nos autos e o atualiza pela Tabela Prática do TJSP
    (INPC até ago/2024 e IPCA-15 desde set/2024), da data do valor até hoje. Juros não entram (termo e taxa não definidos)."""
    hoje = hoje or date.today()
    vs = [v for v in (au.get("valores_autos") or []) if v.get("valor") and 10 <= v["valor"] <= 3_000_000]   # fora valores absurdos (leitura de OCR/planilha)

    def ultimo(pred):
        xs = [v for v in vs if pred(v)]
        return max(xs, key=lambda v: v["ordem"]) if xs else None
    esc, rot = None, ""
    fortes = [v for v in vs if v["categoria"] == "Valor atualizado"]
    if fortes:
        esc, rot = max([v for v in fortes if v.get("total")] or fortes, key=lambda v: v["ordem"]), "Valor atualizado indicado nos autos"
    if not esc:
        esc, rot = ultimo(lambda v: v["categoria"] == "Condenação (decisão)"), "Condenação indicada nos autos"
    if not esc:
        esc, rot = ultimo(lambda v: v["categoria"].startswith("Débito")), "Débito/valor da execução indicado nos autos"
    if not esc and au.get("valor_causa_autos"):
        esc, rot = {"valor": au["valor_causa_autos"], "data_ref": "", "peca": "capa/petição inicial", "pagina": "", "categoria": "Valor da causa"}, "Valor da causa (único valor encontrado nos autos)"
    if not esc:
        return None
    dref = (esc.get("data_ref") or "")
    origem_data = "data do valor nos autos"
    try:
        d0 = date.fromisoformat(dref[:10]) if len(dref) >= 10 else (date(int(dref[:4]), int(dref[5:7]), 1) if len(dref) >= 7 else None)
    except ValueError:
        d0 = None
    if d0 is None and primeira_pub:
        try:
            d0, origem_data = date.fromisoformat(primeira_pub[:10]), "aproximada pela 1ª publicação do processo no DJEN (autos sem data do valor)"
        except ValueError:
            d0 = None
    out = {"valor_condenacao": round(float(esc["valor"]), 2), "valor_morais": None, "valor_materiais": None,
           "origem_valor": rot + f" ({esc.get('autoridade', '')})".replace(" ()", ""), "base_valor": f"{esc.get('peca', '')}, pág. {esc.get('pagina', '')} do PDF",
           "data_valor": dref[:10], "link_valor": "",
           "indice": "Tabela Prática do TJSP (critério não definido nos autos; INPC até ago/2024 e IPCA-15 desde set/2024)",
           "juros": "não aplicados (critério de juros não definido)", "termo_correcao": f"{d0.strftime('%d/%m/%Y')} — {origem_data}" if d0 else "",
           "termo_juros": "", "valor_atualizado": None, "data_atualizacao": "", "obs_valor": ""}
    if d0 is None or not ind or not ind.disponivel():
        out["obs_valor"] = "último valor identificado nos autos; não atualizado (" + ("sem data de referência" if d0 is None else "índices indisponíveis") + ")"
        return out
    f, um = ind.fator("TJSP", d0, hoje)
    out.update(valor_atualizado=round(float(esc["valor"]) * f, 2), data_atualizacao=hoje.isoformat(),
               obs_valor="último valor identificado nos autos, atualizado pela Tabela Prática do TJSP (sem juros)" +
                         (f"; índices disponíveis até {um[5:]}/{um[:4]}" if um else ""))
    return out


def avaliar(a: Alvo, numero: str, pubs: list[dict], dj: dict | None, ind=None, vc=None, perfis: dict | None = None,
            autos: dict | None = None) -> dict:
    """Decide se o processo entra (aprovado), precisa de conferência (revisar) ou não serve (descartado)."""
    pubs = sorted(pubs, key=lambda p: p.get("data") or "")
    nomes = a.nomes_polo
    if not pubs:
        return _descartar("sem publicações no DJEN")
    dj = dj or {}
    dj_ok = bool(dj.get("encontrado"))
    modo_autos = autos is not None            # True quando a leitura dos autos faz parte do levantamento
    au = autos if (autos and autos.get("ok")) else None
    polo = A.empresa_no_polo(pubs, nomes)
    if polo == "autora":
        return _descartar("a empresa é autora, não ré")
    r = A.classificar_processo(pubs, nomes)
    if r["resultado"] in (A.DESF, A.ACORDO, A.SEM_MERITO):
        return _descartar(f"decisão: {r['resultado']}")
    revisar: list[str] = []
    if polo == "?":
        revisar.append("não foi possível confirmar que a empresa é ré")

    # ---- fase
    pubs_cumpr = [p for p in pubs if RX_CUMPR_CLASSE.search(normalizar(p.get("classe") or ""))]
    cum_dj = dj.get("cumprimento") if dj_ok else None
    cum_au = au.get("cumprimento") if au else None
    trans_au = au.get("transito") if au else None
    prov_txt = any("provisorio" in normalizar(p.get("classe") or "") for p in pubs_cumpr) or \
        any(e.get("provisorio") for p in pubs_cumpr for e in A.eventos(p, nomes) if e["evento"] == "cumprimento")
    trans = None
    if trans_au:
        pg = f", pág. {trans_au['pagina']} do PDF" if trans_au.get("pagina") else ""
        trans = {"data": trans_au.get("data", ""), "trecho": trans_au.get("trecho", ""),
                 "fonte": f"Autos ({au.get('sistema', '')}): {trans_au['nivel']} — {trans_au.get('peca', '')}{pg}"}
    elif r["transito"] == "Confirmado":
        trans = {"data": r["data_transito"], "fonte": "DJEN (publicação atesta o trânsito)", "trecho": r["trecho_transito"]}
        if dj_ok and dj.get("transito"):
            trans["fonte"] = "DJEN + DataJud (movimento de trânsito em julgado)"
        if modo_autos:
            revisar.append("o DJEN indica trânsito em julgado, mas " + ("os autos baixados não trazem a certidão nem a movimentação de trânsito"
                                                                       if au else "os autos não puderam ser lidos") + " (certeza só pelo DJEN)")
    elif dj_ok and dj.get("transito"):
        trans = {"data": dj["transito"]["data"], "fonte": "DataJud (movimento registrado pelo tribunal)",
                 "trecho": f"{dj['transito']['movimento']} em {dj['transito']['data']}"}
    fase, ev_fase = "", {}
    if pubs_cumpr or cum_dj or cum_au:
        ambiguo = bool(cum_dj and cum_dj.get("ambiguo"))
        prov = bool(cum_au["provisorio"]) if cum_au else (bool(cum_dj["provisorio"]) if cum_dj else prov_txt)
        ult_cumpr = (pubs_cumpr[-1] if pubs_cumpr else {})
        ev_fase = {"data": (ult_cumpr.get("data") or "")[:10] or (trans or {}).get("data", ""),
                   "fonte": ("Autos (classe: " + cum_au["classe"] + ")") if cum_au else
                            (("DataJud (classe " + cum_dj["classe"] + ")") if cum_dj else ("DJEN (classe da publicação: " + (ult_cumpr.get("classe") or "") + ")")),
                   "trecho": _trecho_cumprimento(ult_cumpr), "link": ult_cumpr.get("link", "")}
        if modo_autos and not cum_au and au:
            revisar.append("os autos lidos não mostram a classe do cumprimento de sentença (fase vem só do DJEN/DataJud)")
        if modo_autos and not prov and not trans_au:
            revisar.append("cumprimento definitivo, mas sem certidão/movimento de trânsito nos autos lidos (o trânsito está no processo principal?)")
        if ambiguo:
            revisar.append("o DataJud mostra cumprimento provisório e definitivo (possível conversão): conferir qual é o atual")
            fase = FASE_CUMPR_DEF
        elif prov and trans and (trans["data"] or "") > (ev_fase["data"] or ""):
            revisar.append("cumprimento provisório com trânsito certificado depois: pode ter virado definitivo, conferir")
            fase = FASE_CUMPR_PROV
        else:
            fase = FASE_CUMPR_PROV if prov else FASE_CUMPR_DEF
    elif trans:
        fase = FASE_TRANSITO
        ev_fase = {"data": trans["data"], "fonte": trans["fonte"], "trecho": trans["trecho"], "link": r["link_decisao"]}
        if r["resultado"] not in (A.FAV, A.PARC):
            revisar.append("trânsito certificado, mas o resultado (condenação) não ficou claro nas publicações")
    else:
        return _descartar("sem trânsito certificado nem cumprimento de sentença nas fontes")

    # regra do Marcelo: autos baixados com trânsito confirmado (ou cumprimento nos autos) = Certeza, mesmo que falte outro critério
    nivel_ok = bool(trans_au and str(trans_au.get("nivel", "")).lower().startswith("confirmado"))
    forte = bool(au and (nivel_ok or cum_au or r["transito"] == "Confirmado"))

    # ---- quitação / extinção
    ultimas = " ".join(normalizar(limpar_html(p.get("texto") or ""))[:4000] for p in pubs[-3:])
    if RX_SATISFEITO.search(ultimas):
        revisar.append("indício de quitação ou extinção da execução nas últimas publicações")

    if autos and autos.get("situacao"):
        revisar.append(f"a capa dos autos mostra o processo como '{autos['situacao']}'")

    # ---- tipo de ação: indenizatória
    dec = AX._decisoes(pubs, nomes)
    cond = C.condenacao_do_processo(dec)
    if au:
        cond_au = C.condenacao_do_processo(au.get("decisoes") or [])
        cond = cond_au or cond
    ind_au = bool(au and DJ.RX_INDENIZ.search(normalizar(f"{au.get('assunto', '')} {au.get('classe', '')} {au.get('classe_principal', '')}")))
    if au and au.get("assunto") and not ind_au and not cond:
        if not forte:
            return _descartar("assunto não indenizatório (" + au["assunto"][:120] + ")")
        revisar.append("assunto não indenizatório pelos autos (" + au["assunto"][:120] + "): conferir")
    elif dj_ok and dj.get("assuntos") and not dj.get("indenizatoria") and not cond:
        if not forte:
            return _descartar("assunto não indenizatório (" + "; ".join(dj["assuntos"][:3]) + ")")
        revisar.append("assunto não indenizatório pelo DataJud (" + "; ".join(dj["assuntos"][:3]) + "): conferir")
    if not (cond or ind_au or (dj_ok and dj.get("indenizatoria"))):
        revisar.append("não foi possível confirmar que a ação é indenizatória")
    if modo_autos and not au:
        revisar.append("autos não lidos (falha no download ou ainda não baixados; será tentado de novo): " + ((autos or {}).get("erro") or "não baixados")[:150])

    # ---- partes, advogado, CPF, valor
    autores = [x.strip() for x in A.partes_autoras(pubs, nomes).replace(" e outros", "").split(";") if x.strip()]
    cpfs = cpfs_dos_autores(pubs, autores)
    advs, advs_duvida = advogados_do_autor(pubs, nomes, perfis)
    val = AX._valor(pubs, nomes, ind, vc, numero)
    if au and cond and au.get("decisoes") and C.condenacao_do_processo(au["decisoes"]):
        datas = sorted(p["data"][:10] for p in pubs if p.get("data"))
        try:
            prim = date.fromisoformat(datas[0]) if datas else None
        except ValueError:
            prim = None
        ult = (C.condenacao_do_processo(au["decisoes"]).get("ultima") or {})
        val = {**val, **C.atualizar_valor(C.condenacao_do_processo(au["decisoes"]), ind, prim),
               "origem_valor": f"{ult.get('tipo', 'Decisão')} nos autos", "base_valor": f"{ult.get('peca', '')}, pág. {ult.get('pagina', '')} do PDF",
               "data_valor": ult.get("data", "")}
    if au and not val.get("valor_condenacao") and not val.get("valor_atualizado"):
        fb = _valor_dos_autos(au, ind, (pubs[0].get("data") or "")[:10])
        if fb:
            val = {**val, **fb}
    classe = _classe_principal(pubs, dj)
    assuntos = "; ".join(dj.get("assuntos") or []) if dj_ok else ""
    comps = [x for x, v in (("danos morais", val.get("valor_morais")), ("danos materiais", val.get("valor_materiais"))) if v]
    tipo = "Indenizatória" + (f" ({' e '.join(comps)})" if comps else "")
    tipo += f" — classe: {classe}" if classe else ""
    tipo += f"; assunto: {assuntos}" if assuntos else ""
    ind_txt = val.get("indice") or cond.get("indice_rotulo") or ""
    juros = val.get("juros") or cond.get("juros") or ""
    t_cor = val.get("termo_correcao") or cond.get("termo_correcao") or ""
    t_jur = val.get("termo_juros") or cond.get("termo_juros") or ""
    criterio = "; ".join(x for x in (ind_txt, f"juros: {juros}" if juros else "", f"correção desde: {t_cor}" if t_cor else "",
                                      f"juros desde: {t_jur}" if t_jur else "") if x)
    texto_todo = " ".join(limpar_html(p.get("texto") or "") for p in pubs)
    m = RX_PRINCIPAL.search(normalizar(texto_todo))
    principal = formatar_cnj(m.group(1)) if m and so_digitos(m.group(1)) != so_digitos(numero) else ""
    dados = {
        "empresa": a.nome, "numero": formatar_cnj(numero), "principal": principal, "tribunal": pubs[-1].get("tribunal", ""),
        "autores": "; ".join(autores), "reu": a.nome,
        "cpf": "; ".join(f"{n}: {c}" for n, c in cpfs.items()) if cpfs else "",
        "advogado": "; ".join(f"{x['nome']} (OAB {x['oab']})" if x.get("oab") else x["nome"] for x in advs),
        "advogado_duvida": "; ".join(f"{x['nome']} (OAB {x['oab']})" if x.get("oab") else x["nome"] for x in advs_duvida),
        "valor_condenacao": val.get("valor_condenacao"), "origem_valor": " — ".join(x for x in (val.get("origem_valor"), val.get("base_valor"),
                                                                                                 val.get("data_valor")) if x),
        "link_valor": val.get("link_valor", ""), "criterio": criterio, "valor_atualizado": val.get("valor_atualizado"),
        "data_atualizacao": val.get("data_atualizacao", ""), "obs_valor": val.get("obs_valor", ""),
        "tipo_acao": tipo, "fase": fase, "data_fase": ev_fase.get("data", ""), "fonte_fase": ev_fase.get("fonte", ""),
        "trecho_fase": (ev_fase.get("trecho") or "")[:400], "link": ev_fase.get("link") or r["link_decisao"] or pubs[-1].get("link", ""),
        "resultado": r["resultado"], "data_transito": (trans or {}).get("data", ""), "n_pub": len(pubs),
        "datajud": "consultado" if dj_ok else (dj.get("erro", "não consultado") if dj else "não consultado"),
    }
    if au:
        if len({x["cpf"] for x in au.get("cpfs") or []}) > 1:
            revisar.append("mais de um CPF aparece junto ao nome do autor nos autos (conferir qual é o do autor)")
        if au.get("cpfs"):
            dados["cpf"] = "; ".join(f"{(x.get('nome') or (autores[0] if len(autores) == 1 else 'autor'))}: {x['cpf']} (autos, pág. {x.get('pagina', '')})"
                                     for x in au["cpfs"][:3])
        if au.get("advogados"):
            dados["advogado"] = "; ".join((f"{x['nome']} " if x.get("nome") else "") + f"(OAB {x['oab']})" for x in au["advogados"][:3]) + \
                " — " + au["advogados"][0].get("tipo", "autos")
        elif au.get("advogados_capa_sem_oab"):
            dados["advogado"] = "; ".join(au["advogados_capa_sem_oab"][:3]) + " (nome pela capa do processo; OAB não localizada nas peças)"
        dados["arquivo_autos"] = au.get("arquivo", "")
        dados["datajud"] = f"autos lidos ({au.get('sistema', '')}, {au.get('paginas', '?')} págs.)" + ("; DataJud consultado" if dj_ok else "")
    elif modo_autos:
        dados["datajud"] = "autos não lidos: " + ((autos or {}).get("erro") or "não baixados")
    if not dados["cpf"]:
        dados["cpf"] = "não encontrado" + (" nos autos lidos" if au else " nas publicações do DJEN (requer leitura dos autos)")
    if not dados["advogado"]:
        dados["advogado"] = ("lado não confirmado; intimados: " + dados["advogado_duvida"]) if dados["advogado_duvida"] else "não identificado nas publicações"
    if revisar and forte:
        dados["transito_forte"] = True
        dados["alertas"] = "; ".join(revisar)
        return {"status": "aprovado", "motivo": "", "dados": dados}
    if revisar:
        return {"status": "revisar", "motivo": "; ".join(revisar), "dados": dados}
    return {"status": "aprovado", "motivo": "", "dados": dados}


def autos_do_processo(banco: BancoLev, numero: str) -> dict:
    """Leitura dos autos do processo (e, se for cumprimento, combinada com a do processo principal)."""
    from . import autos_leitura as AL
    own = banco.leitura(numero)
    if not own:
        return {"ok": False, "erro": "autos ainda não baixados"}
    if not own.get("ok"):
        return own
    own["arquivo"] = own.get("arquivo", "")
    if own.get("cumprimento") and own.get("principal"):
        pr = banco.leitura(own["principal"])
        if pr and pr.get("ok"):
            return {**AL.combinar(own, pr), "arquivo": own.get("arquivo", "")}
        own["aviso_principal"] = "autos do processo principal não lidos"
    return own


def _triagem(banco: BancoLev, cfg: dict, eid: int, alvos: list[Alvo], prog=None, params: dict | None = None, numeros: set | None = None) -> dict[tuple, dict]:
    por_id = {a.id: a for a in alvos}
    perfis = carregar_perfis(cfg.get("banco_advogados", "dados/advogados.db"))
    cand = [dict(r) for r in banco.con.execute("SELECT alvo_id, numero FROM lev_cand WHERE exec_id=? AND completo=1", (eid,))
            if no_escopo(r["numero"], params or {}) and (numeros is None or r["numero"] in numeros)]
    saida = {}
    cand = [c for c in cand if c["alvo_id"] in por_id]
    for i, c in enumerate(cand, 1):
        saida[(c["alvo_id"], c["numero"])] = avaliar(por_id[c["alvo_id"]], c["numero"], banco.pubs(c["numero"]), None, None, None, perfis)
        if prog and i % 500 == 0:
            prog(f"Triagem: {i}/{len(cand)} processos")
    return saida


def ler_autos(banco: BancoLev, cfg: dict, eid: int, alvos: list[Alvo], params: dict, prog, parar=None, numeros: set | None = None) -> list[str]:
    """Baixa (e-SAJ/eproc, pela Central de Autos) e lê os autos dos processos que passaram na triagem do DJEN."""
    from . import autos_central as AC
    from . import autos_leitura as AL
    fila = []
    prog("Autos: triagem dos candidatos pelo DJEN (alguns minutos)…")
    for (alvo_id, numero), t in _triagem(banco, cfg, eid, alvos, prog, params, numeros).items():
        if (t["status"] != "descartado" or (params.get("autos_sem_transito") and t["motivo"].startswith("sem trânsito"))) and numero not in fila:
            fila.append(numero)
    finais = ("ok", "sigiloso", "sem coletor", "sem pasta digital", "cancelado no tribunal")
    pend = [n for n in fila if not (banco.autos(n) and (banco.autos(n)["status"] in finais + ("baixado",) or banco.autos(n)["status"].startswith("não encontrado")))]
    prog(f"Autos: {len(fila)} processos precisam ser lidos; {len(pend)} ainda não foram baixados.")
    try:
        bx = AC.Baixador(cfg, Path(cfg.get("pasta_autos_levantamento") or AC.PASTA_PADRAO), parar, prog)
    except AC.AutosIndisponivel as e:
        prog(f"ERRO nos autos: {e}")
        raise
    Bloqueio, PrecisaLogin = bx.limites.Bloqueio, bx.limites.PrecisaLogin
    SUPORTADOS = ("esaj", "eproc")

    def chave(n: str) -> tuple[str, str]:
        try:
            c = bx.C.parse(n)
            return c.tribunal, c.sistema
        except Exception:  # noqa: BLE001
            return "?", "desconhecido"

    only = {t.upper() for t in (params.get("autos_tribunais") or [])}
    sem_coletor = [n for n in pend if chave(n)[1] not in SUPORTADOS]
    for n in sem_coletor:   # registra de uma vez (sem abrir navegador): vão para Revisar com o motivo
        t_, s_ = chave(n)
        banco.salvar_autos(n, "sem coletor", s_, f"{t_} usa o sistema '{s_}', que não é baixado automaticamente pelo levantamento")
    pend = [n for n in pend if chave(n)[1] in SUPORTADOS and (not only or chave(n)[0] in only)]
    pend.sort(key=lambda n: (chave(n)[1] != "esaj", chave(n)[0], n))   # um tribunal por vez: você faz cada login uma vez
    por_trib = Counter(chave(n) for n in pend)
    prog(f"Autos: {len(sem_coletor)} processos de tribunais sem coletor (PJe, projudi…) ficam em Revisar; "
         f"{len(pend)} serão baixados: " + ", ".join(f"{t} ({s}) {q}" for (t, s), q in por_trib.most_common()))
    if pend:
        prog(f"Autos: estimativa de ~{len(pend) * 45 / 3600:.1f} h (a Central espera ~40 s entre downloads no mesmo tribunal).")
    prog("Autos: abra o Chrome da Central de Autos (abrir_chrome.bat) e entre no e-SAJ/eproc. Se um tribunal pedir login, "
         "pulo os processos dele nesta rodada e sigo com os demais; depois use 'Continuar'.")
    andamento = {"i": 0, "n": len(pend)}
    parados: dict[tuple, str] = {}    # tribunal/sistema com login pendente ou bloqueio nesta rodada
    falhas: dict[tuple, int] = {}     # falhas seguidas por tribunal/sistema (disjuntor)
    tentados_pr: set[str] = set()     # principais já tentados nesta chamada (evita laço)

    def _falhou(k: tuple, numero: str, motivo: str) -> None:
        falhas[k] = falhas.get(k, 0) + 1
        if falhas[k] >= 5 and k not in parados:
            parados[k] = "falhas seguidas"
            prog(f"Autos: {k[0]} ({k[1]}) falhou {falhas[k]} vezes seguidas ({motivo[:90]}). Pulo este tribunal nesta rodada "
                 f"para não gastar horas em erro; confira o Chrome/login do e-SAJ e use 'Continuar'.")

    def baixar_um(numero: str, principal: bool = False) -> bool:
        """Só baixa (não lê). False = parar a etapa (pedido de parada)."""
        if parar is not None and parar.is_set():
            return False
        k = chave(numero)
        if k in parados:
            return True
        row = banco.autos(numero)
        if row and (row["status"] in finais or row["status"] == "baixado" or row["status"].startswith("não encontrado")):
            return True
        andamento["i"] += 1
        prog(f"Baixando {andamento['i']}/{andamento['n']}: {formatar_cnj(numero)} ({k[0]}{' · processo principal' if principal else ''})…")
        try:
            meta = bx.baixar(numero)
        except InterruptedError:
            return False
        except Bloqueio as e:
            parados[k] = "bloqueio"
            prog(f"Autos: {k[0]} limitou o acesso ({str(e)[:100]}). Pulo este tribunal nesta rodada.")
            return True
        except PrecisaLogin as e:
            parados[k] = "login"
            prog(f"Autos: {k[0]} ({k[1]}) pediu login ({str(e)[:100]}). Pulo este tribunal nesta rodada; entre nele e use 'Continuar'.")
            return True
        except Exception as e:  # noqa: BLE001
            prog(f"{numero}: falha ao baixar ({str(e)[:140]}); fica para a próxima rodada")
            banco.salvar_autos(numero, "erro", erro=str(e))
            _falhou(k, numero, str(e))
            return True
        status = meta.get("status", "erro")
        if status == "erro":
            _falhou(k, numero, meta.get("erro", ""))
        else:
            falhas[k] = 0
        if status != "ok":
            banco.salvar_autos(numero, status, meta.get("sistema", ""), meta.get("erro", ""))
            prog(f"{formatar_cnj(numero)}: {status}")
            return True
        banco.salvar_autos(numero, "baixado", meta.get("sistema", ""), "", meta.get("arquivo", ""))
        prog(f"{formatar_cnj(numero)}: baixado ({meta.get('paginas') or '?'} pág.)")
        return True

    def ler_baixados() -> list[str]:
        """Lê todos os autos já baixados e ainda não lidos. Devolve os processos principais que faltam baixar."""
        faltam: list[str] = []
        lista = [r["numero"] for r in banco.con.execute("SELECT numero FROM lev_autos WHERE status='baixado'")]
        prog(f"Leitura: {len(lista)} autos baixados para ler.")
        for j, numero in enumerate(lista, 1):
            if parar is not None and parar.is_set():
                break
            prog(f"Lendo {j}/{len(lista)}: {formatar_cnj(numero)}…")
            try:
                meta = bx.baixar(numero)   # já está em cache: devolve na hora
                lei = AL.ler(meta, str(bx.raiz))
            except Exception as e:  # noqa: BLE001
                prog(f"{formatar_cnj(numero)}: falha na leitura ({str(e)[:120]}); tentarei de novo na próxima rodada")
                continue
            banco.salvar_autos(numero, "ok" if lei.get("ok") else "ilegível", meta.get("sistema", ""), lei.get("erro", ""),
                               meta.get("arquivo", ""), lei)
            tr = lei.get("transito") or {}
            cu = lei.get("cumprimento")
            prog(f"{formatar_cnj(numero)}: lido — trânsito: {tr.get('data') or 'não certificado'}"
                 f"{' · cumprimento ' + ('provisório' if cu.get('provisorio') else 'definitivo') if cu else ''}")
            pr = lei.get("principal")
            if lei.get("ok") and cu and pr and _sem_leitura(banco, pr) and pr not in tentados_pr and chave(pr)[1] in SUPORTADOS \
                    and (not only or chave(pr)[0] in only):
                faltam.append(pr)
        return faltam

    prog("Autos: FASE 1 — baixar todos os processos (a leitura vem depois, de uma vez).")
    lote = list(pend)
    rodada = 1
    while True:
        for n in lote:
            if not baixar_um(n, principal=rodada > 1):
                return [x for x in fila if _sem_leitura(banco, x)]
        if parar is not None and parar.is_set():
            break
        prog(f"Autos: FASE 2 — ler os autos baixados." if rodada == 1 else "Autos: lendo os principais baixados.")
        lote = [x for x in dict.fromkeys(ler_baixados()) if _sem_leitura(banco, x) and x not in tentados_pr]
        tentados_pr.update(lote)
        if not lote:
            break
        rodada += 1
        andamento["n"], andamento["i"] = len(lote), 0
        prog(f"Autos: {len(lote)} processos principais (de cumprimentos) ainda precisam ser baixados.")
    banco.parados = dict(parados)
    if parados:
        prog("Autos: pendentes por tribunal — " + ", ".join(f"{t} ({m})" for (t, _), m in parados.items()) +
             ". Entre nesses tribunais no Chrome da Central e use 'Continuar'.")
    prog("Autos: etapa concluída.")
    return [x for x in fila if _sem_leitura(banco, x)]


def _sem_leitura(banco: BancoLev, numero: str) -> bool:
    r = banco.autos(numero)
    return (not r) or r["status"] in ("baixado", "erro")


def classificar(banco: BancoLev, cfg: dict, eid: int, alvos: list[Alvo], params: dict, prog, parar=None, numeros: set | None = None) -> None:
    por_id = {a.id: a for a in alvos}
    # reavalia o que ficou para revisar só porque os autos ainda não tinham sido lidos
    if numeros is None:
        banco.con.execute("DELETE FROM lev_proc WHERE exec_id=? AND status='revisar' AND " + _RETENTAR_SQL.replace("p.motivo", "motivo"), (eid,))
    else:
        banco.con.executemany("DELETE FROM lev_proc WHERE exec_id=? AND numero=? AND status='revisar' AND " + _RETENTAR_SQL.replace("p.motivo", "motivo"),
                              [(eid, n) for n in numeros])
    banco.con.commit()
    cand = [dict(r) for r in banco.con.execute(
        "SELECT c.alvo_id, c.numero FROM lev_cand c LEFT JOIN lev_proc p ON p.exec_id=c.exec_id AND p.alvo_id=c.alvo_id AND p.numero=c.numero "
        "WHERE c.exec_id=? AND c.completo=1 AND p.numero IS NULL", (eid,))]
    cand = [c for c in cand if c["alvo_id"] in por_id and no_escopo(c["numero"], params) and (numeros is None or c["numero"] in numeros)]
    prog(f"Classificando {len(cand)} processos…")
    chave = cfg.get("chave_datajud", "") if params.get("usar_datajud") else ""
    cache = DJ.CacheDataJud(Path(banco.caminho).with_name("datajud_cache.db")) if chave else None
    perfis = carregar_perfis(cfg.get("banco_advogados", "dados/advogados.db"))
    ind = C.Indices(banco.con)
    try:
        falhas = ind.atualizar(progresso=prog)
        if falhas:
            prog("Índices do Banco Central indisponíveis agora; os valores ficam sem atualização monetária: " + "; ".join(falhas)[:160])
    except Exception as e:  # noqa: BLE001
        prog(f"Índices do Banco Central indisponíveis ({str(e)[:80]})")
        ind = None
    vc = None

    # 3a. triagem barata (só DJEN) para não gastar DataJud com o que já está descartado
    triagem: dict[tuple, dict] = {}
    for c in cand:
        a = por_id[c["alvo_id"]]
        pubs = banco.pubs(c["numero"])
        t = avaliar(a, c["numero"], pubs, None, None, None, perfis)
        triagem[(c["alvo_id"], c["numero"])] = t

    def grava(alvo_id, numero, res):
        banco.con.execute("INSERT OR REPLACE INTO lev_proc VALUES (?,?,?,?,?,?)",
                          (eid, alvo_id, numero, res["status"], res.get("motivo", ""), json.dumps(res.get("dados", {}), ensure_ascii=False, default=str)))
        banco.con.commit()

    def _precisa_datajud(t: dict) -> bool:
        return t["status"] != "descartado" or t["motivo"].startswith("sem trânsito")

    precisa_dj = [(k, t) for k, t in triagem.items() if _precisa_datajud(t)]
    for k, t in triagem.items():
        if not _precisa_datajud(t):
            grava(*k, t)
    prog(f"{len(precisa_dj)} processos passam para a leitura dos autos/DataJud (os demais já foram descartados pelo DJEN)")

    def consulta(item):
        (_, numero), _t = item
        if parar is not None and parar.is_set():
            return None
        return DJ.consultar(numero, chave, cache) if chave else None

    feitos = 0
    # só a consulta ao DataJud usa threads; a avaliação roda na thread principal (a conexão SQLite dos índices é dela)
    with ThreadPoolExecutor(max_workers=max(1, int(params.get("datajud_threads", 4)))) as ex:
        for item, dj in zip(precisa_dj, ex.map(consulta, precisa_dj)):
            if parar is not None and parar.is_set():
                break
            (alvo_id, numero), _t = item
            au = autos_do_processo(banco, numero) if params.get("usar_autos") else None
            grava(alvo_id, numero, avaliar(por_id[alvo_id], numero, banco.pubs(numero), dj, ind, vc, perfis, au))
            feitos += 1
            if feitos % 25 == 0:
                prog(f"Classificados {feitos}/{len(precisa_dj)}")
    n = Counter(r["status"] for r in banco.con.execute("SELECT status FROM lev_proc WHERE exec_id=?", (eid,)))
    prog(f"Concluído: {n.get('aprovado', 0)} aprovados, {n.get('revisar', 0)} para revisar, {n.get('descartado', 0)} descartados")


_RETENTAR_SQL = ("(p.motivo LIKE '%autos não lidos%' OR p.motivo LIKE '%não puderam ser lidos%' "
                 "OR p.motivo LIKE '%o trânsito está no processo pr%')")


def _pendentes_antigos(banco: BancoLev, eid: int, params: dict) -> list[str]:
    """Processos de ciclos anteriores que ficaram sem autos lidos (login, bloqueio, erro) e voltam para o próximo ciclo."""
    out = []
    # (a) revisar por falta de leitura dos autos (download falhou, login, principal não baixado)
    for r in banco.con.execute("SELECT c.numero FROM lev_ciclo c JOIN lev_proc p ON p.exec_id=c.exec_id AND p.numero=c.numero "
                               "WHERE c.exec_id=? AND p.status='revisar' AND " + _RETENTAR_SQL, (eid,)):
        if r["numero"] not in out:
            out.append(r["numero"])
    # (b) ciclo interrompido: entrou em lev_ciclo mas nunca foi classificado
    for r in banco.con.execute("SELECT c.numero FROM lev_ciclo c WHERE c.exec_id=? AND NOT EXISTS "
                               "(SELECT 1 FROM lev_proc p WHERE p.exec_id=c.exec_id AND p.numero=c.numero)", (eid,)):
        if r["numero"] not in out and no_escopo(r["numero"], params):
            out.append(r["numero"])
    return out


def _reler_valores(banco: BancoLev, cfg: dict, eid: int, alvos: list[Alvo], params: dict, prog, parar=None) -> None:
    """Autos lidos antes da regra de valor: relê (do PDF em disco, sem baixar) para extrair os valores e reclassifica os aprovados sem valor."""
    from . import autos_central as AC
    from . import autos_leitura as AL
    nums = [r["numero"] for r in banco.con.execute(
        "SELECT DISTINCT p.numero FROM lev_proc p JOIN lev_autos a ON a.numero=replace(replace(p.numero,'-',''),'.','') "
        "WHERE p.exec_id=? AND p.status='aprovado' AND a.status='ok' AND a.leitura NOT LIKE '%\"valores_autos\"%'", (eid,))]
    if not nums:
        return
    prog(f"Valores dos autos: relendo {len(nums)} processos já baixados para achar o último valor (sem baixar de novo)…")
    try:
        bx = AC.Baixador(cfg, Path(cfg.get("pasta_autos_levantamento") or AC.PASTA_PADRAO), parar, prog)
    except AC.AutosIndisponivel as e:
        prog(f"Valores dos autos: não consegui abrir a Central ({e}); fica para a próxima vez.")
        return
    refeitos = set()
    for i, n in enumerate(nums, 1):
        if parar is not None and parar.is_set():
            return
        d = so_digitos(n)
        try:
            meta = bx.em_cache(d)
            if not meta:
                continue
            meta = {**meta, "arquivo": str(bx.caminhos(d)[0])}
            lei = AL.ler(meta, str(bx.raiz))
            if lei.get("ok"):
                banco.salvar_autos(d, "ok", meta.get("sistema", ""), "", meta.get("arquivo", ""), lei)
                refeitos.add(n)
        except Exception as e:  # noqa: BLE001
            prog(f"{formatar_cnj(n)}: não consegui reler ({str(e)[:100]})")
        if i % 25 == 0:
            prog(f"Valores dos autos: {i}/{len(nums)} relidos…")
    if refeitos:
        banco.con.executemany("DELETE FROM lev_proc WHERE exec_id=? AND numero=?", [(eid, n) for n in refeitos])
        banco.con.commit()
        classificar(banco, cfg, eid, alvos, params, prog, parar, refeitos)


def executar_ciclos(banco: BancoLev, cfg: dict, cli: ClienteDJEN, eid: int, alvos: list[Alvo], params: dict, prog, parar=None) -> None:
    """Processa os candidatos em ciclos de N: publicações → triagem → baixa dos de chance elevada → leitura → classificação → planilha."""
    from . import levantamento_export as LE
    tam = int(params["lote_ciclo"])
    pasta = Path(cfg.get("pasta_exportacoes") or Path(banco.caminho).parent.parent / "exportacoes")
    pasta.mkdir(parents=True, exist_ok=True)
    cands = [r["numero"] for r in banco.con.execute(
        "SELECT numero, MAX(completo) c FROM lev_cand WHERE exec_id=? GROUP BY numero ORDER BY c DESC, MIN(rowid)", (eid,))
        if no_escopo(r["numero"], params)]
    prog(f"Ciclos: {len(cands)} processos candidatos no total, em ciclos de {tam}.")
    if not banco.con.execute("SELECT 1 FROM lev_flag WHERE chave='regra_transito_v2'").fetchone():
        # nova regra (trânsito confirmado nos autos = Certeza): reavalia o que já tinha autos lidos e não estava aprovado
        rs = [r["numero"] for r in banco.con.execute(
            "SELECT DISTINCT p.numero FROM lev_proc p JOIN lev_autos a ON a.numero=replace(replace(p.numero,'-',''),'.','') "
            "WHERE p.exec_id=? AND p.status IN ('descartado','revisar') AND a.status='ok' "
            "AND p.motivo NOT LIKE 'a empresa é autora%' AND p.motivo NOT LIKE 'decisão:%'", (eid,))]
        if rs:
            prog(f"Nova regra de Certeza: reavaliando {len(rs)} processos que já tinham autos lidos…")
            banco.con.executemany("DELETE FROM lev_proc WHERE exec_id=? AND numero=? AND status IN ('descartado','revisar')", [(eid, n) for n in rs])
            banco.con.commit()
            classificar(banco, cfg, eid, alvos, params, prog, parar, set(rs))
        banco.con.execute("INSERT OR IGNORE INTO lev_flag VALUES ('regra_transito_v2')")
        banco.con.commit()
    if not banco.con.execute("SELECT 1 FROM lev_flag WHERE chave='regra_valor_v1'").fetchone():
        _reler_valores(banco, cfg, eid, alvos, params, prog, parar)
        if parar is not None and parar.is_set():
            return
        banco.con.execute("INSERT OR IGNORE INTO lev_flag VALUES ('regra_valor_v1')")
        banco.con.commit()
    final_feito = False
    while True:
        if parar is not None and parar.is_set():
            return
        feitos = {r["numero"] for r in banco.con.execute("SELECT numero FROM lev_ciclo WHERE exec_id=?", (eid,))}
        novos = [n for n in cands if n not in feitos][:tam]
        antigos = _pendentes_antigos(banco, eid, params)
        if not novos and not antigos:
            break
        if not novos:
            if not antigos or final_feito:
                break
            final_feito = True     # uma última rodada só com os pendentes; se ainda sobrarem, ficam para "Continuar" (evita laço infinito)
            prog("Ciclos: última rodada, só com os processos que ficaram pendentes.")
        ciclo = (banco.con.execute("SELECT COALESCE(MAX(ciclo),0) FROM lev_ciclo WHERE exec_id=?", (eid,)).fetchone()[0]) + 1
        total_ciclos = -(-len(cands) // tam)
        lote = list(dict.fromkeys(antigos + novos))
        numeros = set(lote)
        banco.con.executemany("INSERT OR IGNORE INTO lev_ciclo VALUES (?,?,?)", [(eid, n, ciclo) for n in novos])
        banco.con.commit()
        prog(f"═══ CICLO {ciclo}/{total_ciclos}: {len(novos)} novos + {len(antigos)} pendentes de ciclos anteriores ═══")
        banco.atualizar(eid, etapa=f"ciclo {ciclo}/{total_ciclos}: publicações")
        completar(banco, cli, eid, prog, parar, params, numeros)
        if parar is not None and parar.is_set():
            return
        pend = []
        if params.get("usar_autos"):
            banco.atualizar(eid, etapa=f"ciclo {ciclo}/{total_ciclos}: autos")
            banco.parados = {}
            pend = ler_autos(banco, cfg, eid, alvos, params, prog, parar, numeros)
            if parar is not None and parar.is_set():
                return
        banco.atualizar(eid, etapa=f"ciclo {ciclo}/{total_ciclos}: classificação")
        classificar(banco, cfg, eid, alvos, params, prog, parar, numeros)
        if parar is not None and parar.is_set():
            return
        # planilhas: do ciclo (só os processos deste ciclo) e acumulada (tudo até agora)
        try:
            ncic = {re.sub(r"\D", "", r["numero"]) for r in banco.con.execute("SELECT numero FROM lev_ciclo WHERE exec_id=? AND ciclo=?", (eid, ciclo))}
            arq = pasta / f"Levantamento ciclo {ciclo:03d} - {date.today():%Y-%m-%d}.xlsx"
            arq.write_bytes(LE.gerar_excel(banco, eid, alvos, None, False, ncic))
            acum = pasta / f"Levantamento acumulado - execução {eid}.xlsx"
            acum.write_bytes(LE.gerar_excel(banco, eid, alvos, None, False))
            prog(f"Planilhas geradas em {pasta}: «{arq.name}» e «{acum.name}».")
        except Exception as e:  # noqa: BLE001
            prog(f"Não consegui gerar a planilha do ciclo ({str(e)[:120]}); os dados estão no banco e dá para exportar depois.")
        n = Counter(r["status"] for r in banco.con.execute("SELECT p.status FROM lev_proc p JOIN lev_ciclo c ON c.exec_id=p.exec_id AND c.numero=p.numero "
                                                           "WHERE p.exec_id=? AND c.ciclo=?", (eid, ciclo)))
        prog(f"Ciclo {ciclo} concluído: {n.get('aprovado', 0)} no resultado, {n.get('revisar', 0)} para revisar, {n.get('descartado', 0)} descartados.")
        if getattr(banco, "parados", None):
            prog("Pausa: há tribunal com login pendente ou acesso limitado (" + ", ".join(f"{t}" for (t, _) in banco.parados) +
                 "). Entre no Chrome da Central e clique em 'Continuar este levantamento' para seguir com o próximo ciclo.")
            banco.atualizar(eid, etapa=f"ciclo {ciclo}: aguardando login", status="autos pendentes")
            return
    banco.atualizar(eid, etapa="concluído", status="concluído")
    prog("Todos os ciclos concluídos.")


def executar(banco: BancoLev, cfg: dict, eid: int, alvos: list[Alvo], progresso=None, parar: threading.Event | None = None) -> None:
    ex = banco.execucao(eid)
    params = {**PARAMS_PADRAO, **json.loads(ex["params"] or "{}")}
    ini, fim = date.fromisoformat(ex["inicio"]), date.fromisoformat(ex["fim"])
    cli = ClienteDJEN(cfg["djen_url"], int(cfg["itens_por_pagina"]), float(cfg["pausa_segundos"]))

    def prog(msg):
        banco.log(eid, msg)
        if progresso:
            progresso(msg)
    try:
        banco.atualizar(eid, etapa="descoberta")
        descobrir(banco, cli, eid, alvos, ini, fim, params, prog, parar)
        if parar is not None and parar.is_set():
            return
        if int(params.get("lote_ciclo") or 0) > 0:
            executar_ciclos(banco, cfg, cli, eid, alvos, params, prog, parar)
            return
        banco.atualizar(eid, etapa="publicações")
        completar(banco, cli, eid, prog, parar, params)
        if parar is not None and parar.is_set():
            return
        pendentes = []
        if params.get("usar_autos"):
            banco.atualizar(eid, etapa="autos")
            pendentes = ler_autos(banco, cfg, eid, alvos, params, prog, parar)
            if parar is not None and parar.is_set():
                return
            if pendentes:
                prog(f"Autos: {len(pendentes)} processos ainda sem autos (pausa/bloqueio). Classificando o que já foi lido; "
                     "continue o levantamento depois para completar.")
        banco.atualizar(eid, etapa="classificação")
        classificar(banco, cfg, eid, alvos, params, prog, parar)
        banco.atualizar(eid, etapa="concluído", status="autos pendentes" if pendentes else "concluído")
    except Exception as e:  # noqa: BLE001
        log.exception("levantamento")
        prog(f"ERRO: {e}")
        banco.atualizar(eid, status="erro")
        raise
