(() => {
  const root = document.body.dataset.root || './';
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  const html = document.documentElement;
  const paint = () => $('meta[name=theme-color]').content = html.classList.contains('dark') ? '#0a0d13' : '#0b1f33';
  paint();
  $('.theme')?.addEventListener('click', () => {
    const dark = html.classList.toggle('dark');
    try { localStorage.setItem('butterfly-theme', dark ? 'dark' : 'light'); } catch (e) {}
    paint();
  });

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => navigator.serviceWorker.register(root + 'service-worker.js', {scope: root, updateViaCache: 'none'}).then(r => r.update()).catch(() => {}));
  }
  // An installed iOS app can resume a days-old document: reload after a real absence only.
  let hiddenAt = 0;
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) hiddenAt = Date.now();
    else if (hiddenAt && Date.now() - hiddenAt > 300000 && navigator.onLine) location.reload();
  });

  const controls = $('.controls');
  if (!controls) return;

  const search = $('#search'), condition = $('#condition'), matching = $('#matching');
  const toggles = $$('[data-toggle]'), tabs = $$('[data-view]'), sections = $$('.section');
  let view = 'all';

  const apply = () => {
    const term = search.value.trim().toLowerCase();
    const on = Object.fromEntries(toggles.map(b => [b.dataset.toggle, b.getAttribute('aria-pressed') === 'true']));
    const filtering = Boolean(term || condition.value !== 'all' || on.earnings || on.improving);
    const found = new Set();
    let shownSections = 0;
    sections.forEach(section => {
      const inView = view === 'all' || section.id === view;
      const expanded = filtering || view !== 'all' || section.dataset.expanded === 'true';
      let hits = 0;
      $$('.row', section).forEach(row => {
        const d = row.dataset;
        const ok = (!term || d.search.includes(term)) && (condition.value === 'all' || d.condition.split(' ').includes(condition.value)) &&
          (!on.earnings || d.earnings === '1') && (!on.improving || d.improving === '1');
        if (ok) { hits += 1; if (inView) found.add(d.symbol); }
        row.hidden = !ok || (!expanded && hits > 12);
      });
      const visible = inView && (hits > 0 || (!filtering && view !== 'all'));
      section.hidden = !visible;
      if (visible) shownSections += 1;
      const more = $('.more', section);
      if (more) more.hidden = expanded;
    });
    matching.hidden = !filtering;
    matching.textContent = `${found.size} matching ${found.size === 1 ? 'name' : 'names'}`;
    $('#no-match').hidden = shownSections > 0;
  };

  search.addEventListener('input', apply);
  condition.addEventListener('change', apply);
  toggles.forEach(b => b.addEventListener('click', () => { b.setAttribute('aria-pressed', String(b.getAttribute('aria-pressed') !== 'true')); apply(); }));
  const select = next => {
    view = next;
    tabs.forEach(b => b.setAttribute('aria-pressed', String(b.dataset.view === view)));
    apply();
    const top = controls.nextElementSibling.getBoundingClientRect().top + scrollY - controls.offsetHeight - 60;
    if (scrollY > top) scrollTo(0, Math.max(0, top));
  };
  tabs.forEach(b => b.addEventListener('click', () => select(b.dataset.view)));
  $$('[data-jump]').forEach(a => a.addEventListener('click', e => { e.preventDefault(); select(a.dataset.jump); document.getElementById(a.dataset.jump).scrollIntoView(); }));
  $$('.more').forEach(b => b.addEventListener('click', () => { b.closest('.section').dataset.expanded = 'true'; apply(); }));
  apply();

  // Signal Leads and Leadership publish after the snapshot, so they are read live.
  const tagRows = (symbols, label) => $$('.row').forEach(row => {
    if (symbols.has(row.dataset.symbol)) $('.meta', row).insertAdjacentHTML('beforeend', `<span class="tag lead">${label}</span>`);
  });
  const get = path => fetch(root + path, {cache: 'no-store'}).then(r => r.ok ? r : Promise.reject(r.status));

  get('leads/').then(r => r.text()).then(source => {
    const cards = $$('.lead-card', new DOMParser().parseFromString(source, 'text/html'));
    if (!cards.length) return;
    const leads = cards.map(c => ({ticker: $('.ticker', c)?.textContent.trim(), checks: $('.checks b', c)?.textContent.trim()}));
    const box = $('#leads-preview');
    $('.strip', box).innerHTML = leads.map(l => `<a class="chip card" href="${root}leads/#${esc(l.ticker)}"><b>${esc(l.ticker)}</b><span>${esc(l.checks)} checks</span></a>`).join('');
    box.hidden = false;
    tagRows(new Set(leads.map(l => l.ticker)), 'Signal lead');
  }).catch(() => {});

  get('leadership/weekly.json').then(r => r.json()).then(weekly => tagRows(new Set(weekly.rows.map(r => r.symbol)), 'Weekly leader')).catch(() => {});

  get('leadership/manifest.json').then(r => r.json()).then(manifest => {
    const reports = manifest.reports.filter(r => r.available);
    if (!reports.length) return;
    const box = $('#leadership-preview');
    $('.duo', box).innerHTML = reports.map(r => `<a class="chip card" href="${root}leadership/?period=${esc(r.period)}"><span>${r.period === 'weekly' ? 'Weekly' : 'Monthly'}</span><b>${esc(r.top_leader)}</b><span>${esc(r.leadership_names)} names</span></a>`).join('');
    box.hidden = false;
  }).catch(() => {});
})();
