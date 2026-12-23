"""Baixa os autos (e-SAJ / eproc) usando o motor de coleta da Central de Autos.

Você faz o login manualmente, no Chrome aberto pelo `abrir_chrome.bat` da Central de Autos (certificado, senha, 2FA).
Este módulo só pede à Central que abra o processo e baixe a cópia integral; não digita senha, PIN nem código.
A pasta da Central é achada ao lado do Radar (…/central-de-autos) ou pelo campo `central_autos_dir` da configuração.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)
RAIZ = Path(__file__).resolve().parent.parent
PASTA_PADRAO = RAIZ / "dados" / "autos_levantamento"


class AutosIndisponivel(Exception):
    """Não há como baixar autos (Central não encontrada, pacote faltando…)."""


def pasta_central(cfg: dict) -> Path | None:
    cand = []
    if cfg.get("central_autos_dir"):
        cand.append(Path(cfg["central_autos_dir"]))
    cand += [RAIZ.parent / "central-de-autos", RAIZ.parent / "Central de Autos", RAIZ / "central-de-autos"]
    for c in cand:
        if (c / "autoshub" / "coleta" / "esaj.py").exists():
            return c
    return None


class Baixador:
    """Um por thread de download (o Playwright síncrono só funciona na thread que o criou)."""

    def __init__(self, cfg: dict, pasta: Path | None = None, parar: threading.Event | None = None, log_fn=print):
        raiz = pasta_central(cfg)
        if not raiz:
            raise AutosIndisponivel("Não encontrei a pasta da Central de Autos ao lado do Radar. Informe o caminho em "
                                    "config.json → \"central_autos_dir\".")
        if str(raiz) not in sys.path:
            sys.path.insert(0, str(raiz))
        try:
            from autoshub import cnj as C
            from autoshub import limites
            from autoshub.coleta.esaj import ColetorEsaj
            from autoshub.coleta.eproc import ColetorEproc
        except ImportError as e:  # noqa: BLE001
            raise AutosIndisponivel(f"Falta instalar um pacote para usar a Central de Autos ({e}). "
                                    "Rode: .venv\\Scripts\\pip install -r requirements.txt") from e
        self.C, self.limites, self._Esaj, self._Eproc = C, limites, ColetorEsaj, ColetorEproc
        self.raiz = raiz
        self.pasta = Path(pasta or PASTA_PADRAO)
        self.pasta.mkdir(parents=True, exist_ok=True)
        self.parar, self.log = parar, log_fn
        self._coletores: dict[str, object] = {}

    # ------------------------------------------------------------------ sistema
    def sistema(self, numero: str) -> str:
        try:
            return self.C.parse(numero).sistema
        except Exception:  # noqa: BLE001
            return "desconhecido"

    def _coletor(self, sistema: str):
        if sistema not in self._coletores:
            if sistema == "esaj":
                self._coletores[sistema] = self._Esaj(self.parar, self.log)
            elif sistema == "eproc":
                # sem callbacks: se o eproc pedir o código 2FA, você digita direto na janela do Chrome (a plataforma espera)
                self._coletores[sistema] = self._Eproc(self.parar, self.log)
            else:
                return None
        return self._coletores[sistema]

    # ------------------------------------------------------------------ arquivos
    def caminhos(self, numero: str) -> tuple[Path, Path]:
        d = re.sub(r"\D", "", numero)
        return self.pasta / f"{d}.pdf", self.pasta / f"{d}.json"

    def em_cache(self, numero: str) -> dict | None:
        pdf, meta = self.caminhos(numero)
        if pdf.exists() and meta.exists():
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                if m.get("status") == "ok":
                    return m
            except Exception:  # noqa: BLE001
                return None
        return None

    def baixar(self, numero: str) -> dict:
        """Devolve {'status': 'ok'|'sigiloso'|'não encontrado…'|'sem coletor'|'erro', 'arquivo', 'pecas', 'movimentos', 'capa', …}.
        Levanta limites.Bloqueio quando o tribunal limita o acesso (o chamador pausa e tenta depois)."""
        m = self.em_cache(numero)
        if m:
            return {**m, "arquivo": str(self.caminhos(numero)[0]), "do_cache": True}
        c = self.C.parse(numero)
        sistema = c.sistema
        col = self._coletor(sistema)
        if col is None:
            return {"status": "sem coletor", "sistema": sistema,
                    "erro": f"{c.tribunal} usa o sistema '{sistema}', que não é baixado automaticamente pelo levantamento"}
        pdf, meta = self.caminhos(numero)
        self.limites.esperar(c.tribunal, self.parar)
        self.log(f"baixando {c.fmt} ({c.tribunal}/{sistema})")
        try:
            from autoshub.coleta import navegador as NAV
        except Exception:  # noqa: BLE001
            NAV = None
        self._feitos = getattr(self, "_feitos", 0) + 1
        if NAV and self._feitos % 25 == 0:   # recicla o driver do Playwright de tempos em tempos (evita estourar a memória)
            self.log("reiniciando o driver do navegador (manutenção preventiva)")
            NAV.reiniciar_playwright()
        try:
            r = col.baixar(c.numero, pdf)
        except Exception as e:  # noqa: BLE001
            msg = str(e).lower()
            if NAV and not isinstance(e, (self.limites.Bloqueio, self.limites.PrecisaLogin, InterruptedError)) and any(
                    t in msg for t in ("connection closed", "driver", "target closed", "has been closed", "disconnected", "out of memory")):
                self.log("o driver do navegador caiu; reiniciando e tentando de novo")
                NAV.reiniciar_playwright()
                time.sleep(2)
                r = col.baixar(c.numero, pdf)
            else:
                raise
        r = {k: (str(v) if isinstance(v, Path) else v) for k, v in r.items()}
        r["sistema"] = sistema
        if sistema == "eproc":
            pg = pdf.with_name(pdf.stem + "-pagina-do-processo.html")
            if pg.exists():
                try:
                    r["capa"] = pg.read_text(encoding="utf-8", errors="ignore")[:200000]
                except Exception:  # noqa: BLE001
                    pass
        if r.get("status") == "ok":
            meta.write_text(json.dumps(r, ensure_ascii=False, default=str), encoding="utf-8")
        return r
