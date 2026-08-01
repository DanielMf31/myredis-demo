# myredis-demo

Backend de la **demo en vivo** de [myredis](https://github.com/DanielMf31/myredis-python):
una API HTTP fina (Python stdlib, **cero dependencias**) que reenvía comandos desde
la terminal de la web a una instancia real de myredis por TCP, de forma segura, y
devuelve el "viaje" del comando para animarlo.

```
web (terminal)  --POST /api/exec-->  demo-api  --RESP2/TCP-->  myredis :6380
                <----- JSON ---------           <--- +OK ------
```

## Probar en local (sin Docker)

Necesitas solo `python3`. Arranca myredis + la API:

```bash
./run-local.sh          # myredis en :6380, demo-api en http://localhost:8099
```

(Si moviste myredis, exporta `MYREDIS_SERVER=/ruta/al/server` antes.)

Pruébalo por consola:

```bash
curl -s localhost:8099/api/health
curl -s -X POST localhost:8099/api/exec -H 'Content-Type: application/json' \
     -d '{"command":"SET foo bar"}'
curl -s -X POST localhost:8099/api/exec -H 'Content-Type: application/json' \
     -d '{"command":"GET foo"}'
```

Y conecta la web (en `../portfolio`) apuntando el endpoint aquí:

```bash
PUBLIC_DEMO_API=http://localhost:8099 npm run dev
```

## Seguridad

myredis **no es una shell**: solo entiende sus comandos Redis, no ejecuta órdenes
del sistema. Aun así, la API aplica defensa en profundidad:

| Medida | Detalle |
|---|---|
| **Allowlist** | Solo los comandos implementados (`PING SET GET DEL EXISTS EXPIRE TTL PERSIST INCR DECR INCRBY DECRBY RPUSH LPUSH LPOP RPOP LLEN LRANGE`). Todo lo demás se rechaza. |
| **Sin ejecución de SO** | `shlex.split` solo tokeniza; no hay `os.system` / `subprocess` / `eval` en ningún sitio. |
| **Límites** | Longitud de comando (256), nº de args (16), longitud por arg (512), cuerpo HTTP (4 KB). |
| **Rate limit** | Token bucket por IP (30 ráfaga, 1/s). Detrás de Cloudflare usa `CF-Connecting-IP`. |
| **Timeouts** | Conexión/lectura contra myredis a 2 s. |

## Despliegue (Docker)

```bash
MYREDIS_SRC=/ruta/al/myredis/server docker compose up --build
```

El contenedor de myredis va **endurecido** (usuario no-root, `read_only`, `cap_drop: ALL`,
`no-new-privileges`, límites de memoria/PIDs) y **sin publicar el puerto 6380**: solo la
API habla con él por la red interna. Expón únicamente la API (8099) por tu Cloudflare
Tunnel como `redis-demo.monters.org`.

### Aislamiento entre visitantes (pendiente para público)

Ahora todos comparten el mismo keyspace. Para el público, elige una:
- **Sandbox compartido con reset** (lo más simple): reinicia el contenedor de myredis
  cada N minutos (cron / `docker restart`), con un aviso "se resetea solo".
- **Namespace por sesión**: prefijar claves con un id de sesión en la API.
- **Instancia efímera por sesión**: un myredis por sesión, reciclado por inactividad.
