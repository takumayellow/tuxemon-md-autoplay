"""あとから作れない記録（試した手、負けた試合、目的の移り変わり）を runs/record/ に残す。"""
import base64
import json
import time
import zlib
from pathlib import Path


class Record:
    def __init__(self, path):
        self.dir = Path(path)
        self.dir.mkdir(parents=True, exist_ok=True)

    def add(self, name, g, **k):
        """crc はその時点までの入力の印。最終的な通しに残った行かどうかを見分ける。"""
        k = {'frame': g.frame, 'crc': zlib.crc32(g.log), 'map': g.map, 'time': time.strftime('%Y-%m-%dT%H:%M:%S'), **k}
        with open(self.dir / f'{name}.jsonl', 'a', encoding='utf8') as f: f.write(json.dumps(k, ensure_ascii=False) + '\n')

    def keep(self, g, kind, name=''):
        n = len(list(self.dir.glob(f'{kind}_*.st'))) + 1
        p = self.dir / f'{kind}_{n:03}_{name or g.map[7:]}.st'
        g.save(p)
        return p.name

    def tries(self, g, level, snaps, jobs, res):
        """先読み 1 回ぶん。局面ごとに 1 行。"""
        for s in snaps:
            g.restore(s)
            l = [{'move': c, 'wait': w * 7, 'value': round(r[0], 3), 'end': r[1], 'result': r[4], 'input': base64.b64encode(zlib.compress(r[3])).decode()}
                 for (q, c, w), r in zip(jobs, res) if q is s and r and not isinstance(r, str)]
            self.add('battle', g, level=level, foe=[(m['slug'], m['level'], m['hp'], m['max']) for m in g.foes()],
                     own=[(m['slug'], m['level'], m['hp'], m['max']) for m in g.party()], tries=l)
