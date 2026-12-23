"""Aba 'Top advogados' da interface (Streamlit)."""
from __future__ import annotations

import json
import threading
from datetime import date, timedelta

import pandas as pd
import streamlit as st

from radar import carteira
from radar.advogados_db import BancoAdv
from radar.advogados_exec import PARAMS_PADRAO, alvos_ativos, excluir_setores, executar, setores_excluidos
from radar.advogados_export import COL_FAV, gerar_excel, tabelas


@st.cache_resource
def _banco(caminho):
    return BancoAdv(caminho)


@st.cache_resource
def _trabalhos():
    return {}  # eid -> (thread, evento de parada)


def _iniciar(cfg, banco, eid, alvos):
    trab = _trabalhos()
    t_ant = trab.get(eid)
    if t_ant and t_ant[0].is_alive():
        return
    parar = threading.Event()
    t = threading.Thread(target=lambda: _rodar(cfg, banco, eid, alvos, parar), daemon=True)
    trab[eid] = (t, parar)
    t.start()


def _rodar(cfg, banco, eid, alvos, parar):
    try:
        executar(banco, cfg, eid, alvos, None, parar)
    except Exception:  # noqa: BLE001 - erro já registrado no banco
        pass


def tela(cfg):
    banco = _banco(cfg.get("banco_advogados", "dados/advogados.db"))
    alvos_pre = carteira.carregar()
    st.write("Identifica os **advogados que mais ajuizaram ações contra as empresas mapeadas** e lista os processos "
             "deles que já têm **sentença ou fase posterior com decisão favorável aos autores**.")

    with st.form("adv_form"):
        sem_aereas = st.checkbox("Excluir as companhias aéreas", value=True,
                                 help="Gol, Azul, LATAM e demais empresas com setor 'aereo' no alvos.yaml ficam fora.")
        sel = st.multiselect("Empresas mapeadas (alvos.yaml)", [a.id for a in alvos_pre],
                             default=[a.id for a in alvos_pre if a.setor != "aereo"],
                             format_func=lambda i: next(a.nome for a in alvos_pre if a.id == i))
        c1, c2 = st.columns(2)
        ini = c1.date_input("Processos com publicações de", date.today() - timedelta(days=730), format="DD/MM/YYYY")
        fim = c2.date_input("até", date.today(), format="DD/MM/YYYY")
        with st.expander("Parâmetros (o padrão funciona; aumente para mais precisão, ao custo de tempo)"):
            p1, p2, p3 = st.columns(3)
            dias = p1.number_input("Dias de amostra por empresa", 2, 30, PARAMS_PADRAO["dias_amostra"])
            pags = p2.number_input("Páginas sorteadas por dia", 2, 50, PARAMS_PADRAO["paginas_por_dia"],
                                   help="Cada página tem 100 publicações.")
            ver = p3.number_input("Advogados conferidos pela OAB", 5, 60, PARAMS_PADRAO["candidatos_verificar"])
            p4, p5, p6 = st.columns(3)
            cont = p4.number_input("Advogados de autor dimensionados", 3, 20, PARAMS_PADRAO["advogados_contar"])
            apr = p5.number_input("Carteiras completas por empresa", 3, 10, PARAMS_PADRAO["aprofundar_por_empresa"],
                                  help="O top 3 de cada empresa sai destes. Um a mais serve de folga.")
            maxc = p6.number_input("Processos a completar por advogado × empresa", 0, 2000, PARAMS_PADRAO["max_completar_por_par"],
                                   help="Processos sem decisão nas publicações do advogado: busca as demais publicações "
                                        "do processo. 0 = não completar.")
        enviar = st.form_submit_button("Iniciar levantamento", type="primary")
    if enviar:
        if not sel:
            st.error("Escolha ao menos uma empresa.")
        elif fim < ini:
            st.error("A data final é anterior à inicial.")
        else:
            params = {**PARAMS_PADRAO, "dias_amostra": int(dias), "paginas_por_dia": int(pags),
                      "candidatos_verificar": int(ver), "advogados_contar": int(cont),
                      "aprofundar_por_empresa": int(apr), "max_completar_por_par": int(maxc), "completar_processos": int(maxc) > 0}
            if sem_aereas:
                params["excluir_setores"] = ["aereo"]
            eid = banco.nova(sel, ini, fim, params)
            _iniciar(cfg, banco, eid, alvos_ativos(banco.execucao(eid), alvos_pre))
            st.session_state["adv_sel"] = eid
            st.success(f"Levantamento #{eid} iniciado. Ele roda em segundo plano; pode acompanhar abaixo.")

    execs = banco.execucoes()
    if not execs:
        st.info("Nenhum levantamento ainda.")
        return
    st.divider()
    opc = {f"#{e['id']} · {e['inicio']} a {e['fim']} · {e['status']} ({e['etapa']})": e["id"] for e in execs}
    ids = list(opc.values())
    eid = opc[st.selectbox("Levantamento", list(opc), index=ids.index(st.session_state["adv_sel"])
                           if st.session_state.get("adv_sel") in ids else 0)]
    ex = banco.execucao(eid)
    rodando = eid in _trabalhos() and _trabalhos()[eid][0].is_alive()
    tem_aereas = any(a.setor == "aereo" for a in alvos_pre if a.id in json.loads(ex["alvos"]))
    if tem_aereas:
        fora = "aereo" in setores_excluidos(ex)
        novo = st.toggle("Excluir as companhias aéreas deste levantamento", value=fora, disabled=rodando,
                         help="Tira Gol, Azul e LATAM da contagem, do ranking, do Excel e das próximas etapas. "
                              "Os dados coletados continuam guardados; desligue para voltar a incluí-las.")
        if novo != fora:
            outros = [s for s in setores_excluidos(ex) if s != "aereo"]
            excluir_setores(banco, eid, outros + (["aereo"] if novo else []))
            st.session_state.pop(f"adv_xlsx_{eid}", None)
            st.rerun()
    alvos = alvos_ativos(ex, alvos_pre)

    @st.fragment(run_every=4 if rodando else None)
    def andamento():
        e = banco.execucao(eid)
        vivo = eid in _trabalhos() and _trabalhos()[eid][0].is_alive()
        st.markdown(f"**Situação:** {e['status']} · etapa **{e['etapa']}**" + (" · rodando…" if vivo else ""))
        st.code("\n".join(banco.logs(eid, 10)) or "—", language=None)
        b1, b2 = st.columns(2)
        if vivo and b1.button("Parar"):
            _trabalhos()[eid][1].set()
        sem_por_empresa = banco.precisa_atualizar(eid, [a.id for a in alvos])
        if not vivo and e["status"] != "concluída" and b2.button("Continuar de onde parou"):
            _iniciar(cfg, banco, eid, alvos)
            st.rerun()
        if not vivo and e["status"] == "concluída" and sem_por_empresa and b2.button(
                "Revisar: só trânsito em julgado atestado + valor da condenação atualizado (aproveita os dados já coletados)"):
            banco.atualizar(eid, status="em andamento")
            _iniciar(cfg, banco, eid, alvos)
            st.rerun()
    andamento()

    tabs = tabelas(banco, eid, alvos)
    emp = tabs["Top 3 por empresa"]
    if not emp.empty and "OAB(s)" in emp.columns:
        st.subheader("Top 3 por empresa")
        st.dataframe(emp.drop(columns=["Por que é advogado do autor"], errors="ignore"), hide_index=True, width="stretch")
        st.caption("Ranking calculado com todos os pares advogado × empresa já classificados.")
    top = tabs["Top advogados (geral)"]
    if not top.empty:
        st.subheader("Top 3 geral (todas as empresas somadas)")
        principais = top[top["Entra no top"] == "Sim"]
        st.caption("Top geral: soma dos processos de cada advogado contra as empresas em que a carteira foi levantada "
                   "(coluna 'Carteira levantada contra' no Excel).")
        cols = st.columns(max(1, len(principais)))
        for col, (_, r) in zip(cols, principais.iterrows()):
            col.metric(f"{r['Posição']}º · {r['Advogado']}", f"{r['Processos contra as empresas mapeadas']} processos",
                       f"{r[COL_FAV]} transitados contra a empresa")
            col.caption(f"OAB {r['OAB(s)']}")
            col.caption(r["Empresas com que se relaciona (processos)"])
        st.dataframe(tabs["Advogados x Empresas"], hide_index=True, width="stretch")
        fav = tabs["Transitados contra a empresa"]
        st.subheader(f"Processos com decisão desfavorável à empresa e trânsito em julgado atestado ({len(fav)})")
        if not fav.empty and "Valor atualizado (R$)" in fav.columns:
            tot = pd.to_numeric(fav.drop_duplicates("CNJ")["Valor atualizado (R$)"], errors="coerce")
            st.caption(f"Condenações com valor identificado: {tot.notna().sum()} de {fav['CNJ'].nunique()} processos · "
                       f"soma atualizada até hoje (condenação, cumprimento, acordo ou valor da causa): R$ {tot.sum():,.2f}".replace(",", "X").replace(".", ",").replace("X", "."))
        if not fav.empty:
            f1, f2 = st.columns(2)
            adv = f1.multiselect("Advogado", sorted(fav["Advogado"].unique()))
            emps = f2.multiselect("Empresa", sorted(fav["Empresa"].unique()))
            vis = fav
            if adv:
                vis = vis[vis["Advogado"].isin(adv)]
            if emps:
                vis = vis[vis["Empresa"].isin(emps)]
            if len(vis) > 5000:
                st.caption(f"Mostrando 5.000 de {len(vis):,} linhas — o Excel traz todas.".replace(",", "."))
            st.dataframe(vis.head(5000), hide_index=True, width="stretch", height=420,
                         column_config={"Link da decisão": st.column_config.LinkColumn(display_text="abrir"),
                                        "Link do processo": st.column_config.LinkColumn(display_text="abrir"),
                                        "Link da decisão do valor": st.column_config.LinkColumn(display_text="abrir")})
    else:
        cand = tabs["Candidatos avaliados"]
        if not cand.empty:
            st.caption("Ranking ainda em construção. Candidatos avaliados até agora:")
            st.dataframe(cand.head(30), hide_index=True, width="stretch")

    if st.button("Gerar Excel"):
        try:
            st.session_state[f"adv_xlsx_{eid}"] = gerar_excel(banco, eid, alvos)
        except Exception as e:  # noqa: BLE001
            st.error(f"Não consegui gerar o Excel: {e}")
    if st.session_state.get(f"adv_xlsx_{eid}"):
        st.download_button("Baixar Excel", st.session_state[f"adv_xlsx_{eid}"], file_name=f"top_advogados_{eid}.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    if not rodando and not top.empty:
        st.caption("Dados: " + ", ".join(f"{k}: {len(v)} linha(s)" for k, v in tabs.items() if k != "Metodologia"))
