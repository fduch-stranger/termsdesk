(() => {
  const form = document.getElementById('completeness-form');
  if (!form) return;
  const config = JSON.parse(document.getElementById('completeness-config').textContent);
  const status = document.getElementById('completeness-status');
  const reload = document.getElementById('completeness-reload');
  let stale = false, pending = false, dirty = false, leaving = false;
  window.addEventListener('beforeunload', event => {
    if (!leaving && (dirty || pending)) { event.preventDefault(); event.returnValue = ''; }
  });
  form.addEventListener('input', () => { dirty = true; });
  form.querySelectorAll('[name=outcome]').forEach(select => select.addEventListener('change', () => {
    const controls = select.closest('fieldset').querySelector('[data-warning-controls]');
    controls.hidden = select.value !== 'unresolved';
    controls.querySelectorAll('select').forEach(input => { input.required = !controls.hidden; });
  }));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (stale || pending || !form.reportValidity()) return;
    const payload = {expected_revision: config.agreement.revision, dispositions: [], unresolved_warnings: []};
    form.querySelectorAll('[data-review-row]').forEach(fieldset => {
      const row = config.rows[Number(fieldset.dataset.reviewRow)];
      const outcome = fieldset.querySelector('[name=outcome]')?.value;
      if (row.candidate) payload.dispositions.push({stable_term_id: row.stable_term_id, latest_revision_id: row.latest_revision_id,
        published_revision_id: row.published_revision_id, outcome, note: fieldset.querySelector('[name=note]').value.trim()});
      if (!row.candidate || outcome === 'unresolved') payload.unresolved_warnings.push({stable_term_id: row.stable_term_id,
        citation_id: fieldset.querySelector('[name=citation_id]').value, category: row.category, reason: fieldset.querySelector('[name=reason]').value});
    });
    const body = JSON.stringify(payload);
    if (new TextEncoder().encode(body).length > 2000000) {
      status.textContent = 'payload_too_large: shorten explanations before confirming. Nothing was saved.'; status.focus(); return;
    }
    const controls = Array.from(form.querySelectorAll('input,select,textarea,button')).map(input => [input, input.disabled]);
    pending = true; controls.forEach(([input]) => { input.disabled = true; });
    status.textContent = 'Confirming reviewed snapshot…';
    try {
      const response = await fetch(`/api/v1/agreements/${config.agreement.id}/confirm-completeness`, {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': form.querySelector('[name=csrfmiddlewaretoken]').value}, body});
      stale = [401, 403, 409].includes(response.status);
      reload.hidden = !stale;
      let result = null;
      try { result = await response.json(); } catch (_) { /* Status still controls conflict/auth recovery. */ }
      if (response.ok && result?.ok !== true) {
        stale = true; reload.hidden = false;
        throw new Error('Confirmation result is unavailable. Review current state before trying again.');
      }
      if (!response.ok) {
        throw new Error(result?.message || 'Confirmation failed. Review your session and current state before retrying.');
      }
      leaving = true;
      status.textContent = 'Snapshot confirmed. Opening agreement…';
      reload.href = `/agreements/${config.agreement.id}/`; reload.textContent = 'Open confirmed agreement'; reload.hidden = false;
      location.assign(reload.href);
    } catch (error) {
      status.textContent = `${error.message}${stale ? ' Your input remains here. Reload and review current state before submitting again.' : ''}`;
      status.focus();
    } finally {
      pending = false;
      if (!leaving) controls.forEach(([input, disabled]) => { input.disabled = disabled || (stale && input.type === 'submit'); });
    }
  });
})();
