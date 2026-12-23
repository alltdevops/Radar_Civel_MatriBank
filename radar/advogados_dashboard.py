"""Dashboard HTML navegável (um arquivo só, funciona offline) do levantamento de top advogados."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime

import pandas as pd

# coluna do Excel -> chave curta no HTML
COLS = [
    ("Empresa", "emp"), ("Advogado", "adv"), ("Top da empresa", "tope"), ("Top geral", "topg"), ("CNJ", "cnj"),
    ("Tribunal", "trib"), ("Classe", "classe"), ("Autor(es)", "autor"), ("Fase atual", "fase"),
    ("Resultado para o autor", "res"), ("Trânsito em julgado", "tr"), ("Data do trânsito (ou do ato que o pressupõe)", "dtr"),
    ("Origem do valor", "orig"), ("Valor da condenação (R$)", "vc"), ("Danos morais (R$)", "vm"),
    ("Danos materiais (R$)", "vmat"), ("Valor atualizado (R$)", "va"), ("Valor da causa (R$)", "vcausa"),
    ("Decisão que fixou o valor", "dec"), ("Data da decisão do valor", "ddec"), ("Índice de correção (da decisão)", "idx"),
    ("Juros (da decisão)", "jur"), ("Termo inicial da correção", "tc"), ("Termo inicial dos juros", "tj"),
    ("Atualizado até", "dat"), ("Observação sobre o valor", "obsv"), ("Base do resultado", "base"),
    ("Data da decisão", "ddes"), ("Confiança", "conf"), ("Observação", "obs"), ("Publicações", "npub"),
    ("Primeira publicação", "p1"), ("Última publicação", "pu"), ("Lado do advogado", "lado"),
    ("Entra na contagem", "conta"), ("Trecho do valor", "trv"), ("Trecho da decisão", "trd"),
    ("Trecho do trânsito", "trt"), ("Link da decisão do valor", "lv"), ("Link da decisão", "ld"), ("Link do processo", "lp"),
]
NUM = {"vc", "vm", "vmat", "va", "vcausa", "npub"}
DATAS = {"dtr", "ddec", "ddes", "p1", "pu", "dat"}
LONGOS = {"trv", "trd", "trt", "obs", "obsv", "tc", "tj"}


def _data(v) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    s = str(v).strip()
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else ""


def _num(v):
    try:
        f = float(v)
        return None if math.isnan(f) else round(f, 2)
    except (TypeError, ValueError):
        return None


def _txt(v, lim=None) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s[:lim] + "…" if lim and len(s) > lim else s


def _dados(df: pd.DataFrame) -> dict:
    """Formato colunar compacto: textos repetidos viram índices de um dicionário."""
    df = df.reset_index(drop=True)
    atest = (df["Trânsito em julgado"].fillna("") == "Confirmado") if "Trânsito em julgado" in df else pd.Series(False, index=df.index)
    fav = df["Resultado para o autor"].fillna("").str.contains("avor", case=False) if "Resultado para o autor" in df else atest
    out_cols, dic, dados = [], {}, {}
    for nome, k in COLS:
        if nome not in df.columns:
            continue
        s = df[nome]
        if k in NUM:
            vals = [_num(v) for v in s]
        elif k in DATAS:
            vals = [_data(v) for v in s]
        elif k in LONGOS:
            vals = [_txt(v, 700) if (a or f) else "" for v, a, f in zip(s, atest, fav)]
        else:
            vals = [_txt(v) for v in s]
            uniq = list(dict.fromkeys(vals))
            if len(uniq) < 4000 and len(uniq) < 0.3 * max(1, len(vals)):
                pos = {u: i for i, u in enumerate(uniq)}
                dic[k] = uniq
                vals = [pos[v] for v in vals]
        out_cols.append({"k": k, "n": nome})
        dados[k] = vals
    return {"cols": out_cols, "dic": dic, "dados": dados, "n": len(df)}


def _tabela(df: pd.DataFrame | None) -> dict:
    if df is None or df.empty:
        return {"cols": [], "rows": []}
    rows = []
    for r in df.itertuples(index=False):
        rows.append([None if (isinstance(v, float) and math.isnan(v)) else (v if isinstance(v, (int, float)) else _txt(v)) for v in r])
    return {"cols": [str(c) for c in df.columns], "rows": rows}


def gerar_dashboard(tabs: dict, caminho: str, titulo: str = "Top advogados", aviso: str = "", meta: dict | None = None) -> str:
    base = tabs.get("Todos os processos levantados")
    if base is None or base.empty:
        base = tabs.get("Todos os processos (top)", pd.DataFrame())
    payload = {
        "titulo": titulo,
        "gerado": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "aviso": aviso,
        "meta": meta or {},
        "proc": _dados(base),
        "topGeral": _tabela(tabs.get("Top advogados (geral)")),
        "topEmpresa": _tabela(tabs.get("Top 3 por empresa")),
        "metodologia": _tabela(tabs.get("Metodologia")),
        "situacao": _tabela(tabs.get("Situação da revisão")),
    }
    js = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = MODELO.replace("__TITULO__", _txt(titulo)).replace("__DADOS__", js)
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(html)
    return caminho


MODELO = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITULO__</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Source+Sans+3:wght@400;600;700&family=Source+Serif+4:opsz,wght@8..60,600;8..60,700&display=swap" rel="stylesheet">
<style>
:root{
  --fundo:#EEF1F4; --papel:#FFFFFF; --tinta:#1A2633; --suave:#5E6B7A; --linha:#D5DBE2;
  --azul:#1F4E79; --azul2:#3D7AB0; --ouro:#A8761A; --verde:#2E7550; --cinza:#9AA5B1; --alerta:#9A3B2E;
}
*{box-sizing:border-box}
html,body{margin:0;background:var(--fundo);color:var(--tinta);font:15px/1.45 "Source Sans 3",system-ui,-apple-system,"Segoe UI",Arial,sans-serif}
h1,h2,h3{font-family:"Source Serif 4",Georgia,serif;margin:0;letter-spacing:-.01em}
button,select,input{font:inherit;color:inherit}
:focus-visible{outline:3px solid var(--azul2);outline-offset:2px}
.topo{background:var(--azul);color:#fff;padding:22px 32px 0}
.topo h1{font-size:28px}
.topo .sub{opacity:.85;margin:4px 0 14px;font-size:14px}
.aviso{background:#FFF6DD;color:#5A4410;border-left:4px solid var(--ouro);padding:8px 14px;margin:0 0 14px;border-radius:2px;font-size:14px}
nav{display:flex;gap:2px}
nav button{background:transparent;border:0;color:#D6E3F0;padding:10px 18px;cursor:pointer;border-radius:6px 6px 0 0;font-weight:600}
nav button[aria-selected=true]{background:var(--fundo);color:var(--azul)}
main{padding:20px 32px 48px;max-width:1500px;margin:0 auto}
.filtros{background:var(--papel);border:1px solid var(--linha);border-radius:8px;padding:14px 16px;display:flex;flex-wrap:wrap;gap:12px 18px;align-items:flex-end;position:sticky;top:0;z-index:5;box-shadow:0 2px 6px rgba(20,40,60,.06)}
.f{display:flex;flex-direction:column;gap:3px;font-size:13px;color:var(--suave)}
.f select,.f input{border:1px solid var(--linha);border-radius:5px;padding:5px 8px;background:#fff;min-width:150px;color:var(--tinta)}
.f input[type=number]{width:120px;min-width:0}
.f input[type=date]{min-width:0}
.chk{display:flex;align-items:center;gap:6px;font-size:14px;color:var(--tinta);cursor:pointer}
.multi{position:relative}
.multi>button{border:1px solid var(--linha);border-radius:5px;padding:5px 26px 5px 8px;background:#fff;min-width:170px;text-align:left;cursor:pointer;max-width:240px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.multi>button::after{content:"";position:absolute;right:10px;top:50%;border:5px solid transparent;border-top-color:var(--suave);margin-top:-2px}
.multi .caixa{display:none;position:absolute;top:100%;left:0;background:#fff;border:1px solid var(--linha);border-radius:6px;box-shadow:0 8px 24px rgba(20,40,60,.15);padding:8px;max-height:320px;overflow:auto;min-width:280px;z-index:20}
.multi.aberto .caixa{display:block}
.caixa input[type=search]{width:100%;margin-bottom:6px;border:1px solid var(--linha);border-radius:4px;padding:4px 6px}
.caixa label{display:flex;gap:6px;padding:3px 2px;font-size:14px;color:var(--tinta);cursor:pointer}
.caixa .acoes{display:flex;gap:8px;margin-bottom:6px}
.lnk{background:none;border:0;color:var(--azul2);cursor:pointer;padding:0;font-size:13px;text-decoration:underline}
.btn{background:var(--azul);color:#fff;border:0;border-radius:5px;padding:7px 14px;cursor:pointer;font-weight:600}
.btn.sec{background:#fff;color:var(--azul);border:1px solid var(--azul)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:18px 0}
.kpi{background:var(--papel);border:1px solid var(--linha);border-radius:8px;padding:14px 16px}
.kpi .v{font-size:26px;font-weight:700;font-variant-numeric:tabular-nums;color:var(--tinta)}
.kpi .r{font-size:13px;color:var(--suave)}
.kpi.ouro{border-top:4px solid var(--ouro)} .kpi.verde{border-top:4px solid var(--verde)} .kpi.azul{border-top:4px solid var(--azul)}
.grade{display:grid;grid-template-columns:repeat(auto-fit,minmax(440px,1fr));gap:16px}
.painel{background:var(--papel);border:1px solid var(--linha);border-radius:8px;padding:16px 18px}
.painel h3{font-size:17px;margin-bottom:2px}
.painel .nota{font-size:13px;color:var(--suave);margin-bottom:10px}
.barra{display:grid;grid-template-columns:minmax(120px,38%) 1fr auto;gap:8px;align-items:center;font-size:13.5px;padding:3px 0;cursor:pointer;border-radius:4px}
.barra:hover{background:#F2F6FA}
.barra .rot{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.barra .trilho{display:block;height:14px;background:#E6EBF0;border-radius:3px;overflow:hidden}
.barra .ench{display:block;height:100%;background:var(--azul2)}
.barra .num{font-variant-numeric:tabular-nums;text-align:right;min-width:110px;color:var(--suave)}
.barra.ativo .ench{background:var(--ouro)}
.alt{display:flex;gap:4px;margin:0 0 8px}
.alt button{border:1px solid var(--linha);background:#fff;border-radius:4px;padding:2px 9px;font-size:12.5px;cursor:pointer}
.alt button[aria-pressed=true]{background:var(--azul);border-color:var(--azul);color:#fff}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{padding:7px 9px;border-bottom:1px solid #E6EAEE;text-align:left;vertical-align:top}
th{background:#F4F6F8;position:sticky;top:0;cursor:pointer;user-select:none;white-space:nowrap;font-weight:600;color:#2C3A48}
th .seta{color:var(--cinza);margin-left:4px;font-size:11px}
th.ord .seta{color:var(--azul)}
td.cnj{white-space:nowrap}
td.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tbody tr:hover{background:#F7F9FB}
tbody tr.clic{cursor:pointer}
.tab-wrap{overflow:auto;max-height:68vh;border:1px solid var(--linha);border-radius:6px;background:#fff}
.selo{display:inline-block;padding:1px 7px;border-radius:10px;font-size:12px;font-weight:600;white-space:nowrap}
.selo.ok{background:#E2F1E8;color:var(--verde)} .selo.nao{background:#EEF0F3;color:var(--suave)}
.barra-acoes{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:16px 0 10px}
.barra-acoes .cont{color:var(--suave);font-size:14px;margin-right:auto}
.pag{display:flex;gap:8px;align-items:center;justify-content:flex-end;margin-top:10px;font-size:14px}
.colunas{display:none;background:#fff;border:1px solid var(--linha);border-radius:8px;padding:12px 14px;margin-bottom:10px;columns:4 220px;font-size:13.5px}
.colunas.aberto{display:block}
.colunas label{display:block;padding:2px 0;break-inside:avoid;cursor:pointer}
.gaveta{position:fixed;top:0;right:0;width:min(640px,100%);height:100%;background:#fff;box-shadow:-8px 0 30px rgba(20,40,60,.2);transform:translateX(105%);transition:transform .2s;z-index:50;overflow:auto;padding:22px 26px}
.gaveta.aberto{transform:none}
.gaveta h2{font-size:20px;margin-bottom:4px}
.gaveta dl{display:grid;grid-template-columns:190px 1fr;gap:6px 12px;font-size:14px}
.gaveta dt{color:var(--suave)} .gaveta dd{margin:0}
.gaveta .trecho{background:#F6F8FA;border-left:3px solid var(--azul2);padding:8px 10px;font-size:13.5px;margin:4px 0 12px}
.fechar{float:right;font-size:22px;background:none;border:0;cursor:pointer;color:var(--suave)}
.vazio{padding:30px;text-align:center;color:var(--suave)}
.oculto{display:none}
.met p{max-width:900px}
@media (max-width:700px){main{padding:14px}.topo{padding:16px 14px 0}.grade{grid-template-columns:1fr}.gaveta dl{grid-template-columns:1fr}}
@media (prefers-reduced-motion:reduce){.gaveta{transition:none}}
</style>
</head>
<body>
<header class="topo">
  <h1 id="titulo"></h1>
  <div class="sub" id="sub"></div>
  <div class="aviso oculto" id="aviso"></div>
  <nav role="tablist">
    <button role="tab" aria-selected="true" data-aba="visao">Visão geral</button>
    <button role="tab" aria-selected="false" data-aba="advogados">Advogados</button>
    <button role="tab" aria-selected="false" data-aba="processos">Processos</button>
    <button role="tab" aria-selected="false" data-aba="metodo">Metodologia</button>
  </nav>
</header>
<main>
  <section class="filtros" aria-label="Filtros">
    <div class="f"><span>Empresa</span><div class="multi" data-campo="emp"></div></div>
    <div class="f"><span>Advogado</span><div class="multi" data-campo="adv"></div></div>
    <div class="f"><span>Tribunal</span><div class="multi" data-campo="trib"></div></div>
    <div class="f"><span>Origem do valor</span><div class="multi" data-campo="orig"></div></div>
    <div class="f"><span>Trânsito em julgado</span>
      <select id="fTr"><option value="fav">Desfavorável à empresa e atestado</option><option value="sim">Atestado (qualquer resultado)</option><option value="nao">Não atestado</option><option value="">Todos</option></select></div>
    <div class="f"><span>Resultado para o autor</span><div class="multi" data-campo="res"></div></div>
    <div class="f"><span>Valor atualizado de (R$)</span><input type="number" id="fMin" min="0" step="100"></div>
    <div class="f"><span>até (R$)</span><input type="number" id="fMax" min="0" step="100"></div>
    <div class="f"><span>Trânsito de</span><input type="date" id="fD0"></div>
    <div class="f"><span>até</span><input type="date" id="fD1"></div>
    <div class="f"><span>Buscar CNJ ou autor</span><input type="search" id="fBusca" placeholder="ex.: 1049261 ou Maria"></div>
    <label class="chk"><input type="checkbox" id="fValor"> Só com valor</label>
    <button class="lnk" id="limpar">Limpar filtros</button>
  </section>

  <section id="aba-visao">
    <div class="kpis" id="kpis"></div>
    <div class="grade">
      <div class="painel"><h3>Por advogado</h3><div class="nota">Clique numa barra para filtrar.</div>
        <div class="alt" data-graf="gAdv"></div><div id="gAdv"></div></div>
      <div class="painel"><h3>Por empresa</h3><div class="nota">Clique numa barra para filtrar.</div>
        <div class="alt" data-graf="gEmp"></div><div id="gEmp"></div></div>
      <div class="painel"><h3>Origem do valor</h3><div class="nota">De onde veio o valor de cada processo.</div>
        <div class="alt" data-graf="gOrig"></div><div id="gOrig"></div></div>
      <div class="painel"><h3>Por tribunal</h3><div class="nota">Clique numa barra para filtrar.</div>
        <div class="alt" data-graf="gTrib"></div><div id="gTrib"></div></div>
      <div class="painel"><h3>Faixa de valor atualizado</h3><div class="nota">Processos por faixa de valor.</div>
        <div id="gFaixa"></div></div>
      <div class="painel"><h3>Trânsito em julgado por mês</h3><div class="nota">Processos desfavoráveis à empresa, pelo mês do trânsito.</div>
        <div class="alt" data-graf="gMes"></div><div id="gMes"></div></div>
    </div>
  </section>

  <section id="aba-advogados" class="oculto">
    <div class="painel" style="margin-top:18px"><h3>Ranking com os filtros atuais</h3>
      <div class="nota">Calculado a partir dos processos filtrados. Clique no cabeçalho para ordenar e numa linha para ver os processos do advogado.</div>
      <div class="tab-wrap" id="tRank"></div></div>
    <div class="painel" style="margin-top:16px"><h3>Top 3 por empresa (levantamento)</h3>
      <div class="nota">Ranking oficial do levantamento, sem filtros.</div><div class="tab-wrap" id="tTopEmp"></div></div>
    <div class="painel" style="margin-top:16px"><h3>Top advogados geral (levantamento)</h3>
      <div class="tab-wrap" id="tTopGeral"></div></div>
  </section>

  <section id="aba-processos" class="oculto">
    <div class="barra-acoes">
      <span class="cont" id="cont"></span>
      <button class="btn sec" id="btnCols">Escolher colunas</button>
      <button class="btn" id="btnXlsx">Exportar Excel</button>
      <button class="btn sec" id="btnCsv">Exportar CSV</button>
    </div>
    <div class="colunas" id="colunas"></div>
    <div class="tab-wrap" id="tProc"></div>
    <div class="pag" id="pag"></div>
  </section>

  <section id="aba-metodo" class="oculto met"></section>
</main>
<aside class="gaveta" id="gaveta" aria-hidden="true"></aside>

<script id="dados" type="application/json">__DADOS__</script>
<script>
"use strict";
const D = JSON.parse(document.getElementById("dados").textContent);
const P = D.proc, N = P.n, dic = P.dic, dd = P.dados;
const val = (k, i) => { const v = dd[k] ? dd[k][i] : ""; return dic[k] ? dic[k][v] : v; };
const NOMES = Object.fromEntries(P.cols.map(c => [c.k, c.n]));
const NUM = new Set(["vc","vm","vmat","va","vcausa","npub"]);
const DATAS = new Set(["dtr","ddec","ddes","p1","pu","dat"]);
const LINKS = new Set(["lv","ld","lp"]);
const brl = v => v == null || v === "" ? "" : v.toLocaleString("pt-BR",{style:"currency",currency:"BRL"});
const brlC = v => v >= 1e6 ? "R$ " + (v/1e6).toLocaleString("pt-BR",{maximumFractionDigits:1}) + " mi" : v >= 1e4 ? "R$ " + (v/1e3).toLocaleString("pt-BR",{maximumFractionDigits:0}) + " mil" : brl(v);
const int = v => (v || 0).toLocaleString("pt-BR");
const dataBR = s => s ? s.slice(8,10) + "/" + s.slice(5,7) + "/" + s.slice(0,4) : "";
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const atest = i => val("tr", i) === "Confirmado";
const FAV = new Set(["Favorável ao autor", "Parcialmente favorável ao autor", "Acordo homologado"]);
const favAt = i => atest(i) && FAV.has(val("res", i));

document.getElementById("titulo").textContent = D.titulo;
document.getElementById("sub").textContent = "Atualizado em " + D.gerado + " · " + int(N) + " processos na base" + (D.meta.periodo ? " · publicações de " + D.meta.periodo : "") + (D.meta.empresas ? " · " + D.meta.empresas : "");
if (D.aviso) { const a = document.getElementById("aviso"); a.textContent = D.aviso; a.classList.remove("oculto"); }

// ---------- filtros ----------
const F = { emp:new Set(), adv:new Set(), trib:new Set(), orig:new Set(), res:new Set() };
function opcoes(k) {
  const c = {}; for (let i = 0; i < N; i++) { const v = val(k, i) || "(vazio)"; c[v] = (c[v] || 0) + 1; }
  return Object.entries(c).sort((a, b) => b[1] - a[1]);
}
document.querySelectorAll(".multi").forEach(el => {
  const k = el.dataset.campo, ops = opcoes(k);
  el.innerHTML = `<button type="button" aria-haspopup="true">Todos</button><div class="caixa"><input type="search" placeholder="Filtrar a lista"><div class="acoes"><button class="lnk" data-a="nada">Limpar</button></div><div class="lista">${ops.map(([v, n]) => `<label><input type="checkbox" value="${esc(v)}"> ${esc(v)} <span style="color:var(--suave)">(${int(n)})</span></label>`).join("")}</div></div>`;
  const bt = el.querySelector("button"), cx = el.querySelector(".caixa");
  bt.onclick = e => { e.stopPropagation(); document.querySelectorAll(".multi.aberto").forEach(m => m !== el && m.classList.remove("aberto")); el.classList.toggle("aberto"); };
  cx.onclick = e => e.stopPropagation();
  cx.querySelector("input[type=search]").oninput = e => { const q = e.target.value.toLowerCase(); cx.querySelectorAll("label").forEach(l => l.style.display = l.textContent.toLowerCase().includes(q) ? "" : "none"); };
  cx.querySelector("[data-a=nada]").onclick = () => { F[k].clear(); sincronizar(k); render(); };
  cx.querySelectorAll(".lista input").forEach(ch => ch.onchange = () => { ch.checked ? F[k].add(ch.value) : F[k].delete(ch.value); sincronizar(k); render(); });
});
document.addEventListener("click", () => document.querySelectorAll(".multi.aberto").forEach(m => m.classList.remove("aberto")));
function sincronizar(k) {
  const el = document.querySelector(`.multi[data-campo=${k}]`);
  el.querySelectorAll(".lista input").forEach(ch => ch.checked = F[k].has(ch.value));
  el.querySelector("button").textContent = F[k].size === 0 ? "Todos" : F[k].size === 1 ? [...F[k]][0] : F[k].size + " selecionados";
}
function alternar(k, v) { if (F[k].has(v) && F[k].size === 1) F[k].clear(); else { F[k].clear(); F[k].add(v); } sincronizar(k); render(); }
["fTr","fMin","fMax","fD0","fD1","fValor"].forEach(id => document.getElementById(id).addEventListener("change", render));
let tBusca; document.getElementById("fBusca").addEventListener("input", () => { clearTimeout(tBusca); tBusca = setTimeout(render, 250); });
document.getElementById("limpar").onclick = () => {
  Object.keys(F).forEach(k => { F[k].clear(); sincronizar(k); });
  document.getElementById("fTr").value = "fav"; ["fMin","fMax","fD0","fD1","fBusca"].forEach(id => document.getElementById(id).value = "");
  document.getElementById("fValor").checked = false; render();
};

function filtrar() {
  const tr = document.getElementById("fTr").value, mn = parseFloat(document.getElementById("fMin").value), mx = parseFloat(document.getElementById("fMax").value);
  const d0 = document.getElementById("fD0").value, d1 = document.getElementById("fD1").value, soV = document.getElementById("fValor").checked;
  const q = document.getElementById("fBusca").value.trim().toLowerCase(), qd = q.replace(/\D/g, "");
  const out = [];
  for (let i = 0; i < N; i++) {
    let ok = true;
    for (const k in F) if (F[k].size && !F[k].has(val(k, i) || "(vazio)")) { ok = false; break; }
    if (!ok) continue;
    const a = atest(i);
    if (tr === "fav" && !(a && FAV.has(val("res", i)))) continue;
    if (tr === "sim" && !a) continue;
    if (tr === "nao" && a) continue;
    const va = val("va", i);
    if (soV && va == null) continue;
    if (!isNaN(mn) && !(va >= mn)) continue;
    if (!isNaN(mx) && !(va <= mx)) continue;
    const dt = val("dtr", i);
    if (d0 && !(dt && dt >= d0)) continue;
    if (d1 && !(dt && dt <= d1)) continue;
    if (q) {
      const cnj = String(val("cnj", i)), aut = String(val("autor", i)).toLowerCase();
      if (!((qd.length >= 4 && cnj.replace(/\D/g, "").includes(qd)) || aut.includes(q))) continue;
    }
    out.push(i);
  }
  return out;
}

// ---------- gráficos ----------
const modo = { gAdv:"qtd", gEmp:"qtd", gOrig:"qtd", gTrib:"qtd", gMes:"qtd" };
document.querySelectorAll(".alt").forEach(el => {
  const g = el.dataset.graf;
  el.innerHTML = `<button aria-pressed="true" data-m="qtd">Processos</button><button aria-pressed="false" data-m="soma">Valor atualizado</button>`;
  el.querySelectorAll("button").forEach(b => b.onclick = () => { modo[g] = b.dataset.m; el.querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", x === b)); render(); });
});
function agrupar(idx, fk) {
  const m = new Map();
  for (const i of idx) { const k = fk(i); if (k == null) continue; const o = m.get(k) || {q:0, s:0}; o.q++; o.s += val("va", i) || 0; m.set(k, o); }
  return m;
}
function barras(id, m, campo, ordemFixa) {
  const el = document.getElementById(id), md = modo[id] || "qtd";
  let it = [...m.entries()].map(([k, o]) => ({k, q:o.q, s:o.s}));
  if (ordemFixa) it.sort((a, b) => a.k < b.k ? -1 : 1); else it.sort((a, b) => (md === "soma" ? b.s - a.s : b.q - a.q));
  let resto = null;
  if (!ordemFixa && it.length > 12) { resto = it.slice(12).reduce((a, b) => ({k:"Outros (" + (it.length - 12) + ")", q:a.q + b.q, s:a.s + b.s}), {q:0, s:0}); it = it.slice(0, 12); }
  if (resto) it.push(resto);
  if (!it.length) { el.innerHTML = `<div class="vazio">Nenhum processo com os filtros atuais.</div>`; return; }
  const max = Math.max(...it.map(x => md === "soma" ? x.s : x.q)) || 1;
  el.innerHTML = it.map(x => {
    const v = md === "soma" ? x.s : x.q, ativo = campo && F[campo].has(x.k);
    return `<div class="barra${ativo ? " ativo" : ""}" data-k="${esc(x.k)}" title="${esc(x.k)}: ${int(x.q)} processos · ${brl(x.s)}"><span class="rot">${esc(x.k)}</span><span class="trilho"><span class="ench" style="width:${(100 * v / max).toFixed(1)}%"></span></span><span class="num">${md === "soma" ? brlC(x.s) : int(x.q)}</span></div>`;
  }).join("");
  if (campo) el.querySelectorAll(".barra").forEach(b => { if (!b.dataset.k.startsWith("Outros (")) b.onclick = () => alternar(campo, b.dataset.k); });
}
const FAIXAS = [[0,5e3,"até R$ 5 mil"],[5e3,1e4,"R$ 5 mil a 10 mil"],[1e4,2e4,"R$ 10 mil a 20 mil"],[2e4,5e4,"R$ 20 mil a 50 mil"],[5e4,1e5,"R$ 50 mil a 100 mil"],[1e5,Infinity,"acima de R$ 100 mil"]];

// ---------- tabelas ----------
function tabela(el, cols, linhas, opts = {}) {
  const st = el._st || (el._st = {k:opts.ord ?? null, dir:opts.dir || -1});
  const desenhar = () => {
    let ls = linhas.slice();
    if (st.k != null) ls.sort((a, b) => { const x = a[st.k], y = b[st.k]; if (x == null || x === "") return 1; if (y == null || y === "") return -1; return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), "pt-BR", {numeric:true})) * st.dir; });
    const ini = opts.pag ? opts.pag.pagina * opts.pag.tam : 0, vis = opts.pag ? ls.slice(ini, ini + opts.pag.tam) : ls;
    el.innerHTML = `<table><thead><tr>${cols.map((c, j) => `<th data-j="${j}" class="${st.k === j ? "ord" : ""}" aria-sort="${st.k === j ? (st.dir > 0 ? "ascending" : "descending") : "none"}">${esc(c.n)}<span class="seta">${st.k === j ? (st.dir > 0 ? "▲" : "▼") : "↕"}</span></th>`).join("")}</tr></thead><tbody>${vis.length ? vis.map((l, r) => `<tr class="${opts.onRow ? "clic" : ""}" data-r="${ini + r}">${cols.map((c, j) => celula(c, l[j])).join("")}</tr>`).join("") : `<tr><td colspan="${cols.length}" class="vazio">Nenhum registro com os filtros atuais.</td></tr>`}</tbody></table>`;
    el.querySelectorAll("th").forEach(th => th.onclick = () => { const j = +th.dataset.j; if (st.k === j) st.dir = -st.dir; else { st.k = j; st.dir = cols[j].t === "n" ? -1 : 1; } if (opts.pag) opts.pag.pagina = 0; desenhar(); });
    if (opts.onRow) el.querySelectorAll("tbody tr[data-r]").forEach(tr => tr.onclick = () => opts.onRow(ls[+tr.dataset.r]));
    if (opts.depois) opts.depois(ls);
  };
  el._redesenhar = desenhar; desenhar();
}
function celula(c, v) {
  if (c.t === "n") return `<td class="n">${c.f === "brl" ? brl(v) : c.f === "pct" ? (v == null ? "" : v.toLocaleString("pt-BR") + "%") : v == null ? "" : int(v)}</td>`;
  if (c.t === "d") return `<td>${dataBR(v)}</td>`;
  if (c.t === "l") return `<td>${v ? `<a href="${esc(v)}" target="_blank" rel="noopener">abrir</a>` : ""}</td>`;
  if (c.t === "tr") return `<td>${v === "Confirmado" ? `<span class="selo ok">Atestado</span>` : `<span class="selo nao">${esc(v || "Não identificado")}</span>`}</td>`;
  return `<td${c.k === "cnj" ? ' class="cnj"' : ""}>${esc(v)}</td>`;
}
function tabelaEstatica(id, t) {
  const el = document.getElementById(id);
  if (!t.cols.length) { el.innerHTML = `<div class="vazio">Sem dados.</div>`; return; }
  const cols = t.cols.map((n, j) => ({n, t: t.rows.some(r => typeof r[j] === "number") && t.rows.every(r => r[j] == null || typeof r[j] === "number") ? "n" : "s", f: /R\$/.test(n) ? "brl" : /%/.test(n) ? "pct" : ""}));
  tabela(el, cols, t.rows);
}

// ---------- processos ----------
const PADRAO = ["emp","adv","cnj","trib","autor","res","tr","dtr","orig","vc","va","idx","vcausa","lp"];
let colsVis = new Set(PADRAO.filter(k => NOMES[k]));
const tipo = k => NUM.has(k) ? "n" : DATAS.has(k) ? "d" : LINKS.has(k) ? "l" : k === "tr" ? "tr" : "s";
const colDef = k => ({k, n:NOMES[k], t:tipo(k), f:["vc","vm","vmat","va","vcausa"].includes(k) ? "brl" : ""});
const painelCols = document.getElementById("colunas");
painelCols.innerHTML = `<div style="column-span:all;margin-bottom:6px"><button class="lnk" id="cTodas">Marcar todas</button> · <button class="lnk" id="cPadrao">Voltar ao padrão</button></div>` +
  P.cols.map(c => `<label><input type="checkbox" value="${c.k}" ${colsVis.has(c.k) ? "checked" : ""}> ${esc(c.n)}</label>`).join("");
painelCols.querySelectorAll("input").forEach(ch => ch.onchange = () => { ch.checked ? colsVis.add(ch.value) : colsVis.delete(ch.value); renderProc(); });
document.getElementById("cTodas").onclick = () => { colsVis = new Set(P.cols.map(c => c.k)); painelCols.querySelectorAll("input").forEach(ch => ch.checked = true); renderProc(); };
document.getElementById("cPadrao").onclick = () => { colsVis = new Set(PADRAO.filter(k => NOMES[k])); painelCols.querySelectorAll("input").forEach(ch => ch.checked = colsVis.has(ch.value)); renderProc(); };
document.getElementById("btnCols").onclick = () => painelCols.classList.toggle("aberto");
const pag = {pagina:0, tam:100};
let idxAtual = [], ordemAtual = [];
function renderProc() {
  const cols = P.cols.map(c => c.k).filter(k => colsVis.has(k)).map(colDef);
  const linhas = idxAtual.map(i => { const l = cols.map(c => val(c.k, i)); l._i = i; return l; });
  const el = document.getElementById("tProc");
  if (el._st && el._st.k != null && el._cols && el._cols[el._st.k] !== cols[el._st.k]?.k) el._st.k = null;
  el._cols = cols.map(c => c.k);
  tabela(el, cols, linhas, {pag, ord: cols.findIndex(c => c.k === "va"), dir:-1, onRow: l => detalhe(l._i), depois: ls => {
    ordemAtual = ls.map(l => l._i);
    const tot = ls.length, pgs = Math.max(1, Math.ceil(tot / pag.tam));
    document.getElementById("pag").innerHTML = `<button class="btn sec" ${pag.pagina ? "" : "disabled"} id="pAnt">Anterior</button> Página ${pag.pagina + 1} de ${pgs} <button class="btn sec" ${pag.pagina + 1 < pgs ? "" : "disabled"} id="pProx">Próxima</button>`;
    document.getElementById("pAnt").onclick = () => { pag.pagina--; el._redesenhar(); };
    document.getElementById("pProx").onclick = () => { pag.pagina++; el._redesenhar(); };
  }});
  document.getElementById("cont").textContent = int(idxAtual.length) + " processos com os filtros atuais · clique numa linha para ver os detalhes";
}
function detalhe(i) {
  const g = document.getElementById("gaveta"), campo = (k, f) => NOMES[k] && val(k, i) !== "" && val(k, i) != null ? `<dt>${esc(NOMES[k])}</dt><dd>${f ? f(val(k, i)) : esc(val(k, i))}</dd>` : "";
  const trecho = (k) => val(k, i) ? `<h3 style="font-size:15px;margin-top:10px">${esc(NOMES[k])}</h3><div class="trecho">${esc(val(k, i))}</div>` : "";
  const link = v => `<a href="${esc(v)}" target="_blank" rel="noopener">abrir</a>`;
  g.innerHTML = `<button class="fechar" aria-label="Fechar">×</button><h2>${esc(val("cnj", i))}</h2>
    <div style="color:var(--suave);margin-bottom:12px">${esc(val("emp", i))} · ${esc(val("adv", i))}</div>
    <dl>${["trib","classe","autor","fase","res"].map(k => campo(k)).join("")}${campo("tr")}${campo("dtr", dataBR)}
    ${campo("orig")}${campo("vc", brl)}${campo("vm", brl)}${campo("vmat", brl)}${campo("va", brl)}${campo("dat", dataBR)}
    ${campo("dec")}${campo("ddec", dataBR)}${campo("idx")}${campo("jur")}${campo("tc")}${campo("tj")}${campo("obsv")}${campo("vcausa", brl)}
    ${campo("base")}${campo("ddes", dataBR)}${campo("conf")}${campo("npub")}${campo("p1", dataBR)}${campo("pu", dataBR)}
    ${campo("lv", link)}${campo("ld", link)}${campo("lp", link)}</dl>${trecho("trt")}${trecho("trv")}${trecho("trd")}${trecho("obs")}`;
  g.classList.add("aberto"); g.setAttribute("aria-hidden", "false");
  g.querySelector(".fechar").onclick = fecharG; g.querySelector(".fechar").focus();
}
function fecharG() { const g = document.getElementById("gaveta"); g.classList.remove("aberto"); g.setAttribute("aria-hidden", "true"); }
document.addEventListener("keydown", e => { if (e.key === "Escape") fecharG(); });

// ---------- exportação ----------
function linhasExport() {
  const cols = P.cols.map(c => c.k).filter(k => colsVis.has(k));
  const rows = ordemAtual.map(i => cols.map(k => { const v = val(k, i); return DATAS.has(k) ? dataBR(v) : (v ?? ""); }));
  return {cab: cols.map(k => NOMES[k]), rows, cols};
}
function nomeArq(ext) { return "top_advogados_" + new Date().toISOString().slice(0, 16).replace(/[-:T]/g, "") + "." + ext; }
function baixar(blob, nome) { const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = nome; document.body.appendChild(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500); }
document.getElementById("btnCsv").onclick = () => {
  const {cab, rows} = linhasExport(), q = v => { const s = typeof v === "number" ? String(v).replace(".", ",") : String(v); return /[;"\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
  baixar(new Blob(["﻿" + [cab, ...rows].map(r => r.map(q).join(";")).join("\r\n")], {type:"text/csv;charset=utf-8"}), nomeArq("csv"));
};
function carregarXLSX() {
  return new Promise((ok, erro) => {
    if (window.XLSX) return ok(window.XLSX);
    const s = document.createElement("script"); s.src = "https://cdn.jsdelivr.net/npm/xlsx@0.18.5/dist/xlsx.full.min.js";
    s.onload = () => ok(window.XLSX); s.onerror = erro; document.head.appendChild(s);
  });
}
document.getElementById("btnXlsx").onclick = async () => {
  const b = document.getElementById("btnXlsx"), txt = b.textContent; b.textContent = "Gerando…"; b.disabled = true;
  try {
    const X = await carregarXLSX(), {cab, rows, cols} = linhasExport();
    const ws = X.utils.aoa_to_sheet([cab, ...rows]);
    ws["!autofilter"] = {ref: X.utils.encode_range({s:{r:0, c:0}, e:{r:rows.length, c:cab.length - 1}})};
    ws["!cols"] = cols.map(k => ({wch: NUM.has(k) ? 16 : DATAS.has(k) ? 12 : ["trv","trd","trt","obs","obsv"].includes(k) ? 60 : 24}));
    ws["!freeze"] = {xSplit:0, ySplit:1};
    cols.forEach((k, c) => { if (["vc","vm","vmat","va","vcausa"].includes(k)) for (let r = 1; r <= rows.length; r++) { const cel = ws[X.utils.encode_cell({r, c})]; if (cel && cel.t === "n") cel.z = '"R$" #,##0.00'; } });
    const wb = X.utils.book_new(); X.utils.book_append_sheet(wb, ws, "Processos");
    const filtros = [["Exportado em", new Date().toLocaleString("pt-BR")], ["Base atualizada em", D.gerado], ["Processos exportados", rows.length],
      ["Trânsito em julgado", document.getElementById("fTr").selectedOptions[0].text], ...Object.entries(F).filter(([k, s]) => s.size).map(([k, s]) => [NOMES[k], [...s].join("; ")])];
    X.utils.book_append_sheet(wb, X.utils.aoa_to_sheet(filtros), "Filtros usados");
    X.writeFile(wb, nomeArq("xlsx"));
  } catch (e) {
    alert("Não consegui carregar o gerador de Excel (precisa de internet). Use Exportar CSV, que abre no Excel.");
  } finally { b.textContent = txt; b.disabled = false; }
};

// ---------- ranking dinâmico ----------
function renderRank(idx) {
  const m = new Map();
  for (const i of idx) {
    const k = val("adv", i); const o = m.get(k) || {q:0, a:0, s:0, nv:0, emp:new Map()};
    o.q++; if (favAt(i)) o.a++; const v = val("va", i); if (v != null) { o.s += v; o.nv++; }
    const e = val("emp", i); o.emp.set(e, (o.emp.get(e) || 0) + 1); m.set(k, o);
  }
  const cols = [{n:"Advogado", t:"s"}, {n:"Processos", t:"n"}, {n:"Desfavoráveis à empresa com trânsito atestado", t:"n"}, {n:"% do total", t:"n", f:"pct"}, {n:"Com valor", t:"n"}, {n:"Soma atualizada", t:"n", f:"brl"}, {n:"Média por processo com valor", t:"n", f:"brl"}, {n:"Empresas (processos)", t:"s"}];
  const linhas = [...m.entries()].map(([k, o]) => [k, o.q, o.a, o.q ? Math.round(1000 * o.a / o.q) / 10 : 0, o.nv, Math.round(o.s * 100) / 100, o.nv ? Math.round(100 * o.s / o.nv) / 100 : null, [...o.emp.entries()].sort((a, b) => b[1] - a[1]).map(([e, n]) => e + ": " + int(n)).join(" · ")]);
  tabela(document.getElementById("tRank"), cols, linhas, {ord:5, dir:-1, onRow: l => { F.adv.clear(); F.adv.add(l[0]); sincronizar("adv"); abrir("processos"); render(); }});
}

// ---------- render geral ----------
function render() {
  idxAtual = filtrar();
  const idx = idxAtual;
  let soma = 0, nv = 0, na = 0; const advs = new Set(), emps = new Set();
  for (const i of idx) { const v = val("va", i); if (v != null) { soma += v; nv++; } if (favAt(i)) na++; advs.add(val("adv", i)); emps.add(val("emp", i)); }
  document.getElementById("kpis").innerHTML = [
    ["azul", int(idx.length), "processos com os filtros atuais"],
    ["verde", int(na), "desfavoráveis à empresa com trânsito em julgado atestado"],
    ["ouro", brlC(soma), "soma dos valores atualizados até hoje"],
    ["ouro", nv ? brlC(soma / nv) : "—", "valor médio por processo com valor"],
    ["azul", int(nv) + " de " + int(idx.length), "processos com valor identificado"],
    ["azul", int(advs.size) + " · " + int(emps.size), "advogados · empresas"],
  ].map(([c, v, r]) => `<div class="kpi ${c}"><div class="v">${v}</div><div class="r">${r}</div></div>`).join("");
  barras("gAdv", agrupar(idx, i => val("adv", i)), "adv");
  barras("gEmp", agrupar(idx, i => val("emp", i)), "emp");
  barras("gOrig", agrupar(idx, i => val("orig", i) || "Sem valor identificado"), "orig");
  barras("gTrib", agrupar(idx, i => val("trib", i) || "(vazio)"), "trib");
  const mf = new Map(); FAIXAS.forEach(f => mf.set(f[2], {q:0, s:0}));
  for (const i of idx) { const v = val("va", i); if (v == null) continue; const f = FAIXAS.find(f => v >= f[0] && v < f[1]); const o = mf.get(f[2]); o.q++; o.s += v; }
  modo.gFaixa = "qtd"; barras("gFaixa", new Map([...mf].filter(([k, o]) => o.q)), null, false);
  const gf = document.getElementById("gFaixa"); const ordem = FAIXAS.map(f => f[2]); [...gf.children].sort((a, b) => ordem.indexOf(a.dataset.k) - ordem.indexOf(b.dataset.k)).forEach(c => gf.appendChild(c));
  barras("gMes", agrupar(idx, i => { const d = val("dtr", i); return favAt(i) && d ? d.slice(0, 7) : null; }), null, true);
  document.querySelectorAll("#gMes .rot").forEach(r => { const k = r.textContent; r.textContent = k.slice(5, 7) + "/" + k.slice(0, 4); });
  renderRank(idx);
  pag.pagina = 0; renderProc();
}

// ---------- abas ----------
function abrir(a) {
  document.querySelectorAll("nav button").forEach(b => b.setAttribute("aria-selected", b.dataset.aba === a));
  ["visao","advogados","processos","metodo"].forEach(x => document.getElementById("aba-" + x).classList.toggle("oculto", x !== a));
  document.querySelector(".filtros").classList.toggle("oculto", a === "metodo");
}
document.querySelectorAll("nav button").forEach(b => b.onclick = () => abrir(b.dataset.aba));

// metodologia
(function () {
  const el = document.getElementById("aba-metodo"); let h = `<div class="painel" style="margin-top:18px"><h3>Como os dados foram levantados</h3>`;
  if (D.aviso) h += `<p class="aviso">${esc(D.aviso)}</p>`;
  h += (D.metodologia.rows || []).map(r => `<p><strong>${esc(r[0])}.</strong> ${esc(r[1])}</p>`).join("");
  h += `<p><strong>Valores.</strong> "Valor atualizado" é a estimativa até a data de atualização, pelo critério da decisão; "Origem do valor" informa a fonte (condenação, cumprimento de sentença, levantamento, acordo, outra decisão ou valor da causa). É material de triagem: confira o trecho e o link de cada processo antes de usar.</p></div>`;
  if (D.situacao.rows && D.situacao.rows.length) h += `<div class="painel" style="margin-top:16px"><h3>Situação da revisão</h3><div class="tab-wrap" id="tSit"></div></div>`;
  el.innerHTML = h;
  if (D.situacao.rows && D.situacao.rows.length) tabelaEstatica("tSit", D.situacao);
})();
tabelaEstatica("tTopEmp", D.topEmpresa);
tabelaEstatica("tTopGeral", D.topGeral);
render();
</script>
</body>
</html>
"""
