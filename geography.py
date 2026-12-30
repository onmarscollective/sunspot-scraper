import csv
import io
import re
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile


DATA = Path(__file__).resolve().parent / 'data'
PLACE_SUFFIX = re.compile(
    r' (?:city and borough|consolidated government|metropolitan government|urban county|'
    r'unified government|municipality|comunidad|zona urbana|borough|village|town|city|CDP)'
    r'(?: \(balance\))?$'
)

@dataclass(frozen=True)
class City:
    name: str
    state: str
    latitude: float
    longitude: float
    land_area: int


def census_rows(archive_name):
    with ZipFile(DATA / archive_name) as archive, archive.open(archive.namelist()[0]) as table:
        lines = (line.rstrip('\r\n ') for line in io.TextIOWrapper(table, encoding='utf-8-sig'))
        yield from csv.DictReader(lines, delimiter='\t')


def parse_search(search: str) -> tuple[str, list[str]]:
    parts = re.split(r'\s+in\s+', search.strip(), maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2 or not all(part.strip() for part in parts):
        raise ValueError('Use "category in location", such as "HVAC in Raleigh, NC".')
    locations = [value.strip() for value in parts[1].split(';') if value.strip()]
    if not locations:
        raise ValueError('Enter at least one city or state.')
    return parts[0].strip(), locations


def resolve_locations(locations: list[str]) -> list[City]:
    states = {alias.casefold(): row['USPS'] for row in census_rows('census-states.zip')
              for alias in (row['USPS'], row['NAME'])}
    cities = [City(PLACE_SUFFIX.sub('', row['NAME']), row['USPS'], float(row['INTPTLAT']),
                   float(row['INTPTLONG']), int(row['ALAND'])) for row in census_rows('census-places.zip')]
    cities.sort(key=lambda city: (-city.land_area, city.name, city.state))
    resolved = {}
    for location in locations:
        name, comma, state_hint = (part.strip() for part in location.partition(','))
        if comma and state_hint.casefold() not in states:
            raise ValueError(f'Unknown U.S. state {state_hint!r}. Use a name or abbreviation.')
        state = states.get(state_hint.casefold()) if comma else states.get(name.casefold())
        if not comma and state:
            matches = [city for city in cities if city.state == state]
        else:
            matches = [city for city in cities if city.name.casefold() == name.casefold()
                       and (state is None or city.state == state)]
            matching_states = sorted({city.state for city in matches})
            if len(matching_states) > 1:
                examples = ', '.join(f'{name}, {code}' for code in matching_states[:6])
                raise ValueError(f'{name!r} matches multiple states. Specify one, for example {examples}.')
            matches = matches[:1]
        if not matches:
            raise ValueError(f'No cities found for {location!r}. Try a full city and state name.')
        for city in matches:
            resolved.setdefault((city.name.casefold(), city.state), city)
    return list(resolved.values())
