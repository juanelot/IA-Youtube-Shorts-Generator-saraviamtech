/* Clip editor: trim boundaries and caption text.
 *
 * Trim handles snap to word boundaries so a clip never opens or closes on half
 * a word. Caption edits are stored per clip; the transcript in output/cache/
 * stays exactly as Whisper produced it.
 */
'use strict';

(function () {
  const $ = (id) => document.getElementById(id);

  const drawer = $('clipedit');
  const errorBox = $('ce-error');
  const wordsBox = $('ce-words');
  const video = $('ce-video');

  const state = {
    jobId: null,
    clipId: null,
    title: '',
    original: [],      // words as Whisper produced them, inside the clip
    words: [],         // what the editor currently shows
    edited: false,
    clipStart: 0,
    clipEnd: 0,
    trimWords: [],
    bounds: { min: 0, max: 0 },
  };

  const fmt = (seconds) => {
    const total = Math.max(0, Number(seconds) || 0);
    const m = Math.floor(total / 60);
    const s = (total % 60).toFixed(1).padStart(4, '0');
    return `${m}:${s}`;
  };

  /* ── trim ───────────────────────────────────────────────────────────── */

  function updateTrimLabels() {
    const start = Number($('ce-start').value);
    const end = Number($('ce-end').value);
    $('ce-start-label').textContent = fmt(start);
    $('ce-end-label').textContent = fmt(end);
    const duration = Math.max(0, end - start);
    $('ce-duration').textContent = `${duration.toFixed(1)} s`;
    $('ce-duration').className = `badge ${duration < 5 ? 'failed' : 'done'}`;
  }

  function enforceOrder(changed) {
    const startInput = $('ce-start');
    const endInput = $('ce-end');
    const min = 0.5;
    if (Number(endInput.value) - Number(startInput.value) < min) {
      if (changed === 'start') {
        startInput.value = String(Number(endInput.value) - min);
      } else {
        endInput.value = String(Number(startInput.value) + min);
      }
    }
  }

  function nearestBoundary(t, edge) {
    const key = edge === 'start' ? 'start' : 'end';
    let best = t;
    let bestDistance = Infinity;
    for (const word of state.trimWords) {
      const distance = Math.abs(Number(word[key]) - t);
      if (distance < bestDistance) { bestDistance = distance; best = Number(word[key]); }
    }
    return best;
  }

  function snapHandles() {
    $('ce-start').value = String(nearestBoundary(Number($('ce-start').value), 'start'));
    $('ce-end').value = String(nearestBoundary(Number($('ce-end').value), 'end'));
    enforceOrder('end');
    updateTrimLabels();
    renderWords();
  }

  /* ── caption words ──────────────────────────────────────────────────── */

  function visibleWords() {
    const start = Number($('ce-start').value);
    const end = Number($('ce-end').value);
    return state.words.filter((word) => {
      const middle = (Number(word.start) + Number(word.end)) / 2;
      return middle >= start && middle <= end;
    });
  }

  function renderWords() {
    const shown = visibleWords();
    wordsBox.innerHTML = '';

    if (!shown.length) {
      const empty = document.createElement('p');
      empty.className = 'muted';
      empty.textContent = 'No hay palabras dentro de este recorte.';
      wordsBox.appendChild(empty);
      return;
    }

    for (const word of shown) {
      const index = state.words.indexOf(word);
      const chip = document.createElement('div');
      chip.className = 'ce-word';

      const input = document.createElement('input');
      input.type = 'text';
      input.value = word.word;
      input.spellcheck = false;
      input.setAttribute('aria-label', `Palabra a ${word.start.toFixed(2)} segundos`);
      input.addEventListener('input', () => {
        state.words[index] = { ...state.words[index], word: input.value };
        chip.classList.toggle('empty', !input.value.trim());
      });
      // Resize as you type so long corrections stay readable.
      input.addEventListener('input', () => {
        input.style.width = `${Math.max(4, input.value.length + 1)}ch`;
      });
      input.style.width = `${Math.max(4, input.value.length + 1)}ch`;

      const time = document.createElement('span');
      time.className = 'ce-word-time';
      time.textContent = word.start.toFixed(1);
      time.title = 'Ir a este momento';
      time.addEventListener('click', () => {
        video.currentTime = Math.max(0, Number(word.start) - state.clipStart);
        video.play().catch(() => {});
      });

      chip.append(input, time);
      wordsBox.appendChild(chip);
    }
  }

  /* ── open / close ───────────────────────────────────────────────────── */

  async function open(jobId, clipId, title, clipPath) {
    state.jobId = jobId;
    state.clipId = clipId;
    state.title = title || '';
    errorBox.hidden = true;

    try {
      const data = await window.shortsApi(`/api/jobs/${jobId}/clips/${clipId}/captions`);
      state.original = data.words.map((w) => ({ ...w }));
      state.words = data.words.map((w) => ({ ...w }));
      state.edited = data.edited;
      state.clipStart = data.start_time;
      state.clipEnd = data.end_time;
      state.trimWords = (data.trim_window && data.trim_window.words) || [];
      state.bounds = {
        min: (data.trim_window && data.trim_window.min) ?? data.start_time,
        max: (data.trim_window && data.trim_window.max) ?? data.end_time,
      };
    } catch (error) {
      errorBox.textContent = String(error.message || error);
      errorBox.hidden = false;
      return;
    }

    const startInput = $('ce-start');
    const endInput = $('ce-end');
    for (const input of [startInput, endInput]) {
      input.min = String(state.bounds.min);
      input.max = String(state.bounds.max);
    }
    startInput.value = String(state.clipStart);
    endInput.value = String(state.clipEnd);

    $('ce-subtitle').textContent =
      `${state.title}${state.edited ? ' · con texto editado' : ''}`;
    video.src = clipPath ? `/files/${clipPath}` : '';

    updateTrimLabels();
    renderWords();
    drawer.hidden = false;
    document.body.style.overflow = 'hidden';
  }

  function close() {
    drawer.hidden = true;
    document.body.style.overflow = '';
    video.pause();
    video.removeAttribute('src');
    video.load();
  }

  /* ── actions ────────────────────────────────────────────────────────── */

  async function apply() {
    errorBox.hidden = true;
    const start = Number($('ce-start').value);
    const end = Number($('ce-end').value);

    const changedText = state.words.some((word, index) => {
      const source = state.original[index];
      return !source || source.word !== word.word;
    });

    try {
      if (changedText) {
        // Times come from the source words; only the text changed. The server
        // splits a slot when one word became several.
        const payload = state.words.map((word, index) => ({
          word: word.word,
          source: index,
        }));
        await window.shortsApi(`/api/jobs/${state.jobId}/clips/${state.clipId}/captions`, {
          method: 'PUT',
          body: JSON.stringify({ words: payload }),
        });
      }

      const body = { clip_ids: [state.clipId] };
      if (Math.abs(start - state.clipStart) > 0.01) body.start_time = start;
      if (Math.abs(end - state.clipEnd) > 0.01) body.end_time = end;

      const { job_id: jobId } = await window.shortsApi(
        `/api/jobs/${state.jobId}/rerender`,
        { method: 'POST', body: JSON.stringify(body) },
      );
      close();
      window.shortsFollowJob(jobId, state.jobId);
    } catch (error) {
      errorBox.textContent = String(error.message || error);
      errorBox.hidden = false;
    }
  }

  async function resetCaptions() {
    errorBox.hidden = true;
    try {
      await window.shortsApi(`/api/jobs/${state.jobId}/clips/${state.clipId}/captions`,
                            { method: 'DELETE' });
      await open(state.jobId, state.clipId, state.title,
                 video.src.replace(`${location.origin}/files/`, ''));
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

  $('ce-start').addEventListener('input', () => { enforceOrder('start'); updateTrimLabels(); renderWords(); });
  $('ce-end').addEventListener('input', () => { enforceOrder('end'); updateTrimLabels(); renderWords(); });
  $('ce-snap').addEventListener('click', snapHandles);
  $('ce-reset-trim').addEventListener('click', () => {
    $('ce-start').value = String(state.clipStart);
    $('ce-end').value = String(state.clipEnd);
    updateTrimLabels();
    renderWords();
  });
  $('ce-reset-captions').addEventListener('click', resetCaptions);
  $('ce-apply').addEventListener('click', apply);

  window.shortsOpenClipEditor = open;
})();
