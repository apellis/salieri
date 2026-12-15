// Drawn tab: string lines with fret numbers, chord names above, and rhythm stems and beams below each staff, laid
// out to the width available. Input is views.tab_data; output is HTML (a heading plus an SVG per section).
(function (root) {
  const LINE = 12;          // px between strings
  const GUTTER = 26;        // string names at the left of each system
  const PAD = 10;           // px inside each bar before the first onset and after the last
  const MIN_GAP = 24;       // px between neighbouring onsets
  const BASE = 56;          // px per beat when nothing is crowded
  const STEM = 22;          // full stem length below a staff
  const REP = 9;            // extra room inside a bar for a repeat sign's lines and dots
  const C = {line: '#4a4d57', text: '#e7e6e1', chord: '#d9a85b', rhythm: '#9a9ba3', bg: '#101116', mute: '#9a9ba3'};

  const esc = s => String(s).replace(/[&<>"]/g, ch => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[ch]));
  const text = (x, y, s, attrs = '') => `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" ${attrs}>${esc(s)}</text>`;
  const line = (x1, y1, x2, y2, color, w = 1) =>
    `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${color}" stroke-width="${w}"/>`;

  // onsets of a bar across every part (and chord changes, and where rests start), so all parts share x positions
  function onsets(bar, restStarts = []) {
    const set = new Set([...bar.chords.map(c => c[0]), ...restStarts]);
    for (const p of Object.values(bar.parts)) {
      p.notes.forEach(n => set.add(n.o));
      p.damps.forEach(d => set.add(d.o));
      for (const [o] of p.dynamics || []) set.add(o);
    }
    return [...set].sort((a, b) => a - b);
  }

  // Spacing like engraved music: each gap between onsets gets room by its length, but never less than MIN_GAP,
  // so a pair of sixteenths doesn't stretch the whole bar. Returns onset -> x from the bar's inner start, and width.
  function spacing(bar, beats, restStarts) {
    const os = onsets(bar, restStarts);
    const anchors = [...new Set([0, ...os, beats])].sort((a, b) => a - b);
    const xs = new Map(); let x = 0;
    anchors.forEach((o, i) => {
      xs.set(o, x);
      if (i < anchors.length - 1) x += Math.max(MIN_GAP, (anchors[i + 1] - o) * BASE);
    });
    return {xs, width: x};
  }

  // Fill systems greedily, then even them out: the narrowest width that needs no more systems.
  function pack(widths, limit) {
    const fill = lim => {
      const out = [[]]; let used = 0;
      widths.forEach((w, i) => {
        if (out[out.length - 1].length && used + w > lim) { out.push([]); used = 0; }
        out[out.length - 1].push(i); used += w;
      });
      return out;
    };
    let best = fill(limit);
    for (let lim = limit - 4; lim > 0; lim -= 4) {
      const next = fill(lim);
      if (next.length !== best.length) break;
      best = next;
    }
    return best;
  }

  // duration in beats -> beams (0 quarter, 1 eighth, ...), stem kind and whether it's dotted
  function value(d) {
    const kinds = [[4, 'whole', 0], [2, 'half', 0], [1, 'quarter', 0], [0.5, 'eighth', 1], [0.25, 'sixteenth', 2],
                   [0.125, 'thirtysecond', 3]];
    for (const [len, kind, beams] of kinds) {
      if (Math.abs(d - len * 1.5) < 1e-6) return {kind, beams, dot: true};
      if (d >= len - 1e-6) return {kind, beams, dot: false};
    }
    return {kind: 'thirtysecond', beams: 3, dot: false};
  }

  // Rests are not usual in tab, but they make the rhythm readable: every stretch of a bar where the part sounds
  // nothing gets rests, split on the beat grid (a rest starts where its own length divides). A note held over
  // the bar line from the bar before counts as sounding. A muted stroke (x) counts until the part's next event.
  const VALUES = [4, 2, 1, 0.5, 0.25, 0.125];
  function restsOfSection(sec, partId, beats) {
    let carry = 0;
    return sec.bars.map(bar => {
      const bp = bar.parts[partId];
      const events = [...bp.notes.map(n => n.o), ...bp.damps.map(d => d.o)].sort((a, b) => a - b);
      const spans = bp.notes.map(n => [n.o, n.o + n.d]);
      for (const d of bp.damps) spans.push([d.o, events.find(o => o > d.o + 1e-6) ?? beats]);
      if (carry > 1e-6) spans.push([0, carry]);
      carry = Math.max(0, carry - beats, ...bp.notes.map(n => n.o + n.d - beats));
      if (!spans.length) return [{o: 0, v: 'bar'}];
      spans.sort((a, b) => a[0] - b[0]);
      const gaps = []; let t = 0;
      for (const [a, b] of spans) { if (a > t + 1e-6) gaps.push([t, a]); t = Math.max(t, b); }
      if (t < beats - 1e-6) gaps.push([t, beats]);
      const out = [];
      for (const [a, b] of gaps) {
        let x = a;
        while (b - x > 0.125 - 1e-6) {
          const v = VALUES.find(v => v <= b - x + 1e-6 && v <= beats && Math.abs(x / v - Math.round(x / v)) < 1e-6);
          if (!v) { x = Math.ceil(x / 0.125 - 1e-6) * 0.125; continue; }
          out.push({o: x, v}); x += v;
        }
      }
      return out;
    });
  }

  // A rest drawn in the rhythm row under the staff (y0 is its top, STEM tall), centred on x.
  function restGlyph(x, y0, v) {
    const c = C.rhythm, f = n => n.toFixed(1);
    if (v === 'bar' || v === 4) return `<line x1="${f(x - 7)}" y1="${f(y0 + 7)}" x2="${f(x + 7)}" y2="${f(y0 + 7)}" stroke="${c}" stroke-width="1"/>`
      + `<rect class="rest" x="${f(x - 5)}" y="${f(y0 + 7)}" width="10" height="4" fill="${c}"/>`;
    if (v === 2) return `<line x1="${f(x - 7)}" y1="${f(y0 + 13)}" x2="${f(x + 7)}" y2="${f(y0 + 13)}" stroke="${c}" stroke-width="1"/>`
      + `<rect class="rest" x="${f(x - 5)}" y="${f(y0 + 9)}" width="10" height="4" fill="${c}"/>`;
    if (v === 1) return `<path class="rest" d="M${f(x - 1.5)},${f(y0 + 2)} L${f(x + 2.5)},${f(y0 + 7)} L${f(x - 1.5)},${f(y0 + 12)} L${f(x + 2.5)},${f(y0 + 17)} `
      + `Q${f(x - 3.5)},${f(y0 + 15)} ${f(x + 0.5)},${f(y0 + 21)}" fill="none" stroke="${c}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>`;
    // eighth and shorter: a slanted stem with one flag per beam
    const flags = v >= 0.5 ? 1 : v >= 0.25 ? 2 : 3;
    let g = `<path class="rest" d="M${f(x + 3)},${f(y0 + 5)} L${f(x - 1 - flags)},${f(y0 + 19)}" stroke="${c}" stroke-width="1.3" stroke-linecap="round" fill="none"/>`;
    for (let k = 0; k < flags; k++) {
      const yy = y0 + 6 + k * 4.5, xx = x + 3 - k * 1.3;
      g += `<circle cx="${f(xx - 5)}" cy="${f(yy)}" r="1.9" fill="${c}"/>`
        + `<path d="M${f(xx - 5)},${f(yy + 0.8)} Q${f(xx - 2)},${f(yy + 1.6)} ${f(xx)},${f(yy - 1)}" stroke="${c}" stroke-width="1.2" fill="none"/>`;
    }
    return g;
  }

  function partHeight(part, tab) {
    if (part.fretted) return (part.strings.length - 1) * LINE;
    let depth = 1;
    for (const sec of tab.sections) for (const bar of sec.bars) {
      const counts = {};
      for (const n of bar.parts[part.id].notes) counts[n.o] = (counts[n.o] || 0) + 1;
      depth = Math.max(depth, ...Object.values(counts));
    }
    return Math.max(LINE, depth * 11);
  }

  function renderTab(tab, width) {
    const parts = tab.parts, beats = tab.beats, multi = parts.length > 1;
    const heights = Object.fromEntries(parts.map(p => [p.id, partHeight(p, tab)]));
    const group = tab.meter[1] === 8 && tab.meter[0] % 3 === 0 ? 1.5 : 1;  // beam by dotted quarter in 6/8, 9/8...
    const html = [];
    let first = true, barIndex = 0;
    for (const sec of tab.sections) {
      if (sec.heading) html.push(`<div class="tabhead">${esc(sec.heading)}</div>`);
      const rests = Object.fromEntries(parts.map(p => [p.id, restsOfSection(sec, p.id, beats)]));
      const spaced = sec.bars.map((b, i) => spacing(b, beats,
        parts.flatMap(p => rests[p.id][i].filter(r => r.v !== 'bar').map(r => r.o))));
      // A section played several times in a row is written once between repeat signs, its count above the end.
      const times = sec.times || 1, nb = sec.bars.length;
      const lpad = i => PAD + (times > 1 && i === 0 ? REP : 0), rpad = i => PAD + (times > 1 && i === nb - 1 ? REP : 0);
      const natural = spaced.map((sp, i) => sp.width + lpad(i) + rpad(i));
      const avail = Math.max(200, width - GUTTER - 4);
      const systems = pack(natural, avail);
      const svg = [];
      let y = 4;
      systems.forEach((idxs, k) => {
        const hasChords = idxs.some(i => sec.bars[i].chords.length) || (times > 1 && idxs.includes(nb - 1));
        const showTempo = first && k === 0;
        if (showTempo) { y += 16; svg.push(text(GUTTER, y - 2, `♩ = ${tab.tempo}`, `fill="${C.mute}" font-size="12"`)); }
        const systemTop = y;
        y += hasChords ? 18 : 4;
        const total = idxs.reduce((a, i) => a + natural[i], 0);
        const last = k === systems.length - 1;
        const stretch = last && systems.length > 1 && total < avail * 0.5 ? 1 : avail / total;
        // x of each bar start, and an onset -> x map per bar
        let x = GUTTER;
        const geo = idxs.map(i => {
          const w = natural[i] * stretch, bx = x, k2 = (w - lpad(i) - rpad(i)) / spaced[i].width;
          const g = {i, x0: bx, x1: bx + w, at: o => bx + lpad(i) + (spaced[i].xs.get(o) ?? (o / beats) * spaced[i].width) * k2};
          x += w; return g;
        });
        const chordY = y - 5;
        for (const g of geo) for (const [o, name] of sec.bars[g.i].chords)
          svg.push(text(g.at(o) - 4, chordY, name, `fill="${C.chord}" font-size="12" font-weight="600"`));
        const endGeo = geo.find(g => g.i === nb - 1);
        if (times > 1 && endGeo)
          svg.push(text(endGeo.x1, chordY, `${times}\u00d7`, `class="times" fill="${C.text}" font-size="12" font-weight="600" text-anchor="end"`));
        parts.forEach((p, pi) => {
          if (multi) { y += 20; svg.push(text(GUTTER, y - 9, p.name, `fill="${C.mute}" font-size="10.5" font-style="italic"`)); }
          else y += 4;
          const top = y, h = heights[p.id], bottom = top + h;
          // staff
          const nlines = p.fretted ? p.strings.length : 1;
          const lineY = s => p.fretted ? top + (s - 1) * LINE : top + h / 2;
          for (let s = 1; s <= nlines; s++) {
            svg.push(line(GUTTER, lineY(s), geo[geo.length - 1].x1, lineY(s), C.line));
            if (p.fretted) svg.push(text(GUTTER - 8, lineY(s) + 3.5, p.strings[s - 1], `fill="${C.mute}" font-size="9.5" text-anchor="end"`));
          }
          const y1 = top, y2 = p.fretted ? bottom : top + h;
          for (const g of geo) svg.push(line(g.x1, y1, g.x1, y2, C.line, 1.2));
          svg.push(line(GUTTER, y1, GUTTER, y2, C.line, 1.2));
          if (times > 1) {
            const dots = p.fretted ? [top + h * 0.4 - LINE / 2, top + h * 0.6 + LINE / 2].map(v => Math.round((v - top) / LINE - 0.5) * LINE + LINE / 2 + top)
                                   : [top + h / 2 - 4, top + h / 2 + 4];
            const sign = (xThick, xThin, xDot) => `<g class="repeat">${line(xThick, y1, xThick, y2, C.text, 3)}${line(xThin, y1, xThin, y2, C.text, 1)}`
              + dots.map(dy => `<circle cx="${xDot.toFixed(1)}" cy="${dy.toFixed(1)}" r="1.8" fill="${C.text}"/>`).join('') + '</g>';
            if (geo[0].i === 0) svg.push(sign(geo[0].x0 + 1.5, geo[0].x0 + 5, geo[0].x0 + 8.5));
            if (endGeo) svg.push(sign(endGeo.x1 - 1.5, endGeo.x1 - 5, endGeo.x1 - 8.5));
          }
          // notes
          for (const g of geo) {
            const bp = sec.bars[g.i].parts[p.id];
            const byOnset = {};
            for (const n of bp.notes) (byOnset[n.o] = byOnset[n.o] || []).push(n);
            if (p.fretted) {
              for (const n of bp.notes) {
                const cx = g.at(n.o), cy = lineY(n.s), label = String(n.f), w = 6.6 * label.length + 3;
                svg.push(`<rect x="${(cx - w / 2).toFixed(1)}" y="${(cy - 6).toFixed(1)}" width="${w.toFixed(1)}" height="12" fill="${C.bg}"/>`);
                svg.push(text(cx, cy + 4, label, `fill="${C.text}" font-size="11.5" text-anchor="middle"`));
              }
              for (const d of bp.damps) {
                if (bp.notes.some(n => n.o === d.o && n.s === d.s)) continue;
                const cx = g.at(d.o), cy = lineY(d.s);
                svg.push(`<rect x="${(cx - 4.5).toFixed(1)}" y="${(cy - 6).toFixed(1)}" width="9" height="12" fill="${C.bg}"/>`);
                svg.push(text(cx, cy + 3.5, 'x', `fill="${C.mute}" font-size="10" text-anchor="middle"`));
              }
            } else {
              for (const [o, ns] of Object.entries(byOnset)) {
                const sorted = ns.slice().sort((a, b) => b.m - a.m);  // highest on top
                const cx = g.at(+o), n = sorted.length, y0 = top + h / 2 - (n - 1) * 5.5;
                sorted.forEach((nn, j) => {
                  const w = 6.2 * nn.p.length + 4;
                  svg.push(`<rect x="${(cx - w / 2).toFixed(1)}" y="${(y0 + j * 11 - 6).toFixed(1)}" width="${w.toFixed(1)}" height="11" fill="${C.bg}"/>`);
                  svg.push(text(cx, y0 + j * 11 + 3.5, nn.p, `fill="${C.text}" font-size="10.5" text-anchor="middle"`));
                });
              }
            }
            // rhythm: one stem per onset of this part, beamed within a beat
            const os = Object.keys(byOnset).map(Number).sort((a, b) => a - b);
            const marks = os.map(o => ({o, x: g.at(o), v: value(Math.min(...byOnset[o].map(n => n.d)))}));
            const sy = bottom + 5;
            for (const r of rests[p.id][g.i])
              svg.push(restGlyph(r.v === 'bar' ? (g.x0 + g.x1) / 2 : g.at(r.o), sy, r.v));
            for (const m of marks) {
              if (m.v.kind === 'whole') continue;
              const len = m.v.kind === 'half' ? STEM / 2 : STEM;
              svg.push(line(m.x, sy, m.x, sy + len, C.rhythm, 1.1));
              if (m.v.dot) svg.push(`<circle cx="${(m.x + 4).toFixed(1)}" cy="${(sy + len - 3).toFixed(1)}" r="1.4" fill="${C.rhythm}"/>`);
            }
            // beam groups: consecutive beamed marks inside the same beat group
            let i = 0;
            while (i < marks.length) {
              if (!marks[i].v.beams) { i++; continue; }
              const g0 = Math.floor(marks[i].o / group + 1e-6);
              let j = i;
              while (j + 1 < marks.length && marks[j + 1].v.beams && Math.floor(marks[j + 1].o / group + 1e-6) === g0) j++;
              const by = sy + STEM;
              if (j > i) {
                svg.push(line(marks[i].x, by, marks[j].x, by, C.rhythm, 2.2));
                for (let b = 2; b <= 3; b++) {
                  for (let k2 = i; k2 <= j; k2++) {
                    if (marks[k2].v.beams < b) continue;
                    const nxt = k2 < j && marks[k2 + 1].v.beams >= b;
                    const x2 = nxt ? marks[k2 + 1].x : (k2 > i && marks[k2 - 1].v.beams >= b ? null : marks[k2].x + (k2 === j ? -6 : 6));
                    if (x2 !== null) svg.push(line(marks[k2].x, by - (b - 1) * 4, x2, by - (b - 1) * 4, C.rhythm, 2.2));
                  }
                }
              } else {
                for (let b = 1; b <= marks[i].v.beams; b++)
                  svg.push(line(marks[i].x, by - (b - 1) * 4, marks[i].x + 6, by - (b - 1) * 4 - 5, C.rhythm, 1.4));
              }
              i = j + 1;
            }
          }
          y = bottom + 5 + STEM + 8;
          const dynamics = geo.flatMap(g => (sec.bars[g.i].parts[p.id].dynamics || [])
            .map(([o, mark]) => [g.at(o), mark]));
          const pins = geo.flatMap(g => (sec.bars[g.i].parts[p.id].hairpins || [])
            .map(([left, right, a, b]) => [left === 0 && a > 0 && a < 1 ? g.x0 : g.at(left),
              right === beats && b > 0 && b < 1 ? g.x1 : g.at(right), a, b]));
          if (pins.length) {
            for (const [x0, x1, a, b] of pins) {
              svg.push('<g class="hairpin">' + line(x0, y + 5 - 5*a, x1, y + 5 - 5*b, C.text)
                + line(x0, y + 5 + 5*a, x1, y + 5 + 5*b, C.text) + '</g>');
            }
            y += 12;
          }
          if (dynamics.length) {
            for (const [x, mark] of dynamics)
              svg.push(text(x, y + 10, mark, `class="dynamic" fill="${C.text}" font-family="serif" font-size="16" font-weight="bold" font-style="italic" text-anchor="middle"`));
            y += 19;
          }
        });
        // One transparent target per written bar, spanning the chords and all staves in the system.
        for (const g of geo) {
          svg.push(`<rect data-bar="${barIndex++}" x="${g.x0.toFixed(1)}" y="${systemTop}" width="${(g.x1 - g.x0).toFixed(1)}" height="${y - systemTop}" rx="4" fill="none" pointer-events="none"/>`);
        }
        y += 10;
      });
      first = false;
      const h = Math.ceil(y);
      html.push(`<svg class="tab" xmlns="http://www.w3.org/2000/svg" width="${width}" height="${h}" viewBox="0 0 ${width} ${h}" `
        + `font-family="system-ui, -apple-system, Segoe UI, sans-serif">${svg.join('')}</svg>`);
    }
    return html.join('');
  }

  root.renderTab = renderTab;
  if (typeof module !== 'undefined') module.exports = {renderTab};
})(typeof window !== 'undefined' ? window : globalThis);
