"""記録した入力を電源投入から再生し、音つきの動画にする。

usage: python agent/tools/video.py 保存.st 出力.mp4 [開始フレーム [終了フレーム]] [--speed=N]
最後のフレームの RAM を保存と突き合わせるので、再生の検証も兼ねる（終了フレームを省いたとき。一致しなければ失敗で終わる）。
--speed=N は N 倍速（N フレームに 1 枚、音なし）。"""
import ctypes as C
import gzip
import pickle
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import game


class Recorder(game.Game):
    """毎フレームの絵と音をそのまま渡すエミュレータ。"""
    def __init__(self):
        super().__init__()
        self.sound = None
        self.raw = None

        def batch(d, n):
            if self.sound: self.sound.write(C.string_at(d, n * 4))
            return n

        def video(data, w, h, pitch):
            if data and self._draw:
                p = 2 * w
                b = C.string_at(data, pitch * h)
                self.raw = w, h, b if pitch == p else b''.join(b[k * pitch:k * pitch + p] for k in range(h))
        for name, sig, fn in (('retro_set_audio_sample_batch', C.CFUNCTYPE(C.c_size_t, C.c_void_p, C.c_size_t), batch),
                              ('retro_set_video_refresh', C.CFUNCTYPE(None, C.c_void_p, C.c_uint, C.c_uint, C.c_size_t), video)):
            cb = sig(fn)
            self._keep.append(cb)
            getattr(self.core, name)(cb)


class _AV(C.Structure):
    _fields_ = [(k, C.c_uint) for k in ('w', 'h', 'mw', 'mh')] + [('aspect', C.c_float), ('fps', C.c_double), ('rate', C.c_double)]


W, H = 320, 224                            # 起動直後だけ 256x192 なので、黒で囲んでそろえる


def pad(w, h, px):
    x, y = (W - w) // 2, (H - h) // 2
    rows = [bytes(2 * x) + px[2 * w * k:2 * w * (k + 1)] + bytes(2 * (W - w - x)) for k in range(h)]
    return bytes(2 * W * y) + b''.join(rows) + bytes(2 * W * (H - h - y))


def main():
    a = [x for x in sys.argv[1:] if not x.startswith('--')]
    speed = next((int(x[8:]) for x in sys.argv if x.startswith('--speed=')), 1)
    with gzip.open(a[0], 'rb') as f: d = pickle.load(f)
    log = d['log']
    first = int(a[2]) if len(a) > 2 else 0
    last = int(a[3]) if len(a) > 3 else len(log)
    out = Path(a[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    r = Recorder()
    av = _AV()
    r.core.retro_get_system_av_info(C.byref(av))
    pcm, silent = out.with_suffix('.pcm'), out.with_suffix('.video.mp4')
    v, sent = None, 0
    t = time.time()
    snd = open(pcm, 'wb') if speed == 1 else None
    for i, b in enumerate(log[:last]):
        on = i >= first
        r._draw = on and (i - first) % speed == 0
        r.sound = snd if on else None
        r.step(b)
        if r._draw and r.raw:
            w, h, px = r.raw
            if v is None:
                v = subprocess.Popen(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb565le', '-s', f'{W}x{H}', '-r', str(av.fps), '-i', '-',
                                      '-vf', 'scale=iw*3:ih*3:flags=neighbor', '-c:v', 'h264_nvenc', '-preset', 'p5', '-cq', '24', '-pix_fmt', 'yuv420p', str(silent)], stdin=subprocess.PIPE)
            v.stdin.write(px if (w, h) == (W, H) else pad(w, h, px))
            sent += 1
        elif r._draw: sys.exit(f'フレーム {i} の画面が無い')
    if snd: snd.close()
    v.stdin.close()
    if v.wait(): sys.exit('動画の書き出しに失敗')
    if last == len(log):
        end, goal = r.ram(), r.var('walledmidas')
        r.restore((d['state'], b'', b''))
        if end != r.ram(): sys.exit('再生の最後の状態が保存と一致しない')
        print('再生の最後の状態は保存と一致。最後の相手に勝った印 walledmidas =', goal)
    if snd:
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', str(silent), '-f', 's16le', '-ar', str(int(av.rate)), '-ac', '2', '-i', str(pcm),
                        '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', str(out)], check=True)
        silent.unlink(); pcm.unlink()
    else: silent.replace(out)
    n = int(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v', '-count_packets', '-show_entries', 'stream=nb_read_packets', '-of', 'csv=p=0', str(out)],
                           check=True, capture_output=True, text=True).stdout.strip().strip(','))
    if n != sent or sent != len(range(first, last, speed)): sys.exit(f'映像の枚数が合わない: {n} / {len(range(first, last, speed))}')
    print(f'{last - first} フレーム（{(last - first) / av.fps / 60:.1f} 分）を {time.time() - t:.0f} 秒で書き出した: {out}')


if __name__ == '__main__': main()
