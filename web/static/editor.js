/* Subtitle style editor.
 *
 * Every preview frame is rendered server-side by the same function that burns
 * the final video, so the editor cannot show something the encoder will not
 * produce. Slider moves are debounced; the server caches the decoded frame, so
 * the first preview costs a decode and the rest are a redraw.
 */
'use strict';

(function () {
  const $ = (id) => document.getElementById(id);

  const drawer = $('editor');
  const strip = $('preview-strip');
  const errorBox = $('editor-error');

  // Sliders hold integers for usability; these convert to/from style units.
  const SCALED = {
    font_scale: { factor: 100, digits: 3, suffix: '%' },
    stroke_scale: { factor: 1000, digits: 4, suffix: '' },
    margin_bottom: { factor: 100, digits: 3, suffix: '%' },
  };

  const state = {
    jobId: null,
    clipId: null,
    clipTitle: '',
    style: {},
    presets: [],
    fonts: null,
    timestamps: [],
    token: 0,
  };

  /* ── style <-> controls ─────────────────────────────────────────────── */

  function readControls() {
    const style = {
      font: $('st-font').value,
      base_color: $('st-base_color').value,
      active_color: $('st-active_color').value,
      stroke_color: $('st-stroke_color').value,
      group_size: Number($('st-group_size').value),
      uppercase: $('st-uppercase').checked,
      enabled: $('st-enabled').checked,
      font_scale: Number($('st-font_scale').value) / SCALED.font_scale.factor,
      stroke_scale: Number($('st-stroke_scale').value) / SCALED.stroke_scale.factor,
      margin_bottom: Number($('st-margin_bottom').value) / SCALED.margin_bottom.factor,
      background_color: $('st-bg_on').checked ? $('st-background_color').value : null,
    };
    return { ...state.style, ...style };
  }

  function writeControls(style) {
    $('st-font').value = style.font || 'impact';
    $('st-base_color').value = style.base_color || '#ffffff';
    $('st-active_color').value = style.active_color || '#ffe600';
    $('st-stroke_color').value = style.stroke_color || '#000000';
    $('st-group_size').value = style.group_size ?? 4;
    $('st-uppercase').checked = !!style.uppercase;
    $('st-enabled').checked = style.enabled !== false;
    $('st-font_scale').value = (style.font_scale ?? 0.1) * SCALED.font_scale.factor;
    $('st-stroke_scale').value = (style.stroke_scale ?? 1 / 14) * SCALED.stroke_scale.factor;
    $('st-margin_bottom').value = (style.margin_bottom ?? 0.08) * SCALED.margin_bottom.factor;
    $('st-bg_on').checked = !!style.background_color;
    $('st-background_color').value = style.background_color || '#000000';
    updateReadouts();
    updateFontNote();
  }

  function updateReadouts() {
    $('v-font_scale').textContent = `${Number($('st-font_scale').value).toFixed(1)}%`;
    $('v-stroke_scale').textContent = `${(Number($('st-stroke_scale').value) / 10).toFixed(1)}%`;
    $('v-margin_bottom').textContent = `${Number($('st-margin_bottom').value)}%`;
    $('v-group_size').textContent = $('st-group_size').value;
  }

  function updateFontNote() {
    const note = $('st-font-note');
    if (!state.fonts) { note.textContent = ''; return; }
    const value = $('st-font').value;
    const family = (state.fonts.families || []).find((f) => f.key === value);
    if (family) {
      note.textContent = family.portable
        ? 'Fuente portable — se ve igual en Windows, macOS y el servidor.'
        : 'Fuente del sistema — puede verse distinta en otra máquina.';
    } else {
      note.textContent = 'Fuente instalada solo en esta máquina; no viaja a otro equipo.';
    }
  }

  /* ── preview ────────────────────────────────────────────────────────── */

  function previewUrl(timestamp, style) {
    const params = new URLSearchParams({
      job_id: state.jobId,
      t: String(timestamp),
      height: '420',
      style: JSON.stringify(style),
    });
    return `/api/preview/frame.png?${params.toString()}`;
  }

  function renderStrip(style) {
    const token = ++state.token;
    if (!state.timestamps.length) return;

    if (strip.children.length !== state.timestamps.length) {
      strip.innerHTML = '';
      for (const t of state.timestamps) {
        const figure = document.createElement('figure');
        figure.className = 'preview-frame loading';
        const img = document.createElement('img');
        img.alt = `Vista previa a ${t.toFixed(1)}s`;
        const caption = document.createElement('figcaption');
        caption.textContent = `${t.toFixed(1)}s`;
        figure.append(img, caption);
        strip.appendChild(figure);
      }
    }

    state.timestamps.forEach((t, index) => {
      const figure = strip.children[index];
      const img = figure.querySelector('img');
      figure.classList.add('loading');
      const loader = new Image();
      loader.onload = () => {
        if (token !== state.token) return;   // a newer style won the race
        img.src = loader.src;
        figure.classList.remove('loading', 'error');
      };
      loader.onerror = () => {
        if (token !== state.token) return;
        figure.classList.remove('loading');
        figure.classList.add('error');
      };
      loader.src = previewUrl(t, style);
    });
  }

  let debounce = null;
  function schedulePreview() {
    updateReadouts();
    updateFontNote();
    clearTimeout(debounce);
    debounce = setTimeout(() => renderStrip(readControls()), 260);
  }

  /* ── open / close ───────────────────────────────────────────────────── */

  async function loadCatalog() {
    if (state.presets.length) return;
    const data = await window.shortsApi('/api/styles');
    state.presets = data.presets || [];
    state.fonts = data.fonts;

    const presetSelect = $('st-preset');
    presetSelect.innerHTML = '';
    for (const preset of state.presets) {
      const option = document.createElement('option');
      option.value = preset.name;
      option.textContent = preset.label + (preset.builtin ? '' : ' (mío)');
      presetSelect.appendChild(option);
    }

    const fontSelect = $('st-font');
    fontSelect.innerHTML = '';
    const portable = document.createElement('optgroup');
    portable.label = 'Portables (recomendadas)';
    for (const family of state.fonts.families || []) {
      if (!family.available) continue;
      const option = document.createElement('option');
      option.value = family.key;
      option.textContent = family.label;
      portable.appendChild(option);
    }
    fontSelect.appendChild(portable);

    const system = document.createElement('optgroup');
    system.label = 'Del sistema (solo esta máquina)';
    for (const font of (state.fonts.system || []).slice(0, 120)) {
      const option = document.createElement('option');
      option.value = font.path;
      option.textContent = font.name;
      system.appendChild(option);
    }
    if (system.children.length) fontSelect.appendChild(system);
  }

  async function open(jobId, clipId, title, currentStyle) {
    state.jobId = jobId;
    state.clipId = clipId;
    state.clipTitle = title || '';
    errorBox.hidden = true;

    try {
      await loadCatalog();
      const frames = await window.shortsApi('/api/preview/frames', {
        method: 'POST',
        body: JSON.stringify({ job_id: jobId, clip_id: clipId, count: 3,
                               style: currentStyle || {} }),
      });
      state.timestamps = frames.timestamps || [];
      state.style = frames.style || {};
      writeControls(state.style);
    } catch (error) {
      errorBox.textContent = String(error.message || error);
      errorBox.hidden = false;
    }

    $('editor-subtitle').textContent = state.clipTitle || 'Todos los clips del trabajo';
    drawer.hidden = false;
    document.body.style.overflow = 'hidden';
    strip.innerHTML = '';
    renderStrip(readControls());
  }

  function close() {
    drawer.hidden = true;
    document.body.style.overflow = '';
    state.token++;   // abandon in-flight previews
  }

  /* ── actions ────────────────────────────────────────────────────────── */

  async function applyStyle(allClips) {
    errorBox.hidden = true;
    const payload = { style: readControls() };
    if (!allClips && state.clipId) payload.clip_ids = [state.clipId];

    try {
      const { job_id: jobId } = await window.shortsApi(
        `/api/jobs/${state.jobId}/rerender`,
        { method: 'POST', body: JSON.stringify(payload) },
      );
      close();
      window.shortsFollowJob(jobId, state.jobId);
    } catch (error) {
      errorBox.textContent = String(error.message || error);
      errorBox.hidden = false;
    }
  }

  async function savePreset() {
    const name = $('st-preset-name').value.trim();
    if (!name) {
      errorBox.textContent = 'Ponle un nombre al preset.';
      errorBox.hidden = false;
      return;
    }
    errorBox.hidden = true;
    try {
      const saved = await window.shortsApi('/api/styles', {
        method: 'POST',
        body: JSON.stringify({ name, label: name, style: readControls() }),
      });
      state.presets = [];
      await loadCatalog();
      $('st-preset').value = saved.name;
      $('st-preset-name').value = '';
    } catch (error) {
      errorBox.textContent = String(error.message || error);
      errorBox.hidden = false;
    }
  }

  /* ── wiring ─────────────────────────────────────────────────────────── */

  for (const node of drawer.querySelectorAll('[data-close]')) {
    node.addEventListener('click', close);
  }
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !drawer.hidden) close();
  });

  const inputs = ['st-font', 'st-base_color', 'st-active_color', 'st-stroke_color',
                  'st-background_color', 'st-bg_on', 'st-font_scale', 'st-stroke_scale',
                  'st-margin_bottom', 'st-group_size', 'st-uppercase', 'st-enabled'];
  for (const id of inputs) {
    const node = $(id);
    node.addEventListener('input', schedulePreview);
    node.addEventListener('change', schedulePreview);
  }

  $('st-preset').addEventListener('change', async (event) => {
    const preset = state.presets.find((p) => p.name === event.target.value);
    if (!preset) return;
    state.style = preset.style;
    writeControls(preset.style);
    renderStrip(readControls());
  });

  $('st-save').addEventListener('click', savePreset);
  $('st-apply-clip').addEventListener('click', () => applyStyle(false));
  $('st-apply-all').addEventListener('click', () => applyStyle(true));

  window.shortsOpenEditor = open;
})();
