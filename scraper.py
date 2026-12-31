import argparse
import csv
import json
import math
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from geography import parse_search, resolve_locations
from maps_browser import AccessBlocked, browser_launch_options, collect_links, place_key, read_listing, search_url


FIELDS = ('name', 'category', 'address', 'phone', 'website', 'rating', 'maps_url')
RESULT_COLUMNS = (*FIELDS, 'source_query', 'source_search_url')


@dataclass(frozen=True)
class Job:
    query: str
    url: str
    latitude: float | None = None
    longitude: float | None = None
    tile: bool = False


def tile_jobs(job):
    if job.tile or job.latitude is None:
        return []
    # Four overlapping map views centered around the city, roughly 4 km off-center.
    latitude_offset = 4 / 111.32
    longitude_offset = latitude_offset / math.cos(math.radians(job.latitude))
    # Use the business term with the viewport. A city name can recenter Maps on the whole city.
    term = job.query.rsplit(' in ', 1)[0]
    return [replace(job, url=search_url(term, job.latitude + dy, job.longitude + dx, 14), tile=True)
            for dy in (-latitude_offset, latitude_offset) for dx in (-longitude_offset, longitude_offset)]


def initialize(db, jobs, split_at):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, definition TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs (
            url TEXT UNIQUE NOT NULL, payload TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS listings (
            place_key TEXT PRIMARY KEY, payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS aliases (key TEXT PRIMARY KEY, place_key TEXT NOT NULL);
    ''')
    definition = json.dumps({'jobs': [asdict(job) for job in jobs], 'split_at': split_at}, sort_keys=True)
    with db:
        existing = db.execute('SELECT definition FROM settings WHERE id = 1').fetchone()
        if existing and existing[0] != definition:
            raise ValueError('This run database belongs to a different search. Use a new --db path.')
        db.execute('INSERT OR IGNORE INTO settings VALUES (1, ?)', (definition,))
        queue_jobs(db, jobs)


def queue_jobs(db, jobs):
    db.executemany('INSERT OR IGNORE INTO jobs (url, payload) VALUES (?, ?)',
                   ((job.url, json.dumps(asdict(job))) for job in jobs))


def listing_count(db):
    return db.execute('SELECT count(*) FROM listings').fetchone()[0]


def save_listing(db, listing, initial_key, job):
    listing.update(source_query=job.query, source_search_url=job.url)
    key = listing['place_key']
    with db:
        db.execute('INSERT OR IGNORE INTO listings VALUES (?, ?)', (key, json.dumps(listing)))
        db.execute('INSERT OR IGNORE INTO aliases VALUES (?, ?)', (initial_key, key))


def csv_cell(value):
    if value.startswith(('=', '+', '-', '@', '\t', '\r', '\n')):
        return "'" + value
    return value


def export_csv(db, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=RESULT_COLUMNS)
        writer.writeheader()
        for (payload,) in db.execute('SELECT payload FROM listings ORDER BY rowid'):
            listing = json.loads(payload)
            writer.writerow({field: csv_cell(listing[field]) for field in RESULT_COLUMNS})
    temporary.replace(path)


def run_searches(db, options):
    count = listing_count(db)
    if count >= options.limit:
        return 'Target already reached.'
    if not db.execute('SELECT 1 FROM jobs WHERE done = 0').fetchone():
        return 'Search queue exhausted.'
    last_job_id = 0
    with sync_playwright() as playwright:
        launch = {'headless': not options.headed}
        launch.update(browser_launch_options(options.channel))
        with playwright.chromium.launch(**launch) as browser:
            context = browser.new_context(locale='en-US')
            results = context.new_page()
            details = context.new_page()
            for _ in range(options.max_searches):
                row = db.execute('''SELECT rowid, payload FROM jobs WHERE done = 0 AND rowid > ?
                    ORDER BY rowid LIMIT 1''', (last_job_id,)).fetchone()
                if not row:
                    return 'Search queue exhausted for this run.'
                last_job_id, payload = row
                job = Job(**json.loads(payload))
                try:
                    links, capped = collect_links(results, job.url)
                    print(f'{job.query}{" (smaller viewport)" if job.tile else ""}: {len(links)} links', flush=True)
                    if capped or len(links) >= options.split_at:
                        with db:
                            queue_jobs(db, tile_jobs(job))
                    detail_failures = 0
                    last_detail_error = ''
                    for link in links:
                        key = place_key(link)
                        known = db.execute('SELECT 1 FROM listings WHERE place_key = ? UNION ALL '
                                           'SELECT 1 FROM aliases WHERE key = ? LIMIT 1', (key, key)).fetchone()
                        if not known:
                            try:
                                listing = read_listing(details, link)
                            except AccessBlocked:
                                raise
                            except (RuntimeError, PlaywrightError) as error:
                                detail_failures += 1
                                last_detail_error = str(error).splitlines()[0]
                                continue
                            if listing['name']:
                                save_listing(db, listing, key, job)
                            count = listing_count(db)
                            time.sleep(0.5)
                        if count >= options.limit:
                            return 'Target reached.'
                    if detail_failures:
                        raise RuntimeError(f'{detail_failures} listing pages failed. {last_detail_error}')
                    with db:
                        db.execute('UPDATE jobs SET done = 1, last_error = ? WHERE rowid = ?', ('', last_job_id))
                    time.sleep(0.5)
                except AccessBlocked:
                    raise
                except (RuntimeError, PlaywrightError) as error:
                    message = str(error).splitlines()[0]
                    with db:
                        db.execute('UPDATE jobs SET last_error = ? WHERE rowid = ?', (message, last_job_id))
                    print(f'  Pending retry: {message}', file=sys.stderr)
    return 'Search budget reached for this run.'


def get_jobs(args):
    if args.url:
        url = urlsplit(args.url)
        if (url.scheme != 'https' or url.netloc not in {'www.google.com', 'google.com'}
                or not url.path.startswith(('/maps/search/', '/maps/place/'))):
            raise ValueError('Use a full https://www.google.com/maps/search/ or /maps/place/ URL.')
        return [Job('Direct Maps URL', args.url)]
    term, locations = parse_search(args.search)
    jobs = []
    for city in resolve_locations(locations):
        query = f'{term} in {city.name}, {city.state}'
        jobs.append(Job(query, search_url(query), city.latitude, city.longitude))
    return jobs


def main():
    parser = argparse.ArgumentParser(description='Plan city searches and export Maps listings to CSV.')
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--search', help='E.g. "HVAC in North Carolina" or "HVAC in Raleigh, NC; Cary, NC".')
    source.add_argument('--url', help='A full Google Maps search or place URL.')
    parser.add_argument('--plan', action='store_true', help='Print city jobs without opening Maps.')
    parser.add_argument('--limit', type=int, default=100, help='Stop at this many unique listings (default: 100).')
    parser.add_argument('--max-searches', type=int, default=25, help='Maximum search jobs per invocation (default: 25).')
    parser.add_argument('--split-at', type=int, default=105, help='Queue four viewports at this many results (default: 105).')
    parser.add_argument('--db', type=Path, default=Path('runs/listings.sqlite3'))
    parser.add_argument('--output', type=Path, default=Path('runs/listings.csv'))
    parser.add_argument('--channel', choices=['chrome', 'msedge', 'brave'], help='Use an installed Chrome, Edge, or Brave browser.')
    parser.add_argument('--headed', action='store_true', help='Show the browser window.')
    options = parser.parse_args()
    if options.limit < 1 or options.max_searches < 1 or not 1 <= options.split_at <= 120:
        parser.error('--limit and --max-searches must be positive. --split-at must be 1 to 120.')
    if not options.plan and options.db.resolve() == options.output.resolve():
        parser.error('--db and --output must refer to different files.')
    try:
        jobs = get_jobs(options)
    except ValueError as error:
        parser.error(str(error))
    if options.plan:
        print(f'{len(jobs)} initial searches')
        for job in jobs:
            print(f'{job.query} | {job.url}')
        return 0

    options.db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(options.db)) as db:
        try:
            initialize(db, jobs, options.split_at)
        except ValueError as error:
            parser.error(str(error))
        status = 0
        try:
            print(run_searches(db, options))
        except (AccessBlocked, PlaywrightError, FileNotFoundError) as error:
            print(str(error), file=sys.stderr)
            status = 1
        except KeyboardInterrupt:
            print('Interrupted. Saving progress.', file=sys.stderr)
            status = 130
        finally:
            export_csv(db, options.output)
            pending, failed = db.execute('''SELECT count(*), count(nullif(last_error, ''))
                FROM jobs WHERE done = 0''').fetchone()
            print(f'{listing_count(db)} unique listings in {options.output}. '
                  f'{pending} unfinished searches, {failed} with errors.')
        return status or int(failed > 0 and listing_count(db) < options.limit)


if __name__ == '__main__':
    sys.exit(main())
