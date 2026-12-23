"""別プロセスで、記録した入力を電源投入から一度も巻き戻さずに再生し、本番の RAM と突き合わせる。

本番は先読みのたびに状態を保存・復元するので、復元で失われる内部状態があると、記録した入力の再生と
ずれる。クリアの証拠になるのは再生のほうなので、進めながら常に確かめる。"""
import atexit
import multiprocessing as mp
import os
import sys
import zlib


def _run(jobs, results):
    sys.stdout = sys.stderr = open(os.devnull, 'w')
    from emu import Emu
    g = Emu()
    while True:
        more, crc = jobs.get()
        for b in more: g.step(b)
        results.put((g.frame, zlib.crc32(g.ram()) == crc))


class Shadow:
    def __init__(self):
        c = mp.get_context('spawn')
        self.jobs, self.results = c.Queue(), c.Queue()
        self.proc = c.Process(target=_run, args=(self.jobs, self.results), daemon=True)
        self.proc.start()
        atexit.register(self.close)
        self.sent = b''
        self.wait = {}             # フレーム -> 確かめ待ちの状態
        self.good = None           # 最後に一致した (フレーム, 状態, 控え)

    def feed(self, log, ram, snap, note):
        """巻き戻されることのない地点を渡す。"""
        if len(log) == len(self.sent): return
        if log[:len(self.sent)] != self.sent: raise ValueError('渡した後で巻き戻された')
        self.wait[len(log)] = snap, note
        self.jobs.put((log[len(self.sent):], zlib.crc32(ram)))
        self.sent = log

    def poll(self, block=False):
        """届いた結果を取り込む。全部一致なら True、ずれていれば False。"""
        while self.wait and (block or not self.results.empty()):
            frame, ok = self.results.get(timeout=120 + len(self.sent) / 500)
            s = self.wait.pop(frame)
            if not ok: return False
            self.good = (frame, *s)
        return True

    def close(self):
        self.jobs.cancel_join_thread()                 # 渡し切れていない入力を待って終われなくなるのを防ぐ
        if self.proc.is_alive(): self.proc.terminate()
