# Google Maps Scraper

A standalone command-line tool that turns a U.S. state, city, or list of cities into Google Maps searches and exports unique business listings to CSV.

The stack is Python 3.11+, Playwright with Chromium, SQLite for run progress, and bundled U.S. Census Gazetteer files for offline city lookup. `data/` contains the 2024 national places and states archives. [U.S. Census Bureau Gazetteer Files](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.2024.html)

## Setup on Windows

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

If Chrome or Edge is already installed, you can skip installing Chromium and pass `--channel chrome` or `--channel msedge` to the scraper.

## Plan a search

Preview the jobs without opening Google Maps.

```powershell
.\.venv\Scripts\python.exe scraper.py --search "HVAC in North Carolina" --plan
.\.venv\Scripts\python.exe scraper.py --search "HVAC in Raleigh, NC; Greensboro, NC" --plan
```

State searches start with places that have larger land areas. Use semicolons between locations and include the state for ambiguous city names. The Gazetteer covers incorporated places and census-designated places.

## Run and resume

```powershell
.\.venv\Scripts\python.exe scraper.py --search "HVAC in North Carolina" --limit 1000 --max-searches 25 --db runs/nc-hvac.sqlite3 --output runs/nc-hvac.csv
```

`--limit` is the target number of unique listings. `--max-searches` is the number of search jobs to attempt per invocation. Rerun the same command with the same SQLite file to resume. You can raise the listing target or search budget between invocations. Use a different `--db` for a different query or split threshold.

A city search that returns at least 105 listing links queues four smaller map views around its city center. Set `--split-at` to adjust that threshold. Search rankings and the viewport influence which businesses Maps shows. Results may include nearby businesses, and the total can fall short of the target. Review the address and source query for geographic fit.

Use `--url` in place of `--search` to process one full Google Maps search or place URL. That mode skips city lookup and geographic splitting. `--headed` makes the browser visible.

The CSV includes the business name, category, address, phone, website, rating, Maps URL, and source search. Fields missing from the page are blank. The CLI exports saved results even if interrupted and reports how many search jobs remain. Browser access blocks stop the run. Transient page errors are recorded for a later run.

Google Maps restricts bulk downloads in its [end user terms](https://www.google.com/help/terms_maps/).

## License and 3A

Sunspot is licensed under the [GNU Affero General Public License, version 3](LICENSE), with the additional attribution and branding terms in [NOTICE.md](NOTICE.md). See [COMMERCIAL.md](COMMERCIAL.md) for separate commercial licensing. The [Anti-Appropriation Arrangements (3A)](3A/README.md) materials are included separately under their own license in [3A/LICENSE](3A/LICENSE).

## Dashboard

Start the local interface with `.\.venv\Scripts\python.exe dashboard.py`, then open http://127.0.0.1:8765. Select a suggested city or state, enter a business type and choose filters. Results are held in memory until the server is stopped and can be downloaded as CSV. The dashboard runs one search at a time. Stop takes effect after the current page finishes.

Ratings and review counts may be unavailable on individual listings. Listings with missing values do not pass a minimum rating or review-count filter. A blank website field means no website was listed on Google Maps. State searches may return nearby businesses outside the state; review the address in the results.
