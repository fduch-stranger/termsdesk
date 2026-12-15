/* Schema-driven source-record editor. State stays in this page, never browser storage. */
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const read = id => { const node = byId(id); return node ? JSON.parse(node.textContent) : null; };
  const schema = read('schema-data');
  const root = byId('editor-root');
  if (!schema || !root) return;
  const config = read('editor-config') || {};
  const pages = new Map();
  let state = read('initial-envelope');
  let busy = false;
  let needsConflictSave = false;
  let savedSnapshot;
  let savedState;
  let priceStructureDirty = false;
  const rowStatuses = new Map();
  const copy = value => JSON.parse(JSON.stringify(value));
  let leavingAfterSave = false;
  let persisted = Boolean(config.termId);
  const dirtyStatus = byId('editor-dirty-status');
  const pendingCitation = () => Boolean(byId('citation-text')?.value.trim());
  const dirty = () => JSON.stringify(state) !== savedSnapshot || pendingCitation();
  function showDirty() {
    for (const [index, node] of rowStatuses) {
      const prefix = '/typed_value/lines/' + index + '/';
      const content = envelope => ({line: envelope?.typed_value?.lines?.[index], reasons: envelope?.typed_value?.unresolved_fields?.filter(reason => reason.path.startsWith(prefix))});
      const current = content(state);
      const prior = content(savedState);
      node.textContent = persisted && !priceStructureDirty && JSON.stringify(current) === JSON.stringify(prior) ? 'Row saved' : 'Unsaved row';
    }
    if (dirtyStatus) dirtyStatus.textContent = dirty() ? 'Unsaved changes' : (persisted ? 'All changes saved' : 'New draft — not saved');
  }
  const status = byId('editor-status');
  if (status) { status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite'); }
  const escape = value => String(value).replace(/~/g, '~0').replace(/\//g, '~1');
  const resolve = original => {
    if (original.$ref) return resolve(original.$ref.split('/').slice(1).reduce((v, k) => v[k], schema));
    if (original.allOf) return Object.assign({}, ...original.allOf.map(resolve), original, {allOf: undefined});
    return original;
  };
  const alternatives = s => (s.oneOf || s.anyOf || []).map(resolve);
  const nullable = s => alternatives(s).some(v => v.type === 'null');
  const concrete = s => {
    const choices = alternatives(s).filter(v => v.type !== 'null');
    return nullable(s) ? (choices.length === 1 ? choices[0] : {oneOf: choices}) : s;
  };
  const tag = s => Object.entries(s.properties || {}).find(([, v]) => resolve(v).const !== undefined);
  const matches = (s, value) => {
    const t = tag(s);
    return t && value && value[t[0]] === resolve(t[1]).const;
  };
  const label = name => name.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
  function make(original, selectedCategory) {
    const s = resolve(original);
    if (nullable(s)) return null;
    if (s.const !== undefined) return s.const;
    const choices = alternatives(s);
    if (choices.length) {
      const picked = choices.find(v => v.properties && v.properties.category && resolve(v.properties.category).const === selectedCategory) || choices[0];
      return make(picked, selectedCategory);
    }
    if (s.type === 'object') return Object.fromEntries(Object.entries(s.properties || {}).map(([k, v]) => [k, make(v, selectedCategory)]));
    if (s.type === 'array') return [];
    if (s.type === 'boolean') return null;
    // Blank controls require an explicit source value; never seed money, rates or dates.
    return '';
  }
  function get(path) { return path.reduce((v, key) => v == null ? undefined : v[key], state); }
  function put(path, value) {
    if (busy) return;
    if (!path.length) state = value;
    else get(path.slice(0, -1))[path[path.length - 1]] = value;
    showDirty();
  }
  const pointer = path => '/' + path.map(escape).join('/');
  function collectNodes(value, path = [], result = new Map()) {
    result.set(pointer(path), value);
    if (value && typeof value === 'object') Object.entries(value).forEach(([k, v]) => {
      if (k !== 'unresolved_fields') collectNodes(v, [...path, k], result);
    });
    return result;
  }
  function syncReasons() {
    const tv = state.typed_value;
    if (!tv) return;
    const nodes = collectNodes(state);
    const existing = Array.isArray(tv.unresolved_fields) ? tv.unresolved_fields : [];
    tv.unresolved_fields = existing.filter(r => r && nodes.has(r.path));
    for (const [path, value] of nodes) {
      if (value === null && !tv.unresolved_fields.some(r => r.path === path)) {
        tv.unresolved_fields.push({path, reason: 'ambiguous', source_note: 'Unresolved: review the source and record the evidenced interpretation.'});
      }
    }
    tv.unresolved_fields.sort((a, b) => a.path.localeCompare(b.path));
  }
  function element(type, text, cls) {
    const node = document.createElement(type);
    if (text !== undefined) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(text, action) {
    const node = element('button', text); node.type = 'button'; node.addEventListener('click', event => { if (!busy) return action(event); }); return node;
  }
  function select(values, current, change, text = String) {
    const node = element('select');
    const empty = element('option', 'Choose from the source'); empty.value = ''; node.append(empty);
    values.forEach(v => { const option = element('option', text(v)); option.value = String(v); node.append(option); });
    node.value = current == null ? '' : String(current);
    node.addEventListener('change', () => change(node.value)); return node;
  }
  function renderAndFocus(id) {
    render();
    const target = document.getElementById(id);
    if (!target) return;
    const control = target.matches('input, select, textarea, button') ? target : target.querySelector('input:not(:disabled), select:not(:disabled), textarea:not(:disabled), button:not(:disabled)');
    if (control) control.focus();
    else { target.tabIndex = -1; target.focus(); }
  }
  function field(original, path, name) {
    let s = resolve(original);
    const box = element('div', undefined, 'schema-field');
    const heading = element('label', label(name));
    const id = 'field-' + path.map(k => encodeURIComponent(k)).join('-');
    box.id = 'group-' + id;
    heading.htmlFor = id; box.append(heading);
    if (nullable(s)) {
      const unknownLabel = element('label', ' Unresolved / not applicable (reason required)');
      const toggle = element('input'); toggle.type = 'checkbox'; toggle.checked = get(path) === null;
      toggle.setAttribute('aria-label', label(name) + ': unresolved or not applicable');
      toggle.addEventListener('change', () => {
        put(path, toggle.checked ? null : make(concrete(s)));
        if (!toggle.checked) {
          // Explicit resolution clears this field's reason, not other populated
          // fields' legitimate ambiguity (for example partial funding splits).
          state.typed_value.unresolved_fields = state.typed_value.unresolved_fields.filter(r => r.path !== pointer(path));
        }
        syncReasons(); renderAndFocus('group-' + id);
      });
      unknownLabel.prepend(toggle); box.append(unknownLabel);
      if (get(path) === null) return box;
      s = concrete(s);
    }
    const choices = alternatives(s);
    if (choices.length) {
      let index = choices.findIndex(choice => matches(choice, get(path)));
      if (index < 0) index = 0;
      const picker = select(choices.map((_, i) => i), index, value => {
        if (value === '') return;
        put(path, make(choices[Number(value)])); syncReasons(); renderAndFocus(id + '-variant');
      }, i => { const t = tag(choices[i]); return t ? label(String(resolve(t[1]).const)) : (choices[i].title || 'Variant ' + (i + 1)); });
      picker.id = id + '-variant';
      heading.htmlFor = picker.id;
      if (pointer(path) !== '/typed_value' || !byId('category')) box.append(picker);
      const selectedFields = field(choices[index], path, 'Source fields');
      selectedFields.removeAttribute('id'); // The variant wrapper owns this path.
      box.append(selectedFields); return box;
    }
    if (s.type === 'object') {
      const group = element('fieldset'); group.append(element('legend', label(name)));
      Object.entries(s.properties || {}).forEach(([k, value]) => {
        if (k === 'unresolved_fields') return;
        if (path.length === 0 && k === 'typed_value') group.append(field(value, [k], 'Commercial term'));
        else group.append(field(value, [...path, k], k));
      });
      if (s.properties.unresolved_fields) { const details = element('details'); details.append(element('summary', 'Why fields are empty'), field(s.properties.unresolved_fields, [...path, 'unresolved_fields'], 'Unresolved fields')); group.append(details); }
      heading.remove(); box.append(group); return box;
    }
    if (s.type === 'array') {
      const list = get(path) || [];
      const pageKey = pointer(path);
      const page = Math.min(pages.get(pageKey) || 0, Math.max(0, Math.ceil(list.length / 25) - 1));
      pages.set(pageKey, page);
      box.append(element('p', `${list.length} records. Empty means confirmed none; use unresolved for unknown.`));
      list.slice(page * 25, page * 25 + 25).forEach((_, offset) => {
        const i = page * 25 + offset; const row = element('fieldset');
        row.append(element('legend', `${label(name)} ${i + 1}`), field(s.items, [...path, i], 'Record'), button('Remove record ' + (i + 1), () => {
          // Indices are evidence addresses: shift existing reason paths with the row.
          const prefix = pointer(path) + '/';
          state.typed_value.unresolved_fields = state.typed_value.unresolved_fields.flatMap(reason => {
            if (!reason.path.startsWith(prefix)) return [reason];
            const tail = reason.path.slice(prefix.length); const slash = tail.indexOf('/');
            const n = Number(slash < 0 ? tail : tail.slice(0, slash));
            if (n === i) return [];
            return [{...reason, path: n > i ? prefix + (n - 1) + (slash < 0 ? '' : tail.slice(slash)) : reason.path}];
          });
          if (pointer(path) === '/typed_value/lines') priceStructureDirty = true;
          list.splice(i, 1);
          if (pointer(path) === '/typed_value/unresolved_fields') put(path, list);
          syncReasons(); renderAndFocus('group-' + id);
        }));
        if (state.typed_value.category === 'prices' && pageKey === '/typed_value/lines') {
          const rowStatus = element('p'); rowStatus.id = 'price-row-status-' + i; rowStatus.setAttribute('role', 'status'); rowStatuses.set(i, rowStatus);
          const rowSave = button('Save price row ' + (i + 1), () => savePriceRow(i));
          rowSave.id = 'save-price-row-' + i; row.append(rowStatus, rowSave);
        }
        box.append(row);
      });
      const add = button('Add ' + label(name) + ' record', () => {
        if (pointer(path) === '/typed_value/lines') priceStructureDirty = true;
        list.push(make(s.items)); put(path, list); pages.set(pageKey, Math.floor((list.length - 1) / 25)); syncReasons(); renderAndFocus('group-field-' + [...path, list.length - 1].map(k => encodeURIComponent(k)).join('-'));
      });
      add.disabled = list.length >= (s.maxItems || 10000); box.append(add);
      if (list.length > 25) {
        const prev = button('Previous 25 records', () => { pages.set(pageKey, page - 1); renderAndFocus('group-' + id); }); prev.disabled = page === 0;
        const next = button('Next 25 records', () => { pages.set(pageKey, page + 1); renderAndFocus('group-' + id); }); next.disabled = (page + 1) * 25 >= list.length;
        box.append(prev, element('span', ` Page ${page + 1} of ${Math.ceil(list.length / 25)} `), next);
      }
      return box;
    }
    let control;
    if (s.const !== undefined) {
      control = element('input'); control.value = String(s.const); control.readOnly = true;
    } else if (name === 'citation_id') {
      const refs = [...new Set((state.citations || []).map(x => x.citation_id).filter(Boolean))];
      if (get(path) && !refs.includes(get(path))) refs.push(get(path));
      control = select(refs, get(path), value => put(path, value));
      box.append(element('small', 'Choose retained evidence added with the source viewer.'));
    } else if (s.enum || s.type === 'boolean') {
      control = select(s.enum || [true, false], get(path), value => put(path, s.type === 'boolean' ? (value === '' ? null : value === 'true') : value));
    } else {
      control = element(s.maxLength > 128 ? 'textarea' : 'input');
      if (s.type === 'integer') { control.type = 'number'; control.step = '1'; control.min = s.minimum; control.max = s.maximum; }
      else if ((s.pattern && s.pattern.includes('\\d{4}')) || name === 'date' || /^(effective_from|effective_to|start|end_exclusive|deadline|claim_deadline)$/.test(name)) control.type = 'date';
      else if (control.tagName === 'INPUT') control.type = 'text';
      if (s.maxLength) control.maxLength = s.maxLength;
      control.value = get(path) == null ? '' : get(path);
      control.addEventListener('input', () => put(path, s.type === 'integer' ? (control.value === '' ? null : Number(control.value)) : control.value));
      const isDecimal = s.pattern && s.pattern.includes('[0-9]{0,17}');
      if (isDecimal) {
        control.inputMode = 'decimal';
        const echo = element('small', ' Decimal values are stored as strings with a dot.'); box.append(echo);
        control.addEventListener('blur', () => {
          const value = control.value.trim().replace(',', '.'); control.value = value; put(path, value);
          echo.textContent = ` Saved decimal text: ${value || '(unresolved)'}`;
        });
      }
    }
    control.id = id; control.setAttribute('aria-label', label(name)); box.append(control); return box;
  }
  function render() {
    rowStatuses.clear();
    root.replaceChildren(field(schema, [], 'Term evidence and applicability'));
    showDirty();
    root.prepend(element('p', 'Check every value against the contract page. Formulas and tier schedules are recorded, not calculated.', 'help'));
    decorate();
  }
  // Workflow-ux WF07: presentation-only decoration after each render. It never reads or writes
  // request payloads; field() and the save path are unchanged (payload equality: browser_checks).
  const FRIENDLY = {'Term evidence and applicability': 'Term', 'Source fields': 'Term details', 'Commercial term': 'Commercial term', 'Effective from': 'Applies from',
    'Effective to': 'Applies until (exclusive: the day after the last valid day)', 'Direction': 'Who pays (direction)', 'Source wording': 'Wording (as in the contract)',
    'Tier id': 'Tier name', 'End exclusive': 'End (exclusive)', 'Citation id': 'Quote'};
  const REASONS = {absent: ['Not in the contract', false], not_applicable: ['Does not apply', false],
    ambiguous: ['Unclear: blocks approval', true], unreadable: ['Unreadable: blocks approval', true]};
  const LIST_NONE = ['/typed_value/conditions', '/typed_value/exclusions'];
  const citationLabels = Object.assign({}, config.citationLabels || {});
  let pendingCitationLabel = null;
  byId('add-citation')?.addEventListener('click', () => {
    const page = byId('citation-page')?.value, text = (byId('citation-text')?.value || '').trim();
    pendingCitationLabel = text ? `p. ${page}: ${text.length > 80 ? text.slice(0, 80) + '…' : text}` : null;
  });
  // One reviewer click: everything still unclear is recorded as not in the source. Conditions and exclusions
  // become "none" (empty list), so a term without conditions is not shown to readers as conditional.
  function recordOpenAsNotStated() {
    if (busy || !state?.typed_value) return;
    const reasons = state.typed_value.unresolved_fields || [];
    for (const path of LIST_NONE) {
      const key = path.split('/').pop();
      if (state.typed_value[key] === null) { state.typed_value[key] = []; state.typed_value.unresolved_fields = state.typed_value.unresolved_fields.filter(r => r.path !== path); }
    }
    for (const reason of state.typed_value.unresolved_fields) {
      if (reason.reason !== 'ambiguous') continue;
      const openEnd = reason.path === '/effective_to' || reason.path.endsWith('/end_exclusive');
      if (!reason.path.startsWith('/typed_value/') && !openEnd) continue;  // start date and scope must be filled in
      reason.reason = openEnd ? 'not_applicable' : 'absent';
      reason.source_note = openEnd ? 'No end date stated in the source (recorded by the reviewer).' : 'Not stated in the source (recorded by the reviewer).';
    }
    render(); announce('Open fields recorded as not stated in the source. Conditions and exclusions recorded as none. Review, then save.');
  }
  const TECHNICAL = ['group-field-schema_version', 'group-field-typed_value-category'];
  let technicalOpen = false;
  let scopeOpen = false;
  const pathLabel = path => path.split('/').filter(part => part && part !== 'typed_value')
    .map(part => /^\d+$/.test(part) ? '#' + (Number(part) + 1) : (FRIENDLY[label(part.replace(/~1/g, '/').replace(/~0/g, '~'))] || label(part.replace(/~1/g, '/').replace(/~0/g, '~'))).replace(/ \(.*\)$/, '')).join(' › ') || 'Term';
  function chips() {
    const list = byId('unresolved-chips');
    if (!list || typeof list.replaceChildren !== 'function') return;
    const reasons = Array.isArray(state?.typed_value?.unresolved_fields) ? state.typed_value.unresolved_fields : [];
    const groups = new Map();
    for (const reason of reasons) {
      const [text, blocking] = REASONS[reason?.reason] || ['Unresolved: ' + String(reason?.reason), true];
      if (!groups.has(text)) groups.set(text, {blocking, fields: []});
      groups.get(text).fields.push(pathLabel(String(reason?.path || '')));
    }
    // One line per reason; blocking reasons first.
    list.replaceChildren(...[...groups].sort((a, b) => Number(b[1].blocking) - Number(a[1].blocking)).map(([text, group]) => {
      const item = element('li', undefined, group.blocking ? 'chip blocking' : 'chip');
      item.append(element('strong', text + ': '), document.createTextNode(group.fields.join(', ')));
      return item;
    }));
    list.parentNode.hidden = !reasons.length;
    const bulk = byId('record-open-not-stated');
    if (bulk) bulk.hidden = !reasons.some(reason => reason?.reason === 'ambiguous' && (String(reason.path).startsWith('/typed_value/') || reason.path === '/effective_to'));
  }

  function decorate() {
    if (typeof root.querySelectorAll !== 'function') return;
    for (const node of root.querySelectorAll('label, legend')) {
      if (['Term evidence and applicability', 'Commercial term'].includes(node.textContent) && !node.childElementCount) { node.hidden = true; continue; }
      const friendly = FRIENDLY[node.textContent];
      if (!friendly || node.childElementCount) continue;
      const control = node.htmlFor && document.getElementById(node.htmlFor);
      if (control && control.getAttribute('aria-label') === node.textContent) control.setAttribute('aria-label', friendly);
      node.textContent = friendly;
    }
    for (const node of root.querySelectorAll('.schema-field > label')) {
      const box = node.querySelector('input[type=checkbox]');
      if (!box) continue;
      const textNode = Array.from(node.childNodes).find(n => n.nodeType === 3);
      const groupId = node.closest('[id^="group-field-"]')?.id || '';
      const path = '/' + groupId.slice('group-field-'.length).split('-').map(decodeURIComponent).join('/');
      const reason = (state?.typed_value?.unresolved_fields || []).find(r => r.path === path)?.reason;
      const settled = {absent: 'Not in the contract', not_applicable: 'Does not apply', unreadable: 'Unreadable: check the contract'}[reason];  // an untouched open field (ambiguous) keeps "Not filled in yet"
      if (textNode) textNode.textContent = !box.checked ? ' Not in the contract or unclear' : settled ? ` ${settled} (untick to enter a value)` : ' Not filled in yet (untick to enter a value)';
    }
    for (const node of root.querySelectorAll('.schema-field > p')) {
      const match = /^(\d+) records\. Empty means confirmed none; use unresolved for unknown\.$/.exec(node.textContent);
      if (match) { node.textContent = match[1] === '0' ? 'None recorded.' : ''; node.hidden = match[1] !== '0'; node.className = 'help'; }
    }
    for (const [id, text] of [['group-field-scope', 'Applies to (items, stores and channels)'], ['group-field-typed_value-scope', 'Clause scope (if the clause narrows it)']]) {
      const legend = document.getElementById(id)?.querySelector('legend');
      if (legend) legend.textContent = text;
    }
    for (const select of root.querySelectorAll('select[id$="citation_id"]')) {
      for (const option of select.options) {
        if (!option.value) continue;
        if (!citationLabels[option.value] && pendingCitationLabel) { citationLabels[option.value] = pendingCitationLabel; pendingCitationLabel = null; }
        if (citationLabels[option.value]) option.textContent = citationLabels[option.value];
      }
    }
    const summary = element('div'); summary.id = 'unresolved-summary';
    summary.append(element('p', 'Still open: fill these in, or say why they are missing. Red items block approval.', 'help'));
    const list = element('ul', undefined, 'chip-list'); list.id = 'unresolved-chips'; summary.append(list);
    const bulk = button('Mark everything still open as “not in the contract”', recordOpenAsNotStated); bulk.className = 'secondary'; bulk.id = 'record-open-not-stated';
    summary.append(bulk);
    root.children[0]?.after(summary);
    const technical = element('details', undefined, 'technical-details'); technical.id = 'technical-details';
    technical.append(element('summary', 'Technical details'));
    for (const id of TECHNICAL) { const box = document.getElementById(id); if (box) technical.append(box); }
    technical.open = technicalOpen;
    technical.addEventListener('toggle', () => { technicalOpen = technical.open; });
    root.append(technical);
    declutter();
    rebateTable();
    chips();
  }
  // Presentation only (2026-10-01 walkthrough): hide what repeats another control. The payload is unchanged;
  // browser_checks/test_workflow_ux_browser.py compares every write with the pinned baseline editor.
  const CODE_LABELS = {receivable_from_supplier: 'Supplier pays buyer', payable_to_supplier: 'Buyer pays supplier'};
  function declutter() {
    // A variant picker already names the kind, so the read-only "Kind" field under it only repeats it.
    for (const input of root.querySelectorAll('.schema-field > input[readonly]')) if (!input.closest('#technical-details')) input.parentNode.hidden = true;
    for (const group of root.querySelectorAll('fieldset')) {
      const fields = Array.from(group.children).filter(n => n.classList?.contains('schema-field'));
      if (fields.length && fields.every(n => n.hidden)) group.hidden = true;
    }
    for (const picker of root.querySelectorAll('select[id$="-variant"]')) {
      const legend = picker.parentNode.querySelector(':scope > .schema-field > fieldset > legend');
      if (legend && legend.textContent === 'Term details') legend.hidden = true;
    }
    for (const node of root.querySelectorAll('.schema-field button')) {
      if (/^Add .+ record$/.test(node.textContent)) node.classList.add('secondary', 'small');
      else if (/^Remove record \d+$/.test(node.textContent)) node.classList.add('link', 'remove-record');  // quiet, like Remove tier
    }
    plainWords();
    for (const option of root.querySelectorAll('select option')) {
      const code = option.textContent;
      if (/^[a-z]+(_[a-z]+)*$/.test(code)) option.textContent = CODE_LABELS[code] || code[0].toUpperCase() + code.slice(1).replace(/_/g, ' ');
    }
    // "Applies to" folds to one line while it covers everything.
    const scope = document.getElementById('group-field-scope');
    if (scope && !scope.parentNode?.classList?.contains('scope-fold')) {
      const everything = ['items', 'stores', 'channels'].every(key => state?.scope?.[key]?.kind === 'all');
      const fold = element('details', undefined, 'scope-fold');
      fold.append(element('summary', everything ? 'Applies to: all items, stores and channels' : 'Applies to: limited items, stores or channels'));
      fold.open = !everything || scopeOpen;
      fold.addEventListener('toggle', () => { scopeOpen = fold.open; });
      scope.replaceWith(fold); fold.append(scope);
    }
  }
  // Plain words for the generic list editor (presentation only; payloads are unchanged, see browser_checks).
  const SINGULAR = {Citations: 'Quote', Conditions: 'Condition', Exclusions: 'Exclusion', Instalments: 'Instalment', Lines: 'Price line', Fees: 'Fee',
    Caps: 'Cap', Attributes: 'Attribute', Prices: 'Price', 'Proof requirements': 'Proof requirement', 'Unresolved fields': 'Empty field'};
  const withArticle = word => (/^[aeiou]/i.test(word) ? 'an ' : 'a ') + word.toLowerCase();
  function plainWords() {
    // Section headings that only repeat the page: the term type is the page title.
    for (const node of root.querySelectorAll('label, legend')) {
      if (['Commercial term', 'Term details'].includes(node.textContent) && !node.querySelector('input, select, textarea')) node.hidden = true;
    }
    for (const node of root.querySelectorAll('legend')) {
      const match = /^(.+) (\d+)$/.exec(node.textContent);
      if (match && SINGULAR[match[1]]) node.textContent = SINGULAR[match[1]] + ' ' + match[2];
      if (node.textContent === 'Record' && node.parentNode?.parentNode?.closest?.('fieldset')) node.hidden = true;
    }
    for (const node of root.querySelectorAll('.schema-field button')) {
      const add = /^Add (.+) record$/.exec(node.textContent);
      if (add) { node.textContent = 'Add ' + withArticle(SINGULAR[add[1]] || add[1]); continue; }
      if (/^Remove record \d+$/.test(node.textContent)) {
        const legend = node.closest('fieldset')?.querySelector(':scope > legend')?.textContent || '';
        if (/^.+ \d+$/.test(legend)) node.textContent = 'Remove ' + legend.charAt(0).toLowerCase() + legend.slice(1);
      }
    }
    const quotes = document.querySelector('#group-field-citations > label');
    if (quotes && quotes.textContent === 'Citations') quotes.textContent = 'Quotes from the contract';
    for (const node of root.querySelectorAll('small')) {
      if (node.textContent === 'Choose retained evidence added with the source viewer.') node.textContent = 'Pick one of the quotes added with “Add a quote from the contract”.';
    }
  }
  // Amounts as typed in Denmark or copied from a PDF: '2.000.000', '2 000 000', '2,000,000', '1.234,50', '3,5'.
  function plainAmount(text) {
    let value = String(text).trim().replace(/[\s\u00A0]/g, '');
    if (value.includes('.') && value.includes(',')) value = value.lastIndexOf(',') > value.lastIndexOf('.') ? value.replace(/\./g, '').replace(',', '.') : value.replace(/,/g, '');
    else if (/^\d{1,3}(\.\d{3})+$/.test(value)) value = value.replace(/\./g, '');
    else if (/^\d{1,3}(,\d{3})+$/.test(value)) value = value.replace(/,/g, '');
    else value = value.replace(',', '.');
    return value;
  }
  // rebate tiers as a plain table. Writes the same envelope shape as the generic renderer
  // ({tier_id, threshold: {kind: 'money', value, currency} | null, rate, evidence: [{citation_id}]}).
  function rebateTable() {
    const tv = state?.typed_value;
    const group = document.getElementById('group-field-typed_value-tiers');
    if (!tv || tv.category !== 'rebates' || !(Array.isArray(tv.tiers) || tv.tiers === null) || !group) return;
    const tiers = Array.isArray(tv.tiers) ? tv.tiers : [];
    const prefix = '/typed_value/tiers/';
    const dropReason = path => { tv.unresolved_fields = (tv.unresolved_fields || []).filter(r => r.path !== path); };
    const touched = () => { syncReasons(); showDirty(); chips(); };
    const box = element('div', undefined, 'rebate-table'); box.id = 'rebate-table';
    box.append(element('p', 'Rebate tiers: one row per threshold, as written in the source.', 'help'));
    const list = element('div', undefined, 'tier-list');
    const citations = [...new Set((state.citations || []).map(c => c.citation_id).filter(Boolean))];
    tiers.forEach((tier, i) => {
      const row = element('div', undefined, 'tier-row');
      row.append(element('strong', `Tier ${i + 1}`, 'tier-title'));
      const money = tier.threshold && tier.threshold.kind === 'money' ? tier.threshold : null;
      const field = (control, text, id, cls) => {
        control.id = id; const wrap = element('div', undefined, 'tier-field ' + (cls || ''));
        const lab = element('label', text); lab.htmlFor = id; wrap.append(lab, control); row.append(wrap); return control;
      };
      if (tier.threshold && !money) {
        row.append(element('p', 'Non-money threshold: edit it under “Advanced: all tier fields”.', 'help'));
      } else {
        const amount = field(element('input'), 'From amount', `rebate-tier-${i}-amount`, 'tier-amount'); amount.inputMode = 'decimal'; amount.value = money ? money.value : '';
        amount.addEventListener('change', () => {
          const value = plainAmount(amount.value);
          amount.value = value;
          tier.threshold = {kind: 'money', value, currency: (tier.threshold && tier.threshold.currency) || ''};
          dropReason(prefix + i + '/threshold'); touched();
        });
        const currency = field(element('input'), 'Currency', `rebate-tier-${i}-currency`, 'tier-currency'); currency.maxLength = 3; currency.value = money ? money.currency : '';
        currency.addEventListener('change', () => {
          currency.value = currency.value.trim().toUpperCase();
          tier.threshold = {kind: 'money', value: (tier.threshold && tier.threshold.value) || '', currency: currency.value};
          dropReason(prefix + i + '/threshold'); touched();
        });
      }
      const rate = field(element('input'), 'Rate %', `rebate-tier-${i}-rate`, 'tier-rate'); rate.inputMode = 'decimal'; rate.value = tier.rate == null ? '' : tier.rate;
      rate.addEventListener('change', () => { rate.value = rate.value.trim().replace(',', '.'); tier.rate = rate.value; dropReason(prefix + i + '/rate'); touched(); });
      field(select(citations, tier.evidence && tier.evidence[0] ? tier.evidence[0].citation_id : '', value => {
        tier.evidence = value ? [{citation_id: value}] : []; touched();
      }, id => citationLabels[id] || 'Citation ' + (citations.indexOf(id) + 1)), 'Source quote', `rebate-tier-${i}-evidence`, 'tier-evidence');
      const remove = button('Remove tier ' + (i + 1), () => {
        tv.tiers.splice(i, 1);
        tv.unresolved_fields = (tv.unresolved_fields || []).flatMap(reason => {
          if (!reason.path.startsWith(prefix)) return [reason];
          const tail = reason.path.slice(prefix.length); const slash = tail.indexOf('/');
          const n = Number(slash < 0 ? tail : tail.slice(0, slash));
          if (n === i) return [];
          return [{...reason, path: n > i ? prefix + (n - 1) + (slash < 0 ? '' : tail.slice(slash)) : reason.path}];
        });
        syncReasons(); render();
      });
      remove.className = 'link tier-remove';
      row.append(remove);
      list.append(row);
    });
    box.append(list);
    const add = button('Add tier', () => {
      if (!Array.isArray(tv.tiers)) { tv.tiers = []; dropReason('/typed_value/tiers'); }
      tv.tiers.push({tier_id: 'T' + (tv.tiers.length + 1), threshold: {kind: 'money', value: '', currency: ''}, rate: '', evidence: []});
      syncReasons(); render();
      document.getElementById(`rebate-tier-${tv.tiers.length - 1}-amount`)?.focus();
    });
    add.className = 'secondary'; add.id = 'rebate-add-tier';
    box.append(add);
    if (!citations.length) box.append(element('p', 'Add a source citation first (Add a quote from the contract), then choose it for each tier.', 'help'));
    const advanced = element('details', undefined, 'rebate-advanced');
    advanced.append(element('summary', 'Advanced: all tier fields'));
    group.replaceWith(box);
    advanced.append(group);
    box.after(advanced);
  }
  const form = byId('term-form') || root;
  if (typeof form.addEventListener === 'function') { form.addEventListener('change', chips); form.addEventListener('input', chips); }
  // The live region sits at the top of the page; mirror the message beside the buttons the reviewer just pressed.
  const actionStatus = byId('editor-action-status');
  function announce(message) { if (status) status.textContent = message; if (actionStatus) actionStatus.textContent = message; }
  // POC: plain-language errors; known server rules get a hint, everything else shows its message.
  const HINTS = [
    [/open-ended period requires not_applicable/, 'A period without an end date must be marked “Does not apply”, not “Not in the contract”. Change that field’s reason under “Why fields are empty”.'],
    [/publication requires effective start and scope/, 'Fill in “Applies from” and “Applies to (items, stores and channels)” before approving.'],
    [/ambiguous|unreadable/, 'Some fields are still marked unclear. Fill them in, or say why they are missing, before approving.'],
  ];
  function explain(body, status, detail) {
    const message = body && typeof body.message === 'string' ? body.message : null;
    if (!message) return `Could not complete the request (${status}). ${detail}`;
    const hint = HINTS.find(([pattern]) => pattern.test(message));
    const fields = body.field_errors && typeof body.field_errors === 'object' ? Object.entries(body.field_errors).map(([k, v]) => `${k}: ${v}`).join('; ') : '';
    return (hint ? hint[1] + ' ' : '') + `(${message}${fields ? '; ' + fields : ''})`;
  }
  async function request(url, method, data) {
    const csrf = document.cookie.split('; ').find(x => x.startsWith('csrftoken='));
    const headers = {'Content-Type': 'application/json'};
    if (csrf) headers['X-CSRFToken'] = decodeURIComponent(csrf.split('=').slice(1).join('='));
    const response = await fetch(url, {method, credentials: 'same-origin', headers, body: JSON.stringify(data)});
    const text = await response.text();
    let body; try { body = JSON.parse(text); } catch (_) { body = {detail: text}; }
    if (!response.ok) {
      const detail = JSON.stringify(body, null, 2);
      const error = new Error(response.status === 409 ? 'Conflict: the record changed. Your inputs are preserved. Review the current record in a separate tab before retrying. ' + detail : explain(body, response.status, detail));
      error.status = response.status;
      throw error;
    }
    return body;
  }
  async function compareConflict(input = state, rowOnly = false) {
    needsConflictSave = true;
    const panel = byId('editor-conflict');
    if (!panel) return;
    panel.hidden = false;
    panel.replaceChildren(element('h2', 'Compare before resubmitting'));
    const comparedInput = JSON.stringify(input, null, 2);
    const latest = await request(config.termId ? `/api/v1/terms/${config.termId}/editor-state` : `/api/v1/agreements/${config.agreementId}`, 'GET');
    const columns = element('div', undefined, 'split');
    const local = element('section'); local.append(element('h3', rowOnly ? 'Rejected row-save payload' : 'Your full draft to resubmit'), element('pre', comparedInput));
    const saved = element('section'); saved.append(element('h3', 'Latest saved revision ' + latest.revision + (latest.status ? ' (' + latest.status + ')' : '')), element('pre', JSON.stringify(latest.envelope || latest, null, 2)));
    columns.append(local, saved); panel.append(columns);
    if (rowOnly) {
      panel.append(element('p', 'The row was not saved. Other unsaved edits remain local. Full-draft recovery includes all local edits and requires a separate comparison and explicit resubmission.'));
      const full = button('Compare the full draft instead', () => action(() => compareConflict()));
      full.id = 'compare-full-draft'; panel.append(full); return;
    }
    panel.append(element('p', 'This saves your complete input as a new draft against the displayed revision. It does not merge values or publish the draft.'));
    const resubmit = button('Resubmit my input as a new draft', () => {
      if (JSON.stringify(state, null, 2) !== comparedInput) {
        announce('Your input changed after comparison. Save again to refresh the comparison.'); return;
      }
      return save(null, {latest, comparedInput});
    });
    resubmit.id = 'conflict-resubmit'; panel.append(resubmit);
  }
  async function requestWithComparison(url, method, data, input = state, rowOnly = false) {
    try { return await request(url, method, data); }
    catch (error) {
      if (error.status === 409) {
        try { await compareConflict(input, rowOnly); } catch (_) { throw new Error('Conflict: comparison could not be loaded. Your input is preserved; save again to retry.'); }
        throw new Error('Conflict: compare your input with the saved revision, then explicitly resubmit.');
      }
      throw error;
    }
  }
  async function action(work) {
    if (busy) return;
    // Commit focused decimal normalization before put() is locked.
    document.activeElement?.blur();
    const controls = Array.from(document.querySelectorAll('main form input, main form select, main form textarea, main form button, #add-citation, #citation-page, #citation-text, #source-document, #editor-conflict button'));
    busy = true;
    const previous = controls.map(node => node.disabled);
    controls.forEach(node => { node.disabled = true; });
    try { await work(); } catch (error) { leavingAfterSave = false; announce(error.message); }
    finally {
      if (!leavingAfterSave) {
        busy = false; controls.forEach((node, i) => { node.disabled = previous[i]; });
      }
      showDirty();
    }
  }
  function navigateToSaved(url) {
    leavingAfterSave = true;
    const recovery = byId('editor-navigation');
    if (recovery) { recovery.href = url; recovery.hidden = false; }
    // Keep controls locked if navigation is slow or stopped. The link can retry it.
    window.location.assign(url);
  }
  async function savePriceRow(index) {
    return action(async () => {
      if (needsConflictSave) throw new Error('Resolve the existing conflict through full-draft comparison or reload the saved draft before saving rows.');
      if (!config.termId || priceStructureDirty || savedState?.typed_value?.category !== 'prices') throw new Error('Save the full draft after creating, adding or removing price rows before saving individual rows.');
      if (pendingCitation()) throw new Error('Add or clear pending citation wording before saving a row.');
      syncReasons();
      const payload = copy(savedState);
      payload.typed_value.lines[index] = copy(state.typed_value.lines[index]);
      const prefix = '/typed_value/lines/' + index + '/';
      payload.typed_value.unresolved_fields = payload.typed_value.unresolved_fields.filter(reason => !reason.path.startsWith(prefix))
        .concat(state.typed_value.unresolved_fields.filter(reason => reason.path.startsWith(prefix)).map(copy)).sort((a, b) => a.path.localeCompare(b.path));
      const citations = new Set((state.typed_value.lines[index].evidence || []).map(ref => ref.citation_id));
      for (const ref of state.citations) {
        if (citations.has(ref.citation_id) && !payload.citations.some(existing => existing.citation_id === ref.citation_id)) payload.citations.push(copy(ref));
      }
      const result = await requestWithComparison(`/api/v1/terms/${config.termId}`, 'PATCH', {envelope: payload, expected_revision: config.termRevision}, payload, true);
      config.termId = result.id; config.termRevision = result.revision;
      savedState = payload; savedSnapshot = JSON.stringify(payload); persisted = true;
      window.history?.replaceState(null, '', `/agreements/${config.agreementId}/terms/${result.id}/`);
      const reject = document.querySelector?.('form[data-endpoint$="/reject"]');
      if (reject) { reject.dataset.endpoint = `/api/v1/terms/${result.id}/reject`; reject.querySelector('[name="expected_revision"]').value = result.revision; }
      announce('Price row ' + (index + 1) + ' saved. Other unsaved edits remain in this page.');
    });
  }
  async function save(event, comparison = null) {
    if (event) event.preventDefault();
    return action(async () => {
      if (pendingCitation()) throw new Error('Add or clear the pending citation wording before saving the term.');
      syncReasons();
      if (needsConflictSave && (!comparison || JSON.stringify(state, null, 2) !== comparison.comparedInput)) {
        await compareConflict();
        throw new Error('Compare the refreshed values and explicitly resubmit your input.');
      }
      const targetId = comparison && config.termId ? comparison.latest.id : config.termId;
      const expected = comparison ? comparison.latest.revision : (config.termId ? config.termRevision : config.agreementRevision);
      const url = targetId ? `/api/v1/terms/${targetId}` : `/api/v1/agreements/${config.agreementId}/terms`;
      const result = await requestWithComparison(url, targetId ? 'PATCH' : 'POST', {envelope: state, expected_revision: expected});
      const id = result.id || result.term_id || result.stable_term_id || (result.term && result.term.id) || config.termId;
      savedState = copy(state);
      savedSnapshot = JSON.stringify(state);
      persisted = true;
      announce('Draft saved.');
      if (id) navigateToSaved(`/agreements/${config.agreementId}/terms/${id}/`);
    });
  }
  byId('term-form')?.addEventListener('submit', save);
  byId('save-draft')?.addEventListener('click', save);
  byId('validate-term')?.addEventListener('click', event => {
    event.preventDefault();
    action(async () => {
      if (pendingCitation()) throw new Error('Add or clear the pending citation wording before approving the term.');
      if (needsConflictSave) throw new Error('Save your compared draft before approving it.');
      if (!config.termId) throw new Error('Save the draft before approving it.');
      if (JSON.stringify(state) !== savedSnapshot) throw new Error('You have unsaved changes. Click “Save draft” first, then approve. Your inputs are kept.');
      const result = await requestWithComparison(`/api/v1/terms/${config.termId}/validate`, 'POST', {expected_revision: config.termRevision, expected_published_revision_id: config.currentHead ?? null, confirm_absence: Boolean(byId('confirm-absence')?.checked)});
      announce('Term approved.');
      if (result) navigateToSaved(window.location.href);
    });
  });
  const source = byId('source-document');
  function showSource() {
    if (source?.value && byId('source-frame')) { const url = source.selectedOptions[0].dataset.url || `/api/v1/documents/${source.value}/content`; byId('source-frame').src = url; const link = byId('source-separate'); if (link) { link.href = url; link.hidden = false; } }
  }
  source?.addEventListener('change', showSource);
  // WF07: preselect only when every cited id resolved to one attached, visible document.
  const cited = Array.isArray(config.citedDocuments) ? config.citedDocuments : [];
  if (source && config.citationsResolved === true && cited.length === 1 && Array.from(source.options || []).some(option => option.value === cited[0])) source.value = cited[0];
  else if (source && !source.value && typeof config.singleDocument === 'string' && Array.from(source.options || []).some(option => option.value === config.singleDocument)) source.value = config.singleDocument;
  showSource();
  document.documentElement?.classList?.add('has-editor');
  // Keep focused fields clear of the sticky action bar, whatever its height after wrapping.
  const actionBar = document.querySelector?.('.editor-actions');
  if (actionBar && typeof ResizeObserver === 'function') {
    new ResizeObserver(() => document.documentElement.style.setProperty('--editor-bar', actionBar.offsetHeight + 'px')).observe(actionBar);
  }
  // A field that is on screen but under the sticky bar does not scroll by itself: move it clear.
  byId('term-form')?.addEventListener('focusin', event => {
    if (!actionBar || event.target === actionBar || actionBar.contains(event.target) || getComputedStyle(actionBar).position !== 'sticky') return;
    const field = event.target.getBoundingClientRect(), bar = actionBar.getBoundingClientRect();
    if (field.bottom > bar.top && field.top < bar.bottom) window.scrollBy(0, field.bottom - bar.top + 16);
  });
  byId('add-citation')?.addEventListener('click', event => {
    event.preventDefault();
    action(async () => {
      const page = Number(byId('citation-page')?.value);
      const text = byId('citation-text')?.value || '';
      if (!source?.value || !Number.isInteger(page) || page < 1 || !text.trim()) throw new Error('Select a document, a positive page number and exact supporting source text.');
      const result = await request('/api/v1/citations', 'POST', {document_id: source.value, locator: source.selectedOptions[0].dataset.mediaType === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' ? {kind: 'docx_paragraph', paragraph: page} : {kind: 'pdf_page', page}, exact_supporting_text: text});
      const id = result.id || result.citation_id || result.citation?.id;
      if (!id) throw new Error('Citation response did not contain an identifier.');
      state.citations = (state.citations || []).filter(c => c.citation_id);
      if (!state.citations.some(c => c.citation_id === id)) state.citations.push({citation_id: id});
      byId('citation-text').value = '';
      render(); announce('Evidence citation added. Select it in the relevant row evidence fields, then save the draft.');
    });
  });
  const category = byId('category');
  if (!state) state = make(schema, category?.value || 'payment');
  if (category) {
    category.value = state.typed_value.category;
    category.addEventListener('change', () => {
      const typeSchema = resolve(schema).properties.typed_value;
      priceStructureDirty = true;
      state.typed_value = make(typeSchema, category.value); syncReasons(); render();
    });
  }
  byId('citation-text')?.addEventListener('input', showDirty);
  window.addEventListener('beforeunload', event => {
    if (dirty() || (busy && !leavingAfterSave)) { event.preventDefault(); event.returnValue = ''; }
  });
  syncReasons(); savedState = copy(state); savedSnapshot = JSON.stringify(state); render();
})();
