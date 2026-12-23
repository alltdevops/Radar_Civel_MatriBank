"""Aba 'Autos TJSP (e-SAJ)' da interface (Streamlit)."""
from __future__ import annotations

import json
import threading

import pandas as pd
import streamlit as st

from radar import esaj
from radar.cessionaria import BancoCes
from tela_advogados import _banco


@st.cache_resource
def _trabalhos():
    return {}


def _iniciar(banco, eid, params, numeros=None, baixar=False):
    t_ant = _trabalhos().get(eid)
    if t_ant and t_ant[0].is_alive():
        return
    parar = threading.Event()

    def rodar():
        try:
            if baixar:
                esaj.executar_download(banco, eid, params, None, parar, numeros)
            else:
                esaj.executar(banco, eid, params, None, parar, numeros)
        except Exception:  # noqa: BLE001 — registrado no banco
            pass
    t = threading.Thread(target=rodar, daemon=True)
    _trabalhos()[eid] = (t, parar)
    t.start()


def _brl(v):
    return "" if v in (None, "") else "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def tela(cfg):
    banco = _banco(cfg.get("banco_advogados", "dados/advogados.db"))
    bc, be = BancoCes(banco), esaj.BancoEsaj(banco)
    st.write("Lê os **autos no e-SAJ do TJSP** com o seu login de advogado para achar, nos documentos, o **preço "
             "pago pela cessão** (contrato), o **valor cobrado** no cumprimento e o **valor homologado** pelo juízo. "
             "Também acha o **último valor da dívida antes da juntada do contrato de cessão**. "
             "Só as peças relevantes são abertas; nada é baixado para o disco.")
    with st.expander("Como usar (leia na primeira vez)", expanded=not esaj.chrome_conectado()):
        st.markdown(
            "1. Clique em **Abrir Chrome para login**. Abre uma janela do Chrome só para o e-SAJ.\n"
            "2. Nela, faça o login no e-SAJ como de costume: **Certificado digital** (token A3 conectado; na primeira "
            "vez o e-SAJ pede para instalar a extensão *Web Signer* nesse perfil) ou **CPF/senha**.\n"
            "3. Volte aqui, escolha a busca e clique em **Iniciar leitura**. Deixe a janela do Chrome aberta.\n"
            "4. O ritmo é lento de propósito (1 processo a cada ~1 minuto, limite diário) para respeitar o limitador "
            "de consultas do TJSP. Se a sessão cair ou aparecer uma verificação, a leitura pausa e espera você.\n"
            "5. Ao final, clique em **Aplicar aos resultados** e gere o Excel na aba *Cessionária após trânsito*.\n\n"
            "Cada pasta digital aberta fica registrada no e-SAJ em seu nome, como qualquer consulta sua. "
            "Contratos digitalizados (imagem) precisam do **Tesseract OCR** instalado no computador "
            f"({'encontrado ✓' if esaj.tesseract_disponivel() else 'não encontrado — instale pelo instalador do UB Mannheim, marcando o idioma Portuguese'}).")
    c1, c2 = st.columns([1, 3])
    if c1.button("Abrir Chrome para login"):
        st.info(esaj.abrir_chrome())
    c2.markdown("Chrome do e-SAJ: " + ("**conectado** ✓" if esaj.chrome_conectado() else "**não encontrado** — abra e faça o login"))

    execs = [e for e in bc.execucoes() if e["status"] == "concluída"]
    if not execs:
        st.info("Nenhuma busca de cessionária concluída ainda.")
        return
    opc = {f"#{e['id']} · {e['cessionaria']}": e["id"] for e in execs}
    eid = opc[st.selectbox("Busca da cessionária", list(opc))]
    lista = esaj.alvos(banco, eid)
    feitos = be.feitos(eid)
    st.caption(f"{len(lista)} processos desta cessionária no TJSP · {sum(1 for s in feitos.values() if s == 'ok')} já lidos · "
               f"{be.hoje(eid)} lidos hoje · {be.pastas_hoje()} pastas digitais abertas hoje (todas as buscas)")

    with st.form(f"esaj_form_{eid}"):
        a, b, c = st.columns(3)
        pmin = a.number_input("Pausa mínima entre processos (s)", 20, 600, esaj.PARAMS_PADRAO["pausa_min"])
        pmax = b.number_input("Pausa máxima (s)", 30, 900, esaj.PARAMS_PADRAO["pausa_max"])
        lim = c.number_input("Limite de processos por dia (0 = sem limite)", 0, 5000, esaj.PARAMS_PADRAO["limite_dia"])
        d1, d2 = st.columns(2)
        pastas = d1.number_input("Limite de pastas digitais por dia (0 = sem limite)", 0, 10000,
                                 esaj.PARAMS_PADRAO["pastas_dia"])
        auto = d2.checkbox("Se o TJSP bloquear (ou se houver limite), esperar e continuar sozinha", value=True)
        modo = st.radio("O que fazer", ["Buscar o último valor da dívida antes do contrato nos processos já lidos",
                                        "Ler os processos ainda não lidos (e reler os de versões antigas)",
                                        "Baixar a cópia integral (processo principal + cumprimento) dos processos com contrato"], index=0,
                        help="A busca do valor antes do contrato só abre as peças anteriores à juntada do contrato "
                             "(até 12 por processo), no processo do contrato e no principal.")
        reler = modo.startswith("Ler")
        baixar = modo.startswith("Baixar")
        teste = st.text_input("Ler só estes processos (teste) — números separados por vírgula; vazio = todos", "")
        ok = st.form_submit_button("Iniciar leitura", type="primary")
    vivo = eid in _trabalhos() and _trabalhos()[eid][0].is_alive()
    if ok and not vivo:
        if not esaj.chrome_conectado():
            st.error("Abra o Chrome pelo botão acima e faça o login no e-SAJ antes de iniciar.")
        else:
            numeros = [x.strip() for x in teste.split(",") if x.strip()] or None
            _iniciar(banco, eid, {"pausa_min": int(pmin), "pausa_max": int(max(pmax, pmin + 5)), "limite_dia": int(lim), "reler_antigos": reler, "so_antes": not reler,
                                    "pastas_dia": int(pastas), "retomar_auto": auto}, numeros, baixar)
            st.rerun()

    @st.fragment(run_every=5 if vivo else None)
    def andamento():
        v = eid in _trabalhos() and _trabalhos()[eid][0].is_alive()
        status, _ = be.estado(eid)
        st.markdown(f"**Situação:** {status or 'não iniciada'}" + (" · lendo…" if v else ""))
        st.code("\n".join(be.logs(eid, 10)) or "—", language=None)
        if v and st.button("Parar", key="esaj_parar"):
            _trabalhos()[eid][1].set()
    andamento()

    dl = esaj.downloads(banco, eid)
    if dl:
        tot = sum(a.get("bytes", 0) for _, _, d, _ in dl for a in json.loads(d).get("arquivos", []))
        with st.expander(f"Cópias integrais baixadas: {sum(1 for x in dl if x[1] == 'ok')} processos completos "
                         f"(principal + cumprimento) · {tot / 1e9:.2f} GB em {esaj.PASTA_AUTOS.resolve()}"):
            st.dataframe(pd.DataFrame([{"Processo": esaj.cnj_formatado(n), "Situação": s, "Baixado em": ts[:16].replace("T", " "),
                                        "Arquivos": "; ".join(f"{a['papel']}: {a['arquivo']} ({a.get('bytes', 0) / 1e6:.1f} MB)"
                                                              for a in json.loads(d).get("arquivos", [])),
                                        "Falta / erro": "; ".join(json.loads(d).get("faltou", [])) or json.loads(d).get("erro", "")}
                                       for n, s, d, ts in dl]), hide_index=True, width="stretch")
    res = be.resultados(eid)
    if res:
        linhas = []
        for numero, status, dados, ts in res:
            d = json.loads(dados)
            linhas.append({"Processo": esaj.cnj_formatado(numero), "Leitura": status, "Lido em": ts[:16].replace("T", " "),
                           "Preço no contrato": _brl(d.get("preco")), "Fls. contrato": d.get("fls_contrato", ""),
                           "Valor homologado": _brl(d.get("valor_homologado")), "Fls. homologação": d.get("fls_homologado", ""),
                           "Valor cobrado": _brl(d.get("valor_cobrado")),
                           "Último valor nos autos": _brl(d.get("ultimo_valor")), "Origem do último valor": d.get("ultimo_valor_tipo", ""),
                           "Antes do contrato": _brl(d.get("valor_antes")), "O que é (antes do contrato)": d.get("valor_antes_tipo", "") or d.get("valor_antes_busca", ""),
                           "Peça (antes do contrato)": d.get("valor_antes_peca", ""), "Peças lidas": str(d.get("pecas_lidas", "")),
                           "Autos": "; ".join(d.get("autos_lidos", [])), "Obs.": d.get("erro", "") or d.get("contrato_imagem_sem_ocr", "")})
        df = pd.DataFrame(linhas)
        m0, m1, m2, m3, m4 = st.columns(5)
        m0.metric("Com valor antes do contrato", int((df["Antes do contrato"] != "").sum()))
        m1.metric("Com preço do contrato", int((df["Preço no contrato"] != "").sum()))
        m2.metric("Com valor homologado", int((df["Valor homologado"] != "").sum()))
        m3.metric("Com valor cobrado", int((df["Valor cobrado"] != "").sum()))
        m4.metric("Com valor final (qualquer origem)", int(((df["Valor homologado"] != "") | (df["Último valor nos autos"] != "")
                                                           | (df["Valor cobrado"] != "")).sum()))
        st.dataframe(df, hide_index=True, width="stretch", height=380)
        if st.button("Aplicar aos resultados (atualiza valores e diferenças da busca)", disabled=vivo):
            n = esaj.aplicar(banco, eid)
            st.success(f"{n} processos atualizados. Gere o Excel na aba 'Cessionária após trânsito'.")
