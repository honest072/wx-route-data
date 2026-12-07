"""7C Turbulence 발표분 보관(GH Rev.12) — 앱의 '지난 판정 재현'(관리자)용
매 발표분의 노선 파일을 앞 36시간분만 남겨 'hist' 가지에 보관하고, 8일이 지난 것은 지움.
  add   : 방금 만든 오늘 자료(data 가지 내용)를 보관본에 추가        python -I hist.py add --src <data폴더> --hist <hist폴더>
  build : 과거 발표분 한 개를 공개 보관분에서 새로 만듦(처음 7일 채우기) python -I hist.py build --run 2026120100 --out <폴더>
  merge : build 결과 여러 개를 보관본에 합침                         python -I hist.py merge --parts <폴더> --hist <hist폴더>
보관 구조: index.json(발표분 목록: run, made(앱에 올라간 시각), est(추정 여부), dir, prev) + <YYYYMMDDHH>/manifest.json + r/<노선>.json
앱은 그 편 STD 2시간 전 기준으로 made가 가장 늦은 발표분을 골라 같은 계산을 함. 직전 발표 비교는 index의 prev 발표분 r/를 씀.
"""
import os, sys, json, shutil, argparse, datetime as dt, time

H = int(os.environ.get('HIST_HOURS', 36))       # 발표 시각부터 보관할 시간(h)
KEEP = float(os.environ.get('HIST_DAYS', 8))     # 보관 일수
LAG = 8 * 3600                                   # 과거분 '앱에 올라간 시각' 추정: 발표 후 약 8시간(case.py와 같은 가정)


def log(*a): print(*a, file=sys.stderr, flush=True)


def _cut(block, keep):
    """block 안의 '단계 차원' 목록을 keep 길이로 자름(m·s·x·ow 같은 하위 묶음 포함)"""
    n = len(block.get('steps') or [])
    for k, v in list(block.items()):
        if k in ('steps', 'p', 'o', 'lev', 'scale'): continue
        if isinstance(v, dict) and k not in ('g', 'a'):
            for kk, vv in v.items():
                if isinstance(vv, list) and len(vv) == n: v[kk] = vv[:keep]
        elif isinstance(v, list) and len(v) == n and k not in ('p', 'o'):
            block[k] = v[:keep]
    block['steps'] = block['steps'][:keep]


def trim_route(j):
    run = j['run']; lim = run + H * 3600
    keep = sum(1 for k in j['steps'] if k <= H)
    _cut(j, keep)
    for side in ('g', 'a'):
        b = j.get(side)
        if not isinstance(b, dict) or not b.get('steps'): continue
        kb = sum(1 for k in b['steps'] if b['run'] + k * 3600 <= lim)
        if kb < 2: j.pop(side, None); continue
        _cut(b, kb)
    return j


def put_run(src, hist, made=None, est=0):
    """src: manifest.json + r/ 를 가진 폴더 → hist/<YYYYMMDDHH>/ 로 잘라서 복사. 반환: index 항목"""
    man = json.load(open(os.path.join(src, 'manifest.json'), encoding='utf-8'))
    run = int(man['run']); d = dt.datetime.fromtimestamp(run, dt.timezone.utc).strftime('%Y%m%d%H')
    out = os.path.join(hist, d); tmp = out + '.tmp'
    shutil.rmtree(tmp, ignore_errors=True); os.makedirs(os.path.join(tmp, 'r'))
    n = 0
    for fn in sorted(os.listdir(os.path.join(src, 'r'))):
        if not fn.endswith('.json'): continue
        j = json.load(open(os.path.join(src, 'r', fn), encoding='utf-8'))
        json.dump(trim_route(j), open(os.path.join(tmp, 'r', fn), 'w'), separators=(',', ':')); n += 1
    if not n: shutil.rmtree(tmp, ignore_errors=True); raise SystemExit('노선 파일 없음: ' + src)
    m2 = {k: v for k, v in man.items() if k not in ('prevRun', 'prevIso')}
    m2['steps'] = [k for k in man['steps'] if k <= H]
    m2['made'] = int(made if made is not None else man.get('made') or run + LAG); m2['hist'] = {'est': est, 'hours': H}
    json.dump(m2, open(os.path.join(tmp, 'manifest.json'), 'w'), separators=(',', ':'))
    shutil.rmtree(out, ignore_errors=True); os.rename(tmp, out)
    log(f'보관: {d} 노선 {n}개 · 앱 반영 {dt.datetime.fromtimestamp(m2["made"], dt.timezone.utc):%m-%d %H:%MZ}{" (추정)" if est else ""}')
    return {'run': run, 'runIso': man.get('runIso'), 'made': m2['made'], 'est': est, 'dir': d,
            'gfs': bool(man.get('gfs')), 'aifs': bool(man.get('aifs'))}


def reindex(hist, new=()):
    p = os.path.join(hist, 'index.json')
    try: idx = json.load(open(p, encoding='utf-8'))
    except Exception: idx = {'v': 1, 'runs': []}
    runs = {r['dir']: r for r in idx.get('runs', [])}
    for r in new:
        old = runs.get(r['dir'])
        if old and not old.get('est') and r.get('est'): continue   # 실제 기록이 있으면 추정값으로 덮지 않음
        runs[r['dir']] = r
    cut = time.time() - KEEP * 86400
    for d in list(runs):
        if runs[d]['run'] < cut or not os.path.isfile(os.path.join(hist, d, 'manifest.json')):
            runs.pop(d); shutil.rmtree(os.path.join(hist, d), ignore_errors=True); log('삭제(기간 지남·파일 없음):', d)
    for fn in os.listdir(hist):                                     # 목록에 없는 폴더 정리
        if fn not in runs and os.path.isdir(os.path.join(hist, fn)) and not fn.startswith('.'):
            shutil.rmtree(os.path.join(hist, fn), ignore_errors=True)
    L = sorted(runs.values(), key=lambda r: r['run'])
    for i, r in enumerate(L):                                       # 직전 발표분(앱의 '직전 발표 대비')
        r['prev'] = L[i - 1]['dir'] if i else None
        try:
            mp = os.path.join(hist, r['dir'], 'manifest.json'); m = json.load(open(mp, encoding='utf-8'))
            want = L[i - 1]['run'] if i else None
            if m.get('prevRun') != want:
                if want: m['prevRun'] = want; m['prevIso'] = L[i - 1].get('runIso')
                else: m.pop('prevRun', None); m.pop('prevIso', None)
                json.dump(m, open(mp, 'w'), separators=(',', ':'))
        except Exception as e: log('manifest 갱신 실패', r['dir'], e)
    idx = {'v': 1, 'hours': H, 'keepDays': KEEP, 'updated': int(time.time()), 'runs': L}
    json.dump(idx, open(p, 'w'), ensure_ascii=False, separators=(',', ':'))
    log(f'목록: 발표분 {len(L)}개' + (f' ({L[0]["dir"]} ~ {L[-1]["dir"]})' if L else ''))
    return idx


def cmd_add(a):
    os.makedirs(a.hist, exist_ok=True)
    reindex(a.hist, [put_run(a.src, a.hist)])


def cmd_build(a):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    os.environ.setdefault('WX_MAXSTEP', str(H))
    import make as M
    run = dt.datetime.strptime(a.run, '%Y%m%d%H')
    M.STEPS[:] = list(range(0, H + 1, 3)); M.AIFS_STEPS[:] = list(range(0, H + 6, 6))
    routes = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'routes.json'), encoding='utf-8'))['routes']
    allp = [x for R in routes.values() for x in R['p'] + R['o']]
    bb = (min(p[0] for p in allp) - 2, max(p[0] for p in allp) + 2, min(p[1] for p in allp) - 2, max(p[1] for p in allp) + 2)
    work = f'/tmp/hist/{a.run}'; os.makedirs(work, exist_ok=True)
    files = M.download(run, M.SOURCES[0], M.streams(run.hour)[0], work)
    data, grid = M.read(files, bb)
    gfs = aifs = None; M.GFS_ERR = M.AIFS_ERR = ''
    try:
        gf = M.gfs_download(run, M.GFS_SOURCES[0], work); gd, gg = M.read(gf, bb); M.gfs_check_missing(gd); gfs = (gd, gg, run)
    except (Exception, SystemExit) as e: M.GFS_ERR = f'GFS 과거분 없음: {str(e)[:120]}'; log(M.GFS_ERR)
    try:
        af = M.aifs_download(run, M.SOURCES[0], work); ad, ag = M.read(af, bb); aifs = (ad, ag, run)
    except (Exception, SystemExit) as e: M.AIFS_ERR = f'AIFS 과거분 없음: {str(e)[:120]}'; log(M.AIFS_ERR)
    tmp = os.path.join(work, 'out'); M.build(data, grid, routes, run, tmp, gfs, aifs, None)
    os.makedirs(a.out, exist_ok=True)
    e = put_run(tmp, a.out, made=M.run_ts(run) + LAG, est=1)
    json.dump(e, open(os.path.join(a.out, e['dir'], 'entry.json'), 'w'))
    shutil.rmtree(work, ignore_errors=True)


def cmd_merge(a):
    os.makedirs(a.hist, exist_ok=True); new = []
    for root, ds, fs in os.walk(a.parts):
        if 'entry.json' in fs and 'manifest.json' in fs:
            e = json.load(open(os.path.join(root, 'entry.json')))
            dst = os.path.join(a.hist, e['dir'])
            if os.path.isfile(os.path.join(dst, 'manifest.json')):
                try:
                    if not json.load(open(os.path.join(dst, 'manifest.json'))).get('hist', {}).get('est'): continue
                except Exception: pass
            shutil.rmtree(dst, ignore_errors=True); shutil.copytree(root, dst); os.remove(os.path.join(dst, 'entry.json')); new.append(e)
    reindex(a.hist, new)


def cmd_plan(a):
    """채울 발표분 목록(이미 있는 것 제외) → GitHub matrix JSON"""
    have = set()
    try: have = {r['dir'] for r in json.load(open(os.path.join(a.hist, 'index.json')))['runs']}
    except Exception: pass
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None); t = (now - dt.timedelta(hours=9)).replace(minute=0, second=0, microsecond=0)
    t = t.replace(hour=t.hour - t.hour % 6); L = []
    while t > now - dt.timedelta(days=a.days):
        d = t.strftime('%Y%m%d%H')
        if d not in have: L.append(d)
        t -= dt.timedelta(hours=6)
    print(json.dumps(sorted(L)))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(); sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('add'); p.add_argument('--src', required=True); p.add_argument('--hist', required=True); p.set_defaults(f=cmd_add)
    p = sp.add_parser('build'); p.add_argument('--run', required=True); p.add_argument('--out', required=True); p.set_defaults(f=cmd_build)
    p = sp.add_parser('merge'); p.add_argument('--parts', required=True); p.add_argument('--hist', required=True); p.set_defaults(f=cmd_merge)
    p = sp.add_parser('plan'); p.add_argument('--hist', required=True); p.add_argument('--days', type=float, default=7); p.set_defaults(f=cmd_plan)
    a = ap.parse_args(); a.f(a)
