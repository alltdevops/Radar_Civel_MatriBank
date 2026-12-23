"""Baixa os autos integrais com o motor da Central de Autos: e-SAJ, eproc (TJSP/TJRS/TJSC/TJMG/TJTO) e PJe da Justiça do Trabalho.

O login (certificado A3, senha, 2FA) é feito por você no Chrome aberto por `abrir_chrome.bat`; este módulo não digita senha nem PIN.
No PJe (TRTs) o captcha da consulta pública é mostrado na tela da plataforma e VOCÊ digita as letras."""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path

from . import captcha

RAIZ = Path(__file__).resolve().parent.parent


class AutosIndisponivel(Exception):
    pass


def pasta_central(cfg: dict) -> Path | None:
    cand = []
    if cfg.get("central_autos_dir"):
        cand.append(Path(cfg["central_autos_dir"]))
    cand += [RAIZ.parent.parent / "central-de-autos", RAIZ.parent / "central-de-autos", RAIZ.parent.parent / "Central de Autos",
             RAIZ / "central-de-autos"]
    for c in cand:
        if (c / "autoshub" / "coleta" / "esaj.py").exists():
            return c
    return None


# O driver do Playwright (Node) recebe cada PDF inteiro em memória; PDFs de dezenas de MB o derrubavam com
# "FATAL ERROR: Zone Allocation failed - process out of memory". Dá mais memória ao driver:
os.environ.setdefault("NODE_OPTIONS", "--max-old-space-size=4096")


def _reciclar_sem_travar(NAV):
    """Troca o driver do Playwright. Mata o processo Node primeiro (assim o stop() não fica esperando um driver morto ou
    travado) e depois encerra o objeto do Playwright, para a thread poder criar um novo (sem isso dá 'Sync API inside the
    asyncio loop'). O Chrome e o login ficam intactos."""
    est = NAV._local.__dict__
    with NAV._lock:
        pw = est.get("pw")
        est["browser"] = None
        est["pw"] = None
    if pw is None:
        return
    try:
        pw._impl_obj._connection._transport._proc.kill()
    except Exception:  # noqa: BLE001
        pass
    try:
        pw.stop()
    except Exception:  # noqa: BLE001
        pass


class Baixador:
    """Um por thread de download (o Playwright síncrono só funciona na thread que o criou)."""

    def __init__(self, cfg: dict, parar: threading.Event | None = None, log_fn=print):
        raiz = pasta_central(cfg)
        if not raiz:
            raise AutosIndisponivel("Não encontrei a pasta da Central de Autos (esperada em ..\\..\\central-de-autos). "
                                    "Informe o caminho em config.json → \"central_autos_dir\".")
        if str(raiz) not in sys.path:
            sys.path.insert(0, str(raiz))
        try:
            from autoshub import cnj as C
            from autoshub import limites
            from autoshub.coleta.esaj import ColetorEsaj
            from autoshub.coleta.eproc import ColetorEproc
            from autoshub.coleta.pje_assistido import AssistidoPje
        except ImportError as e:  # noqa: BLE001
            raise AutosIndisponivel(f"Falta instalar um pacote para usar a Central de Autos ({e}). "
                                    "Rode: .venv\\Scripts\\pip install -r requirements.txt") from e
        self.C, self.limites = C, limites
        self._Esaj, self._Eproc, self._Pje = ColetorEsaj, ColetorEproc, AssistidoPje
        self.raiz = raiz
        self.pasta = Path(cfg["pasta_autos"])
        self.pasta.mkdir(parents=True, exist_ok=True)
        self.parar, self.log = parar, log_fn
        self._coletores: dict[str, object] = {}
        self._feitos = 0

    def sistema(self, numero: str) -> str:
        try:
            c = self.C.parse(numero)
        except Exception:  # noqa: BLE001
            return "desconhecido"
        if c.sistema == "pje" and not re.match(r"TRT\d+$|TST$", c.tribunal):
            return "pje-tj"       # PJe de Tribunal de Justiça: ainda sem coletor
        return c.sistema

    def tribunal(self, numero: str) -> str:
        try:
            return self.C.parse(numero).tribunal
        except Exception:  # noqa: BLE001
            return ""

    def _coletor(self, sistema: str):
        if sistema not in self._coletores:
            if sistema == "esaj":
                self._coletores[sistema] = self._Esaj(self.parar, self.log)
            elif sistema == "eproc":   # o código 2FA do eproc é pedido na tela da plataforma
                self._coletores[sistema] = self._Eproc(self.parar, self.log, pedir_resposta=captcha.pedir, avisar=lambda m: None)
            elif sistema == "pje":
                self._coletores[sistema] = self._Pje(pedir_resposta=captcha.pedir, log=self.log, avisar=lambda m: None)
            else:
                return None
        return self._coletores[sistema]

    def caminhos(self, numero: str) -> tuple[Path, Path]:
        d = re.sub(r"\D", "", numero)
        return self.pasta / f"{d}.pdf", self.pasta / f"{d}.json"

    def em_cache(self, numero: str) -> dict | None:
        pdf, meta = self.caminhos(numero)
        if pdf.exists() and meta.exists():
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                if m.get("status") == "ok":
                    return {**m, "arquivo": str(pdf), "do_cache": True}
            except Exception:  # noqa: BLE001
                return None
        return None

    def baixar(self, numero: str) -> dict:
        """{'status': 'ok'|'sigiloso'|'não encontrado…'|'sem coletor'|'pulado'|'erro', 'arquivo', 'pecas', 'movimentos', 'capa', 'sistema'}.
        Levanta limites.Bloqueio / PrecisaLogin (o chamador pausa o tribunal) e TimeoutError (captcha sem resposta)."""
        m = self.em_cache(numero)
        if m:
            return m
        c = self.C.parse(numero)
        sistema = self.sistema(numero)
        col = self._coletor(sistema)
        if col is None:
            return {"status": "sem coletor", "sistema": sistema,
                    "erro": f"{c.tribunal} usa o sistema '{sistema}', que ainda não é baixado automaticamente"}
        pdf, meta = self.caminhos(numero)
        self.limites.esperar(c.tribunal, self.parar)
        self.log(f"baixando {c.fmt} ({c.tribunal}/{sistema})")
        try:
            from autoshub.coleta import navegador as NAV
        except Exception:  # noqa: BLE001
            NAV = None
        self._feitos += 1
        if NAV and self._feitos % 40 == 0:      # recicla o driver do Playwright (evita estourar a memória)
            self.log("reiniciando o driver do navegador (manutenção preventiva)")
            _reciclar_sem_travar(NAV)
            self._grande = False
        try:
            r = col.baixar(c.numero, pdf)
        except Exception as e:  # noqa: BLE001
            msg = str(e).lower()
            if NAV and not isinstance(e, (self.limites.Bloqueio, self.limites.PrecisaLogin, InterruptedError, TimeoutError)) and any(
                    t in msg for t in ("connection closed", "driver", "target closed", "has been closed", "disconnected", "out of memory", "response has been disposed", "zone allocation")):
                self.log("o driver do navegador caiu; reiniciando e tentando de novo")
                _reciclar_sem_travar(NAV)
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
        try:
            self._grande = pdf.exists() and pdf.stat().st_size > 30_000_000   # PDF grande: troca o driver antes do próximo
        except Exception:  # noqa: BLE001
            pass
        if r.get("status") == "ok":
            meta.write_text(json.dumps(r, ensure_ascii=False, default=str), encoding="utf-8")
        return r
