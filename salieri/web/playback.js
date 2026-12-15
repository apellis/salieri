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

  // Keep the engraving in an <img>. Only fetch numeric bounds for a score being followed.
  const geometry = new WeakMap();
  function markNotation(img, bar, api, refresh) {
    const src = img.getAttribute('src');
    if (!src) return;
    const saved = geometry.get(img);
    if (saved?.src !== src) {
      const entry = {src};
      geometry.set(img, entry);
      api(src + '&boxes=true').then(boxes => {
        if (geometry.get(img) !== entry || !img.isConnected) return;
        entry.boxes = boxes;
        refresh();
      }).catch(() => {}); // A missing overlay must never interrupt playback or hide the score.
      return;
    }
    const box = saved.boxes?.[bar];
    if (!box) return;
    const mark = img.nextElementSibling;
    const [left, top, width, height] = box.map(n => (100 * n) + '%');
    Object.assign(mark.style, {left, top, width, height});
    mark.classList.add('sounding');
  }

  function followScore(log, getMap, api) {
    let audio = null, card = null, map = null, current = null, frame = 0;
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
          const img = card.querySelector('img[data-notation]');
          if (img) markNotation(img, next.bar, api, refresh);
        }
      }
      // The media clock alone moves the marker. A paused or buffering player cannot drift.
      if (!audio.paused && !frame) frame = requestAnimationFrame(() => { frame = 0; update(); });
    }
    function refresh() { unmark(); update(); } // new line breaks or late notation geometry
    function follow(e) {
      const a = e.target;
      if (a.tagName !== 'AUDIO') return;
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
      }
      update();
    }
    for (const type of ['play', 'pause', 'timeupdate', 'seeking', 'seeked', 'ended', 'emptied', 'error'])
      log.addEventListener(type, follow, true);
    return {clear, refresh};
  }

  root.followScore = followScore;
  if (typeof module !== 'undefined') module.exports = {barAt};
})(typeof window !== 'undefined' ? window : globalThis);
