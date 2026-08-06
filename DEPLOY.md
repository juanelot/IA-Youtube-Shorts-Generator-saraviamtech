# Despliegue en VPS con Portainer + Traefik

Guía para publicar la app en un VPS que ya tiene Portainer y Traefik corriendo.
Probado contra un Contabo Cloud VPS I SSD (6 vCPU / 12 GB RAM / 250 GB).

---

## 1. Antes de empezar: datos que necesitas de tu servidor

Estos tres valores dependen de cómo esté configurado **tu** Traefik, y el stack
no puede adivinarlos. Sácalos así por SSH:

```bash
# Nombre de la red de Traefik (busca la que usa el contenedor de Traefik)
docker network ls
docker inspect traefik --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}'

# Nombres del entrypoint HTTPS y del resolver de certificados
docker inspect traefik --format '{{range .Config.Cmd}}{{println .}}{{end}}' | grep -E "entrypoint|certresolver|acme"
```

Anota:

| Dato | Valor típico | El tuyo |
|---|---|---|
| Red de Traefik | `traefik`, `proxy`, `web` | |
| Entrypoint HTTPS | `websecure`, `https` | |
| Cert resolver | `letsencrypt`, `myresolver` | |

Además necesitas un **subdominio apuntando a la IP del VPS** (registro `A`),
por ejemplo `shorts.tudominio.com`.

---

## 2. Genera las credenciales

En tu máquina local, dentro del proyecto:

```bash
python scripts/hash_password.py --secret
```

Te devuelve dos líneas. Guárdalas; van al paso 4.

```
SHORTS_PASSWORD_HASH=pbkdf2_sha256$240000$....
SHORTS_SECRET_KEY=....
```

La contraseña en claro nunca sale de tu máquina: al servidor solo llega el hash.
**`SHORTS_SECRET_KEY` debe mantenerse estable** — si cambia, todas las sesiones
se invalidan y hay que volver a entrar.

---

## 3. Crea el stack en Portainer

**Stacks → Add stack → Repository**

| Campo | Valor |
|---|---|
| Name | `shorts-generator` |
| Repository URL | `https://github.com/juanelot/IA-Youtube-Shorts-Generator-saraviamtech` |
| Repository reference | `refs/heads/main` |
| Compose path | `docker-compose.yml` |

Si el repositorio es privado, activa **Authentication** y usa un Personal Access
Token de GitHub con permiso `repo`.

---

## 4. Variables de entorno del stack

En la sección **Environment variables** de Portainer, añade (usa
[.env.docker.example](.env.docker.example) como referencia completa):

```
APP_HOST=shorts.tudominio.com
TRAEFIK_NETWORK=traefik
TRAEFIK_ENTRYPOINT=websecure
TRAEFIK_CERTRESOLVER=letsencrypt

SHORTS_USERNAME=admin
SHORTS_PASSWORD_HASH=<el del paso 2>
SHORTS_SECRET_KEY=<el del paso 2>
SHORTS_COOKIE_SECURE=1

LLM_PROVIDER=openai
OPENAI_API_KEY=<tu clave>
OPENAI_MODEL=gpt-4o

WHISPER_MODEL=small
SHORTS_MAX_WORKERS=1
MEMORY_LIMIT=6g
```

Pulsa **Deploy the stack**.

---

## 5. Qué esperar del primer build

El build tarda **10-20 minutos** en un VPS de 6 cores, y es normal: descarga
PyTorch/CTranslate2 y opencv, baja el modelo de Whisper (~460 MB para `small`) y
**ejecuta la suite de render como gate** — si la imagen no es capaz de generar un
clip, el build falla ahí en vez de en producción.

Verás en el log:

```
Building synthetic source in /tmp/shorts-test-...
  [ok  ] codec is H.264
  ...
All render checks passed.
```

La imagen final pesa ~1.5 GB con `small`.

---

## 6. Comprobaciones tras el deploy

```bash
# Salud del contenedor (debe decir healthy tras ~30 s)
docker ps --filter name=shorts-generator

# Diagnóstico del entorno dentro del contenedor
docker exec shorts-generator python scripts/doctor.py
```

Y en el navegador: `https://shorts.tudominio.com` → pantalla de login.

---

## 7. El problema que sí vas a tener: YouTube bloquea IPs de datacenter

`yt-dlp` funciona desde tu casa pero falla con frecuencia desde un VPS: YouTube
detecta rangos de datacenter y responde con un desafío. **No es un bug del
proyecto y no se arregla reintentando.**

Por eso la UI tiene una pestaña **Subir archivo** junto a la de enlace: descargas
el video en tu equipo y lo subes. Es el camino fiable.

Si prefieres seguir usando enlaces, opciones por orden de esfuerzo:

1. **Cookies del navegador.** Exporta las cookies de YouTube desde tu equipo y
   móntalas en el contenedor, luego pásalas a yt-dlp. Funciona un tiempo, hay
   que renovarlas.
2. **Proxy residencial.** Fiable pero de pago.
3. **Subir el archivo.** Sin dependencias externas, siempre funciona.

---

## 8. Rendimiento esperado en este VPS

Medido en un portátil (comparación orientativa; el VPS será 2-3× más lento):

| Etapa | Local | VPS estimado |
|---|---|---|
| Whisper `base`, 15 min de audio | ~4 min | ~8-12 min |
| Whisper `small`, 15 min de audio | ~8 min | ~15-25 min |
| Render por clip (45 s) | ~1-2 min | ~3-5 min |

Como los jobs corren en segundo plano con progreso en vivo por SSE, la lentitud
es tolerable: lanzas y vuelves. La transcripción se cachea, así que
re-renderizar con otro estilo **no** repite ese coste.

`SHORTS_MAX_WORKERS=1` es el valor recomendado: los renders son CPU-bound y dos
a la vez se estorban. Súbelo a `2` solo si vas a procesar videos distintos en
paralelo.

---

## 9. Gestión del disco

250 GB dan de sobra, pero el consumo crece sin límite si no lo miras:

| Artefacto | Tamaño típico |
|---|---|
| Video fuente 15 min @ 720p | ~45 MB |
| Transcripción (`.words.json`) | ~250 KB |
| Clip renderizado | 2-8 MB |
| Archivo subido | lo que pese el original |

Todo vive en el volumen `shorts-data`. Para limpiar lo antiguo:

```bash
# Ver consumo
docker exec shorts-generator du -sh /data/cache /data/jobs /data/uploads

# Borrar fuentes cacheadas de más de 30 días (los clips se conservan)
docker exec shorts-generator find /data/cache -type f -mtime +30 -delete

# Borrar subidas de más de 7 días
docker exec shorts-generator find /data/uploads -type f -mtime +7 -delete
```

---

## 10. Actualizar

Con el stack creado desde repositorio, Portainer tiene **Pull and redeploy**.
Marca *Re-pull image and redeploy* para que reconstruya con el último commit.

El volumen `shorts-data` no se toca: clips, caché y presets sobreviven.

---

## Solución de problemas

**El contenedor arranca pero Traefik da 404.**
La red del stack no es la de Traefik. Verifica `TRAEFIK_NETWORK` con
`docker network ls` y que la red esté declarada como `external`.

**Login correcto pero vuelve a la pantalla de entrada.**
La cookie es `Secure` y estás entrando por HTTP. Usa HTTPS, o pon
`SHORTS_COOKIE_SECURE=0` para una prueba en LAN.

**"Login is enabled but no password is configured".**
Falta `SHORTS_PASSWORD_HASH`. Genéralo con `scripts/hash_password.py`.

**El primer job se queda en "transcribiendo" mucho rato.**
Normal con `small` en CPU. Mira el progreso real en la barra: reporta segundos
de audio procesados. Si quieres velocidad, baja a `WHISPER_MODEL=base`.

**El build falla en `scripts/test_render.py`.**
La imagen no puede renderizar — casi siempre falta `ffmpeg` o `libgl1`. El log
del test dice qué comprobación falló. Es intencionado que el build se detenga
ahí en vez de desplegar algo roto.
