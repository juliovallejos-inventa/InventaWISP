"""Serialización PHP mínima (arrays, strings, enteros, bool, null) para leer/escribir datos que
MikroWISP guarda con serialize() (p. ej. plantillas de configuración)."""


def loads(s: str):
    s = s or ""
    pos = 0

    def leer():
        nonlocal pos
        t = s[pos]
        if t == "N":
            pos += 2
            return None
        if t in "ib":
            fin = s.index(";", pos)
            v = int(s[pos + 2:fin])
            pos = fin + 1
            return bool(v) if t == "b" else v
        if t == "d":
            fin = s.index(";", pos)
            v = float(s[pos + 2:fin])
            pos = fin + 1
            return v
        if t == "s":
            c = s.index(":", pos + 2)
            n = int(s[pos + 2:c])
            ini = c + 2
            b = s[ini:].encode("utf-8")[:n].decode("utf-8", "ignore")
            pos = ini + len(b) + 2
            return b
        if t == "a":
            c = s.index(":", pos + 2)
            n = int(s[pos + 2:c])
            pos = c + 2
            out = {}
            for _ in range(n):
                k = leer()
                out[k] = leer()
            pos += 1
            return out
        raise ValueError(f"Formato no soportado en {pos}: {t}")

    return leer() if s else {}


def dumps(v) -> str:
    if v is None:
        return "N;"
    if isinstance(v, bool):
        return f"b:{int(v)};"
    if isinstance(v, int):
        return f"i:{v};"
    if isinstance(v, float):
        return f"d:{v};"
    if isinstance(v, dict):
        return f"a:{len(v)}:{{" + "".join(dumps(k) + dumps(x) for k, x in v.items()) + "}"
    v = str(v)
    return f's:{len(v.encode("utf-8"))}:"{v}";'
