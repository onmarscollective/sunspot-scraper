"""Local dashboard and background scraper."""
import csv
import difflib
import io
import json
import os
import re
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from geography import PLACE_SUFFIX, census_rows, resolve_locations
from maps_browser import AccessBlocked, browser_launch_options, collect_links, place_key, read_listing, search_url
from scraper import csv_cell
from updates import UpdateChecker


ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get('SUNSPOT_PORT', '8765'))
SOCIAL = ('facebook.com', 'fb.com', 'fb.me', 'instagram.com', 'tiktok.com', 'youtube.com',
          'youtu.be', 'twitter.com', 'x.com', 'linkedin.com', 'threads.net', 'nextdoor.com')
FIELDS = ('name', 'category', 'address', 'city', 'state', 'postal_code', 'phone', 'website',
          'website_status', 'rating', 'review_count', 'business_status', 'hours', 'latitude',
          'longitude', 'maps_url', 'place_key', 'source_query', 'collected_at')
states = list(census_rows('census-states.zip'))
places = list(census_rows('census-places.zip'))
locations = [{'label': row['NAME'], 'kind': 'state', 'query': row['NAME']} for row in states]
locations += [{'label': f"{PLACE_SUFFIX.sub('', row['NAME'])}, {row['USPS']}", 'kind': 'city',
               'query': f"{PLACE_SUFFIX.sub('', row['NAME'])}, {row['USPS']}", 'area': int(row['ALAND'])}
              for row in places]
lock = threading.RLock()
state = {'status': 'idle', 'message': 'Ready to search', 'results': [], 'searched': 0,
         'examined': 0, 'skipped': 0, 'errors': 0, 'current': '', 'target': 0}
stop_event = threading.Event()
update_checker = UpdateChecker()


def suggestions(query):
    q = query.casefold().strip()
    if len(q) < 2:
        return []
    exact = [item for item in locations if item['label'].casefold().startswith(q)]
    partial = [item for item in locations if q in item['label'].casefold() and item not in exact]
    if not exact and not partial:
        names = {item['label'].split(',')[0].casefold() for item in locations}
        matches = set(difflib.get_close_matches(q.split(',')[0], names, n=6, cutoff=.67))
        partial = [item for item in locations if item['label'].split(',')[0].casefold() in matches]
    return sorted(exact, key=lambda item: -item.get('area', 0))[:10] + sorted(partial, key=lambda item: -item.get('area', 0))[:max(0, 10-len(exact))]


def site_status(url):
    if not url:
        return 'No website listed'
    host = (urlsplit(url).hostname or '').lower()
    return 'Social media' if any(host == s or host.endswith('.' + s) for s in SOCIAL) else 'Website'


def enrich(page, row):
    details = page.evaluate('''() => {
      const read = s => document.querySelector(s)?.getAttribute('aria-label') || '';
      return {reviews: read('span[aria-label*="reviews" i]'),
        hours: read('button[data-item-id="oh"]'), body: document.body.innerText};
    }''')
    score = re.search(r'(\d+(?:\.\d+)?)', row['rating'])
    reviews = re.search(r'([\d,]+)\s+reviews?', details['reviews'], re.I)
    address = re.search(r',\s*([^,]+),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)', row['address'])
    coords = re.search(r'!3d(-?[\d.]+)!4d(-?[\d.]+)', row['maps_url'])
    body = details['body']
    status = 'Permanently closed' if 'Permanently closed' in body else 'Temporarily closed' if 'Temporarily closed' in body else ''
    row.update(rating=float(score.group(1)) if score else None,
               review_count=int(reviews.group(1).replace(',', '')) if reviews else None,
               city=address.group(1) if address else '', state=address.group(2) if address else '',
               postal_code=address.group(3) if address else '', hours=details['hours'], business_status=status,
               latitude=coords.group(1) if coords else '', longitude=coords.group(2) if coords else '',
               website_status=site_status(row['website']), collected_at=datetime.now(timezone.utc).isoformat())
    return row


def matches(row, options):
    if options['scope'] == 'strict':
        if row['state'].casefold() != options['state'].casefold():
            return False
        if options['city'] and row['city'].casefold() != options['city'].casefold():
            return False
    selected = options['website']
    if selected == 'missing' and row['website_status'] not in ('No website listed', 'Social media'):
        return False
    if selected == 'has' and row['website_status'] != 'Website':
        return False
    if selected == 'social' and row['website_status'] != 'Social media':
        return False
    if options['phone'] and not row['phone']:
        return False
    if options['rating'] and (row['rating'] is None or row['rating'] < options['rating']):
        return False
    if options['reviews'] and (row['review_count'] is None or row['review_count'] < options['reviews']):
        return False
    return True


def visible_cards(page):
    cards = page.locator('a[href*="/maps/place/"]').evaluate_all('''links => links.map(link => {
      const card = link.closest('[role="article"], .Nv2PK');
      const website = card?.querySelector('a[data-value="Website"]');
      const rating = card?.querySelector('[role="img"][aria-label*="stars" i]');
      return {url: link.href, website: website?.href || '', rating: rating?.getAttribute('aria-label') || ''};
    })''')
    return {place_key(card['url']): card for card in cards}


def reject_card(card, options):
    if not card:
        return False
    if card['website'] and options['website'] in ('missing', 'social'):
        if site_status(card['website']) == 'Website':
            return True
    score = re.search(r'(\d+(?:\.\d+)?)\s+stars?', card['rating'], re.I)
    return bool(score and options['rating'] and float(score.group(1)) < options['rating'])


def run(options):
    seen = set()
    try:
        cities = resolve_locations([options['location']])
        with sync_playwright() as playwright, playwright.chromium.launch(**browser_launch_options(options['browser'])) as browser:
            context = browser.new_context(locale='en-US')
            results, details = context.new_page(), context.new_page()
            for city in cities:
                if stop_event.is_set() or len(state['results']) >= options['target']:
                    break
                query = f"{options['term']} in {city.name}, {city.state}"
                with lock:
                    state['current'] = query
                try:
                    links, _ = collect_links(results, search_url(query))
                    cards = visible_cards(results)
                    with lock:
                        state['searched'] += 1
                    for link in links:
                        if stop_event.is_set() or len(state['results']) >= options['target']:
                            break
                        key = place_key(link)
                        if key in seen:
                            continue
                        seen.add(key)
                        if reject_card(cards.get(key), options):
                            with lock:
                                state['skipped'] += 1
                            continue
                        try:
                            row = enrich(details, read_listing(details, link))
                            row['source_query'] = query
                            with lock:
                                state['examined'] += 1
                                if matches(row, options):
                                    state['results'].append(row)
                                else:
                                    state['skipped'] += 1
                        except AccessBlocked:
                            raise
                        except Exception:
                            with lock:
                                state['errors'] += 1
                except AccessBlocked:
                    raise
                except Exception:
                    with lock:
                        state['errors'] += 1
        with lock:
            state['status'] = 'stopped' if stop_event.is_set() else 'complete'
            state['message'] = 'Search stopped' if stop_event.is_set() else 'Search complete'
    except Exception as error:
        with lock:
            state['status'] = 'error'
            state['message'] = str(error).splitlines()[0]


class Handler(BaseHTTPRequestHandler):
    def respond(self, data, code=200, content_type='application/json'):
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == '/api/locations':
            self.respond(suggestions(parse_qs(url.query).get('q', [''])[0]))
        elif url.path == '/api/update':
            self.respond(update_checker.current())
        elif url.path == '/api/status':
            with lock:
                self.respond(state)
        elif url.path == '/api/export':
            with lock:
                output = io.StringIO(newline='')
                writer = csv.DictWriter(output, fieldnames=FIELDS)
                writer.writeheader()
                for row in state['results']:
                    writer.writerow({key: csv_cell(str(row.get(key) if row.get(key) is not None else '')) for key in FIELDS})
                self.respond(('\ufeff' + output.getvalue()).encode('utf-8'), content_type='text/csv; charset=utf-8')
        elif url.path in ('/', '/style.css', '/app.js'):
            filename = 'index.html' if url.path == '/' else url.path[1:]
            mime = {'index.html': 'text/html', 'style.css': 'text/css', 'app.js': 'text/javascript'}[filename]
            self.respond((ROOT / 'web' / filename).read_bytes(), content_type=mime + '; charset=utf-8')
        else:
            self.respond({'error': 'Not found'}, 404)

    def do_POST(self):
        if self.headers.get('Origin') not in (None, f'http://127.0.0.1:{PORT}', f'http://localhost:{PORT}'):
            return self.respond({'error': 'Invalid origin'}, 403)
        if self.path == '/api/stop':
            stop_event.set()
            return self.respond({'ok': True})
        if self.path != '/api/start':
            return self.respond({'error': 'Not found'}, 404)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length > 10000:
                raise ValueError('Request too large.')
            data = json.loads(self.rfile.read(length))
            options = {'term': str(data['term']).strip(), 'location': str(data['location']).strip(),
                       'website': data.get('website', 'any'), 'phone': bool(data.get('phone')),
                       'scope': data.get('scope', 'nearby'),
                       'rating': float(data.get('rating') or 0), 'reviews': int(data.get('reviews') or 0),
                       'target': int(data.get('target') or 100), 'browser': data.get('browser', 'msedge')}
            if not options['term'] or not 1 <= options['target'] <= 10000 or not 0 <= options['rating'] <= 5 or options['reviews'] < 0:
                raise ValueError('Check the search term and filter values.')
            if options['website'] not in ('any', 'missing', 'has', 'social') or options['browser'] not in ('msedge', 'chrome', 'brave') or options['scope'] not in ('nearby', 'strict'):
                raise ValueError('Invalid filter or browser.')
            resolved = resolve_locations([options['location']])
            options['state'] = resolved[0].state
            options['city'] = options['location'].partition(',')[0].strip() if ',' in options['location'] else ''
            with lock:
                if state['status'] == 'running':
                    return self.respond({'error': 'A search is already running.'}, 409)
                stop_event.clear()
                state.update(status='running', message='Searching Google Maps', results=[], searched=0,
                             examined=0, skipped=0, errors=0, current='', target=options['target'])
                threading.Thread(target=run, args=(options,), daemon=True).start()
            self.respond({'ok': True})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
            self.respond({'error': str(error)}, 400)


if __name__ == '__main__':
    update_checker.start()
    print(f'Open http://127.0.0.1:{PORT}', flush=True)
    ThreadingHTTPServer(('127.0.0.1', PORT), Handler).serve_forever()
