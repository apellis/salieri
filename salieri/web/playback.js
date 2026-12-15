// Match audio.currentTime (already in media seconds, even at practice speed) to the printed score.
// Repeated visits can share a written bar. The chord chart has its own, section-definition order.
(function (root) {
  function barAt(map, time) {
    if (!map?.visits.length || !(time >= 0 && time < map.duration)) return null;
    const visits = map.visits;
    let lo = 0, hi = visits.length;
    while (hi - lo > 1) {
      const mid = Math.floor((lo + hi) / 2);
      if (visits[mid].start <= time) lo = mid;
      else hi = mid;
    }
    const visit = visits[lo];
    const offset = Math.floor((time - visit.start) / map.barSeconds + 1e-9);
    return {bar: visit.bar + offset, chart: visit.chart + offset};
  }

  // Each printed run has its own bar numbers. Chart bars instead refer to section definitions.
  // Walk visits in performance order so a repeat sign always seeks to its first pass.
  function barStart(map, index, chart = false) {
    if (!Number.isInteger(index) || index < 0 || !map?.visits?.length || !(map.barSeconds > 0)) return null;
    for (let i = 0; i < map.visits.length; i++) {
      const visit = map.visits[i], offset = index - (chart ? visit.chart : visit.bar);
      if (offset < 0) continue;
      const time = visit.start + offset * map.barSeconds;
      const end = map.visits[i + 1]?.start ?? map.duration;
      if (Number.isFinite(time) && time >= 0 && time < end - 1e-9) return time;
    }
    return null;
  }

  // Keep the engraving in an <img>. Percentage targets share the marker geometry, even on stacked pages.
  const geometry = new WeakMap();
  function notationBars(img, api, ready) {
    const src = img.getAttribute('src');
    if (!src || geometry.has(img)) return;
    const request = {};
    geometry.set(img, request);
    api(src + '&boxes=true').then(boxes => {
      if (!img.isConnected || img.getAttribute('src') !== src || geometry.get(img) !== request || !Array.isArray(boxes)) return;
      const fragment = document.createDocumentFragment();
      boxes.forEach((box, i) => {
        if (!Array.isArray(box) || box.length !== 4 || !box.every(Number.isFinite)) return;
        const [x, y, w, h] = box;
        if (x < 0 || y < 0 || w <= 0 || h <= 0 || x + w > 1 || y + h > 1) return;
        const hit = document.createElement('span');
        hit.className = 'bar-mark';
        hit.dataset.bar = i;
        Object.assign(hit.style, {left: x*100+'%', top: y*100+'%', width: w*100+'%', height: h*100+'%'});
        fragment.append(hit);
      });
      img.parentElement.append(fragment);
      ready();
    }).catch(() => {}); // A missing overlay must never interrupt playback or hide the score.
  }

  function setNotation(img, src) {
    if (img.getAttribute('src') === src) return;
    geometry.delete(img);
    img.classList.remove('loaded', 'failed');
    img.parentElement.querySelectorAll('.bar-mark').forEach(el => el.remove());
    img.setAttribute('src', src);
  }

  function seekTime(el, a, map) {
    if (!a || a.error || !Number.isFinite(a.duration)) return null;
    const time = barStart(map, Number(el.dataset.chartBar ?? el.dataset.bar), el.hasAttribute('data-chart-bar'));
    return time !== null && time < a.duration ? time : null;
  }

  // One keyboard stop per view, even for a long score or a text grid with multiple rows per bar.
  const views = '.paper, .tabview, .grid, .chart';
  function prepareBars(card, map) {
    const a = card.querySelector('audio');
    for (const view of card.querySelectorAll(views)) {
      const seen = new Set();
      const ready = !view.matches('.paper') || !!view.querySelector('img.loaded:not(.failed)');
      for (const el of view.querySelectorAll('[data-bar], [data-chart-bar]')) {
        const enabled = ready && seekTime(el, a, map) !== null;
        el.classList.toggle('seekable', enabled);
        const index = Number(el.dataset.chartBar ?? el.dataset.bar);
        if (!enabled || seen.has(index) || (view.matches('.grid') && !el.textContent)) {
          el.removeAttribute('role'); el.removeAttribute('tabindex'); el.removeAttribute('aria-label');
          continue;
        }
        el.setAttribute('role', 'button');
        const text = el.textContent.trim();
        el.setAttribute('aria-label', `${text ? text + '. ' : ''}Seek to bar ${index + 1}, first pass. Use arrow keys to move between bars.`);
        el.setAttribute('tabindex', seen.size ? '-1' : '0');
        seen.add(index);
      }
    }
  }
  function followScore(log, getMap, api, paint) {
    let audio = null, card = null, map = null, current = null, frame = 0;
    const rewinding = new WeakSet();
    function stop(a) {
      clear();
      // Setting currentTime posts asynchronous seeking events. A Stop isn't a scrub to bar one.
      if (a && (a.currentTime !== 0 || a.seeking)) {
        rewinding.add(a);
        if (a.currentTime !== 0) a.currentTime = 0;
      }
    }
    function unmark() {
      card?.querySelectorAll('.sounding').forEach(el => el.classList.remove('sounding'));
      current = null;
    }
    function clear() {
      cancelAnimationFrame(frame);
      frame = 0;
      unmark();
      audio = card = map = null;
    }
    function update() {
      if (!audio) return;
      if (audio.ended || !log.contains(audio)) return clear();
      const next = barAt(map, audio.currentTime);
      if (next?.bar !== current?.bar) {
        unmark();
        current = next;
        if (next) {
          card.querySelectorAll(`[data-bar="${next.bar}"], [data-chart-bar="${next.chart}"]`)
            .forEach(el => el.classList.add('sounding'));
        }
      }
      // The media clock alone moves the marker. A paused or buffering player cannot drift.
      if (!audio.paused && !frame) frame = requestAnimationFrame(() => { frame = 0; update(); });
    }
    function refresh() { unmark(); update(); } // new line breaks or late notation geometry
    function follow(e) {
      const a = e.target;
      if (a.tagName !== 'AUDIO') return;
      if (rewinding.has(a)) {
        if (e.type === 'seeking' && a.paused && a.currentTime === 0) return;
        if (e.type === 'play' || e.type === 'seeked' || e.type === 'seeking') rewinding.delete(a);
      }
      if (['ended', 'emptied', 'error'].includes(e.type)) {
        if (audio === a) clear();
        return;
      }
      if (a !== audio) {
        const playing = e.type === 'play' && !a.paused;
        const scrubbing = e.type === 'seeking' && (!audio || audio.paused);
        if (!playing && !scrubbing) return;
        clear();
        const candidate = a.closest('.cand');
        const timing = candidate && getMap(candidate);
        if (!timing) return;
        audio = a; card = candidate; map = timing;
        prepare(candidate);
      }
      update();
    }
    for (const type of ['play', 'pause', 'timeupdate', 'seeking', 'seeked', 'ended', 'emptied', 'error'])
      log.addEventListener(type, follow, true);
    function prepare(candidate) {
      const img = candidate.querySelector('img[data-notation]');
      const timing = getMap(candidate);
      if (img && timing && candidate.querySelector('audio') && (img.classList.contains('loaded') || candidate === card)) {
        notationBars(img, api, () => { prepareBars(candidate, getMap(candidate)); refresh(); });
      }
      prepareBars(candidate, timing);
    }
    function layout() {
      log.querySelectorAll('.cand').forEach(prepare);
      refresh();
    }
    function activate(el) {
      if (!log.contains(el) || !el.classList.contains('seekable')) return;
      const candidate = el.closest('.cand'), a = candidate.querySelector('audio');
      const time = seekTime(el, a, getMap(candidate));
      if (time === null) return;
      // Do not call play(), pause(), or change which version is current.
      rewinding.delete(a);
      a.currentTime = time;
      paint(a);
      follow({type:'seeking', target:a});
    }
    log.addEventListener('click', e => {
      const el = e.target.closest('.seekable');
      if (el) activate(el);
    });
    log.addEventListener('keydown', e => {
      const el = e.target;
      if (!el.matches('.seekable[role="button"]') || e.ctrlKey || e.altKey || e.metaKey) return;
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault(); e.stopPropagation(); // Space here seeks, rather than invoking the global Stop
        activate(el);
        return;
      }
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
      e.preventDefault();
      const cells = [...el.closest(views).querySelectorAll('.seekable[role="button"]')];
      const next = e.key === 'Home' ? cells[0] : e.key === 'End' ? cells.at(-1)
        : cells[cells.indexOf(el) + (e.key === 'ArrowRight' ? 1 : -1)];
      if (next) next.focus();
    });
    for (const type of ['load', 'loadedmetadata', 'durationchange', 'emptied', 'error']) {
      log.addEventListener(type, e => {
        if (e.target.matches('audio, img[data-notation]')) prepare(e.target.closest('.cand'));
      }, true);
    }
    return {clear, layout, setNotation, stop, get audio() { return audio; }};
  }

  root.followScore = followScore;
  if (typeof module !== 'undefined') module.exports = {barAt, barStart};
})(typeof window !== 'undefined' ? window : globalThis);
