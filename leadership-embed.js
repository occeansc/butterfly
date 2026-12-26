(() => {
  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const mount = () => {
    if (document.getElementById('leadership-preview')) return;
    fetch('leadership/manifest.json', {cache: 'no-store'})
      .then(response => response.ok ? response.json() : Promise.reject())
      .then(manifest => {
        const reports = Array.isArray(manifest.reports) ? manifest.reports.filter(report => report && report.available) : [];
        if (!reports.length) return;
        const section = document.createElement('section');
        section.id = 'leadership-preview';
        section.className = 'leadership-preview';
        const cards = reports.map(report => {
          const label = escapeHtml(String(report.period || 'period').replace(/^./, char => char.toUpperCase()));
          return `<a class="leadership-card" href="leadership/?period=${encodeURIComponent(report.period || 'weekly')}" aria-label="Open ${label} Leadership report"><span class="leadership-period">${label} leadership</span><strong>${escapeHtml(report.top_leader || '—')}</strong><span>${escapeHtml(report.coverage || '')}</span><small><b>${escapeHtml(report.leadership_names || '—')}</b> leadership names · ${escapeHtml(report.observed_scans || '—')} scans</small></a>`;
        }).join('');
        section.innerHTML = `<div class="leadership-heading"><div><p class="eyebrow">Separate research lane</p><h2>Leadership</h2><p>Persistent, period-level technical leadership and sector-rotation context. It is not merged into BTH RSI rankings.</p></div><a href="leadership/">Open leadership <span aria-hidden="true">→</span></a></div><div class="leadership-grid">${cards}</div>`;
        const signalLeads = document.getElementById('signal-leads-preview');
        (signalLeads || document.querySelector('.overview'))?.insertAdjacentElement('afterend', section);
      })
      .catch(() => {});
  };
  const style = document.createElement('style');
  style.textContent = `.leadership-preview{margin:12px 0 22px;padding:18px;border:1px solid #cfdcf0;border-radius:12px;background:linear-gradient(135deg,#f8faff,#eef4fb)}.leadership-heading{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:13px}.leadership-heading h2{margin-bottom:4px}.leadership-heading p:not(.eyebrow){margin:0;max-width:680px;color:var(--muted);font-size:.8rem}.leadership-heading>a{display:inline-flex;align-items:center;gap:7px;min-height:38px;padding:7px 10px;border:1px solid #afc5e1;border-radius:8px;background:#fff;color:#264f79;font-size:.78rem;font-weight:800;text-decoration:none;white-space:nowrap}.leadership-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.leadership-card{display:grid;gap:4px;min-height:118px;padding:12px;border:1px solid #d6e1ef;border-radius:9px;background:#fff;color:var(--ink);text-decoration:none}.leadership-card:hover{border-color:#8eadd0}.leadership-period{color:#42617c;font-size:.66rem;font-weight:800;letter-spacing:.08em;text-transform:uppercase}.leadership-card strong{color:#183d64;font-size:1rem}.leadership-card>span:not(.leadership-period){min-height:32px;color:var(--muted);font-size:.72rem}.leadership-card small{color:var(--muted);font-size:.68rem}.leadership-card small b{color:var(--ink)}@media(max-width:760px){.leadership-preview{margin:10px 0 18px;padding:14px}.leadership-heading{display:block}.leadership-heading>a{margin-top:10px}.leadership-grid{grid-template-columns:1fr}.leadership-card{min-height:106px}}`;
  document.head.appendChild(style);
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', mount) : mount();
})();
