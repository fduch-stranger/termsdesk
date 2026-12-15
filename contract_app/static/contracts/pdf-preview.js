import * as pdfjs from './vendor/pdfjs/build/pdf.mjs';
pdfjs.GlobalWorkerOptions.workerSrc = new URL('./vendor/pdfjs/build/pdf.worker.mjs', import.meta.url).href;
const canvas = document.getElementById('pdf-page');
const status = document.getElementById('pdf-status');
const input = document.getElementById('page-number');
const text = document.getElementById('page-text');
const controls = [...document.querySelectorAll('button, #page-number')];
const MAX_DIMENSION = 4096, MAX_PIXELS = 8_000_000;
let pdf, loadingTask, renderTask, pageNumber = 1, zoom = 1;
let generation = 0, closed = false, queue = Promise.resolve();
const timers = new Set();
function bounded(promise, milliseconds) {
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => { timers.delete(timer); reject(new Error('timeout')); }, milliseconds);
    timers.add(timer);
  });
  return Promise.race([promise, deadline]).finally(() => { clearTimeout(timer); timers.delete(timer); });
}
function dispose() {
  closed = true; generation += 1;
  for (const timer of timers) clearTimeout(timer);
  timers.clear();
  renderTask?.cancel();
  // The loading task owns the transport/worker even after its promise resolves.
  if (loadingTask) void loadingTask.destroy().catch(() => {});
  canvas.width = 0; canvas.height = 0;
  controls.forEach(control => { control.disabled = true; });
}
function fail() {
  dispose();
  text.textContent = '';
  status.textContent = 'PDF preview unavailable. Retained evidence is unchanged. Ask IT to investigate before retrying.';
}
window.addEventListener('pagehide', dispose, {once: true});
function requestRender(number) {
  if (!pdf || closed) return;
  const parsed = Number(number);
  if (!Number.isInteger(parsed)) return;
  pageNumber = Math.max(1, Math.min(pdf.numPages, parsed));
  const target = pageNumber, token = ++generation;
  renderTask?.cancel();
  status.textContent = 'Rendering source page…';
  text.textContent = '';
  // Cancellation settles before the next render may reuse this canvas.
  queue = queue.catch(() => {}).then(async () => {
    if (closed || token !== generation) return;
    let page;
    try {
      await bounded((async () => {
        page = await pdf.getPage(target);
        if (closed || token !== generation) return;
        const base = page.getViewport({scale: 1});
        if (![base.width, base.height].every(value => Number.isFinite(value) && value > 0)) throw new Error('viewport');
        const available = Math.max(1, document.documentElement.clientWidth - 32);
        const scale = Math.min(available / base.width * zoom,
          MAX_DIMENSION / base.width, MAX_DIMENSION / base.height,
          Math.sqrt(MAX_PIXELS / base.width / base.height));
        const viewport = page.getViewport({scale});
        if (![viewport.width, viewport.height].every(value => Number.isFinite(value) && value > 0)) throw new Error('viewport');
        const width = Math.floor(viewport.width), height = Math.floor(viewport.height);
        if (width < 1 || height < 1 || width > MAX_DIMENSION || height > MAX_DIMENSION || width * height > MAX_PIXELS) throw new Error('canvas limit');
        canvas.width = width; canvas.height = height;
        renderTask = page.render({canvasContext: canvas.getContext('2d'), viewport,
          annotationMode: pdfjs.AnnotationMode.ENABLE});
        await renderTask.promise;
        renderTask = undefined;
        if (closed || token !== generation) return;
        const content = await page.getTextContent();
        if (closed || token !== generation) return;
        // No annotation DOM or HTML interpretation of document text.
        let extracted = '';
        for (const item of content.items) {
          if (typeof item.str === 'string') extracted += item.str.slice(0, 200_000 - extracted.length) + (item.hasEOL ? '\n' : ' ');
          if (extracted.length >= 200_000) break;
        }
        text.textContent = extracted || 'No embedded text is available on this page. Local OCR, when available, remains an unreviewed interpretation in the document workflow.';
        input.value = target;
        status.textContent = `Page ${target} of ${pdf.numPages} · original file, unchanged`;
        document.getElementById('previous-page').disabled = target === 1;
        document.getElementById('next-page').disabled = target === pdf.numPages;
      })(), 15_000);
    } catch (error) {
      if (!closed && (token === generation || error.message === 'timeout')) fail();
    } finally {
      page?.cleanup();
    }
  });
}
document.getElementById('previous-page').addEventListener('click', () => requestRender(pageNumber - 1));
document.getElementById('next-page').addEventListener('click', () => requestRender(pageNumber + 1));
document.getElementById('page-form').addEventListener('submit', event => { event.preventDefault(); requestRender(input.value); });
for (const [id, multiplier] of [['zoom-in', 1.25], ['zoom-out', 0.8]]) {
  document.getElementById(id).addEventListener('click', () => { zoom = Math.max(0.25, Math.min(4, zoom * multiplier)); requestRender(pageNumber); });
}
document.getElementById('fit-page').addEventListener('click', () => { zoom = 1; requestRender(pageNumber); });
controls.forEach(control => { control.disabled = true; });
try {
  loadingTask = pdfjs.getDocument({url: document.getElementById('original-source').getAttribute('href'),
    enableXfa: false, disableAutoFetch: true, disableStream: true, disableRange: true,
    withCredentials: true, disableFontFace: false, maxImageSize: 16_000_000,
    canvasMaxAreaInBytes: 32_000_000,
    standardFontDataUrl: new URL('./vendor/pdfjs/standard_fonts/', import.meta.url).href,
    wasmUrl: new URL('./vendor/pdfjs/wasm/', import.meta.url).href});
  loadingTask.onProgress = progress => {
    if (!closed) status.textContent = progress.total > 0
      ? `Loading retained evidence… ${Math.min(100, Math.round(progress.loaded / progress.total * 100))}%`
      : 'Loading retained evidence…';
  };
  pdf = await bounded(loadingTask.promise, 20_000);
  if (!closed) {
    input.max = pdf.numPages;
    controls.forEach(control => { control.disabled = false; });
    const requested = Number(new URLSearchParams(location.search).get('page') || 1);
    requestRender(Number.isInteger(requested) ? requested : 1);
  }
} catch (_) { if (!closed) fail(); }
