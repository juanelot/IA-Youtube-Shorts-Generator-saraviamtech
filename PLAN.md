# PLAN — Interfaz web estilo Opus Clip para AI-Youtube-Shorts-Generator

> Generado el 2026-08-05 a partir de una auditoría multi-agente del código real
> (6 agentes: mapa del código, inventario de features de Opus Clip, 2 propuestas de
> arquitectura independientes, auditoría de factibilidad contra el código, juez).
> Propuesta ganadora: **A (pragmática, un solo proceso)** — 84 vs 69 — con las
> mejores ideas de la propuesta B injertadas.

---

## 1. Objetivo

Una interfaz web donde el usuario:

1. Pega un link de YouTube (o sube un archivo) y lanza el pipeline
2. Ve el progreso en vivo por etapa (descarga → whisper → LLM → render por clip)
3. Ve la galería de clips generados con score viral, hook y razón
4. **Personaliza estilos de subtítulos** (fuente, colores, stroke, posición, presets) con preview fiel
5. Re-recorta y re-renderiza clips individuales sin re-correr el pipeline completo
6. Edita el **texto** de los subtítulos (corregir errores de Whisper)

Despliegue: **dual-target** — la misma app corre en local (Windows, `uvicorn web.app:app`
directo sobre el venv, sin Docker) y en el **VPS Contabo (Linux)** vía Docker.
Un solo código, dos entornos; ninguna fase es exclusiva de un entorno salvo la 5 (deploy).

---

## 2. Decisión de arquitectura (mi recomendación)

**Un solo proceso Python. Sin base de datos. Sin colas externas. Un contenedor Docker.**

| Capa | Elección | Por qué |
|---|---|---|
| Backend | FastAPI + uvicorn, paquete nuevo `web/` que **importa** `shorts_generator/` | El CLI sigue intacto; verificado que fastapi/uvicorn instalan en el venv Python 3.14 sin compilar |
| Jobs | `ThreadPoolExecutor(max_workers=1)` en proceso + `job.json` persistido por evento | Usuario único; ffmpeg/OpenCV/whisper liberan el GIL; cero infra extra |
| Progreso | **Server-Sent Events (SSE)** con replay por `Last-Event-ID` | Unidireccional (server→client), auto-reconecta, mismo puerto HTTP; WebSocket no aporta nada aquí |
| Frontend | **Vite + React SPA** servida estática por FastAPI (`/` → `web/dist`) | Ya conoces React; sin SSR ni segundo proceso Node en producción |
| Archivos | `/files/*` → `output/jobs/` (mp4, previews, manifiestos) | StaticFiles de FastAPI |
| Estado | `output/jobs/<job_id>/job.json` + `clips.json` (manifiesto por job) | Refresh/restart recupera resultados; SQLite solo si la librería crece (no ahora) |
| Modo | La UI usa **solo `--mode local`** | El modo API devuelve URLs remotas sin word-timestamps ni re-render posible |

### El punto crítico: fidelidad del preview de subtítulos

**Regla: el único renderer que define la verdad es el código PIL existente. El preview lo llama, no lo imita.**

1. Extraer `_draw_tiktok_subtitle` / `_wrap_words` de sus closures ([local/clipper.py:111-202](shorts_generator/local/clipper.py)) a funciones puras a nivel de módulo, parametrizadas por un dataclass `SubtitleStyle`.
2. El burn final **y** el endpoint `GET /api/jobs/{id}/clips/{cid}/preview.png?t=<seg>&style=<json>` llaman **la misma función** → frame pixel-idéntico al resultado en ~100-300ms. Fidelidad por construcción.
3. UX: tira de 3 frames (inicio, momento más denso, mitad) refetch con debounce ~300ms; mientras se arrastra un slider, overlay `<canvas>` aproximado etiquetado "aprox" que se reemplaza por los frames PIL al soltar.
4. Injerto de la propuesta B: `layout_captions()` pura en el servidor que devuelve cajas por-palabra (ventana temporal, font_px, x/y/w/h calculadas con PIL `getbbox`) + la TTF servida como webfont → overlay `<canvas>` animado sobre el `<video>` sincronizado a `currentTime`. El layout sigue siendo autoridad de Python; el canvas solo dibuja cajas ya resueltas.
5. Botón "Preview render": proxy 360p ultrafast del clip completo en segundos, para juzgar el ritmo de la animación sin pagar el render final.

```python
@dataclass
class SubtitleStyle:
    font_path: str            # hoy: Impact hardcodeado
    font_scale: float         # hoy: crop_w // 10 con shrink-loop
    base_color: tuple         # hoy: (255, 255, 255)
    active_color: tuple       # hoy: (255, 230, 0)
    stroke_width: int         # hoy: max(2, font_size // 14)
    stroke_color: tuple       # hoy: (0, 0, 0)
    group_size: int           # hoy: 4 palabras
    margin_bottom_pct: float  # hoy: 0.08
    h_padding_pct: float      # hoy: 0.06
    line_spacing: int         # hoy: +4
```

---

## 3. Fases

### Fase 0 — Pipeline web-ready — ✅ COMPLETADA (2026-08-05)

Bugs reales encontrados por la auditoría en el código actual:

- [x] **Fix caché de words**: `output/cache/<source>.words.json` es ahora el caché canónico (segmentos + word-timestamps); el `.srt` es un export derivado. Un `.srt` legacy fuerza re-transcripción en vez de renderizar sin subtítulos. Verificado: 2662 word-timestamps persistidos
- [x] **H.264 reproducible en navegador**: se eliminó el writer `mp4v` y el archivo silencioso intermedio; los frames se envían por pipe a ffmpeg → **un solo encode** a `libx264 -pix_fmt yuv420p -movflags +faststart`. Sin doble encode, sin pérdida de calidad (mejor que lo planeado, adelanta parte de Fase 4)
- [x] **Dirs por job**: `output/cache/` (fuentes + transcripciones, compartidas) vs `output/jobs/<job_id>/` (clips). `LOCAL_OUTPUT_DIR` resuelto contra la raíz del proyecto, no el CWD. El caché viejo en `output/` se sigue detectando (sin re-descargas)
- [x] **Manifiesto `clips.json`** por job con `clip_id` (uuid8), versión, tiempos, score y ruta relativa; nombres `clip_<id>_v001.mp4` — se acabó el sobreescribir `short_01.mp4`
- [x] **`-ss`/`-to` antes de `-i`** en `_cut_subclip` (input seeking)
- [x] **Clamp de tiempos del LLM** (`clamp_highlights`) contra el duration real vía ffprobe; descarta highlights inválidos con log explícito
- [x] stderr de ffmpeg capturado y propagado en las excepciones; `runtime.preflight()` falla antes de descargar/transcribir si falta ffmpeg
- [x] **Export a resolución real**: nuevo flag `--output-height 1920` → 1080×1920 exacto (verificado). Antes salía 404×720
- [x] `Pillow` y `numpy` declarados en `requirements-local.txt` (antes se instalaban por casualidad)
- [x] `--output-json` escribe UTF-8 explícito (antes crasheaba con transcripciones no-ASCII en Windows)
- [x] Corrida CLI de regresión completa verificada: H.264 / yuv420p / AAC, subtítulos quemados, manifiesto correcto

**Extra no planeado — base multiplataforma** (Windows + macOS + Linux, requisito del deploy dual):

- [x] `shorts_generator/runtime.py`: ffmpeg/ffprobe resueltos por `FFMPEG_BINARY` → PATH → rutas típicas por OS → wheel `imageio-ffmpeg`. Fuentes por **familia lógica** (`impact`, `bold-sans`, `geometric`, `condensed`) con fuentes portables ganando sobre las del sistema
- [x] `shorts_generator/workspace.py`: layout de archivos, ids, versiones, JSON atómico (`os.replace`), rutas relativas con `/` en los manifiestos
- [x] `scripts/fetch_fonts.py`: descarga 4 fuentes OFL portables (Anton, Archivo Black, Poppins, Bebas Neue)
- [x] `scripts/doctor.py`: diagnóstico de entorno con exit code (sirve para gate de Docker/CI)
- [x] Fuente faltante ahora lanza error explícito en vez de renderizar sin subtítulos en silencio

**Optimizaciones de Fase 4 adelantadas** (recomendación del juez — la latencia de render domina la UX del editor):

- [x] Grupos de subtítulos precomputados una vez por clip + búsqueda binaria (antes: scan O(todas-las-palabras) **por frame**)
- [x] `stroke_width` nativo de PIL (antes: ~80 `draw.text` desplazados por palabra)
- [x] Encode único (antes: mp4v + re-encode)

**Nota de portabilidad**: en Windows el default de subtítulos pasa de Impact a Anton, porque las fuentes portables ganan sobre las del sistema. Es el cambio deliberado que hace que un preset se vea idéntico en Windows, macOS y el VPS.

### Fase 1 — Backend de jobs + SPA mínima — ✅ COMPLETADA (2026-08-06)

- [x] `web/app.py`: `POST /api/jobs` + snapshot + historial + `/api/models` + `/api/fonts` + `/api/health`; docs OpenAPI automáticas en `/docs`
- [x] `shorts_generator/progress.py`: callback de etapas enhebrado por pipeline/downloader/transcriber/clipper + `progress_hooks` de yt-dlp + progreso por-frame en `_reframe_vertical` + progreso real de whisper (aprovechando que `faster-whisper` entrega segmentos de forma perezosa) — la etapa más lenta por fin reporta avance
- [x] SSE: `GET /api/jobs/{id}/events` con ids, replay por `Last-Event-ID`, detección de desconexión y `X-Accel-Buffering: no` para no romperse detrás de nginx en el VPS
- [x] `web/jobs.py`: `ThreadPoolExecutor(max_workers=1)`, `job.json` persistido tras cada evento, recuperación de jobs huérfanos al arrancar (`running` → `failed (interrupted)`), transcript recortado del payload que va al navegador
- [x] Static: `/` → `web/static`, `/files` → `output/` (clips servidos con `video/mp4`)
- [x] SPA: formulario + checklist de etapas con barras en vivo + galería con `<video>`, score, hook, timestamps, descarga + historial persistente
- [x] Verificado end-to-end: job vía API → SSE → 2 clips H.264 720×1280 servidos por HTTP

**Extra no planeado — selección de modelo por job.** El modelo débil por defecto
(`gpt-4o-mini`) hizo fallar dos corridas devolviendo clips de 3-13s que el filtro
de duración descartaba por completo. Se añadió:
- `make_llm(provider, model)` en `local/llm.py` — modelo por corrida sin tocar el `.env`
- Selector en la UI, flags `--llm-provider` / `--llm-model` en el CLI, campos en la API
- **Error honesto**: antes decía "el generador devolvió cero clips" cuando en realidad
  el filtro de duración había descartado todo. Ahora distingue ambos casos y dice qué hacer

**Desvío del plan — frontend sin build.** El plan decía Vite + React; se implementó
un HTML/CSS/JS de un solo archivo, sin framework ni build step. Razones: la imagen
Docker del VPS queda solo-Python (sin stage de Node), funciona idéntico en los 3
sistemas, y la superficie de Fase 1 es un formulario + checklist + galería. Se
reevalúa en Fase 2, cuando el editor de estilos justifique el framework.

### Fase 2 — Sistema SubtitleStyle + editor con preview fiel — ✅ COMPLETADA (2026-08-06)

- [x] `shorts_generator/subtitles.py`: dataclass `SubtitleStyle` (13 knobs) + funciones puras `build_groups` / `layout` / `draw`, con defaults que reproducen el look anterior
- [x] **Test de frame dorado**: render antes vs después del refactor comparado en 3 timestamps → **0 píxeles de diferencia**. Solo entonces se expusieron los controles
- [x] `GET /api/fonts` + `/api/fonts/file` (sirve la TTF para el canvas); fuente faltante = error explícito
- [x] `GET /api/preview/frame.png`: un frame dibujado por **la misma función** que quema el video. Verificado: la palabra activa cae a 1px de distancia entre preview y video real (H.264 lossy), y **0px** sobre fuente sin pérdida
- [x] Presets: `output/styles/` con CRUD + 4 built-in (`classic`, `boxed`, `lower-third`, `punch`); acciones "aplicar a este clip" y "aplicar a todos"
- [x] `POST /api/preview/frames`: devuelve cajas por palabra calculadas con PIL (`caption_track`) — la base del overlay animado de canvas (injerto B)
- [x] **Re-render por clip** (adelantado de Fase 3): reutiliza fuente y transcripción cacheadas, sin descarga/whisper/LLM; versiona a `_v002.mp4` sin pisar el anterior
- [x] `scripts/test_render.py`: regresión autocontenida (video sintético con ffmpeg, sin red ni API keys) que verifica códec, dimensiones, subtítulos quemados, los 4 presets y la fidelidad preview↔video

**Optimización crítica descubierta al medir.** El preview tardaba 2.3–5.7 s porque
la fuente descargada es **AV1**, cuyo decode por software es caro. Dos cambios:
- `grab_frame` usa ffmpeg con input-seeking en vez del seek posicional de OpenCV (~3× más rápido)
- **Caché LRU del frame decodificado**: el primer preview cuesta ~1.9 s, y cada cambio
  de estilo posterior **90–98 ms** — que es lo que hace usable arrastrar un slider

**Bug encontrado y corregido durante la verificación.** Un re-render parcial
sobreescribía `clips.json` con solo los clips re-renderizados, borrando del
manifiesto los que no se tocaron. Ahora `_update_manifest` fusiona por `clip_id`.

**Nota de fidelidad honesta.** Los subtítulos del preview son exactos; el
*encuadre* es orientativo, porque el seguimiento de cara con suavizado solo
existe durante el render secuencial y no puede reconstruirse desde un frame
suelto. La UI lo dice explícitamente.

### Fase 3 — Re-trim + edición de texto por clip — ✅ COMPLETADA (2026-08-06)

- [x] `POST /api/jobs/{id}/rerender` (adelantado en Fase 2) — reutiliza `source` y `words.json` cacheados, sin download/whisper/LLM; sub-job con su propio SSE
- [x] Salidas versionadas `clip_<id>_v002.mp4`; la versión anterior se conserva. Verificado: v001 y v002 coexisten en disco
- [x] **UI de trim**: dos sliders ligados al `<video>`, con "Ajustar a palabras" y "Recorte original". Verificado: recorte 45.0-66.9s → 50.34-67.20s produjo un clip de **16.866 s** (esperado 16.86)
- [x] **Handles a límites de palabra**: `GET .../snap?t=&edge=` — `t=50.3 → 50.34` (inicio de palabra), `t=66.9 → 67.2` (fin de palabra)
- [x] **Edición de texto**: `shorts_generator/captions.py` + `GET/PUT/DELETE .../captions`. Las palabras editadas se guardan en `words_<clip_id>.json` **junto al clip**; la transcripción canónica queda intacta (verificado: conserva sus 2662 palabras originales y no contiene el texto editado)
- [x] Reglas implementadas y testeadas: reemplazo 1→N reparte la duración del slot equitativamente (0.4 s → 3 × 0.133 s); borrar una palabra deja hueco sin desplazar las demás; la pertenencia a un recorte se decide por el **punto medio** de la palabra, así ninguna queda cortada por la mitad
- [x] **Cancelación cooperativa**: `POST /api/jobs/{id}/cancel`, comprobada entre etapas y cada 30 frames del render; `RenderCancelled` mata ffmpeg en vez de esperarlo, conserva los clips ya terminados y limpia los temporales. Verificado: job → `cancelled`, manifiesto intacto, cero `.cut.mp4`/`.silent.mp4` huérfanos
- [x] `scripts/test_render.py` ampliado a **18 checks**, incluyendo "las palabras editadas son exactamente las que se queman" con drift de **0 px** frente al preview

**Bug encontrado por el propio test.** La primera versión del check de captions
editadas falló buscando píxeles blancos: una palabra sola siempre es la palabra
*activa*, así que se pinta amarilla. El código era correcto; la aserción no.

### Fase 4 — Performance (2-4 días) — *parcialmente adelantada por consejo del juez*

El juez recomendó adelantar estos tres a Fase 0/1 porque la latencia de render domina toda la UX del editor:

- [ ] Precomputar las ventanas de grupos de subtítulos una vez por clip (hoy: scan O(todas-las-palabras) **por frame**, [local/clipper.py:139-164](shorts_generator/local/clipper.py))
- [ ] `stroke_width` nativo de PIL en vez de ~80 `draw.text` desplazados por palabra ([local/clipper.py:192-196](shorts_generator/local/clipper.py))
- [ ] Detección Haar sobre frame en gris a media resolución

Resto de la fase:

- [ ] Encode único: pass silencioso lossless (o pipe de frames a ffmpeg stdin) para que el H.264 final se encode exactamente una vez
- [ ] faster-whisper como singleton del proceso (sin cold-start por job)
- [ ] Mejor tracking de cara — **el fix del "tembleque"**: Haar → YuNet (DNN de OpenCV, detecta perfiles y caras giradas), smoothing 0.02 → ~0.1, + modo alternativo "crop estático por mediana" (un solo encuadre calculado sobre la mediana de detecciones de todo el clip — cero movimiento de cámara)
- [ ] Copy social AI por clip (descripción + hashtags) vía el `call_local_llm` existente — horas de trabajo, se muestra en cada tarjeta
- [ ] "Reprompt": re-correr la selección de highlights sobre el transcript cacheado con una instrucción del usuario anexada al `HIGHLIGHT_SYSTEM_PROMPT` — el diferenciador estilo ClipAnything más barato (días)
- [ ] Borrado de jobs + vista de uso de disco

### Fase 5 — Despliegue en VPS Contabo (2-3 días) — *nuevo requisito*

- [ ] **Dockerfile**: python:3.12-slim (en el VPS no hay razón para 3.14) + ffmpeg + fuentes bundled; un solo contenedor
- [ ] **Fuentes**: Impact NO existe en Linux y no tiene sustituto métrico-compatible. Bundlear fuentes libres de look equivalente en `fonts/`: **Anton** o **Archivo Black** (estilo Impact), Montserrat ExtraBold, etc. **Regla de portabilidad local↔VPS**: los presets built-in y cualquier preset que quieras usar en ambos entornos referencian SOLO fuentes bundled (por nombre lógico, no por ruta); las fuentes del sistema (`C:/Windows/Fonts`) se ofrecen en la UI marcadas como "solo esta máquina". Así los presets creados en local funcionan idénticos en el VPS
- [ ] **Reverse proxy + HTTPS + auth**: Caddy (HTTPS automático con Let's Encrypt) + basic-auth o un login simple con token — la app pasa de "local privada" a "expuesta a internet"; sin auth cualquiera puede quemar tu cuota de OpenAI
- [ ] **Riesgo yt-dlp en datacenter**: YouTube bloquea/desafía IPs de datacenter con frecuencia. Mitigaciones en orden: (a) **input por upload de archivo** como primera clase en la UI — evita el problema por completo, (b) `--cookies-from-browser` exportadas / archivo de cookies montado, (c) proxy residencial si se vuelve crónico. No asumir que el link de YouTube funcionará siempre desde el VPS
- [ ] **CPU del VPS**: whisper `base` int8 y renders son viables pero más lentos que tu máquina local; medir y ajustar expectativas en la UI (los jobs corren en background con SSE, así que la lentitud es tolerable)
- [ ] Volumen persistente para `output/` + límite de disco con limpieza de jobs viejos
- [ ] `docker compose up -d` como único comando de despliegue

---

## 4. Factibilidad contra Opus Clip (auditada contra el código real)

### ✅ Factible YA (solo cablear UI)

| Feature | Evidencia |
|---|---|
| Selección AI de clips | Pipeline completo funciona (corrido y verificado 2026-08-05) |
| Virality score + hook + razón | Ya en `result.json` (`score`, `hook_sentence`, `virality_reason`) |
| Input YouTube / archivo local | yt-dlp cubre además Vimeo/Twitch/Rumble; archivos sin límite de tamaño |
| Transcripción multi-idioma + traducción | `--language` / `--translate` con timestamps preservados |
| Highlight de palabra activa | Ya se quema en amarillo (255,230,0) |
| Aspect ratios arbitrarios | `_ratio()` acepta cualquier `W:H` |
| Sin watermark / sin límite de minutos | Gratis por diseño local |
| Títulos AI por clip | Ya generados |

### 🔧 Factible con trabajo (el corazón de este plan)

| Feature | Esfuerzo | Fase |
|---|---|---|
| Templates/presets de captions | 3-5 días (refactor SubtitleStyle) | 2 |
| Editar texto de subtítulos | ~2 días + UI | 3 |
| Captions animadas confiables | fix words.json + 1-2 días | 0+2 |
| Trim tipo timeline | 2-3 días backend + UI | 3 |
| Tracking de cara sin tembleque | 1-2 semanas (YuNet) o días (crop estático mediana) | 4 |
| Text-based editing (borrar texto corta video) | ~1 semana; jump cuts visibles | post-5 |
| Speech cleanup (muletillas/pausas) | medio; comparte maquinaria con el anterior | post-5 |
| Brand kit (logo, intro/outro) | 2-3 días tras el refactor | post-5 |
| Emoji auto-insert | 2-4 días (render de glifos es lo difícil, no elegirlos) | post-5 |
| Export 1080×1920 real | ~1 día (hoy sale 404×720) | 4 |
| Export XML Premiere/Resolve | 2-4 días (OpenTimelineIO o EDL) | post-5 |
| Auto-post YouTube | 3-5 días (OAuth canal propio) | post-5 |
| AI B-roll básico (Pexels) | 2+ semanas; aproximación, no paridad | post-5 |
| API REST/OpenAPI | = el backend mismo (FastAPI lo genera) | 1 |
| MCP server | 2-4 días sobre la capa de jobs | post-5 |
| Scheduler de publicaciones | ~1 semana; en VPS sí corre 24/7 (ventaja sobre plan local) | post-5 |

### ❌ No realista para una persona (y está bien)

- **Agent Opus** (prompt → video publicado): producto multi-año aparte
- **Live clipping de streams**: la arquitectura es batch de punta a punta (descarga completa → transcript completo → LLM → render)
- **Team workspaces / SSO / SOC 2**: presupone SaaS multi-tenant
- **Auto-post TikTok/Instagram con paridad**: gated por app-review de Meta/TikTok, no por código
- **Analytics cross-platform**: solo YouTube alcanzable en solitario
- **Integración Zapier pública**: requiere API pública publicada en Zapier (con el VPS al menos hay HTTPS, pero sigue sin valer la pena vs llamar tu propia API)

---

## 5. Riesgos y decisiones conscientes

1. **Render lento domina la UX** (~1-2 min/clip medido local; VPS CPU será más lento). Mitigación: SSE por-frame, preview PIL 300ms, proxy 360p, optimizaciones Fase 4 adelantadas.
2. **Refactor del renderer puede alterar el look** → gateado por test de frame dorado; no se expone ningún knob hasta identidad byte a byte.
3. **Fuentes**: presets deben referenciar fuentes bundled (VPS Linux). Fuente faltante = error ruidoso.
4. **yt-dlp desde IP de datacenter** puede fallar contra YouTube → upload de archivo como input de primera clase.
5. **Restart mata el job en curso** sin resume → se marca "failed (interrupted)"; aceptable para un usuario.
6. **Concurrencia = 1 deliberadamente**: subir `max_workers` requiere primero locking de descargas y claves de caché por hash (hoy el caché se llave por stem del archivo — colisionable).
7. **Doble encode temporal en Fase 0** (mp4v → libx264): costo consciente para desbloquear playback en navegador el día 1; se arregla en Fase 4.
8. **La UI es local-mode only**: el modo API (MuAPI) queda solo en el CLI.

---

## 6. Orden de ejecución recomendado

```
Fase 0 (2-3d) → Fase 1 (3-4d) → Fase 2 (3-4d) → Fase 3 (2-3d) → Fase 5 deploy (2-3d) → Fase 4 según dolor
```

**Total hasta VPS funcionando con editor de estilos: ~13-17 días part-time.**
Fase 4 se hace incremental: los 3 speedups adelantados caen donde duelan, el resto cuando moleste.

Hito de valor más temprano: al final de la Fase 1 ya tienes "pego link en el navegador
→ veo progreso → descargo clips", que es el 60% del valor diario.
