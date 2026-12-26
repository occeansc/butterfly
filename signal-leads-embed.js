(() => { const style = document.createElement('style'); style.textContent = '\n.signal-leads-preview{margin:12px 0 22px;padding:18px;border:1px solid #bfe1d8;border-radius:12px;background:linear-gradient(135deg,#f6fcfa,#eef8f5)}\n.signal-leads-heading{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:13px}.signal-leads-heading h2{margin-bottom:4px}.signal-leads-heading p:not(.eyebrow){margin:0;color:var(--muted);font-size:.8rem}.signal-leads-heading>a{display:inline-flex;align-items:center;gap:7px;min-height:38px;padding:7px 10px;border:1px solid #9bcfc3;border-radius:8px;background:#fff;color:#086357;font-size:.78rem;font-weight:800;text-decoration:none;white-space:nowrap}.signal-leads-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}.signal-lead-preview{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:3px 10px;padding:11px;border:1px solid #d3e8e2;border-radius:9px;background:#fff;color:var(--ink);text-decoration:none}.signal-lead-preview:hover{border-color:#79b8aa}.signal-lead-preview>div:first-child{min-width:0}.signal-lead-preview strong{display:block;color:#086357;font-size:.78rem}.signal-lead-preview>div:first-child>span{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:.78rem;font-weight:700}.signal-lead-preview-metrics{display:flex;flex-direction:column;align-items:flex-end;gap:2px;white-space:nowrap}.signal-lead-preview-metrics b{color:#0b1f33;font-size:.78rem}.signal-lead-preview-metrics span{color:#086357;font-size:.78rem;font-weight:800}.signal-lead-preview small{grid-column:1/-1;overflow:hidden;color:var(--muted);font-size:.68rem;text-overflow:ellipsis;white-space:nowrap}@media(max-width:760px){.signal-leads-preview{margin:10px 0 18px;padding:14px}.signal-leads-heading{display:block}.signal-leads-heading>a{margin-top:10px}.signal-leads-grid{grid-template-columns:1fr}.signal-lead-preview{min-height:66px}}\n.outlier-price{display:block;margin-top:3px;color:#42617c;font-size:.69rem;font-weight:800;letter-spacing:.07em;line-height:1.48}.outlier-price strong{font:inherit}.outlier-identity .outlier-price{text-align:left}'; document.head.append(style); })();

(() => {
  const escapeHtml = value => String(value).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const addOutlierPrices = () => {
    document.querySelectorAll('.outlier-card').forEach(card => {
      if (card.querySelector('.outlier-price')) return;
      const ticker = card.querySelector('.ticker')?.textContent?.trim();
      const sourceRow = [...document.querySelectorAll('.candidate-row')].find(row => row.querySelector('.ticker')?.textContent?.trim() === ticker);
      const price = sourceRow?.querySelector('td:last-child strong')?.textContent?.trim();
      if (!price) return;
      const priceBox = document.createElement('div');
      priceBox.className = 'outlier-price';
      priceBox.innerHTML = `<strong>${escapeHtml(price)}</strong>`;
      card.querySelector('.outlier-identity')?.append(priceBox);
    });
  };
  const mount = () => {
    addOutlierPrices();
    const overview = document.querySelector('.overview');
    if (!overview || document.getElementById('signal-leads-preview')) return;
    fetch('leads/', {cache: 'no-store'})
      .then(response => response.ok ? response.text() : Promise.reject())
      .then(source => {
        const leadDocument = new DOMParser().parseFromString(source, 'text/html');
        const sourceCards = [...leadDocument.querySelectorAll('.lead-card')].slice(0, 12);
        if (!sourceCards.length) return;
        const section = document.createElement('section');
        section.id = 'signal-leads-preview';
        section.className = 'signal-leads-preview';
        const cards = sourceCards.map(card => {
          const name = card.querySelector('h2')?.textContent?.trim() || '—';
          const ticker = card.querySelector('.ticker')?.textContent?.trim() || '—';
          const checkCount = card.querySelector('.checks b')?.textContent?.trim() || '—';
          const price = card.querySelector('.lead-price')?.textContent?.trim() || '';
          const meta = [...card.querySelectorAll('.lead-meta span')].map(node => node.textContent.trim()).filter(Boolean).join(' · ');
          const evidence = [...card.querySelectorAll('.tags span')].slice(0, 3).map(node => node.textContent.trim()).filter(Boolean).join(' · ');
          return `<a class="signal-lead-preview" href="leads/" aria-label="View ${escapeHtml(ticker)} in Signal Leads"><div><strong>${escapeHtml(ticker)}</strong><span>${escapeHtml(name)}</span></div><div class="signal-lead-preview-metrics"><b>${escapeHtml(checkCount)} checks</b>${price ? `<span>${escapeHtml(price)}</span>` : ''}</div><small>${escapeHtml(meta || evidence)}</small></a>`;
        }).join('');
        section.innerHTML = `<div class="signal-leads-heading"><div><p class="eyebrow">Separate research feed</p><h2>Signal Leads</h2><p>New or materially upgraded multi-check evidence. Not comparable to RSI candidates.</p></div><a href="leads/">Open full evidence <span aria-hidden="true">→</span></a></div><div class="signal-leads-grid">${cards}</div>`;
        overview.insertAdjacentElement('afterend', section);
      })
      .catch(() => {});
  };
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', mount) : mount();
})();
