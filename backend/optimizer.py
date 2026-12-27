"""MILP route optimizer: PuLP + HiGHS, lexicographic Priority/Count variants.

All times are seconds since midnight. points[0] is the start (always mandatory,
visited first); points[1:] are points of interest. With has_finish the last
of them is the finish: it is mandatory, visited last and not ranked. tau is an (n+1)x(n+1) matrix,
tau[i][j] = walking time from point i to point j in seconds, or math.inf if j is
unreachable from i. The model appends its own zero-cost virtual finish node.
"""
import math

import pulp


def _build_model(points, tau, day_start, day_end, has_finish):
    n = len(points) - 1
    FIN = n + 1
    REAL = range(0, n + 1)   # start + points of interest
    POI = range(1, n + 1)    # points of interest only

    prob = pulp.LpProblem('route', pulp.LpMinimize)

    # arcs only where reachable (tau finite); unreachable pairs simply have no variable
    x = {}
    for i in REAL:
        for j in range(1, FIN + 1):
            # with a finish point, it is the one and only way to end the route
            if i == j or (has_finish and (i == n) != (j == FIN)):
                continue
            cost = 0.0 if j == FIN else tau[i][j]
            if math.isfinite(cost):
                x[i, j] = pulp.LpVariable(f'x_{i}_{j}', cat='Binary')

    y = {i: pulp.LpVariable(f'y_{i}', cat='Binary') for i in REAL}
    z = {(i, k): pulp.LpVariable(f'z_{i}_{k}', cat='Binary')
         for i in REAL for k in range(len(points[i]['windows']))}
    t = {i: pulp.LpVariable(f't_{i}', lowBound=0) for i in list(REAL) + [FIN]}

    prob += y[0] == 1  # start is always visited

    def arcs_out(i):
        return [(i, j) for j in range(1, FIN + 1) if (i, j) in x]

    def arcs_in(j):
        return [(i, j) for i in REAL if (i, j) in x]

    prob += pulp.lpSum(x[a] for a in arcs_out(0)) == 1
    prob += pulp.lpSum(x[a] for a in arcs_in(FIN)) == 1

    for k_node in POI:
        prob += pulp.lpSum(x[a] for a in arcs_in(k_node)) == y[k_node]
        prob += pulp.lpSum(x[a] for a in arcs_out(k_node)) == y[k_node]

    durations = [points[i]['duration_sec'] for i in REAL]
    finite_tau = [v for row in tau for v in row if math.isfinite(v)]
    latest_open = max((a for p in points for a, _ in p['windows']), default=0)
    big_m = max(day_end, latest_open) + max(durations, default=0) + (max(finite_tau) if finite_tau else 0) + 1

    # time propagation, also eliminates subtours
    for (i, j) in x:
        cost = 0.0 if j == FIN else tau[i][j]
        prob += t[i] + durations[i] * y[i] + cost - t[j] <= big_m * (1 - x[i, j])

    # Legs that take no time (two places on one spot, no stay) could close into a loop of their
    # own that times alone do not forbid, so the stops joined by them are also numbered
    instant = [(i, j) for i, j in x if j != FIN and durations[i] + tau[i][j] < 1]
    u = {k: pulp.LpVariable(f'u_{k}', lowBound=0, upBound=n) for a in instant for k in a}
    for i, j in instant:
        prob += u[j] >= u[i] + 1 - (n + 1) * (1 - x[i, j])

    # exactly one window chosen if visited, and the visit must fit fully inside it
    for i in REAL:
        windows = points[i]['windows']
        prob += pulp.lpSum(z[i, k] for k in range(len(windows))) == y[i]
        for k, (a, b) in enumerate(windows):
            prob += t[i] >= a - big_m * (1 - z[i, k])
            prob += t[i] + durations[i] <= b + big_m * (1 - z[i, k])

    prob += t[0] >= day_start
    prob += t[FIN] <= day_end

    for i in REAL:
        if points[i].get('mandatory'):
            prob += y[i] == 1

    ranked = range(1, n if has_finish else n + 1)  # the finish has no rank
    n_ranked = len(ranked)
    weight = {i: 2 ** (n_ranked - i) for i in ranked}  # point 1 (top priority) weighs more than all below it combined
    f_hierarchy = pulp.lpSum(weight[i] * y[i] for i in ranked)
    f_count = pulp.lpSum(y[i] for i in ranked)
    f_time = t[FIN] - day_start  # the walk begins at day_start, so this is the time it takes
    f_early = pulp.lpSum(t[i] for i in REAL)

    return prob, x, y, t, f_hierarchy, f_count, f_time, f_early


def _solve(prob, objective, sense, solver):
    prob.setObjective(objective)
    prob.sense = sense
    prob.solve(solver)
    return pulp.LpStatus[prob.status]


# Walks the solved arcs from start to the virtual finish, recording each stop's arrival time
def _extract_route(x, y, t, points):
    n = len(points) - 1
    FIN = n + 1
    order = [0]
    arrivals = {0: pulp.value(t[0])}
    current = 0
    while current != FIN:
        nxt = next(j for (i, j) in x if i == current and pulp.value(x[i, j]) > 0.5)
        if nxt != FIN:
            order.append(nxt)
            arrivals[nxt] = pulp.value(t[nxt])
        current = nxt
    return order, arrivals


# Solves the lexicographic sequence for one variant. Returns a dict with status
# 'optimal' and the route, or status 'infeasible' (mandatory points conflict) -- never raises.
def solve_route(points, tau, day_start, day_end, variant='priority', time_limit_s=30, has_finish=False):
    prob, x, y, t, f_hierarchy, f_count, f_time, f_early = _build_model(points, tau, day_start, day_end, has_finish)
    solver = pulp.getSolver('HiGHS', msg=False, timeLimit=time_limit_s)

    status = _solve(prob, pulp.lpSum([0]), pulp.LpMinimize, solver)  # feasibility check
    if status != 'Optimal':
        return {'status': 'infeasible'}

    if variant == 'priority':
        status = _solve(prob, f_hierarchy, pulp.LpMaximize, solver)
        f_hierarchy_star = round(pulp.value(f_hierarchy))
        prob += f_hierarchy >= f_hierarchy_star
    elif variant == 'count':
        status = _solve(prob, f_count, pulp.LpMaximize, solver)
        f_count_star = round(pulp.value(f_count))
        prob += f_count >= f_count_star
        status = _solve(prob, f_hierarchy, pulp.LpMaximize, solver)
        f_hierarchy_star = round(pulp.value(f_hierarchy))
        prob += f_hierarchy >= f_hierarchy_star
    else:
        raise ValueError(f'unknown variant: {variant}')

    status = _solve(prob, f_time, pulp.LpMinimize, solver)
    if status != 'Optimal':
        return {'status': 'infeasible'}
    # among routes finishing equally early, leave and visit everything as early as possible
    prob += f_time <= pulp.value(f_time) + 0.01
    status = _solve(prob, f_early, pulp.LpMinimize, solver)
    if status != 'Optimal':
        return {'status': 'infeasible'}

    order, arrivals = _extract_route(x, y, t, points)
    return {
        'status': 'optimal',
        'order': order,  # point indices in visiting order, 0 (start) first
        'arrivals': arrivals,  # point index -> arrival time in seconds (departure = arrival + duration_sec)
        'start_time': pulp.value(t[0]),
        'finish_time': pulp.value(t[len(points)]),
        'visited': [i for i in range(1, len(points)) if pulp.value(y[i]) > 0.5],
    }


# Times for a fixed visiting order: each stop as early as its windows allow.
# Returns None if the order no longer fits the windows or the day.
def schedule(points, tau, order, day_start, day_end):
    t, arrivals = day_start, {}
    for pos, i in enumerate(order):
        if pos:
            t += tau[order[pos - 1]][i]
        stay = points[i]['duration_sec']
        starts = [max(t, a) for a, b in points[i]['windows'] if max(t, a) + stay <= b]
        if not starts:
            return None
        arrivals[i] = min(starts)
        t = arrivals[i] + stay
    if t > day_end:
        return None
    return {'status': 'optimal', 'order': order, 'arrivals': arrivals, 'start_time': arrivals[0],
            'finish_time': t, 'visited': [i for i in order if i]}
