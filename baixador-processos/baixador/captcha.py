"""Ponte do captcha / código 2FA: o coletor pede, a tela mostra a imagem e VOCÊ digita a resposta.
A plataforma nunca lê nem resolve o captcha; só transporta o que você digitou. Não usa Telegram."""
from __future__ import annotations

import queue
import threading

_lock = threading.Lock()
_estado = {"id": 0, "numero": "", "instancia": 0, "imagem": "", "aviso": "", "ativo": False}
_respostas: "queue.Queue[str]" = queue.Queue()
ESPERA_MIN = 10


def pendente() -> dict:
    with _lock:
        return dict(_estado)


def responder(texto: str):
    _respostas.put(texto if texto is not None else "")


def pedir(numero: str, instancia: int, imagem_b64: str, aviso: str = "") -> str:
    """'' = pular o processo. Espera até ESPERA_MIN minutos."""
    with _lock:
        _estado.update(id=_estado["id"] + 1, numero=numero, instancia=instancia, imagem=imagem_b64, aviso=aviso, ativo=True)
    while not _respostas.empty():
        try:
            _respostas.get_nowait()
        except queue.Empty:
            break
    try:
        resp = _respostas.get(timeout=ESPERA_MIN * 60)
    except queue.Empty:
        raise TimeoutError(f"ninguém respondeu o captcha de {numero} em {ESPERA_MIN} min")
    finally:
        with _lock:
            _estado.update(numero="", imagem="", aviso="", ativo=False)
    if resp.strip().lower() in ("pular", "/pular"):
        return ""
    # resposta vazia (ex.: só "Enter" numa verificação de segurança resolvida na aba) vale " " para não ser tomada como "pular"
    return resp.strip() if resp.strip() else " "
