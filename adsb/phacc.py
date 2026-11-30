"""편별 단계 시각 누적 아카이브 + 시즌 누적 통계 (tod2.py 다음에 실행)
사용: python3 -I phacc.py            (prev/phev/*.json.gz 이전 누적분 + phev_new.json 이번 수집분)
산출
- phev/YYYYMM.json.gz : 편별 기록 누적(월별 묶음, 지우지 않음 — 지난 하계·동계를 다음 시즌 기준값으로 씀)
- pfx2.json, pfa2.json : 앱 형식 단계 시각(노선·방향별, 공항 묶음) — 14일이 아니라 '시즌 누적' 기준으로 덮어씀
- pfr.json            : 도착 활주로 방향별 TOD·강하 10,000ft→착륙 시간(노선별·공항별)
- phstat.json         : 노선별 표본 수·기준 기간·출처(이번 시즌/지난 같은 시즌) 요약
기준
- 이번 IATA 시즌(3월·10월 마지막 일요일 시작) 기록을 씀. 표본이 30편 이상이면 최근 42일만(관제 절차 변화 반영), 모자라면 시즌 시작까지
- 이번 시즌 표본이 5편 미만이면 '지난 같은 시즌'(예: 2027 하계 초반 → 2026 하계) 기록으로 대신함 = 하계 첫날 기준값
- 노선 값은 737 우선, 5편 미만이면 전 기종 포함(기존과 같음)
"""
import json, gzip, glob, os, sys, math, statistics, collections, datetime as dt

T737 = {'B738', 'B38M', 'B737', 'B739', 'B39M', 'B37M'}
LIM = {'c10': (1.5, 15), 'toc': (5, 45), 'toc35': (5, 45), 'tod': (10, 70), 'tod35': (10, 70), 'ten': (5, 30), 'fds': (10, 60), 'f25': (10, 60)}
KST = dt.timezone(dt.timedelta(hours=9))


def last_sun(y, m):
    x = dt.date(y, m, 31)
    return x - dt.timedelta(days=(x.weekday() + 1) % 7)


def season_of(d):
    """(시작일, 끝일, 'S'|'W')"""
    s, w = last_sun(d.year, 3), last_sun(d.year, 10)
    if d >= w: return w, last_sun(d.year + 1, 3) - dt.timedelta(days=1), 'W'
    if d >= s: return s, w - dt.timedelta(days=1), 'S'
    return last_sun(d.year - 1, 10), s - dt.timedelta(days=1), 'W'


def prev_same(d):
    s, e, k = season_of(d)
    ps = s.replace(year=s.year - 1)
    return season_of(ps if k == 'S' else last_sun(s.year - 1, 10))


def day(r): return dt.datetime.fromtimestamp(r.get('tl') or r.get('tt') or r['t0'], KST).date()


# ── 합치기 ──
store = {}
for f in sorted(glob.glob('prev/phev/*.json.gz')):
    try:
        for r in json.load(gzip.open(f, 'rt', encoding='utf-8')): store[(r['ic'], r['t0'] // 600)] = r
    except Exception as e: print('이전 누적 읽기 실패', f, e)
n0 = len(store)
try: new = json.load(open('phev_new.json'))
except Exception: new = []
for r in new: store[(r['ic'], r['t0'] // 600)] = r
print(f'phev: 이전 {n0}편 + 이번 {len(new)}편 → 누적 {len(store)}편')
os.makedirs('phev', exist_ok=True)
bym = collections.defaultdict(list)
for r in store.values(): bym[day(r).strftime('%Y%m')].append(r)
for ym, L in bym.items():
    L.sort(key=lambda r: r['t0'])
    with gzip.open(f'phev/{ym}.json.gz', 'wt', encoding='utf-8') as g: json.dump(L, g, separators=(',', ':'))

# ── 시즌 기준 고르기 ──
today = dt.datetime.now(KST).date()
s0, s1, sk = season_of(today)
p0, p1, _ = prev_same(today)
ALL = list(store.values())
cur = [r for r in ALL if s0 <= day(r) <= today]
prv = [r for r in ALL if p0 <= day(r) <= p1]
recent = today - dt.timedelta(days=42)


def q(v):
    v = sorted(v); n = len(v)
    if not n: return None
    h = 1.96 * math.sqrt(n) / 2; j = max(0, int(math.floor(n / 2 - h)) - 1); k = min(n - 1, int(math.ceil(n / 2 + h)) - 1)
    return (n, round(statistics.median(v), 1), round(v[n // 4], 1), round(v[(3 * n) // 4], 1), round(v[j], 1), round(v[k], 1))


def vals(rs, m, f=None):
    lo, hi = LIM[m]; base = 'tod' if m == 'tod35' else 'toc' if m == 'toc35' else m
    out = []
    for r in rs:
        x = r.get(base)
        if x is None: continue
        if f: x = f(r, x)
        if lo <= x <= hi: out.append(x)
    return out


def choose(rs_cur, rs_prv, m, f=None, need=5):
    """이번 시즌(최근 42일 우선) → 모자라면 시즌 전체 → 그래도 모자라면 지난 같은 시즌. 737 우선, 모자라면 전 기종"""
    for label, rs in (('cur', rs_cur), ('prev', rs_prv)):
        for grp in ('737', 'all'):
            pool = [r for r in rs if grp == 'all' or r.get('ty') in T737]
            rc = [r for r in pool if day(r) >= recent] if label == 'cur' else pool
            v = vals(rc, m, f)
            if label == 'cur' and len(v) >= 30: return q(v), label, '42d'
            v = vals(pool, m, f)
            if len(v) >= need: return q(v), label, 'season'
    return None, None, None


byk_c = collections.defaultdict(list); byk_p = collections.defaultdict(list)
for r in cur: byk_c[r['k']].append(r)
for r in prv: byk_p[r['k']].append(r)
pfx, stat = {}, {}
for key in sorted(set(byk_c) | set(byk_p)):
    o, st = {}, {}
    t, src, w = choose(byk_c[key], byk_p[key], 'tod')
    if t: o.update(tod=t[1], p25=t[2], p75=t[3], n=t[0], tci=[t[4], t[5]]); st['tod'] = [t[0], src, w]
    e, src, w = choose(byk_c[key], byk_p[key], 'ten')
    if e: o.update(ten=e[1], e25=e[2], e75=e[3], eci=[e[4], e[5]]); st['ten'] = [e[0], src, w]
    x, src, w = choose(byk_c[key], byk_p[key], 'fds')
    if x:
        o.update(fds=x[1], d25=x[2], d75=x[3], dn=x[0], dci=[x[4], x[5]]); st['fds'] = [x[0], src, w]
        hs = [r['fdh'] for r in (byk_c[key] if src == 'cur' else byk_p[key]) if r.get('fdh')]
        if hs: o['fdh'] = int(statistics.median(hs))   # 최종 강하 시작 고도(FL) 중앙값 — 중간 고도 수평 비행 표현용
    c, src, w = choose(byk_c[key], byk_p[key], 'c10', need=3)
    if c: o.update(c10=c[1], c25=c[2], c75=c[3], cn=c[0], cci=[c[4], c[5]]); st['c10'] = [c[0], src, w]
    k, src, w = choose(byk_c[key], byk_p[key], 'toc', need=3)
    if k: o.update(toc=k[1], kn=k[0], kci=[k[4], k[5]]); st['toc'] = [k[0], src, w]
    if o: pfx[key] = o; stat[key] = st

# 공항 묶음(상승: 출발 공항, 강하: 도착 공항) — FL350 기준 정규화
bya_c = collections.defaultdict(list); bya_p = collections.defaultdict(list)
for rs, D in ((cur, bya_c), (prv, bya_p)):
    for r in rs:
        o, d = r['k'].split('-')
        D['dep:' + o].append(r); D['arr:' + d].append(r)
nd = lambda r, x: x - (r['fl'] * 100 - 35000) / 1200
nc = lambda r, x: x - (r['fl'] * 100 - 35000) / 1500
pfa = {}
for key in sorted(set(bya_c) | set(bya_p)):
    o = {}
    if key.startswith('dep:'):
        c, _, _ = choose(bya_c[key], bya_p[key], 'c10'); k, _, _ = choose(bya_c[key], bya_p[key], 'toc35', nc)
        if c: o.update(c10=c[1], c25=c[2], c75=c[3], cn=c[0], cci=[c[4], c[5]])
        if k: o.update(toc35=k[1], kn=k[0], kci=[k[4], k[5]])
    else:
        t, _, _ = choose(bya_c[key], bya_p[key], 'tod35', nd); e, _, _ = choose(bya_c[key], bya_p[key], 'ten')
        if t: o.update(tod35=t[1], p25=round(t[2] - t[1], 1), p75=round(t[3] - t[1], 1), n=t[0], tci=[round(t[4] - t[1], 1), round(t[5] - t[1], 1)])
        if e: o.update(ten=e[1], e25=e[2], e75=e[3], eci=[e[4], e[5]])
        x, _, _ = choose(bya_c[key], bya_p[key], 'fds')
        if x: o.update(fds=x[1], d25=x[2], d75=x[3], dn=x[0], dci=[x[4], x[5]])
    if o: pfa[key] = o
json.dump(pfx, open('pfx2.json', 'w'), ensure_ascii=False); json.dump(pfa, open('pfa2.json', 'w'), ensure_ascii=False)


# ── 도착 활주로 방향별 ──
def adiff(a, b): return abs((a - b + 180) % 360 - 180)


def rwgroups(rs):
    """진행 방위 → 두 방향 묶음(주 방향 a, 반대 b). 주 방향 = 가장 많은 30° 칸의 중앙값"""
    hs = [r['ra'] for r in rs if r.get('ra') is not None]
    if len(hs) < 10: return None
    c = collections.Counter(round(h / 30) % 12 for h in hs)
    top = c.most_common(1)[0][0] * 30
    a = [h for h in hs if adiff(h, top) <= 45]
    H = round(statistics.median([(h - top + 180) % 360 - 180 for h in a]) + top) % 360
    return H


def split(rs, H):
    A = [r for r in rs if r.get('ra') is not None and adiff(r['ra'], H) <= 45]
    B = [r for r in rs if r.get('ra') is not None and adiff(r['ra'], (H + 180) % 360) <= 45]
    return A, B


def blk(rs, m, f=None):
    v = vals(rs, m, f)
    return q(v) if len(v) >= 8 else None


pfr = {'note': '도착 활주로 방향(진방위)별. a=주 방향(H), b=반대(H+180). 값=중앙값(분), n=편수', 'ap': {}, 'rt': {}}
log = []
arrA = collections.defaultdict(list)
for r in cur: arrA[r['k'].split('-')[1]].append(r)
for ap, rs in sorted(arrA.items()):
    H = rwgroups(rs)
    if H is None: continue
    A, B = split(rs, H)
    o = {'H': H}
    for lab, S in (('a', A), ('b', B)):
        e = blk(S, 'ten'); t = blk(S, 'tod35', nd)
        if e or t: o[lab] = {**({'ten': e[1], 'en': e[0], 'e25': e[2], 'e75': e[3]} if e else {}), **({'tod35': t[1], 'n': t[0], 'p25': t[2], 'p75': t[3]} if t else {})}
    if 'a' in o and 'b' in o:
        pfr['ap'][ap] = o
        log.append(f"공항 {ap}: 주 방향 {H}° — 강하 10,000ft→착륙 a {o['a'].get('ten')}분(n{o['a'].get('en')}) / b {o['b'].get('ten')}분(n{o['b'].get('en')}), TOD(FL350 기준) a {o['a'].get('tod35')} / b {o['b'].get('tod35')}")
for key, rs in sorted(byk_c.items()):
    ap = key.split('-')[1]
    if ap not in pfr['ap']: continue
    H = pfr['ap'][ap]['H']; A, B = split(rs, H)
    ta, tb = blk(A, 'tod'), blk(B, 'tod'); ea, eb = blk(A, 'ten'), blk(B, 'ten'); fa, fb = blk(A, 'fds'), blk(B, 'fds')
    if (ta and tb) or (ea and eb):
        pfr['rt'][key] = {'H': H, 'a': {**({'tod': ta[1], 'n': ta[0]} if ta else {}), **({'ten': ea[1], 'en': ea[0]} if ea else {}), **({'fds': fa[1], 'dn': fa[0]} if fa else {})},
                          'b': {**({'tod': tb[1], 'n': tb[0]} if tb else {}), **({'ten': eb[1], 'en': eb[0]} if eb else {}), **({'fds': fb[1], 'dn': fb[0]} if fb else {})}}
        x = pfr['rt'][key]
        log.append(f"노선 {key}: TOD a {x['a'].get('tod')}(n{x['a'].get('n')}) / b {x['b'].get('tod')}(n{x['b'].get('n')}) · 최종 강하 a {x['a'].get('fds')} / b {x['b'].get('fds')} · 10,000ft a {x['a'].get('ten')} / b {x['b'].get('ten')}")
json.dump(pfr, open('pfr.json', 'w'), ensure_ascii=False)
json.dump({'v': 1, 'season': [str(s0), str(s1), sk], 'prev': [str(p0), str(p1)], 'nAll': len(store), 'nCur': len(cur), 'nPrev': len(prv), 'routes': stat},
          open('phstat.json', 'w'), ensure_ascii=False)
open('phrw.log', 'w').write('\n'.join(log))
print(f'시즌 {s0}~ {sk}: 이번 시즌 {len(cur)}편 / 지난 같은 시즌({p0}~{p1}) {len(prv)}편 · 노선 {len(pfx)} · 공항 {len(pfa)} · 활주로 비교 공항 {len(pfr["ap"])} 노선 {len(pfr["rt"])}')

# ── 자체 검증: 최근 7일 7C 편을 그 이전 자료(이번 시즌)로 예측했을 때 오차 — 매주 누적(phver.json) ──
try:
    cut = today - dt.timedelta(days=7)
    tr = [r for r in cur if day(r) < cut]; te = [r for r in cur if day(r) >= cut and (r.get('cs') or '').startswith('JJA')]
    bk = collections.defaultdict(list)
    for r in tr: bk[r['k']].append(r)
    res = {}
    for m in ('tod', 'fds', 'ten', 'c10'):
        E = []
        for r in te:
            v = vals(bk[r['k']], m)
            if len(v) < 10 or r.get(m) is None or not (LIM[m][0] <= r[m] <= LIM[m][1]): continue
            E.append(abs(r[m] - statistics.median(v)))
        if E: res[m] = {'n': len(E), 'mae': round(statistics.mean(E), 1), 'w3': round(sum(e <= 3 for e in E) / len(E) * 100), 'w5': round(sum(e <= 5 for e in E) / len(E) * 100)}
    try: H = json.load(open('prev/phver.json'))
    except Exception: H = []
    H = [h for h in H if h.get('d') != str(today)] + [{'d': str(today), **res}]
    json.dump(H[-104:], open('phver.json', 'w'), ensure_ascii=False)
    print('자체 검증(최근 7일 7C편):', res)
except Exception as e: print('자체 검증 실패', e)
