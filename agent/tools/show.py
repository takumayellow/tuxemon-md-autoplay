"""通しの全編に「裏で試した手」を重ねた動画を作る。長さは変えない。

usage: python agent/tools/show.py 保存.st 記録フォルダ 出力.mp4 [--jobs=6] [--from=フレーム --to=フレーム]
保存.st の入力を電源投入から再生し、戦闘の手番ごとに、記録フォルダの battle.jsonl にある手を同じ局面から打ち直して小さな画面に出す。
区間に分けて並列に描く。区間の終わりの RAM が次の区間の始まりと違う、または打ち直した結果が記録と違えば、失敗で終わる。
文字は Windows の BIZ UD ゴシックで描く。"""
import base64
import bisect
import ctypes as C
import functools
import gzip
import json
import pickle
import shutil
import subprocess
import sys
import time
import zlib
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import emu
import player
import video
from battle import DRAW, LOST, RAN, RESULT, WON
from play import MILES

BG, PANEL, FG, DIM = (18, 20, 28), (50, 54, 66), (240, 240, 245), (150, 156, 170)
HOT, GOOD, BAD = (255, 200, 60), (90, 210, 130), (235, 95, 95)
SIZE = 1920, 1080
GX, GW, GH = 1300, 1280, 896               # 右の欄の左端、ゲーム画面の大きさ（4 倍）
CELLS, TW, TH = 12, 160, 112               # 小画面の数と大きさ（半分）
EVERY = 2                                  # 小画面は何フレームごとに 1 枚か
WIDE = 300, 224                            # 手が 4 つまでのときの大きさ（等倍で、左右を少し切る）
VERDICT = {WON: ('勝ち', GOOD), LOST: ('負け', BAD), DRAW: ('引き分け', DIM), RAN: ('逃げた', DIM)}
PLACES = {
    'bedroom': '自分の部屋', 'downstairs': '自分の家', 'paper_town': 'ペーパータウン', 'paper_scoop': 'ペーパータウンの店', 'paper_daycare': 'ペーパータウンの預かり所',
    'paper_rival_downstairs': 'ビリーの家', 'route1': '1 番道路', 'route2': '2 番道路', 'route3': '3 番道路', 'route4': '4 番道路', 'route5': '5 番道路', 'route6': '6 番道路',
    'routea': 'A 道路', 'routeb': 'B 道路', 'routec': 'C 道路', 'routed': 'D 道路', 'routee': 'E 道路', 'cotton_town': 'コットンタウン', 'cotton_scoop': 'コットンタウンの店',
    'cotton_artshop': 'コットンタウンの画材店', 'cotton_cafe': 'コットンタウンのカフェ', 'cotton_tunnel': 'コットンタウンのトンネル', 'healing_center': 'コットンタウンの回復所',
    'omnichannel1': 'オムニチャンネル 1 階', 'omnichannel2': 'オムニチャンネル 2 階', 'omnichannel3': 'オムニチャンネル 3 階', 'omnichannel4': 'オムニチャンネル 4 階',
    'citypark': 'シティパーク', 'leather_town': 'レザータウン', 'leather_gym': 'レザータウンのジム', 'leather_house1': 'レザータウンの家', 'leather_center': 'レザータウンの回復所',
    'wayfarer_inn1': '旅人の宿 1 階', 'wayfarer_inn2': '旅人の宿 2 階', 'mansion': '屋敷', 'mansion_basement': '屋敷の地下', 'mansion_top': '屋敷の上の階',
    'flower_city': 'フラワーシティ', 'flower_scoop': 'フラワーシティの店', 'flower_center': 'フラワーシティの回復所', 'flower_petshop': 'フラワーシティのペットショップ',
    'flower_house2': 'フラワーシティの家', 'dojo1': '道場 1', 'dojo2': '道場 2', 'dojo3': '道場 3', 'dojo4': '道場 4',
    'nimrod_bottom': 'ニムロッド 下の階', 'nimrod_middle': 'ニムロッド 中の階', 'nimrod_top': 'ニムロッド 上の階', 'nimrod_room': 'ニムロッドの部屋',
    'timber_town': 'ティンバータウン', 'timber_center': 'ティンバータウンの回復所', 'timber_cafe': 'ティンバータウンのカフェ', 'timber_walledgarden1': '壁に囲まれた庭 1', 'timber_walledgarden2': '壁に囲まれた庭 2',
    'scoop1': 'スクープ本社 1 階', 'scoop2': 'スクープ本社 2 階', 'scoop3': 'スクープ本社 3 階', 'scoop4': 'スクープ本社 4 階', 'tunnel': 'トンネル', 'tunnel_below': 'トンネルの下',
    'candy_town': 'キャンディタウン', 'candy_center': 'キャンディタウンの回復所', 'candy_hospital1': '病院 1 階', 'candy_hospital2': '病院 2 階', 'candy_hospital3': '病院 3 階',
    'candy_house1': 'キャンディタウンの家', 'candy_cafe': 'キャンディタウンのカフェ', 'candy_port': 'キャンディタウンの港', 'candy_inn2': 'キャンディタウンの宿',
    'greenwash': 'グリーンウォッシュ', 'greenwash_level2': 'グリーンウォッシュ 2 階', 'greenwash_level3': 'グリーンウォッシュ 3 階', 'greenwash_greenhouse': 'グリーンウォッシュの温室',
    'dragonscave': '竜の洞窟', 'dryadsgrove': 'ドライアドの森', 'radiotower': '電波塔', 'datacenter': 'データセンター'}


def place(m):
    k = m.replace('spyder_', '')
    return PLACES.get(k, k)


@functools.lru_cache(None)
def font(n): return ImageFont.truetype('C:/Windows/Fonts/BIZ-UDGothicB.ttc', n)


def to565(im):
    a = np.asarray(im).astype(np.uint16)
    return (a[..., 0] >> 3 << 11) | (a[..., 1] >> 2 << 5) | a[..., 2] >> 3


def card(w, h, draw, bg=BG):
    """PIL で描いた部品を、ゲーム画面と同じ形式（RGB565）で返す。"""
    im = Image.new('RGB', (w, h), bg)
    draw(ImageDraw.Draw(im))
    return to565(im)


def half(a):
    """縦横を半分にする（4 点の平均）。"""
    m = lambda p, q: ((p & 0xF7DE) >> 1) + ((q & 0xF7DE) >> 1)
    b = m(a[::2], a[1::2])
    return m(b[:, ::2], b[:, 1::2])


class Screen(video.Recorder, player.Player):
    """入力の再生と描画に使うエミュレータ。"""
    def frame565(self):
        w, h, px = self.raw
        if (w, h) != (video.W, video.H): px = video.pad(w, h, px)
        return np.frombuffer(px, np.uint16).reshape(video.H, video.W)

    def fps(self):
        av = video._AV()
        self.core.retro_get_system_av_info(C.byref(av))
        return av.fps, int(av.rate)

    def future(self, t, big):
        """記録された 1 手を今の状態から打ち直し、(小画面の列, 記録の手) を返す。結果が記録と違えば止まる。"""
        s, me, foe = self.snapshot(), self.active(), self.foe_index()
        self.last_result, pics, q = 0, [], self._draw
        for i, b in enumerate(t['tail']):
            self._draw = i % EVERY == 0 or i == len(t['tail']) - 1
            self.step(b)
            if self._draw: pics.append(self.frame565()[:, 10:310].copy() if big else half(self.frame565()))
            if self.in_battle: self.last_result = self.u16(RESULT) or self.last_result
        v = self.worth()
        if self.last_result != t['result'] or t['result'] == 0 and abs(v - t['value']) > 0.02:
            sys.exit(f"フレーム {len(s[1]) + len(s[2])}: 打ち直した結果が記録と違う（{v:.3f} {self.last_result} / {t['value']} {t['result']}）")
        hp = lambda ms, k: ms[k]['hp'] if k < len(ms) else 0
        if t['move'][0] == 'swap': me = self.active()
        t = dict(t, hp=(hp(self.party(), me), hp(self.foes(), foe)))    # 相手は、打つ前に出ていた 1 匹
        self._draw = q
        self.restore(s)
        return pics, t


def turns(log, rec):
    """通しに残った手番: フレーム -> 試した手・採用した手・そこまでの累計。
    other は、前の手番からここまでに、採用しなかった進み方の先で試した手の数。"""
    rows = [json.loads(l) for l in open(Path(rec) / 'battle.jsonl', encoding='utf8')]
    want, crc, at = {}, 0, 0
    for f in sorted({r['frame'] for r in rows if r['frame'] <= len(log)}):
        crc = zlib.crc32(log[at:f], crc)
        want[f], at = crc, f
    out, total, kept, last = {}, 0, {}, -1
    for k, r in enumerate(rows):
        total += len(r['tries'])
        if want.get(r['frame']) != r['crc']: continue
        kept[r['frame']] = kept.get(r['frame'], 0) + len(r['tries'])    # 同じ局面で試す数を増やしたときは、足していく
        o = out.setdefault(r['frame'], dict(tries=[], other=0))
        o['other'] += sum(len(x['tries']) for x in rows[last + 1:k])
        o.update(total=total, away=total - sum(kept.values()))
        last = k
        for t in r['tries']:
            t['tail'] = zlib.decompress(base64.b64decode(t.pop('input')))
            if all(t['tail'] != x['tail'] for x in o['tries']): o['tries'].append(t)
    for f, o in out.items():
        fit = [t for t in o['tries'] if log[f:f + len(t['tail'])] == t['tail']]
        if fit: max(fit, key=lambda t: len(t['tail']))['chosen'] = True
    return out


def pick(tries):
    """小画面に出す手。採用した手と、結果の違うものを優先する。順番は試した順。"""
    order = sorted(range(len(tries)), key=lambda k: (not tries[k].get('chosen'), tries[k]['result'] not in (WON, LOST), k))
    return [tries[k] for k in sorted(order[:CELLS])]


def goals(log, rec):
    """通しに残った目的の始まり: [(フレーム, 文)]。"""
    ev = [json.loads(l) for l in open(Path(rec) / 'events.jsonl', encoding='utf8')]
    crc, at, out = 0, 0, {}
    for e in sorted((e for e in ev if e['kind'] == '目的' and e['frame'] <= len(log)), key=lambda e: e['frame']):
        crc = zlib.crc32(log[at:e['frame']], crc)
        at = e['frame']
        if crc != e['crc']: continue
        m, what = e['task'].split('#')
        what = what.split(' ', 1)[1]
        who = what[5:] if what.startswith('Talk ') else ''
        verb = f'{who} と戦う' if who and any(g.startswith('vs ') for g in e['gain']) else f'{who} と話す' if who else f'「{what}」'
        out[e['frame']] = f'{place(m)}: {verb}'
    return sorted(out.items())


MARKS = {'agnitechosen': '最初の 1 匹をもらう', 'shaftscheme': 'レザータウンの事件', 'hospitalbillie': '病院の事件', 'dragonscavedrokoro': '竜の洞窟',
         'kernelquest': '電波塔', 'kernelquestbegin': 'カーネルを追う', 'datacenterbillie': '本筋の結び', 'walledmidas': '最後の相手 Midas'}
assert MARKS.keys() == MILES.keys(), '節目が play.py と違う'


def label(t, me, g):
    k, a = t['move'][0], t['move'][1] if len(t['move']) > 1 else None
    if k == 'move': return g.text(g.db['technique'][me['moves'][a]].get('name') or me['moves'][a]) if a is not None and a < len(me['moves']) else 'わざなし'
    return {'swap': '→' + g.party()[a]['slug'] if k == 'swap' else '', 'run': '逃げる', 'heal': '薬', 'ball': '捕獲'}[k]


@functools.lru_cache(512)
def cell_text(name, wait, verdict, col, chosen):
    def d(p):
        p.text((2, 1), name[:16] + (f'  間{wait}' if wait else ''), font=font(17), fill=FG)
        p.text((2, 21), verdict + ('  採用' if chosen else ''), font=font(17), fill=HOT if chosen else col)
    return card(190, 42, d)


@functools.lru_cache(4096)
def clock(sec, where, goal, mark):
    def d(p):
        p.text((0, 0), f'{sec // 3600}:{sec // 60 % 60:02}:{sec % 60:02}', font=font(40), fill=FG)
        p.text((600, 12), mark, font=font(22), fill=DIM, anchor='ra')
        p.text((0, 56), where, font=font(28), fill=FG)
        p.text((0, 96), '目的  ' + (goal if len(goal) < 30 else goal[:29] + '…'), font=font(20), fill=DIM)
    return card(600, 124, d)


@functools.lru_cache(256)
def pad_view(held):
    on = lambda b: HOT if held & emu.BITS[b] else PANEL
    def d(p):
        for b, x, y in (('U', 1, 0), ('L', 0, 1), ('R', 2, 1), ('D', 1, 2)): p.rectangle((20 + x * 28, y * 28, 45 + x * 28, 25 + y * 28), fill=on(b))
        for k, b in enumerate('ABC'):
            p.ellipse((170 + k * 74, 12, 226 + k * 74, 68), fill=on(b))
            p.text((198 + k * 74, 40), b, font=font(24), fill=BG if held & emu.BITS[b] else FG, anchor='mm')
        p.rounded_rectangle((420, 22, 520, 58), 18, fill=on('S'))
        p.text((470, 40), 'START', font=font(20), fill=BG if held & emu.BITS['S'] else FG, anchor='mm')
    return card(600, 84, d)


@functools.lru_cache(256)
def bars(rows, title):
    """体力の棒。rows は (名前, レベル, 体力, 最大, 色)。"""
    def d(p):
        p.text((0, 0), title, font=font(22), fill=HOT)
        for k, (n, lv, hp, mx, col) in enumerate(rows):
            y = 36 + k * 46
            p.text((0, y), f'{n}  Lv{lv}', font=font(22), fill=FG if hp else DIM)
            p.text((600, y), f'{hp}/{mx}', font=font(22), fill=FG if hp else DIM, anchor='ra')
            p.rectangle((0, y + 28, 600, y + 36), fill=PANEL)
            if hp: p.rectangle((0, y + 28, 600 * hp // max(1, mx), y + 36), fill=col)
    return card(600, 36 + 46 * max(1, len(rows)), d)


@functools.lru_cache(64)
def line(text, size, col, w, h, right=False):
    return card(w, h, lambda p: p.text((w if right else 0, 0), text, font=font(size), fill=col, anchor='ra' if right else 'la'))


def put(a, im, x, y): a[y:y + im.shape[0], x:x + im.shape[1]] = im


def ink(col): return to565(Image.new('RGB', (1, 1), col))[0, 0]


def box(a, x, y, w, h, col, t=3):
    c = ink(col)
    a[y - t:y, x - t:x + w + t] = a[y + h:y + h + t, x - t:x + w + t] = c
    a[y:y + h, x - t:x] = a[y:y + h, x + w:x + w + t] = c


def verdict(t):
    if t['result'] == WON and t['move'][0] == 'ball': return '捕まえた', GOOD
    if t['result'] in VERDICT: return VERDICT[t['result']]
    a, b = t['hp']
    return f"自{a or '倒れた'} " + (f'敵{b}' if b else '敵を倒した'), DIM if b else GOOD


class Writer:
    def __init__(self, path, fps):
        self.p = subprocess.Popen(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb565le', '-s', '%dx%d' % SIZE, '-r', repr(fps), '-i', '-',
                                   '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                                   '-c:v', 'h264_nvenc', '-preset', 'p5', '-cq', '23', '-g', '120', str(path)], stdin=subprocess.PIPE)
        self.n = 0

    def frame(self, a):
        self.p.stdin.write(a)
        self.n += 1

    def close(self):
        self.p.stdin.close()
        if self.p.wait(): sys.exit('動画の書き出しに失敗')


def draw(job, k):
    """区間 k を描く。"""
    d = pickle.loads(Path(job, 'plan.pkl').read_bytes())
    log, tn, gl, fps, marks = d['log'], d['turns'], d['goals'], d['fps'], d['marks']
    lo, hi = d['cuts'][k], d['cuts'][k + 1]
    g = Screen()
    g.restore((d['snaps'][k], b'', b''))
    frames, starts = sorted(tn), [f for f, _ in gl]
    a = np.empty((SIZE[1], SIZE[0]), np.uint16)
    a[:] = ink(BG)
    put(a, line('Tuxemon（メガドライブ移植版）。操作はボタン入力だけ。プレイ中に AI は呼ばれず、AI が書いたプログラムが動かしています', 20, DIM, 1240, 30), 30, 1036)
    w = Writer(Path(job, f'{k}.mp4'), fps)
    g._draw, cur, shown = True, None, None
    for i in range(lo, hi):
        if i in tn:
            o = tn[i]
            me = g.party()[g.active()]
            j = frames.index(i)
            sel = pick(o['tries'])
            span = max((len(t['tail']) for t in sel if t.get('chosen')), default=max(len(t['tail']) for t in sel))
            if j + 1 < len(frames): span = min(span, frames[j + 1] - i)
            cur = dict(o, at=i, span=max(60, span), end=i + max(60, span), big=len(sel) <= 4, cells=[(*g.future(t, len(sel) <= 4), label(t, me, g)) for t in sel])
            cur['rate'] = max(1, max(len(t['tail']) for t in sel) / (cur['span'] * .6))    # 小画面の早送りの倍率。全部同じ
            cur['same'] = any(t['wait'] for t in sel)
        g.step(log[i])
        if g.frame + lo != i + 1: sys.exit('再生のフレームがずれた')
        a[:GH, :GW] = g.frame565().repeat(4, 0).repeat(4, 1)
        n, fight = i + 1, g.in_battle
        put(a, pad_view(log[i]), GX, 142)
        if i == lo or i % 6 == 0 or fight != shown:
            sec = int(n / fps)
            p = bisect.bisect_right(starts, i) - 1
            put(a, clock(sec, place(g.map), gl[p][1] if p >= 0 else '決めた手順で進める', next(('次の節目  ' + m for f, m in marks if i < f), '')), GX, 12)
            pt = g.party()
            if shown and not fight: cur = None
            if fight != shown or i == lo:
                a[236:, GX - 10:] = a[GH + 2, 0]
                shown = fight
            if fight and pt:
                m, fo = pt[min(g.active(), len(pt) - 1)], g.foes()
                rows = [(m['slug'], m['level'], m['hp'], m['max'], GOOD)]
                if fo:
                    x = fo[min(g.foe_index(), len(fo) - 1)]
                    rows.append((x['slug'], x['level'], x['hp'], x['max'], BAD))
                put(a, bars(tuple(rows), '戦闘中   上: 自分   下: 相手'), GX, 236)
            else:
                put(a, bars(tuple((m['slug'], m['level'], m['hp'], m['max'], GOOD) for m in pt), '手持ち' if pt else ''), GX, 236)
            done = bisect.bisect_right(frames, i) - 1
            tot, gone = (tn[frames[done]]['total'], tn[frames[done]]['away']) if done >= 0 else (0, 0)
            put(a, line(f'ここまでに裏で試した手 {tot:,}', 30, HOT, 700, 40), 30, 912)
            put(a, line(f'うち、採用しなかった進み方の先で {gone:,}' if gone else '', 22, DIM, 520, 34, True), 750, 918)
            note = '戦闘では時間を止めて手を試し、戻して、良かった進み方を選びます（試さずに逃げることもあります）'
            if cur and i < cur['end'] and cur['other']: note = f"この進み方に決めるまでに、別の進み方の先でも {cur['other']:,} 手を試しています"
            put(a, line(note, 24, FG, 1240, 34), 30, 964)
            put(a, line('「間」のついた手は、押すまでの間（ま）を変えたもの。同じ技でも運が変わります' if fight and cur and cur['same'] else '', 20, DIM, 1240, 28), 30, 1000)
        if fight and cur and i - cur['at'] <= cur['span'] + 90:
            t = i - cur['at']
            if t == 0 or i == lo:
                a[372:, GX - 10:] = a[GH + 2, 0]
                m = len(cur['tries'])
                put(a, line(f"この手番で試した {m} 手" + (f'（{len(cur["cells"])} 手を表示）' if m > len(cur['cells']) else '') + (f"  小画面 {cur['rate']:.1f} 倍速" if cur['rate'] > 1 else ''), 20, HOT, 610, 30), GX, 376)
            for q, (pics, tr, nm) in enumerate(cur['cells']):
                tw, th = WIDE if cur['big'] else (TW, TH)
                x, y = (GX + q % 2 * 310, 414 + q // 2 * 282) if cur['big'] else (GX + 20 + q % 3 * 200, 412 + q // 3 * 166)
                at = int(t * cur['rate'])
                put(a, pics[min(len(pics) - 1, at // EVERY)], x, y)
                if t == 0: put(a, cell_text(nm, tr['wait'], '', DIM, False), x, y + th + 5)
                elif at >= len(tr['tail']) and not tr.get('told'):
                    tr['told'] = True
                    v, col = verdict(tr)
                    put(a, cell_text(nm, tr['wait'], v, col, bool(tr.get('chosen'))), x, y + th + 5)
                    if tr.get('chosen'): box(a, x, y, tw, th, HOT)
        w.frame(a)
    w.close()
    if g.ram() != d['rams'][k + 1]: sys.exit(f'区間 {k} の終わりの状態が、通しの再生と違う')
    print(f'区間 {k}: {w.n} 枚、状態は一致', flush=True)


def plan(job):
    """1 回通して再生し、区間の始まりの状態と音を残す。"""
    d = pickle.loads(Path(job, 'plan.pkl').read_bytes())
    log, lo, hi, n = d['log'], d['lo'], d['hi'], d['n']
    want = [lo + (hi - lo) * k // n for k in range(n)]
    g = Screen()
    d['fps'], d['rate'] = g.fps()
    cuts, snaps, rams, marks, left = [], [], [], [], dict(MARKS)
    with open(Path(job, 'all.pcm'), 'wb') as snd:
        for i in range(len(log) + 1):
            if i == hi or len(cuts) < n and i >= want[len(cuts)] and (i == lo or not g.in_battle):
                cuts.append(i); snaps.append(g.snapshot()[0]); rams.append(g.ram())
                g.flatten()
            if i == len(log): break
            g.sound = snd if lo <= i < hi else None
            g.step(log[i])
            if i % 60 == 0:
                for v in [v for v in left if g.var(v) not in (None, '', 'no', 0)]: marks.append((i, left.pop(v)))
    end = g.ram()
    g.restore((d['state'], b'', b''))
    if end != g.ram(): sys.exit('再生の最後の状態が保存と一致しない')
    marks += [(len(log), v) for v in left.values()]
    d.update(cuts=cuts, snaps=snaps, rams=rams, marks=marks)
    Path(job, 'plan.pkl').write_bytes(pickle.dumps(d))
    print('通しの再生は保存と一致。区間', cuts, '節目', marks, flush=True)


def main():
    if sys.argv[1] == 'plan': return plan(sys.argv[2])
    if sys.argv[1] == 'draw': return draw(sys.argv[2], int(sys.argv[3]))
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    opt = dict(x[2:].split('=') for x in sys.argv[1:] if x.startswith('--'))
    t0, out = time.time(), Path(a[2])
    with gzip.open(a[0], 'rb') as f: d = pickle.load(f)
    log = bytes(d['log'])
    n, lo, hi = int(opt.get('jobs', 6)), int(opt.get('from', 0)), int(opt.get('to', len(log)))
    job = out.with_suffix('.parts')
    job.mkdir(parents=True, exist_ok=True)
    (job / 'plan.pkl').write_bytes(pickle.dumps(dict(log=log, state=d['state'], turns=turns(log, a[1]), goals=goals(log, a[1]), lo=lo, hi=hi, n=n)))
    me = [sys.executable, __file__]
    subprocess.run([*me, 'plan', str(job)], check=True)
    print(f'下準備 {time.time() - t0:.0f} 秒', flush=True)
    d = pickle.loads((job / 'plan.pkl').read_bytes())
    n, rate = len(d['cuts']) - 1, d['rate']
    ps = [subprocess.Popen([*me, 'draw', str(job), str(k)]) for k in range(n)]
    if any([p.wait() for p in ps]): sys.exit('描けなかった区間がある')
    (job / 'list.txt').write_text(''.join(f"file '{k}.mp4'\n" for k in range(n)))
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-i', str(job / 'list.txt'), '-f', 's16le', '-ar', str(rate), '-ac', '2', '-i', str(job / 'all.pcm'),
                    '-c:v', 'copy', '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', str(out)], check=True)
    got = int(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v', '-count_packets', '-show_entries', 'stream=nb_read_packets', '-of', 'csv=p=0', str(out)],
                             check=True, capture_output=True, text=True).stdout.strip().strip(','))
    if got != hi - lo: sys.exit(f'映像の枚数が合わない: {got} / {hi - lo}')
    shutil.rmtree(job)
    print(f'{got} 枚を {time.time() - t0:.0f} 秒で書き出した: {out}')


if __name__ == '__main__': main()
