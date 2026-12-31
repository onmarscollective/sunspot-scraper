// The square icon is the mark from the horizontal logo, cropped to its tile.
const logoIcon = document.getElementById('sunspot-logo').cloneNode(true);
logoIcon.setAttribute('viewBox', '0 0 100 100');
logoIcon.setAttribute('width', '100');
logoIcon.setAttribute('height', '100');
const logoIconMarkup = new XMLSerializer().serializeToString(logoIcon);
document.getElementById('sunspot-favicon').href = 'data:image/svg+xml,' + encodeURIComponent(logoIconMarkup);

const $ = id => document.getElementById(id);

let dismissedUpdate = '';
try { dismissedUpdate = localStorage.getItem('sunspot-dismissed-update') || ''; } catch {}
$('update-dismiss').addEventListener('click', () => {
  dismissedUpdate = $('update-notice').dataset.version;
  try { localStorage.setItem('sunspot-dismissed-update', dismissedUpdate); } catch {}
  $('update-notice').hidden = true;
});

async function refreshUpdate() {
  try {
    const response = await fetch('/api/update');
    if (!response.ok) return;
    const update = await response.json();
    if (update.status !== 'available' || !update.latest || update.latest === dismissedUpdate) {
      $('update-notice').hidden = true;
      return;
    }
    $('update-notice').dataset.version = update.latest;
    $('update-description').textContent = update.diverged
      ? 'GitHub has newer changes, and this installation has different commits.'
      : 'A newer version is available on GitHub.';
    $('update-download').href = update.repository_url || 'https://github.com/onmarscollective/sunspot-scraper';
    $('update-notice').hidden = false;
  } catch {
    // The dashboard remains usable if the update service is unavailable.
  }
}
refreshUpdate();
setInterval(refreshUpdate, 60 * 1000);

const locationInput = $('location');
let selectedLocation = '';
let requestId = 0;
let timer;
let lastResults = '';
locationInput.addEventListener('input', () => {
  selectedLocation = '';
  const query = locationInput.value.trim();
  const request = ++requestId;
  clearTimeout(timer);
  if (query.length < 2) { $('suggestions').hidden = true; locationInput.setAttribute('aria-expanded', 'false'); return; }
  timer = setTimeout(async () => {
    const items = await fetch('/api/locations?q=' + encodeURIComponent(query)).then(r => r.json());
    if (request !== requestId) return;
    const list = $('suggestions');
    list.replaceChildren();
    for (const item of items) {
      const button = document.createElement('button');
      button.type = 'button'; button.setAttribute('role', 'option');
      const name = document.createElement('span'); name.textContent = item.label;
      const kind = document.createElement('small'); kind.textContent = item.kind === 'state' ? 'State' : 'City';
      button.append(name, kind);
      button.addEventListener('click', () => { selectedLocation = item.query; $('form-error').textContent = ''; locationInput.value = item.label; list.hidden = true; locationInput.setAttribute('aria-expanded', 'false'); });
      list.append(button);
    }
    if (!items.length) { const message = document.createElement('button'); message.type = 'button'; message.disabled = true; message.textContent = 'No matching locations found'; list.append(message); }
    list.hidden = false; locationInput.setAttribute('aria-expanded', 'true');
  }, 180);
});
document.addEventListener('click', e => { if (!e.target.closest('.location-container')) { $('suggestions').hidden = true; locationInput.setAttribute('aria-expanded', 'false'); } });
$('search-form').addEventListener('submit', async e => {
  e.preventDefault(); $('form-error').textContent = '';
  if (!selectedLocation) { $('form-error').textContent = 'Choose a city or state from the suggestions.'; locationInput.focus(); return; }
  const body = {term:$('term').value, location:selectedLocation, website:$('website').value, scope:$('scope').value, rating:$('rating').value, reviews:$('reviews').value, phone:$('phone').checked, target:$('target').value, browser:$('browser').value};
  try {
    const response = await fetch('/api/start', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Could not start search.');
    if (matchMedia('(max-width:750px)').matches) document.querySelector('main').scrollIntoView(); lastResults = ''; $('find').value = $('mobile-find').value = ''; await refresh();
  } catch (error) { $('form-error').textContent = error.message; }
});
$('stop').addEventListener('click', async () => { await fetch('/api/stop', {method:'POST'}); $('status-detail').textContent = 'Stopping after the current page…'; });
$('export').addEventListener('click', () => { const a=document.createElement('a'); a.href='/api/export'; a.download='sunspot-leads.csv'; a.click(); });
function cell(text, secondary) { const td=document.createElement('td'); td.textContent = text || '—'; if (secondary) { const small=document.createElement('small'); small.textContent=secondary; td.append(small); } return td; }
function draw(rows) {
  const tbody=$('rows'); tbody.replaceChildren();
  for (const row of rows) {
    const tr=document.createElement('tr');
    const business=cell(row.name,row.category); const link=document.createElement('a'); link.href=row.maps_url; link.target='_blank'; link.rel='noopener noreferrer'; link.textContent=row.name; business.firstChild.replaceWith(link);
    tr.append(business,cell([row.city,row.state].filter(Boolean).join(', ') || row.address),cell(row.rating != null ? '★ ' + row.rating : '',row.review_count != null ? row.review_count.toLocaleString() + ' reviews' : 'Review count unavailable'),cell(row.website_status),cell(row.phone)); tbody.append(tr);
  }
  $('empty').hidden=rows.length > 0;
}

let state = {results:[],status:'idle'};
function filterRows() {
  const query = $('find').value.trim().toLowerCase();
  const order = $('sort').value;
  const rows = state.results.filter(row => !query || [row.name,row.category,row.city,row.state,row.address,row.phone,row.website_status,row.website].join(' ').toLowerCase().includes(query));
  if (order) rows.sort((a,b) => order === 'name' ? a.name.localeCompare(b.name) : (b[order] ?? -1) - (a[order] ?? -1));
  $('table-meta').textContent = query ? rows.length+' of '+state.results.length : rows.length;
  draw(rows);
  const noMatch = query && state.results.length;
  $('empty-title').textContent = noMatch ? 'No matching results' : state.status === 'running' ? 'Searching Google Maps...' : 'No leads yet';
  $('empty-copy').textContent = noMatch ? 'Try another name, location or phone number.' : 'Matching businesses will appear here as you search.';
}
for (const id of ['find','mobile-find']) $(id).oninput = e => {
  $('find').value = $('mobile-find').value = e.target.value;
  filterRows();
};
$('sort').onchange = filterRows;
document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    const input = $('find').offsetWidth ? $('find') : $('mobile-find');
    input.focus(); input.select();
  }
});
$('suggestions').parentElement.addEventListener('keydown', e => {
  const list = $('suggestions');
  if (list.hidden) return;
  const items = [locationInput,...list.querySelectorAll('button:enabled')];
  const i = items.indexOf(e.target);
  if (e.key === 'Escape') {
    list.hidden = true; locationInput.setAttribute('aria-expanded','false'); locationInput.focus();
  } else if (['ArrowDown','ArrowUp'].includes(e.key)) {
    e.preventDefault(); items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
  }
});
function progress() {
  const target = state.target || Number($('target').value) || 1;
  $('goal').textContent = state.results.length+' / '+target;
  $('bar').max = target;
  $('bar').value = state.results.length;
}
$('target').oninput = progress;
async function refresh() {
  try {
    const data=await fetch('/api/status').then(r=>r.json());
    const running=data.status==='running';
    $('start').hidden=running; $('stop').hidden=!running; $('export').disabled=!data.results.length;
    $('status').dataset.state=data.status;
    $('status').textContent=({idle:'Ready',running:'Running',stopped:'Stopped',complete:'Complete',error:'Error'})[data.status];
    $('status-detail').textContent = running ? data.current || data.message : data.status==='idle' ? 'Choose a business type and location to get started.' : data.message;
    $('count').textContent=data.results.length;
    for (const id of ['searched','examined','skipped']) $(id).textContent=data[id];
    $('issues').parentElement.lastChild.textContent = data.errors === 1 ? ' issue' : ' issues'; $('issues').textContent=data.errors;
    state = data; progress();
    const key=data.status+JSON.stringify(data.results);
    if (key!==lastResults) { filterRows(); lastResults=key; }
  } catch {
    $('status').dataset.state='error'; $('status').textContent='Offline';
    $('status-detail').textContent='Start the local dashboard server to reconnect.';
  }
}
refresh(); setInterval(refresh,2500);


