"""字幕つきの解説動画を、Python だけで作る部品。ゲームには依存しない。
要るのは numpy・Pillow・ffmpeg と、NVIDIA の GPU（無ければ CODEC を libx264 などに替える）。

場面は draw 関数 1 つで、1 フレームに 1 回 yield する。長さは字幕が決める（読める長さを文字数から計算する）。
場面ごとに別のプロセスで描き、最後につなぐ。
--only=番号 は、その場面だけ描き直してつなぐ。--sheet は、全部の字幕の絵を一覧にして確かめる。

    import kit
    from kit import Scene, text
    def hello(s):
        text(s.a, '見出し', 80, 60, 48)
        for i in range(s.n): yield
    SCENES = [Scene('01_hello', hello, '1 つ目の字幕。', ('秒数を決めた字幕。', 4))]
    if __name__ == '__main__': kit.main(SCENES, __file__)

絵は RGB565 の配列（s.a、1920×1080）に描く。下の帯（CAP より下）は字幕の欄。
文字は Windows の BIZ UD ゴシックで描く。"""
import functools
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

BG, PANEL, FG, DIM = (18, 20, 28), (50, 54, 66), (240, 240, 245), (150, 156, 170)
HOT, GOOD, BAD = (255, 200, 60), (90, 210, 130), (235, 95, 95)       # 注目・良い・悪い。この 3 色だけで意味を付ける
SIZE = W, H = 1920, 1080
CAP = 920                                   # 字幕の欄の上端
RATE = 44100
FPS = 60.0                                  # 録画に合わせるときは、Scene を作る前に kit.FPS を書き換える
FACE = 'C:/Windows/Fonts/BIZ-UDGothicB.ttc'
CODEC = ['-c:v', 'h264_nvenc', '-preset', 'p5', '-cq', '23']


def sec(s): return round(s * FPS)


def read(t): return sec(max(2.6, len(t.replace('\n', '')) / 6.5 + 1.0))


# ---- 絵の部品

@functools.lru_cache(None)
def font(n): return ImageFont.truetype(FACE, n)


def to565(im):
    a = np.asarray(im).astype(np.uint16)
    return (a[..., 0] >> 3 << 11) | (a[..., 1] >> 2 << 5) | a[..., 2] >> 3


def to_image(a):
    v = a.astype(np.uint32)
    return Image.fromarray(np.stack(((v >> 11) * 255 // 31, (v >> 5 & 63) * 255 // 63, (v & 31) * 255 // 31), -1).astype(np.uint8))


def card(w, h, draw, bg=BG):
    """PIL で描いた部品を、画面と同じ形式（RGB565）で返す。"""
    im = Image.new('RGB', (w, h), bg)
    draw(ImageDraw.Draw(im))
    return to565(im)


def put(a, im, x, y): a[y:y + im.shape[0], x:x + im.shape[1]] = im


def ink(col): return to565(Image.new('RGB', (1, 1), col))[0, 0]


def rect(a, x, y, w, h, col): a[y:y + h, x:x + w] = ink(col)


def box(a, x, y, w, h, col, t=3):
    c = ink(col)
    a[y - t:y, x - t:x + w + t] = a[y + h:y + h + t, x - t:x + w + t] = c
    a[y:y + h, x - t:x] = a[y:y + h, x + w:x + w + t] = c


def up(a, k): return a.repeat(k, 0).repeat(k, 1)


def gray(a, dim=1):
    """色を抜いて暗くする（RGB565 のまま）。"""
    y = ((a >> 11) + (a >> 6 & 31) + (a & 31)) // 3 >> dim
    return (y << 11 | y << 6 | y).astype(np.uint16)


@functools.lru_cache(2048)
def words(t, size=30, col=FG, w=None, center=False, bg=BG):
    ls = t.split('\n')
    f = font(size)
    w = w or max(4, int(max(f.getlength(x) for x in ls)) + 4)
    if max(f.getlength(x) for x in ls) > w: sys.exit(f'文字が幅 {w} に入らない: {t}')
    return card(w, len(ls) * (size + size // 3 + 2), lambda d: [d.text((w // 2 if center else 0, k * (size + size // 3 + 2)), x, font=f, fill=col, anchor='ma' if center else 'la') for k, x in enumerate(ls)], bg)


def text(a, t, x, y, size=30, col=FG, **k): put(a, words(t, size, col, **k), x, y)


def tag(a, t, col, x, y):
    """塗りつぶした札。"""
    w = int(font(26).getlength(t)) + 28
    put(a, card(w, 40, lambda d: d.text((w // 2, 20), t, font=font(26), fill=BG, anchor='mm'), col), x, y)


def node(a, x, y, w, h, t, sub, on, col=HOT):
    """図の箱。on のとき光る。"""
    rect(a, x - 4, y - 4, w + 8, h + 8, col if on else PANEL)
    rect(a, x, y, w, h, PANEL if on else BG)
    bg = PANEL if on else BG
    put(a, words(t, 40, FG if on else DIM, w, True, bg), x, y + 34)
    put(a, words(sub, 24, FG if on else DIM, w, True, bg), x, y + 100)


def arrow(a, x, y, w, t, on):
    c = HOT if on else PANEL
    rect(a, x, y - 4, w - 22, 8, c)
    im = card(26, 40, lambda d: d.polygon([(0, 0), (25, 20), (0, 39)], fill=c))
    put(a, im, x + w - 26, y - 20)
    text(a, t, x, y - 64, 24, FG if on else DIM, w=w, center=True)


def code(a, path, picks, x, y, w, size=26, hot=None):
    """実際のファイルから行を抜き出して、行番号つきで描く。写し間違いと、コードを直した後の食い違いを防ぐ。
    picks は行を指す文字列（ファイルの中で 1 行だけに当たること）か (文字列, 行数)。離れた所は ⋮ でつなぐ。
    hot は光らせる picks の番号の集まり（None なら全部）。描いた下端の y を返す。"""
    ls, rows, last = Path(path).read_text(encoding='utf8').splitlines(), [], None
    for k, p in enumerate(picks):
        p, n = (p, 1) if isinstance(p, str) else p
        at = [i for i, l in enumerate(ls) if p in l]
        if len(at) != 1: sys.exit(f'{path}: 「{p}」に当たる行が {len(at)} 行ある')
        if last is not None and at[0] != last + 1: rows.append((None, '⋮', k))
        rows += [(i + 1, ls[i], k) for i in range(at[0], at[0] + n)]
        last = at[0] + n - 1
    cut = min(len(l) - len(l.lstrip()) for i, l, _ in rows if i and l.strip())
    f, wide = font(size), lambda t: font(size).getlength(t)
    out, room = [], w - wide('0000 ') - 32
    for i, l, k in rows:
        l, no = l[cut:] if i else l, i
        lead = len(l) - len(l.lstrip())
        if wide(' ' * (lead + 5)) > room: sys.exit(f'{path}: {i} 行目が幅 {w} に入らない')
        while True:                                         # 幅に入らない行は、空白で折り返す
            n = len(l)
            while wide(l[:n]) > room: n = l.rfind(' ', 0, n) if l.rfind(' ', 0, n) > lead + 4 else n - 1
            out.append((no, l[:n], k))
            if n == len(l): break
            l, no = ' ' * (lead + 4) + l[n:].lstrip(), ''
    step = size + size // 2
    h = 52 + len(out) * step + 14
    def draw(d):
        d.text((16, 10), Path(path).name, font=font(24), fill=HOT)
        for j, (no, l, k) in enumerate(out):
            on, yy = hot is None or k in hot, 52 + j * step
            d.text((16, yy), f'{no or "":>4}', font=f, fill=(96, 102, 118))
            if l == '⋮':                                       # この書体に無い字なので、点を描く
                for q in range(3): d.ellipse((60, yy + q * size // 3, 64, yy + q * size // 3 + 4), fill=DIM)
            else: d.text((16 + wide('0000 '), yy), l, font=f, fill=FG if on else (112, 118, 132))
    put(a, card(w, h, draw, (30, 33, 43)), x, y)
    return y + h


# ---- 録画

class Movie:
    """素材の録画。フレームの番号で絵と音を取り出す。録画と出力の fps は同じであること。"""
    def __init__(self, path, w, h): self.path, self.w, self.h, self.ok = Path(path), w, h, False

    def check(self):
        if self.ok: return
        r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=avg_frame_rate', '-of', 'csv=p=0', str(self.path)], stdout=subprocess.PIPE, text=True, check=True).stdout
        a, b = map(int, r.split()[0].strip(',').split('/'))
        if abs(a / b - FPS) > .01: sys.exit(f'{self.path} は {a / b:.3f} fps で、kit.FPS（{FPS:.3f}）と違う')
        self.ok = True

    def clip(self, f, n, speed=1):
        """フレーム f から、speed 倍速で n 枚。"""
        self.check()
        p = subprocess.Popen(['ffmpeg', '-loglevel', 'error', '-ss', f'{max(0, f - .5) / FPS:.5f}', '-i', str(self.path), '-vf', f"select='not(mod(n,{speed}))',scale={self.w}:{self.h}:flags=neighbor",
                              '-fps_mode', 'passthrough', '-frames:v', str(n), '-f', 'rawvideo', '-pix_fmt', 'rgb565le', '-'], stdout=subprocess.PIPE)
        size, got = self.w * self.h * 2, 0
        while got < n:
            b = p.stdout.read(size)
            if len(b) < size: break
            got += 1
            yield np.frombuffer(b, np.uint16).reshape(self.h, self.w)
        p.stdout.close()
        p.wait()
        if got < n: sys.exit(f'録画のフレーム {f} から {n} 枚を読めない（{got} 枚）')

    def pcm(self, f, n):
        b = subprocess.run(['ffmpeg', '-loglevel', 'error', '-ss', f'{f / FPS:.5f}', '-t', f'{n / FPS:.5f}', '-i', str(self.path), '-vn', '-f', 's16le', '-ar', str(RATE), '-ac', '2', '-'], stdout=subprocess.PIPE, check=True).stdout
        return np.frombuffer(b, np.int16).reshape(-1, 2)


class Writer:
    def __init__(self, path, fps):
        self.p = subprocess.Popen(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb565le', '-s', '%dx%d' % SIZE, '-r', repr(fps), '-i', '-',
                                   '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
                                   *CODEC, '-g', '120', str(path)], stdin=subprocess.PIPE)
        self.n = 0

    def frame(self, a):
        self.p.stdin.write(a)
        self.n += 1

    def close(self):
        self.p.stdin.close()
        if self.p.wait(): sys.exit('動画の書き出しに失敗')


# ---- 場面

class Scene:
    """1 場面。say は字幕の列で、文字列か (文字列, 秒)。
    s.at[k] は k 番目の字幕が始まるフレーム、s.n は全体の長さ、s.beat(i) はフレーム i の字幕の番号。"""
    def __init__(self, name, draw, *say):
        self.name, self.draw = name, draw
        self.say = [(s, read(s)) if isinstance(s, str) else (s[0], sec(s[1])) for s in say]
        self.at = [0]
        for _, n in self.say: self.at.append(self.at[-1] + n)
        self.n = self.at[-1]
        self.mix = np.zeros((round(self.n / FPS * RATE), 2), np.float32)
        self.a = np.full((H, W), ink(BG), np.uint16)

    def beat(self, i): return next(k for k in range(len(self.say)) if i < self.at[k + 1])

    def sound(self, i, pcm, gain=.8, fade=.12):
        """フレーム i から音を足す。両端をなめらかに消す。"""
        s = round(i / FPS * RATE)
        x = pcm[:max(0, len(self.mix) - s)].astype(np.float32) * gain
        k = min(len(x) // 2, int(fade * RATE))
        if k:
            r = np.linspace(0, 1, k, dtype=np.float32)[:, None]
            x[:k] *= r
            x[-k:] *= r[::-1]
        self.mix[s:s + len(x)] += x

    def clear(self): self.a[:CAP] = ink(BG)

    def render(self, job):
        pcm = job / f'{self.name}.pcm'
        pcm.unlink(missing_ok=True)                         # pcm は描き終えた印。途中で止まった絵を、前の音と組にしない
        w, last = Writer(job / f'{self.name}.mp4', FPS), -1
        for i, _ in enumerate(self.draw(self)):
            if i >= self.n: sys.exit(f'{self.name}: 絵が字幕より長い')
            k = self.beat(i)
            if k != last:
                self.a[CAP:] = ink(BG)
                t, last = self.say[k][0], k
                if t: text(self.a, t, 0, CAP + (52 if '\n' not in t else 22), 44, w=W, center=True)
            w.frame(self.a)
        w.close()
        if w.n != self.n: sys.exit(f'{self.name}: 絵が {w.n} 枚、字幕が {self.n} 枚')
        pcm.write_bytes(np.clip(self.mix, -32000, 32000).astype(np.int16).tobytes())
        print(f'{self.name}: {self.n / FPS:.1f} 秒', flush=True)


def poster(im, big, small, out):
    """サムネイル（1280×720）。絵の上に大きな字、下の帯に説明を書く。"""
    c = Image.new('RGB', (1280, 720), BG)
    c.paste(im.convert('RGB').resize((1280, 612)), (0, 0))
    d = ImageDraw.Draw(c)
    size = min(230, int(230 * 1180 / max(1, font(230).getlength(big))))
    d.text((640, 306), big, font=font(size), fill=HOT, stroke_width=16, stroke_fill=BG, anchor='mm')
    d.text((640, 664), small, font=font(68), fill=FG, anchor='mm')
    c.save(out)


def sheet(scenes, job, cols=3, rows=5, w=640, h=360):
    """字幕ごとに、消える直前の絵を並べた一覧。それぞれの上に、場面の番号と字幕の番号を書く。"""
    ims = []
    for s in scenes:
        pick = '+'.join(f'eq(n,{n - 1})' for n in s.at[1:])
        b = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', str(job / f'{s.name}.mp4'), '-vf', f"select='{pick}',scale={w}:{h}", '-fps_mode', 'passthrough',
                            '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], stdout=subprocess.PIPE, check=True).stdout
        got = np.frombuffer(b, np.uint8).reshape(-1, h, w, 3)
        if len(got) != len(s.say): sys.exit(f'{s.name}: 字幕 {len(s.say)} 枚に対して、絵が {len(got)} 枚。描き直していない')
        for k, a in enumerate(got):
            im = Image.new('RGB', (w, h + 28), PANEL)
            im.paste(Image.fromarray(a), (0, 28))
            ImageDraw.Draw(im).text((4, 3), f'{s.name} - {k + 1}', font=font(20), fill=HOT)
            ims.append(im)
    for p in job.glob('sheet_*.png'): p.unlink()
    for q in range(0, len(ims), cols * rows):
        part = ims[q:q + cols * rows]
        c = Image.new('RGB', (cols * (w + 6), -(-len(part) // cols) * (h + 34)), PANEL)
        for j, im in enumerate(part): c.paste(im, (j % cols * (w + 6), j // cols * (h + 34)))
        c.save(job / f'sheet_{q // (cols * rows) + 1:02}.png')
    print(f'字幕 {len(ims)} 枚の一覧: {job}/sheet_*.png')


def options(): return dict(x[2:].partition('=')[::2] for x in sys.argv[1:] if x.startswith('--'))


def main(scenes, file):
    """python 台本.py 出力.mp4 [--jobs=4] [--only=01,02] [--sheet]。描いてつなぎ、章の時刻を出す。"""
    opt = options()
    if odd := set(opt) - {'jobs', 'only', 'sheet', 'scene'}: sys.exit(f'知らない指定: {sorted(odd)}')
    if opt.get('only') == '' or not opt.get('jobs', '4').isdigit() or opt.get('jobs') == '0': sys.exit('--only=01,02 と --jobs=4 のように、= で値を付ける')
    out = Path(next(x for x in sys.argv[1:] if not x.startswith('--')))
    job = out.with_suffix('.scenes')
    job.mkdir(parents=True, exist_ok=True)
    if 'scene' in opt: return next(s for s in scenes if s.name == opt['scene']).render(job)
    only = opt['only'].split(',') if 'only' in opt else ['']
    if lost := [o for o in only if not any(s.name.startswith(o) for s in scenes)]: sys.exit(f'その番号の場面は無い: {lost}')
    wait, run, bad = [s.name for s in scenes if s.name.startswith(tuple(only))], [], []
    try:
        while wait or run:
            while wait and len(run) < int(opt.get('jobs', 4)):
                run.append((wait[0], subprocess.Popen([sys.executable, '-X', 'utf8', file, str(out), '--scene=' + wait.pop(0)])))
            if run[0][1].wait(): bad.append(run[0][0])
            run.pop(0)
    finally:
        for _, p in run: p.terminate()
    if bad: sys.exit(f'描けなかった場面: {bad}')
    done = lambda s: (p := job / f'{s.name}.pcm').exists() and p.stat().st_size == len(s.mix) * 4
    if lost := [s.name for s in scenes if not done(s)]: sys.exit(f'描いた。ただし、まだ描いていないか、長さを変えた場面があるので、つながない: {lost}')
    (job / 'list.txt').write_text(''.join(f"file '{s.name}.mp4'\n" for s in scenes), encoding='utf8')
    (job / 'all.pcm').write_bytes(b''.join((job / f'{s.name}.pcm').read_bytes() for s in scenes))
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', str(job / 'list.txt'), '-f', 's16le', '-ar', str(RATE), '-ac', '2', '-i', str(job / 'all.pcm'),
                    '-c:v', 'copy', '-af', 'volume=8dB,alimiter=limit=0.9:level=0', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', str(out)], check=True)
    t = 0
    for s in scenes:
        print(f'{int(t // 60)}:{int(t % 60):02} {s.name}')
        t += s.n / FPS
    print(f'全体 {t:.1f} 秒: {out}')
    if 'sheet' in opt: sheet(scenes, job)
