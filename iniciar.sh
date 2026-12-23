#!/usr/bin/env bash
# Radar de Cessão de Créditos - inicia a interface local (macOS/Linux)
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
streamlit run app.py --server.address localhost --browser.gatherUsageStats false
