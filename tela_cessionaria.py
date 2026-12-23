"""Aba 'Cessionária após trânsito' da interface (Streamlit)."""
from __future__ import annotations

import threading
from datetime import date

import streamlit as st

from radar.cessionaria import BancoCes, executar, gerar_excel, reprocessar, tabelas
from tela_advogados import _banco


@st.cache_resource
def _trabalhos():
    return {}


def _iniciar(cfg, banco, eid, alvos, fila=None, so_reprocessar=False):
    """Roda a busca (ou o reprocessamento) em segundo plano; com `fila`, roda as buscas uma após a outra."""
    ids = fila or [eid]
    if any(i in _trabalhos() and _trabalhos()[i][0].is_alive() for i in ids):
        return
    parar = threading.Event()

    def rodar():
        for i in ids:
            if parar.is_set():
                break
            try:
                if so_reprocessar:
                    reprocessar(banco, i, None, parar)
                else:
                    executar(banco, cfg, i, alvos, None, parar)
            except Exception:  # noqa: BLE001 — registrado no banco
                pass
    t = threading.Thread(target=rodar, daemon=True)
    for i in ids:
        _trabalhos()[i] = (t, parar)
    t.start()


def tela(cfg):
    banco = _banco(cfg.get("banco_advogados", "dados/advogados.db"))
    bc = BancoCes(banco)
    st.write("Todos os processos de uma **compradora de créditos judiciais**, qualquer que seja a parte contrária, com a "
             "verificação de que ela passou a figurar como credora **por cessão do crédito do autor, depois de decisão "
             "desfavorável à parte contrária transitada em julgado** — e todos os processos dos advogados indicados. "
             "Para cada processo: partes, fase, andamento atual e valores citados.")
    with st.form("ces_form"):
        ces_txt = st.text_area(
            "Cessionárias — uma por linha: NOME COMPLETO | como buscar no DJEN",
            "CREDFACIL COMPRA DE CRÉDITOS JUDICIAIS LTDA | CREDFACIL COMPRA\n"
            "ANTECIPEI PROCESSOS JUDICIAIS LTDA | ANTECIPEI PROCESSOS\n"
            "BB ATIVOS JUDICIAIS LTDA | BB ATIVOS JUDICIAIS", height=110,
            help="O termo de busca é um trecho presente em todas as grafias do nome. Cada cessionária vira uma busca "
                 "separada, e elas rodam uma após a outra. Ex.: 'CREDFACIL COMPRA' evita a 'CREDFACIL INTERMEDIACAO'.")
        advs = st.text_area("Advogados — todos os processos deles também entram (um por linha: NOME (OAB/UF)). "
                            "Opcional; ficam na primeira busca da lista.", "", height=70)
        c1, c2 = st.columns(2)
        ini = c1.date_input("Publicações de", date(2020, 1, 1), format="DD/MM/YYYY")
        fim = c2.date_input("até", date.today(), format="DD/MM/YYYY")
        ok = st.form_submit_button("Iniciar busca", type="primary")
    if ok:
        pedidos = []
        for linha in ces_txt.splitlines():
            if not linha.strip():
                continue
            nome, _, termo = linha.partition("|")
            termos = [t.strip() for t in (termo or nome).split(";") if t.strip()]
            pedidos.append((nome.strip(), termos))
        lista_adv = [a.strip() for a in advs.splitlines() if a.strip()]
        if not pedidos and not lista_adv:
            st.error("Informe ao menos uma cessionária ou um advogado.")
        else:
            pedidos = pedidos or [("Advogados", [])]
            ids = [bc.nova(nome, termos, lista_adv if k == 0 else [], ini, fim) for k, (nome, termos) in enumerate(pedidos)]
            _iniciar(cfg, banco, ids[0], None, fila=ids)
            st.session_state["ces_sel"] = ids[0]
            st.success(f"{len(ids)} busca(s) iniciada(s) em segundo plano (#{', #'.join(map(str, ids))}), uma após a outra.")

    execs = bc.execucoes()
    if not execs:
        st.info("Nenhuma busca ainda.")
        return
    st.divider()
    opc = {f"#{e['id']} · {e['cessionaria']} · {e['status']} ({e['etapa']})": e["id"] for e in execs}
    ids = list(opc.values())
    eid = opc[st.selectbox("Busca", list(opc), index=ids.index(st.session_state["ces_sel"])
                           if st.session_state.get("ces_sel") in ids else 0)]
    alvos = None
    rodando = eid in _trabalhos() and _trabalhos()[eid][0].is_alive()

    @st.fragment(run_every=4 if rodando else None)
    def andamento():
        e = bc.execucao(eid)
        vivo = eid in _trabalhos() and _trabalhos()[eid][0].is_alive()
        st.markdown(f"**Situação:** {e['status']} · etapa **{e['etapa']}**" + (" · rodando…" if vivo else ""))
        st.code("\n".join(bc.logs(eid, 8)) or "—", language=None)
        b1, b2 = st.columns(2)
        if vivo and b1.button("Parar", key="ces_parar"):
            _trabalhos()[eid][1].set()
        if not vivo and e["status"] != "concluída" and b2.button("Continuar de onde parou", key="ces_cont"):
            pendentes = [x["id"] for x in bc.execucoes()[::-1] if x["status"] != "concluída" and x["id"] >= eid]
            _iniciar(cfg, banco, eid, alvos, fila=pendentes or [eid])
            st.rerun()
        if not vivo and e["status"] == "concluída" and b2.button(
                "Reprocessar com as regras atuais (valor homologado, preço da cessão) — sem consultar o DJEN", key="ces_rep"):
            _iniciar(cfg, banco, eid, alvos, so_reprocessar=True)
            st.rerun()
    andamento()

    tabs = tabelas(banco, eid, alvos)
    todos, atende, adv = tabs["Cessionária — todos"], tabs["Cessionária — atendem"], tabs["Advogado(s) — todos"]
    if not todos.empty or not adv.empty:
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Processos da cessionária", f"{len(todos):,}".replace(",", "."))
        m2.metric("Atendem a todos os critérios", f"{len(atende):,}".replace(",", "."))
        m3.metric("Atendem parcialmente", int((todos["Situação"] == "Atende parcialmente").sum()))
        m4.metric("Processos do(s) advogado(s)", f"{len(adv):,}".replace(",", "."))
        val = tabs["Valor homologado x preço"]
        st.caption(f"Valor homologado x preço: {len(val)} processos da cessionária com preço da cessão, deságio ou valor "
                   "homologado citado nas publicações.")
        ver = st.radio("Mostrar", ["Cessionária — atendem", "Valor homologado x preço", "Cessionária — todos",
                                   "Advogado(s) — todos"], horizontal=True)
        vis = tabs[ver]
        if len(vis) > 3000:
            st.caption(f"Mostrando 3.000 de {len(vis):,} — o Excel traz todos.".replace(",", "."))
        st.dataframe(vis.head(3000), hide_index=True, width="stretch", height=440,
                     column_config={"Consulta DJEN": st.column_config.LinkColumn(display_text="abrir")})
    if st.button("Gerar Excel", key="ces_xlsx"):
        st.session_state[f"ces_x_{eid}"] = gerar_excel(banco, eid, alvos)
    if st.session_state.get(f"ces_x_{eid}"):
        st.download_button("Baixar Excel", st.session_state[f"ces_x_{eid}"], file_name=f"cessionaria_{eid}.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
