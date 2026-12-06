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
        <div class="rec good"><div class="stat-label">Longest streak</div><div class="rec-val">${r.longest_streak.days}<span>days under limit</span></div><div class="rec-sub">${r.longest_streak.start ? fmtDate(r.longest_streak.start) + ' → ' + fmtDate(r.longest_streak.end) : '—'}</div></div>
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
  async function loadSettings() {
    try {
      const s = await api('/settings');
      $('threshold-input').value = s.alert_threshold;
      $('scrape-hour').value = s.scrape_hour; $('scrape-minute').value = s.scrape_minute;
      $('max-retries').value = s.max_retries; $('retry-interval').value = s.retry_interval_minutes;
      if ($('water-rate')) $('water-rate').value = s.water_rate || '';
      if ($('monthly-goal')) $('monthly-goal').value = s.monthly_goal || '';
      const nr = $('settings-next-run'); if (nr) nr.innerHTML = s.next_run_local ? `Next scheduled fetch <b>${esc(s.next_run_local)}</b>` : '';
      const lo = $('logout-btn'); if (lo) lo.hidden = !s.auth_enabled;
      const el = $('settings-info');
      if (el) el.innerHTML = `
        <div class="info-grid">
          <div><div class="stat-label">Account</div><div class="info-val">${esc(s.account_number || '—')}</div></div>
          <div><div class="stat-label">Meter</div><div class="info-val">${esc(s.meter_id || '—')}</div></div>
          <div><div class="stat-label">Oldest record</div><div class="info-val">${s.oldest_dtm ? fmtDate(s.oldest_dtm) : '—'}</div></div>
          <div><div class="stat-label">Daily fetch</div><div class="info-val">${String(s.scrape_hour).padStart(2, '0')}:${String(s.scrape_minute).padStart(2, '0')} ${esc(s.tz_abbr || '')}</div></div>
        </div>`;
    } catch (e) { console.warn(e); }
  }
  async function saveSchedule() {
    const hour = parseInt($('scrape-hour').value), minute = parseInt($('scrape-minute').value);
    if (isNaN(hour) || isNaN(minute) || hour < 0 || hour > 23 || minute < 0 || minute > 59) return toast('Enter a valid hour (0–23) and minute (0–59).', 'warn');
    const d = await (await post('/settings', { scrape_hour: hour, scrape_minute: minute })).json();
    if (d.error) return toast(d.error, 'warn');
    toast(`${d.message} Next run ${d.next_run_local}.`, 'good'); loadSettings();
  }
  async function saveRetrySettings() {
    const retries = parseInt($('max-retries').value), interval = parseInt($('retry-interval').value);
    if (isNaN(retries) || isNaN(interval) || retries < 1 || retries > 50 || interval < 1 || interval > 120) return toast('Retries must be 1–50 and the interval 1–120 minutes.', 'warn');
    const d = await (await post('/settings', { max_retries: retries, retry_interval_minutes: interval })).json();
    if (d.error) return toast(d.error, 'warn');
    toast(d.message, 'good'); loadSettings();
  }
  async function saveThreshold() {
    const val = parseFloat($('threshold-input').value);
    if (!val || val <= 0) return toast('Enter a valid threshold.', 'warn');
    const d = await (await post('/settings', { alert_threshold: val })).json();
    if (d.error) return toast(d.error, 'warn');
    toast(`Threshold is now ${fmt(val, 0)} gal/day.`, 'good'); loadSettings(); loadSummary(); loadDaily(S.currentRange);
  }
  async function saveBudget() {
    const rate = parseFloat($('water-rate').value) || 0, goal = parseFloat($('monthly-goal').value) || 0;
    const d = await (await post('/settings', { water_rate: rate, monthly_goal: goal })).json();
    if (d.error) return toast(d.error, 'warn');
    toast('Budget settings saved.', 'good'); loadSummary(); loadMonthly();
  }
  async function loadNotifications() {
    try {
      const n = await api('/settings/notifications');
      $('ntfy-url').value = n.ntfy_url || ''; $('ntfy-token').value = n.ntfy_token || '';
      $('ntfy-threshold').checked = !!n.ntfy_notify_threshold; $('ntfy-failure').checked = !!n.ntfy_notify_failure;
      $('discord-url').value = n.discord_url || '';
      $('discord-threshold').checked = !!n.discord_notify_threshold; $('discord-failure').checked = !!n.discord_notify_failure;
      if ($('ntfy-leak')) $('ntfy-leak').checked = !!n.ntfy_notify_leak;
      if ($('discord-leak')) $('discord-leak').checked = !!n.discord_notify_leak;
    } catch (e) { console.warn(e); }
  }
  async function saveNotifications() {
    const payload = {
      ntfy_url: $('ntfy-url').value.trim(), ntfy_token: $('ntfy-token').value.trim(),
      ntfy_notify_threshold: $('ntfy-threshold').checked, ntfy_notify_failure: $('ntfy-failure').checked,
      discord_url: $('discord-url').value.trim(),
      discord_notify_threshold: $('discord-threshold').checked, discord_notify_failure: $('discord-failure').checked,
      ntfy_notify_leak: !!$('ntfy-leak')?.checked, discord_notify_leak: !!$('discord-leak')?.checked,
    };
    const d = await (await post('/settings/notifications', payload)).json();
    toast(d.error ? d.error : 'Notification settings saved.', d.error ? 'warn' : 'good');
  }
  async function testNotification(service) {
    toast(`Sending ${service} test…`);
    try {
      const d = await (await post('/settings/notifications/test', { service })).json();
      toast(d.error ? `${service} test failed: ${d.error}` : `${service} test sent.`, d.error ? 'warn' : 'good');
    } catch (e) { toast(`${service} test error: ${e.message}`, 'warn'); }
  }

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
    const datasets = yoy.map((yr, i) => {
      const map = {}; yr.months.forEach((m) => { map[m.month] = m.total; });
      const last = i === yoy.length - 1;
      return { label: String(yr.year), data: months.map((_, k) => map[String(k + 1).padStart(2, '0')] ?? null), borderColor: palette[i % palette.length], backgroundColor: palette[i % palette.length], borderWidth: last ? 2.5 : 1.5, borderDash: last ? [] : [4, 4], pointRadius: 3, tension: 0.35, spanGaps: true };
    });
    if (S.yoyChart) S.yoyChart.destroy();
    S.yoyChart = new Chart($('yoy-chart').getContext('2d'), {
      type: 'line', data: { labels: months, datasets },
      options: baseOptions({ plugins: { legend: { display: true, labels: { color: c.tick, font: { family: c.fontMono, size: 11 }, boxWidth: 10, usePointStyle: true } }, tooltip: { ...baseOptions().plugins.tooltip, callbacks: { label: (i) => ` ${i.dataset.label}: ${fmt(i.raw, 0)} gal` } } } }),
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
    if (name === 'settings') { loadSettings(); loadNotifications(); }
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
    saveSchedule, saveRetrySettings, saveThreshold, saveBudget, saveNotifications, testNotification, loadSettings, loadNotifications,
    loadLeakWatch, loadPatternMap, loadRecords };
})();
