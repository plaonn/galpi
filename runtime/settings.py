"""Public configuration. Never infer callback hosts or client identities from requests."""

import os
import re

HOST = r"https://[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
ORIGINS = {}
for name in ("ChatGPT", "Claude"):
    origin = os.getenv(f"GALPI_{name.upper()}_ORIGIN")
    if origin is not None:
        if not re.fullmatch(HOST, origin):
            raise ValueError(f"invalid HTTPS origin for {name}")
        ORIGINS[name] = origin

LOGIN_COOKIE = os.getenv("GALPI_LOGIN_COOKIE", "__Host-galpi_login")
if not re.fullmatch(r"__Host-[A-Za-z0-9_-]+", LOGIN_COOKIE):
    raise ValueError("invalid GALPI_LOGIN_COOKIE")

CLIENT = os.getenv("GALPI_MOBILE_CLIENT", "Mobile")
if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", CLIENT) or CLIENT in ("ChatGPT", "Claude"):
    raise ValueError("invalid GALPI_MOBILE_CLIENT")
PREISSUED = {}
callback = os.getenv("GALPI_MOBILE_CALLBACK")
if callback is not None:
    if not re.fullmatch(HOST + r"(?:/[A-Za-z0-9_-]+)+", callback):
        raise ValueError("invalid GALPI_MOBILE_CALLBACK")
    PREISSUED[CLIENT] = callback

# Accept legacy palette labels without putting arbitrary class names in the DOM.
PALETTES = {name: name for name in ("lark", "chatgpt", "claude", "spruce")}
for palette in ("lark", "spruce"):
    alias = os.getenv(f"GALPI_{palette.upper()}_ALIAS")
    if alias:
        if alias in PALETTES and PALETTES[alias] != palette:
            raise ValueError("ambiguous palette alias")
        PALETTES[alias] = palette
