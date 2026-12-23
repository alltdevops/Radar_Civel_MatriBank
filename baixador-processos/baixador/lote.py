"""Lotes: planilha de processos → download integral → leitura → resultados (SQLite). Retomável: pode parar e continuar."""
from __future__ import annotations

import io
import json
import re
import sqlite3
import threading
import time
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path

from . import central, extrator

ORDEM_SISTEMA = {"esaj": 0, "eproc": 1, "pje": 2}
FALHAS_TENTAR_DE_NOVO = ("pendente", "aguardando login", "erro", "captcha sem resposta", "limitado pelo tribunal")


def chrome_ok() -> bool:
    try:
        urllib.request.urlopen("http://localhost:9222/json/version", timeout=2).read()
        return True
    except Exception:  # noqa: BLE001
        return False


def _chrome_caiu(msg: str) -> bool:
    m = (msg or "").lower()
    return any(t in m for t in ("não está aberto", "nao esta aberto", "response has been disposed", "target closed", "has been closed",
                                "connection closed", "econnrefused", "connect_over_cdp", "disconnected"))


# ------------------------------------------------------------------ banco
def conectar(cfg: dict) -> sqlite3.Connection:
    p = Path(cfg["banco"])
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=60, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript("""
    CREATE TABLE IF NOT EXISTS lote (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT, criado TEXT, colunas TEXT);
    CREATE TABLE IF NOT EXISTS item (lote_id INTEGER, ordem INTEGER, numero TEXT, origem TEXT DEFAULT 'planilha', tribunal TEXT, sistema TEXT,
        status TEXT DEFAULT 'pendente', erro TEXT DEFAULT '', extra TEXT DEFAULT '{}', resultado TEXT, final TEXT, atualizado TEXT,
        PRIMARY KEY (lote_id, numero));
    """)
    return con


def ler_planilha(dados: bytes, nome: str) -> tuple[list[dict], list[str]]:
    """Lê xlsx/xls/csv e devolve [{numero, extra:{coluna: valor}}] (todos os CNJ achados, sem repetir) e os nomes das colunas extras."""
    import pandas as pd
    if nome.lower().endswith((".csv", ".txt")):
        abas = {"csv": pd.read_csv(io.BytesIO(dados), dtype=str, sep=None, engine="python", encoding_errors="ignore").fillna("")}
    else:
        abas = {k: v.fillna("").astype(str) for k, v in pd.read_excel(io.BytesIO(dados), sheet_name=None, dtype=str).items()}
    out, vistos, colunas = [], set(), []
    for aba, df in abas.items():
        for _, linha in df.iterrows():
            achados = []
            for col in df.columns:
                for m in extrator.RX_CNJ.finditer(str(linha[col])):
                    achados.append((str(col), extrator.formatar_cnj(m.group(0))))
            if not achados:
                continue
            extra = {str(c): str(linha[c]).strip() for c in df.columns if str(linha[c]).strip() and (str(c), extrator.formatar_cnj(str(linha[c]))) not in achados
                     and not extrator.RX_CNJ.search(str(linha[c]))}
            for _, num in achados:
                if num and num not in vistos:
                    vistos.add(num)
                    out.append({"numero": num, "extra": extra})
                    for c in extra:
                        if c not in colunas:
                            colunas.append(c)
    return out, colunas[:12]


def criar_lote(con, nome: str, processos: list[dict], colunas: list[str]) -> int:
    cur = con.execute("INSERT INTO lote (nome, criado, colunas) VALUES (?,?,?)", (nome, datetime.now().isoformat(timespec="seconds"), json.dumps(colunas)))
    lid = cur.lastrowid
    for i, p in enumerate(processos, 1):
        con.execute("INSERT OR IGNORE INTO item (lote_id, ordem, numero, tribunal, extra, atualizado) VALUES (?,?,?,?,?,?)",
                    (lid, i, p["numero"], extrator.tribunal_do_cnj(p["numero"]), json.dumps(p["extra"], ensure_ascii=False), datetime.now().isoformat()))
    con.commit()
    return lid


def lotes(con) -> list[sqlite3.Row]:
    return con.execute("SELECT l.*, (SELECT COUNT(*) FROM item i WHERE i.lote_id=l.id) AS total FROM lote l ORDER BY id DESC").fetchall()


def contagem(con, lid: int) -> dict:
    return {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM item WHERE lote_id=? GROUP BY status", (lid,))}


def itens(con, lid: int) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM item WHERE lote_id=? ORDER BY ordem, rowid", (lid,)).fetchall()


def _set(con, lid, numero, **campos):
    campos["atualizado"] = datetime.now().isoformat(timespec="seconds")
    cols = ", ".join(f"{k}=?" for k in campos)
    con.execute(f"UPDATE item SET {cols} WHERE lote_id=? AND numero=?", (*campos.values(), lid, numero))
    con.commit()


# ------------------------------------------------------------------ execução
class Execucao:
    def __init__(self):
        self.thread: threading.Thread | None = None
        self.parar = threading.Event()
        self.log: deque = deque(maxlen=500)
        self.fase = ""
        self.lote_id = 0
        self.atual = ""
        self.inicio = 0.0
        self.erro = ""
        self.reabrir = None      # função que abre o Chrome de login (definida pela tela)

    def _esperar_chrome(self, minutos: int = 15) -> bool:
        """O Chrome da plataforma caiu: tenta reabrir e espera ele voltar (você refaz o login). False = desistiu ou pediram para parar."""
        if chrome_ok():
            return True
        self.escrever("O Chrome da plataforma fechou ou caiu. Tentando reabrir — entre de novo nos tribunais (e-SAJ, eproc, PJe) quando ele abrir.")
        try:
            if self.reabrir:
                self.reabrir()
        except Exception:  # noqa: BLE001
            pass
        fim = time.time() + minutos * 60
        ult = 0.0
        while time.time() < fim:
            if self.parar.is_set():
                return False
            if chrome_ok():
                self.escrever("Chrome conectado de novo. Seguindo de onde parou (se o login caiu, refaça-o: a plataforma aguarda).")
                time.sleep(20)     # tempo para o login, se tiver caído
                return True
            if time.time() - ult > 60:
                ult = time.time()
                self.escrever("Aguardando o Chrome (rode abrir_chrome.bat ou clique em 'Abrir Chrome para login')…")
            time.sleep(3)
        self.escrever(f"O Chrome não voltou em {minutos} min. Parei sem marcar os processos como 'aguardando login'; reabra o Chrome e clique em Continuar.")
        return False

    def ativa(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def escrever(self, msg: str):
        self.log.append(f"{datetime.now():%H:%M:%S}  {msg}")

    def iniciar(self, cfg: dict, lid: int):
        if self.ativa():
            return
        self.parar = threading.Event()
        self.lote_id, self.erro, self.inicio = lid, "", time.time()
        self.thread = threading.Thread(target=self._rodar, args=(cfg, lid), daemon=True)
        self.thread.start()

    def parar_agora(self):
        self.parar.set()
        self.escrever("Parando… (termina o processo em andamento)")

    # -------------------------------------------------------------- fases
    def _rodar(self, cfg: dict, lid: int):
        con = conectar(cfg)
        try:
            self._executar(cfg, con, lid)
        except Exception as e:  # noqa: BLE001
            self.erro = f"{type(e).__name__}: {e}"
            self.escrever(f"ERRO: {self.erro}")
        finally:
            self.fase = ""
            self.atual = ""
            self.escrever("Parado." if self.parar.is_set() else "Concluído.")
            con.close()

    def _executar(self, cfg, con, lid):
        try:
            b = central.Baixador(cfg, self.parar, self.escrever)
        except central.AutosIndisponivel as e:
            self.erro = str(e)
            self.escrever(f"ERRO: {e}")
            return
        L = b.limites
        parados: set[str] = set()
        for rodada in (1, 2):    # rodada 2 = processos principais dos cumprimentos
            todos = itens(con, lid)
            fila = [r for r in todos if r["status"] in FALHAS_TENTAR_DE_NOVO]
            so = set(cfg.get("sistemas") or [])
            if so:   # filtro escolhido na tela (e-SAJ, eproc, PJe)
                fila = [r for r in fila if b.sistema(r["numero"]) in so]
            for r in fila:
                s = b.sistema(r["numero"])
                if r["sistema"] != s:
                    _set(con, lid, r["numero"], sistema=s)
            fila.sort(key=lambda r: (ORDEM_SISTEMA.get(b.sistema(r["numero"]), 9), r["ordem"]))
            n = len(fila)
            self.fase = "Baixando os autos" if rodada == 1 else "Baixando os processos principais"
            if n:
                self.escrever(f"{self.fase}: {n} processo(s). Ordem: e-SAJ, eproc, PJe.")
            for i, r in enumerate(fila, 1):
                if self.parar.is_set():
                    return
                num, trib, sis = r["numero"], b.tribunal(r["numero"]), b.sistema(r["numero"])
                self.atual = f"{i}/{n} · {num} ({trib})"
                if (trib, sis) in parados:
                    _set(con, lid, num, status="aguardando login", erro=f"{trib}/{sis}: login ou limite do tribunal; abra o login e clique em Continuar")
                    continue
                if sis in ("esaj", "eproc", "pje") and not chrome_ok():
                    if not self._esperar_chrome():
                        return
                self.escrever(f"Baixando {i}/{n}: {num} ({trib}/{sis})…")
                try:
                    try:
                        res = b.baixar(num)
                    except Exception as e0:  # noqa: BLE001
                        if _chrome_caiu(str(e0)) and not isinstance(e0, InterruptedError):   # Chrome caiu no meio: espera e tenta este de novo
                            if not self._esperar_chrome():
                                return
                            res = b.baixar(num)
                        else:
                            raise
                except L.PrecisaLogin as e:
                    if _chrome_caiu(str(e)):    # não é login do tribunal: o Chrome está fechado
                        if not self._esperar_chrome():
                            return
                        _set(con, lid, num, status="pendente", erro="")
                        continue
                    parados.add((trib, sis))
                    _set(con, lid, num, status="aguardando login", erro=str(e)[:300])
                    self.escrever(f"{trib}: precisa de login — {str(e)[:160]}. Pulando o resto desse tribunal nesta rodada.")
                    continue
                except L.Bloqueio as e:
                    parados.add((trib, sis))
                    _set(con, lid, num, status="limitado pelo tribunal", erro=str(e)[:300])
                    self.escrever(f"{trib}: o tribunal limitou o acesso — {str(e)[:160]}. Pulando o resto dele nesta rodada.")
                    continue
                except TimeoutError as e:
                    _set(con, lid, num, status="captcha sem resposta", erro=str(e)[:300])
                    self.escrever(str(e))
                    continue
                except InterruptedError:
                    return
                except Exception as e:  # noqa: BLE001
                    _set(con, lid, num, status="erro", erro=f"{type(e).__name__}: {str(e)[:300]}")
                    self.escrever(f"erro em {num}: {type(e).__name__}: {str(e)[:160]}")
                    continue
                st = res.get("status", "erro")
                if st == "ok":
                    _set(con, lid, num, status="baixado", tribunal=trib, sistema=sis, erro="")
                    self.escrever(f"baixado ({res.get('bytes') or ''} bytes{', do cache' if res.get('do_cache') else ''})")
                else:
                    _set(con, lid, num, status=st[:40], tribunal=trib, sistema=sis, erro=(res.get("erro") or "")[:300])
                    self.escrever(f"{num}: {st} {(res.get('erro') or '')[:120]}")
            if self.parar.is_set():
                return
            self._ler(cfg, con, lid, b)
            if self.parar.is_set():
                return
            if rodada == 1 and cfg.get("baixar_principal", True):
                if not self._incluir_principais(con, lid):
                    break
            else:
                break
        self._consolidar(cfg, con, lid)

    def _ler(self, cfg, con, lid, b):
        self.fase = "Lendo os autos"
        prontos = [r for r in itens(con, lid) if r["status"] == "baixado"]
        n = len(prontos)
        if n:
            self.escrever(f"Lendo {n} processo(s) baixado(s)…")
        for i, r in enumerate(prontos, 1):
            if self.parar.is_set():
                return
            num = r["numero"]
            self.atual = f"{i}/{n} · {num}"
            meta = b.em_cache(num)
            if not meta:
                _set(con, lid, num, status="erro", erro="arquivo baixado não encontrado na pasta de autos")
                continue
            meta["numero"] = num
            t0 = time.time()
            info = extrator.analisar(meta, str(b.raiz), ocr=bool(cfg.get("ocr", True)))
            if info.get("ok"):
                for d in info.get("decisoes", []):
                    d["texto"] = (d.get("texto") or "")[-9000:]
                _set(con, lid, num, status="lido", resultado=json.dumps(info, ensure_ascii=False, default=str), erro="")
                self.escrever(f"lido {i}/{n}: {num} — {info['situacao']} · trânsito: {info['transito']} · valor: {extrator.brl(info.get('valor_atualizado')) or '—'} ({time.time() - t0:.0f}s)")
            else:
                _set(con, lid, num, status="erro de leitura", erro=(info.get("erro") or "")[:300])
                self.escrever(f"{num}: não consegui ler — {(info.get('erro') or '')[:140]}")

    def _incluir_principais(self, con, lid) -> bool:
        existentes = {r["numero"] for r in itens(con, lid)}
        novos = 0
        for r in itens(con, lid):
            if r["status"] != "lido" or r["origem"] != "planilha":
                continue
            info = json.loads(r["resultado"] or "{}")
            p = extrator.formatar_cnj(info.get("principal") or "")
            if info.get("cumprimento") and p and p not in existentes:
                existentes.add(p)
                con.execute("INSERT OR IGNORE INTO item (lote_id, ordem, numero, origem, tribunal, atualizado) VALUES (?,?,?,?,?,?)",
                            (lid, 100000 + novos, p, f"principal de {r['numero']}", extrator.tribunal_do_cnj(p), datetime.now().isoformat()))
                novos += 1
        con.commit()
        if novos:
            self.escrever(f"{novos} processo(s) principal(is) de cumprimentos serão baixados também (trânsito, sentença, partes).")
        return bool(novos)

    def _consolidar(self, cfg, con, lid):
        self.fase = "Consolidando e calculando a atualização"
        from . import condenacao as CD
        todos = itens(con, lid)
        infos = {r["numero"]: json.loads(r["resultado"]) for r in todos if r["status"] == "lido" and r["resultado"]}
        ind = None
        if cfg.get("calcular_atualizacao", True) and any(i.get("decisoes") for i in infos.values()):
            try:
                ind = CD.Indices(con)
                falhas = ind.atualizar(progresso=self.escrever)
                if falhas:
                    self.escrever("Índices do Banco Central indisponíveis agora: " + "; ".join(falhas)[:200])
            except Exception as e:  # noqa: BLE001
                self.escrever(f"Não consegui preparar os índices ({e}); a condenação não será atualizada.")
                ind = None
        for r in todos:
            if r["numero"] not in infos:
                continue
            info = infos[r["numero"]]
            princ = infos.get(extrator.formatar_cnj(info.get("principal") or ""))
            fin = extrator.consolidar(info, princ)
            fin["calc"] = {}
            try:
                c = CD.condenacao_do_processo(fin.get("decisoes") or [])
                if c:
                    fin["calc"] = CD.atualizar_valor(c, ind, None) if ind else {
                        "valor_condenacao": round((c.get("moral") or 0) + (c.get("material") or 0), 2), "obs_valor": "índices indisponíveis: sem atualização"}
            except Exception as e:  # noqa: BLE001
                fin["calc"] = {"obs_valor": f"erro no cálculo: {str(e)[:80]}"}
            for d in fin.get("decisoes", []):
                d.pop("texto", None)
            _set(con, lid, r["numero"], final=json.dumps(fin, ensure_ascii=False, default=str))
        self.escrever("Consolidação pronta. Já dá para baixar o Excel.")
