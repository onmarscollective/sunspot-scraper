"""Check the public repository for updates without changing installed files."""

import json
import re
import subprocess
import threading
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
REPOSITORY_URL = 'https://github.com/onmarscollective/sunspot-scraper'
API_URL = 'https://api.github.com/repos/onmarscollective/sunspot-scraper'
CHECK_INTERVAL = 6 * 60 * 60


def installed_commit():
    try:
        # Limit Git's ownership exception to this app directory and these read-only commands.
        git = ['git', '-c', f'safe.directory={ROOT.as_posix()}', '-C', str(ROOT)]
        top = subprocess.run(
            [*git, 'rev-parse', '--show-toplevel'],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
        if Path(top).resolve() != ROOT:
            return None
        commit = subprocess.run(
            [*git, 'rev-parse', 'HEAD'],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
        return commit if re.fullmatch(r'[0-9a-f]{40}', commit) else None
    except (OSError, subprocess.SubprocessError):
        return None


def github_json(url):
    request = Request(url, headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'Sunspot-update-check'})
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def check_for_update():
    installed = installed_commit()
    if not installed:
        return {'status': 'unknown', 'message': 'Installed version could not be identified.'}
    try:
        repo = github_json(API_URL)
        branch = repo['default_branch']
        if not isinstance(branch, str) or not branch:
            raise ValueError('No default branch')
        latest = github_json(f'{API_URL}/branches/{quote(branch, safe="")}')['commit']['sha']
        if not re.fullmatch(r'[0-9a-f]{40}', latest):
            raise ValueError('Invalid commit identifier')
        if latest == installed:
            return {'status': 'current', 'installed': installed}
        comparison = github_json(f'{API_URL}/compare/{installed}...{latest}')
        if comparison['ahead_by'] > 0:
            return {
                'status': 'available', 'installed': installed, 'latest': latest,
                'diverged': comparison['behind_by'] > 0,
                'url': f'{REPOSITORY_URL}/archive/refs/heads/{quote(branch, safe="/")}.zip',
                'repository_url': REPOSITORY_URL,
            }
        return {'status': 'current', 'installed': installed}
    except (HTTPError, URLError, OSError, TimeoutError, ValueError, TypeError, KeyError, IndexError):
        return {'status': 'unavailable', 'message': 'Unable to check for updates.'}


class UpdateChecker:
    def __init__(self):
        self._lock = threading.Lock()
        self._result = {'status': 'checking'}

    def current(self):
        with self._lock:
            return dict(self._result)

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            result = check_for_update()
            with self._lock:
                self._result = result
            threading.Event().wait(CHECK_INTERVAL)
