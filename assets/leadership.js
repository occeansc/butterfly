(() => {
  const app = document.getElementById('leadership-app');
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const span = text => (String(text).match(/\d{4}-\d{2}-\d{2}/g) || []).map(d => new Date(d + 'T12:00:00Z').toLocaleDateString('en-GB', {day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'})).join(' to ');
  const SHORT = new Set(['INC', 'CO', 'THE', 'OF', 'AND', 'NEW', 'AIR', 'GAS', 'OIL']);
  const nice = n => n === n.toUpperCase() && n.includes(' ') ? n.split(' ').map(w => w.length > 3 || SHORT.has(w) ? w[0] + w.slice(1).toLowerCase() : w).join(' ') : n;
  const state = {period: new URLSearchParams(location.search).get('period') === 'monthly' ? 'monthly' : 'weekly', query: '', sector: 'all', shown: 10};
  const reports = {};
  let $;

  const list = () => {
    const rows = reports[state.period].rows.filter(r =>
      (!state.query || `${r.symbol} ${r.name} ${r.sector} ${r.evidence}`.toLowerCase().includes(state.query)) &&
      (state.sector === 'all' || r.sector === state.sector));
    $('#leadership-list').innerHTML = rows.slice(0, state.shown).map(r => `<details class="row"><summary><span class="rk">${esc(r.rank)}</span><span class="sec"><b>${esc(nice(r.name))}</b><span class="meta"><span class="ticker">${esc(r.symbol)}</span><span class="label">${esc(r.sector)}</span></span></span><span class="rsi"><b>${esc(r.appearances)}</b><i class="dim">appearances</i></span></summary><div class="detail"><div><span class="label">Checks avg / max</span><b>${esc(r.checks)}</b></div><div><span class="label">Best scan rank</span><b>${esc(r.best_rank)}</b></div><div class="wide"><span class="label">Evidence</span><b>${esc(r.evidence)}</b></div><div class="wide"><a href="https://finance.yahoo.com/quote/${encodeURIComponent(r.symbol)}" target="_blank" rel="noopener">Open quote and chart ↗</a></div></div></details>`).join('') || '<p class="empty">No matching names.</p>';
    if (rows.length > state.shown) $('#leadership-list').insertAdjacentHTML('beforeend', `<button class="more" type="button">Show ${Math.min(20, rows.length - state.shown)} more</button>`);
    $('#count').textContent = `${rows.length} ${rows.length === 1 ? 'name' : 'names'}`;
    $('#leadership-list .more')?.addEventListener('click', () => { state.shown += 20; list(); });
  };

  const period = () => {
    const report = reports[state.period], s = report.summary;
    const sectors = [...new Set(report.rows.map(r => r.sector))].sort();
    state.sector = 'all'; state.shown = 10;
    app.querySelectorAll('[data-period]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.period === state.period)));
    $('#figures').innerHTML = [['Names', s.leadership_names], ['Top leader', s.top_leader], ['Scans', s.observed_scans], ['Observations', s.eligible_observations]].map(([k, v]) => `<div><span class="label">${k}</span><b>${esc(v)}</b></div>`).join('');
    $('#range').textContent = span(s.coverage);
    $('#report').href = report.archive_file;
    $('#sector').innerHTML = `<option value="all">All sectors</option>${sectors.map(x => `<option value="${esc(x)}">${esc(x)}</option>`).join('')}`;
    list();
  };

  Promise.all(['weekly', 'monthly'].map(p => fetch(`${p}.json`, {cache: 'no-store'}).then(r => r.ok ? r.json() : Promise.reject(p)))).then(([weekly, monthly]) => {
    Object.assign(reports, {weekly, monthly});
    app.innerHTML = `<div class="segmented"><button type="button" data-period="weekly">Weekly</button><button type="button" data-period="monthly">Monthly</button></div>
      <div class="period-line"><span id="range"></span><a id="report">Full report →</a></div>
      <div class="figures card" id="figures"></div>
      <div class="controls"><div class="filters"><input id="search" class="field" type="search" placeholder="Company or ticker" aria-label="Search company or ticker" autocomplete="off"><select id="sector" class="field" aria-label="Filter by sector"></select></div><p class="matching" id="count" role="status"></p></div>
      <div class="list card" id="leadership-list" style="margin-top:12px"></div>`;
    $ = s => app.querySelector(s);
    app.querySelectorAll('[data-period]').forEach(b => b.addEventListener('click', () => { state.period = b.dataset.period; history.replaceState({}, '', `?period=${state.period}`); period(); }));
    $('#search').addEventListener('input', e => { state.query = e.target.value.trim().toLowerCase(); state.shown = 10; list(); });
    $('#sector').addEventListener('change', e => { state.sector = e.target.value; state.shown = 10; list(); });
    period();
  }).catch(() => { app.innerHTML = '<p class="empty">Leadership data is unavailable. Reconnect and reload.</p>'; });
})();
