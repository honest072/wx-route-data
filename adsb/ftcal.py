"""그날 예상 바람으로 계산한 비행 시간 ↔ 실제 비행 시간(ADS-B) → 노선·방향별 보정값 (phacc.py, pack.py 다음에 실행)
사용: python3 -I ftcal.py            (phev/*.json.gz 편별 기록 + hist/<발표시각>/r/<노선>.json 과거 예상 바람 + prev/ftpairs.json.gz 이전 누적분)
산출
- ftpairs.json.gz : 편별 [노선, 이륙 시각, 실제(분), 계산(분), 순항 고도] 누적(이번 IATA 시즌, 최근 120일)
- ftc.json        : 노선·방향별 보정값 k = 중앙값(실제 − 계산), 표본 수 n, 보정 후 절대오차 중앙값 mad (n 8편 이상만)
- app.json 이 있으면 'FTC' 항목으로 같은 표를 넣음(앱이 읽는 값)
계산식(앱과 같아야 함 — 바꾸면 앱의 ft62 도 함께 바꿀 것)
- 상승: 10,000ft까지 6.5분, 이후 1,500ft/분 · 강하: 순항 고도에서 1,200ft/분, 10,000ft부터 12분
- 속도: 상승 190/250/285kt(표시속도), 강하 165/240/275kt, 10,000ft 이상은 마하 0.78 상한 · 순항 마하 0.78(그 고도 기온)
- 대지속도 = sqrt(속도² − 측풍²) + 경로 방향 바람 성분, 경로는 계산 지점(pipeline/routes.json과 같은 점)을 잇는 선
- 바람은 이륙 시각 기준으로 예보 단계 사이를 시간 보간. 이륙 9시간 전까지 발표된 가장 최근 회차를 씀(승무원이 실제로 받았을 자료)
기준: B737 계열, 실제 비행 시간이 그 노선 중앙값의 0.75~1.35배인 편만(회항·자료 이음 오류 제외)
"""
import json, gzip, glob, os, math, statistics, collections, datetime as dt, time, sys

KST = dt.timezone(dt.timedelta(hours=9))


def last_sun(y, m):
    x = dt.date(y, m, 31)
    return x - dt.timedelta(days=(x.weekday() + 1) % 7)


def season_of(d):
    """IATA 시즌 (시작일, 끝일) — phacc.py와 같은 기준"""
    s, w = last_sun(d.year, 3), last_sun(d.year, 10)
    if d >= w: return w, last_sun(d.year + 1, 3) - dt.timedelta(days=1)
    if d >= s: return s, w - dt.timedelta(days=1)
    return last_sun(d.year - 1, 10), s - dt.timedelta(days=1)

T737 = {'B738', 'B38M', 'B737', 'B739', 'B39M', 'B37M'}
C10, ROC, ROD, TEN = 6.5, 1500.0, 1200.0, 12.0


def gc(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 3440.065 * math.asin(min(1, math.sqrt(h)))


def brg(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    return math.atan2(math.sin(lo2 - lo1) * math.cos(la2), math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1))


def sigma(h):
    m = h * 0.3048
    if m < 11000: return ((288.15 - 0.0065 * m) / 288.15) ** 4.2559
    return 0.2971 * math.exp(-(m - 11000) / 6341.6)


def tas(h, T, ph):
    mach = 0.78 * 38.967 * math.sqrt(max(180, T + 273.15))
    ias = (190 if ph == 'c' else 165) if h < 3000 else (250 if ph == 'c' else 240) if h < 10000 else (285 if ph == 'c' else 275)
    v = ias / math.sqrt(sigma(h))
    return min(v, mach) if h >= 10000 else v


class Wx:
    def __init__(s, R, t):
        s.R, s.P, s.cum = R, R['p'], [0]
        for i in range(1, len(s.P)): s.cum.append(s.cum[-1] + gc(s.P[i - 1], s.P[i]))
        s.tot = s.cum[-1]; st = R['steps']; f = (t - R['run']) / 3600
        s.ok = st[0] <= f <= st[-1] and len(s.P) >= 2
        i = max([j for j in range(len(st)) if st[j] <= f] or [0]); s.i = min(i, len(st) - 2)
        s.w = (f - st[s.i]) / (st[s.i + 1] - st[s.i]) if s.ok else 0
        s.L = [j for j, l in enumerate(R['lev']) if l <= 850]

    def at(s, d, hft):
        d = max(0, min(s.tot, d)); k = min(max(j for j in range(len(s.cum)) if s.cum[j] <= d), len(s.P) - 2)
        fr = (d - s.cum[k]) / max(1e-6, s.cum[k + 1] - s.cum[k]); m = s.R['m']; pts = []
        for pi in (k, k + 1):
            tt = []
            for si in (s.i, s.i + 1):
                L = sorted(((m['gh'][si][pi][j] * 3.28084, m['ws'][si][pi][j] / 10, m['wd'][si][pi][j], m['t'][si][pi][j] / 10) for j in s.L))
                h = max(L[0][0], min(L[-1][0], hft)); a = min(max(q for q in range(len(L)) if L[q][0] <= h), len(L) - 2)
                g = (h - L[a][0]) / ((L[a + 1][0] - L[a][0]) or 1)
                u = lambda q: -L[q][1] * math.sin(math.radians(L[q][2])); v = lambda q: -L[q][1] * math.cos(math.radians(L[q][2]))
                sc = 1.0 if hft >= L[0][0] else max(0.5, hft / L[0][0] * 0.5 + 0.5)
                tt.append(((u(a) + (u(a + 1) - u(a)) * g) * sc, (v(a) + (v(a + 1) - v(a)) * g) * sc, L[a][3] + (L[a + 1][3] - L[a][3]) * g))
            pts.append(tuple(tt[0][q] + (tt[1][q] - tt[0][q]) * s.w for q in range(3)))
        u, v, T = (pts[0][q] + (pts[1][q] - pts[0][q]) * fr for q in range(3))
        tr = brg(s.P[k], s.P[k + 1])
        return u * math.sin(tr) + v * math.cos(tr), u * math.cos(tr) - v * math.sin(tr), T

    def gs(s, d, h, ph):
        tail, xw, T = s.at(d, h); v = tas(h, T, ph)
        return max(120, math.sqrt(max(1, v * v - xw * xw)) + tail)


def calc(R, t, fl):
    W = Wx(R, t)
    if not W.ok: return None
    H = fl * 100.0; toc = C10 + max(0, H - 10000) / ROC; tod = TEN + max(0, H - 10000) / ROD; dtm = 0.25
    d = tm = 0
    while tm < toc:
        h = 10000 * tm / C10 if tm < C10 else 10000 + (H - 10000) * (tm - C10) / max(.1, toc - C10)
        d += W.gs(d, h, 'c') * dtm / 60; tm += dtm
    dc = d; d = W.tot; tm = 0
    while tm < tod:
        h = 10000 * tm / TEN if tm < TEN else 10000 + (H - 10000) * (tm - TEN) / max(.1, tod - TEN)
        d -= W.gs(d, h, 'd') * dtm / 60; tm += dtm
    dd = d
    if dd <= dc: return (toc + tod) * W.tot / max(1, dc + (W.tot - dd))
    tcr, x = 0, dc
    while x < dd:
        st = min(5, dd - x); tcr += st / W.gs(x + st / 2, H, 'k') * 60; x += st
    return toc + tcr + tod


def main(hist='hist'):
    runs = sorted(d for d in os.listdir(hist) if d.isdigit() and len(d) == 10) if os.path.isdir(hist) else []
    rts = {d: int(dt.datetime.strptime(d, '%Y%m%d%H').replace(tzinfo=dt.timezone.utc).timestamp()) for d in runs}
    cache = {}

    def load(run, key):
        if (run, key) not in cache:
            a, b = key.split('-'); R = None
            p = f'{hist}/{run}/r/{key}.json'; q = f'{hist}/{run}/r/{b}-{a}.json'
            try:
                if os.path.exists(p): R = json.load(open(p))
                elif os.path.exists(q):
                    R0 = json.load(open(q)); R = dict(R0); R['p'] = R0['p'][::-1]; R['m'] = {k: [stp[::-1] for stp in v] for k, v in R0['m'].items()}
            except Exception: R = None
            cache[(run, key)] = R
        return cache[(run, key)]
    store = {}
    try:
        for r in json.load(gzip.open('prev/ftpairs.json.gz', 'rt', encoding='utf-8')): store[(r[0], r[1])] = r
    except Exception: pass
    n0 = len(store); new = 0
    for f in sorted(glob.glob('phev/*.json.gz'))[-3:]:
        try: F = json.load(gzip.open(f, 'rt', encoding='utf-8'))
        except Exception: continue
        for e in F:
            if not e.get('tt') or not e.get('tl') or e.get('ty') not in T737 or not e.get('fl') or (e['k'], e['tt']) in store: continue
            act = (e['tl'] - e['tt']) / 60
            if not 20 < act < 600: continue
            run = [r for r in runs if rts[r] + 9 * 3600 <= e['tt'] <= rts[r] + 30 * 3600]
            if not run: continue
            R = load(run[-1], e['k'])
            if R is None: continue
            try: c = calc(R, e['tt'], e['fl'])
            except Exception: c = None
            if c: store[(e['k'], e['tt'])] = [e['k'], e['tt'], round(act, 1), round(c, 1), e['fl']]; new += 1
    today = dt.datetime.now(KST).date(); s0 = season_of(today)[0]
    lo = max(time.mktime(s0.timetuple()), time.time() - 120 * 86400)
    rows = [r for r in store.values() if r[1] >= lo]
    with gzip.open('ftpairs.json.gz', 'wt', encoding='utf-8') as g: json.dump(sorted(rows, key=lambda r: r[1]), g, separators=(',', ':'))
    by = collections.defaultdict(list)
    for r in rows: by[r[0]].append(r)
    tab = {}
    for k, v in sorted(by.items()):
        med = statistics.median(r[2] for r in v); v = [r for r in v if 0.75 <= r[2] / med <= 1.35]
        if len(v) < 8: continue
        kk = statistics.median(r[2] - r[3] for r in v)
        tab[k] = {'k': round(kk, 1), 'n': len(v), 'mad': round(statistics.median(abs(r[2] - r[3] - kk) for r in v), 1)}
    out = {'v': 1, 'made': int(time.time()), 'season': s0.isoformat(), 'days': len({r[1] // 86400 for r in rows}), 'n': len(rows), 'tab': tab,
           'note': '공개 ADS-B 항적(adsb.lol, ODbL) 실제 비행 시간 − 예상 바람으로 계산한 비행 시간, 노선·방향별 중앙값(분)'}
    json.dump(out, open('ftc.json', 'w'), ensure_ascii=False, separators=(',', ':'))
    try:
        A = json.load(open('app.json', encoding='utf-8')); A['FTC'] = tab; json.dump(A, open('app.json', 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    except Exception: pass
    print(f'ftcal: 이전 {n0}편 + 이번 {new}편 → 시즌 {len(rows)}편, 보정값 {len(tab)}개 노선')


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'hist')
