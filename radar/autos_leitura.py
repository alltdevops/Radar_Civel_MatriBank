"""Lê o PDF dos autos baixado (e-SAJ/eproc): peças, CPF do autor, advogado do autor (OAB), sentença/acórdão,
certidão de trânsito e classe do cumprimento. Cada achado traz a peça e a página de onde saiu."""
from __future__ import annotations

import re
import shutil
import sys
from datetime import date, datetime
from pathlib import Path

from .texto import limpar_html, normalizar
from .texto import normalizar_preservando_posicoes as normalizar_pos

RX_CPF = re.compile(r"(?<!\d)(\d{3}\.?\d{3}\.?\d{3}-?\d{2})(?!\d)")
RX_OAB = re.compile(r"OAB\s*[/\-:]?\s*(?:n[ºo°.]*\s*)?([A-Z]{2})?\s*[/\-:]?\s*([\d]{1,3}\.?\d{3})\s*[-/]?\s*([A-Z]{2})?", re.I)
RX_PRINCIPAL = re.compile(r"(?:processo|autos)\s+principal\D{0,40}(\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4})", re.I)
RX_DATA_EXT = re.compile(r"(\d{1,2})\s+de\s+(janeiro|fevereiro|mar[çc]o|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)\s+de\s+(\d{4})", re.I)
MESES = {m: i for i, m in enumerate(["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
                                    "novembro", "dezembro"], 1)}

TIPOS = [
    ("petição do cumprimento", r"cumprimento|execu[çc][ãa]o\s+(?:definitiva|provis)|^cumpr"),
    ("acórdão", r"ac[óo]rd[ãa]o|vistos,?\s+relatados"),
    ("sentença", r"senten[çc]a|julgo\s+(?:im)?procedente"),
    ("petição inicial", r"peti[çc][ãa]o\s+inicial|^inic\d*|^inicial"),
    ("procuração", r"procura[çc][ãa]o|^proc\d*|substabel"),
    ("certidão", r"certid[ãa]o|^cert\d*|tr[âa]nsito"),
    ("documento pessoal", r"documento.{0,12}(?:pessoal|identidade)|^rg\b|^cpf|^cnh|identifica[çc][ãa]o"),
    ("contestação", r"contesta[çc][ãa]o|^cont\d*"),
    ("decisão", r"decis[ãa]o|despacho|^desp\d*|^dec\d*"),
]


def texto_pdf(caminho: Path, ocr: bool = True, max_ocr: int = 60) -> list[str]:
    """Texto por página; páginas sem texto (digitalizadas) passam por OCR se o Tesseract estiver instalado."""
    from pypdf import PdfReader
    paginas = []
    for pg in PdfReader(str(caminho)).pages:
        try:
            paginas.append(pg.extract_text() or "")
        except Exception:  # noqa: BLE001
            paginas.append("")
    if ocr and shutil.which("tesseract"):
        vazias = [i for i, t in enumerate(paginas) if len(t.strip()) < 40][:max_ocr]
        if vazias:
            try:
                import pypdfium2 as pdfium
                import pytesseract
                doc = pdfium.PdfDocument(str(caminho))
                for i in vazias:
                    paginas[i] = pytesseract.image_to_string(doc[i].render(scale=2).to_pil(), lang="por")
            except Exception:  # noqa: BLE001 — OCR é opcional
                pass
    return paginas


def cpf_valido(s: str) -> bool:
    d = re.sub(r"\D", "", s)
    if len(d) != 11 or len(set(d)) == 1:
        return False
    for n in (9, 10):
        soma = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        if (soma * 10 % 11) % 10 != int(d[n]):
            return False
    return True


def fmt_cpf(s: str) -> str:
    d = re.sub(r"\D", "", s)
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"


RX_DISPOSITIVO = re.compile(r"\bjulgo\b|\bcondeno\b|dispositivo|isto posto|ante o exposto|\bacordam\b|nego provimento|dou provimento", re.I)


def tipo_peca(titulo: str, texto: str) -> str:
    t = normalizar(titulo)
    for nome, rx in TIPOS:
        if re.search(rx, t, re.I):
            if nome in ("sentença", "acórdão") and not RX_DISPOSITIVO.search(normalizar(texto)):
                continue   # título diz sentença, mas o texto não decide nada (ex.: petição que cita a sentença)
            return nome
    c = normalizar(texto[:700])
    if re.search(r"certifico.{0,200}transit|certidao de transito", c):
        return "certidão"
    if re.search(r"\bsentenca\b", c[:200]) or "julgo procedente" in c or "julgo improcedente" in c:
        return "sentença"
    if re.search(r"\bacordao\b|vistos, relatados", c[:300]):
        return "acórdão"
    if re.search(r"procuracao|outorgante", c[:400]):
        return "procuração"
    if re.search(r"excelentissim", c[:900]) and re.search(r"cumprimento de sentenca|execucao", c[:2500]):
        return "petição do cumprimento"
    if re.search(r"vem.{0,40}propor|acao de indeniz|acao indeniz", c[:2500]):
        return "petição inicial"
    return "outra"


def pecas(paginas: list[str], indice: list[dict] | None) -> list[dict]:
    """Une o índice de peças (título + intervalo de páginas do PDF) ao texto de cada uma."""
    out = []
    if indice:
        for k, p in enumerate(indice):
            ini, fim = int(p.get("pag_ini") or 0), int(p.get("pag_fim") or 0)
            if ini < 1 or fim < ini or ini > len(paginas):
                continue
            sub = paginas[ini - 1:min(fim, len(paginas))]
            txt = "\n".join(sub)
            cum, acc = [], 0
            for t_ in sub:
                cum.append(acc)
                acc += len(t_) + 1
            out.append({"_cum": cum, "ordem": k, "titulo": p.get("titulo", ""), "pag_ini": ini, "pag_fim": fim, "fls": p.get("fls_ini"), "texto": txt,
                        "tipo": tipo_peca(p.get("titulo", ""), txt)})
    if not out and paginas:  # sem índice: trata o arquivo todo como uma peça única e procura os blocos pelo texto
        cum, acc = [], 0
        for t_ in paginas:
            cum.append(acc)
            acc += len(t_) + 1
        out.append({"_cum": cum, "ordem": 0, "titulo": "autos", "pag_ini": 1, "pag_fim": len(paginas), "fls": None, "texto": "\n".join(paginas), "tipo": "outra"})
    return out


def _data_do_texto(t: str) -> str:
    """Data (AAAA-MM-DD) da última data por extenso no texto da decisão (a da assinatura costuma ser a última)."""
    ms = list(RX_DATA_EXT.finditer(normalizar(t)))
    for m in reversed(ms):
        mes = MESES.get(m.group(2).replace("ç", "c"))
        if mes:
            try:
                return date(int(m.group(3)), mes, int(m.group(1))).isoformat()
            except ValueError:
                continue
    return ""


def _data_br(s: str):
    try:
        return datetime.strptime(s.strip()[:10], "%d/%m/%Y").date()
    except (ValueError, AttributeError):
        return None


def _encerramento(central_raiz: str | None):
    if central_raiz and central_raiz not in sys.path:
        sys.path.insert(0, central_raiz)
    from autoshub.processamento import encerramento
    return encerramento


def pagina_em(p: dict, pos: int) -> int:
    """Página (do PDF) onde está o caractere `pos` do texto da peça."""
    cum = p.get("_cum") or [0]
    n = 0
    for i, c in enumerate(cum):
        if c <= pos:
            n = i
        else:
            break
    return p["pag_ini"] + n


def _tokens_nome(nome: str) -> list[str]:
    ign = {"de", "da", "do", "das", "dos", "e"}
    return [w for w in normalizar(nome).split() if w not in ign and len(w) > 1]


def _nome_perto(norm_txt: str, pos: int, nome: str, antes: int = 300, depois: int = 80) -> bool:
    tk = _tokens_nome(nome)
    if len(tk) < 2:
        return False
    jan = norm_txt[max(0, pos - antes):pos + depois]
    return all(w in jan for w in (tk[0], tk[-1]))


def cpfs_do_autor(ps: list[dict], autores: list[str], reus: list[str] | None = None) -> list[dict]:
    """CPF válido que aparece com o nome do AUTOR logo antes (ou logo depois). Sem o nome do autor perto, o CPF é descartado
    (os autos têm CPF de advogados, testemunhas, terceiros). Procura em todas as peças, começando pela inicial e pela procuração."""
    if not autores:
        return []
    ordem = {"petição inicial": 0, "petição do cumprimento": 0, "procuração": 1, "documento pessoal": 2}
    achados, vistos = [], set()
    for p in sorted(ps, key=lambda x: (ordem.get(x["tipo"], 3), x["ordem"])):
        if p["tipo"] in ("sentença", "acórdão", "decisão", "certidão"):
            continue
        t = p["texto"]
        if not RX_CPF.search(t):
            continue
        nt = normalizar_pos(t)
        for m in RX_CPF.finditer(t):
            if not cpf_valido(m.group(1)):
                continue
            c = fmt_cpf(m.group(1))
            if c in vistos:
                continue
            nome = next((a for a in autores if _nome_perto(nt, m.start(), a)), "")
            if not nome:
                continue
            if reus and any(_nome_perto(nt, m.start(), r, 120, 40) for r in reus):
                continue
            vistos.add(c)
            achados.append({"cpf": c, "nome": nome, "peca": p["titulo"], "pagina": pagina_em(p, m.start()), "tipo": p["tipo"]})
            if len(achados) >= 3:
                return achados
    return achados


def advogados_por_nome(ps: list[dict], nomes: list[str], capa: str = "") -> tuple[list[dict], list[str]]:
    """Para cada advogado do autor que a capa do processo mostra, acha a OAB escrita perto do nome nas peças."""
    achados, faltam = [], []
    for nome in nomes:
        tk = _tokens_nome(nome)
        if len(tk) < 2:
            faltam.append(nome)
            continue
        ok = None
        cp = limpar_html(capa) if "<" in capa[:2000] else capa
        if cp:  # 1º a própria capa: "ADVOGADO(A) : NOME (OAB SP123456)" — a OAB vem colada ao nome
            ncp = normalizar_pos(cp)
            for m in re.finditer(re.escape(tk[0]) + r"\W+(?:\w+\W+){0,4}" + re.escape(tk[-1]), ncp):
                o = RX_OAB.search(cp[m.end():m.end() + 45])
                if o:
                    num = re.sub(r"\D", "", o.group(2))
                    uf = (o.group(1) or o.group(3) or "").upper()
                    if num and uf:
                        ok = {"nome": nome, "oab": f"{num}/{uf}", "peca": "capa do processo", "pagina": 0, "tipo": "capa",
                              "confirmado_capa": True}
                        break
        for p in ([] if ok else sorted(ps, key=lambda x: x["ordem"])):
            t = p["texto"]
            if "OAB" not in t.upper():
                continue
            nt = normalizar_pos(t)
            for m in re.finditer(re.escape(tk[0]) + r"\W+(?:\w+\W+){0,4}" + re.escape(tk[-1]), nt):
                jan = t[m.end():m.end() + 70]   # a OAB do advogado vem logo depois do nome (não pega a do colega ao lado)
                o = RX_OAB.search(jan)
                if o:
                    num = re.sub(r"\D", "", o.group(2))
                    uf = (o.group(1) or o.group(3) or "").upper()
                    if num and uf:
                        ok = {"nome": nome, "oab": f"{num}/{uf}", "peca": p["titulo"], "pagina": pagina_em(p, m.start()), "tipo": p["tipo"],
                              "confirmado_capa": True}
                        break
            if ok:
                break
        (achados if ok else faltam).append(ok or nome)
    return achados, faltam


def advogados_do_autor(ps: list[dict]) -> list[dict]:
    """Advogados que assinam a petição inicial ou são outorgados na procuração do autor (OAB e nome)."""
    out, vistos = [], set()
    pet = [x for x in ps if x["tipo"] in ("petição inicial", "petição do cumprimento")]
    proc = [x for x in ps if x["tipo"] == "procuração"]
    # só a primeira petição (a que abre o processo, do autor) e a primeira procuração
    fontes = sorted(pet, key=lambda x: x["ordem"])[:1] + sorted(proc, key=lambda x: x["ordem"])[:1]
    for p in fontes:
        t = p["texto"]
        # a procuração só vale a primeira (a do autor); a inicial/cumprimento, o cabeçalho e o trecho final (assinatura)
        trechos = [t[:4000], t[-3500:]] if p["tipo"] != "procuração" else [t[:6000]]
        for tr in trechos:
            for m in RX_OAB.finditer(tr):
                num = re.sub(r"\D", "", m.group(2))
                uf = (m.group(1) or m.group(3) or "").upper()
                if not num or (num, uf) in vistos or not uf:
                    continue
                antes = tr[max(0, m.start() - 90):m.start()]
                antes = re.sub(r"A\s*D\s*V\s*O\s*G\s*A\s*D\s*[OA]\s*[|/\-]?\s*$", "", antes.strip(), flags=re.I)
                antes = re.sub(r"\b(?:advogad[oa]|dr\.?|dra\.?)\s*[|,:\-]*\s*$", "", antes.strip(), flags=re.I)
                nome = re.findall(r"([A-ZÁÂÃÀÉÊÍÓÔÕÚÇ][A-Za-zÀ-ÿ'’]+(?:\s+(?:d[aeo]s?|e|[A-ZÁÂÃÀÉÊÍÓÔÕÚÇ][A-Za-zÀ-ÿ'’]+)){1,6})\s*[,\-–(]*\s*$", antes.strip())
                vistos.add((num, uf))
                out.append({"nome": (nome[-1] if nome else "").strip(), "oab": f"{num}/{uf}", "peca": p["titulo"], "tipo": p["tipo"]})
        if p["tipo"] == "procuração" and out:
            break
    return out[:4]


def decisoes(ps: list[dict]) -> list[dict]:
    out = []
    for p in ps:
        if p["tipo"] in ("sentença", "acórdão"):
            out.append({"data": _data_do_texto(p["texto"]), "tipo": "Sentença" if p["tipo"] == "sentença" else "Acórdão",
                        "texto": p["texto"][:60000], "link": "", "peca": p["titulo"], "pagina": p["pag_ini"]})
    return out


def _classe_da_capa(capa: str) -> tuple[str, str]:
    c = limpar_html(capa) if "<" in capa[:2000] else capa
    classe = re.search(r"Classe(?: da a[çc][ãa]o)?\s*[:\n]\s*([^\n:]{3,120})", c, re.I)
    assunto = re.search(r"Assuntos?\s*[:\n]\s*([^\n]{3,240})", c, re.I)
    return (classe.group(1).strip() if classe else ""), (assunto.group(1).strip() if assunto else "")


def partes_da_capa(capa: str) -> dict:
    """Partes e advogados (só nomes) por polo, como a página do processo mostra: 'Exeqte  Fulano / Advogada: Beltrana'."""
    c = limpar_html(capa) if "<" in capa[:2000] else capa
    c = c.replace("\xa0", " ")
    out = {"autores": [], "adv_autor": [], "reus": [], "adv_reu": []}
    polo = None
    for linha in [x.strip() for x in c.splitlines() if x.strip()]:
        m = re.match(r"(Autor[a]?|Reqte|Requerente|Exeqte|Exequente|Reclamante|Embargante|Impetrante|Apelante|Aut)\b[:\s\t]+(.+)", linha, re.I)
        r = re.match(r"(R[ée]u|Reqdo|Requerid[oa]|Exectdo|Executad[oa]|Reclamad[oa]|Embargad[oa]|Impetrad[oa]|Apelad[oa]|R[ée]\b)[:\s\t]+(.+)", linha, re.I)
        a = re.match(r"Advogad[oa]s?\s*:\s*(.+)", linha, re.I)
        if m:
            polo = "a"
            out["autores"].append(m.group(2).strip())
        elif r:
            polo = "r"
            out["reus"].append(r.group(2).strip())
        elif a and polo:
            out["adv_autor" if polo == "a" else "adv_reu"].append(a.group(1).strip())
    return out


def ler(meta: dict, central_raiz: str | None = None, ocr: bool = True, com_texto: bool = False) -> dict:
    """Lê o PDF baixado (meta = retorno do Baixador) e devolve os achados. Não levanta exceção: devolve {'ok': False, 'erro': …}."""
    if meta.get("status") != "ok":
        return {"ok": False, "erro": meta.get("erro") or meta.get("status") or "autos não baixados", "status": meta.get("status", "")}
    try:
        paginas = texto_pdf(Path(meta["arquivo"]), ocr=ocr)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "erro": f"PDF ilegível ({str(e)[:80]}). Falta instalar pypdf? .venv\\Scripts\\pip install pypdf pypdfium2"}
    if sum(len(p.strip()) for p in paginas) < 200:
        return {"ok": False, "erro": "o PDF não tem texto legível (digitalizado e sem OCR); instale o Tesseract para ler"}
    ps = pecas(paginas, meta.get("pecas"))
    capa = meta.get("capa") or ""
    classe, assunto = _classe_da_capa(capa)
    classe_n = normalizar(classe + " " + " ".join(p["titulo"] for p in ps[:3]))
    # movimentos do tribunal no formato do módulo de encerramento
    movs = [{"data": _data_br(m.get("data", "")), "codigo": None, "nome": m.get("texto", ""), "complemento": "", "fonte": meta.get("sistema", "")}
            for m in (meta.get("movimentos") or [])]
    docs = [{"ordem": p["ordem"], "titulo": p["titulo"], "tipo": p["tipo"], "texto": p["texto"], "pagina_ini": p["pag_ini"]} for p in ps]
    try:
        enc = _encerramento(central_raiz).avaliar(docs, movs)
    except Exception as e:  # noqa: BLE001
        enc = {"transito": None, "erro": str(e)[:80]}
    tr = enc.get("transito")
    transito = None
    if tr and tr.get("nivel") in ("confirmado nos autos", "confirmado pelo tribunal"):
        transito = {"data": str(tr.get("data") or ""), "nivel": tr["nivel"], "peca": tr.get("peca", ""), "pagina": tr.get("pagina"),
                    "trecho": (tr.get("trecho") or "")[:400], "fonte": tr.get("fonte", "")}
    prov = bool(re.search(r"cumprimento provisorio|execucao provisoria", classe_n))
    defin = bool(re.search(r"cumprimento (?:definitivo )?de sentenca|execucao definitiva", classe_n)) and not prov
    if not (prov or defin):  # sem classe na capa: usa as movimentações e o título da primeira peça
        base = normalizar(" ".join(m.get("nome", "") for m in movs[:6]) + " " + (ps[0]["texto"][:600] if ps else ""))
        prov = "cumprimento provisorio" in base
        defin = "cumprimento de sentenca" in base and not prov
    texto_ini = " ".join(p["texto"][:3000] for p in ps[:3]) + " " + (limpar_html(capa) if "<" in capa[:2000] else capa)
    m = RX_PRINCIPAL.search(texto_ini)
    pc = partes_da_capa(capa)
    nomes_autor = [normalizar(x) for x in pc["adv_autor"]]
    if pc["adv_autor"]:
        advs, sem_oab = advogados_por_nome(ps, pc["adv_autor"], capa)
    else:
        advs, sem_oab = advogados_do_autor(ps), []
    nomes_reu = [normalizar(x) for x in pc["adv_reu"]]
    if nomes_reu:  # tira quem a capa mostra como advogado da empresa
        advs = [x for x in advs if not (x["nome"] and any(normalizar(x["nome"]) in n or n in normalizar(x["nome"]) for n in nomes_reu))]
    for x in advs:
        x.setdefault("confirmado_capa", False)
    res = {
        "ok": True, "sistema": meta.get("sistema", ""), "paginas": len(paginas), "pecas": len(ps), "classe": classe, "assunto": assunto,
        "cumprimento": ({"provisorio": prov, "classe": classe or ("Cumprimento provisório de sentença" if prov else "Cumprimento de sentença")}
                        if (prov or defin) else None),
        "transito": transito, "decisoes": decisoes(ps), "cpfs": cpfs_do_autor(ps, pc["autores"], pc["reus"]), "advogados": advs,
        "partes": pc, "advogados_capa_sem_oab": sem_oab,
        "situacao": ((re.search(r"\)\s*(Cancelad[oa]|Extint[oa]|Arquivad[oa]|Baixad[oa]|Suspens[oa])", (limpar_html(capa) if "<" in capa[:2000] else capa)[:600], re.I) or [None, ""])[1]),
        "principal": (re.sub(r"\D", "", m.group(1)) if m else ""),
        "tipos": sorted({p["tipo"] for p in ps}),
    }
    try:   # valores citados nos autos (fallback de valor, atualizado pela Tabela Prática do TJSP)
        from . import valores_autos as VA
        _v = VA.compactar(ps, capa)
        res.update({"valores_autos": _v["valores"], "valor_causa_autos": _v["valor_causa"]})
    except Exception:  # noqa: BLE001
        res["valores_autos"] = []
    return res


def combinar(propria: dict, principal: dict | None) -> dict:
    """Cumprimento: CPF, advogado, sentença/acórdão e trânsito vêm do processo principal; a classe do cumprimento, do próprio."""
    if not principal or not principal.get("ok"):
        return propria
    m = dict(propria)
    m["decisoes"] = sorted(principal.get("decisoes", []) + propria.get("decisoes", []), key=lambda d: d.get("data") or "")
    m["cpfs"] = principal.get("cpfs") or propria.get("cpfs", [])
    m["advogados"] = principal.get("advogados") or propria.get("advogados", [])
    tr = [t for t in (propria.get("transito"), principal.get("transito")) if t]
    m["transito"] = max(tr, key=lambda t: (t["nivel"] == "confirmado nos autos", t.get("data") or "")) if tr else None
    m["transito_no_principal"] = bool(principal.get("transito"))
    m["valores_autos"] = (propria.get("valores_autos") or []) + [dict(v, ordem=[-1, *v.get("ordem", [0, 0])], peca="(processo principal) " + str(v.get("peca", "")))
                                                                   for v in principal.get("valores_autos") or []]
    m["valor_causa_autos"] = propria.get("valor_causa_autos") or principal.get("valor_causa_autos")
    m["assunto"] = propria.get("assunto") or principal.get("assunto", "")
    m["classe_principal"] = principal.get("classe", "")
    m["partes"] = principal.get("partes") or propria.get("partes", {})
    m["situacao"] = propria.get("situacao", "")
    m["advogados_capa_sem_oab"] = principal.get("advogados_capa_sem_oab") or propria.get("advogados_capa_sem_oab", [])
    return m
