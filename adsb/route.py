"""ADS-B 항적 → 노선·방향별 대표 경로(여러 편 중앙값) → route.json, rprof.json
사용: python3 -I route.py d1101 d1102 ...   (이전 주 누적분: prev/rprof.json 이 있으면 함께 사용)

방식
- 편마다 '대권 기준 진행 구간 40칸별 측면 거리(NM)'만 저장(rprof.json, 주마다 누적 · 같은 IATA 시즌 안에서만 사용)
- 대표 경로 = 칸별 편 중앙값 → 3칸 이동 중앙값·평균으로 잔흔들림 제거 (대표 한 편 방식의 지그재그 없음)
- 표본이 모자라면(정제 후 12편 미만, 관측으로 덮인 칸 80% 미만, 중간 빈 구간 80NM 초과) 기간을 14→28→42…일로 넓힘(시즌 시작일까지)
- 그래도 모자라면 국적 등록기(71x) 다른 기종(A320·A321 등)까지 포함 — 같은 항로를 탐
- 정제: 경로 길이 > 대권×1.35+40NM 제외(두 구간이 이어진 항적), 중앙 경로에서 평균 12NM 넘게 벗어난 편 제외(기상 회피·관제 지시)
- 두 갈래 노선: 편들을 2묶음으로 나눠 작은 묶음이 35% 이상이고 두 묶음이 15NM 넘게 떨어져 있으면 큰 묶음을 대표로, 갈래 비율(lanes)을 함께 기록
- 양끝 4%는 비움(활주로 방향에 따라 갈리는 이착륙 구간) — 앱이 공항 좌표로 잇는다
- 완화 단계(2026-12-03): 엄격 기준(1편 관측 칸 40%)으로 8편이 안 되면 25%로 낮춰 다시 계산. 737 결과가 있으면 다른 기종은 섞지 않고,
  3편 이상 관측된 칸은 직선으로 메우지 않고 실측 중앙값을 씀. 결과는 최고 'part'(relax:1 표시) — 'ok'로 올리지 않음
- 노선 확인 강화(2026-12-24): 그동안 항적 양끝이 공항 80NM 안이면 그 노선으로 인정해, 순항 고도로 지나가다 수신이 끊긴 다른 노선 편이 섞였음
  (예: 칭다오·옌지행 → 인천-웨이하이, 마쓰야마행 → 인천-오이타, 부산발 국제선 → 부산-제주, 발리행 → 인천-코타키나발루).
  ① 제주항공 편명(sched.json, 동계 스케줄)이 있는 항적은 편명의 노선과 같을 때만 그 노선으로 인정
  ② 편명의 노선과 다르거나 한쪽 끝이 안 잡힌 항적은, 스케줄 노선의 한쪽 공항에서 낮은 고도로 시작(종료)했으면 관측된 구간만 그 노선에 채택(편명 뒤 '*')
  ③ 다른 항공사 항적은 양끝이 실제 이륙·착륙 모양(8,000ft 이하이거나 상승·강하 중)일 때만 인정 — 순항 고도 그대로 끊긴 항적 제외
  ④ 양끝이 잡힌 편만으로 '사용 가능(ok)'이면 '*' 항적은 쓰지 않고, 함께 쓴 결과는 최고 'part'(np = '*' 편수)
  ⑤ 누적분은 편명으로 노선이 확인되는 제주항공 편과 새 기준으로 확인된 편(편명 뒤 '+')만 남김 — 나머지는 adsb-route-backfill로 다시 채움
- 단계 선택(2026-12-18): 엄격 기준 결과가 'gap'·'wide'이면 완화 기준도 계산해 더 나은 쪽을 씀. 'ok'·'unsure'·엄격 'part'는 그대로
"""
import sys, os, glob, json, math, statistics, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import proc
from proc import nm, AP, _atxt, _dest, _brg

T737 = {'B738', 'B38M', 'B737', 'B739', 'B39M', 'B37M'}
NB, LO, HI = 40, 0.04, 0.96
NEED, COV = 12, 0.8
MINOBS = (0.4, 0.25)   # 1편 관측 칸 기준: 엄격(40%) → 해상 노선 완화(25%, 결과는 최고 'part')


def season_start(d):
    """IATA 시즌 시작일: 3월·10월 마지막 일요일"""
    def last_sun(y, m):
        x = dt.date(y, m, 31)
        return x - dt.timedelta(days=(x.weekday() + 1) % 7)
    s = last_sun(d.year, 3); w = last_sun(d.year, 10)
    if d >= w: return w
    if d >= s: return s
    return last_sun(d.year - 1, 10)


try: SCHED = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sched.json'), encoding='utf-8'))
except Exception: SCHED = {}
LOWFT = 8000


def main_cs(seg):
    cnt = {}
    for p in seg:
        if p['cs']: cnt[p['cs']] = cnt.get(p['cs'], 0) + 1
    if not cnt: return ''
    cs = max(cnt, key=cnt.get)
    return cs if cnt[cs] >= 0.6 * sum(cnt.values()) else ''     # 편명이 섞인 항적(두 편이 이어짐)은 편명 없음으로 봄


def end_like(seg, tail):
    """항적 끝(tail=True) 또는 시작이 실제 착륙·이륙 모양인지: 낮은 고도이거나 강하·상승 중"""
    A = [p['a'] or 0 for p in seg]; mx = max(A)
    a0 = A[-1] if tail else A[0]
    if a0 <= LOWFT: return True
    k = min(30, len(A) - 1); a1 = A[-1 - k] if tail else A[k]
    return a1 >= a0 + 1500 and a0 <= mx - 1500     # 순항 고도 그대로 지나가다 끊긴 항적은 제외


def by_sched(seg, cs):
    """제주항공 편명의 스케줄 노선에 맞춰 채택. 조건을 하나라도 벗어나면 버림(보수적)"""
    r = SCHED[cs][0]; a, b = r.split('-')
    if len(SCHED[cs]) != 1 or a not in AP or b not in AP or len(seg) < 20: return None
    A, B = AP[a], AP[b]; L = nm(A, B)
    s, e = (seg[0]['lat'], seg[0]['lon']), (seg[-1]['lat'], seg[-1]['lon'])
    o, d = proc.nearest_ap(s, 80), proc.nearest_ap(e, 80)
    as_, ae = seg[0]['a'] or 0, seg[-1]['a'] or 0
    so, eo = (o == a and as_ <= LOWFT), (d == b and ae <= LOWFT)
    if not (so or eo): return None
    if so and not eo and ae <= LOWFT and d not in (None, b): return None    # 다른 공항에 내림(회항·편명 재사용)
    if eo and not so and as_ <= LOWFT and o not in (None, a): return None
    if max((p['a'] or 0) for p in seg) < LOWFT: return None
    fs, fe = _atxt(A, B, s)[0] / L, _atxt(A, B, e)[0] / L
    if fe - fs < 0.15: return None                                          # 공항 주변만 잡힌 항적
    lim = max(250, 0.35 * L)                                                # 대권에서 크게 벗어나는 노선(동남아)도 있어 넉넉히
    if any(abs(_atxt(A, B, (p['lat'], p['lon']))[1]) > lim for p in seg[::10]): return None
    return {'key': r, 'rev': False, 'cs': cs + ('' if so and eo else '*'), 'pts': [(p['lat'], p['lon'], p['a'] or 0) for p in seg]}


def accept(seg):
    c = proc.classify(seg); cs = main_cs(seg)
    if cs in SCHED:
        if c:
            o, d = c['key'].split('-'); k = f'{d}-{o}' if c['rev'] else c['key']
            if k in SCHED[cs]: return c
        return by_sched(seg, cs)
    if c and end_like(seg, False) and end_like(seg, True):
        c['cs'] = (c.get('cs') or '') + '+'      # 새 기준으로 확인된 다른 항공사 편 표시(누적분 정리 때 구분)
        return c
    return None


def plen(pts):
    return sum(nm(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def prof(A, B, L, pts):
    bins = [[] for _ in range(NB)]
    for p in pts:
        at, xt = _atxt(A, B, p)
        f = at / L
        if LO <= f <= HI:
            bins[min(NB - 1, int((f - LO) / (HI - LO) * NB))].append(xt)
    return [round(statistics.median(b)) if b else None for b in bins]


def consensus(P, need):
    out = []
    for i in range(NB):
        v = [q[i] for q in P if q[i] is not None]
        out.append(statistics.median(v) if len(v) >= need else None)
    return out


def smooth(c):
    """3칸 이동 중앙값(한 칸짜리 튐 제거) → 가벼운 가중 평균(1:2:1) — 실제 꺾임은 남기고 잔흔들림만 줄임"""
    def win(a, i): return [x for x in a[max(0, i - 1):i + 2] if x is not None]
    m = [statistics.median(win(c, i)) if c[i] is not None else None for i in range(len(c))]
    o = []
    for i in range(len(m)):
        if m[i] is None: o.append(None); continue
        a = m[i - 1] if i > 0 and m[i - 1] is not None else m[i]; b = m[i + 1] if i + 1 < len(m) and m[i + 1] is not None else m[i]
        v = (a + 2 * m[i] + b) / 4
        o.append(v if abs(v - c[i] if c[i] is not None else 0) <= 4 else m[i])   # 꺾임에서 4NM 넘게 깎이면 중앙값 그대로
    return o


def fill(c):
    k = [i for i, v in enumerate(c) if v is not None]
    if not k: return c
    o = list(c)
    for i in range(k[0], k[-1] + 1):
        if o[i] is None:
            lo = max(j for j in k if j < i); hi = min(j for j in k if j > i)
            o[i] = c[lo] + (c[hi] - c[lo]) * (i - lo) / (hi - lo)
    return o


def dev(q, c):
    d = [abs(x - y) for x, y in zip(q, c) if x is not None and y is not None]
    return statistics.mean(d) if len(d) >= 5 else 99


def two_groups(P):
    """간단한 2-메도이드: 가장 멀리 떨어진 두 편을 씨앗으로 3회 재배정"""
    if len(P) < 12: return None
    a = P[0]; b = max(P, key=lambda q: dev(q, a)); a = max(P, key=lambda q: dev(q, b))
    for _ in range(3):
        G1 = [q for q in P if dev(q, a) <= dev(q, b)]; G2 = [q for q in P if dev(q, a) > dev(q, b)]
        if not G1 or not G2: return None
        a = min(G1, key=lambda q: sum(dev(q, r) for r in G1)); b = min(G2, key=lambda q: sum(dev(q, r) for r in G2))
    return (G1, G2) if len(G1) >= len(G2) else (G2, G1)


def build(P, relax=False):
    P0 = P
    c0 = consensus(P, max(4, int(len(P) * 0.3)))
    keep = [q for q in P if dev(q, c0) <= 12]
    if len(keep) >= max(8, len(P) * 0.5):
        P = keep
    cnt = [sum(q[i] is not None for q in P) for i in range(NB)]
    # 칸별 기준: 가장 많이 관측된 칸의 25% 이상. 완화 단계는 3편 이상 관측된 칸이면 사용(해상 공백을 직선으로 메우기보다 실측 우선)
    raw = consensus(P, max(3, int(max(cnt) * 0.08)) if relax else max(4, int(max(cnt) * 0.25)))
    c = fill(smooth(raw))
    cov = sum(v is not None for v in raw) / NB          # 실제 관측으로 덮인 칸(채운 칸 제외)
    k = [i for i, v in enumerate(raw) if v is not None]; g = run = 0
    for i in range(k[0], k[-1] + 1) if k else []:
        run = run + 1 if raw[i] is None else 0; g = max(g, run)
    sp = statistics.median([dev(q, c) for q in P]) if P else 99
    # 채운 칸(관측 부족) 검증: 3편 이상 관측된 칸의 중앙값과 25NM 넘게 다르면 '불확실'(다른 경로를 타는 편이 있음)
    bad = 0
    for i in range(NB):
        if raw[i] is None and c[i] is not None:
            v = [q[i] for q in P0 if q[i] is not None]   # 정제 전 전체 편 기준
            if len(v) >= 3 and abs(statistics.median(v) - c[i]) > 25: bad += 1
    return c, cov, sp, len(P), g + (100 if bad else 0)


def to_w(A, B, L, c):
    brg = _brg(A, B); w = []
    for i in range(0, NB, 2):
        if c[i] is None: continue
        f = LO + (i + 0.5) / NB * (HI - LO)
        on = _dest(A, brg, f * L)
        p = _dest(on, _brg(on, B) + math.pi / 2, c[i])
        w.append([round(p[0], 3), round(p[1], 3)])
    return w


def collect(dirs):
    """새로 받은 항적 → {key: {편 id: [날짜, 737여부, 편명, 칸값…]}}"""
    out = {}
    for dd in dirs:
        for fp in glob.glob(os.path.join(dd, '**', 'trace_full_*'), recursive=True):
            try: js = proc.load(fp)
            except Exception: continue
            hexid = str(js.get('icao') or os.path.basename(fp)[11:17]).lower()
            if not hexid.startswith('71'):   # 국적 등록기만(외항사는 다른 항로를 탈 수 있음)
                continue
            is737 = 1 if js.get('t', '') in T737 else 0
            for seg in proc.segments(js):
                c = accept(seg)
                if not c: continue
                o, d = c['key'].split('-')
                key = f'{d}-{o}' if c['rev'] else c['key']
                a, b = key.split('-')
                pts = [(p[0], p[1]) for p in c['pts']]
                if plen(pts) > nm(AP[a], AP[b]) * 1.35 + 40: continue
                t0 = seg[0]['t']; day = dt.datetime.fromtimestamp(t0 + 9 * 3600, dt.timezone.utc).strftime('%Y%m%d')
                out.setdefault(key, {})[f'{hexid}@{int(t0 // 600)}'] = [day, is737, c['cs']] + prof(AP[a], AP[b], nm(AP[a], AP[b]), pts)
    return out


def main(dirs, today=None):
    today = today or dt.date.today(); s0 = season_start(today)
    store = {}
    try:
        store = json.load(open('prev/rprof.json', encoding='utf-8')).get('f', {})
        # 누적분 정리: 편명으로 노선이 확인되는 제주항공 편('*' 포함)과 새 기준으로 확인된 편('+')만 남김 — 예전 기준 누적분에는 다른 노선 편이 섞여 있었음
        def keep(k, v):
            cs = str(v[2]); return cs.endswith('+') or k in SCHED.get(cs.rstrip('*'), ())
        if SCHED:
            store = {k: {i: v for i, v in F.items() if keep(k, v)} for k, F in store.items()}
            store = {k: F for k, F in store.items() if F}
    except Exception: pass
    for k, F in collect(dirs).items():
        store.setdefault(k, {}).update(F)
    lim = s0.strftime('%Y%m%d')
    for k in list(store):
        store[k] = {i: v for i, v in store[k].items() if v[0] >= lim}
        if not store[k]: del store[k]
    json.dump({'v': 2, 'season': lim, 'made': int(dt.datetime.now(dt.timezone.utc).timestamp()), 'f': store}, open('rprof.json', 'w'), separators=(',', ':'))
    out = {}; days_all = max(1, (today - s0).days + 1)
    for key, F in sorted(store.items()):
        a, b = key.split('-'); A, B = AP[a], AP[b]; L = nm(A, B)
        rows = list(F.values())
        def search(mo, relax, rows):
            res = None
            for only737 in (True, False):
                if relax and not only737 and res: break   # 완화 단계는 737 결과가 있으면 다른 기종(다른 항로 가능)을 섞지 않음
                for W in [14, 28, 42, 56, 84, 120, 183]:
                    W = min(W, days_all); since = (today - dt.timedelta(days=W)).strftime('%Y%m%d')
                    P = [v[3:] for v in rows if v[0] >= since and (v[1] or not only737)]
                    P = [q for q in P if sum(x is not None for x in q) >= NB * mo]
                    if len(P) >= 8:
                        G = two_groups(P); lanes = None
                        if G:
                            g1, g2 = G; c1 = consensus(g1, max(3, len(g1) // 3)); c2 = consensus(g2, max(3, len(g2) // 3))
                            if len(g2) / len(P) >= 0.35 and dev(c1, c2) > 15:
                                lanes = [round(len(g1) / len(P), 2), round(len(g2) / len(P), 2)]; P = g1
                        c, cov, sp, n, gp = build(P, relax)
                        res = (c, cov, sp, n, W, only737, lanes, gp)
                        if n >= NEED and cov >= COV and gp * L * (HI - LO) / NB <= 80: break
                    if W >= days_all: break
                if res and res[3] >= NEED and res[1] >= COV and res[7] * L * (HI - LO) / NB <= 80: break
            return res
        def grade(res, relax):
            c, cov, sp, n, W, only737, lanes, gp = res
            gnm = round(gp * L * (HI - LO) / NB)   # 중간 빈 구간 길이(NM) — 그 사이는 곧게 이음
            if gp >= 100: return 'unsure', gnm      # 공백 구간을 다른 경로로 지나는 편이 있음 → 기존 경로 유지
            if relax:   # 완화 기준으로 만든 경로: 관측이 적은 편까지 쓴 것이므로 'ok'로 올리지 않음
                return ('part' if n >= 12 and cov >= 0.35 and sp <= 8 else 'wide' if sp > 12 else 'gap'), gnm
            # 사용 가능: 8편 이상 · 퍼짐 12NM 이하 · 실제 관측 칸 40% 이상 · 중간 빈 구간 80NM 이하
            return ('ok' if n >= 8 and cov >= 0.4 and gnm <= 80 and sp <= 12 else
                    'part' if n >= 12 and cov >= 0.4 and sp <= 8 else          # 바다 위 등 수신 공백이 길어 그 구간은 관측점 사이 직선
                    'wide' if sp > 12 else 'gap'), gnm
        # 엄격 기준 결과가 '사용 가능'이 아니면 완화 기준도 계산해 더 나은 쪽을 고름
        # (2026-12-18: 엄격 기준으로 8편만 채워지면 품질이 낮아도 완화 단계를 건너뛰어, 자료가 늘수록 '일부'가 '공백'으로 떨어지던 문제)
        RANK = {'ok': 4, 'unsure': 3.5, 'part': 3, 'wide': 1, 'gap': 0}   # 'unsure'(공백을 다른 길로 지나는 편 있음)는 주의 표시라 완화 결과로 덮지 않음
        def pick(rows):
            best = None
            for mo in MINOBS:
                rx = mo < MINOBS[0]; r = search(mo, rx, rows)
                if not r: continue
                q, gnm = grade(r, rx)
                if best is None or RANK[q] > RANK[best[1]]: best = (r, q, gnm, rx)
                if q == 'ok': break
            return best
        full = [v for v in rows if not str(v[2]).endswith('*')]; npart = len(rows) - len(full)
        best = pick(full); usedp = False
        if npart and (best is None or best[1] != 'ok'):       # 양끝이 잡힌 편만으로 충분하면 '*' 항적은 쓰지 않음
            b2 = pick(rows)
            if b2:
                if b2[1] == 'ok': b2 = (b2[0], 'part', b2[2], b2[3])     # '*' 항적이 섞인 결과는 'ok'로 올리지 않음
                if best is None or RANK[b2[1]] > RANK[best[1]]: best = b2; usedp = True
        if not best:
            out[key] = {'n': len(rows), 'qual': 'few'}
            if npart: out[key]['np'] = npart
            continue
        (c, cov, sp, n, W, only737, lanes, gp), qual, gnm, relax = best
        if qual == 'unsure': out[key] = {'n': n, 'days': W, 'qual': 'unsure', 'cov': round(cov, 2), 'sp': round(sp, 1)}; continue
        o = {'n': n, 'days': W, 'b737': only737, 'cov': round(cov, 2), 'gapNM': gnm, 'sp': round(sp, 1), 'qual': qual, 'w': to_w(A, B, L, c)}
        if relax: o['relax'] = 1
        if lanes: o['lanes'] = lanes
        if usedp: o['np'] = npart
        out[key] = o
    json.dump(out, open('route.json', 'w'), ensure_ascii=False)
    ok = sum(1 for v in out.values() if v.get('qual') == 'ok')
    print(f'route.json: {len(out)} 방향, 사용 가능 {ok} · 누적 편 {sum(len(v) for v in store.values())} (시즌 시작 {lim})')


if __name__ == '__main__':
    td = os.environ.get('TODAY')
    main(sys.argv[1:], dt.date.fromisoformat(td) if td else None)
