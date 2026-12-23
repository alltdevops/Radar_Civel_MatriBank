"""Valor da condenação (última sentença/acórdão), critério de atualização e valor atualizado até hoje.

Tudo sai do texto das publicações do DJEN:
  - valor: danos morais e danos materiais fixados no dispositivo da sentença; o acórdão que majora,
    reduz ou fixa um novo valor substitui o da sentença ("majorada de R$ 2.000,00 para R$ 10.000,00" -> 10.000);
  - índice de correção: Tabela Prática do TJSP, IPCA, IPCA-15, IPCA-E, INPC, IGP-M ou SELIC, como escrito na decisão;
  - termo inicial da correção (arbitramento / Súmula 362, desembolso / Súmula 43, ajuizamento, citação, evento);
  - juros de mora (1% ao mês, taxa legal do art. 406 do CC, SELIC) e o termo inicial deles.

Atualização até hoje com as séries oficiais do Banco Central (SGS), guardadas no banco:
  - Tabela Prática do TJSP: INPC até ago/2024 e IPCA-15 a partir de set/2024 (Lei 14.905/2024);
  - juros de 1% ao mês até 29/08/2024 e taxa legal (Res. CMN 5.171/2024: máx[(1+Selic)/(1+IPCA-15) − 1; 0],
    acumulação simples) a partir de 30/08/2024 — salvo decisão posterior à lei que fixe outro critério;
  - SELIC, quando é o critério da decisão, já engloba correção e juros (soma simples das taxas mensais).
Quando a decisão não diz a data do termo inicial (citação, ajuizamento, evento, desembolso), usa-se a data
da primeira publicação do processo no DJEN e o resultado é marcado como "termo aproximado".
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request
from datetime import date, datetime, timedelta

from .texto import limpar_html, normalizar_preservando_posicoes

log = logging.getLogger(__name__)

SERIES = {"IPCA": 433, "INPC": 188, "IPCA-15": 7478, "IPCA-E": 10764, "IGP-M": 189, "SELIC": 4390}
URL_SGS = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{c}/dados?formato=json&dataInicial={i}&dataFinal={f}"
LEI_14905 = date(2024, 8, 30)
V = r"r\$\s?([\d.]{1,15},\d{2})"


def _num(s: str) -> float:
    return float(s.replace(".", "").replace(",", "."))


def _mes(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _prox_mes(m: str) -> str:
    y, mm = int(m[:4]), int(m[5:7])
    return f"{y + (mm == 12):04d}-{(mm % 12) + 1:02d}"


def _data(s: str) -> date | None:
    try:
        return date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def brl(v) -> str:
    if v is None or v == "":
        return ""
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


# --------------------------------------------------------------------------- séries do Banco Central
class Indices:
    """Variações mensais (%) das séries do SGS/BCB, guardadas na tabela `indices`."""

    def __init__(self, con):
        self.con = con
        con.execute("CREATE TABLE IF NOT EXISTS indices (serie TEXT, mes TEXT, valor REAL, PRIMARY KEY (serie, mes))")
        con.execute("CREATE TABLE IF NOT EXISTS indices_meta (serie TEXT PRIMARY KEY, atualizado TEXT)")
        con.commit()
        self._cache: dict[str, dict[str, float]] = {}

    def atualizar(self, forcar: bool = False, progresso=None) -> list[str]:
        """Baixa as séries do SGS (uma vez por dia). Devolve a lista de falhas (vazia se tudo certo)."""
        falhas = []
        hoje = date.today()
        for nome, cod in SERIES.items():
            r = self.con.execute("SELECT atualizado FROM indices_meta WHERE serie=?", (nome,)).fetchone()
            if r and not forcar and r[0] == hoje.isoformat():
                continue
            try:
                linhas = []
                for ini, fim in ((date(1995, 1, 1), date(2004, 12, 31)), (date(2005, 1, 1), date(2014, 12, 31)),
                                 (date(2015, 1, 1), hoje)):
                    url = URL_SGS.format(c=cod, i=ini.strftime("%d/%m/%Y"), f=fim.strftime("%d/%m/%Y"))
                    req = urllib.request.Request(url, headers={"User-Agent": "radar-cessao", "Accept": "application/json"})
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        for it in json.loads(resp.read().decode("utf-8")):
                            d, m, a = it["data"].split("/")
                            linhas.append((nome, f"{a}-{m}", float(it["valor"])))
                if not linhas:
                    raise RuntimeError("série vazia")
                self.con.executemany("INSERT OR REPLACE INTO indices VALUES (?,?,?)", linhas)
                self.con.execute("INSERT OR REPLACE INTO indices_meta VALUES (?,?)", (nome, hoje.isoformat()))
                self.con.commit()
                if progresso:
                    progresso(f"Índice {nome}: {len(linhas)} meses (até {max(x[1] for x in linhas)})")
            except Exception as e:  # noqa: BLE001
                falhas.append(f"{nome}: {e}")
                log.warning("Falha ao baixar a série %s do BCB: %s", nome, e)
        self._cache.clear()
        return falhas

    def serie(self, nome: str) -> dict[str, float]:
        if nome not in self._cache:
            self._cache[nome] = {m: v for m, v in self.con.execute("SELECT mes, valor FROM indices WHERE serie=?", (nome,))}
        return self._cache[nome]

    def disponivel(self) -> bool:
        return bool(self.serie("INPC")) and bool(self.serie("IPCA-15")) and bool(self.serie("SELIC"))

    def ultimo_mes(self, nome: str) -> str:
        s = self.serie(nome)
        return max(s) if s else ""

    def var(self, indice: str, mes: str) -> float | None:
        if indice == "TJSP":
            return self.serie("INPC").get(mes) if mes <= "2024-08" else self.serie("IPCA-15").get(mes)
        return self.serie(indice).get(mes)

    def fator(self, indice: str, d0: date, d1: date) -> tuple[float, str]:
        """Fator de correção de d0 até d1: produto (1 + variação) dos meses de d0 até o mês anterior a d1.
        Meses ainda não divulgados ficam de fora; devolve também o último mês usado."""
        f, m, fim, ult = 1.0, _mes(d0), _mes(d1), ""
        while m < fim:
            v = self.var(indice, m)
            if v is None:
                if m > (self.ultimo_mes("INPC" if indice == "TJSP" else indice) or "0"):
                    break  # ainda não divulgado
                v = 0.0
            f *= 1 + v / 100
            ult = m
            m = _prox_mes(m)
        return f, ult

    def taxa_legal(self, mes: str) -> float | None:
        """% ao mês (Res. CMN 5.171/2024): máx[(1+Selic m-1)/(1+IPCA-15 m-1) − 1; 0]."""
        y, mm = int(mes[:4]), int(mes[5:7])
        ant = f"{y - (mm == 1):04d}-{(mm - 2) % 12 + 1:02d}"
        s, i = self.serie("SELIC").get(ant), self.serie("IPCA-15").get(ant)
        if s is None or i is None:
            return None
        return max((1 + s / 100) / (1 + i / 100) - 1, 0) * 100

    def juros(self, regime: str, d0: date, d1: date, decisao: date | None) -> tuple[float, str]:
        """Juros simples (%) de d0 a d1. regime: '1%', '0,5%', 'taxa legal', 'selic'."""
        if d1 <= d0:
            return 0.0, ""
        total, d, partes = 0.0, d0, []
        fixo_apos_lei = regime in ("1%", "0,5%") and decisao is not None and decisao >= LEI_14905
        while d < d1:
            fim_mes = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
            ate = min(fim_mes, d1)
            dias, dias_mes = (ate - d).days, (fim_mes - date(d.year, d.month, 1)).days
            m = _mes(d)
            if regime == "selic":
                t = self.serie("SELIC").get(m)
                if t is None:
                    break
                total += t * dias / dias_mes
            elif regime in ("1%", "0,5%") and (d < LEI_14905 or fixo_apos_lei):
                total += (1.0 if regime == "1%" else 0.5) * dias / 30 if dias < dias_mes else (1.0 if regime == "1%" else 0.5)
            else:  # taxa legal (e regime legal a partir de 30/08/2024)
                if d < LEI_14905:  # antes da lei, o regime legal era 1% ao mês
                    total += 1.0 * dias / 30 if dias < dias_mes else 1.0
                else:
                    t = self.taxa_legal(m)
                    if t is None:
                        break
                    total += t * dias / dias_mes
            d = ate
        if regime in ("1%", "0,5%") and d0 < LEI_14905 <= d1 and not fixo_apos_lei:
            partes.append(f"{regime} a.m. até 29/08/2024 e taxa legal depois (Lei 14.905/2024)")
        return total, "; ".join(partes)


# --------------------------------------------------------------------------- leitura da decisão
RX_DISPOSITIVO = re.compile(r"ante o exposto|diante do exposto|isto posto|pelo exposto|posto isso|em face do exposto|"
                            r"do exposto|dispositivo|pelo meu voto|meu voto e|julgo (?:parcialmente |totalmente )?procedente|"
                            r"dou (?:parcial )?provimento|nego provimento|negaram provimento|deram (?:parcial )?provimento")
RX_FORA = re.compile(r"honorari|multa|astreint|custas|valor da causa|valor atribuido|limitad|limite|diaria|por dia|teto|preparo|"
                     r"salario|alcada|por desconto|parcela|prestacao|mensalidade|tarifa|cobranca de|fatura|debito de|"
                     r"contratado no valor|emprestimo no valor|no importe mensal|capital social")
RX_CIT = re.compile(r"\((?:tjsp|tj\w{2}|stj|stf)\b|apelacao civel n?|relator|rel\.|j\.\s*\d|data de julgamento|resp\s")
RX_MORAL = re.compile(r"mora(?:l|is)\b|extrapatrimonia|compensacao por dano")
RX_MATERIAL = re.compile(r"materia(?:l|is)\b|restitui|devolu|repeti|ressarci|reembols|lucros cessantes|pensao")
RX_EM_DOBRO = re.compile(r"(?:restituicao|devolucao|repeticao)\s+(?:\w+\s+){0,4}?em dobro|em dobro\s+(?:os|dos|as|das)\s+valores")
RX_PARA = re.compile(r"\s*(?:\([^)]{0,80}\)\s*)?para\s+(?:a\s+quantia\s+de\s+|o\s+valor\s+de\s+|o\s+importe\s+de\s+)?r\$\s?([\d.]{1,15},\d{2})")

INDICES = [  # (regex, índice interno, rótulo)
    (r"tabela pratica|tabela do (?:e\.?\s*)?(?:tj|tribunal)|indices? (?:do|da) (?:e\.?\s*)?(?:tjsp|tribunal de justica)", "TJSP",
     "Tabela Prática do TJSP"),
    (r"ipca-?\s?e\b", "IPCA-E", "IPCA-E"),
    (r"ipca-?\s?15\b", "IPCA-15", "IPCA-15"),
    (r"\bipca\b|art\.? ?389|lei (?:n[ºo.]* ?)?14\.?905", "IPCA", "IPCA"),
    (r"\binpc\b", "INPC", "INPC"),
    (r"igp-?m\b", "IGP-M", "IGP-M"),
    (r"\bselic\b", "SELIC", "SELIC"),
]
TERMOS = [  # (regex, termo)
    (r"sumula 362|a partir (?:d[ao]|desta|deste)\s+(?:presente\s+)?(?:data|sentenca|arbitramento|acordao|julgamento|publicacao|decisao)|"
     r"desde (?:o|a) (?:arbitramento|sentenca|presente)|da data (?:do|da) (?:arbitramento|sentenca|julgamento)|desta data", "arbitramento"),
    (r"sumula 43|desembolso|(?:de )?cada (?:desconto|pagamento|cobranca)|efetivo prejuizo|data do pagamento|data dos descontos", "desembolso"),
    (r"ajuizamento|propositura|distribuicao", "ajuizamento"),
    (r"sumula 54|evento danoso|data do fato|do ilicito", "evento"),
    (r"citacao", "citacao"),
    (r"transito em julgado", "transito"),
]


def _janela(t: str, a: int, b: int) -> str:
    return t[max(0, a):max(0, b)]


def _termo(trecho: str, alvo: str) -> str:
    """Termo inicial mencionado perto da palavra 'correção'/'juros' (alvo)."""
    for m in re.finditer(alvo, trecho):
        jan = trecho[m.start():m.start() + 220]
        for rx, nome in TERMOS:
            if re.search(rx, jan):
                return nome
    return ""


def ler_decisao(texto_html: str) -> dict:
    """Valores e critérios de UMA decisão (sentença ou acórdão). {} se não houver valor de condenação."""
    orig = limpar_html(texto_html or "")
    t = normalizar_preservando_posicoes(orig)
    t = re.sub(r"\b(fls?|n[º°o]|arts?|inc|p[áa]g|item|cl)\.", lambda m: m.group(0)[:-1] + " ", t)
    ini = 0
    ms = list(RX_DISPOSITIVO.finditer(t))
    if ms:
        ini = ms[0].start() if len(t) - ms[0].start() < 6000 else ms[-1].start()
    reg = t[ini:]
    moral, mat, trecho_m, trecho_mt, por_autor = None, None, "", "", False
    for m in re.finditer(V, reg):
        v = _num(m.group(1))
        if v < 100 or v > 5e7:
            continue
        pre, pos = _janela(reg, m.start() - 160, m.start()), reg[m.end():m.end() + 120]
        if RX_FORA.search(pre[-70:]) or RX_FORA.search(pos[:45]) or RX_CIT.search(pos[:220]):
            continue
        mp = RX_PARA.match(reg, m.end())
        if mp:  # "de R$ X para R$ Y": vale Y
            v = _num(mp.group(1))
        ctx = pre[-130:] + " " + pos[:90]
        a, b = ini + max(0, m.start() - 220), ini + m.end() + 160
        reajuste = bool(mp) or bool(re.search(r"majora|reduz|eleva|minora|quantum|indenizatori", pre[-90:]))
        if RX_MORAL.search(ctx) and not RX_MATERIAL.search(pre[-40:]) or (reajuste and not RX_MATERIAL.search(pre[-50:])):
            moral, trecho_m = v, orig[a:b]
            por_autor = bool(re.search(r"para cada|cada um d|por autor|por passageiro|a cada", pos[:90] + pre[-40:]))
        elif RX_MATERIAL.search(ctx):
            mat, trecho_mt = v, orig[a:b]
    if moral is None and mat is None:
        return {}
    idx, rot = "", ""
    for rx, nome, rotulo in INDICES:
        mm = re.search(r"(?:corrig|correc|atualiza)[^.;]{0,200}?(?:" + rx + ")|(?:" + rx + ")[^.;]{0,80}?(?:corrig|correc)", reg)
        if mm:
            idx, rot = nome, rotulo
            break
    if not idx and re.search(r"\bselic\b", reg):
        idx, rot = "SELIC", "SELIC"
    juros = ""
    if re.search(r"\b1\s?% (?:ao mes|a\.?\s?m\.?)|um por cento ao mes|12\s?% ao ano", reg):
        juros = "1%"
    elif re.search(r"0,5\s?% (?:ao mes|a\.?\s?m\.?)|meio por cento", reg):
        juros = "0,5%"
    elif re.search(r"taxa legal|art\.? ?406|selic[^.;]{0,80}?(?:deduz|subtrai|menos|descont|sem o componente)|lei (?:n[ºo.]* ?)?14\.?905[^.;]{0,60}juros", reg):
        juros = "taxa legal"
    elif idx == "SELIC" or re.search(r"juros[^.;]{0,60}\bselic\b", reg):
        juros = "selic"
    elif re.search(r"juros (?:de mora|moratorios|legais)", reg):
        juros = "legal"
    tc = _termo(reg, r"corrig|correc|atualiza")
    tj = _termo(reg, r"juros")
    return {"moral": moral, "material": mat, "em_dobro": bool(RX_EM_DOBRO.search(reg)) and mat is None, "por_autor": por_autor,
            "indice": idx, "indice_rotulo": rot, "juros": juros, "termo_correcao": tc, "termo_juros": tj,
            "trecho": (trecho_m or trecho_mt).strip()}


def condenacao_do_processo(decisoes: list[dict]) -> dict:
    """decisoes: [{'data','tipo' ('Sentença'/'Acórdão'),'texto','link'}] em ordem cronológica.
    O acórdão substitui o componente que ele fixa de novo; o resto vem da sentença."""
    atual: dict = {}
    origem = {}
    for d in decisoes:
        r = ler_decisao(d.get("texto", ""))
        if not r:
            continue
        for k in ("moral", "material"):
            if r.get(k) is not None:
                atual[k] = r[k]
                origem[k] = d
        for k in ("indice", "indice_rotulo", "juros", "termo_correcao", "termo_juros"):
            if r.get(k):
                atual[k] = r[k]
        atual["em_dobro"] = atual.get("em_dobro", False) or r["em_dobro"]
        if r.get("moral") is not None:
            atual["por_autor"] = r["por_autor"]
        atual["trecho"], atual["ultima"] = r["trecho"], d
    if not atual or (atual.get("moral") is None and atual.get("material") is None):
        return {}
    atual["origem"] = origem
    return atual


def atualizar_valor(c: dict, ind: Indices | None, primeira_pub: date | None, hoje: date | None = None) -> dict:
    """Valor atualizado até hoje pelo critério da decisão. Devolve campos prontos para gravar."""
    hoje = hoje or date.today()
    ult = c["ultima"]
    dt_dec = _data(ult.get("data"))
    out = {"valor_condenacao": round((c.get("moral") or 0) + (c.get("material") or 0), 2),
           "valor_morais": c.get("moral"), "valor_materiais": c.get("material"),
           "base_valor": ult.get("tipo", ""), "data_valor": ult.get("data", "")[:10], "link_valor": ult.get("link", ""),
           "trecho_valor": c.get("trecho", "")[:900],
           "indice": c.get("indice_rotulo") or "", "juros": "", "termo_correcao": "", "termo_juros": "",
           "valor_atualizado": None, "data_atualizacao": "", "obs_valor": ""}
    obs = []
    if c.get("em_dobro"):
        obs.append("há devolução em dobro sem valor fixado na decisão (não incluída)")
    if c.get("por_autor"):
        obs.append("danos morais fixados por autor: o valor é de UM autor (multiplique pelo número de autores)")
    if c.get("juros") == "selic" and c.get("indice") not in ("", "SELIC"):
        obs.append(f"a decisão manda corrigir pelo {c.get('indice_rotulo')} e acrescer a SELIC: aplicado como escrito")
    if not out["indice"]:
        out["indice"] = "Não indicado na decisão — usada a Tabela Prática do TJSP"
    if not ind or not ind.disponivel():
        out["obs_valor"] = "; ".join(obs + ["índices do Banco Central indisponíveis: valor não atualizado"])
        return out

    def data_termo(termo: str, comp: str) -> tuple[date | None, str]:
        dorig = c["origem"].get(comp, ult)
        d_arb = _data(dorig.get("data"))
        if termo in ("arbitramento", "") and comp == "moral":
            return d_arb, "arbitramento (data da publicação da decisão que fixou o valor)" + ("" if termo else " — Súmula 362, não indicado")
        if termo == "transito":
            return None, "trânsito em julgado"
        if primeira_pub:
            nome = {"citacao": "citação", "ajuizamento": "ajuizamento", "evento": "evento danoso", "desembolso": "desembolso",
                    "arbitramento": "arbitramento", "": "não indicado"}.get(termo, termo)
            return primeira_pub, f"{nome} — aproximado pela 1ª publicação do processo no DJEN"
        return d_arb, "aproximado pela data da decisão"

    idx = c.get("indice") or "TJSP"
    regime = c.get("juros") or "legal"
    if regime == "legal":
        regime_txt = "juros legais: 1% a.m. até 29/08/2024 e taxa legal depois (Lei 14.905/2024)"
    else:
        regime_txt = {"1%": "1% ao mês", "0,5%": "0,5% ao mês", "taxa legal": "taxa legal (art. 406 do CC)",
                      "selic": "SELIC (já inclui a correção)"}[regime]
    total, ult_mes, termos_c, termos_j = 0.0, "", [], []
    for comp in ("moral", "material"):
        p = c.get(comp)
        if p is None:
            continue
        tc = c.get("termo_correcao") or ("arbitramento" if comp == "moral" else "desembolso")
        tj = c.get("termo_juros") or "citacao"
        d_c, txt_c = data_termo(tc, comp)
        d_j, txt_j = data_termo(tj, comp)
        if d_c is None or d_j is None:
            obs.append(f"termo inicial no trânsito em julgado ({comp}): sem data no DJEN, não atualizado")
            continue
        if regime == "selic" or idx == "SELIC":
            j, _ = ind.juros("selic", min(d_c, d_j), hoje, dt_dec)
            v = p * (1 + j / 100)
            ult_mes = ind.ultimo_mes("SELIC")
        else:
            f, um = ind.fator(idx, d_c, hoje)
            reg = "taxa legal" if regime == "taxa legal" else ("1%" if regime == "legal" else regime)
            j, nota = ind.juros(reg, d_j, hoje, dt_dec)
            v = p * f * (1 + j / 100)
            ult_mes = max(ult_mes, um)
            if nota and nota not in obs:
                obs.append(nota)
        total += v
        termos_c.append(f"{'morais' if comp == 'moral' else 'materiais'}: {txt_c} ({d_c.strftime('%d/%m/%Y')})")
        termos_j.append(f"{'morais' if comp == 'moral' else 'materiais'}: {txt_j} ({d_j.strftime('%d/%m/%Y')})")
    out.update(juros=regime_txt, termo_correcao="; ".join(termos_c), termo_juros="; ".join(termos_j),
               valor_atualizado=round(total, 2) if total else None, data_atualizacao=hoje.isoformat(),
               obs_valor="; ".join(obs + ([f"índices disponíveis até {ult_mes[5:]}/{ult_mes[:4]}"] if ult_mes else [])))
    return out


# ---------------------------------------------------------------------------
# Valor quando a sentença/acórdão não traz o valor (0.9.8.2)
# Ordem: 1 cumprimento de sentença · 2 levantamento/pagamento · 3 acordo homologado ·
#        4 valor em outra decisão publicada · 5 valor da causa (DJEN ou consulta pública do TJSP)
# ---------------------------------------------------------------------------
_FORA_ALT = re.compile(r"honorari|custas|multa|astreint|perit|pericia|sucumb|preparo|valor da causa|valor atribuido|"
                       r"garantia do juizo|bloque|penhora de ate|limite|teto|por dia|diaria")
RX_CUMPR = [re.compile(p) for p in (
    r"intime-se\s+(?:a|o|as|os)\s+(?:parte\s+)?(?:executad|devedor|re\b|reu\b|requerid|impugnante)[^.;]{0,220}?pag(?:ar|amento)[^.;]{0,160}?" + V,
    r"(?:pagar|pagamento\s+d[ao])\s+(?:o\s+)?(?:debito|valor|quantia|importe|credito)[^.;]{0,120}?" + V + r"[^.;]{0,120}(?:523|quinze\s+dias|15\s+dias)",
    r"homolog\w*\s+(?:os\s+)?(?:calculos?|conta|planilha)[^.;]{0,200}?" + V,
    r"(?:credito|debito)\s+(?:exequendo|atualizado|remanescente|em execucao)[^.;]{0,60}?" + V,
    r"(?:fixo|fixar|fixando)\s+o\s+(?:valor\s+da\s+execucao|credito|debito|valor\s+devido)[^.;]{0,80}?" + V,
    r"(?:acolho|rejeito|julgo\s+(?:im)?procedente)\s+(?:parcialmente\s+)?a\s+impugnacao[^.;]{0,260}?" + V,
    r"(?:valor|quantia)\s+(?:exequend[oa]|executad[oa]|do\s+debito|devid[oa])\s+(?:de|em)\s+" + V,
)]
RX_LEVANT = [re.compile(p) for p in (
    r"(?:mandado\s+de\s+levantamento|\bmle\b|alvara|ordem\s+de\s+transferencia|transferencia\s+eletronica|levantamento\s+d[ao])[^.;]{0,160}?" + V,
    r"(?:deposit\w+|pagou|pagamento\s+voluntario|comprovou\s+o\s+pagamento)[^.;]{0,100}?" + V,
)]
RX_ACORDO = [re.compile(p) for p in (
    r"homolog\w*[^.;]{0,60}?\bacordo\b[^.;]{0,260}?" + V,
    r"\bacordo\b(?!\s+com\b)[^.;]{0,160}?(?:no\s+valor|importe|quantia|montante|total)\s+de\s+" + V,
)]
RX_CAUSA = re.compile(r"valor\s+da\s+(?:causa|acao)\s*:?\s*" + V)
ROTULO_ORIGEM = {"condenacao": "Condenação (sentença/acórdão)", "cumprimento": "Cumprimento de sentença",
                 "levantamento": "Levantamento/pagamento", "acordo": "Acordo homologado",
                 "outra_decisao": "Valor em outra decisão publicada", "causa": "Valor da causa"}


def _achar(rxs, t: str, orig: str):
    for rx in rxs:
        for m in rx.finditer(t):
            v = _num(m.group(1))
            if v < 100 or v > 5e7:
                continue
            ctx = t[max(0, m.start(1) - 70):m.start(1)]
            if _FORA_ALT.search(ctx) and not re.search(r"acordo|levantamento|alvara|mle", ctx[-40:]):
                continue
            pos = t[m.end(1):m.end(1) + 90]
            if re.search(r"garantia do juizo|garantir o juizo|em garantia|honorari|a titulo de multa|de custas", pos[:60]):
                continue
            if re.search(r"indefiro|nao conheco|pleitea|pretende|requer|pedido de", t[max(0, m.start() - 120):m.start(1)]):
                continue
            if v > 1e6 or re.search(r"recuperacao judicial|recebiveis|credenciador|administrador judicial",
                                    t[max(0, m.start(1) - 400):m.end(1) + 200]):
                continue
            if re.search(r"\b537\b|astreint|multa cominatoria|multa diaria|multa por descumprimento",
                         t[max(0, m.start(1) - 250):m.end(1) + 250]):
                continue
            return v, orig[max(0, m.start() - 160):m.end() + 160]
    return None


def valor_alternativo(ps: list[dict]) -> dict | None:
    """Procura nas publicações do processo um valor de cumprimento, levantamento, acordo ou outra decisão."""
    pubs = []
    for p in ps:
        orig = limpar_html(p.get("texto") or "")
        pubs.append((p.get("data") or "", normalizar_preservando_posicoes(orig), orig, p.get("link") or ""))
    pubs.sort(key=lambda x: x[0], reverse=True)          # mais recente primeiro
    for origem, rxs in (("cumprimento", RX_CUMPR), ("levantamento", RX_LEVANT), ("acordo", RX_ACORDO)):
        achados = []
        for data, t, orig, link in pubs:
            r = _achar(rxs, t, orig)
            if r:
                achados.append({"origem": origem, "valor": r[0], "data": data[:10], "link": link, "trecho": r[1]})
        if achados:
            if origem == "levantamento":                     # levantamentos podem ser parciais: o maior valor
                a = max(achados, key=lambda x: x["valor"])
                if len({x["valor"] for x in achados}) > 1:
                    a["obs"] = "há mais de um levantamento/depósito; usado o maior"
                return a
            return achados[0]
    for data, t, orig, link in pubs:                         # valor de condenação em outra decisão
        r = ler_decisao(orig)
        tr = normalizar_preservando_posicoes(r.get("trecho", "")) if r else ""
        if r and (r.get("moral") is not None or r.get("material") is not None) and "conden" in tr \
                and not re.search(r"indefiro|indeferido|pleitea|pretende", tr):
            return {"origem": "outra_decisao", "valor": (r.get("moral") or 0) + (r.get("material") or 0), "data": data[:10],
                    "link": link, "trecho": r.get("trecho", ""), "decisao": r}
    return None


def valor_causa_djen(ps: list[dict]) -> dict | None:
    for p in sorted(ps, key=lambda p: p.get("data") or ""):
        orig = limpar_html(p.get("texto") or "")
        t = normalizar_preservando_posicoes(orig)
        m = RX_CAUSA.search(t)
        if m and _num(m.group(1)) >= 1:
            return {"origem": "causa", "valor": _num(m.group(1)), "data": (p.get("data") or "")[:10],
                    "link": p.get("link") or "", "trecho": orig[max(0, m.start() - 120):m.end() + 60], "fonte": "DJEN"}
    return None


class ValorCausaTJSP:
    """Valor da ação na consulta pública do e-SAJ (1º grau, sem login). Resultado guardado em cache."""
    URL = ("https://esaj.tjsp.jus.br/cpopg/search.do?conversationId=&cbPesquisa=NUMPROC&numeroDigitoAnoUnificado={a}"
           "&foroNumeroUnificado={f}&dadosConsulta.valorConsultaNuUnificado={n}&dadosConsulta.valorConsultaNuUnificado=UNIFICADO"
           "&dadosConsulta.valorConsulta=&dadosConsulta.tipoNuProcesso=UNIFICADO")

    def __init__(self, con, pausa: float = 1.5):
        self.con, self.pausa, self.falhas_seguidas = con, pausa, 0
        con.execute("CREATE TABLE IF NOT EXISTS valor_causa (numero_processo TEXT PRIMARY KEY, valor REAL, consultado TEXT, situacao TEXT)")
        con.commit()

    def obter(self, numero: str) -> float | None:
        d = re.sub(r"\D", "", numero)
        if len(d) != 20 or d[13:16] != "826":
            return None
        r = self.con.execute("SELECT valor, situacao FROM valor_causa WHERE numero_processo=?", (d,)).fetchone()
        if r:
            return r[0]
        if self.falhas_seguidas >= 5:                       # site fora do ar ou bloqueando: não insiste
            return None
        import time
        n = f"{d[:7]}-{d[7:9]}.{d[9:13]}.8.26.{d[16:]}"
        url = self.URL.format(a=n[:15], f=d[16:], n=n)
        try:
            time.sleep(self.pausa)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0"})
            html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            self.falhas_seguidas += 1
            log.info("consulta pública TJSP falhou para %s: %s", n, e)
            return None
        self.falhas_seguidas = 0
        if "listagemDeProcessos" in html and 'id="valorAcaoProcesso"' not in html:
            m = re.search(r'href="(/cpopg/show\.do\?processo\.codigo=[^"]+)"', html)
            if m:
                try:
                    time.sleep(self.pausa)
                    req = urllib.request.Request("https://esaj.tjsp.jus.br" + m.group(1).replace("&amp;", "&"),
                                                 headers={"User-Agent": "Mozilla/5.0"})
                    html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    return None
        m = re.search(r'id="valorAcaoProcesso"[^>]*>\s*R\$\s*([\d.]+,\d{2})', html)
        valor = _num(m.group(1)) if m else None
        sit = "ok" if m else ("sem valor" if 'id="classeProcesso"' in html else "não encontrado")
        self.con.execute("INSERT OR REPLACE INTO valor_causa VALUES (?,?,?,?)", (d, valor, date.today().isoformat(), sit))
        self.con.commit()
        return valor


def atualizar_alternativo(a: dict, c_ref: dict | None, ind: Indices | None, primeira_pub: date | None,
                          hoje: date | None = None) -> dict:
    """Atualiza um valor que não veio do dispositivo da sentença/acórdão.
    - cumprimento: correção pelo índice da decisão (ou Tabela Prática TJSP) + juros, desde a publicação;
    - levantamento e acordo: valor já pago/fixado, sem atualização;
    - outra decisão: mesmo critério da condenação;
    - valor da causa: só correção monetária (Tabela Prática TJSP) desde a 1ª publicação, sem juros."""
    hoje = hoje or date.today()
    origem = a["origem"]
    if origem == "outra_decisao":
        dec = dict(a["decisao"])
        d = {"data": a["data"], "tipo": "Decisão", "link": a["link"], "texto": ""}
        dec.update(ultima=d, origem={"moral": d, "material": d}, trecho=a["trecho"])
        out = atualizar_valor(dec, ind, primeira_pub, hoje)
        out["origem_valor"] = ROTULO_ORIGEM[origem]
        return out
    out = {"valor_condenacao": round(a["valor"], 2), "valor_morais": None, "valor_materiais": None,
           "base_valor": ROTULO_ORIGEM[origem], "data_valor": a["data"], "link_valor": a.get("link", ""),
           "trecho_valor": (a.get("trecho") or "")[:900], "indice": "", "juros": "", "termo_correcao": "",
           "termo_juros": "", "valor_atualizado": None, "data_atualizacao": "", "obs_valor": "",
           "origem_valor": ROTULO_ORIGEM[origem] + (f" ({a['fonte']})" if a.get("fonte") else "")}
    obs = [a["obs"]] if a.get("obs") else []
    if origem in ("levantamento", "acordo"):
        out.update(valor_atualizado=round(a["valor"], 2), data_atualizacao=hoje.isoformat(), indice="—",
                   juros="—", obs_valor="; ".join(obs + ["valor já pago/acordado: não atualizado"]))
        return out
    if not ind or not ind.disponivel():
        out["obs_valor"] = "; ".join(obs + ["índices do Banco Central indisponíveis: valor não atualizado"])
        return out
    if origem == "causa":
        d0 = primeira_pub or _data(a["data"])
        if not d0:
            out["obs_valor"] = "sem data para atualizar"
            return out
        f, um = ind.fator("TJSP", d0, hoje)
        out.update(indice="Tabela Prática do TJSP (só correção, sem juros)", juros="—",
                   termo_correcao=f"ajuizamento — aproximado pela 1ª publicação no DJEN ({d0.strftime('%d/%m/%Y')})",
                   valor_atualizado=round(a["valor"] * f, 2), data_atualizacao=hoje.isoformat(),
                   obs_valor="; ".join(obs + ["valor PEDIDO pelo autor, não é condenação — usado por falta de valor nas decisões",
                                              f"índices disponíveis até {um[5:]}/{um[:4]}"]))
        return out
    # cumprimento
    d0 = _data(a["data"])
    idx = (c_ref or {}).get("indice") or "TJSP"
    rot = (c_ref or {}).get("indice_rotulo") or "Tabela Prática do TJSP (índice da decisão não identificado)"
    regime = (c_ref or {}).get("juros") or "legal"
    if idx == "SELIC" or regime == "selic":
        j, _ = ind.juros("selic", d0, hoje, d0)
        v, um, jtxt = a["valor"] * (1 + j / 100), ind.ultimo_mes("SELIC"), "SELIC (inclui a correção)"
    else:
        f, um = ind.fator(idx, d0, hoje)
        reg = "taxa legal" if regime == "taxa legal" else ("1%" if regime == "legal" else regime)
        dt_dec = None if regime == "legal" else _data(((c_ref or {}).get("ultima") or {}).get("data"))
        j, nota = ind.juros(reg, d0, hoje, dt_dec)
        v, jtxt = a["valor"] * f * (1 + j / 100), ("juros legais: 1% a.m. até 29/08/2024 e taxa legal depois" if regime == "legal" else {"1%": "1% ao mês", "0,5%": "0,5% ao mês"}.get(reg, "taxa legal"))
        if nota:
            obs.append(nota)
    out.update(indice=rot, juros=jtxt, termo_correcao=f"data da publicação do valor ({d0.strftime('%d/%m/%Y')})",
               termo_juros=f"data da publicação do valor ({d0.strftime('%d/%m/%Y')})", valor_atualizado=round(v, 2),
               data_atualizacao=hoje.isoformat(),
               obs_valor="; ".join(obs + ["valor do cumprimento já vinha atualizado até a publicação",
                                          f"índices disponíveis até {um[5:]}/{um[:4]}"]))
    return out
