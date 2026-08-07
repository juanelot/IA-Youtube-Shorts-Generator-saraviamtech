# Despliegue en VPS con Portainer + Traefik (Docker Swarm)

Guía concreta para `iayoutube.saraviamtech.com` en el Contabo Cloud VPS I SSD
(6 vCPU / 12 GB RAM / 250 GB), con la Traefik y la red `contabo` que ya tienes.

> **Swarm ignora `build:`.** A diferencia de un `docker compose up`, un stack de
> Swarm solo consume imágenes ya construidas. Por eso el paso 2 construye la
> imagen en el VPS antes de desplegar el stack.

---

## 1. Prepara el DNS

Un registro `A` para `iayoutube.saraviamtech.com` apuntando a la IP del VPS.
Compruébalo antes de seguir, o Let's Encrypt fallará al emitir el certificado:

```bash
dig +short iayoutube.saraviamtech.com
```

---

## 2. Construye la imagen en el VPS

```bash
ssh root@TU_IP

git clone https://github.com/juanelot/IA-Youtube-Shorts-Generator-saraviamtech.git /root/iayoutube-src
cd /root/iayoutube-src

# El modelo de Whisper se hornea en la imagen; cambiarlo requiere reconstruir.
docker build --build-arg WHISPER_MODEL=small -t iayoutube-shorts:latest .
```

Tarda **10-20 minutos**. Es normal: instala opencv y CTranslate2, descarga el
modelo Whisper (~460 MB para `small`) y **ejecuta la suite de render como gate**.
Si la imagen no puede generar un clip, el build se detiene ahí en vez de
desplegar algo roto. Al final verás:

```
  [ok  ] codec is H.264
  [ok  ] caption position matches within 3px — drift=0px
All render checks passed.
  [ok  ] SessionMiddleware runs outside the login gate
  [ok  ] GET / redirects instead of 500 — status=303 location=/login
All web checks passed.
```

Son **dos** suites: `test_render.py` prueba el pipeline de vídeo y `test_web.py`
recorre el login con la autenticación activada. La segunda existe porque un
equipo de desarrollo no tiene contraseña configurada y por tanto nunca ejecuta
ese camino: dos fallos llegaron al VPS justamente por ahí.

---

## 3. Crea el directorio de datos con los permisos correctos

El contenedor corre como usuario sin privilegios (uid `10001`). Si el directorio
del host pertenece a `root`, la app no podrá escribir y **todos los jobs
fallarán al guardar**:

```bash
mkdir -p /root/iayoutube-data
chown -R 10001:10001 /root/iayoutube-data
```

Ahí vivirán los clips, la caché de fuentes y transcripciones, los presets y las
subidas. Sobrevive a redeploys y a reconstrucciones de la imagen.

---

## 4. Genera las credenciales de acceso

**En tu máquina local**, dentro del proyecto:

```bash
python scripts/hash_password.py --secret
```

Devuelve dos líneas para el paso 5. La contraseña en claro nunca sale de tu
equipo: al servidor solo llega el hash pbkdf2.

```
SHORTS_PASSWORD_HASH=pbkdf2_sha256$240000$....
SHORTS_SECRET_KEY=....
```

`SHORTS_SECRET_KEY` **debe mantenerse estable**: si cambia, todas las sesiones
se invalidan y hay que volver a entrar.

---

## 5. Crea el stack en Portainer

**Stacks → Add stack**, nombre `iayoutube`, y pega el contenido de
[docker-compose.yml](docker-compose.yml) (o usa *Repository* apuntando al repo).

En **Environment variables** añade:

```
APP_HOST=iayoutube.saraviamtech.com

SHORTS_USERNAME=admin
SHORTS_PASSWORD_HASH=<el del paso 4>
SHORTS_SECRET_KEY=<el del paso 4>

LLM_PROVIDER=openai
OPENAI_API_KEY=<tu clave NUEVA de OpenAI>
OPENAI_MODEL=gpt-4o

WHISPER_MODEL=small
SHORTS_MAX_WORKERS=1
CPU_LIMIT=4
MEMORY_LIMIT=6G
```

> Usa las variables de entorno de Portainer, no pegues las claves dentro del
> compose: el compose está en GitHub y cualquier clave escrita ahí queda
> publicada. Si alguna clave se expone alguna vez, revócala y genera otra —
> una `sk-proj-` filtrada se explota en minutos.

**Deploy the stack.**

---

## 6. Comprueba

```bash
# El servicio debe quedar en 1/1
docker service ls | grep iayoutube

# Logs de arranque
docker service logs -f iayoutube_iayoutube

# Diagnóstico del entorno dentro del contenedor
docker exec $(docker ps -qf name=iayoutube) python scripts/doctor.py
```

Y en el navegador: `https://iayoutube.saraviamtech.com` → pantalla de login.

---

## 7. El problema que sí vas a tener: YouTube bloquea IPs de datacenter

`yt-dlp` funciona desde tu casa pero falla con frecuencia desde un VPS: YouTube
detecta rangos de datacenter y responde con un desafío. **No es un fallo del
proyecto y no se arregla reintentando.**

Por eso la UI tiene la pestaña **Subir archivo** junto a la de enlace: descargas
el video en tu equipo y lo subes (con barra de progreso, hasta 4 GB). Es el
camino fiable en un servidor.

Si aun así quieres usar enlaces, monta unas cookies de una sesión iniciada:

1. En **tu navegador**, con la sesión de YouTube abierta, exporta las cookies en
   formato Netscape con una extensión tipo *Get cookies.txt LOCALLY*. Guarda el
   archivo como `cookies.txt`.
2. Cópialo al VPS, fuera del directorio de datos para que no se sirva por HTTP:

   ```bash
   scp cookies.txt root@TU_IP:/root/iayoutube-cookies.txt
   chown 10001:10001 /root/iayoutube-cookies.txt
   chmod 600 /root/iayoutube-cookies.txt
   ```

3. Móntalo en el stack y apunta la variable a él:

   ```yaml
   volumes:
     - /root/iayoutube-data:/data
     - /root/iayoutube-cookies.txt:/cookies.txt:ro
   environment:
     - YTDLP_COOKIES=/cookies.txt
   ```

**Caducan.** Cuentan semanas, no meses, y cuando expiran vuelve el mismo error.
Un archivo que no existe se registra en el log en vez de ignorarse en silencio,
porque una ruta mal escrita se parece demasiado al bloqueo que intenta resolver.

En un equipo de escritorio existe además `YTDLP_COOKIES_FROM_BROWSER=chrome`
(o `firefox:default`), que las lee del navegador sin exportar nada. No sirve en
un servidor: no hay navegador del que leerlas.

La otra opción real es un **proxy residencial** de pago. Fiable y sin
mantenimiento manual, pero cuesta dinero.

---

## 8. Rendimiento esperado

Medido en un portátil; el VPS compartido será 2-3× más lento:

| Etapa | Local | VPS estimado |
|---|---|---|
| Whisper `base`, 15 min de audio | ~4 min | ~8-12 min |
| Whisper `small`, 15 min de audio | ~8 min | ~15-25 min |
| Render por clip (45 s) | ~1-2 min | ~3-5 min |

Los jobs corren en segundo plano con progreso en vivo por SSE: lanzas y vuelves.
La transcripción se cachea, así que **re-renderizar con otro estilo o recorte no
repite ese coste** — solo el render, que es la parte corta.

Si te resulta lento, reconstruye con `--build-arg WHISPER_MODEL=base`.

---

## 9. Gestión del disco

250 GB dan de sobra, pero el consumo crece si no lo miras:

| Artefacto | Tamaño típico |
|---|---|
| Video fuente 15 min @ 720p | ~45 MB |
| Transcripción (`.words.json`) | ~250 KB |
| Clip renderizado | 2-8 MB |
| Archivo subido | lo que pese el original |

```bash
du -sh /root/iayoutube-data/*

# Fuentes cacheadas de más de 30 días (los clips se conservan)
find /root/iayoutube-data/cache -type f -mtime +30 -delete

# Subidas de más de 7 días
find /root/iayoutube-data/uploads -type f -mtime +7 -delete
```

---

## 10. Actualizar

```bash
cd /root/iayoutube-src
git pull
docker build --build-arg WHISPER_MODEL=small -t iayoutube-shorts:latest .
docker service update --force --image iayoutube-shorts:latest iayoutube_iayoutube
```

`/root/iayoutube-data` no se toca: clips, caché, presets y ediciones sobreviven.

---

## Solución de problemas

**El servicio arranca pero Traefik da 404.**
Los labels de Traefik en Swarm van bajo `deploy.labels`, no a nivel de servicio
(este compose ya lo hace). Verifica también que el servicio esté en la red
`contabo`: `docker service inspect iayoutube_iayoutube | grep -A5 Networks`.

**Todos los jobs fallan al escribir.**
Permisos del bind mount. Ejecuta `chown -R 10001:10001 /root/iayoutube-data`.

**Login correcto pero vuelve a la pantalla de entrada.**
La cookie es `Secure` y estás entrando por HTTP. Entra por HTTPS.

**"Login is enabled but no password is configured".**
Falta `SHORTS_PASSWORD_HASH` en las variables del stack.

**El certificado no se emite.**
El DNS no resuelve todavía, o el `certresolver` no se llama
`letsencryptresolver` en tu Traefik. Compruébalo:
`docker service inspect traefik_traefik --format '{{json .Spec.TaskTemplate.ContainerSpec.Args}}'`

**El build falla en `scripts/test_render.py`.**
La imagen no puede renderizar — casi siempre falta `ffmpeg` o `libgl1`. El log
dice qué comprobación falló. Es intencionado que el build pare ahí.

**La subida de archivos grandes se corta.**
Traefik no limita el cuerpo por defecto, pero si tienes un middleware
`buffering` global, súbele `maxRequestBodyBytes` o excluye esta ruta.
