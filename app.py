"""Interface local do Radar de Cessão de Créditos.  Rodar com:  streamlit run app.py"""
from datetime import date, timedelta
import json

import pandas as pd
import streamlit as st

from radar import config
from radar.db import Banco
from radar.djen import ClienteDJEN
from radar.exportar import gerar_excel, gerar_excel_consolidado, tabela_processos
from radar import carteira
from radar.pipeline import analisar, executar_busca, executar_carteira
from radar.regras import Regras

st.set_page_config(page_title="Radar de Cessão de Créditos", page_icon="⚖️", layout="wide")
cfg = config.carregar()


@st.cache_resource
def banco(caminho):
    return Banco(caminho)


db = banco(cfg["banco"])


def regras():
    return Regras(cfg["regras"])


st.title("Radar de Cessão de Créditos")
st.caption("Fontes públicas (DJEN, DataJud) sobre processos contra as empresas mapeadas. "
           "Os resultados são indícios fortes para revisão humana.")

aba_lev, aba_adv, aba_ces, aba_esaj, aba_lista, aba_busca, aba_res, aba_regras, aba_cfg = st.tabs(
    ["Levantamento de créditos", "Top advogados", "Cessionária após trânsito", "Autos TJSP (e-SAJ)", "Valores de uma lista (autos)", "Cessão: nova busca",
     "Cessão: resultados", "Regras", "Configurações"])

with aba_lev:
    from tela_levantamento import tela as tela_lev
    tela_lev(cfg)

# ------------------------------------------------------------------ Top advogados
with aba_adv:
    from tela_advogados import tela
    tela(cfg)

with aba_ces:
    from tela_cessionaria import tela as tela_ces
    tela_ces(cfg)

# ------------------------------------------------------------------ Nova busca
with aba_esaj:
    from tela_esaj import tela as tela_esaj
    tela_esaj(cfg)

with aba_lista:
    from tela_lista import tela as tela_lista
    tela_lista(cfg)

with aba_busca:
    alvos_pre = carteira.carregar()
    with st.form("busca"):
        sel_alvos = st.multiselect(
            "Rés pré-cadastradas (alvos.yaml)", [a.id for a in alvos_pre],
            default=[a.id for a in alvos_pre],
            format_func=lambda i: next(f"{a.nome} · {a.setor}" for a in alvos_pre if a.id == i),
            help="Cada ré vira uma busca separada. Deixe vazio para buscar só a empresa do campo abaixo.")
        c1, c2 = st.columns([2, 1])
        alvo = c1.text_input("Outra empresa ré: nome ou CNPJ (opcional)",
                             placeholder="Ex.: 33.000.167/0001-01 ou Nome da Empresa")
        apelidos = c2.text_area("Outros nomes dessa empresa (um por linha)", height=68,
                                help="Variações como aparecem nos processos: abreviações, nome antigo etc.")
        c3, c4, c5 = st.columns(3)
        ini = c3.date_input("De", date.today() - timedelta(days=90), format="DD/MM/YYYY")
        fim = c4.date_input("Até", date.today(), format="DD/MM/YYYY")
        trib = c5.text_input("Tribunais (opcional)", placeholder="TJSP, TJRJ, TRT2…",
                             help="Deixe vazio para todos")
        modos = st.multiselect(
            "Tipos de busca", ["direcionada", "compradoras", "completa"], default=["direcionada", "compradoras"],
            help="'compradoras': procura as compradoras de créditos judiciais (ativos/créditos judiciais) como parte "
                 "e guarda os processos contra a ré — é a fonte dos indícios fortíssimos. "
                 "'direcionada': publicações da ré com termos de cessão. "
                 "'completa': todas as publicações da ré (lenta; bancos passam de 10 mil por dia).")
        c6, c7 = st.columns(2)
        modo = c6.radio("Aprofundar (trazer todas as comunicações do processo)",
                        ["candidatos", "todos", "nenhum"], horizontal=True,
                        help="'candidatos' = só processos com termo de cessão ou compradora/PJ nas partes.")
        desconhecido = c7.checkbox("Incluir processos em que não deu para saber o polo da ré", value=True)
        enviar = st.form_submit_button("Buscar", type="primary")

    if enviar:
        if not sel_alvos and not alvo.strip():
            st.error("Escolha ao menos uma ré pré-cadastrada ou informe outra empresa.")
        elif not modos:
            st.error("Escolha ao menos um tipo de busca.")
        elif fim < ini:
            st.error("A data final é anterior à inicial.")
        else:
            caixa = st.status("Executando a busca…", expanded=True)

            def prog(msg):
                caixa.write(msg)

            try:
                cli = ClienteDJEN(cfg["djen_url"], int(cfg["itens_por_pagina"]), float(cfg["pausa_segundos"]))
                tribs = [t.strip().upper() for t in trib.split(",") if t.strip()]
                ids = []
                if sel_alvos:
                    ids += executar_carteira(db, regras(), cli, sel_alvos, ini, fim, tribs, modo,
                                             config.chave_datajud_ativa(cfg), int(cfg["dias_por_janela"]), prog, modos)
                if alvo.strip():
                    ids.append(executar_busca(db, regras(), cli, alvo, apelidos.splitlines(), ini, fim, tribs, modo,
                                              desconhecido, config.chave_datajud_ativa(cfg), int(cfg["dias_por_janela"]),
                                              prog, modos))
                caixa.update(label=f"{len(ids)} busca(s) concluída(s)", state="complete")
                st.session_state["busca_sel"] = ids[0] if ids else None
                st.success("Abra a aba **Resultados** para revisar (ou baixe o consolidado da carteira lá).")
            except Exception as e:  # noqa: BLE001
                caixa.update(label="A busca falhou", state="error")
                st.exception(e)

# ------------------------------------------------------------------ Resultados
with aba_res:
    buscas = db.buscas()
    if not buscas:
        st.info("Nenhuma busca feita ainda.")
    else:
        with st.expander("Consolidado da carteira (só indícios fortíssimos e fortes de todas as buscas recentes)"):
            ultimas = {}
            for b in buscas:  # mais recente primeiro: fica a última busca concluída de cada ré
                if b["status"] == "concluída" and b["alvo"] not in ultimas:
                    ultimas[b["alvo"]] = b["id"]
            st.write(", ".join(f"{k} (#{v})" for k, v in ultimas.items()) or "—")
            # Gerado só quando pedido: montar o Excel a cada atualização da tela deixava tudo lento.
            if ultimas and st.button("Gerar consolidado"):
                try:
                    st.session_state["xlsx_consolidado"] = gerar_excel_consolidado(db, list(ultimas.values()))
                except Exception as e:  # noqa: BLE001 - um erro na exportação não pode esconder os resultados
                    st.error(f"Não consegui gerar o Excel: {e}")
            if st.session_state.get("xlsx_consolidado"):
                st.download_button("Baixar consolidado (Excel)", st.session_state["xlsx_consolidado"],
                                   file_name="radar_cessao_consolidado.xlsx",
                                   mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        opcoes = {f"#{b['id']} · {b['alvo']} · {b['inicio']} a {b['fim']} · {b['status']}": b["id"] for b in buscas}
        ids = list(opcoes.values())
        padrao = ids.index(st.session_state["busca_sel"]) if st.session_state.get("busca_sel") in ids else 0
        bid = opcoes[st.selectbox("Busca", list(opcoes), index=padrao)]
        df = tabela_processos(db, bid)

        if df.empty:
            st.warning("Esta busca não tem processos analisados.")
        else:
            cont = df["Indício de cessão"].value_counts()
            m = st.columns(5)
            for col, rot in zip(m, ["Indício fortíssimo", "Indício forte", "Indício moderado", "Indício fraco"]):
                col.metric(rot, int(cont.get(rot, 0)))
            m[4].metric("Processos", len(df))

            f1, f2 = st.columns([2, 1])
            classes = sorted(df["Indício de cessão"].unique(), key=lambda c: ("Indício" not in c, c))
            padrao_cls = [c for c in classes if c in ("Indício fortíssimo", "Indício forte")] or classes
            sel = f1.multiselect("Mostrar", classes, default=padrao_cls)
            filtro = f2.text_input("Filtrar por texto (parte, tribunal, termo)")
            vis = df[df["Indício de cessão"].isin(sel)]
            if filtro:
                mask = vis.astype(str).apply(lambda s: s.str.contains(filtro, case=False, na=False)).any(axis=1)
                vis = vis[mask]

            editado = st.data_editor(
                vis.drop(columns=["numero_processo"]),
                column_config={
                    "Revisão": st.column_config.SelectboxColumn(options=["", "Confirma", "Descarta", "Pendente"]),
                    "Link": st.column_config.LinkColumn(display_text="abrir"),
                    "Melhor trecho": st.column_config.TextColumn(width="large"),
                },
                disabled=[c for c in vis.columns if c not in ("Revisão", "Motivo da revisão")],
                hide_index=True, width="stretch", height=420, key=f"ed_{bid}")

            b1, b2, b3 = st.columns(3)
            if b1.button("Salvar revisões"):
                mapa = dict(zip(vis["CNJ"], vis["numero_processo"]))
                for _, r in editado.iterrows():
                    db.salvar_revisao(bid, mapa[r["CNJ"]], r["Revisão"], r["Motivo da revisão"])
                st.success("Revisões salvas.")
            if b2.button("Reanalisar com as regras atuais",
                         help="Aplica o regras.yaml de novo às comunicações já coletadas (as revisões são mantidas). "
                              "Também conclui uma busca que foi interrompida."):
                with st.spinner("Reanalisando…"):
                    resumo = analisar(db, regras(), bid, True, config.chave_datajud_ativa(cfg))
                    st.session_state.pop(f"xlsx_{bid}", None)
                    st.session_state.pop("xlsx_consolidado", None)
                    # Busca interrompida (Stop / janela fechada) fica "em andamento"; a reanálise conclui.
                    db.finalizar_busca(bid, "concluída", json.dumps(resumo, ensure_ascii=False))
                st.rerun()
            if b3.button("Gerar Excel desta busca"):
                try:
                    st.session_state[f"xlsx_{bid}"] = gerar_excel(db, bid)
                except Exception as e:  # noqa: BLE001
                    st.error(f"Não consegui gerar o Excel: {e}")
            if st.session_state.get(f"xlsx_{bid}"):
                b3.download_button("Baixar Excel", st.session_state[f"xlsx_{bid}"],
                               file_name=f"radar_cessao_busca_{bid}.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

            st.divider()
            st.subheader("Detalhe do processo")
            cnj = st.selectbox("Processo", vis["CNJ"].tolist())
            if cnj:
                lin = vis[vis["CNJ"] == cnj].iloc[0]
                st.markdown(f"**{lin['Indício de cessão']}** · {lin['Pontos']} pts — {lin['Motivo da classificação']}")
                st.markdown(f"**Polo ativo:** {lin['Polo ativo'] or '—'}  \n**Polo passivo:** {lin['Polo passivo'] or '—'}")
                ev = pd.read_sql_query(
                    "SELECT data, tipo_documento, grupo, termo, peso, trecho, link FROM evidencias "
                    "WHERE busca_id=? AND numero_processo=? ORDER BY data", db.con,
                    params=(bid, lin["numero_processo"]))
                if ev.empty:
                    st.caption("Nenhum termo encontrado no texto das comunicações.")
                for _, e in ev.iterrows():
                    with st.expander(f"{e['data']} · {e['tipo_documento'] or 'comunicação'} · {e['grupo']} ({e['peso']:+g})"):
                        st.write(e["trecho"])
                        if e["link"]:
                            st.markdown(f"[Inteiro teor]({e['link']})")
                dj = db.con.execute("SELECT datajud FROM processos WHERE busca_id=? AND numero_processo=?",
                                    (bid, lin["numero_processo"])).fetchone()
                if dj and dj[0]:
                    with st.expander("DataJud"):
                        st.json(json.loads(dj[0]))

# ------------------------------------------------------------------ Regras
with aba_regras:
    st.write("Edite os termos, pesos e limiares. Os termos são expressões regulares aplicadas ao texto "
             "em minúsculas e **sem acentos**. Depois de salvar, use *Reanalisar* na aba Resultados.")
    atual = open(cfg["regras"], encoding="utf-8").read()
    novo = st.text_area("regras.yaml", atual, height=520)
    teste = st.text_area("Testar com um trecho de despacho", placeholder="Cole aqui um texto para ver a pontuação")
    c1, c2 = st.columns(2)
    if c1.button("Salvar regras", type="primary"):
        erro = Regras.validar_yaml(novo)
        if erro:
            st.error(f"Regras inválidas: {erro}")
        else:
            open(cfg["regras"], "w", encoding="utf-8").write(novo)
            st.success("Regras salvas.")
    if c2.button("Testar trecho") and teste:
        r = regras().avaliar_texto(teste)
        st.metric("Pontos do texto", r.pontos)
        st.table(pd.DataFrame([{"Grupo": a.grupo, "Termo": a.termo, "Peso": a.peso} for a in r.achados]))

# ------------------------------------------------------------------ Configurações
with aba_cfg:
    with st.form("cfg"):
        usar_dj = st.checkbox("Consultar o DataJud (lento e instável; desligado por padrão)",
                              bool(cfg.get("usar_datajud")),
                              help="Acrescenta só um sinal fraco. Nos testes, a maior parte das consultas deu erro 429/504.")
        chave = st.text_input("Chave pública da API do DataJud (opcional)", cfg["chave_datajud"], type="password",
                              help="Fica na página 'API Pública' do DataJud no site do CNJ. Sem ela, o DataJud é ignorado.")
        c1, c2, c3 = st.columns(3)
        itens = c1.number_input("Itens por página (DJEN)", 10, 100, int(cfg["itens_por_pagina"]),
                                help="100 funcionou nos testes de 05/12/2026")
        pausa = c2.number_input("Pausa entre chamadas (s)", 0.2, 5.0, float(cfg["pausa_segundos"]), step=0.1)
        janela = c3.number_input("Dias por janela de busca", 1, 31, int(cfg["dias_por_janela"]))
        if st.form_submit_button("Salvar"):
            cfg.update(usar_datajud=usar_dj, chave_datajud=chave.strip(), itens_por_pagina=int(itens), pausa_segundos=float(pausa),
                       dias_por_janela=int(janela))
            config.salvar(cfg)
            st.success("Configurações salvas.")
