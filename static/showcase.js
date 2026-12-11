const PAGE_SIZE = 20;
const gallery = document.getElementById('gallery');
const count = document.getElementById('count');
const more = document.getElementById('more');
let cursor = null, loading = false, done = false, shown = 0;

function addCard({url, created_at, width, height}) {
  shown += 1;
  const card = document.createElement('figure'); card.className = 'gallery-card';
  const link = document.createElement('a'); link.href = url; link.target = '_blank'; link.rel = 'noopener noreferrer';
  const image = document.createElement('img'); image.src = url; image.alt = `Generated image ${shown}`; image.loading = 'lazy';
  // Reserve the image's space before it loads, so unloaded cards do not
  // collapse and make the next page look visible.
  if (width && height) { image.width = width; image.height = height; } else image.style.aspectRatio = '1';
  const caption = document.createElement('figcaption');
  const date = document.createElement('span'); date.textContent = new Date(created_at * 1000).toLocaleString();
  const label = document.createElement('span'); label.textContent = 'VIEW IMAGE ↗';
  link.append(image); caption.append(date, label); card.append(link, caption); gallery.append(card);
}

async function loadPage() {
  if (loading || done) return;
  loading = true; more.disabled = true; more.textContent = 'Loading...';
  document.getElementById('error').textContent = '';
  try {
    const params = new URLSearchParams({limit: PAGE_SIZE});
    if (cursor) params.set('cursor', cursor);
    const response = await fetch(`/api/showcase?${params}`);
    if (!response.ok) throw new Error('Could not load your images.');
    const {images, total, next_cursor} = await response.json();
    images.forEach(addCard);
    cursor = next_cursor; done = !next_cursor;
    count.textContent = `${total} ${total === 1 ? 'IMAGE' : 'IMAGES'}`;
    document.getElementById('empty').hidden = shown !== 0;
  } catch (error) {
    if (!shown) count.textContent = 'COLLECTION UNAVAILABLE';
    document.getElementById('error').textContent = error.message;
  } finally {
    loading = false; more.disabled = false; more.textContent = 'Load more';
    more.hidden = done;
  }
  // The observer only fires on changes; keep filling a tall screen ourselves.
  if (!done && !document.getElementById('error').textContent &&
      more.getBoundingClientRect().top < window.innerHeight + 600) requestAnimationFrame(loadPage);
}

more.addEventListener('click', loadPage);
// Load the next page automatically as the button scrolls into view.
new IntersectionObserver(entries => {
  if (entries.some(entry => entry.isIntersecting)) loadPage();
}, {rootMargin: '600px'}).observe(more);
loadPage();
