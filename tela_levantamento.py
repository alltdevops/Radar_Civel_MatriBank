"""Aba 'Levantamento de créditos': indenizatórias com trânsito ou cumprimento de sentença contra as empresas de alvos.yaml."""
from __future__ import annotations

import json
import threading
from datetime import date, timedelta

import pandas as pd
import streamlit as st

from radar import carteira
from radar import levantamento as LV
from radar import levantamento_export as LX


@st.cache_resource
def _banco(caminho):
    return LV.BancoLev(caminho)


@st.cache_resource
def _trabalhos():
    return {}


def _iniciar(banco, cfg, eid, alvos):
    ant = _trabalhos().get(eid)
    if ant and ant[0].is_alive():
        return
    parar = threading.Event()

    def rodar():
        try:
            LV.executar(banco, cfg, eid, alvos, None, parar)
        except Exception:  # noqa: BLE001 — registrado no log do levantamento
            pass
    t = threading.Thread(target=rodar, daemon=True)
    _trabalhos()[eid] = (t, parar)
    t.start()


def tela(cfg):
    banco = _banco(cfg.get("banco_levantamento", "dados/levantamento.db"))
    todos = carteira.carregar()
    st.write("Levanta **ações indenizatórias** contra as empresas abaixo em que a fase está **comprovada**: "
             "trânsito em julgado certificado, ou cumprimento de sentença (definitivo ou provisório). O DJEN descobre e traz as "
             "publicações; o DataJud confirma classe, assunto e movimentos. O que não for 100% claro vai para a aba **Revisar** "
             "do Excel, com o motivo.")
    nomes = {a.id: a.nome for a in todos}
    sel = st.multiselect("Empresas", [a.id for a in todos], default=[a.id for a in todos], format_func=lambda i: nomes[i])
    st.info("**Fonte da fase:** os autos são baixados do e-SAJ/eproc pela Central de Autos. Antes de iniciar, abra o Chrome da Central "
            "(`abrir_chrome.bat` na pasta da Central de Autos) e entre no e-SAJ e no eproc com o seu certificado. "
            "Se o tribunal pedir login ou código no meio, a plataforma espera você.")
    trib = st.multiselect("Tribunais do levantamento (busca, autos e planilha)", ["TJSP", "TJSC", "TJMS", "TJAM", "TJCE", "TJAL", "TJTO", "TJRS", "TJMG", "TJPR", "TJGO"],
                          default=["TJSP"], help="Só processos destes tribunais entram na busca e na planilha. Autos: e-SAJ e eproc.")
    ciclo = st.number_input("Processos por ciclo", min_value=0, max_value=20000, value=1000, step=100,
                            help="A cada ciclo: busca as publicações, faz a triagem, baixa e lê os autos dos de chance elevada, classifica e gera a planilha "
                                 "(pasta exportacoes). 0 = processa tudo de uma vez.")
    c1, c2 = st.columns(2)
    fim = c2.date_input("Até", date.today(), key="lev_fim")
    ini = c1.date_input("De", fim - timedelta(days=730), key="lev_ini")
    if st.button("Iniciar levantamento", type="primary", disabled=not sel):
        alvos = [a for a in todos if a.id in sel]
        eid = banco.nova([a.id for a in alvos], ini, fim, {"autos_tribunais": trib, "lote_ciclo": int(ciclo)})
        _iniciar(banco, cfg, eid, alvos)
        st.session_state["lev_eid"] = eid
        st.rerun()

    execs = banco.execucoes()
    if not execs:
        return
    rot = {r["id"]: f"nº {r['id']} — {r['criada_em'][:16]} — {r['status']} ({r['etapa']})" for r in execs}
    eid = st.selectbox("Levantamento", list(rot), format_func=lambda i: rot[i],
                       index=list(rot).index(st.session_state["lev_eid"]) if st.session_state.get("lev_eid") in rot else 0)
    ex = banco.execucao(eid)
    ids = json.loads(ex["alvos"])
    alvos = [a for a in todos if a.id in ids]
    t = _trabalhos().get(eid)
    rodando = bool(t and t[0].is_alive())
    b1, b2, b3 = st.columns(3)
    if not rodando and ex["status"] != "concluído" and b1.button("Continuar este levantamento"):
        _iniciar(banco, cfg, eid, alvos)
        st.rerun()
    if rodando and b2.button("Parar"):
        t[1].set()
    if b3.button("Atualizar"):
        st.rerun()

    @st.fragment(run_every=3 if rodando else None)
    def andamento():
        """Status ao vivo: atualiza sozinho a cada 3 s enquanto o levantamento roda."""
        e = banco.execucao(eid)
        tt = _trabalhos().get(eid)
        vivo = bool(tt and tt[0].is_alive())
        st.caption(f"Período {e['inicio']} a {e['fim']} · etapa: {e['etapa']} · {'🟢 em execução' if vivo else e['status']}")
        st.code("\n".join(banco.logs(eid, 15)) or "(sem registros ainda)")
        if rodando and not vivo:
            st.rerun()   # terminou: recarrega a página para mostrar tabelas e Excel finais

    andamento()
    if rodando:
        st.info("O levantamento está rodando; o andamento acima se atualiza sozinho. As tabelas e o Excel aparecem quando terminar "
                "(ou clique em Parar).")
        return
    tabs = LX.tabelas(banco, eid, alvos)
    st.subheader("Processos por chance")
    st.dataframe(tabs["Resumo por chance"], hide_index=True)
    st.dataframe(tabs["Resumo"], hide_index=True)
    if len(tabs["Resultado"]):
        st.dataframe(tabs["Resultado"][["Empresa ré", "Número do Processo", "Fase do Processo", "Tipo de Ação",
                                        "Último Valor de Condenação (R$)", "Valor Atualizado (R$)"]], hide_index=True)
    st.download_button("Baixar Excel", LX.gerar_excel(banco, eid, alvos), LX.nome_arquivo(eid),
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
