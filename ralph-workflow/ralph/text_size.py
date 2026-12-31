from __future__ import annotations


def utf8_size(text: str) -> int:
    return len(text.encode("utf-8", errors="surrogatepass"))


__all__ = ["utf8_size"]
