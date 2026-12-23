"""Aba única: baixar processos integrais a partir de uma planilha e extrair os dados para um Excel."""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

import pandas as pd
import streamlit as st

from baixador import captcha, central, config, excel
from baixador import lote as LT
from baixador.extrator import brl, tribunal_do_cnj

RAIZ = Path(__file__).resolve().parent


@st.cache_resource
def _con(caminho: str):
    cfg = config.carregar()
    cfg["banco"] = caminho
    return LT.conectar(cfg)


@st.cache_resource
def _exec():
    return LT.Execucao()


def chrome_conectado() -> bool:
    try:
        urllib.request.urlopen("http://localhost:9222/json/version", timeout=1.5).read()
        return True
    except Exception:  # noqa: BLE001
        return False


def abrir_chrome():
    bat = RAIZ / "abrir_chrome.bat"
    if sys.platform.startswith("win") and bat.exists():
        subprocess.Popen(["cmd", "/c", "start", "", str(bat)], cwd=str(RAIZ))
        return True
    return False


@st.fragment(run_every=2)
def _caixa_captcha():
    p = captcha.pendente()
    if not p["ativo"]:
        return
    with st.container(border=True):
        st.warning(f"**Ação necessária** — {p['numero']}" + (f" (instância {p['instancia']})" if p["instancia"] else ""))
        if p["aviso"]:
            st.write(p["aviso"])
        img = p["imagem"]
        if img:
            if img.startswith("data:"):
                img = img.split(",", 1)[-1]
            try:
                st.image(base64.b64decode(img), width=320)
            except Exception:  # noqa: BLE001
                st.write("(não consegui exibir a imagem do captcha)")
            st.caption("Digite as letras da imagem. A plataforma não resolve captcha.")
        else:
            st.caption("Resolva o que o tribunal pediu na janela do Chrome (verificação de segurança ou código 2FA) e confirme aqui.")
        with st.form(f"cap_{p['id']}", clear_on_submit=True):
            txt = st.text_input("Resposta (letras do captcha ou código 2FA)", key=f"capt_{p['id']}")
            c1, c2, _ = st.columns([1, 1, 4])
            ok = c1.form_submit_button("Enviar", type="primary")
            pular = c2.form_submit_button("Pular este processo")
        if ok:
            captcha.responder(txt)
            st.rerun(scope="fragment")
        if pular:
            captcha.responder("pular")
            st.rerun(scope="fragment")


@st.fragment(run_every=3)
def _painel(cfg: dict, lid: int):
    ex = _exec()
    con = _con(cfg["banco"])
    cont = LT.contagem(con, lid)
    total = sum(cont.values())
    terminais = ("lido", "sem coletor", "sigiloso", "pulado", "erro de leitura") 
    feitos = sum(v for k, v in cont.items() if k in terminais or k.startswith("não encontrado"))
    if ex.ativa():
        st.info(f"**{ex.fase or 'Trabalhando'}** — {ex.atual}")
    elif ex.erro:
        st.error(ex.erro)
    if total:
        st.progress(min(feitos / total, 1.0), text=f"{feitos} de {total} processos concluídos")
    if cont:
        st.write("  ".join(f"**{k}**: {v}" for k, v in sorted(cont.items(), key=lambda kv: -kv[1])))
    with st.expander("Registro (últimas linhas)", expanded=ex.ativa()):
        st.code("\n".join(list(ex.log)[-30:]) or "—", language=None)


def tela(cfg: dict):
    con = _con(cfg["banco"])
    ex = _exec()
    st.write("Envie uma **planilha com os números dos processos** (CNJ, em qualquer coluna). A plataforma baixa os autos **integrais** "
             "(e-SAJ e eproc do TJSP e outros eproc configurados; PJe da Justiça do Trabalho com captcha digitado por você), "
             "lê cada processo e gera um **Excel** com: situação (ativo/encerrado), trânsito em julgado e baixa definitiva certificados "
             "(com peça e página), último valor atualizado nos autos, partes, advogados, tribunal, vara, classe e tipo de ação.")

    st.subheader("1. Login nos tribunais")
    c1, c2 = st.columns([1, 3])
    if c1.button("Abrir Chrome para login"):
        if not abrir_chrome():
            c2.warning("Rode abrir_chrome.bat (nesta pasta) para abrir o Chrome.")
    conectado = chrome_conectado()
    c2.write("✅ Chrome conectado." if conectado else "⚠️ Chrome ainda não conectado.")
    with st.expander("Como fazer o login", expanded=not conectado):
        st.markdown("- **e-SAJ (TJSP)**: no Chrome aberto, entre com o **certificado digital A3** (token conectado).\n"
                    "- **eproc**: entre com seu usuário e senha; se pedir o código 2FA, ele aparece aqui na tela para você digitar.\n"
                    "- **PJe (TRTs)**: a consulta pede um captcha; a imagem aparece aqui e **você** digita as letras.\n"
                    "- Deixe a janela do Chrome aberta enquanto a plataforma trabalha. Se um tribunal limitar o acesso ou o login cair, "
                    "ele é pulado e o resto segue; depois você refaz o login e clica em **Continuar**.")

    st.subheader("2. Planilha de processos")
    arq = st.file_uploader("Planilha (.xlsx, .xls ou .csv) com os números dos processos", type=["xlsx", "xls", "csv"])
    nome_lote = st.text_input("Nome do lote", value="", placeholder="ex.: Carteira Pernambucanas — dezembro")
    if arq is not None and st.button("Criar lote", type="primary"):
        try:
            procs, colunas = LT.ler_planilha(arq.getvalue(), arq.name)
        except Exception as e:  # noqa: BLE001
            st.error(f"Não consegui ler a planilha: {e}")
            procs = []
        if not procs:
            st.error("Não achei nenhum número de processo (formato CNJ, ex.: 1000123-45.2024.8.26.0100) na planilha.")
        else:
            lid = LT.criar_lote(con, nome_lote or Path(arq.name).stem, procs, colunas)
            st.session_state["lote_id"] = lid
            st.success(f"Lote criado com {len(procs)} processos.")

    ls = LT.lotes(con)
    if not ls:
        st.info("Nenhum lote ainda. Envie uma planilha acima.")
        return
    opcoes = {f"#{l['id']} · {l['nome']} · {l['total']} processos · {l['criado'][:16].replace('T', ' ')}": l["id"] for l in ls}
    padrao = list(opcoes.values()).index(st.session_state["lote_id"]) if st.session_state.get("lote_id") in opcoes.values() else 0
    escolha = st.selectbox("Lote", list(opcoes), index=padrao)
    lid = opcoes[escolha]
    st.session_state["lote_id"] = lid

    itens = LT.itens(con, lid)
    with st.expander(f"Resumo do lote ({len(itens)} processos)"):
        df = pd.DataFrame([{"Tribunal": r["tribunal"] or tribunal_do_cnj(r["numero"]), "Sistema": r["sistema"] or ""} for r in itens])
        st.dataframe(df.value_counts().reset_index(name="Processos"), hide_index=True)
        st.caption("O sistema (e-SAJ/eproc/PJe) é definido ao baixar. Tribunais sem coletor automático ficam como 'sem coletor' na aba Pendências do Excel.")

    st.subheader("3. Baixar e ler")
    with st.expander("Opções"):
        a = st.checkbox("Baixar também o processo principal quando o processo for cumprimento de sentença (traz trânsito, sentença, partes)",
                        value=cfg.get("baixar_principal", True))
        b = st.checkbox("Usar OCR em páginas digitalizadas (precisa do Tesseract instalado)", value=cfg.get("ocr", True))
        c = st.checkbox("Calcular a condenação atualizada (Tabela Prática do TJSP quando a decisão não indica critério; baixa os índices do Banco Central)",
                        value=cfg.get("calcular_atualizacao", True))
        if (a, b, c) != (cfg.get("baixar_principal", True), cfg.get("ocr", True), cfg.get("calcular_atualizacao", True)):
            cfg.update(baixar_principal=a, ocr=b, calcular_atualizacao=c)
            config.salvar({k: cfg[k] for k in ("baixar_principal", "ocr", "calcular_atualizacao")})
    nomes_sis = {"e-SAJ": "esaj", "eproc": "eproc", "PJe (TRTs)": "pje"}
    atuais = [k for k, v in nomes_sis.items() if v in (cfg.get("sistemas") or list(nomes_sis.values()))]
    esc = st.multiselect("Sistemas a baixar nesta rodada (as filas são independentes; deixe todos para baixar tudo, e-SAJ primeiro)",
                         list(nomes_sis), default=atuais)
    cfg["sistemas"] = [nomes_sis[k] for k in esc] or list(nomes_sis.values())
    ex.reabrir = abrir_chrome
    b1, b2, _ = st.columns([1, 1, 4])
    ativo = ex.ativa()
    if b1.button("Iniciar / Continuar", type="primary", disabled=ativo):
        ex.iniciar(cfg, lid)
        st.rerun()
    if b2.button("Parar", disabled=not ativo):
        ex.parar_agora()
    _caixa_captcha()
    _painel(cfg, lid)

    st.subheader("4. Resultado")
    cont = LT.contagem(con, lid)
    if not cont.get("lido"):
        st.caption("Os resultados aparecem aqui quando houver processos lidos.")
        return
    if ex.ativa():
        st.caption("Você já pode gerar o Excel parcial (os processos lidos até agora); a consolidação final roda ao término.")
    linhas = []
    for r in itens:
        if r["final"] or r["resultado"]:
            f = json.loads(r["final"] or r["resultado"])
            linhas.append({"Processo": r["numero"], "Tribunal": f.get("tribunal"), "Vara": f.get("vara"), "Classe": f.get("classe"),
                           "Situação": f.get("situacao"), "Trânsito": f.get("transito"), "Baixa definitiva": f.get("baixa"),
                           "Último valor atualizado": brl(f.get("valor_atualizado")), "Data ref.": excel.data_br(f.get("valor_atualizado_data")),
                           "Autor(es)": "; ".join(f.get("autores") or [])})
    if linhas:
        st.dataframe(pd.DataFrame(linhas), hide_index=True)
    if st.button("Gerar Excel"):
        st.session_state["xlsx"] = (lid, excel.gerar(con, lid))
    x = st.session_state.get("xlsx")
    if x and x[0] == lid:
        st.download_button("⬇️ Baixar Excel", x[1], file_name=f"Processos lote {lid}.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
