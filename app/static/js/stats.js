// Detail page statistics: one small line chart per metric (one y-axis each,
// never two), a shared time range, a crosshair tooltip, and a table view.
// Data comes from /objects/<id>/stats.json; every text node is set with
// textContent.
(function () {
    const SVG = 'http://www.w3.org/2000/svg';
    const H = 150;                        // plot height in px
    const M = {top: 10, right: 12, bottom: 22, left: 64};
    const REFRESH_MS = 60000;

    const root = document.getElementById('stats');
    if (!root) return;
    const chartsEl = root.querySelector('.stats__charts');
    const statusEl = root.querySelector('.stats__status');
    const summaryEl = root.querySelector('.stats__summary');
    const tableWrap = root.querySelector('.stats__table-wrap');
    const tracksEl = root.querySelector('.stats__tracks');
    let data = null;
    let range = root.dataset.range;
    let timer = null;

    // ---- formatting ----
    function fmtBps(v) {
        if (v == null) return '—';
        const units = ['b/s', 'kb/s', 'Mb/s', 'Gb/s'];
        let i = 0;
        while (Math.abs(v) >= 1000 && i < units.length - 1) { v /= 1000; i++; }
        return (v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(v >= 10 ? 1 : 2)) + ' ' + units[i];
    }
    function fmt(unit, v) {
        if (v == null) return '—';
        if (unit === 'bps') return fmtBps(v);
        if (unit === 'ms') return (v >= 100 ? v.toFixed(0) : v.toFixed(1)) + ' ms';
        if (unit === 'dB') return v.toFixed(1) + ' dB';
        return Math.round(v).toLocaleString();
    }
    const spanSec = () => (data ? data.to - data.from : 3600);
    function fmtTime(sec, withDate) {
        const d = new Date(sec * 1000);
        return withDate
            ? d.toLocaleString([], {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'})
            : d.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
    }

    // Round tick steps (1, 2, 5 × 10^n) from 0 to the max, no finer than
    // minStep (1 for counts, so a chart peaking at 1 doesn't label 0.5 as "1").
    function niceTicks(max, count, minStep) {
        if (!(max > 0)) return [0, 1];
        const raw = max / count;
        const pow = Math.pow(10, Math.floor(Math.log10(raw)));
        const step = Math.max([1, 2, 5, 10].map(m => m * pow).find(s => s >= raw), minStep || 0);
        const ticks = [];
        for (let v = 0; v <= max + step * 0.001; v += step) ticks.push(v);
        if (ticks[ticks.length - 1] < max) ticks.push(ticks[ticks.length - 1] + step);
        return ticks;
    }

    function el(name, attrs, parent) {
        const n = document.createElementNS(SVG, name);
        for (const k in attrs) n.setAttribute(k, attrs[k]);
        if (parent) parent.appendChild(n);
        return n;
    }

    // ---- one chart ----
    // Adds the card now and returns a function that draws its plot, so every
    // card is in the grid (and the grid's columns settled) before any plot
    // measures its width.
    // opts.parent: the grid to add to (the main one by default); opts.t: the
    // series' own times (a track's differ from the source's); opts.name: what
    // the chart is of, for screen readers.
    function addChart(metric, opts = {}) {
        const card = document.createElement('figure');
        card.className = 'chart';
        const head = document.createElement('figcaption');
        head.className = 'chart__head';
        const title = document.createElement('span');
        title.className = 'chart__title';
        title.textContent = metric.label;
        const latest = document.createElement('span');
        latest.className = 'chart__latest';
        let last = null;
        for (let i = metric.values.length - 1; i >= 0; i--) {
            if (metric.values[i] != null) { last = metric.values[i]; break; }
        }
        latest.textContent = fmt(metric.unit, last);
        latest.title = 'Latest value';
        head.append(title, latest);
        card.appendChild(head);

        const box = document.createElement('div');
        box.className = 'chart__plot';
        card.appendChild(box);
        (opts.parent || chartsEl).appendChild(card);
        return () => plot(metric, box, opts.t || data.t, opts.name);
    }

    function plot(metric, box, t, name) {
        const W = Math.max(280, box.clientWidth);
        const t0 = data.from, t1 = data.to;
        const vals = metric.values;
        const max = Math.max(0, ...vals.filter(v => v != null));
        const ticks = niceTicks(max, 3, metric.unit === 'count' ? 1 : 0);
        const yMax = ticks[ticks.length - 1] || 1;
        const pw = W - M.left - M.right, ph = H - M.top - M.bottom;
        const x = s => M.left + ((s - t0) / (t1 - t0)) * pw;
        const y = v => M.top + ph - (v / yMax) * ph;

        const svg = el('svg', {viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: 'img',
            'aria-label': `${name ? name + ' ' : ''}${metric.label} over the last ${range}`});
        box.appendChild(svg);

        // Grid + y labels (recessive)
        ticks.forEach(v => {
            el('line', {x1: M.left, x2: W - M.right, y1: y(v), y2: y(v), class: 'chart__grid'}, svg);
            const lab = el('text', {x: M.left - 8, y: y(v) + 4, class: 'chart__axis', 'text-anchor': 'end'}, svg);
            lab.textContent = fmt(metric.unit, v);
        });
        // X labels: start, middle, end
        const withDate = spanSec() > 86400;
        [t0, (t0 + t1) / 2, t1].forEach((s, i) => {
            const lab = el('text', {x: x(s), y: H - 6, class: 'chart__axis',
                'text-anchor': ['start', 'middle', 'end'][i]}, svg);
            lab.textContent = fmtTime(s, withDate);
        });

        // Line + soft area, broken at gaps
        let line = '', area = '', run = [];
        const flush = () => {
            if (!run.length) return;
            line += 'M' + run.map(([a, b]) => `${a.toFixed(1)},${b.toFixed(1)}`).join('L');
            area += `M${run[0][0].toFixed(1)},${y(0)}L` +
                run.map(([a, b]) => `${a.toFixed(1)},${b.toFixed(1)}`).join('L') +
                `L${run[run.length - 1][0].toFixed(1)},${y(0)}Z`;
            run = [];
        };
        t.forEach((s, i) => { if (vals[i] == null) flush(); else run.push([x(s), y(vals[i])]); });
        flush();
        if (area) el('path', {d: area, class: 'chart__area'}, svg);
        if (line) el('path', {d: line, class: 'chart__line'}, svg);
        // A lone point has no line; mark it.
        if (vals.filter(v => v != null).length === 1) {
            const i = vals.findIndex(v => v != null);
            el('circle', {cx: x(t[i]), cy: y(vals[i]), r: 4, class: 'chart__dot'}, svg);
        }

        // Crosshair + tooltip
        const hair = el('line', {y1: M.top, y2: M.top + ph, class: 'chart__hair', visibility: 'hidden'}, svg);
        const dot = el('circle', {r: 4, class: 'chart__dot', visibility: 'hidden'}, svg);
        const tip = document.createElement('div');
        tip.className = 'chart__tip';
        tip.hidden = true;
        box.appendChild(tip);
        const hit = el('rect', {x: M.left, y: M.top, width: pw, height: ph, fill: 'transparent'}, svg);

        function nearest(px) {
            const s = t0 + ((px - M.left) / pw) * (t1 - t0);
            let best = -1, bestD = Infinity;
            t.forEach((ti, i) => {
                const d = Math.abs(ti - s);
                if (d < bestD) { bestD = d; best = i; }
            });
            return best;
        }
        function show(evt) {
            const r = svg.getBoundingClientRect();
            const i = nearest((evt.clientX - r.left) * (W / r.width));
            if (i < 0) return;
            const cx = x(t[i]);
            hair.setAttribute('x1', cx); hair.setAttribute('x2', cx);
            hair.setAttribute('visibility', 'visible');
            if (vals[i] != null) {
                dot.setAttribute('cx', cx); dot.setAttribute('cy', y(vals[i]));
                dot.setAttribute('visibility', 'visible');
            } else dot.setAttribute('visibility', 'hidden');
            const v = document.createElement('strong');
            v.textContent = vals[i] == null ? 'no data' : fmt(metric.unit, vals[i]);
            const when = document.createElement('span');
            when.textContent = fmtTime(t[i], true);
            tip.replaceChildren(v, when);
            tip.hidden = false;
            const left = (cx / W) * r.width;
            tip.style.left = Math.min(Math.max(left, 60), r.width - 60) + 'px';
        }
        function hide() {
            hair.setAttribute('visibility', 'hidden');
            dot.setAttribute('visibility', 'hidden');
            tip.hidden = true;
        }
        hit.addEventListener('pointermove', show);
        hit.addEventListener('pointerleave', hide);
    }

    function drawTable() {
        if (!data || !data.metrics.length) { tableWrap.replaceChildren(); return; }
        const table = document.createElement('table');
        table.className = 'data-table stats__tbl';
        const head = table.createTHead().insertRow();
        ['Time', ...data.metrics.map(m => m.label)].forEach(h => {
            const th = document.createElement('th'); th.textContent = h; head.appendChild(th);
        });
        const body = table.createTBody();
        for (let i = data.t.length - 1; i >= 0; i--) {   // newest first
            const row = body.insertRow();
            row.insertCell().textContent = fmtTime(data.t[i], true);
            data.metrics.forEach(m => { row.insertCell().textContent = fmt(m.unit, m.values[i]); });
        }
        tableWrap.replaceChildren(table);
    }

    function fmtSpan(sec) {
        if (sec < 60) return `${Math.round(sec)} s`;
        if (sec < 3600) return `${Math.round(sec / 60)} min`;
        if (sec < 86400) return `${Math.floor(sec / 3600)} h ${Math.round(sec % 3600 / 60)} min`;
        return `${Math.floor(sec / 86400)} d ${Math.round(sec % 86400 / 3600)} h`;
    }

    // "Up 99.82% · 2 min down" for sources, when ZEN Master sends up/downtime.
    function drawSummary() {
        if (!summaryEl) return;
        const a = data && data.availability;
        summaryEl.textContent = a
            ? `Up ${a.percent}%` + (a.downtime_s > 0 ? ` · ${fmtSpan(a.downtime_s)} down` : '')
            : '';
    }

    function render() {
        chartsEl.replaceChildren();
        drawSummary();
        if (!data) return;
        if (!data.metrics.length) {
            const p = document.createElement('p');
            p.className = 'muted';
            p.textContent = data.error
                ? `Couldn't load statistics: ${data.error}`
                : `ZEN Master has no statistics for the last ${range}.`;
            chartsEl.appendChild(p);
        }
        const draws = data.metrics.map(m => addChart(m));
        draws.push(...drawTracks());
        draws.forEach(draw => draw());
        drawTable();
    }

    // One block per track: its charts, then the content checks that stayed
    // at zero all range, so a quiet track doesn't fill the page with flat lines.
    function drawTracks() {
        if (!tracksEl) return [];
        tracksEl.replaceChildren();
        const tracks = (data && data.tracks) || [];
        if (!tracks.length) return [];
        const h = document.createElement('h3');
        h.className = 'stats__tracks-title';
        h.textContent = 'Content quality by track';
        tracksEl.appendChild(h);
        const draws = [];
        tracks.forEach(tr => {
            const block = document.createElement('section');
            block.className = 'track-stats';
            const head = document.createElement('h4');
            head.textContent = tr.label;
            block.appendChild(head);
            if (tr.clear.length) {
                const p = document.createElement('p');
                p.className = 'muted track-stats__clear';
                p.textContent = 'None in this range: ' + tr.clear.map(c => c.toLowerCase()).join(' · ');
                block.appendChild(p);
            }
            const grid = document.createElement('div');
            grid.className = 'stats__charts';
            block.appendChild(grid);
            tracksEl.appendChild(block);
            tr.metrics.forEach(m => draws.push(addChart(m, {parent: grid, t: tr.t, name: tr.label})));
        });
        return draws;
    }

    async function load() {
        clearTimeout(timer);
        statusEl.textContent = 'Loading…';
        try {
            const resp = await fetch(`${root.dataset.url}?range=${encodeURIComponent(range)}`,
                {credentials: 'same-origin', headers: {Accept: 'application/json'}});
            data = await resp.json();
            statusEl.textContent = data.error ? '' : 'Updated ' + new Date().toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
        } catch (e) {
            data = {t: [], metrics: [], error: 'the console did not answer'};
            statusEl.textContent = '';
        }
        render();
        timer = setTimeout(load, REFRESH_MS);
    }

    root.querySelectorAll('.seg__btn').forEach(btn => btn.addEventListener('click', () => {
        range = btn.dataset.range;
        root.querySelectorAll('.seg__btn').forEach(b => {
            const on = b === btn;
            b.classList.toggle('seg__btn--on', on);
            b.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
        load();
    }));

    let resizeTimer = null;
    window.addEventListener('resize', () => {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(render, 150);
    });

    load();
})();
