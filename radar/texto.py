"""Normalização de textos e nomes."""
import html
import re
import unicodedata

_TAG = re.compile(r"<[^>]+>")
_ESPACOS = re.compile(r"\s+")
_CONTROLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def limpar_html(texto: str) -> str:
    if not texto:
        return ""
    texto = re.sub(r"(?i)<br\s*/?>|</p>|</div>", " ", texto)
    texto = _TAG.sub(" ", texto)
    texto = html.unescape(texto)
    texto = _CONTROLE.sub(" ", texto)
    return _ESPACOS.sub(" ", texto).strip()


def _char_sem_acento(ch: str) -> str:
    dec = unicodedata.normalize("NFKD", ch)
    base = "".join(c for c in dec if not unicodedata.combining(c))
    if len(base) != 1:
        return base[:1] if base else " "
    return base


class _Tabela(dict):
    """Tabela para str.translate: calcula cada caractere uma única vez (muito mais rápido que char a char)."""

    def __missing__(self, k):
        v = _char_sem_acento(chr(k))
        self[k] = v
        return v


_TAB = _Tabela()


def normalizar_preservando_posicoes(texto: str) -> str:
    """Minúsculas e sem acentos, com o MESMO comprimento do original.

    Assim, a posição de um termo encontrado no texto normalizado serve para
    recortar o trecho do texto original.
    """
    if texto.isascii():
        return texto.lower()
    return texto.translate(_TAB).lower()


def normalizar(texto: str) -> str:
    return _ESPACOS.sub(" ", normalizar_preservando_posicoes(texto or "")).strip()


_SUFIXOS = re.compile(
    r"\b(s\s*/?\s*a|ltda|eireli|me|epp|cia|companhia|e outros?|e outras?)\b"
)


def normalizar_nome(nome: str) -> str:
    """Nome de parte para comparação: sem acento, pontuação e sufixos societários."""
    n = normalizar(nome)
    n = re.sub(r"[^a-z0-9/ ]", " ", n)
    n = _SUFIXOS.sub(" ", n)
    return _ESPACOS.sub(" ", n).strip()


def so_digitos(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def formatar_cnj(numero: str) -> str:
    d = so_digitos(numero)
    if len(d) != 20:
        return numero or ""
    return f"{d[:7]}-{d[7:9]}.{d[9:13]}.{d[13]}.{d[14:16]}.{d[16:]}"
