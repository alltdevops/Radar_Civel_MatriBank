"""Motor de regras: pontua comunicações (texto) e processos (texto + partes)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .texto import limpar_html, normalizar, normalizar_preservando_posicoes


@dataclass
class Achado:
    grupo: str
    termo: str
    peso: float
    trecho: str
    posicao: int


@dataclass
class ResultadoTexto:
    pontos: float = 0.0
    achados: list[Achado] = field(default_factory=list)
    categorias: list[str] = field(default_factory=list)
    melhor_trecho: str = ""


@dataclass
class ResultadoProcesso:
    pontos: float
    classificacao: str
    categoria: str
    termos: list[str]
    motivos: list[str]
    melhor_trecho: str


class Regras:
    def __init__(self, caminho: str | Path):
        self.caminho = Path(caminho)
        with open(self.caminho, encoding="utf-8") as f:
            self.cfg = yaml.safe_load(f)
        self.versao = self.cfg.get("versao", 1)
        self.limiares = self.cfg.get("limiares", {"forte": 10, "moderado": 5, "fraco": 1})
        self.grupos = [self._compilar(g) for g in self.cfg.get("grupos", [])]
        self.redutores = [self._compilar(g) for g in self.cfg.get("redutores", [])]
        bonus = self.cfg.get("bonus_documento", {}) or {}
        self.bonus_mult = float(bonus.get("multiplicador", 1.0))
        self.bonus_tipos = [normalizar(t) for t in bonus.get("tipos", [])]
        self.sinais = self.cfg.get("sinais_estruturais", {}) or {}
        self.re_pj = [re.compile(p) for p in self.cfg.get("padroes_pj", [])]
        self.re_cess_jud = [re.compile(p) for p in self.cfg.get("padroes_cessionaria_judicial", [])]
        self.re_divida = [re.compile(p) for p in self.cfg.get("padroes_compradora_divida", [])]
        self.compradoras_djen = list(self.cfg.get("nomes_compradoras_djen", []) or [])
        self.re_ignorar = [re.compile(p) for p in self.cfg.get("ignorar_no_polo_ativo", [])]
        self.termos_busca = list(self.cfg.get("termos_busca_djen", []) or [])
        self.redutores_setor = {k: [self._compilar(g) for g in v]
                                for k, v in (self.cfg.get("redutores_setor") or {}).items()}
        self.ignorar_tipos = [normalizar(t) for t in self.cfg.get("ignorar_tipos_documento", []) or []]

    @staticmethod
    def validar_yaml(conteudo: str) -> str | None:
        """Devolve uma mensagem de erro, ou None se o YAML e as regex estiverem ok."""
        try:
            cfg = yaml.safe_load(conteudo)
            listas = [cfg.get("grupos") or [], cfg.get("redutores") or []]
            listas += list((cfg.get("redutores_setor") or {}).values())
            for lista in listas:
                for g in lista:
                    for t in g.get("termos", []):
                        re.compile(t)
            for chave in ("padroes_pj", "padroes_cessionaria_judicial", "padroes_compradora_divida",
                          "ignorar_no_polo_ativo"):
                for t in cfg.get(chave, []) or []:
                    re.compile(t)
        except Exception as e:  # noqa: BLE001
            return f"{type(e).__name__}: {e}"
        return None

    @staticmethod
    def _compilar(g: dict) -> dict:
        return {
            "nome": g["nome"],
            "peso": float(g.get("peso", 0)),
            "categoria": g.get("categoria"),
            "termos": [(t, re.compile(t)) for t in g.get("termos", [])],
        }

    # ---------------- texto ----------------
    def avaliar_texto(self, texto_bruto: str, tipo_documento: str = "", setor: str = "") -> ResultadoTexto:
        res = ResultadoTexto()
        tipo_n = normalizar(tipo_documento)
        if tipo_n and any(t in tipo_n for t in self.ignorar_tipos):
            return res
        original = limpar_html(texto_bruto)
        norm = normalizar_preservando_posicoes(original)
        melhor: Achado | None = None

        for g in self.grupos + self.redutores + self.redutores_setor.get(setor, []):
            for termo, rx in g["termos"]:
                m = rx.search(norm)
                if not m:
                    continue
                ini = max(0, m.start() - 220)
                fim = min(len(original), m.end() + 220)
                trecho = ("…" if ini else "") + original[ini:fim].strip() + ("…" if fim < len(original) else "")
                a = Achado(g["nome"], m.group(0), g["peso"], trecho, m.start())
                res.achados.append(a)
                res.pontos += g["peso"]
                if g["categoria"]:
                    res.categorias.append(g["categoria"])
                if g["peso"] > 0 and (melhor is None or g["peso"] > melhor.peso):
                    melhor = a
                break  # cada grupo conta uma vez

        tipo = normalizar(tipo_documento)
        if res.pontos > 0 and any(t in tipo for t in self.bonus_tipos):
            res.pontos *= self.bonus_mult
        res.melhor_trecho = melhor.trecho if melhor else ""
        return res

    # ---------------- partes ----------------
    def eh_pj(self, nome: str) -> bool:
        n = normalizar(nome)
        return any(r.search(n) for r in self.re_pj)

    def eh_cessionaria_judicial(self, nome: str) -> bool:
        n = normalizar(nome)
        return any(r.search(n) for r in self.re_cess_jud)

    def eh_compradora_divida(self, nome: str) -> bool:
        n = normalizar(nome)
        return any(r.search(n) for r in self.re_divida)

    def eh_cessionaria_tipica(self, nome: str) -> bool:
        return self.eh_cessionaria_judicial(nome) or self.eh_compradora_divida(nome)

    def ignorar_parte(self, nome: str) -> bool:
        n = normalizar(nome)
        return any(r.search(n) for r in self.re_ignorar)

    # ---------------- processo ----------------
    def avaliar_processo(
        self,
        resultados_texto: list[ResultadoTexto],
        polo_ativo: list[str],
        novos_no_polo_ativo: list[str],
        pjs_recorrentes: set[str],
        movimento_datajud: str | None = None,
        polo_passivo: list[str] | None = None,
        outras_partes: list[str] | None = None,
    ) -> ResultadoProcesso:
        motivos: list[str] = []
        termos: list[str] = []
        categorias: list[str] = []

        melhor_txt = max(resultados_texto, key=lambda r: r.pontos, default=ResultadoTexto())
        pontos = max(0.0, melhor_txt.pontos)
        for r in resultados_texto:
            for a in r.achados:
                if a.termo not in termos:
                    termos.append(a.termo)
            categorias += r.categorias
        if melhor_txt.pontos > 0:
            grupos = sorted({a.grupo for a in melhor_txt.achados if a.peso > 0})
            motivos.append(f"Texto: {', '.join(grupos)} ({melhor_txt.pontos:g} pts)")

        s = self.sinais
        pjs = [n for n in polo_ativo if self.eh_pj(n) and not self.ignorar_parte(n)]
        # Se o texto já explica a PJ no polo ativo (sub-rogação, sindicato etc.) e não há
        # termo positivo, o simples fato de ser PJ não soma pontos.
        explicado = bool(categorias) and melhor_txt.pontos <= 0
        todas = polo_ativo + (polo_passivo or []) + (outras_partes or [])
        judiciais = [n for n in todas if self.eh_cessionaria_judicial(n)]
        divida_ativo = [n for n in polo_ativo if self.eh_compradora_divida(n)]
        if judiciais:
            pontos += s.get("cessionaria_judicial_nas_partes", 0)
            motivos.append(f"Compradora de crédito judicial nas partes: {'; '.join(judiciais[:2])}")
        elif divida_ativo:
            pontos += s.get("compradora_divida_polo_ativo", 0)
            motivos.append(f"FIDC/securitizadora no polo ativo: {'; '.join(divida_ativo[:2])}")
        elif pjs and not explicado:
            pontos += s.get("pj_polo_ativo", 0)
            motivos.append(f"PJ no polo ativo: {'; '.join(pjs[:3])}")
        if novos_no_polo_ativo:
            pontos += s.get("novo_nome_polo_ativo", 0)
            motivos.append(f"Nome novo no polo ativo: {'; '.join(novos_no_polo_ativo[:3])}")
        rec = [n for n in pjs if n in pjs_recorrentes]
        if rec:
            cfg = s.get("autor_pj_recorrente", {}) or {}
            pontos += cfg.get("peso", 0)
            motivos.append(f"PJ autora recorrente: {'; '.join(rec[:3])}")
        # FIDC/recuperadora no polo PASSIVO ao lado da ré (comum em bancos: a ré vendeu a dívida e o
        # consumidor processa os dois). Isso é cessão PELA ré, não do autor.
        divida_passivo = [n for n in (polo_passivo or []) if self.eh_compradora_divida(n)]
        if divida_passivo and not divida_ativo and not judiciais:
            pontos += s.get("cessionaria_no_polo_passivo", 0)
            categorias.append("Cessão da dívida pela ré")
            motivos.append(f"FIDC/recuperadora no polo passivo: {'; '.join(divida_passivo[:2])}")
        if movimento_datajud:
            pontos += s.get("movimento_datajud", 0)
            motivos.append(f"DataJud: {movimento_datajud}")

        categoria = ""
        if categorias:
            categoria = max(set(categorias), key=categorias.count)
        lim = self.limiares
        grupos_txt = {a.grupo for r in resultados_texto for a in r.achados if a.peso > 0}
        confirmacao = ("Cessão explícita" in grupos_txt) or bool(judiciais) or bool(divida_ativo)
        if pontos >= lim.get("fortissimo", 15) and confirmacao and not categorias:
            cls = "Indício fortíssimo"
        elif pontos >= lim.get("forte", 10):
            cls = "Indício forte"
        elif pontos >= lim.get("moderado", 5):
            cls = "Indício moderado"
        elif pontos >= lim.get("fraco", 1):
            cls = "Indício fraco"
        else:
            cls = "Sem indício"
        if categoria and cls == "Sem indício":
            cls = f"Sem indício ({categoria})"
        if categoria:
            motivos.append(f"Texto indica: {categoria} (pontos reduzidos)")
        if not motivos:
            motivos.append("Nenhum termo ou sinal de cessão")
        return ResultadoProcesso(round(pontos, 1), cls, categoria, termos, motivos, melhor_txt.melhor_trecho)
