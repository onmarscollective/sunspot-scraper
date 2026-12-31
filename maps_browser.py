import os
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from playwright.sync_api import TimeoutError as BrowserTimeout


MAPS = 'https://www.google.com/maps'
PLACE_LINKS = 'a[href*="/maps/place/"]'
NO_RESULTS = re.compile(r"can't find|couldn.t find|no results found|no places found", re.I)
END_OF_LIST = re.compile(r"you.ve reached the end of the list", re.I)
DECORATIVE_ICONS = re.compile(r'[\ue000-\uf8ff]')


class AccessBlocked(RuntimeError):
    pass


def browser_launch_options(channel):
    if channel != 'brave':
        return {'channel': channel} if channel else {}

    candidates = [shutil.which(name) for name in ('brave', 'brave-browser', 'brave-browser-stable')]
    if sys.platform == 'win32':
        for variable in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'):
            directory = os.environ.get(variable)
            if directory:
                candidates.append(str(Path(directory) / 'BraveSoftware' / 'Brave-Browser' / 'Application' / 'brave.exe'))
    elif sys.platform == 'darwin':
        candidates.append('/Applications/Brave Browser.app/Contents/MacOS/Brave Browser')
        candidates.append(str(Path.home() / 'Applications/Brave Browser.app/Contents/MacOS/Brave Browser'))

    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return {'executable_path': candidate}
    raise FileNotFoundError('Brave was not found. Install Brave or choose another browser.')


def search_url(query, latitude=None, longitude=None, zoom=None):
    url = f'{MAPS}/search/{quote(query, safe="")}'
    if latitude is not None:
        url += f'/@{latitude:.6f},{longitude:.6f},{zoom}z'
    return url + '?hl=en'


def place_key(url):
    parsed = urlsplit(url)
    params = parse_qs(parsed.query)
    decoded = unquote(parsed.path)
    encoded_cid = re.search(r'!1s0x[\da-f]+:0x([\da-f]+)', decoded, re.I)
    if encoded_cid:
        return f'cid:{int(encoded_cid[1], 16)}'
    if params.get('cid', [''])[0].isdigit():
        return f'cid:{int(params["cid"][0])}'
    encoded_id = re.search(r'!1s(ChI[\w-]+)', decoded)
    place_id = encoded_id[1] if encoded_id else params.get('query_place_id', [''])[0]
    if place_id:
        return f'place:{place_id}'
    coordinates = re.search(r'!3d(-?[\d.]+)!4d(-?[\d.]+)', decoded)
    slug = decoded.partition('/maps/place/')[2].split('/')[0].casefold()
    if slug and coordinates:
        return f'location:{slug}:{float(coordinates[1]):.5f},{float(coordinates[2]):.5f}'
    return f'path:{decoded.rstrip("/")}'


def check_access(page):
    url = urlsplit(page.url)
    if url.path.startswith('/sorry') or url.hostname in {'consent.google.com', 'accounts.google.com'}:
        raise AccessBlocked(f'Google interrupted browsing at {url.hostname}{url.path}.')
    if page.locator('iframe[src*="recaptcha"], #captcha-form').count():
        raise AccessBlocked('Google presented a browser challenge.')


def open_page(page, url):
    response = page.goto(url, wait_until='domcontentloaded', timeout=25_000)
    if response and response.status in {401, 403, 429}:
        raise AccessBlocked(f'Google returned HTTP {response.status}.')
    if response and response.status >= 400:
        raise RuntimeError(f'Google returned HTTP {response.status}.')
    check_access(page)


def collect_links(page, url, cap=120):
    open_page(page, url)
    feed = page.get_by_role('feed').first
    heading = page.get_by_role('heading', level=1).first
    no_results = page.get_by_text(NO_RESULTS).first
    try:
        feed.or_(heading).or_(no_results).first.wait_for(timeout=15_000)
    except BrowserTimeout:
        check_access(page)
        raise RuntimeError('Maps did not show a results list, a listing, or a no-results message.') from None

    if '/maps/place/' in urlsplit(page.url).path:
        return [page.url], False
    if no_results.is_visible() and not feed.is_visible():
        return [], False
    if not feed.is_visible():
        check_access(page)
        raise RuntimeError('Maps showed an unexpected search layout.')

    links = {}
    idle = 0
    for _ in range(cap):
        check_access(page)
        found = feed.locator(PLACE_LINKS).evaluate_all('(items) => items.map(item => item.href)')
        previous_count = len(links)
        for link in found:
            links.setdefault(place_key(link), link)
        if len(links) >= cap:
            return list(links.values())[:cap], True
        if feed.get_by_text(END_OF_LIST).first.is_visible():
            break
        idle = idle + 1 if previous_count == len(links) else 0
        if idle >= 3:
            break
        feed.evaluate('(node) => node.scrollBy(0, Math.max(node.clientHeight * 0.8, 350))')
        page.wait_for_timeout(800)
    if not links:
        raise RuntimeError('The Maps results panel opened but contained no readable place links.')
    return list(links.values()), False


def read_listing(page, url):
    open_page(page, url)
    title = page.get_by_role('heading', level=1).first
    try:
        title.wait_for(timeout=12_000)
    except BrowserTimeout:
        check_access(page)
        raise RuntimeError('The Maps listing title did not load.') from None

    def text(selector):
        field = page.locator(selector).first
        return DECORATIVE_ICONS.sub('', field.inner_text(timeout=3_000)).strip() if field.count() else ''

    website = page.locator('a[data-item-id="authority"]').first
    rating = page.locator('[role="img"][aria-label*=" stars"]').first
    return {
        'place_key': place_key(page.url) if '/maps/place/' in page.url else place_key(url),
        'name': title.inner_text().strip(),
        'category': text('button[jsaction*="category"]'),
        'address': text('button[data-item-id="address"]'),
        'phone': text('button[data-item-id^="phone:tel:"]'),
        'website': (website.get_attribute('href', timeout=3_000) or '') if website.count() else '',
        'rating': (rating.get_attribute('aria-label', timeout=3_000) or '') if rating.count() else '',
        'maps_url': page.url,
    }
