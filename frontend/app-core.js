/* WaterOne Monitor — shared application core.
 * Talks to the Flask API, owns state and polling, and renders into a fixed set of element ids.
 * A "skin" page supplies the markup + CSS and may override any renderer via WaterApp.init({...}).
 */
(function () {
  'use strict';

  const S = {
    dailyChart: null, dailyChartMode: null, dailyLabels: [], yoyChart: null, hourlyChart: null,
    currentRange: 14, currentTab: 'dashboard', insightsLoaded: false,
    polls: {}, monthsExpanded: false, threshold: null, lastDaily: null, lastSummary: null, lastMonthly: null, rate: 0, goal: 0, temps: {},
  };
  const skin = { chart: {}, hooks: {}, renderers: {} };

  // ── helpers ────────────────────────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);
  const fmt = (n, d = 1) => (n == null ? '—' : parseFloat(n).toLocaleString('en-US', { maximumFractionDigits: d }));
  const fmtDate = (iso) => { if (!iso) return '—'; const [y, m, d] = iso.split('-'); return new Date(y, m - 1, d).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }); };
  const fmtDateShort = (iso) => { if (!iso) return '—'; const [y, m, d] = iso.split('-'); return new Date(y, m - 1, d).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }); };
  const fmtTime = (iso) => { if (!iso) return '—'; const d = new Date(iso + (iso.endsWith('Z') ? '' : 'Z')); return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); };
  const hourLabel = (i) => `${i % 12 || 12}${i < 12 ? 'am' : 'pm'}`;
  // A 401 means dashboard sign-in is on and the session ended: go to the sign-in page.
  const authCheck = (r) => { if (r.status === 401) { location.href = '/login?next=' + encodeURIComponent(location.pathname + location.hash); throw new Error('Sign-in required'); } return r; };
  const api = async (path) => { const r = authCheck(await fetch('/api' + path)); if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); };
  const post = async (path, body, method = 'POST') => authCheck(await fetch('/api' + path, { method, headers: { 'Content-Type': 'application/json' }, body: body == null ? undefined : JSON.stringify(body) }));
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  // Water equivalents (gallons) for the fun-fact line
  const EQUIV = [
    { n: 'bathtub', p: 'bathtubs', g: 36 },
    { n: 'shower', p: 'showers', g: 17 },
    { n: 'dishwasher load', p: 'dishwasher loads', g: 4 },
  ];
  function equivalent(gal) {
    if (gal == null) return '';
    const e = gal >= 72 ? EQUIV[0] : gal >= 34 ? EQUIV[1] : EQUIV[2];
    const n = Math.round(gal / e.g);
    return `≈ ${fmt(n, 0)} ${n === 1 ? e.n : e.p}`;
  }

  // Inline SVG sparkline path for an array of numbers
  function sparkline(values, w = 120, h = 32) {
    const v = values.filter((x) => x != null);
    if (v.length < 2) return '';
    const max = Math.max(...v), min = Math.min(...v), span = max - min || 1;
    const pts = v.map((y, i) => [(i / (v.length - 1)) * w, h - ((y - min) / span) * (h - 4) - 2]);
    const d = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    const area = d + ` L${w} ${h} L0 ${h} Z`;
    return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"><path class="spark-area" d="${area}"/><path class="spark-line" d="${d}"/></svg>`;
  }

  // ── toasts ──────────────────────────────────────────────────────────────────
  function toast(msg, type = 'info', ms = 4200) {
    let root = $('toast-root');
    if (!root) { root = document.createElement('div'); root.id = 'toast-root'; document.body.appendChild(root); }
    const el = document.createElement('div');
    el.className = `toast toast-${type}`;
    el.innerHTML = `<span class="toast-msg">${esc(msg)}</span>`;
    root.appendChild(el);
    requestAnimationFrame(() => el.classList.add('show'));
    setTimeout(() => { el.classList.remove('show'); setTimeout(() => el.remove(), 400); }, ms);
  }

  // ── Chart.js theme + threshold line plugin ─────────────────────────────────
  const thresholdLine = {
    id: 'thresholdLine',
    afterDatasetsDraw(chart, _args, opts) {
      if (!opts || opts.value == null || !chart.scales.y) return;
      const y = chart.scales.y.getPixelForValue(opts.value);
      if (y < chart.chartArea.top || y > chart.chartArea.bottom) return;
      const ctx = chart.ctx; ctx.save();
      ctx.strokeStyle = opts.color || '#f00'; ctx.lineWidth = 1; ctx.setLineDash([5, 4]);
      ctx.beginPath(); ctx.moveTo(chart.chartArea.left, y); ctx.lineTo(chart.chartArea.right, y); ctx.stroke();
      ctx.setLineDash([]); ctx.fillStyle = opts.color || '#f00';
      ctx.font = `600 10px ${opts.font || 'sans-serif'}`; ctx.textAlign = 'right'; ctx.textBaseline = 'bottom';
      ctx.fillText(opts.label || 'threshold', chart.chartArea.right - 4, y - 3);
      ctx.restore();
    },
  };

  function baseOptions(extra = {}) {
    const c = skin.chart;
    return {
      responsive: true, maintainAspectRatio: false,
      animation: { duration: 600, easing: 'easeOutQuart' },
      plugins: {
        legend: { display: false },
        tooltip: {
          backgroundColor: c.tooltipBg, borderColor: c.tooltipBorder, borderWidth: 1, cornerRadius: 10, padding: 10,
          titleColor: c.tooltipTitle, bodyColor: c.tooltipBody,
          titleFont: { family: c.fontMono, size: 11 }, bodyFont: { family: c.fontBody, size: 14, weight: '700' },
          displayColors: false,
        },
      },
      scales: {
        x: { ticks: { color: c.tick, font: { family: c.fontMono, size: 10 }, maxRotation: 0, autoSkip: true, maxTicksLimit: 10 }, grid: { display: false }, border: { color: c.grid } },
        y: { ticks: { color: c.tick, font: { family: c.fontMono, size: 10 }, callback: (v) => fmt(v, 0) }, grid: { color: c.grid }, border: { display: false }, beginAtZero: true },
      },
      ...extra,
    };
  }

  // ── status / header ─────────────────────────────────────────────────────────
  async function loadStatus() {
    try {
      const s = await api('/status');
      const dot = $('status-dot'), text = $('status-text'), meta = $('header-meta');
      let state = 'ok', label = 'Live';
      const ageDays = s.latest_data ? Math.floor((Date.now() - new Date(s.latest_data + 'T12:00')) / 86400000) : null;
      if (s.scrape_running) { state = 'busy'; label = 'Fetching…'; }
      else if (s.last_scrape?.success === 0) { state = 'error'; label = 'Last fetch failed'; }
      else if (ageDays != null && ageDays > 2) { state = 'stale'; label = `Data ${ageDays} days old`; }
      if (dot) dot.className = 'status-dot ' + state;
      if (text) text.textContent = label;
      const parts = [];
      if (s.latest_data) parts.push(`Latest data ${fmtDate(s.latest_data)}`);
      if (s.retry_count > 0 && s.retry_next_run) parts.push(`Retry ${s.retry_count}/${s.retry_max} at ${s.retry_next_run}`);
      else if (s.next_run) parts.push(`Next fetch ${s.next_run}`);
      if (meta) meta.textContent = parts.join('  ·  ') || 'No data yet';
      const rb = $('refresh-btn'); if (rb && S.dailyChartMode !== 'hourly') rb.disabled = s.scrape_running;
      document.body.dataset.status = state;
      skin.hooks.onStatus?.(s, state);
    } catch (e) { console.warn(e); }
  }

  // ── summary / hero stats ────────────────────────────────────────────────────
  async function loadSummary() {
    try {
      const [s, d, cfg] = await Promise.all([api('/usage/summary'), api('/usage/daily?days=70'), api('/settings')]);
      const rateChanged = S.rate !== (cfg.water_rate || 0);
      S.threshold = s.threshold; S.lastSummary = s; S.rate = cfg.water_rate || 0; S.goal = cfg.monthly_goal || 0;
      // the months list may have rendered before the rate was known; redraw it with costs
      if (rateChanged && S.lastMonthly) (skin.renderers.monthly || renderMonthlyDefault)(S.lastMonthly);
      const series = d.data.map((x) => x.gallons);
      const last7 = series.slice(-7);
      const prior7 = series.slice(-14, -7);
      const avg = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : null);
      const yest = d.data[d.data.length - 1];
      const lastWeekSameDay = d.data[d.data.length - 8];
      // typical usage for yesterday's weekday: mean of the last 8 same-weekday readings before it
      let typical = null, dowName = '';
      if (yest) {
        const yd = new Date(yest.date + 'T12:00'); dowName = yd.toLocaleDateString('en-US', { weekday: 'long' });
        const same = d.data.slice(0, -1).filter((r) => new Date(r.date + 'T12:00').getDay() === yd.getDay()).slice(-8).map((r) => r.gallons);
        typical = avg(same);
      }
      // Month figures come from the server so the dashboard and Insights agree. Pace counts days that
      // have a reading (WaterOne posts each day the next morning), not calendar days.
      const dim = s.days_in_month || new Date(new Date().getFullYear(), new Date().getMonth() + 1, 0).getDate();
      const dom = s.month_days_recorded || 0;
      const projected = s.month_projected ?? null;
      const cost = (g) => (g != null && S.rate ? (g / 1000) * S.rate : null);
      const extra = {
        spark: last7, weekAvg: avg(last7), priorWeekAvg: avg(prior7),
        weekDelta: avg(last7) && avg(prior7) ? ((avg(last7) - avg(prior7)) / avg(prior7)) * 100 : null,
        dayDelta: yest && lastWeekSameDay && lastWeekSameDay.gallons ? ((yest.gallons - lastWeekSameDay.gallons) / lastWeekSameDay.gallons) * 100 : null,
        yesterdayDate: yest?.date, equivalent: equivalent(s.yesterday_gallons),
        pctOfThreshold: s.yesterday_gallons != null && s.threshold ? Math.min(s.yesterday_gallons / s.threshold, 1.5) : 0,
        typical, dowName, typicalDelta: typical && yest ? ((yest.gallons - typical) / typical) * 100 : null,
        rate: S.rate, costMTD: cost(s.month_total_gallons), costProjected: cost(projected), costYesterday: cost(s.yesterday_gallons), projected,
        goal: S.goal, daysInMonth: dim, dayOfMonth: dom,
        goalPace: S.goal ? S.goal * (dom / dim) : null,
        goalProjectedOver: S.goal && projected != null ? projected - S.goal : null,
      };
      (skin.renderers.stats || renderStatsDefault)(s, extra);
    } catch (e) { console.warn(e); }
  }

  function deltaChip(pct, invert = false) {
    if (pct == null || !isFinite(pct)) return '';
    const up = pct > 0; const good = invert ? up : !up;
    const arrow = up ? '↑' : '↓';
    return `<span class="delta ${good ? 'delta-good' : 'delta-bad'}">${arrow} ${Math.abs(pct).toFixed(0)}%</span>`;
  }

  function renderStatsDefault(s, x) {
    const row = $('stats-row'); if (!row) return;
    row.innerHTML = `
      <div class="stat-card hero ${s.yesterday_alert ? 'alert' : 'good'}">
        <div class="stat-label">Yesterday · ${x.yesterdayDate ? fmtDateShort(x.yesterdayDate) : ''}</div>
        <div class="stat-value">${s.yesterday_gallons != null ? fmt(s.yesterday_gallons, 0) : '—'}<span class="stat-unit">gal</span></div>
        <div class="stat-foot">${x.equivalent} ${deltaChip(x.dayDelta)} <span class="stat-hint">vs same day last week</span></div>
        ${sparkline(x.spark)}
      </div>
      <div class="stat-card"><div class="stat-label">Month to date</div><div class="stat-value">${fmt(s.month_total_gallons, 0)}<span class="stat-unit">gal</span></div><div class="stat-foot">${fmt(s.month_avg_daily, 0)} gal / day</div></div>
      <div class="stat-card"><div class="stat-label">7-day average</div><div class="stat-value">${fmt(x.weekAvg, 0)}<span class="stat-unit">gal / day</span></div><div class="stat-foot">${deltaChip(x.weekDelta)} <span class="stat-hint">vs previous week</span></div></div>
      <div class="stat-card"><div class="stat-label">All-time average</div><div class="stat-value">${fmt(s.all_time_avg, 0)}<span class="stat-unit">gal / day</span></div><div class="stat-foot">record day ${fmt(s.all_time_max, 0)} gal</div></div>
      <div class="stat-card threshold"><div class="stat-label">Alert threshold</div><div class="stat-value">${fmt(s.threshold, 0)}<span class="stat-unit">gal / day</span></div><div class="stat-foot">${s.yesterday_gallons != null ? Math.round(x.pctOfThreshold * 100) + '% used yesterday' : ''}</div></div>`;
  }

  // ── daily chart + hourly drill-down ─────────────────────────────────────────
  function setRange(days, btn) {
    S.currentRange = days;
    document.querySelectorAll('.range-tab').forEach((t) => t.classList.remove('active'));
    btn?.classList.add('active');
    loadDaily(days);
    const ar = $('alert-range'); if (ar) ar.textContent = `Last ${days} days`;
  }

  async function loadDaily(days) {
    try {
      const d = await api(`/usage/daily?days=${days}`);
      S.lastDaily = d;
      if (S.dailyChartMode !== 'hourly') renderDailyChart(d.data, d.threshold);
      (skin.renderers.alerts || renderAlertsDefault)(d.alerts, d.threshold);
    } catch (e) { console.warn(e); }
  }

  function renderDailyChart(data, threshold) {
    const c = skin.chart;
    const labels = data.map((d) => d.date), values = data.map((d) => d.gallons);
    const temps = data.map((d) => (d.temp == null ? null : d.temp));
    const hasTemp = temps.some((t) => t != null);
    const colors = values.map((v) => (v > threshold ? c.alert : c.bar));
    const bg = values.map((v) => (v > threshold ? c.alertBg : c.barBg));
    S.dailyLabels = labels;
    const tempDataset = { type: 'line', data: temps, yAxisID: 'y2', borderColor: c.temp || '#fbbf24', borderWidth: 1.5, pointRadius: 0, tension: 0.4, spanGaps: true, order: 0, label: 'temp' };
    if (S.dailyChart && S.dailyChartMode === 'daily') {
      const ch = S.dailyChart;
      ch.data.labels = labels; ch.data.datasets[0].data = values;
      ch.data.datasets[0].backgroundColor = bg; ch.data.datasets[0].borderColor = colors;
      if (ch.data.datasets[1]) ch.data.datasets[1].data = temps;
      ch.options.plugins.thresholdLine.value = threshold;
      ch.update();
      return;
    }
    if (S.dailyChart) S.dailyChart.destroy();
    const ctx = $('daily-chart').getContext('2d');
    const dopts = baseOptions({
        onClick: (_e, els) => { const el = els.find((e) => e.datasetIndex === 0) || els[0]; if (el) { const date = S.dailyLabels[el.index]; if (date) loadHourlyChart(date); } },
        onHover: (e, els) => { e.native.target.style.cursor = els.length ? 'pointer' : 'default'; },
        plugins: {
          legend: { display: false },
          thresholdLine: { value: threshold, color: c.alert, label: `${fmt(threshold, 0)} gal limit`, font: c.fontMono },
          tooltip: { ...baseOptions().plugins.tooltip, filter: (i) => i.datasetIndex === 0, callbacks: { title: (i) => fmtDateShort(i[0].label), label: (i) => ` ${fmt(i.raw, 0)} gal  ·  tap for hourly`, afterLabel: (i) => (temps[i.dataIndex] != null ? ` ${Math.round(temps[i.dataIndex])}°F average` : '') } },
        },
      });
    dopts.scales.y2 = { position: 'right', display: hasTemp, grid: { display: false }, border: { display: false }, ticks: { color: c.temp || '#fbbf24', font: { family: c.fontMono, size: 10 }, callback: (v) => v + '°' }, suggestedMin: 20, suggestedMax: 100 };
    S.dailyChart = new Chart(ctx, {
      type: 'bar',
      data: { labels, datasets: [{ data: values, backgroundColor: bg, borderColor: colors, borderWidth: 1.5, borderRadius: c.barRadius ?? 6, borderSkipped: false, maxBarThickness: 42, hoverBackgroundColor: colors, order: 1 }, ...(hasTemp ? [tempDataset] : [])] },
      options: dopts,
      plugins: [thresholdLine],
    });
    const tl = $('temp-legend'); if (tl) tl.style.display = hasTemp ? 'inline-flex' : 'none';
    S.dailyChartMode = 'daily';
  }

  async function loadHourlyChart(date) {
    try {
      const d = await api(`/usage/hourly?date=${date}`);
      const c = skin.chart;
      S.dailyChartMode = 'hourly';
      $('chart-title').textContent = `${fmtDateShort(date)} · hourly`;
      $('range-controls').style.display = 'none';
      $('back-controls').style.display = 'flex';
      const rb = $('refresh-btn'); if (rb) rb.disabled = true;
      const note = $('hourly-note');
      if (!d.data || !d.data.length) {
        $('daily-chart').style.display = 'none';
        $('hourly-empty').style.display = 'block';
        if (note) note.textContent = '';
        return;
      }
      $('hourly-empty').style.display = 'none';
      $('daily-chart').style.display = 'block';
      const values = Array(24).fill(null);
      d.data.forEach((h) => { values[h.hour] = h.gallons; });
      const total = values.reduce((a, b) => a + (b || 0), 0);
      const peakIdx = values.indexOf(Math.max(...values.filter((v) => v != null)));
      const night = values.slice(1, 5).filter((v) => v != null);
      const nightMin = night.length ? Math.min(...night) : null;
      if (note) note.innerHTML = `Peak <b>${hourLabel(peakIdx)}</b> at ${fmt(values[peakIdx], 0)} gal · total ${fmt(total, 0)} gal` +
        (nightMin != null && nightMin >= 3 ? ` · <span class="note-warn">overnight never dropped below ${fmt(nightMin, 0)} gal/hr, possible leak</span>` : nightMin != null ? ' · overnight idle, no leak signs' : '');
      const bg = values.map((v, i) => (v == null ? 'transparent' : i === peakIdx ? c.alertBg : c.barBg));
      const bd = values.map((v, i) => (v == null ? 'transparent' : i === peakIdx ? c.alert : c.bar));
      if (S.dailyChart) S.dailyChart.destroy();
      const ctx = $('daily-chart').getContext('2d');
      ctx.canvas.style.cursor = 'default';
      const opts = baseOptions({
        interaction: { mode: 'index', intersect: false },
        plugins: { legend: { display: false }, tooltip: { ...baseOptions().plugins.tooltip, callbacks: { label: (i) => (i.raw != null ? ` ${fmt(i.raw, 0)} gal` : ' no data') } } },
      });
      opts.scales.x.ticks.maxTicksLimit = 12;
      S.dailyChart = new Chart(ctx, {
        type: 'bar',
        data: { labels: Array.from({ length: 24 }, (_, i) => hourLabel(i)), datasets: [{ data: values, backgroundColor: bg, borderColor: bd, borderWidth: 1.5, borderRadius: c.barRadius ?? 6, borderSkipped: false }] },
        options: opts,
      });
    } catch (e) { console.error(e); }
  }

  function backToDaily() {
    $('chart-title').textContent = 'Daily usage';
    $('range-controls').style.display = 'flex';
    $('back-controls').style.display = 'none';
    $('hourly-empty').style.display = 'none';
    $('daily-chart').style.display = 'block';
    const note = $('hourly-note'); if (note) note.textContent = '';
    const rb = $('refresh-btn'); if (rb) rb.disabled = false;
    S.dailyChartMode = null;
    loadDaily(S.currentRange);
  }

  // ── monthly / alerts / logs ─────────────────────────────────────────────────
  async function loadMonthly() {
    try {
      const d = await api('/usage/monthly');
      S.lastMonthly = d.data;
      (skin.renderers.monthly || renderMonthlyDefault)(d.data);
    } catch (e) { console.warn(e); }
  }
  function renderMonthlyDefault(data) {
    const el = $('monthly-list'); if (!el) return;
    if (!data.length) { el.innerHTML = '<div class="empty-state">No data yet</div>'; return; }
    const max = Math.max(...data.map((m) => m.total_gallons));
    const shown = S.monthsExpanded ? data : data.slice(0, 6);
    el.innerHTML = shown.map((m, i) => {
      const [yr, mo] = m.month.split('-');
      const label = new Date(yr, mo - 1).toLocaleString('default', { month: 'long' });
      const prev = data[i + 1];
      const delta = prev ? ((m.avg_daily - prev.avg_daily) / prev.avg_daily) * 100 : null;
      return `<div class="month-row" style="--pct:${((m.total_gallons / max) * 100).toFixed(1)}%">
        <div class="month-bar"></div>
        <div class="month-meta"><div class="month-name">${label} <span class="month-year">${yr}</span></div><div class="month-sub">${m.days_recorded} days · ${fmt(m.avg_daily, 0)}/day ${deltaChip(delta)}</div></div>
        <div class="month-gallons">${fmt(m.total_gallons, 0)}<span>gal</span>${S.rate ? `<div class="month-cost">$${fmt((m.total_gallons / 1000) * S.rate, 2)}</div>` : ''}</div>
      </div>`;
    }).join('') + (data.length > 6 ? `<button class="more-btn" onclick="WaterApp.toggleMonths()">${S.monthsExpanded ? 'Show last 6 months' : `Show all ${data.length} months`}</button>` : '');
  }
  function toggleMonths() { S.monthsExpanded = !S.monthsExpanded; if (S.lastMonthly) (skin.renderers.monthly || renderMonthlyDefault)(S.lastMonthly); }

  function renderAlertsDefault(alerts, threshold) {
    const el = $('alerts-list'); if (!el) return;
    if (!alerts || !alerts.length) { el.innerHTML = '<div class="empty-state happy">No high-usage days. Nice.</div>'; return; }
    const sorted = [...alerts].sort((a, b) => b.gallons - a.gallons);
    el.innerHTML = sorted.slice(0, 5).map((a) => `
      <div class="alert-row" onclick="WaterApp.loadHourlyChart('${a.date}')" title="View hourly">
        <div class="alert-date">${fmtDateShort(a.date)}</div>
        <div class="alert-gal">${fmt(a.gallons, 0)} gal</div>
        <div class="alert-over">+${fmt(a.gallons - threshold, 0)}</div>
      </div>`).join('') + (sorted.length > 5 ? `<div class="panel-foot">+${sorted.length - 5} more over the limit in this range</div>` : '');
  }

  async function loadLogs() {
    try {
      const d = await api('/logs?limit=8');
      const el = $('log-list'); if (!el) return;
      if (!d.logs.length) { el.innerHTML = '<div class="empty-state">No logs yet</div>'; return; }
      el.innerHTML = d.logs.map((l) => `
        <div class="log-row ${l.success ? 'ok' : 'fail'}" id="log-row-${l.id}">
          <span class="log-time">${fmtTime(l.run_at)}</span>
          <span class="log-dot"></span>
          <span class="log-msg">${esc(l.message || '—')}</span>
          <button class="log-del" onclick="WaterApp.deleteLog(${l.id})" title="Delete">×</button>
        </div>`).join('');
    } catch (e) { console.warn(e); }
  }
  async function clearLogs() { if (!confirm('Clear all scrape logs?')) return; await fetch('/api/logs/clear', { method: 'DELETE' }); loadLogs(); }
  async function deleteLog(id) { await fetch(`/api/logs/${id}`, { method: 'DELETE' }); $(`log-row-${id}`)?.remove(); }

  // ── leak watch ──────────────────────────────────────────────────────────────
  async function loadLeakWatch() {
    try { const d = await api('/usage/leakwatch'); (skin.renderers.leak || renderLeakDefault)(d); } catch (e) { console.warn(e); }
  }
  function renderLeakDefault(d) {
    const el = $('leak-panel'); if (!el) return;
    const base = d.baseline_gph ?? 0, thr = d.threshold_gph ?? 2;
    const copy = {
      leak: `Overnight flow has stayed high ${d.consecutive >= d.streak_to_alert ? `for <b>${d.consecutive} nights in a row</b> (${d.elevated_last7} of the last 7)` : `on <b>${d.elevated_last7} of the last 7 nights</b>`}. Your quiet-hours baseline is ${fmt(base, 1)} gal/hr; lately it averages <b>${fmt(d.recent_avg_gph, 1)}</b>. That pattern usually means a running toilet, a dripping valve, or irrigation left on.`,
      watch: `A couple of recent nights ran above your usual overnight baseline of ${fmt(base, 1)} gal/hr. Not a pattern yet, so nothing to act on. It becomes an alert after ${d.streak_to_alert} nights in a row.`,
      clear: `Overnight flow sits at your normal baseline of ${fmt(base, 1)} gal/hr. One-off nights are ignored; only a sustained rise counts.`,
      nodata: 'No overnight hourly data yet. Run “Backfill hourly”.',
    }[d.status];
    const monthOf = (iso) => new Date(iso + 'T12:00').toLocaleDateString('en-US', { month: 'short' });
    const scaleMax = Math.max(thr * 2, ...d.nights.map((n) => n.min_gph || 0), 1);
    // Nights shown red: only when the status is "possible leak" — the current run of raised nights
    // (incomplete nights don't break it) plus any raised night in the last 7 complete ones.
    const flagged = new Set();
    if (d.status === 'leak') {
      for (let k = d.nights.length - 1; k >= 0; k--) { const n = d.nights[k]; if (n.elevated) flagged.add(k); else if (n.complete) break; }
      d.nights.map((n, k) => [n, k]).filter(([n]) => n.complete).slice(-7).forEach(([n, k]) => { if (n.elevated) flagged.add(k); });
    }
    const strip = d.nights.map((n, i) => {
      const isLead = (k) => k === 0 || (k > 0 && k < d.nights.length && d.nights[k].date.slice(0, 7) !== d.nights[k - 1].date.slice(0, 7));
      const showMonth = isLead(i);
      const nearLead = [i - 2, i - 1, i + 1, i + 2].some((k) => k >= 0 && k < d.nights.length && isLead(k));
      const label = showMonth ? `${monthOf(n.date)} ${parseInt(n.date.slice(8))}` : (parseInt(n.date.slice(8)) % 5 === 0 && !nearLead ? String(parseInt(n.date.slice(8))) : '');
      const cls = !n.complete ? 'partial' : flagged.has(i) ? 'flag' : n.elevated ? 'raised' : 'ok';
      return `<div class="leak-night ${cls}" title="Night of ${fmtDateShort(n.date)}: lowest hour ${fmt(n.min_gph, 1)} gal/hr${n.elevated ? ' (above baseline)' : ''}" onclick="WaterApp.loadHourlyChart('${n.date}')"><i style="height:${Math.max(3, Math.min(100, ((n.min_gph || 0) / scaleMax) * 100)).toFixed(0)}%"></i><span class="${showMonth ? 'lead' : ''}">${label}</span></div>`;
    }).join('');
    const range = d.nights.length ? `${fmtDateShort(d.nights[0].date)} – ${fmtDateShort(d.nights[d.nights.length - 1].date)}` : '';
    el.innerHTML = `<div class="tile-head"><h2 class="panel-title">Leak watch</h2><span class="leak-badge ${d.status}">${{ leak: 'possible leak', watch: 'watching', clear: 'all clear', nodata: 'no data' }[d.status]}</span></div>
      <div class="leak-copy">${copy}</div>
      <div class="leak-strip" style="--cols:${Math.max(d.nights.length, 1)}"><div class="leak-line" style="bottom:${Math.min(96, (thr / scaleMax) * 100).toFixed(0)}%" title="elevated above ${fmt(thr, 1)} gal/hr"></div>${strip || '<div class="empty-state">—</div>'}</div>
      <div class="foot-key">
        <div class="foot-sub">Each bar is one night's lowest hourly flow between 1 and 5 am${range ? `, ${range}` : ''}. Tap a bar to see that night hour by hour.</div>
        <div class="foot-legend">
          <span><i class="sw ok"></i>Normal</span>
          <span><i class="sw raised"></i>Above the line</span>
          ${flagged.size ? '<span><i class="sw flag"></i>Possible leak</span>' : ''}
          <span><i class="sw line"></i>${fmt(thr, 1)} gal/hr alert line</span>
          ${d.nights.some((n) => !n.complete) ? '<span><i class="sw partial"></i>Incomplete night</span>' : ''}
        </div>
      </div>`;
  }

  // ── hour-of-day pattern map ────────────────────────────────────────────────
  async function loadPatternMap() {
    try { const d = await api('/usage/hourly/grid?days=14'); (skin.renderers.pattern || renderPatternDefault)(d); } catch (e) { console.warn(e); }
  }
  function renderPatternDefault(d) {
    const el = $('pattern-container'); if (!el) return;
    if (!d.dates.length) { el.innerHTML = '<div class="empty-state">No hourly data yet. Run “Backfill hourly”.</div>'; return; }
    const max = Math.max(d.max, 1);
    const hourTotals = Array(24).fill(0);
    const rows = d.dates.map((date) => {
      const vals = d.rows[date];
      vals.forEach((v, h) => { hourTotals[h] += v || 0; });
      return `<div class="pm-row"><span class="pm-date" onclick="WaterApp.loadHourlyChart('${date}')">${fmtDateShort(date).replace(',', '')}</span>${vals.map((v, h) => `<i class="pm-cell" style="--a:${v == null ? 0 : Math.max(0.06, Math.sqrt(v / max)).toFixed(2)}" title="${fmtDateShort(date)} ${hourLabel(h)}: ${v == null ? 'no data' : fmt(v, 0) + ' gal'}"></i>`).join('')}</div>`;
    }).join('');
    const busiest = hourTotals.indexOf(Math.max(...hourTotals));
    el.innerHTML = `<div class="pm-head"><span></span>${Array.from({ length: 24 }, (_, h) => `<b>${h % 3 === 0 ? hourLabel(h).replace('m', '') : ''}</b>`).join('')}</div>${rows}
      <div class="foot-key">
        <div class="foot-sub">Each square is one hour; brighter means more water. Busiest hour over these ${d.dates.length} days: <b>${hourLabel(busiest)}</b>. Tap a date to see that day hour by hour.</div>
        <div class="foot-legend"><span>Less<span class="foot-scale">${[0.06, 0.3, 0.55, 0.8, 1].map((a) => `<i class="pm-cell" style="--a:${a}"></i>`).join('')}</span>More</span></div>
      </div>`;
  }

  // ── records ─────────────────────────────────────────────────────────────────
  async function loadRecords() {
    try { const d = await api('/usage/records'); (skin.renderers.records || renderRecordsDefault)(d); } catch (e) { console.warn(e); }
  }
  function renderRecordsDefault(r) {
    const el = $('records-panel'); if (!el) return;
    if (!r || !r.highest_day) { el.innerHTML = '<div class="panel-title">Records</div><div class="empty-state">No data yet</div>'; return; }
    const mon = (m) => (m ? new Date(m.month + '-15T12:00').toLocaleDateString('en-US', { month: 'short', year: 'numeric' }) : '—');
    el.innerHTML = `<div class="tile-head"><h2 class="panel-title">Records</h2><span class="stat-hint">${fmt(r.days_tracked, 0)} days since ${fmtDate(r.first_date)}</span></div>
      <div class="rec-grid">
        <div class="rec bad" onclick="WaterApp.loadHourlyChart('${r.highest_day.date}');WaterApp.switchTab('dashboard')"><div class="stat-label">Thirstiest day</div><div class="rec-val">${fmt(r.highest_day.gallons, 0)}<span>gal</span></div><div class="rec-sub">${fmtDate(r.highest_day.date)}</div></div>
        <div class="rec good" onclick="WaterApp.loadHourlyChart('${r.lowest_day.date}');WaterApp.switchTab('dashboard')"><div class="stat-label">Lightest day</div><div class="rec-val">${fmt(r.lowest_day.gallons, 0)}<span>gal</span></div><div class="rec-sub">${fmtDate(r.lowest_day.date)}</div></div>
        <div class="rec good"><div class="stat-label">Longest streak</div><div class="rec-val">${r.longest_streak.days}<span>days</span></div><div class="rec-sub">${r.longest_streak.start ? 'under limit · ' + fmtDate(r.longest_streak.start) + ' → ' + fmtDate(r.longest_streak.end) : 'under limit'}</div></div>
        <div class="rec good"><div class="stat-label">Leanest month</div><div class="rec-val">${r.best_month ? fmt(r.best_month.total, 0) : '—'}<span>gal</span></div><div class="rec-sub">${mon(r.best_month)}</div></div>
        <div class="rec bad"><div class="stat-label">Heaviest month</div><div class="rec-val">${r.worst_month ? fmt(r.worst_month.total, 0) : '—'}<span>gal</span></div><div class="rec-sub">${mon(r.worst_month)}</div></div>
        <div class="rec"><div class="stat-label">Lifetime</div><div class="rec-val">${fmt(r.total_gallons / 1000, 1)}<span>k gal</span></div><div class="rec-sub">${S.rate ? '≈ $' + fmt((r.total_gallons / 1000) * S.rate, 0) + ' at today’s rate' : equivalent(r.total_gallons)}</div></div>
      </div>`;
  }

  // ── actions ─────────────────────────────────────────────────────────────────
  function pollUntilIdle(key, ms, done) {
    if (S.polls[key]) clearInterval(S.polls[key]);
    S.polls[key] = setInterval(async () => {
      try { const s = await api('/status'); if (!s.scrape_running) { clearInterval(S.polls[key]); S.polls[key] = null; done(); } } catch (e) { /* keep polling */ }
    }, ms);
  }
  async function triggerScrape() {
    const btn = $('refresh-btn'); btn.disabled = true; btn.classList.add('working');
    try {
      const r = await post('/scrape');
      if (r.status === 409) { toast('A fetch is already running.', 'warn'); btn.disabled = false; btn.classList.remove('working'); return; }
      toast('Fetching the latest readings from WaterOne…');
      pollUntilIdle('scrape', 3000, () => { btn.disabled = false; btn.classList.remove('working'); loadDashboard(); if (S.insightsLoaded) loadInsights(); toast('Fetch complete.', 'good'); });
    } catch (e) { console.error(e); btn.disabled = false; btn.classList.remove('working'); }
  }
  async function triggerBackfill() {
    if (!confirm('Fetch the full history from WaterOne? This takes about a minute.')) return;
    const btn = $('backfill-btn'); btn.disabled = true; btn.classList.add('working');
    try {
      const r = await post('/backfill');
      if (r.status === 409) { toast('A fetch is already running.', 'warn'); btn.disabled = false; btn.classList.remove('working'); return; }
      toast('Backfilling history…');
      pollUntilIdle('backfill', 4000, () => { btn.disabled = false; btn.classList.remove('working'); loadDashboard(); if (S.insightsLoaded) loadInsights(); toast('History backfill complete.', 'good'); });
    } catch (e) { console.error(e); btn.disabled = false; btn.classList.remove('working'); }
  }
  async function triggerHourlyBackfill() {
    if (!confirm('Fetch hourly detail for every stored day? This can take several minutes.')) return;
    const btn = $('backfill-hourly-btn'); btn.disabled = true; btn.classList.add('working');
    try {
      const r = await post('/backfill/hourly');
      if (r.status === 409) { toast('A fetch is already running.', 'warn'); btn.disabled = false; btn.classList.remove('working'); return; }
      toast('Backfilling hourly detail…');
      pollUntilIdle('hourly', 5000, () => { btn.disabled = false; btn.classList.remove('working'); toast('Hourly backfill complete.', 'good'); });
    } catch (e) { console.error(e); btn.disabled = false; btn.classList.remove('working'); }
  }

  // ── settings ────────────────────────────────────────────────────────────────
  // One page, one Save bar. Field values and notification services are kept as a snapshot of
  // what the server has; the bar shows whenever the form differs from it.
  const SV = {
    ntfy: ['ntfy', '#22d3ee', 'N', 'ntfys://ntfy.sh/your-topic', 'Add ?token=tk_… for a protected topic.'],
    discord: ['Discord', '#8b5cf6', 'D', 'https://discord.com/api/webhooks/…', 'Server Settings → Integrations → Webhooks.'],
    pushover: ['Pushover', '#60a5fa', 'P', 'pover://user-key@app-token', 'Your user key and an app token.'],
    telegram: ['Telegram', '#38bdf8', 'T', 'tgram://bot-token/chat-id', 'Token from @BotFather and your chat ID.'],
    gotify: ['Gotify', '#a3e635', 'G', 'gotifys://host/app-token', 'Your server and an app token.'],
    email: ['Email', '#fbbf24', '@', 'mailtos://user:app-password@example.com', 'Use an app password, not your main one.'],
    slack: ['Slack', '#f472b6', 'S', 'https://hooks.slack.com/services/…', 'An incoming webhook URL.'],
    other: ['Other', '#8d97ad', '+', 'any Apprise URL', 'See the Apprise wiki for 100+ services.'],
  };
  const EV = [['threshold', 'High usage'], ['leak', 'Leak'], ['failure', 'Fetch failed']];
  const FIELDS = ['threshold-input', 'water-rate', 'monthly-goal', 'fetch-time', 'retry-interval', 'max-retries'];
  const N = { saved: { fields: {}, targets: '[]' }, targets: [], open: -1, status: {} };
  const pad2 = (n) => String(n).padStart(2, '0');
  const fieldValues = () => Object.fromEntries(FIELDS.map((id) => [id, $(id) ? $(id).value : '']));

  function settingsDirty() {
    const f = fieldValues();
    const changed = FIELDS.some((id) => String(f[id]) !== String(N.saved.fields[id] ?? '')) || JSON.stringify(N.targets) !== N.saved.targets;
    $('savebar')?.classList.toggle('show', changed && S.currentTab === 'settings');
    return changed;
  }

  async function loadSettings() {
    try {
      const s = await api('/settings');
      const set = (id, v) => { if ($(id)) $(id).value = v; };
      set('threshold-input', s.alert_threshold ?? '');
      set('water-rate', s.water_rate || '');
      set('monthly-goal', s.monthly_goal || '');
      set('fetch-time', `${pad2(s.scrape_hour ?? 6)}:${pad2(s.scrape_minute ?? 0)}`);
      set('retry-interval', s.retry_interval_minutes ?? '');
      set('max-retries', s.max_retries ?? '');
      N.saved.fields = fieldValues();
      const txt = (id, v) => { if ($(id)) $(id).textContent = v; };
      txt('acct-number', s.account_number || '—');
      txt('acct-meter', s.meter_id || '—');
      txt('acct-oldest', s.oldest_dtm ? fmtDate(s.oldest_dtm) : '—');
      txt('acct-history', s.oldest_dtm ? 'Oldest day on record.' : 'Fills in after the first fetch.');
      txt('acct-tz', `${s.timezone || ''}${s.tz_abbr ? ` (${s.tz_abbr})` : ''}` || '—');
      const row = $('signin-row'); if (row) row.hidden = !s.auth_enabled;
      if (s.auth_enabled && $('signin-user')) $('signin-user').innerHTML = `Signed in as <b>${esc(s.dashboard_user || '')}</b>. Sessions last 30 days.`;
      const nr = $('settings-next-run'); if (nr) nr.innerHTML = s.next_run_local ? `Next: <b>${esc(s.next_run_local)}</b>` : '';
      settingsDirty();
    } catch (e) { console.warn(e); }
  }

  async function loadNotifications() {
    try {
      const n = await api('/settings/notifications');
      N.targets = (n.targets || []).map((t) => ({ service: SV[t.service] ? t.service : 'other', label: t.label || '', url: t.url || '', events: EV.map(([k]) => k).filter((k) => (Array.isArray(t.events) ? t.events.includes(k) : t.events?.[k])) }));
      N.saved.targets = JSON.stringify(N.targets); N.open = -1; N.status = {};
      renderServices(); settingsDirty();
    } catch (e) { console.warn(e); }
  }

  function renderServices() {
    const list = $('svc-list'); if (!list) return;
    if (!N.targets.length) {
      list.innerHTML = '<div class="srow"><div><div class="t">No services yet</div><div class="d">Use <b>+ Add service</b> to get alerts on your phone or in chat.</div></div><span></span></div>';
      return;
    }
    list.innerHTML = N.targets.map((t, i) => {
      const [name, color, letter, ph, hint] = SV[t.service];
      const st = N.status[i];
      const sub = st ? `<div class="svc-u ${st.ok ? 'ok' : 'bad'}">${esc(st.msg)}</div>` : `<div class="svc-u">${esc(t.url || 'No URL yet — click to set it up')}</div>`;
      const pills = EV.map(([k, lbl]) => `<button type="button" class="pill${t.events.includes(k) ? ' on' : ''}" onclick="event.stopPropagation();WaterApp.svcToggleEvent(${i},'${k}')">${lbl}</button>`).join('');
      const edit = N.open === i ? `<div class="svc-edit" onclick="event.stopPropagation()">
          <label class="in"><input data-i="${i}" data-k="url" placeholder="${esc(ph)}" value="${esc(t.url)}" spellcheck="false" autocapitalize="none" oninput="WaterApp.svcInput(this)"></label>
          <div class="row2"><label class="in" style="width:auto;flex:1"><input data-i="${i}" data-k="label" maxlength="40" placeholder="Label (optional)" value="${esc(t.label)}" oninput="WaterApp.svcInput(this)"></label>
          <span class="hint">${esc(hint)}</span><button type="button" class="lnk" onclick="WaterApp.svcRemove(${i})">Remove</button></div></div>` : '';
      return `<div class="svc-row" onclick="WaterApp.svcOpen(${i})">
          <span class="ico" style="background:${color}">${letter}</span>
          <div style="min-width:0"><div class="svc-n">${esc(name)}${t.label ? ` <span>· ${esc(t.label)}</span>` : ''}</div>${sub}</div>
          <div class="pills">${pills}</div>
          <button type="button" class="btn sm" onclick="event.stopPropagation();WaterApp.svcTest(${i},this)">Test</button>
        </div>${edit}`;
    }).join('');
  }
  function svcOpen(i) { N.open = N.open === i ? -1 : i; renderServices(); if (N.open === i) focusUrl(i); }
  function focusUrl(i) { const el = document.querySelector(`#svc-list input[data-i="${i}"][data-k="url"]`); if (el && !el.value) el.focus(); }
  function svcInput(el) { const t = N.targets[+el.dataset.i]; if (!t) return; t[el.dataset.k] = el.value; delete N.status[+el.dataset.i]; settingsDirty(); }
  function svcToggleEvent(i, k) { const t = N.targets[i]; const on = t.events.includes(k) ? t.events.filter((e) => e !== k) : [...t.events, k]; t.events = EV.map(([e]) => e).filter((e) => on.includes(e)); renderServices(); settingsDirty(); }
  function svcRemove(i) { N.targets.splice(i, 1); N.status = {}; N.open = -1; renderServices(); settingsDirty(); }
  function svcAdd(service) {
    $('svc-menu')?.classList.remove('open');
    N.targets.push({ service, label: '', url: '', events: EV.map(([k]) => k) });
    N.open = N.targets.length - 1; renderServices(); focusUrl(N.open); settingsDirty();
  }
  function toggleAddMenu(ev) {
    ev.stopPropagation();
    const m = $('svc-menu'); if (!m) return;
    if (!m.innerHTML) m.innerHTML = Object.entries(SV).map(([k, [name, color, letter]]) => `<button type="button" onclick="WaterApp.svcAdd('${k}')"><span class="ico" style="background:${color}">${letter}</span>${name}</button>`).join('');
    m.classList.toggle('open');
  }
  document.addEventListener('click', () => $('svc-menu')?.classList.remove('open'));
  async function svcTest(i, btn) {
    const t = N.targets[i]; if (!t) return;
    if (!t.url.trim()) { N.open = i; renderServices(); focusUrl(i); return toast('Enter a URL first.', 'warn'); }
    btn.disabled = true; btn.textContent = 'Sending…';
    try {
      const d = await (await post('/settings/notifications/test', { url: t.url })).json();
      N.status[i] = d.error ? { ok: false, msg: d.error } : { ok: true, msg: 'Test sent — check your device.' };
    } catch (e) { N.status[i] = { ok: false, msg: e.message }; }
    renderServices();
  }

  function discardSettings() { loadSettings(); loadNotifications(); }
  async function saveAllSettings() {
    const btn = $('save-all-btn'); const f = fieldValues(); const was = N.saved.fields;
    const body = {};
    const changed = (id) => String(f[id]) !== String(was[id] ?? '');
    if (changed('threshold-input')) body.alert_threshold = f['threshold-input'];
    if (changed('water-rate')) body.water_rate = f['water-rate'] || 0;
    if (changed('monthly-goal')) body.monthly_goal = f['monthly-goal'] || 0;
    if (changed('retry-interval')) body.retry_interval_minutes = f['retry-interval'];
    if (changed('max-retries')) body.max_retries = f['max-retries'];
    if (changed('fetch-time')) {
      const m = /^(\d{1,2}):(\d{2})/.exec(f['fetch-time'] || '');
      if (!m) return toast('Pick a fetch time.', 'warn');
      body.scrape_hour = +m[1]; body.scrape_minute = +m[2];
    }
    const targetsChanged = JSON.stringify(N.targets) !== N.saved.targets;
    if (btn) btn.disabled = true;
    try {
      if (targetsChanged) {   // check services first so a bad URL doesn't leave a half-saved page
        const r = await post('/settings/notifications', { targets: N.targets }); const d = await r.json();
        if (!r.ok || d.error) return toast(d.error || 'Could not save notifications.', 'warn');
        N.saved.targets = JSON.stringify(N.targets);
      }
      let msg = 'Settings saved.';
      if (Object.keys(body).length) {
        const r = await post('/settings', body); const d = await r.json();
        if (!r.ok || d.error) return toast(d.error || 'Could not save settings.', 'warn');
        if ('scrape_hour' in body && d.next_run_local) msg += ` Next fetch ${d.next_run_local}.`;
        await loadSettings();
        loadSummary(); loadDaily(S.currentRange); loadMonthly(); S.insightsLoaded = false;
      }
      toast(msg, 'good'); settingsDirty();
    } catch (e) { toast(`Save failed: ${e.message}`, 'warn'); }
    finally { if (btn) btn.disabled = false; }
  }
  FIELDS.forEach((id) => $(id)?.addEventListener('input', settingsDirty));

  // ── insights ────────────────────────────────────────────────────────────────
  async function loadInsights() {
    const ok = await loadInsightsData();
    await Promise.all([loadHeatmap(), loadRecords()]);
    if (ok) S.insightsLoaded = true;
  }
  async function loadInsightsData() {
    try {
      const d = await api('/usage/insights');
      if (!d || !d.streak) return false;
      (skin.renderers.streak || renderStreakDefault)(d.streak);
      (skin.renderers.projection || renderProjectionDefault)(d.projection);
      (skin.renderers.dow || renderDOWDefault)(d.dow_breakdown);
      (skin.renderers.anomalies || renderAnomaliesDefault)(d.anomalies);
      renderYOY(d.yoy);
      return true;
    } catch (e) { console.warn('insights', e); return false; }
  }
  function renderStreakDefault(s) {
    const good = s.type === 'under';
    $('streak-panel').innerHTML = `
      <div class="stat-label">Current streak</div>
      <div class="streak-number ${good ? 'good' : 'bad'}">${s.count}<span>days</span></div>
      <div class="streak-label">${good ? 'under' : 'over'} ${fmt(s.threshold, 0)} gal</div>`;
  }
  function renderProjectionDefault(p) {
    const el = $('projection-panel');
    if (!p || !p.days_recorded) { el.innerHTML = '<div class="panel-title">Monthly projection</div><div class="empty-state">Not enough data</div>'; return; }
    const pct = Math.min((p.days_recorded / p.days_in_month) * 100, 100).toFixed(0);
    el.innerHTML = `
      <div class="panel-title">Monthly projection</div>
      <div class="projection-big">${fmt(p.projected_total, 0)}<span>gal projected</span></div>
      <div class="projection-sub">${fmt(p.month_so_far, 0)} gal so far · ${fmt(p.daily_avg, 0)} / day</div>
      <div class="projection-track"><div class="projection-fill" style="width:${pct}%"></div></div>
      <div class="projection-foot"><span>Day ${p.days_recorded} of ${p.days_in_month}</span><span>${pct}%</span></div>`;
  }
  function renderDOWDefault(dow) {
    const el = $('dow-panel');
    if (!dow || !dow.length) { el.innerHTML = '<div class="empty-state">No data</div>'; return; }
    const vals = dow.map((d) => d.avg || 0), max = Math.max(...vals) || 1;
    const nz = vals.filter((v) => v > 0); const avgAll = nz.reduce((a, b) => a + b, 0) / (nz.length || 1);
    el.innerHTML = `<div class="panel-title">Day of week</div>
      <div class="dow-bars">${dow.map((d) => `<div class="dow-col ${d.avg > avgAll * 1.1 ? 'high' : ''}"><div class="dow-val">${d.avg ? Math.round(d.avg) : ''}</div><div class="dow-track"><div class="dow-fill" style="height:${d.avg ? ((d.avg / max) * 100).toFixed(0) : 0}%"></div></div><div class="dow-label">${d.day}</div></div>`).join('')}</div>
      <div class="foot-key">
        <div class="foot-sub">Average gallons on each weekday across all ${fmt(dow.reduce((a, d) => a + (d.count || 0), 0), 0)} days recorded.</div>
        <div class="foot-legend"><span><i class="sw dow-hi"></i>More than 10% above the overall average</span></div>
      </div>`;
  }
  function renderAnomaliesDefault(list) {
    const el = $('anomaly-list');
    if (!list || !list.length) { el.innerHTML = '<div class="empty-state happy">Nothing unusual lately.</div>'; return; }
    el.innerHTML = list.map((a) => `<div class="alert-row" onclick="WaterApp.loadHourlyChart('${a.date}');WaterApp.switchTab('dashboard')"><div class="alert-date">${fmtDateShort(a.date)}</div><div class="alert-gal">${fmt(a.gallons, 0)} gal</div><div class="alert-over">+${a.pct_above_avg}% vs avg</div></div>`).join('');
  }
  function renderYOY(yoy) {
    const wrap = $('yoy-wrap'); if (!wrap) return;
    if (!yoy || yoy.length < 2) { wrap.innerHTML = '<div class="empty-state">Needs data from more than one year</div>'; return; }
    if (!$('yoy-chart')) wrap.innerHTML = '<canvas id="yoy-chart"></canvas>';
    const c = skin.chart;
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    const palette = c.yoy || [c.tick, c.bar, c.alert];
    // A month with missing days (the current one, or where history starts) is plotted at its pace
    // for the whole month, drawn hollow with a dashed line, so it doesn't read as a sudden drop.
    let anyPartial = false;
    const datasets = yoy.map((yr, i) => {
      const info = {}; yr.months.forEach((m) => { info[+m.month] = m; });
      const color = palette[i % palette.length], last = i === yoy.length - 1;
      const pts = months.map((_, k) => {
        const m = info[k + 1]; if (!m) return null;
        const dim = new Date(yr.year, k + 1, 0).getDate();
        if (m.days >= dim) return { v: m.total, partial: false, m, dim };
        if (m.days < 3) return null;   // too few days to say anything
        anyPartial = true;
        return { v: Math.round(m.total / m.days * dim), partial: true, m, dim };
      });
      const dash = last ? [] : [4, 4];
      return { label: String(yr.year), data: pts.map((p) => (p ? p.v : null)), meta: pts,
        borderColor: color, backgroundColor: color, borderWidth: last ? 2.5 : 1.5, borderDash: dash,
        pointRadius: 3, pointBorderWidth: pts.map((p) => (p?.partial ? 1.5 : 1)),
        pointBackgroundColor: pts.map((p) => (p?.partial ? 'transparent' : color)),
        segment: { borderDash: (ctx) => (pts[ctx.p0DataIndex]?.partial || pts[ctx.p1DataIndex]?.partial ? [2, 4] : dash) },
        tension: 0.35, spanGaps: true };
    });
    const note = $('yoy-note');
    if (note) note.innerHTML = anyPartial ? '<div class="foot-key"><div class="foot-sub">Hollow points are months with missing days, shown at the pace they were on for the full month.</div></div>' : '';
    if (S.yoyChart) S.yoyChart.destroy();
    S.yoyChart = new Chart($('yoy-chart').getContext('2d'), {
      type: 'line', data: { labels: months, datasets },
      options: baseOptions({ plugins: { legend: { display: true, labels: { color: c.tick, font: { family: c.fontMono, size: 11 }, boxWidth: 10, usePointStyle: true } }, tooltip: { ...baseOptions().plugins.tooltip, callbacks: { label: (i) => { const p = i.dataset.meta?.[i.dataIndex]; return p?.partial ? ` ${i.dataset.label}: on pace for ${fmt(p.v, 0)} gal (${fmt(p.m.total, 0)} gal in ${p.m.days} of ${p.dim} days)` : ` ${i.dataset.label}: ${fmt(i.raw, 0)} gal`; } } } } }),
    });
  }
  async function loadHeatmap() {
    try { const d = await api('/usage/heatmap?months=2'); (skin.renderers.heatmap || renderHeatmapDefault)(d); } catch (e) { console.warn(e); }
  }
  function renderHeatmapDefault(d) {
    const { data, max, threshold } = d;
    const today = new Date(); const cells = [];
    // 5 full weeks ending today, aligned Mon..Sun
    const end = new Date(today); end.setHours(0, 0, 0, 0);
    const start = new Date(end); start.setDate(end.getDate() - 34 - ((end.getDay() + 6) % 7));
    for (let dt = new Date(start); dt <= end; dt.setDate(dt.getDate() + 1)) {
      const iso = dt.toISOString().split('T')[0];
      const gal = data[iso] ?? null;
      const level = gal == null ? 'none' : gal > threshold ? 'over' : gal / Math.max(max, 1) > 0.66 ? 'l3' : gal / Math.max(max, 1) > 0.33 ? 'l2' : 'l1';
      cells.push(`<div class="hm-cell ${level}" title="${fmtDateShort(iso)}: ${gal == null ? 'no data' : fmt(gal, 0) + ' gal'}" onclick="${gal == null ? '' : `WaterApp.loadHourlyChart('${iso}');WaterApp.switchTab('dashboard')`}"><span class="hm-day">${dt.getDate()}</span><span class="hm-val">${gal == null ? '' : fmt(gal, 0)}</span></div>`);
    }
    $('heatmap-container').innerHTML = `<div class="hm-head">${['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((d) => `<span>${d}</span>`).join('')}</div><div class="hm-grid">${cells.join('')}</div>
      <div class="hm-legend"><span>less</span><i class="hm-cell l1"></i><i class="hm-cell l2"></i><i class="hm-cell l3"></i><i class="hm-cell over"></i><span>more · red = over threshold</span></div>`;
  }

  // ── tabs / init ─────────────────────────────────────────────────────────────
  function switchTab(name, btn) {
    S.currentTab = name;
    document.querySelectorAll('.nav-tab').forEach((t) => t.classList.toggle('active', t.dataset.tab === name || t === btn));
    document.querySelectorAll('.tab-panel').forEach((p) => p.classList.toggle('active', p.id === 'tab-' + name));
    if (name === 'insights' && !S.insightsLoaded) loadInsights();
    if (name === 'settings') { loadSettings(); loadNotifications(); } else $('savebar')?.classList.remove('show');
    skin.hooks.onTab?.(name);
  }
  async function loadDashboard() {
    await Promise.all([loadStatus(), loadSummary(), loadDaily(S.currentRange), loadMonthly(), loadLogs(), loadLeakWatch(), loadPatternMap()]);
    skin.hooks.onDashboard?.();
  }
  function init(cfg = {}) {
    Object.assign(skin.chart, cfg.chart || {}); Object.assign(skin.hooks, cfg.hooks || {}); Object.assign(skin.renderers, cfg.renderers || {});
    if (typeof Chart !== 'undefined') { Chart.defaults.font.family = skin.chart.fontBody || 'sans-serif'; }
    const greet = $('greeting');
    if (greet) { const h = new Date().getHours(); greet.textContent = h < 5 ? 'Still up?' : h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : 'Good evening'; }
    loadDashboard();
    setInterval(() => { loadStatus(); if (S.currentTab === 'dashboard') loadDashboard(); else if (S.currentTab === 'insights') loadInsights(); }, 60000);
  }

  window.WaterApp = { init, state: S, api, fmt, fmtDate, fmtDateShort, fmtTime, sparkline, deltaChip, toast, equivalent,
    switchTab, setRange, backToDaily, loadHourlyChart, loadDashboard, loadInsights, loadSummary, loadDaily,
    toggleMonths, triggerScrape, triggerBackfill, triggerHourlyBackfill, clearLogs, deleteLog,
    loadSettings, loadNotifications, saveAllSettings, discardSettings, toggleAddMenu, svcAdd, svcOpen, svcInput, svcToggleEvent, svcRemove, svcTest,
    loadLeakWatch, loadPatternMap, loadRecords };
})();
