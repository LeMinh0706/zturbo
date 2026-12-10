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
$('form').addEventListener('submit', async e => {
  e.preventDefault(); $('error').textContent = ''; $('submit').disabled = true; $('submit').firstElementChild.textContent = 'Generating image...';
  const seedText = $('seed').value;
  try {
    const payload = {prompt:$('prompt').value, width:Number($('width').value), height:Number($('height').value), seed:seedText.trim() === '' ? null : seedText};
    if ($('source').files.length) {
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
