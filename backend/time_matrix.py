"""Walking times on the street graph.

Routes are chosen by 'cost' (time weighted by how suitable the way is for walking);
the reported time is the real time along the chosen route. Routes are chosen on
flat-ground times; height is applied afterwards, only to the legs actually used.
"""
import math

import networkx as nx

import backend.elevation as elevation

WALK_SPEED_KMH = 5.0  # flat-ground speed, not user-configurable
MAX_SLOPE = 0.6       # steeper values are height-model noise on very short edges


# Tobler's hiking function, scaled so that flat ground gives the flat speed
def tobler_speed_kmh(slope, flat_speed_kmh=WALK_SPEED_KMH):
    return flat_speed_kmh * math.exp(-3.5 * (abs(slope + 0.05) - 0.05))


# Walking seconds for each node path, uphill and downhill taken into account.
# Raises elevation.ElevationUnavailable if no height service answers.
def path_times(g, paths):
    nodes = list(dict.fromkeys(n for path in paths for n in path))
    heights = dict(zip(nodes, elevation.elevations_on_grid(
        [(g.nodes[n]['lat'], g.nodes[n]['lon']) for n in nodes], verbose=False)))
    times = []
    for path in paths:
        total = 0.0
        for a, b in zip(path, path[1:]):
            edge = g[a][b]
            length = edge['length_m']
            slope = 0.0
            if not edge.get('flat') and length > 0:
                slope = max(-MAX_SLOPE, min(MAX_SLOPE, (heights[b] - heights[a]) / length))
            total += length / (tobler_speed_kmh(slope) / 3.6)
        times.append(total)
    return times


# Sets time_s from the edge length, and cost for choosing routes
def add_edge_times(g, speed_kmh=WALK_SPEED_KMH):
    for _, _, data in g.edges(data=True):
        data['time_s'] = data['length_m'] / (speed_kmh * 1000 / 3600)
        data['cost'] = data['time_s'] * data.get('factor', 1.0)


# Time matrix in seconds between node_ids, along the cheapest route; math.inf if unreachable
def build_time_matrix(g, node_ids):
    n = len(node_ids)
    matrix = [[0.0] * n for _ in range(n)]
    for i, src in enumerate(node_ids):
        before, _ = nx.dijkstra_predecessor_and_distance(g, src, weight='cost')
        for j, dst in enumerate(node_ids):
            if i == j:
                continue
            if dst not in before:
                matrix[i][j] = math.inf
                continue
            node, total = dst, 0.0
            while node != src:  # walk the route back, adding real walking time
                prev = before[node][0]
                total += g[prev][node]['time_s']
                node = prev
            matrix[i][j] = total
    return matrix
