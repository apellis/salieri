// Lays out a score grid (salieri/views.py `layout`) as text no wider than `width` characters: bars are packed
// into systems, with bar lines aligned across every part. Mirrors views.render; tests check they agree.
(function (root) {
  // Fill systems greedily, then even them out: the narrowest width that needs no more systems.
  function pack(bars, width) {
    const fill = limit => {
      const systems = [[]]; let used = 0;
      for (const bar of bars) {
        const bw = bar.top.length + 1;
        if (systems[systems.length - 1].length && used + bw > limit) { systems.push([]); used = 0; }
        systems[systems.length - 1].push(bar); used += bw;
      }
      return systems;
    };
    let best = fill(width);
    for (let limit = width - 1; limit > 0; limit--) {
      const next = fill(limit);
      if (next.length !== best.length) break;
      best = next;
    }
    return best;
  }

  function renderGrid(lay, width, ranges = null) {
    const out = [...lay.head];
    let bar = 0;
    for (const sec of lay.sections) {
      if (sec.heading) { if (out.length && out[out.length - 1]) out.push(''); out.push(sec.heading); }
      else if (out.length && out[out.length - 1]) out.push('');
      const parts = sec.parts;
      const gutter = Math.max(...parts.flatMap(p => p.labels.map(l => l.length)), ...parts.map(p => (p.name || '').length));
      const music = Math.max(20, width - gutter - 1);
      const systems = pack(sec.bars, music);
      systems.forEach((line, k) => {
        if (k) out.push('');
        const firstRow = out.length;
        const top = ' '.repeat(gutter + 1) + line.map(b => b.top + ' ').join('');
        if (top.trim()) out.push(top.trimEnd());
        parts.forEach((p, i) => {
          if (p.name != null) out.push(p.name.padEnd(gutter) + '|' + line.map(b => ' '.repeat(b.top.length) + '|').join(''));
          p.labels.forEach((lbl, r) => out.push(lbl.padEnd(gutter) + '|' + line.map(b => b.rows[i][r] + '|').join('')));
        });
        if (ranges) {
          let col = gutter + 1;
          const cells = line.map(b => {
            const from = col;
            col += b.top.length + 1;
            return {bar: bar++, from, to: col};
          });
          for (let i = firstRow; i < out.length; i++) ranges[i] = cells;
        }
      });
    }
    return out.join('\n').trimEnd();
  }

  // Keep all labels and music as plain text, even inside a highlight.
  function drawGrid(pre, lay, width) {
    const ranges = [], fragment = document.createDocumentFragment();
    renderGrid(lay, width, ranges).split('\n').forEach((line, i) => {
      if (i) fragment.append('\n');
      const cells = ranges[i];
      if (!cells) { fragment.append(line); return; }
      fragment.append(line.slice(0, cells[0].from));
      for (const cell of cells) {
        const span = document.createElement('span');
        span.dataset.bar = cell.bar;
        span.textContent = line.slice(cell.from, cell.to);
        fragment.append(span);
      }
    });
    pre.replaceChildren(fragment);
  }

  root.drawGrid = drawGrid;
  root.renderGrid = renderGrid;
  if (typeof module !== 'undefined') module.exports = {renderGrid};
})(typeof window !== 'undefined' ? window : globalThis);
