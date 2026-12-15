'use strict';
const config = JSON.parse(document.getElementById('page-data').textContent);
const image = document.getElementById('derived-page'), status = document.getElementById('pdf-status');
const input = document.getElementById('page-number'), text = document.getElementById('page-text');
let page = 1, zoom = 1, pending, url, generation = 0, closed = false;
input.max = String(config.count);
function fit() { image.style.width = `${Math.min(image.naturalWidth, Math.max(1, document.documentElement.clientWidth - 24) * zoom)}px`; }
async function show(value) {
  const n = Number(value); if (!Number.isInteger(n) || n < 1 || n > config.count || closed) return;
  pending?.abort(); pending = new AbortController(); const controller = pending, token = ++generation;
  page = n; input.value = String(n); image.hidden = true; text.textContent = 'OCR text unavailable.';
  status.textContent = `Loading derived original page ${n} of ${config.count}…`;
  const timeout = setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch(config.base + n, {signal:controller.signal, credentials:'same-origin', cache:'no-store'});
    if (!response.ok || response.headers.get('Content-Type')?.split(';')[0] !== 'image/png') throw new Error('unavailable');
    const blob = await response.blob(); if (blob.size > 32 * 1024 * 1024) throw new Error('limit');
    if (token !== generation || closed) return;
    if (url) URL.revokeObjectURL(url); url = URL.createObjectURL(blob); image.src = url;
    await image.decode(); if (token !== generation || closed) return;
    fit(); image.hidden = false; image.alt = `Derived original page ${n} of ${config.count}. Signature appearance and embedded attachments are not verified.`;
    status.textContent = `Derived original page ${n} of ${config.count}`;
    text.textContent = config.text[`page:${n}`] || 'OCR text unavailable. Ask IT to run local page extraction.';
  } catch (error) {
    if (token === generation && !closed) status.textContent = 'Derived preview unavailable. Retained evidence is unchanged. Ask IT to investigate.';
  } finally { clearTimeout(timeout); }
}
document.getElementById('page-form').addEventListener('submit', e => { e.preventDefault(); void show(input.value); });
document.getElementById('previous-page').addEventListener('click', () => void show(Math.max(1,page-1)));
document.getElementById('next-page').addEventListener('click', () => void show(Math.min(config.count,page+1)));
document.getElementById('zoom-in').addEventListener('click', () => { zoom = Math.min(4,zoom*1.25); fit(); });
document.getElementById('zoom-out').addEventListener('click', () => { zoom = Math.max(.25,zoom/1.25); fit(); });
document.getElementById('fit-page').addEventListener('click', () => { zoom=1;fit(); });
window.addEventListener('resize',fit);
window.addEventListener('pagehide',() => {closed=true;generation++;pending?.abort();if(url)URL.revokeObjectURL(url);});
const requestedPage = Number(new URLSearchParams(window.location.search).get('page'));
void show(Number.isInteger(requestedPage) && requestedPage >= 1 && requestedPage <= config.count ? requestedPage : 1);
