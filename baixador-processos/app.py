"""Baixador de Processos — réplica da plataforma Radar com uma única aba.  Rodar com:  streamlit run app.py"""
import streamlit as st

from baixador import config

st.set_page_config(page_title="Baixador de Processos", page_icon="⚖️", layout="wide")
cfg = config.carregar()

st.title("Baixador de Processos")
st.caption("Baixa os autos integrais a partir de uma planilha e extrai situação, trânsito em julgado, baixa definitiva, valores atualizados e partes. "
           "Os resultados são leitura automática: revise os casos relevantes.")

(aba_baixar,) = st.tabs(["Baixar processos"])
with aba_baixar:
    from tela import tela
    tela(cfg)
