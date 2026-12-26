import math
from typing import Literal

import networkx as nx
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import backend.diagnostics as diagnostics_mod
import backend.elevation as elevation_mod
import backend.graph as graph_mod
import backend.optimizer as optimizer_mod
import backend.time_matrix as time_matrix_mod
from backend.paths import APP_DIR

MAX_KM_FROM_START = 50

app = FastAPI(title='Walking Route Planner')
app.mount('/static', StaticFiles(directory=APP_DIR / 'static'), name='static')


# Disable browser caching so edited files load on refresh
@app.middleware('http')
async def no_cache(request, call_next):
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-cache'
    return response


@app.get('/api/ping')
def ping():
    return {'status': 'ok'}


class WindowIn(BaseModel):
    open: str
    close: str


class PointIn(BaseModel):
    name: str
    lat: float
    lon: float
    windows: list[WindowIn]
    duration: float  # minutes
    mandatory: bool


class SettingsIn(BaseModel):
    start: str
    end: str


class PlanRequest(BaseModel):
    settings: SettingsIn
    points: list[PointIn]
    variant: Literal['priority', 'count'] = 'priority'
    has_finish: bool = False  # the last point is the finish


def _hhmm_to_sec(hhmm):
    h, m = hhmm.split(':')
    return int(h) * 3600 + int(m) * 60


def _sec_to_hhmm(sec):
    sec = int(round(sec))
    return f'{sec // 3600:02d}:{(sec % 3600) // 60:02d}'


# windows with close <= open are silently dropped, same rule the frontend already applies
def _valid_windows(windows):
    if not windows:
        return [(0, 24 * 3600)]  # no hours given: open round the clock
    out = []
    for w in windows:
        a, b = _hhmm_to_sec(w.open), _hhmm_to_sec(w.close)
        if b > a:
            out.append((a, b))
    return out


class _MandatoryConflict(Exception):
    def __init__(self, index):
        self.index = index


# The first margin is wide enough to include a nearby bridge. The second is used only
# when some point is still unreachable from the start.
MARGIN_STEPS_KM = [1.5, 4.0]


def _build_graph_and_matrix(survivors, verbose=False):
    best = None
    for margin_km in MARGIN_STEPS_KM:
        try:
            g = graph_mod.build_pedestrian_graph(survivors, margin_km=margin_km, verbose=verbose)
        except RuntimeError:
            if best is None:
                raise  # a wider box is a bigger download, so trying it would not help
            break
        node_ids = [graph_mod.nearest_node(g, p['lat'], p['lon'])[0] for p in survivors]
        time_matrix_mod.add_edge_times(g)
        tau_full = time_matrix_mod.build_time_matrix(g, node_ids)
        best = (g, node_ids, tau_full)
        if all(math.isfinite(tau_full[0][i]) for i in range(1, len(survivors))):
            break
    return best


# Replaces the flat-ground times of the legs in the route with height-adjusted ones.
# If the slower route no longer fits, plans again with what is now known; each round
# measures new legs only, so it ends. Returns (result, tau, heights_used).
def _apply_heights(g, node_ids, points, tau, result, day_start, day_end, variant, has_finish):
    flat_result, flat_tau = result, [row[:] for row in tau]
    measured = set()
    while result['status'] == 'optimal':
        legs = [leg for leg in zip(result['order'], result['order'][1:]) if leg not in measured]
        if not legs:
            break
        paths = [nx.shortest_path(g, node_ids[a], node_ids[b], weight='cost') for a, b in legs]
        try:
            seconds = time_matrix_mod.path_times(g, paths)
        except elevation_mod.ElevationUnavailable:
            return flat_result, flat_tau, False
        for (a, b), s in zip(legs, seconds):
            tau[a][b] = s
        measured.update(legs)
        fitted = optimizer_mod.schedule(points, tau, result['order'], day_start, day_end)
        result = fitted or optimizer_mod.solve_route(points, tau, day_start, day_end, variant=variant,
                                                     has_finish=has_finish)
        if fitted:
            break
    return result, tau, True


# One lat/lon path (as [lat, lon] pairs) and its length in km per consecutive pair
def _route_paths(g, node_ids, order):
    paths, lengths = [None], [None]
    for a, b in zip(order, order[1:]):
        node_path = nx.shortest_path(g, node_ids[a], node_ids[b], weight='cost')
        paths.append([[g.nodes[n]['lat'], g.nodes[n]['lon']] for n in node_path])
        lengths.append(sum(g[u][v]['length_m'] for u, v in zip(node_path, node_path[1:])) / 1000)
    return paths, lengths


@app.post('/api/plan')
def plan(req: PlanRequest):
    if not req.points:
        return {'status': 'error', 'message': 'no points given'}

    day_start, day_end = _hhmm_to_sec(req.settings.start), _hhmm_to_sec(req.settings.end)
    start = req.points[0]
    raw = [{'orig_index': 0, 'name': start.name, 'lat': start.lat, 'lon': start.lon,
            'windows': _valid_windows(start.windows), 'duration_sec': start.duration * 60,
            'mandatory': True}]
    for i, p in enumerate(req.points[1:], start=1):
        raw.append({'orig_index': i, 'name': p.name, 'lat': p.lat, 'lon': p.lon,
                     'windows': _valid_windows(p.windows), 'duration_sec': p.duration * 60,
                     'mandatory': p.mandatory})
    has_finish = req.has_finish and len(raw) > 1
    if has_finish:
        raw[-1]['mandatory'] = True

    excluded = []

    def exclude(p, reason):
        excluded.append({'index': p['orig_index'], 'name': p['name'], 'reason': reason})
        if p['mandatory']:
            raise _MandatoryConflict(p['orig_index'])

    try:
        # pass 1: cheap checks that don't need the street graph
        survivors = [raw[0]]
        for p in raw[1:]:
            if graph_mod.haversine_km(raw[0]['lat'], raw[0]['lon'], p['lat'], p['lon']) > MAX_KM_FROM_START:
                exclude(p, 'beyond_50km')
                continue
            if not p['windows']:
                exclude(p, 'no_valid_windows')
                continue
            survivors.append(p)

        try:
            g, node_ids, tau_full = _build_graph_and_matrix(survivors, verbose=False)
        except RuntimeError as e:
            return {'status': 'error', 'message': f'street network unavailable: {e}'}

        # pass 2: per-window diagnosis now that travel times are known
        diagnosis = diagnostics_mod.diagnose_points(survivors, tau_full, day_start, day_end)
        keep_local = [0]
        for i in range(1, len(survivors)):
            if diagnosis[i]['excluded']:
                reason = diagnosis[i]['reason']
                # tell "never open long enough" apart from "already closed by then"
                windows = diagnosis[i]['windows']  # empty when there is no way to the point
                if windows and all(diagnostics_mod.TOO_SHORT in w['reasons'] for w in windows):
                    reason = diagnostics_mod.TOO_SHORT
                exclude(survivors[i], reason)
            else:
                keep_local.append(i)
    except _MandatoryConflict as e:
        return {'status': 'infeasible',
                'conflict': {'kind': 'mandatory_individually_infeasible', 'points': [e.index]},
                'excluded': excluded}

    opt_points = [survivors[i] for i in keep_local]
    opt_node_ids = [node_ids[i] for i in keep_local]
    opt_tau = [[tau_full[a][b] for b in keep_local] for a in keep_local]

    # an excluded finish never gets here: it is mandatory, so it raised a conflict above
    result = optimizer_mod.solve_route(opt_points, opt_tau, day_start, day_end, variant=req.variant,
                                       has_finish=has_finish)
    result, opt_tau, heights_used = _apply_heights(g, opt_node_ids, opt_points, opt_tau, result,
                                                   day_start, day_end, req.variant, has_finish)

    if result['status'] != 'optimal':
        # every surviving point was individually feasible, so an infeasible solve here
        # is a genuine scheduling conflict between mandatory points, not a single bad one
        mandatory_local = [k for k in range(1, len(opt_points)) if opt_points[k]['mandatory']]
        conflict = {'kind': 'mandatory_joint_conflict',
                    'points': [opt_points[k]['orig_index'] for k in mandatory_local]}
        return {'status': 'infeasible', 'conflict': conflict, 'excluded': excluded}

    dropped = [{'index': opt_points[k]['orig_index'], 'name': opt_points[k]['name'], 'reason': 'time_competition'}
               for k in range(1, len(opt_points)) if k not in result['visited']]

    paths, lengths = _route_paths(g, opt_node_ids, result['order'])
    route = []
    for pos, local_i in enumerate(result['order']):
        p = opt_points[local_i]
        arrival = result['arrivals'][local_i]
        walk_end = None
        if pos:
            prev = result['order'][pos - 1]
            left = result['arrivals'][prev] + opt_points[prev]['duration_sec']
            walk_end = _sec_to_hhmm(left + opt_tau[prev][local_i])
        route.append({
            'index': p['orig_index'], 'name': p['name'], 'lat': p['lat'], 'lon': p['lon'],
            'arrival': _sec_to_hhmm(arrival), 'departure': _sec_to_hhmm(arrival + p['duration_sec']),
            'path_from_previous': paths[pos],
            'walk_km': lengths[pos],
            'walk_end': walk_end,  # when the walk from the previous stop ends; waiting may follow
        })

    return {
        'status': 'optimal',
        'variant': req.variant,
        'heights_used': heights_used,
        'route': route,
        'finish': _sec_to_hhmm(result['finish_time']),
        'excluded': excluded,
        'dropped': dropped,
    }


@app.get('/')
def index():
    return FileResponse(APP_DIR / 'static' / 'index.html')
