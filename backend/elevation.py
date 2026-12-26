"""Elevation lookup with two free no-key sources, disk cache, batching."""
import concurrent.futures
import json
import math
import time

import requests

from backend.paths import CACHE_DIR

CACHE_FILE = CACHE_DIR / 'elevation_cache.json'
HEADERS = {'User-Agent': 'walking-route-planner-coursework/0.1 (DNU, student project)'}
BATCH_SIZE = 100       # points per request
# Sampling grid, about 110 m in Dnipro, close to the 90 m resolution of the source DEM
GRID_LAT = 0.001
GRID_LON = 0.0015
CONNECT_TIMEOUT = 5
READ_TIMEOUT = 25
RETRY_PASSES = 3       # full sweeps over both sources before giving up on a batch
RETRY_DELAY = 5
MINUTE_LIMIT_DELAY = 61  # Open-Meteo's free tier caps requests per minute


class ElevationUnavailable(RuntimeError):
    """Raised when no elevation source answered; caller should fall back to flat terrain."""


def _key(lat, lon):
    # 5 decimals is about 1.1 m, close enough to reuse across nearby queries
    return f'{lat:.5f},{lon:.5f}'


def _load_cache():
    if CACHE_FILE.exists():
        return json.loads(CACHE_FILE.read_text())
    return {}


def _save_cache(cache):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache))


def _fetch_open_meteo(chunk):
    lats = ','.join(f'{lat:.5f}' for lat, _ in chunk)
    lons = ','.join(f'{lon:.5f}' for _, lon in chunk)
    r = requests.get('https://api.open-meteo.com/v1/elevation',
                      params={'latitude': lats, 'longitude': lons}, headers=HEADERS,
                      timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
    if not r.ok:
        # avoid raise_for_status: its message embeds the full query url, which is huge for a 100-point batch
        try:
            reason = r.json()['reason']  # says which limit was hit
        except (ValueError, KeyError):
            reason = r.reason
        raise RuntimeError(f'open-meteo HTTP {r.status_code}: {reason}')
    data = r.json()['elevation']
    if len(data) != len(chunk):
        raise ValueError(f'expected {len(chunk)} elevations, got {len(data)}')
    return [float(v) for v in data]


def _fetch_open_elevation(chunk):
    locations = [{'latitude': lat, 'longitude': lon} for lat, lon in chunk]
    r = requests.post('https://api.open-elevation.com/api/v1/lookup',
                       json={'locations': locations}, headers=HEADERS,
                       timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
    r.raise_for_status()
    results = r.json()['results']
    if len(results) != len(chunk):
        raise ValueError(f'expected {len(chunk)} elevations, got {len(results)}')
    return [float(x['elevation']) for x in results]


# Fetch one batch, trying every source, retrying the full list a few times.
# Looked up fresh on every call (not a module-level list) so tests can patch
# _fetch_open_meteo / _fetch_open_elevation and actually have it take effect.
# One short line per failed attempt (no full request url, which is huge for a 100-point GET batch).
def _fetch_chunk(chunk, verbose, label):
    sources = [('open-meteo', _fetch_open_meteo), ('open-elevation', _fetch_open_elevation)]
    errors = []
    for attempt in range(1, RETRY_PASSES + 1):
        for name, fn in sources:
            try:
                return fn(chunk)
            except Exception as e:
                errors.append(f'pass {attempt} {name}: {e}')
                if verbose:
                    print(f'Elevation {label}: {name} failed: {e}')
        if attempt < RETRY_PASSES:
            # a per-minute limit clears by itself, so wait it out
            limited = any('Minutely' in err for err in errors[-len(sources):])
            if limited and verbose:
                print(f'Elevation {label}: per-minute limit, waiting {MINUTE_LIMIT_DELAY}s ...')
            time.sleep(MINUTE_LIMIT_DELAY if limited else RETRY_DELAY)
    detail = '\n'.join(errors)
    raise ElevationUnavailable(f'no elevation source answered:\n{detail}')


MAX_WORKERS = 8  # concurrent batches; a graph's node count can reach the thousands,
                  # and fetching batches one at a time was the main source of slowness


# Elevation in meters for each (lat, lon), same order as input; uses and updates the disk cache
def elevations_for(coords, use_cache=True, verbose=True):
    cache = _load_cache() if use_cache else {}
    missing = []
    for lat, lon in coords:
        if _key(lat, lon) not in cache:
            missing.append((lat, lon))

    chunks = [missing[i:i + BATCH_SIZE] for i in range(0, len(missing), BATCH_SIZE)]
    n_batches = len(chunks)
    if chunks:
        if verbose:
            print(f'Elevation: fetching {n_batches} batch(es), up to {MAX_WORKERS} at a time ...')
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(MAX_WORKERS, n_batches)) as pool:
            futures = {
                pool.submit(_fetch_chunk, chunk, verbose, f'{i}/{n_batches}'): chunk
                for i, chunk in enumerate(chunks, start=1)
            }
            # one exhausted batch fails the whole call, so cancel the batches not started yet;
            # those already running finish, and every fetched value is still cached
            failure = None
            for fut in concurrent.futures.as_completed(futures):
                if fut.cancelled():
                    continue
                try:
                    values = fut.result()
                except ElevationUnavailable as e:
                    if failure is None:
                        failure = e
                        for other in futures:
                            other.cancel()
                    continue
                for (lat, lon), v in zip(futures[fut], values):
                    cache[_key(lat, lon)] = v

        if use_cache:
            _save_cache(cache)
        if failure:
            raise failure

    return [cache[_key(lat, lon)] for lat, lon in coords]


# Elevation for many nearby nodes: fetch only the corners of the grid cells they fall in,
# then interpolate bilinearly, so heights stay continuous from node to node
def elevations_on_grid(coords, use_cache=True, verbose=True):
    cells = []
    for lat, lon in coords:
        y, x = lat / GRID_LAT, lon / GRID_LON
        i, j = math.floor(y), math.floor(x)
        cells.append((i, j, y - i, x - j))
    corners = sorted({(i + di, j + dj) for i, j, _, _ in cells for di in (0, 1) for dj in (0, 1)})
    values = elevations_for([(i * GRID_LAT, j * GRID_LON) for i, j in corners],
                            use_cache=use_cache, verbose=verbose)
    h = dict(zip(corners, values))
    return [(h[i, j] * (1 - fx) + h[i, j + 1] * fx) * (1 - fy)
            + (h[i + 1, j] * (1 - fx) + h[i + 1, j + 1] * fx) * fy
            for i, j, fy, fx in cells]
