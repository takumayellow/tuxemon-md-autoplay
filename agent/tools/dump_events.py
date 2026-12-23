"""全マップの出来事と文章を 1 つの読めるテキストに書き出す (攻略の下調べ用)。

使い方: PYTHONUTF8=1 python agent/tools/dump_events.py <vendor/port> <出力先>
"""
import os
import re
import sys

port, out = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
os.chdir(port)
sys.path.insert(0, os.path.join(port, 'tools'))
from common import map_events, map_names, po  # noqa: E402

T = po()
with open(out, 'w', encoding='utf-8') as f:
    for m in map_names():
        f.write(f'\n######## {m}\n')
        for i, (name, box, cond, act, behav) in enumerate(map_events(m)[1]):
            f.write(f'{m}#{i} "{name}" @{tuple(box)}\n')
            for c in list(behav) + list(cond):
                f.write(f'    ? {c}\n')
            for a in act:
                keys = [k for k in re.split(r'[ ,:]+', str(a)) if k in T and ('_' in k)]
                f.write(f'    > {a}' + ''.join(f'   «{T[k][:160]!r}»' for k in keys if T[k] != k) + '\n')
