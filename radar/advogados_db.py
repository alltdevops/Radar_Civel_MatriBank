"""Banco do levantamento de advogados (dados/advogados.db). Uma conexão por thread."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

ESQUEMA = """
CREATE TABLE IF NOT EXISTS adv_exec (
    id INTEGER PRIMARY KEY AUTOINCREMENT, criada_em TEXT, alvos TEXT, inicio TEXT, fim TEXT,
    params TEXT, status TEXT, etapa TEXT, observacao TEXT DEFAULT '', atualizada_em TEXT
);
CREATE TABLE IF NOT EXISTS adv_log (exec_id INTEGER, ts TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS adv_candidatos (
    exec_id INTEGER, chave TEXT, nome TEXT, oabs TEXT, proc_amostra TEXT, n_amostra INTEGER,
    ev TEXT, lado TEXT, motivo TEXT, verificado INTEGER DEFAULT 0,
    com_periodo TEXT, total_com INTEGER, aprofundado INTEGER DEFAULT 0, posicao INTEGER,
    PRIMARY KEY (exec_id, chave)
);
CREATE TABLE IF NOT EXISTS adv_com (
    id TEXT PRIMARY KEY, numero_processo TEXT, tribunal TEXT, data TEXT, tipo_documento TEXT,
    classe TEXT, orgao TEXT, texto TEXT, link TEXT, destinatarios TEXT, advogados TEXT
);
CREATE INDEX IF NOT EXISTS ix_advcom_proc ON adv_com(numero_processo);
CREATE TABLE IF NOT EXISTS adv_vinc (
    exec_id INTEGER, chave TEXT, alvo_id TEXT, com_id TEXT,
    PRIMARY KEY (exec_id, chave, alvo_id, com_id)
);
CREATE TABLE IF NOT EXISTS adv_janelas (
    exec_id INTEGER, chave TEXT, alvo_id TEXT, oab TEXT, nome TEXT, ini TEXT, fim TEXT,
    PRIMARY KEY (exec_id, chave, alvo_id, oab, nome, ini)
);
CREATE TABLE IF NOT EXISTS adv_proc (
    exec_id INTEGER, chave TEXT, alvo_id TEXT, numero_processo TEXT, tribunal TEXT, classe TEXT,
    autores TEXT, polo_empresa TEXT, lado_advogado TEXT, fase TEXT, fase_n INTEGER, resultado TEXT,
    favoravel INTEGER, base TEXT, data_decisao TEXT, trecho TEXT, link_decisao TEXT, confianca TEXT,
    observacao TEXT, n_pub INTEGER, primeira TEXT, ultima TEXT, link TEXT, conta INTEGER,
    PRIMARY KEY (exec_id, chave, alvo_id, numero_processo)
);
CREATE INDEX IF NOT EXISTS ix_advproc_par ON adv_proc(exec_id, chave, alvo_id);
CREATE TABLE IF NOT EXISTS adv_pares (exec_id INTEGER, chave TEXT, alvo_id TEXT, versao INTEGER DEFAULT 1,
    PRIMARY KEY (exec_id, chave, alvo_id));
CREATE TABLE IF NOT EXISTS adv_completos (numero_processo TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS adv_rank (
    exec_id INTEGER, alvo_id TEXT, posicao INTEGER, chave TEXT, processos INTEGER, favoraveis INTEGER,
    publicacoes INTEGER, PRIMARY KEY (exec_id, alvo_id, posicao)
);
"""


class BancoAdv:
    def __init__(self, caminho: str | Path):
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        self.caminho = str(caminho)
        self._local = threading.local()
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(ESQUEMA)
        for tabela, col, tipo in (("adv_proc", "transito", "TEXT DEFAULT ''"), ("adv_proc", "data_transito", "TEXT DEFAULT ''"),
                                  ("adv_proc", "trecho_transito", "TEXT DEFAULT ''"), ("adv_pares", "versao", "INTEGER DEFAULT 1"),
                                  *(("adv_proc", c, t) for c, t in (
                                      ("valor_condenacao", "REAL"), ("valor_morais", "REAL"), ("valor_materiais", "REAL"),
                                      ("base_valor", "TEXT"), ("data_valor", "TEXT"), ("link_valor", "TEXT"), ("trecho_valor", "TEXT"),
                                      ("indice", "TEXT"), ("juros", "TEXT"), ("termo_correcao", "TEXT"), ("termo_juros", "TEXT"),
                                      ("valor_atualizado", "REAL"), ("data_atualizacao", "TEXT"), ("obs_valor", "TEXT"),
                                      ("origem_valor", "TEXT"), ("valor_causa", "REAL")))):
            cols = {r[1] for r in self.con.execute(f"PRAGMA table_info({tabela})")}
            if col not in cols:
                self.con.execute(f"ALTER TABLE {tabela} ADD COLUMN {col} {tipo}")
        self.con.commit()

    @property
    def con(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.caminho, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=30000")
            self._local.c = c
        return c

    # execuções
    def nova(self, alvos, inicio, fim, params) -> int:
        agora = datetime.now().isoformat(timespec="seconds")
        cur = self.con.execute(
            "INSERT INTO adv_exec (criada_em, alvos, inicio, fim, params, status, etapa, atualizada_em)"
            " VALUES (?,?,?,?,?, 'em andamento', 'amostra', ?)",
            (agora, json.dumps(alvos), str(inicio), str(fim), json.dumps(params), agora))
        self.con.commit()
        return cur.lastrowid

    def execucao(self, eid):
        return self.con.execute("SELECT * FROM adv_exec WHERE id=?", (eid,)).fetchone()

    def execucoes(self):
        return self.con.execute("SELECT * FROM adv_exec ORDER BY id DESC").fetchall()

    def atualizar(self, eid, **campos):
        campos["atualizada_em"] = datetime.now().isoformat(timespec="seconds")
        sets = ", ".join(f"{k}=?" for k in campos)
        self.con.execute(f"UPDATE adv_exec SET {sets} WHERE id=?", (*campos.values(), eid))
        self.con.commit()

    def log(self, eid, msg):
        self.con.execute("INSERT INTO adv_log VALUES (?,?,?)", (eid, datetime.now().isoformat(timespec="seconds"), msg))
        self.con.commit()

    def logs(self, eid, n=12):
        return [r["msg"] for r in self.con.execute(
            "SELECT msg FROM adv_log WHERE exec_id=? ORDER BY rowid DESC LIMIT ?", (eid, n))][::-1]

    # candidatos
    def salvar_candidato(self, eid, chave, **c):
        cols = ["exec_id", "chave", *c.keys()]
        self.con.execute(f"INSERT OR REPLACE INTO adv_candidatos ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                         (eid, chave, *c.values()))
        self.con.commit()

    def atualizar_candidato(self, eid, chave, **c):
        sets = ", ".join(f"{k}=?" for k in c)
        self.con.execute(f"UPDATE adv_candidatos SET {sets} WHERE exec_id=? AND chave=?", (*c.values(), eid, chave))
        self.con.commit()

    def candidatos(self, eid):
        return self.con.execute("SELECT * FROM adv_candidatos WHERE exec_id=? ORDER BY n_amostra DESC", (eid,)).fetchall()

    # publicações
    def salvar_com(self, eid, chave, alvo_id, c) -> None:
        self.con.execute(
            "INSERT OR IGNORE INTO adv_com VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (c.id, c.numero_processo, c.tribunal, c.data, c.tipo_documento, c.classe, c.orgao, c.texto, c.link,
             json.dumps(c.destinatarios, ensure_ascii=False),
             json.dumps(c.bruto.get("destinatarioadvogados") or [], ensure_ascii=False)))
        self.con.execute("INSERT OR IGNORE INTO adv_vinc VALUES (?,?,?,?)", (eid, chave, alvo_id, c.id))

    def janela_feita(self, eid, chave, alvo_id, oab, nome, ini) -> bool:
        return self.con.execute("SELECT 1 FROM adv_janelas WHERE exec_id=? AND chave=? AND alvo_id=? AND oab=? AND nome=? AND ini=?",
                                (eid, chave, alvo_id, oab, nome, str(ini))).fetchone() is not None

    def marcar_janela(self, eid, chave, alvo_id, oab, nome, ini, fim):
        self.con.execute("INSERT OR REPLACE INTO adv_janelas VALUES (?,?,?,?,?,?,?)",
                         (eid, chave, alvo_id, oab, nome, str(ini), str(fim)))
        self.con.commit()

    def publicacoes(self, eid, chave, alvo_id):
        return self.con.execute(
            "SELECT c.* FROM adv_com c JOIN adv_vinc v ON v.com_id=c.id "
            "WHERE v.exec_id=? AND v.chave=? AND v.alvo_id=? ORDER BY c.numero_processo, c.data",
            (eid, chave, alvo_id)).fetchall()

    def publicacoes_processo(self, numero):
        return self.con.execute("SELECT * FROM adv_com WHERE numero_processo=? ORDER BY data", (numero,)).fetchall()

    # processos
    def limpar_processos(self, eid, chave):
        self.con.execute("DELETE FROM adv_proc WHERE exec_id=? AND chave=?", (eid, chave))

    def salvar_processo(self, eid, chave, alvo_id, p: dict):
        cols = ["exec_id", "chave", "alvo_id", *p.keys()]
        self.con.execute(f"INSERT OR REPLACE INTO adv_proc ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                         (eid, chave, alvo_id, *p.values()))

    # pares (advogado × empresa) já classificados
    VERSAO_CLASSIFICACAO = 4  # 2 = trânsito; 3 = trânsito atestado + valor atualizado; 4 = valor por cumprimento/acordo/valor da causa

    def par_classificado(self, eid, chave, alvo_id) -> bool:
        return self.con.execute("SELECT 1 FROM adv_pares WHERE exec_id=? AND chave=? AND alvo_id=? AND versao>=?",
                                (eid, chave, alvo_id, self.VERSAO_CLASSIFICACAO)).fetchone() is not None

    def precisa_atualizar(self, eid, alvo_ids=None) -> bool:
        if not self.con.execute("SELECT 1 FROM adv_rank WHERE exec_id=? AND alvo_id<>'*' LIMIT 1", (eid,)).fetchone():
            return True
        filtro, args = "", []
        if alvo_ids is not None:
            ids = list(alvo_ids) or [""]
            filtro = f" AND alvo_id IN ({','.join('?' * len(ids))})"
            args = ids
        return self.con.execute(
            f"SELECT 1 FROM (SELECT DISTINCT chave, alvo_id FROM adv_proc WHERE exec_id=?{filtro}) p "
            "LEFT JOIN adv_pares r ON r.exec_id=? AND r.chave=p.chave AND r.alvo_id=p.alvo_id AND r.versao>=? "
            "WHERE r.chave IS NULL LIMIT 1", (eid, *args, eid, self.VERSAO_CLASSIFICACAO)).fetchone() is not None

    def marcar_par(self, eid, chave, alvo_id):
        self.con.execute("INSERT OR REPLACE INTO adv_pares VALUES (?,?,?,?)", (eid, chave, alvo_id, self.VERSAO_CLASSIFICACAO))

    def limpar_par(self, eid, chave, alvo_id):
        self.con.execute("DELETE FROM adv_proc WHERE exec_id=? AND chave=? AND alvo_id=?", (eid, chave, alvo_id))

    def publicacoes_processo_completas(self, numero) -> bool:
        if self.con.execute("SELECT 1 FROM adv_completos WHERE numero_processo=?", (numero,)).fetchone():
            return True
        # completado por versão anterior (publicações gravadas pela busca por número do processo)
        return self.con.execute("SELECT 1 FROM adv_vinc v JOIN adv_com c ON c.id=v.com_id "
                                "WHERE v.chave='_processo' AND c.numero_processo=? LIMIT 1", (numero,)).fetchone() is not None

    def marcar_processo_completo(self, numero):
        self.con.execute("INSERT OR IGNORE INTO adv_completos VALUES (?)", (numero,))

    # rankings
    def limpar_ranking(self, eid):
        self.con.execute("DELETE FROM adv_rank WHERE exec_id=?", (eid,))
        self.con.commit()

    def salvar_ranking(self, eid, alvo_id, pos, chave, processos, favoraveis, publicacoes):
        self.con.execute("INSERT OR REPLACE INTO adv_rank VALUES (?,?,?,?,?,?,?)",
                         (eid, alvo_id, pos, chave, processos, favoraveis, publicacoes))
        self.con.commit()

    def contagem_processos(self, eid) -> dict:
        return {(r["chave"], r["alvo_id"]): (r["n"], r["f"]) for r in self.con.execute(
            "SELECT chave, alvo_id, COUNT(DISTINCT numero_processo) n, "
            "COUNT(DISTINCT CASE WHEN favoravel=1 AND transito='Confirmado' THEN numero_processo END) f "
            "FROM adv_proc WHERE exec_id=? AND conta=1 GROUP BY chave, alvo_id", (eid,))}

    def processos_distintos(self, eid, chave, so_favoraveis=False) -> int:
        q = "SELECT COUNT(DISTINCT numero_processo) FROM adv_proc WHERE exec_id=? AND chave=? AND conta=1"
        if so_favoraveis:
            q += " AND favoravel=1 AND transito='Confirmado'"
        return self.con.execute(q, (eid, chave)).fetchone()[0]

    def ranking(self, eid):
        return self.con.execute("SELECT * FROM adv_rank WHERE exec_id=? ORDER BY alvo_id, posicao", (eid,)).fetchall()

    def commit(self):
        self.con.commit()
