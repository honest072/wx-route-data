"""지난 METAR 바람 보관(IEM 공개 아카이브) — 활주로 방향 예측·단계 시각 보정 검증용
사용: python -I pipeline/metarhist.py <wxlog 작업폴더> <시작 YYYY-MM-DD> <끝 YYYY-MM-DD>
출력: metarh/YYYYMM.json.gz = {공항IATA: [[UNIX초, 풍향(°, 무풍·변동은 null), 풍속kt, 돌풍kt|null], ...]}  (기존 달 파일과 합침, 지우지 않음)
자료원: Iowa Environmental Mesonet ASOS/METAR 아카이브(전 세계 METAR 수집본)
"""
import sys, os, json, gzip, time, datetime as dt, urllib.request, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wxlog import ICAO
out, s, e = sys.argv[1], sys.argv[2], sys.argv[3]
os.makedirs(os.path.join(out, 'metarh'), exist_ok=True)
S, E = dt.date.fromisoformat(s), dt.date.fromisoformat(e) + dt.timedelta(days=1)
M = collections.defaultdict(lambda: collections.defaultdict(dict))
for iata, icao in ICAO.items():
    u = ('https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=%s&data=drct&data=sknt&data=gust'
         '&year1=%d&month1=%d&day1=%d&year2=%d&month2=%d&day2=%d&tz=Etc/UTC&format=onlycomma&latlon=no&missing=M&trace=T&direct=no&report_type=3&report_type=4'
         % (icao, S.year, S.month, S.day, E.year, E.month, E.day))
    txt = None
    for i in range(4):
        try:
            txt = urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': '7C-Turbulence-metarhist/1.0'}), timeout=180).read().decode(); break
        except Exception as ex: print('retry', icao, ex); time.sleep(10 * (i + 1))
    if not txt: print('실패', icao); continue
    n = 0
    for ln in txt.splitlines()[1:]:
        p = ln.split(',')
        if len(p) < 5: continue
        try: t = int(dt.datetime.strptime(p[1], '%Y-%m-%d %H:%M').replace(tzinfo=dt.timezone.utc).timestamp())
        except Exception: continue
        f = lambda x: None if x in ('M', '', 'T') else float(x)
        d, k, g = f(p[2]), f(p[3]), f(p[4])
        if k is None: continue
        ym = dt.datetime.utcfromtimestamp(t).strftime('%Y%m')
        M[ym][iata][t] = [t, None if (d is None or k == 0) else int(d), int(k), None if g is None else int(g)]; n += 1
    print(iata, icao, n); time.sleep(2)
for ym, D in M.items():
    p = os.path.join(out, 'metarh', ym + '.json.gz')
    old = {}
    try: old = json.load(gzip.open(p, 'rt'))
    except Exception: pass
    for ap, rows in D.items():
        m = {r[0]: r for r in old.get(ap, [])}; m.update(rows); old[ap] = sorted(m.values())
    with gzip.open(p, 'wt') as g: json.dump(old, g, separators=(',', ':'))
    print(ym, {k: len(v) for k, v in old.items()})
