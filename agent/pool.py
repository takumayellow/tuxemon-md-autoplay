"""先読みを複数のプロセスに分ける。コアは 1 プロセスに 1 つしか動かせないため。"""
import atexit
import multiprocessing as mp
import os
import sys

worker = None


def _start():
    global worker
    sys.stdout = sys.stderr = open(os.devnull, 'w')
    from player import Player
    worker = Player()
    worker.dry = 1


def _job(a):
    raw, kind, arg, wait, use_potions, want, goal, flee = a
    g = worker
    g.restore((raw, b'', b''))
    g.use_potions, g.want, g.goal_size, g.flee = use_potions, want, goal, flee
    g.step('', wait * 7)
    try:
        if not g.perform((kind, arg)): return None
        r = g.advance()
    except Exception:                           # 1 つの試しの失敗で全体を止めない
        import traceback
        return traceback.format_exc()[-700:]
    if r == 'stuck': return None
    v = g.worth()
    raw, _, tail = g.snapshot()
    return v, r == 'end', raw, tail, g.last_result


class Pool:
    def __init__(self, n=None):
        n = n or min(8, max(1, (os.cpu_count() or 2) // 2))
        self.pool = mp.get_context('spawn').Pool(n, _start)
        atexit.register(self.pool.terminate)

    def map(self, jobs): return self.pool.map(_job, jobs, chunksize=1)
