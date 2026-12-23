"""Banco local (SQLite) — fica no arquivo dados/radar.db."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

ESQUEMA = """
CREATE TABLE IF NOT EXISTS buscas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    criada_em TEXT, alvo TEXT, cnpj TEXT, nomes TEXT,
    inicio TEXT, fim TEXT, tribunais TEXT, versao_regras INTEGER,
    status TEXT, observacao TEXT, setor TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS comunicacoes (
    id TEXT PRIMARY KEY, numero_processo TEXT, tribunal TEXT, data TEXT,
    tipo_comunicacao TEXT, tipo_documento TEXT, orgao TEXT, classe TEXT,
    texto TEXT, link TEXT, destinatarios TEXT, advogados TEXT
);
CREATE INDEX IF NOT EXISTS ix_com_proc ON comunicacoes(numero_processo);
CREATE TABLE IF NOT EXISTS busca_comunicacoes (
    busca_id INTEGER, comunicacao_id TEXT,
    PRIMARY KEY (busca_id, comunicacao_id)
);
CREATE TABLE IF NOT EXISTS processos (
    busca_id INTEGER, numero_processo TEXT, tribunal TEXT, classe TEXT, orgao TEXT,
    polo_ativo TEXT, polo_passivo TEXT, primeira_data TEXT, ultima_data TEXT,
    n_comunicacoes INTEGER, pontos REAL, classificacao TEXT, categoria TEXT,
    termos TEXT, motivo TEXT, melhor_trecho TEXT, datajud TEXT, link TEXT,
    revisao TEXT DEFAULT '', motivo_revisao TEXT DEFAULT '',
    PRIMARY KEY (busca_id, numero_processo)
);
CREATE TABLE IF NOT EXISTS evidencias (
    busca_id INTEGER, numero_processo TEXT, comunicacao_id TEXT, data TEXT,
    tipo_documento TEXT, grupo TEXT, termo TEXT, peso REAL, trecho TEXT, link TEXT
);
CREATE INDEX IF NOT EXISTS ix_ev ON evidencias(busca_id, numero_processo);
CREATE TABLE IF NOT EXISTS datajud_cache (
    numero_processo TEXT PRIMARY KEY, consultado_em TEXT, dados TEXT
);
"""


class Banco:
    def __init__(self, caminho: str | Path = "dados/radar.db"):
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(caminho), check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(ESQUEMA)
        cols = [r[1] for r in self.con.execute("PRAGMA table_info(buscas)")]
        if "setor" not in cols:  # bases criadas pela versão 0.1/0.2
            self.con.execute("ALTER TABLE buscas ADD COLUMN setor TEXT DEFAULT ''")

    def nova_busca(self, alvo, cnpj, nomes, inicio, fim, tribunais, versao, setor="") -> int:
        cur = self.con.execute(
            "INSERT INTO buscas (criada_em, alvo, cnpj, nomes, inicio, fim, tribunais, versao_regras, status, setor)"
            " VALUES (?,?,?,?,?,?,?,?, 'em andamento', ?)",
            (datetime.now().isoformat(timespec="seconds"), alvo, cnpj, json.dumps(nomes, ensure_ascii=False),
             str(inicio or ""), str(fim or ""), ",".join(tribunais or []), versao, setor),
        )
        self.con.commit()
        return cur.lastrowid

    def finalizar_busca(self, busca_id, status="concluída", observacao=""):
        self.con.execute("UPDATE buscas SET status=?, observacao=? WHERE id=?", (status, observacao, busca_id))
        self.con.commit()

    def salvar_comunicacao(self, busca_id, c):
        self.con.execute(
            "INSERT OR REPLACE INTO comunicacoes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (c.id, c.numero_processo, c.tribunal, c.data, c.tipo_comunicacao, c.tipo_documento, c.orgao,
             c.classe, c.texto, c.link, json.dumps(c.destinatarios, ensure_ascii=False),
             json.dumps(c.advogados, ensure_ascii=False)),
        )
        self.con.execute("INSERT OR IGNORE INTO busca_comunicacoes VALUES (?,?)", (busca_id, c.id))

    def commit(self):
        self.con.commit()

    def comunicacoes_da_busca(self, busca_id):
        return self.con.execute(
            "SELECT c.* FROM comunicacoes c JOIN busca_comunicacoes b ON b.comunicacao_id=c.id"
            " WHERE b.busca_id=? ORDER BY c.numero_processo, c.data", (busca_id,)
        ).fetchall()

    def limpar_resultado(self, busca_id):
        # preserva revisões já feitas
        rev = {r["numero_processo"]: (r["revisao"], r["motivo_revisao"]) for r in
               self.con.execute("SELECT numero_processo, revisao, motivo_revisao FROM processos WHERE busca_id=?", (busca_id,))}
        self.con.execute("DELETE FROM processos WHERE busca_id=?", (busca_id,))
        self.con.execute("DELETE FROM evidencias WHERE busca_id=?", (busca_id,))
        return rev

    def salvar_processo(self, busca_id, p: dict):
        cols = ",".join(p.keys())
        q = ",".join("?" * len(p))
        self.con.execute(f"INSERT OR REPLACE INTO processos (busca_id,{cols}) VALUES (?,{q})", (busca_id, *p.values()))

    def salvar_evidencia(self, busca_id, e: dict):
        self.con.execute(
            "INSERT INTO evidencias VALUES (?,?,?,?,?,?,?,?,?,?)",
            (busca_id, e["numero_processo"], e["comunicacao_id"], e["data"], e["tipo_documento"],
             e["grupo"], e["termo"], e["peso"], e["trecho"], e["link"]),
        )

    def salvar_revisao(self, busca_id, numero, revisao, motivo):
        self.con.execute("UPDATE processos SET revisao=?, motivo_revisao=? WHERE busca_id=? AND numero_processo=?",
                         (revisao or "", motivo or "", busca_id, numero))
        self.con.commit()

    def datajud_get(self, numero):
        r = self.con.execute("SELECT dados FROM datajud_cache WHERE numero_processo=?", (numero,)).fetchone()
        return json.loads(r["dados"]) if r else None

    def datajud_set(self, numero, dados):
        self.con.execute("INSERT OR REPLACE INTO datajud_cache VALUES (?,?,?)",
                         (numero, datetime.now().isoformat(timespec="seconds"), json.dumps(dados, ensure_ascii=False)))
        self.con.commit()

    def buscas(self):
        return self.con.execute("SELECT * FROM buscas ORDER BY id DESC").fetchall()

    def busca(self, busca_id):
        return self.con.execute("SELECT * FROM buscas WHERE id=?", (busca_id,)).fetchone()
