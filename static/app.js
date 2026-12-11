const $ = id => document.getElementById(id);
const prompts = {
  beach: 'A photorealistic wide-angle landscape of Bai Dau beach in Vung Tau, Vietnam, calm blue sea and a curving sandy shoreline, coastal road, tropical trees and green hills in the background, warm late afternoon sunlight, natural colors, detailed, no text, no watermark',
  church: 'A photorealistic street-level view of Notre-Dame Cathedral Basilica of Saigon in Ho Chi Minh City, Vietnam, its red brick facade and two distinctive bell towers, Paris Square and tropical trees, soft morning light, realistic architecture, detailed, no text, no watermark'
};
document.querySelectorAll('[data-sample]').forEach(button => button.addEventListener('click', () => { $('prompt').value = prompts[button.dataset.sample]; updateCount(); }));
function updateCount() { $('count').textContent = `${$('prompt').value.length} / 4000`; }
$('prompt').addEventListener('input', updateCount);
async function status() {
  try { const data = await (await fetch('/api/status')).json(); $('status').textContent = ({idle:'Connected',loading:'Loading model',generating:'Generating image',ready:'Model ready'})[data.state] || data.state; }
  catch { $('status').textContent = 'Disconnected'; }
}
status(); setInterval(status, 3000);
const sourceCanvas = $('source-canvas'), overlayCanvas = $('mask-canvas');
const maskCanvas = document.createElement('canvas');
let sourceImage = null, drawing = false, hasMask = false;
function clearMask() {
  const ctx = maskCanvas.getContext('2d'); ctx.fillStyle = 'black'; ctx.fillRect(0, 0, maskCanvas.width, maskCanvas.height);
  overlayCanvas.getContext('2d').clearRect(0, 0, overlayCanvas.width, overlayCanvas.height); hasMask = false;
}
function resetEditor() {
  if (!sourceImage) return;
  const width = Number($('width').value), height = Number($('height').value);
  [sourceCanvas, overlayCanvas, maskCanvas].forEach(canvas => { canvas.width = width; canvas.height = height; });
  sourceCanvas.getContext('2d').drawImage(sourceImage, 0, 0, width, height); clearMask();
}
$('source').addEventListener('change', () => {
  const file = $('source').files[0]; sourceImage = null; $('error').textContent = '';
  $('editor').hidden = !file; $('edit-tools').hidden = !file;
  if (!file) return;
  if (file.size > 10_000_000) { $('error').textContent = 'Please choose an image smaller than 10 MB.'; $('source').value = ''; $('editor').hidden = true; $('edit-tools').hidden = true; return; }
  const url = URL.createObjectURL(file), img = new Image();
  img.onload = () => { sourceImage = img; resetEditor(); URL.revokeObjectURL(url); };
  img.onerror = () => { URL.revokeObjectURL(url); $('error').textContent = 'Could not open the selected image.'; $('source').value = ''; $('editor').hidden = true; $('edit-tools').hidden = true; };
  img.src = url;
});
$('width').addEventListener('change', resetEditor); $('height').addEventListener('change', resetEditor);
$('clear-mask').addEventListener('click', clearMask);
$('remove-source').addEventListener('click', () => { $('source').value = ''; sourceImage = null; hasMask = false; $('editor').hidden = true; $('edit-tools').hidden = true; });
function position(event) { const box = overlayCanvas.getBoundingClientRect(); return [(event.clientX - box.left) * overlayCanvas.width / box.width, (event.clientY - box.top) * overlayCanvas.height / box.height]; }
function paint(event, first) {
  const [x, y] = position(event), size = Number($('brush').value);
  for (const [canvas, color] of [[overlayCanvas, 'rgba(230, 90, 70, 0.55)'], [maskCanvas, 'white']]) {
    const ctx = canvas.getContext('2d'); ctx.lineWidth = size; ctx.lineCap = 'round'; ctx.lineJoin = 'round'; ctx.strokeStyle = color;
    if (first) { ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + 0.01, y + 0.01); } else ctx.lineTo(x, y);
    ctx.stroke();
  }
  hasMask = true;
}
overlayCanvas.addEventListener('pointerdown', e => { drawing = true; overlayCanvas.setPointerCapture(e.pointerId); paint(e, true); });
overlayCanvas.addEventListener('pointermove', e => { if (drawing) paint(e, false); });
overlayCanvas.addEventListener('pointerup', () => { drawing = false; });
overlayCanvas.addEventListener('pointercancel', () => { drawing = false; });
// Ingredients: several images arranged into one collage for image-to-image.
const MAX_INGREDIENTS = 8, composeCanvas = $('compose-canvas');
let items = [], selected = null, dragMode = null, dragStart = null;
function handleSize() { return Math.max(18, composeCanvas.width / 28); }
function loadImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file), img = new Image();
    img.onload = () => resolve({img, url}); img.onerror = () => { URL.revokeObjectURL(url); reject(new Error(`Could not open ${file.name || 'the pasted image'}.`)); };
    img.src = url;
  });
}
async function addIngredients(files) {
  $('error').textContent = '';
  const images = [...files].filter(file => /^image\/(png|jpeg|webp)$/.test(file.type));
  if (!images.length) return;
  try {
    for (const file of images) {
      if (items.length >= MAX_INGREDIENTS) throw new Error(`Use at most ${MAX_INGREDIENTS} ingredient images.`);
      if (file.size > 10_000_000) throw new Error('Each image must be smaller than 10 MB.');
      const {img, url} = await loadImage(file);
      items.push({img, url, x: 0, y: 0, w: 0, h: 0});
    }
  } catch (error) { $('error').textContent = error.message; }
  autoLayout();
}
function autoLayout() {
  const width = Number($('width').value), height = Number($('height').value), n = items.length;
  composeCanvas.width = width; composeCanvas.height = height;
  const cols = Math.ceil(Math.sqrt(n * width / height)) || 1, rows = Math.ceil(n / cols) || 1;
  const cellW = width / cols, cellH = height / rows;
  items.forEach((item, i) => {
    const scale = Math.min(cellW / item.img.width, cellH / item.img.height);
    item.w = item.img.width * scale; item.h = item.img.height * scale;
    item.x = (i % cols) * cellW + (cellW - item.w) / 2; item.y = Math.floor(i / cols) * cellH + (cellH - item.h) / 2;
  });
  if (!items.includes(selected)) selected = null;
  renderThumbs(); drawCollage();
}
function paintCollage(ctx, withUi) {
  ctx.fillStyle = $('background').value; ctx.fillRect(0, 0, composeCanvas.width, composeCanvas.height);
  for (const item of items) ctx.drawImage(item.img, item.x, item.y, item.w, item.h);
  if (withUi && selected) {
    const s = handleSize(); ctx.lineWidth = Math.max(2, s / 6); ctx.strokeStyle = '#e65a46';
    ctx.strokeRect(selected.x, selected.y, selected.w, selected.h);
    ctx.fillStyle = '#e65a46'; ctx.fillRect(selected.x + selected.w - s, selected.y + selected.h - s, s, s);
  }
}
function drawCollage() {
  const has = items.length > 0;
  ['composer', 'compose-tools', 'compose-hint'].forEach(id => { $(id).hidden = !has; });
  if (has) paintCollage(composeCanvas.getContext('2d'), true);
}
function collageDataUrl() {
  const out = document.createElement('canvas'); out.width = composeCanvas.width; out.height = composeCanvas.height;
  paintCollage(out.getContext('2d'), false); return out.toDataURL('image/png');
}
function removeItem(item) { URL.revokeObjectURL(item.url); items = items.filter(other => other !== item); if (selected === item) selected = null; renderThumbs(); drawCollage(); }
function renderThumbs() {
  $('thumbs').replaceChildren(...items.map((item, i) => {
    const box = document.createElement('div'), img = document.createElement('img'), remove = document.createElement('button');
    box.className = 'thumb'; img.src = item.url; img.alt = `Ingredient ${i + 1}`;
    remove.type = 'button'; remove.textContent = '×'; remove.title = 'Remove'; remove.addEventListener('click', () => removeItem(item));
    box.append(img, remove); return box;
  }));
}
function collagePoint(event) { const box = composeCanvas.getBoundingClientRect(); return [(event.clientX - box.left) * composeCanvas.width / box.width, (event.clientY - box.top) * composeCanvas.height / box.height]; }
composeCanvas.addEventListener('pointerdown', e => {
  const [x, y] = collagePoint(e), s = handleSize();
  const onHandle = selected && x >= selected.x + selected.w - s && x <= selected.x + selected.w + s / 2 && y >= selected.y + selected.h - s && y <= selected.y + selected.h + s / 2;
  if (!onHandle) selected = [...items].reverse().find(item => x >= item.x && x <= item.x + item.w && y >= item.y && y <= item.y + item.h) || null;
  if (selected) {
    items = items.filter(item => item !== selected).concat(selected); // bring to front
    dragMode = onHandle ? 'resize' : 'move'; dragStart = {x, y, item: {...selected}};
    composeCanvas.setPointerCapture(e.pointerId);
  }
  composeCanvas.focus(); drawCollage();
});
composeCanvas.addEventListener('pointermove', e => {
  if (!dragMode || !selected) return;
  const [x, y] = collagePoint(e), start = dragStart.item;
  if (dragMode === 'move') { selected.x = start.x + x - dragStart.x; selected.y = start.y + y - dragStart.y; }
  else { selected.w = Math.max(32, start.w + x - dragStart.x); selected.h = selected.w * start.h / start.w; }
  drawCollage();
});
['pointerup', 'pointercancel'].forEach(type => composeCanvas.addEventListener(type, () => { dragMode = null; }));
composeCanvas.addEventListener('keydown', e => { if (selected && (e.key === 'Delete' || e.key === 'Backspace')) { e.preventDefault(); removeItem(selected); } });
$('ingredient-files').addEventListener('change', async () => { await addIngredients($('ingredient-files').files); $('ingredient-files').value = ''; });
document.addEventListener('paste', e => {
  const files = [...(e.clipboardData?.files || [])].filter(file => file.type.startsWith('image/'));
  if (files.length) { e.preventDefault(); addIngredients(files); }
});
for (const target of [$('prompt'), $('ingredients-box')]) {
  target.addEventListener('dragover', e => { if ([...e.dataTransfer.types].includes('Files')) { e.preventDefault(); target.classList.add('dropping'); } });
  target.addEventListener('dragleave', () => target.classList.remove('dropping'));
  target.addEventListener('drop', e => { target.classList.remove('dropping'); if (e.dataTransfer.files.length) { e.preventDefault(); addIngredients(e.dataTransfer.files); } });
}
$('strength').addEventListener('input', () => { $('strength-value').textContent = `${$('strength').value}%`; });
$('background').addEventListener('input', drawCollage);
$('auto-layout').addEventListener('click', autoLayout);
$('clear-ingredients').addEventListener('click', () => { items.forEach(item => URL.revokeObjectURL(item.url)); items = []; selected = null; renderThumbs(); drawCollage(); });
$('width').addEventListener('change', () => { if (items.length) autoLayout(); }); $('height').addEventListener('change', () => { if (items.length) autoLayout(); });
$('form').addEventListener('submit', async e => {
  e.preventDefault(); $('error').textContent = ''; $('submit').disabled = true; $('submit').firstElementChild.textContent = 'Generating image...';
  const seedText = $('seed').value;
  try {
    const payload = {prompt:$('prompt').value, width:Number($('width').value), height:Number($('height').value), seed:seedText.trim() === '' ? null : seedText};
    if (items.length && $('source').files.length) throw new Error('Use either ingredient images or Edit an image, not both.');
    if (items.length) {
      payload.image = collageDataUrl(); payload.strength = Number($('strength').value) / 100;
    } else if ($('source').files.length) {
      if (!sourceImage) throw new Error('Please wait for the image to load.');
      if (!hasMask) throw new Error('Paint the area you want to replace.');
      payload.image = sourceCanvas.toDataURL('image/png'); payload.mask = maskCanvas.toDataURL('image/png');
    }
    const response = await fetch('/api/generate', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
    const data = await response.json(); if (!response.ok) throw new Error(data.error || 'Something went wrong.');
    $('image').src = data.url; $('image').hidden = false; $('placeholder').hidden = true;
    $('download').href = data.url; $('download').hidden = false; $('result-title').textContent = 'Your image';
    $('meta').textContent = `${data.width} × ${data.height} · Seed ${data.seed} · ${(data.elapsed_ms / 1000).toFixed(1)}s · VRAM ${data.peak_vram_mb} MB`;
  } catch (error) { $('error').textContent = error.message; }
  finally { $('submit').disabled = false; $('submit').firstElementChild.textContent = 'Generate image'; status(); }
});
