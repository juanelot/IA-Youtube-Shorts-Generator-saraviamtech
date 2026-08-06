/* AI Shorts Generator — frontend.
 *
 * Submit a URL, follow the job over Server-Sent Events, show the rendered clips.
 * No build step and no framework: the whole Phase 1 surface is a form, a stage
 * checklist and a gallery.
 */
'use strict';

const $ = (id) => document.getElementById(id);

const el = {
  form: $('job-form'),
  submit: $('submit'),
  formError: $('form-error'),
  empty: $('empty'),
  progress: $('progress'),
  jobTitle: $('job-title'),
  jobStatus: $('job-status'),
  jobError: $('job-error'),
  stages: $('stages'),
  clips: $('clips'),
  history: $('history-list'),
  refreshHistory: $('refresh-history'),
  health: $('health'),
  cancel: $('job-cancel'),
};

const STAGE_ICONS = { pending: '', running: '•', done: '✓', failed: '!' };
const STATUS_LABEL = {
  queued: 'en cola', running: 'en curso', done: 'listo',
  failed: 'falló', cancelled: 'cancelado',
};
const ACTIVE = ['queued', 'running'];

let stream = null;
let currentJobId = null;

/* ── helpers ─────────────────────────────────────────────────────────── */

async function api(path, options) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { /* non-JSON error page */ }
  if (!response.ok) {
    throw new Error((body && (body.detail || body.message)) || text || `HTTP ${response.status}`);
  }
  return body;
}

const clamp = (n) => Math.max(0, Math.min(100, Number(n) || 0));

function seconds(value) {
  const total = Math.max(0, Math.round(Number(value) || 0));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function relativeTime(epoch) {
  if (!epoch) return '';
  const diff = Date.now() / 1000 - epoch;
  if (diff < 60) return 'hace un momento';
  if (diff < 3600) return `hace ${Math.floor(diff / 60)} min`;
  if (diff < 86400) return `hace ${Math.floor(diff / 3600)} h`;
  return new Date(epoch * 1000).toLocaleDateString();
}

function shortLabel(url) {
  if (!url) return '(sin origen)';
  try {
    const parsed = new URL(url);
    const id = parsed.searchParams.get('v');
    if (id) return `youtube · ${id}`;
    return parsed.hostname + parsed.pathname;
  } catch {
    return url.split(/[\\/]/).pop() || url;
  }
}

/* ── health ──────────────────────────────────────────────────────────── */

async function loadHealth() {
  try {
    const health = await api('/api/health');
    const text = health.ok
      ? `${health.os} · ffmpeg ok · ${health.fonts.portable} fuentes`
      : 'ffmpeg no encontrado';
    el.health.className = `health ${health.ok ? 'ok' : 'bad'}`;
    el.health.querySelector('.health-text').textContent = text;
    el.health.title = health.ok
      ? `ffmpeg: ${health.ffmpeg}\nsalida: ${health.output_root}`
      : 'Instala ffmpeg y reinicia el servidor (scripts/doctor.py da el detalle).';
  } catch (error) {
    el.health.className = 'health bad';
    el.health.querySelector('.health-text').textContent = 'servidor sin respuesta';
  }
}

/* ── source: link or upload ──────────────────────────────────────────── */

let uploadedPath = null;

function setSource(kind) {
  for (const tab of document.querySelectorAll('.source-tab')) {
    tab.classList.toggle('active', tab.dataset.source === kind);
  }
  $('source-url').hidden = kind !== 'url';
  $('source-file').hidden = kind !== 'file';
}

function humanSize(bytes) {
  const mb = bytes / (1024 * 1024);
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(1)} MB`;
}

/**
 * Upload with XMLHttpRequest rather than fetch: only XHR reports upload
 * progress, and a multi-hundred-megabyte video over a home connection with no
 * feedback looks like a hung page.
 */
function uploadFile(file) {
  return new Promise((resolve, reject) => {
    const bar = $('upload-bar');
    const fill = bar.querySelector('i');
    const status = $('upload-status');
    bar.hidden = false;
    status.textContent = `Subiendo ${file.name} (${humanSize(file.size)})…`;

    const form = new FormData();
    form.append('file', file);

    const request = new XMLHttpRequest();
    request.open('POST', '/api/upload');
    request.upload.addEventListener('progress', (event) => {
      if (!event.lengthComputable) return;
      const percent = (event.loaded / event.total) * 100;
      fill.style.width = `${percent}%`;
      status.textContent = `Subiendo ${file.name} — ${percent.toFixed(0)}%`;
    });
    request.addEventListener('load', () => {
      let body = {};
      try { body = JSON.parse(request.responseText); } catch { /* non-JSON */ }
      if (request.status >= 200 && request.status < 300) {
        fill.style.width = '100%';
        const seconds = body.duration ? ` · ${Math.round(body.duration)}s` : '';
        status.textContent = `Listo: ${body.name} (${humanSize(body.size)})${seconds}`;
        resolve(body);
      } else {
        bar.hidden = true;
        status.textContent = '';
        reject(new Error(body.detail || `HTTP ${request.status}`));
      }
    });
    request.addEventListener('error', () => {
      bar.hidden = true;
      reject(new Error('la subida falló'));
    });
    request.send(form);
  });
}

async function handleFile(file) {
  if (!file) return;
  el.formError.hidden = true;
  el.submit.disabled = true;
  try {
    const result = await uploadFile(file);
    uploadedPath = result.path;
  } catch (error) {
    uploadedPath = null;
    el.formError.textContent = String(error.message || error);
    el.formError.hidden = false;
  } finally {
    el.submit.disabled = false;
  }
}

/* ── models ──────────────────────────────────────────────────────────── */

async function loadModels() {
  const select = $('llm_model');
  let info;
  try {
    info = await api('/api/models');
  } catch {
    select.innerHTML = '<option value="">Predeterminado del servidor</option>';
    return;
  }

  select.innerHTML = '';
  const fallback = document.createElement('option');
  fallback.value = '';
  fallback.textContent = `Predeterminado (${info.default_model})`;
  select.appendChild(fallback);

  for (const provider of info.available_providers || []) {
    const group = document.createElement('optgroup');
    group.label = provider === 'openai' ? 'OpenAI' : 'Google Gemini';
    for (const model of (info.models && info.models[provider]) || []) {
      const option = document.createElement('option');
      option.value = `${provider}:${model.id}`;
      option.textContent = model.label + (model.recommended ? ' ★' : '');
      if (model.recommended && provider === info.default_provider) option.selected = true;
      group.appendChild(option);
    }
    select.appendChild(group);
  }

  if (!(info.available_providers || []).length) {
    $('model-hint').textContent = 'No hay ninguna API key configurada en el .env.';
  }
}

/* ── stages ──────────────────────────────────────────────────────────── */

function renderStages(stages) {
  el.stages.innerHTML = '';
  for (const stage of stages || []) {
    const status = stage.status || 'pending';
    const item = document.createElement('li');
    item.className = `stage ${status}`;

    const icon = document.createElement('span');
    icon.className = 'stage-icon';
    icon.textContent = STAGE_ICONS[status] ?? '';

    const body = document.createElement('div');
    body.className = 'stage-body';

    const label = document.createElement('div');
    label.className = 'stage-label';
    label.textContent = stage.label || stage.key;
    body.appendChild(label);

    if (stage.message) {
      const message = document.createElement('div');
      message.className = 'stage-message';
      message.textContent = stage.message;
      body.appendChild(message);
    }

    if (status === 'running' || status === 'done') {
      const bar = document.createElement('div');
      bar.className = 'bar';
      const fill = document.createElement('i');
      fill.style.width = `${status === 'done' ? 100 : clamp(stage.percent)}%`;
      bar.appendChild(fill);
      body.appendChild(bar);
    }

    item.append(icon, body);
    el.stages.appendChild(item);
  }
}

function setStatusBadge(status) {
  el.jobStatus.textContent = STATUS_LABEL[status] || status;
  el.jobStatus.className = `badge ${status}`;
}

/* ── clips ───────────────────────────────────────────────────────────── */

function renderClips(result) {
  const shorts = (result && result.shorts) || [];
  if (!shorts.length) {
    el.clips.hidden = true;
    return;
  }

  const ok = shorts.filter((s) => s.clip_path);
  el.clips.innerHTML = '';

  const head = document.createElement('div');
  head.className = 'clips-head';
  const title = document.createElement('h2');
  title.textContent = `${ok.length} clip${ok.length === 1 ? '' : 's'} generado${ok.length === 1 ? '' : 's'}`;
  head.appendChild(title);
  if (result.transcript_summary) {
    const meta = document.createElement('span');
    meta.className = 'clip-time';
    const summary = result.transcript_summary;
    meta.textContent = `fuente ${seconds(summary.duration)} · ${summary.words} palabras`;
    head.appendChild(meta);
  }
  el.clips.appendChild(head);

  const grid = document.createElement('div');
  grid.className = 'clip-grid';

  shorts.forEach((short, index) => {
    const card = document.createElement('article');
    card.className = `clip${short.clip_path ? '' : ' failed'}`;

    if (short.clip_path) {
      const video = document.createElement('video');
      video.src = `/files/${short.clip_path}`;
      video.controls = true;
      video.preload = 'metadata';
      video.playsInline = true;
      card.appendChild(video);
    }

    const body = document.createElement('div');
    body.className = 'clip-body';

    const top = document.createElement('div');
    top.className = 'clip-top';
    const score = document.createElement('span');
    score.className = 'score';
    score.textContent = `#${index + 1} · ${short.score ?? '—'}`;
    const time = document.createElement('span');
    time.className = 'clip-time';
    time.textContent = `${seconds(short.start_time)} – ${seconds(short.end_time)}`;
    top.append(score, time);
    body.appendChild(top);

    const title = document.createElement('div');
    title.className = 'clip-title';
    title.textContent = short.title || '(sin título)';
    body.appendChild(title);

    if (short.hook_sentence) {
      const hook = document.createElement('div');
      hook.className = 'clip-hook';
      hook.textContent = `“${short.hook_sentence}”`;
      body.appendChild(hook);
    }

    if (short.clip_path) {
      const actions = document.createElement('div');
      actions.className = 'clip-actions';
      const download = document.createElement('a');
      download.href = `/files/${short.clip_path}`;
      download.download = '';
      download.textContent = 'Descargar';
      actions.appendChild(download);

      // Re-rendering needs the job that owns the clip files, which for a
      // re-render is the original job, not the one that just finished.
      const ownerJob = result.job_id || currentJobId;
      if (ownerJob && short.clip_id) {
        const style = document.createElement('button');
        style.type = 'button';
        style.className = 'link-button';
        style.textContent = 'Estilo';
        style.addEventListener('click', () => {
          window.shortsOpenEditor(ownerJob, short.clip_id, short.title, result.style || {});
        });

        const edit = document.createElement('button');
        edit.type = 'button';
        edit.className = 'link-button';
        edit.textContent = 'Recorte y texto';
        edit.addEventListener('click', () => {
          window.shortsOpenClipEditor(ownerJob, short.clip_id, short.title, short.clip_path);
        });

        actions.append(style, edit);
      }
      body.appendChild(actions);
    } else if (short.error) {
      const error = document.createElement('div');
      error.className = 'clip-hook';
      error.textContent = `Error: ${short.error}`;
      body.appendChild(error);
    }

    card.appendChild(body);
    grid.appendChild(card);
  });

  el.clips.appendChild(grid);
  el.clips.hidden = false;
}

/* ── job view ────────────────────────────────────────────────────────── */

function showJob(snapshot) {
  el.empty.hidden = true;
  el.progress.hidden = false;
  el.jobTitle.textContent = shortLabel(snapshot.params && snapshot.params.url);
  setStatusBadge(snapshot.status);
  renderStages(snapshot.stages);

  if (snapshot.error) {
    el.jobError.textContent = snapshot.error;
    el.jobError.hidden = false;
  } else {
    el.jobError.hidden = true;
  }

  renderClips(snapshot.result);

  const active = ACTIVE.includes(snapshot.status);
  el.submit.disabled = active;
  el.cancel.hidden = !active;
  el.cancel.disabled = !!snapshot.cancel_requested;
  el.cancel.textContent = snapshot.cancel_requested ? 'Cancelando…' : 'Cancelar';
  el.cancel.dataset.job = snapshot.id || '';
}

function follow(jobId) {
  if (stream) { stream.close(); stream = null; }
  currentJobId = jobId;

  stream = new EventSource(`/api/jobs/${jobId}/events`);

  // Every event triggers a snapshot refresh rather than a client-side patch:
  // the payload carries no transcript, so it is small, and it keeps the server
  // as the single source of truth for stage state.
  let refreshing = false;
  const refresh = async () => {
    if (refreshing) return;
    refreshing = true;
    try {
      const snapshot = await api(`/api/jobs/${jobId}`);
      if (currentJobId === jobId) showJob(snapshot);
    } catch { /* transient */ } finally {
      refreshing = false;
    }
  };

  stream.addEventListener('progress', refresh);

  stream.addEventListener('state', async (message) => {
    let snapshot = null;
    try { snapshot = JSON.parse(message.data); } catch { /* ignore */ }
    if (snapshot && snapshot.id && currentJobId === jobId) {
      showJob(await withCurrentClips(snapshot));
    } else {
      await refresh();
    }
    stream.close();
    stream = null;
    el.submit.disabled = false;
    loadHistory();
  });

  stream.onerror = () => {
    // EventSource retries on its own; only give up once the job is finished.
    api(`/api/jobs/${jobId}`).then((snapshot) => {
      if (currentJobId !== jobId) return;
      showJob(snapshot);
      if (['done', 'failed', 'cancelled'].includes(snapshot.status)) {
        if (stream) { stream.close(); stream = null; }
        el.submit.disabled = false;
      }
    }).catch(() => {});
  };
}

/**
 * Overlay the manifest's clips onto a job snapshot.
 *
 * job.json records what a run produced; clips.json records what is on disk
 * right now. After a re-render those differ, and the gallery must show the
 * files that exist.
 */
async function withCurrentClips(snapshot) {
  if (!snapshot || !snapshot.result) return snapshot;
  try {
    const manifest = await api(`/api/jobs/${snapshot.id}/clips`);
    if (manifest && Array.isArray(manifest.clips) && manifest.clips.length) {
      snapshot.result = {
        ...snapshot.result,
        job_id: snapshot.id,
        style: manifest.style || snapshot.result.style,
        shorts: manifest.clips,
      };
    }
  } catch { /* no manifest yet — keep the snapshot's own result */ }
  return snapshot;
}

async function openJob(jobId) {
  try {
    const snapshot = await withCurrentClips(await api(`/api/jobs/${jobId}`));
    currentJobId = jobId;
    showJob(snapshot);
    markHistoryActive(jobId);
    if (snapshot.status === 'running' || snapshot.status === 'queued') {
      follow(jobId);
    } else if (stream) {
      stream.close();
      stream = null;
    }
  } catch (error) {
    el.formError.textContent = String(error.message || error);
    el.formError.hidden = false;
  }
}

/* ── history ─────────────────────────────────────────────────────────── */

function markHistoryActive(jobId) {
  for (const button of el.history.querySelectorAll('.history-item')) {
    button.classList.toggle('active', button.dataset.id === jobId);
  }
}

async function loadHistory() {
  let jobs = [];
  try {
    ({ jobs } = await api('/api/jobs?limit=40'));
  } catch { return; }

  el.history.innerHTML = '';
  if (!jobs.length) {
    const empty = document.createElement('li');
    empty.className = 'history-empty';
    empty.textContent = 'Todavía no hay trabajos.';
    el.history.appendChild(empty);
    return;
  }

  for (const job of jobs) {
    const li = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'history-item';
    button.dataset.id = job.id;

    const main = document.createElement('span');
    main.className = 'hi-main';
    const url = document.createElement('span');
    url.className = 'hi-url';
    url.textContent = shortLabel(job.params && job.params.url);
    const meta = document.createElement('span');
    meta.className = 'hi-meta';
    const count = job.result && job.result.shorts
      ? `${job.result.shorts.filter((s) => s.clip_path).length} clips · `
      : '';
    meta.textContent = count + relativeTime(job.created_at);
    main.append(url, meta);

    const badge = document.createElement('span');
    badge.className = `badge ${job.status}`;
    badge.textContent = STATUS_LABEL[job.status] || job.status;

    button.append(main, badge);
    button.addEventListener('click', () => openJob(job.id));
    li.appendChild(button);
    el.history.appendChild(li);
  }
  markHistoryActive(currentJobId);
}

/* ── submit ──────────────────────────────────────────────────────────── */

el.form.addEventListener('submit', async (event) => {
  event.preventDefault();
  el.formError.hidden = true;

  const [provider, model] = ($('llm_model').value || '').split(':');
  const usingUpload = !$('source-file').hidden;
  const source = usingUpload ? uploadedPath : $('url').value.trim();

  const payload = {
    url: source || '',
    num_clips: Number($('num_clips').value) || 3,
    aspect_ratio: $('aspect_ratio').value,
    download_format: $('download_format').value,
    language: $('language').value.trim() || null,
    translate: $('translate').value.trim() || null,
    clip_duration: $('clip_duration').value || null,
    output_height: $('output_height').value ? Number($('output_height').value) : null,
    llm_provider: provider || null,
    llm_model: model || null,
  };

  if (!payload.url) {
    el.formError.textContent = usingUpload
      ? 'Sube un archivo antes de generar.'
      : 'Falta la URL o la ruta del video.';
    el.formError.hidden = false;
    return;
  }

  el.submit.disabled = true;
  el.clips.hidden = true;
  try {
    const { job_id: jobId } = await api('/api/jobs', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    currentJobId = jobId;
    el.empty.hidden = true;
    el.progress.hidden = false;
    el.jobTitle.textContent = shortLabel(payload.url);
    setStatusBadge('queued');
    el.stages.innerHTML = '';
    el.jobError.hidden = true;
    follow(jobId);
    loadHistory();
  } catch (error) {
    el.formError.textContent = String(error.message || error);
    el.formError.hidden = false;
    el.submit.disabled = false;
  }
});

el.refreshHistory.addEventListener('click', loadHistory);

for (const tab of document.querySelectorAll('.source-tab')) {
  tab.addEventListener('click', () => setSource(tab.dataset.source));
}

const dropzone = $('dropzone');
$('file').addEventListener('change', (event) => handleFile(event.target.files[0]));
for (const type of ['dragenter', 'dragover']) {
  dropzone.addEventListener(type, (event) => {
    event.preventDefault();
    dropzone.classList.add('over');
  });
}
for (const type of ['dragleave', 'drop']) {
  dropzone.addEventListener(type, (event) => {
    event.preventDefault();
    dropzone.classList.remove('over');
  });
}
dropzone.addEventListener('drop', (event) => handleFile(event.dataTransfer.files[0]));

async function loadSession() {
  try {
    const info = await api('/api/session');
    $('logout').hidden = !info.auth_enabled;
  } catch { /* health check will report the real problem */ }
}

el.cancel.addEventListener('click', async () => {
  const jobId = el.cancel.dataset.job || currentJobId;
  if (!jobId) return;
  el.cancel.disabled = true;
  el.cancel.textContent = 'Cancelando…';
  try {
    await api(`/api/jobs/${jobId}/cancel`, { method: 'POST' });
  } catch (error) {
    el.cancel.disabled = false;
    el.cancel.textContent = 'Cancelar';
  }
});

/* ── exposed to editor.js ────────────────────────────────────────────── */

window.shortsApi = api;

/**
 * Follow a job, then show `displayJobId` once it finishes. A re-render runs as
 * its own job but produces new versions of the ORIGINAL job's clips, so the
 * gallery has to switch back to the original to show them.
 */
window.shortsFollowJob = (jobId, displayJobId) => {
  el.empty.hidden = true;
  el.progress.hidden = false;
  el.jobTitle.textContent = 'Re-renderizando clips…';
  setStatusBadge('running');
  el.stages.innerHTML = '';
  el.jobError.hidden = true;
  el.clips.hidden = true;
  el.submit.disabled = true;

  currentJobId = jobId;
  follow(jobId);

  if (displayJobId && displayJobId !== jobId) {
    const watch = setInterval(async () => {
      try {
        const snapshot = await api(`/api/jobs/${jobId}`);
        if (!['done', 'failed', 'cancelled'].includes(snapshot.status)) return;
        clearInterval(watch);
        if (snapshot.status === 'done') {
          await openJob(displayJobId);
          loadHistory();
        }
      } catch {
        clearInterval(watch);
      }
    }, 1000);
  }
};

loadSession();
loadHealth();
loadModels();
loadHistory();
