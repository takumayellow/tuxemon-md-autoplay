"""保存に入っている入力だけを、電源投入から復元なしで再生し、最後の RAM と物語の印を確かめる。

usage: python agent/tools/verify.py 保存.st [最後の画面.png]
保存と一致しないか、クリアの印が無ければ失敗で終わる。"""
import gzip
import hashlib
import pickle
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emu import ROM
from game import Game
from play import GOAL, MILES


def main():
    path = Path(sys.argv[1])
    with gzip.open(path, 'rb') as f: d = pickle.load(f)
    g, t = Game(), time.time()
    seen = {}
    for b in d['log']:
        g.step(b)
        if g.frame % 60: continue
        for v in MILES:
            if v not in seen and str(g.var(v)) in ('yes', 'done'):
                seen[v] = g.frame
                print(f'{g.frame} フレーム（{g.frame / 60 / 60:.0f} 分）: {v} = {g.var(v)}', flush=True)
    end = g.ram()
    print('再生', g.frame, 'フレーム', f'{time.time() - t:.0f} 秒', '最後の場所', g.map, g.pos)
    print('勝った相手', sum(g.outcome(n) == 1 for n in g.npcs), '人。Midas との結果', g.outcome('spyder_walled_midas'), '（1 が勝ち）')
    if len(sys.argv) > 2: g.shot(sys.argv[2])
    goal = str(g.var(GOAL)) == 'yes'
    print('ROM sha256', hashlib.sha256(Path(ROM).read_bytes()).hexdigest())
    print('保存 sha256', hashlib.sha256(path.read_bytes()).hexdigest())
    print('入力 sha256', hashlib.sha256(d['log']).hexdigest())
    g.restore((d['state'], b'', b''))
    if end != g.ram(): sys.exit('再生の最後の状態が保存と一致しない')
    if not goal: sys.exit(f'クリアの印 {GOAL} が無い')
    print(f'一致。クリアの印 {GOAL} = yes')


if __name__ == '__main__': main()
