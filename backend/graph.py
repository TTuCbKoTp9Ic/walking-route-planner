"""Pedestrian graph built from Overpass API data, with disk cache."""
import hashlib
import json
import math
import re
import time

import networkx as nx
import requests

from backend.paths import CACHE_DIR

MIRRORS = [
    'https://overpass-api.de/api/interpreter',
    'https://overpass.kumi.systems/api/interpreter',
    'https://overpass.private.coffee/api/interpreter',
    'https://overpass.monicz.dev/api/interpreter',
]
CONNECT_TIMEOUT = 5   # fail fast on a dead mirror
READ_TIMEOUT = 90     # a busy overpass-api.de can queue a request and answer after 40-50s
TIMEOUT = 40          # server-side limit inside the query; a larger one gets refused more often
# A plain requests User-Agent gets 406 from overpass-api.de; identify the client instead
HEADERS = {'User-Agent': 'walking-route-planner-coursework/0.1 (DNU, student project)'}
RETRY_PASSES = 3   # full sweeps over all mirrors before giving up
RETRY_DELAY = 5    # seconds, grows with each sweep
MIN_PART_NODES = 50  # smaller disconnected pieces are ignored
CACHE_LIMIT_MB = 300  # oldest saved maps are deleted beyond this
WALKABLE = 'footway|path|pedestrian|steps|track|living_street|residential|unclassified|service|tertiary|secondary|primary|tertiary_link|secondary_link|primary_link|cycleway|trunk|trunk_link'


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1, a ** 0.5))


# Bounding box around points with a margin in km, degrees approximated for city scale
def bbox_for_points(points, margin_km=0.3):
    lats = [p['lat'] for p in points]
    lons = [p['lon'] for p in points]
    dlat = margin_km / 111.0
    dlon = margin_km / (111.0 * max(0.2, math.cos(math.radians(sum(lats) / len(lats)))))
    return min(lats) - dlat, min(lons) - dlon, max(lats) + dlat, max(lons) + dlon


def overpass_query(south, west, north, east):
    return (
        f'[out:json][timeout:{TIMEOUT}];'
        f'way["highway"~"^({WALKABLE})$"]["foot"!="no"]'
        f'({south},{west},{north},{east});(._;>;);out body qt;'
    )


# The road filter is part of the key, so changing it does not reuse stale downloads
def cache_path(bbox):
    text = overpass_query(*bbox)  # any change to the query makes a new cache file
    key = hashlib.sha1(text.encode()).hexdigest()[:16]
    return CACHE_DIR / f'overpass_{key}.json'


# Keep the most recently used maps within CACHE_LIMIT_MB; the newest always stays
def trim_cache(limit_mb=CACHE_LIMIT_MB):
    files = sorted(CACHE_DIR.glob('overpass_*.json'), key=lambda f: f.stat().st_mtime, reverse=True)
    total = 0
    for i, f in enumerate(files):
        total += f.stat().st_size
        if i and total > limit_mb * 1024 * 1024:
            f.unlink()


# Try each mirror in turn, cache the raw response on first success.
# A response is only trusted if it actually has elements: an overloaded mirror
# can return HTTP 200 with valid-but-empty JSON, which must not be cached as success.
def fetch_overpass_raw(bbox, use_cache=True, verbose=True):
    path = cache_path(bbox)
    if use_cache and path.exists():
        cached = json.loads(path.read_text())
        if cached.get('elements'):
            path.touch()  # mark as recently used
            return cached
        if verbose:
            print('Overpass: cached response was empty, refetching ...')
    query = overpass_query(*bbox)
    errors = []
    for attempt in range(1, RETRY_PASSES + 1):
        for url in MIRRORS:
            try:
                if verbose:
                    print(f'Overpass: trying {url} (pass {attempt}/{RETRY_PASSES}) ...')
                r = requests.post(url, data={'data': query}, headers=HEADERS,
                                   timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
                r.raise_for_status()
                try:
                    data = r.json()
                except ValueError:
                    # a broken mirror answers 200 with an HTML error page
                    found = re.search(r'runtime error:[^<]*', r.text)
                    raise ValueError(found.group(0).strip() if found else 'reply is not JSON')
                # a query cut off on the server side returns partial data with this remark
                if 'runtime error' in data.get('remark', ''):
                    raise ValueError(data['remark'])
                if not data.get('elements'):
                    raise ValueError('empty response: no elements (likely an overloaded mirror)')
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data))
                trim_cache()
                return data
            except Exception as e:
                errors.append(f'pass {attempt} {url}: {e}')
                if verbose:
                    print(f'Overpass: {url} failed: {e}')
        if attempt < RETRY_PASSES:
            if verbose:
                print(f'Overpass: all mirrors failed, retrying in {RETRY_DELAY * attempt}s ...')
            time.sleep(RETRY_DELAY * attempt)
    detail = '\n'.join(errors)
    raise RuntimeError(f'all Overpass mirrors failed:\n{detail}')


# Ways meant for walking; everything else is a road shared with vehicles
FOOT_WAYS = ('footway', 'pedestrian', 'steps', 'path', 'living_street')


# How reluctantly a walker uses a way, following the Ukrainian Traffic Rules: a pavement
# or footpath first, then a cycle path, the shoulder, and the edge of the roadway last.
# Returns a multiplier of the length for route choice, or None where walking is not allowed.
def way_factor(tags):
    highway = tags.get('highway')
    if tags.get('access') in ('private', 'no') and tags.get('foot') not in ('yes', 'designated', 'permissive'):
        return None
    pavement = {tags.get(k) for k in ('sidewalk', 'sidewalk:both', 'sidewalk:left', 'sidewalk:right')}
    if highway in FOOT_WAYS or pavement & {'yes', 'both', 'left', 'right'}:
        return 1.0
    # roads for motor vehicles only: without a pavement they are closed to walkers
    if highway in ('trunk', 'trunk_link') or tags.get('motorroad') == 'yes':
        return None
    if highway == 'cycleway':
        return 1.2
    no_pavement = bool(pavement & {'no', 'none'})
    divided = tags.get('dual_carriageway') == 'yes' or tags.get('oneway') == 'yes'
    if no_pavement and divided and highway in ('primary', 'secondary'):
        return None  # a carriageway beside a median or barrier
    if tags.get('shoulder') in ('yes', 'both', 'left', 'right'):
        return 1.3
    if highway in ('residential', 'service', 'unclassified', 'track'):
        return 1.5  # edge of a quiet road
    if 'separate' in pavement or no_pavement:
        return 3.0  # the pavement is mapped as its own way, or there is none
    return 2.0      # a busy road with nothing known about its pavement


# Tiny disconnected pieces (a fenced yard, a path cut by the box edge) would otherwise
# capture a point's snap and make it look unreachable
def drop_fragments(g):
    parts = list(nx.weakly_connected_components(g))
    if not parts:
        return
    keep = min(MIN_PART_NODES, max(len(p) for p in parts))
    g.remove_nodes_from([n for p in parts if len(p) < keep for n in p])


# Directed graph: node id is the OSM node id, node attrs lat/lon, edge attrs length_m, factor, flat
def build_pedestrian_graph(points, margin_km=0.3, use_cache=True, verbose=True):
    bbox = bbox_for_points(points, margin_km)
    data = fetch_overpass_raw(bbox, use_cache=use_cache, verbose=verbose)
    coords = {el['id']: (el['lat'], el['lon']) for el in data['elements'] if el['type'] == 'node'}

    g = nx.DiGraph()
    for nid, (lat, lon) in coords.items():
        g.add_node(nid, lat=lat, lon=lon)

    for el in data['elements']:
        if el['type'] != 'way':
            continue
        nds = el.get('nodes', [])
        factor = way_factor(el.get('tags', {}))
        if factor is None:
            continue
        tags = el.get('tags', {})
        # the height model describes the ground, not a bridge deck or a tunnel
        flat = tags.get('bridge', 'no') != 'no' or tags.get('tunnel', 'no') != 'no'
        for a, b in zip(nds, nds[1:]):
            if a not in coords or b not in coords:
                continue
            dist_m = haversine_km(*coords[a], *coords[b]) * 1000
            # walkers can use every way in both directions
            if g.has_edge(a, b) and g[a][b]['factor'] <= factor:
                continue
            g.add_edge(a, b, length_m=dist_m, factor=factor, flat=flat)
            g.add_edge(b, a, length_m=dist_m, factor=factor, flat=flat)
    drop_fragments(g)
    return g


# Nearest graph node to a lat/lon, brute force (fine for a city-scale graph)
def nearest_node(g, lat, lon):
    best_id, best_km = None, None
    for nid, attrs in g.nodes(data=True):
        d = haversine_km(lat, lon, attrs['lat'], attrs['lon'])
        if best_km is None or d < best_km:
            best_id, best_km = nid, d
    return best_id, best_km
