"""Pulls new runs and walks from Strava (plus any health_runs.json / health_walks.json you upload)\nand merges them into runs.json / walks.json. Existing values are never overwritten; only blanks are filled."""
import json, os, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta

MN = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']
RUN_TYPES = {'Run', 'TrailRun', 'VirtualRun'}
WALK_TYPES = {'Walk', 'Hike'}


def http(url, data=None, token=None):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None)
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def get_token():
    j = http('https://www.strava.com/oauth/token', {
        'client_id': os.environ['STRAVA_CLIENT_ID'],
        'client_secret': os.environ['STRAVA_CLIENT_SECRET'],
        'refresh_token': os.environ['STRAVA_REFRESH_TOKEN'],
        'grant_type': 'refresh_token'})
    return j['access_token']


def make(a, kcal):
    d = a['start_date_local'][:10]
    t = a['start_date_local'][11:16]
    y, m, dd = d.split('-')
    mi = a['distance'] / 1609.344
    mins = a['moving_time'] / 60
    if mi <= 0 or mins <= 0:
        return None
    cad = a.get('average_cadence')
    temp = a.get('average_temp')
    kcal = round(kcal, 1) if kcal else 0
    return {
        'date': d, 'time': t, 'label': f"{MN[int(m)-1]} {dd} '{y[2:]}",
        'duration_min': round(mins, 1), 'active_energy': kcal,
        'intensity': round(kcal / (mins / 60) / 61.2, 3) if kcal else 0,
        'max_hr': round(a['max_heartrate']) if a.get('max_heartrate') else None,
        'avg_hr': round(a['average_heartrate'], 1) if a.get('average_heartrate') else None,
        'distance': round(mi, 3), 'avg_speed': round(mi / (mins / 60), 3), 'pace': round(mins / mi, 2),
        'elevation_asc': round((a.get('total_elevation_gain') or 0) * 3.28084, 1),
        'cadence': round(cad * 2, 1) if cad else None,
        'temp': round(temp * 9 / 5 + 32) if temp is not None else None,
        'humidity': None,
    }


def blank(v):
    return v is None or v == '' or (isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0)


def find(rows, new, used):
    """Best match: same day and same start time, else same day and closest distance (within 0.2 mi)."""
    best, bestd = None, 0.2
    for i, r in enumerate(rows):
        if i in used or r.get('date') != new['date']:
            continue
        if r.get('time') and new.get('time') and r['time'] == new['time']:
            return i
        dd = abs((r.get('distance') or 0) - new['distance'])
        if dd < bestd:
            best, bestd = i, dd
    return best


def merge(path, new_rows):
    """Adds new entries and fills in blanks on existing ones. Never overwrites a value that is already there."""
    rows = json.load(open(path)) if os.path.exists(path) else []
    added = filled = 0
    used = set()
    for n in new_rows:
        i = find(rows, n, used)
        if i is None:
            rows.append(n); used.add(len(rows) - 1); added += 1
            continue
        used.add(i)
        r, changed = rows[i], False
        for k, v in n.items():
            if k in ('date', 'label') or v is None:
                continue
            if k not in r or blank(r.get(k)):
                if not blank(v) or k not in r:
                    r[k] = v; changed = True
        if changed:
            filled += 1
    rows.sort(key=lambda r: (r['date'], r.get('time') or ''))
    if added or filled:
        json.dump(rows, open(path, 'w'), separators=(',', ':'))
    return added, filled, len(rows)


def import_files(folder):
    """One-off imports: health_runs.json / health_walks.json placed in the repository are merged in, then removed."""
    msgs = []
    for src, dst in (('health_runs.json', 'runs.json'), ('health_walks.json', 'walks.json')):
        p = os.path.join(folder, src)
        if os.path.exists(p):
            a, f, n = merge(os.path.join(folder, dst), json.load(open(p)))
            os.remove(p)
            msgs.append(f'{src}: {a} new, {f} filled in (total {n}).')
    return msgs


def fetch(token, days):
    after = int((datetime.utcnow() - timedelta(days=days)).timestamp())
    out, page = [], 1
    while page <= 20:
        j = http(f'https://www.strava.com/api/v3/athlete/activities?per_page=100&page={page}&after={after}', token=token)
        if not j:
            break
        out += j; page += 1
    return out


LAT, LON = 29.6936, -95.1238   # Deer Park, TX


def weather_hours(start, end, get=None):
    """Hourly temp (F) and humidity (%) keyed 'YYYY-MM-DDTHH:00' from Open-Meteo (free, no key)."""
    get = get or (lambda u: json.loads(urllib.request.urlopen(u, timeout=60).read()))
    out = {}
    q = (f'latitude={LAT}&longitude={LON}&hourly=temperature_2m,relative_humidity_2m'
         f'&temperature_unit=fahrenheit&timezone=America%2FChicago')
    today = datetime.now().date()
    cut = today - timedelta(days=6)
    ranges = []
    if start <= cut:
        ranges.append(('https://archive-api.open-meteo.com/v1/archive', start, min(end, cut)))
    if end > cut:
        ranges.append(('https://api.open-meteo.com/v1/forecast', max(start, cut), min(end, today)))
    for base, a, b in ranges:
        try:
            h = get(f'{base}?{q}&start_date={a}&end_date={b}')['hourly']
            for t, tf, rh in zip(h['time'], h['temperature_2m'], h['relative_humidity_2m']):
                if tf is not None:
                    out[t[:13] + ':00'] = (tf, rh)
        except Exception as e:
            print('Weather lookup failed:', e)
    return out


def fill_weather(path, get=None):
    if not os.path.exists(path):
        return 0
    rows = json.load(open(path))
    need = [r for r in rows if not r.get('indoor') and r.get('date') and (blank(r.get('temp')) or blank(r.get('humidity')))]
    if not need:
        return 0
    ds = sorted(datetime.strptime(r['date'], '%Y-%m-%d').date() for r in need)
    wx = weather_hours(ds[0], ds[-1], get)
    n = 0
    for r in need:
        hh, mm = (r.get('time') or '18:00').split(':')[:2]
        mid = datetime.strptime(r['date'], '%Y-%m-%d') + timedelta(hours=int(hh), minutes=int(mm) + (r.get('duration_min') or 0) / 2)
        w = wx.get(mid.strftime('%Y-%m-%dT%H:00'))
        if not w:
            continue
        if blank(r.get('temp')):
            r['temp'] = round(w[0])
        if blank(r.get('humidity')) and w[1] is not None:
            r['humidity'] = round(w[1])
        n += 1
    if n:
        json.dump(rows, open(path, 'w'), separators=(',', ':'))
    return n


def main(fetch_fn=fetch, detail_fn=None, token_fn=get_token, folder='.'):
    for m in import_files(folder):
        print(m)
    days = int(os.environ.get('DAYS') or 30)
    token = token_fn()
    acts = fetch_fn(token, days)
    detail = detail_fn or (lambda t, i: http(f'https://www.strava.com/api/v3/activities/{i}', token=t))
    runs, walks = [], []
    for a in acts:
        st = a.get('sport_type') or a.get('type')
        if st in RUN_TYPES:
            bucket = runs
        elif st in WALK_TYPES and not a.get('trainer'):
            bucket = walks
        else:
            continue
        try:
            kcal = detail(token, a['id']).get('calories')
        except Exception:
            kcal = None
        if not kcal and a.get('kilojoules'):
            kcal = a['kilojoules'] / 4.184
        r = make(a, kcal)
        if r:
            bucket.append(r)
    ra, rf, rn = merge(os.path.join(folder, 'runs.json'), runs)
    wa, wf, wn = merge(os.path.join(folder, 'walks.json'), walks)
    wr = fill_weather(os.path.join(folder, 'runs.json'))
    ww = fill_weather(os.path.join(folder, 'walks.json'))
    print(f'Weather filled in: {wr} runs, {ww} walks.')
    print(f'Strava activities checked: {len(acts)}. Runs: {ra} new, {rf} filled in (total {rn}). Walks: {wa} new, {wf} filled in (total {wn}).')


if __name__ == '__main__':
    main()
