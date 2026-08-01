#!/usr/bin/env python3
"""Demo API para myredis — SOLO librería estándar, cero dependencias.

Hace de puente entre la terminal de la web y una instancia de myredis por TCP,
de forma segura, y devuelve el "viaje" del comando (bytes -> parseo -> respuesta)
para que la animación de la web reproduzca el comando REAL.

Seguridad (myredis NO es una shell; aun así, defensa en profundidad):
  - ALLOWLIST: solo los comandos implementados y seguros. Todo lo demás se rechaza.
  - shlex.split: tokeniza el texto (respeta comillas). NUNCA ejecuta nada en el SO.
  - Límites: longitud de comando, nº de argumentos, longitud de cada argumento.
  - Rate limit por IP (token bucket).
  - Timeout de conexión/lectura contra myredis.
No hay ningún os.system / subprocess / eval en todo el fichero: los argumentos
solo viajan dentro de un array RESP2 hacia myredis.

Ejecutar:  python3 demo_api.py     (lee host/puerto de variables de entorno)
"""
from __future__ import annotations

import json
import os
import shlex
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ------------------------------------------------------------------ config
MYREDIS_HOST = os.environ.get("MYREDIS_HOST", "127.0.0.1")
MYREDIS_PORT = int(os.environ.get("MYREDIS_PORT", "6380"))
API_HOST = os.environ.get("API_HOST", "127.0.0.1")
API_PORT = int(os.environ.get("API_PORT", "8080"))
# Orígenes CORS permitidos (la web). "*" para desarrollo local; en producción
# pon "https://monters.org".
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")

# Comandos permitidos (exactamente los implementados en myredis).
ALLOWLIST = {
    "PING", "SET", "GET", "DEL", "EXISTS", "EXPIRE", "TTL", "PERSIST",
    "INCR", "DECR", "INCRBY", "DECRBY",
    "RPUSH", "LPUSH", "LPOP", "RPOP", "LLEN", "LRANGE",
}

MAX_CMD_LEN = 256      # longitud máxima de la línea de comando
MAX_ARGS = 16          # nº máximo de tokens (comando + args)
MAX_ARG_LEN = 512      # longitud máxima de cada argumento
MYREDIS_TIMEOUT = 2.0  # segundos

# Rate limit por IP (token bucket).
RATE_CAPACITY = 30.0   # ráfaga máxima
RATE_REFILL = 1.0      # tokens por segundo
_buckets: dict[str, tuple[float, float]] = {}
_buckets_lock = threading.Lock()


def allow_request(ip: str) -> bool:
    now = time.monotonic()
    with _buckets_lock:
        tokens, last = _buckets.get(ip, (RATE_CAPACITY, now))
        tokens = min(RATE_CAPACITY, tokens + (now - last) * RATE_REFILL)
        if tokens < 1.0:
            _buckets[ip] = (tokens, now)
            return False
        _buckets[ip] = (tokens - 1.0, now)
        return True


# ------------------------------------------------------------------ RESP2
def resp_encode(args: list[str]) -> bytes:
    """Codifica un comando como array RESP2 de bulk strings."""
    out = b"*%d\r\n" % len(args)
    for a in args:
        b = a.encode("utf-8")
        out += b"$%d\r\n%s\r\n" % (len(b), b)
    return out


def _read_reply(f) -> tuple[object, bytes]:
    """Lee UNA respuesta RESP2 de un file-object. Devuelve (valor, bytes_crudos)."""
    raw = bytearray()
    line = f.readline()
    if not line:
        raise ConnectionError("myredis cerró la conexión")
    raw.extend(line)
    t, rest = line[:1], line[1:].rstrip(b"\r\n")
    if t == b"+":                       # simple string
        return rest.decode("utf-8", "replace"), bytes(raw)
    if t == b"-":                       # error
        return {"__error__": rest.decode("utf-8", "replace")}, bytes(raw)
    if t == b":":                       # integer
        return int(rest), bytes(raw)
    if t == b"$":                       # bulk string
        n = int(rest)
        if n == -1:
            return None, bytes(raw)
        data = f.read(n)
        crlf = f.read(2)
        raw.extend(data)
        raw.extend(crlf)
        return data.decode("utf-8", "replace"), bytes(raw)
    if t == b"*":                       # array
        n = int(rest)
        if n == -1:
            return None, bytes(raw)
        items = []
        for _ in range(n):
            val, sub = _read_reply(f)
            items.append(val)
            raw.extend(sub)
        return items, bytes(raw)
    raise ValueError("respuesta RESP inesperada")


def _escape(b: bytes) -> str:
    """Bytes -> string con \\r\\n visibles (para mostrar el cable en la web)."""
    return b.decode("utf-8", "replace").replace("\r", "\\r").replace("\n", "\\n")


def _human(value: object) -> str:
    """Representación legible tipo redis-cli de una respuesta decodificada."""
    if value is None:
        return "(nil)"
    if isinstance(value, dict) and "__error__" in value:
        return "(error) " + value["__error__"]
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return "(integer) " + str(value)
    if isinstance(value, list):
        if not value:
            return "(empty list)"
        return "\n".join(f"{i + 1}) {_human(v)}" for i, v in enumerate(value))
    return f'"{value}"'


def run_command(line: str) -> dict:
    """Valida y ejecuta una línea de comando contra myredis. Devuelve el 'viaje'."""
    line = line.strip()
    if not line:
        return {"ok": False, "error": "empty command"}
    if len(line) > MAX_CMD_LEN:
        return {"ok": False, "error": f"command too long (max {MAX_CMD_LEN} chars)"}

    try:
        parts = shlex.split(line)          # tokeniza; NO ejecuta nada
    except ValueError:
        return {"ok": False, "error": "could not parse command (unbalanced quotes?)"}
    if not parts:
        return {"ok": False, "error": "empty command"}
    if len(parts) > MAX_ARGS:
        return {"ok": False, "error": f"too many arguments (max {MAX_ARGS})"}
    if any(len(p) > MAX_ARG_LEN for p in parts):
        return {"ok": False, "error": f"argument too long (max {MAX_ARG_LEN} chars)"}

    cmd = parts[0].upper()
    args = parts[1:]
    if cmd not in ALLOWLIST:
        return {
            "ok": False,
            "error": f"command '{cmd}' is not allowed in this demo",
            "allowed": sorted(ALLOWLIST),
        }

    wire_req = resp_encode([cmd, *args])
    try:
        with socket.create_connection((MYREDIS_HOST, MYREDIS_PORT), timeout=MYREDIS_TIMEOUT) as s:
            s.settimeout(MYREDIS_TIMEOUT)
            s.sendall(wire_req)
            with s.makefile("rb") as f:
                value, wire_reply = _read_reply(f)
    except (OSError, ConnectionError) as e:
        return {"ok": False, "error": f"backend unavailable: {e}"}

    is_err = isinstance(value, dict) and "__error__" in value
    return {
        "ok": not is_err,
        "input": " ".join([cmd, *args]),
        "cmd": cmd,
        "args": args,
        "parsed": [cmd, *args],
        "resp2": _escape(wire_req),        # petición en el cable
        "replyWire": _escape(wire_reply),  # respuesta en el cable
        "reply": _human(value),            # legible (para la terminal)
        "result": value["__error__"] if is_err else _human(value),
    }


# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "myredis-demo/1.0"

    def _client_ip(self) -> str:
        # Detrás de Cloudflare, la IP real viene en CF-Connecting-IP.
        return self.headers.get("CF-Connecting-IP") or self.client_address[0]

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # preflight CORS
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:
        if self.path.rstrip("/") == "/api/health":
            self._json(200, {"ok": True, "service": "myredis-demo"})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        if self.path.rstrip("/") != "/api/exec":
            self._json(404, {"ok": False, "error": "not found"})
            return
        if not allow_request(self._client_ip()):
            self._json(429, {"ok": False, "error": "rate limit — slow down a bit"})
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
            n = min(n, 4096)  # nunca leer cuerpos enormes
            body = json.loads(self.rfile.read(n) or b"{}")
            command = str(body.get("command", ""))
        except (ValueError, TypeError):
            self._json(400, {"ok": False, "error": "invalid JSON body"})
            return
        self._json(200, run_command(command))

    def log_message(self, *args) -> None:  # silenciar el log ruidoso por request
        pass


def main() -> None:
    httpd = ThreadingHTTPServer((API_HOST, API_PORT), Handler)
    print(f"demo-api escuchando en http://{API_HOST}:{API_PORT}  ->  myredis {MYREDIS_HOST}:{MYREDIS_PORT}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\ndemo-api apagado")
        httpd.shutdown()


if __name__ == "__main__":
    main()
