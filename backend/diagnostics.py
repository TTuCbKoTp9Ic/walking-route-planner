"""Pre- and post-optimization diagnostics from the report (section 7).

points[0] is the start; points[1:] are points of interest, same dict shape used
by backend.optimizer (duration_sec, windows as (open_sec, close_sec) tuples,
mandatory). tau is the (n+1)x(n+1) seconds matrix from backend.time_matrix.
"""
import math

TOO_SHORT = 'window_shorter_than_stay'
OUTSIDE_WALK_PERIOD = 'window_outside_walk_period'
CANNOT_ARRIVE_BEFORE_CLOSE = 'cannot_arrive_before_close'
UNREACHABLE = 'unreachable'


# One point's windows checked against the three section-7 conditions; a window is
# unsuitable if any reason applies. The point is excluded only if every window is.
def diagnose_point(point, tau_from_start, day_start, day_end, start_duration_sec):
    if not math.isfinite(tau_from_start):
        return {'excluded': True, 'reason': UNREACHABLE, 'windows': []}

    window_reports = []
    any_ok = False
    for k, (a, b) in enumerate(point['windows']):
        reasons = []
        if b - a < point['duration_sec']:
            reasons.append(TOO_SHORT)
        if b <= day_start or a >= day_end:
            reasons.append(OUTSIDE_WALK_PERIOD)
        earliest_arrival = max(day_start + start_duration_sec + tau_from_start, a)
        if earliest_arrival + point['duration_sec'] > b:
            reasons.append(CANNOT_ARRIVE_BEFORE_CLOSE)
        window_reports.append({'window': k, 'ok': not reasons, 'reasons': reasons})
        any_ok = any_ok or not reasons

    return {
        'excluded': not any_ok,
        'reason': None if any_ok else 'all_windows_unsuitable',
        'windows': window_reports,
    }


# Pre-optimization diagnosis for every point of interest (1..n); start (index 0) is not diagnosed.
def diagnose_points(points, tau, day_start, day_end):
    start_duration = points[0]['duration_sec']
    return {
        i: diagnose_point(points[i], tau[0][i], day_start, day_end, start_duration)
        for i in range(1, len(points))
    }


# Points that are individually feasible but absent from the solved route: excluded
# by competition for time with higher-priority points, not by their own windows.
def dropped_by_competition(points, diagnosis, visited):
    n = len(points) - 1
    return [i for i in range(1, n + 1) if not diagnosis[i]['excluded'] and i not in visited]


# Call when solve_route returned infeasible. Separates a mandatory point that was
# never individually feasible (clear single-point cause) from a genuine scheduling
# conflict between mandatory points that are each fine on their own.
def mandatory_conflict_report(points, diagnosis):
    n = len(points) - 1
    mandatory = [i for i in range(1, n + 1) if points[i]['mandatory']]
    individually_bad = [i for i in mandatory if diagnosis[i]['excluded']]
    if individually_bad:
        return {'kind': 'mandatory_individually_infeasible', 'points': individually_bad}
    return {'kind': 'mandatory_joint_conflict', 'points': mandatory}
