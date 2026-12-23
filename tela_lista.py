"""Aba 'Valores de uma lista (autos)': lê nos autos do e-SAJ os valores finais de processos de uma planilha."""
from __future__ import annotations

import threading
from datetime import date

import streamlit as st

from radar import autos_lista as L
from radar import esaj
from tela_advogados import _banco


@st.cache_resource
def _trabalhos():
    return {}


def _iniciar(banco, lid, params):
    t_ant = _trabalhos().get(lid)
    if t_ant and t_ant[0].is_alive():
        return
    parar = threading.Event()

    def rodar():
        try:
            L.executar_lista(banco, lid, params, None, parar)
        except Exception:  # noqa: BLE001 — registrado no banco
            pass
    t = threading.Thread(target=rodar, daemon=True)
    _trabalhos()[lid] = (t, parar)
    t.start()


def tela(cfg):
    banco = _banco(cfg.get("banco_advogados", "dados/advogados.db"))
    bl = L.BancoLista(banco)
    st.write("Envie uma planilha com os processos (em cada linha, o **processo principal** e, se houver, o **cumprimento de "
             "sentença**). A plataforma abre os autos no **e-SAJ do TJSP** com o seu login (certificado A3) e lê as "
             "sentenças, acórdãos, decisões do cumprimento, planilhas, impugnações, depósitos e levantamentos para "
             "achar o **valor final**, o **índice e os juros do título** e o **valor atualizado até hoje**.")
    with st.expander("Como usar", expanded=not esaj.chrome_conectado()):
        st.markdown("1. Clique em **Abrir Chrome para login** e entre no e-SAJ com o **certificado digital A3** (token conectado).\n"
                    "2. Envie a planilha e clique em **Criar lista**.\n"
                    "3. Clique em **Iniciar leitura** e deixe a janela do Chrome aberta. Ritmo de ~1 processo por minuto.\n"
                    "4. Ao final (ou a qualquer momento), clique em **Gerar Excel**.\n\n"
                    "Processos no **eproc** (numeração 4xxxxxx-… e cumprimentos já migrados) ainda não são lidos por esta "
                    "aba: o principal de 1º grau no e-SAJ é lido no lugar, quando existir.")
    c1, c2 = st.columns([1, 3])
    if c1.button("Abrir Chrome para login", key="lista_chrome"):
        st.info(esaj.abrir_chrome())
    c2.markdown("Chrome do e-SAJ: " + ("**conectado** ✓" if esaj.chrome_conectado() else "**não encontrado** — abra e faça o login"))

    with st.form("nova_lista"):
        arq = st.file_uploader("Planilha com os processos (.xlsx)", type=["xlsx", "xls"])
        nome = st.text_input("Nome da lista", f"Lista {date.today():%d/%m/%Y}")
        if st.form_submit_button("Criar lista") and arq:
            itens = L.ler_planilha(arq)
            if not itens:
                st.error("Não encontrei números de processo (CNJ) na planilha.")
            else:
                lid = bl.nova(nome, itens)
                st.success(f"Lista #{lid} criada com {len(itens)} processos "
                           f"({sum(1 for i in itens if esaj.eh_eproc(i['principal']))} no eproc).")
    listas = bl.listas()
    if not listas:
        return
    opc = {f"#{x['id']} · {x['nome']} · {len(x['itens'])} processos · {x['status']}": x["id"] for x in listas}
    lid = opc[st.selectbox("Lista", list(opc))]
    vivo = lid in _trabalhos() and _trabalhos()[lid][0].is_alive()
    a, b, c = st.columns(3)
    pmin = a.number_input("Pausa mínima entre processos (s)", 20, 600, L.PARAMS_LISTA["pausa_min"], key="l_pmin")
    pmax = b.number_input("Pausa máxima (s)", 30, 900, L.PARAMS_LISTA["pausa_max"], key="l_pmax")
    if c.button("Iniciar leitura", type="primary", disabled=vivo):
        if not esaj.chrome_conectado():
            st.error("Abra o Chrome pelo botão acima e faça o login no e-SAJ antes de iniciar.")
        else:
            _iniciar(banco, lid, {"pausa_min": int(pmin), "pausa_max": int(max(pmax, pmin + 5))})
            st.rerun()

    @st.fragment(run_every=5 if vivo else None)
    def andamento():
        v = lid in _trabalhos() and _trabalhos()[lid][0].is_alive()
        st.markdown(f"**Situação:** {bl.lista(lid)['status']}" + (" · lendo…" if v else ""))
        st.code("\n".join(bl.logs(lid, 10)) or "—", language=None)
        if v and st.button("Parar", key="lista_parar"):
            _trabalhos()[lid][1].set()
    andamento()

    if st.button("Gerar Excel", key="lista_excel"):
        with st.spinner("Montando a planilha (baixa os índices do Banco Central na primeira vez do dia)…"):
            st.session_state[f"lista_xlsx_{lid}"] = L.exportar(banco, lid)
    if st.session_state.get(f"lista_xlsx_{lid}"):
        st.download_button("Baixar Excel", st.session_state[f"lista_xlsx_{lid}"], f"valores_nos_autos_lista_{lid}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        df = L.tabela(banco, lid)
        st.dataframe(df, hide_index=True, width="stretch", height=380)
