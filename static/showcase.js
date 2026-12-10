const gallery = document.getElementById('gallery');
const count = document.getElementById('count');
async function loadGallery() {
  try {
    const response = await fetch('/api/showcase');
    if (!response.ok) throw new Error('Could not load your images.');
    const {images} = await response.json();
    count.textContent = `${images.length} ${images.length === 1 ? 'IMAGE' : 'IMAGES'}`;
    document.getElementById('empty').hidden = images.length !== 0;
    images.forEach(({url, created_at}, index) => {
      const card = document.createElement('figure'); card.className = 'gallery-card';
      const link = document.createElement('a'); link.href = url; link.target = '_blank'; link.rel = 'noopener noreferrer';
      const image = document.createElement('img'); image.src = url; image.alt = `Generated image ${index + 1}`; image.loading = 'lazy';
      const caption = document.createElement('figcaption');
      const date = document.createElement('span'); date.textContent = new Date(created_at * 1000).toLocaleString();
      const label = document.createElement('span'); label.textContent = 'VIEW IMAGE ↗';
      link.append(image); caption.append(date, label); card.append(link, caption); gallery.append(card);
    });
  } catch (error) { count.textContent = 'COLLECTION UNAVAILABLE'; document.getElementById('error').textContent = error.message; }
}
loadGallery();
