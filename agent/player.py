"""ボタン入力だけでゲームを進める層: 会話送り、移動、場所をまたぐ道順、戦闘。"""
import re
from collections import deque

from battle import Fighter
from game import Game

DIRS = [('U', 0, -1), ('D', 0, 1), ('L', -1, 0), ('R', 1, 0)]
FACE = {'up': 'U', 'down': 'D', 'left': 'L', 'right': 'R'}


class Stuck(Exception):
    pass


class Tired(Exception):
    """歩いている途中の連戦で弱った。"""


class Player(Fighter, Game):
    def __init__(self, *a):
        super().__init__(*a)
        self.answers = []          # 次に出る選択肢への答え（文字の一部か番号）
        self.heard = []            # 会話と選択の記録
        self.seen_people = {}      # 場所 -> 最後に見た人物の位置
        self.bad = set()           # 通れないと分かった (場所, x, y, 向き)。閉じていた扉は後で開くので、物語が進んだら忘れる
        self.turned = {}           # マス -> そこへ行って追い返された回数。物語が進んだら忘れる
        self.turned_at = None
        self.guards = {}           # 踏むと追い返す出来事 (場所, 番号) -> 回数。条件が続くかぎり避ける
        self.trace = None
        self.chooser = None        # 選択肢をでたらめに選ぶときの乱数
        self.exits = {m: self._exits(m) for m in self.names}
        self.where = {}            # 人物 -> [(場所, 位置, 条件)]
        for m, l in self.events.items():
            for name, box, conds, acts, *_ in l:
                for a in acts:
                    if a.startswith('create_npc '):
                        q = a.split(' ', 1)[1].split(',')
                        self.where.setdefault(q[0], []).append((m, (int(q[1]), int(q[2])), conds))
        self.links = self._links()
        self.link_vars = {l['var'] for l in self.links}

    def _exits(self, m):
        out = {}
        for name, box, conds, acts, *_ in self.events[m]:
            t = next((re.search(r'transition_teleport player,(\w+)\.tmx,(-?\d+),(-?\d+)', a) for a in acts if 'transition_teleport' in a), None)
            if not t or not any('is char_at player' in c for c in conds): continue
            if t[1] not in self.maps or m == t[1] and box == (0, 0, 1, 1): continue
            face = next((FACE[c.split(',')[1]] for c in conds if c.startswith('is char_facing player')), None)
            extra = [c for c in conds if 'char_at' not in c and 'char_facing' not in c]
            for i in range(box[2]):
                for j in range(box[3]):
                    out.setdefault((box[0] + i, box[1] + j), []).append((face, (t[1], int(t[2]), int(t[3])), extra))
        return out

    def _links(self):
        """選択肢で行き先を選ぶ乗り物（船、エレベータ）。"""
        out = []
        for m, l in self.events.items():
            to = {}
            for name, box, conds, acts, *_ in l:
                t = next((re.search(r'transition_teleport player,(\w+)\.tmx,(-?\d+),(-?\d+)', a) for a in acts if 'transition_teleport' in a), None)
                if not t or t[1] not in self.maps: continue
                for c in conds:
                    if c.startswith('is variable_set '): to.setdefault(c.split(' ')[2], (t[1], int(t[2]), int(t[3])))
            for i, (name, box, conds, acts, behav) in enumerate(l):
                a = next((a.split(' ', 1)[1] for a in acts if a.startswith('translated_dialog_choice')), None)
                if not a: continue
                opts, var = a.split(',')[:2]
                who = next((b.split(' ')[1] for b in behav if b.startswith('talk ')), None)
                if not who and not any('char_facing_tile' in c for c in conds): continue
                for k, v in enumerate(opts.split(':')):
                    t, ans = to.get(f'{var}:{v}'), [k]
                    if not t and v == '2floor': t, ans = to.get('passcode_color:blue'), [k, 4, 3]     # 病院の 2 階は暗証番号（青・10）が要る
                    if t: out.append({'map': m, 'var': var, 'who': who, 'box': box, 'conds': conds, 'answers': ans, 'to': t})
        return out

    def link_cells(self, l):
        """乗り物を使うときに立つマス -> 向くマス。"""
        m, (x, y, w, h) = l['map'], l['box']
        if not l['who']: return self.beside(m, [(x + a, y + b) for a in range(w) for b in range(h)])
        if m == self.map: at = [p for n, p in self.people().items() if n.split('#')[0] == l['who']]
        else: at = [p for q, p, c in self.where.get(l['who'], []) if q == m and all(self.holds(z) or 'char_exists' in z for z in c)]
        return self.beside(m, at, True)

    def ride(self, i):
        l, m, keep = self.links[i], self.map, self.answers
        near = self.link_cells(l)
        if self.pos not in near: return False
        self.answers = list(l['answers'])
        self.face(*near[self.pos])
        self.press('A', 3, 12)
        self.settle()
        self.answers = keep
        return self.map != m

    # ---- 押す・待つ
    def press(self, b, hold=3, after=10):
        self.step(b, hold)
        self.step('', after)

    def note(self, s):
        if not self.dry and (not self.heard or self.heard[-1] != s):
            self.heard.append(s)
            if self.trace: self.trace.write(f'{self.frame}\t{self.map}\t{s}\n'); self.trace.flush()

    def pick(self, k, cancel=False):
        """開いているリストの k 番目を選ぶ。"""
        for _ in range(60):
            opts, now = self.options()
            if now == k or self.ui != 1: break
            self.press('D' if now < k else 'U', 3, 5)
        self.press('A')

    def choose(self):
        """リストが出たときの答え。用意した答え、なければ Yes、なければ最後の項目。"""
        opts, now = self.options()
        if not opts: self.step('', 2); return      # まだ描かれていない
        if len(opts) == 5 and self.learning(opts): return
        if self.answers:
            a = self.answers.pop(0)
            k = a if isinstance(a, int) else next((i for i, o in enumerate(opts) if a.lower() in o.lower()), None)
            if k is None: raise Stuck(f'答え {a!r} が選択肢 {opts} に無い')
        elif self.chooser and opts and opts[-1] not in ('Back', 'Close'): k = self.chooser.randrange(len(opts))
        else: k = next((i for i, o in enumerate(opts) if o == 'Yes'), len(opts) - 1)
        self.note(f'[選択] {opts} -> {opts[k] if k < len(opts) else k}')
        self.pick(k)

    def screen_step(self):
        """画面に出ているものを 1 つ片づける。何も無ければ True。"""
        u = self.ui
        if u == 1: self.choose()
        elif u == 2: self.press('S')
        elif u == 3: self.fight()
        elif u == 4: self.press('B')
        elif u == 5:
            if self.in_battle: self.replace()
            else: self.press('B')
        elif u in (6, 7): self.press('B')
        elif u in (8, 9): self.press('A')
        elif self.talking:
            self.note(self.message())
            self.step('B', 2)
            self.step('', 2)
        else: return True
        return False

    def settle(self, limit=20000, free_for=12):
        """自分から動かない限り何も起きなくなるまで進める。"""
        free = calm = 0
        start = self.frame
        done = self.battles
        while free < free_for:
            if self.battles != done: done, start = self.battles, self.frame      # 戦闘は長くてもよい
            if self.screen_step() and not self.in_battle and not self.u16(0x7CD4) and not self.u16(0x390) and not self.moving:
                calm += 1
                free = free + 1 if not self.busy() or calm > 250 else 0
            else:
                free = calm = 0
            self.step('', 2)
            if self.frame - start > limit: raise Stuck(f'{self.map} {self.pos} で終わらない ui={self.ui} {self.message()}')
        self.seen_people[self.map] = set(self.people().values())

    def quiet(self):
        return not (self.ui or self.talking or self.in_battle or self.u16(0x7CD4) or self.u16(0x390) or self.moving)

    # ---- 追い返される場所
    def forget(self):
        """物語が進んだら、通れなかった場所も通れるかもしれないので忘れる。"""
        now = self.rd(0x488 + 72, 688 - 72) + self.rd(0x488 + 689, 1131 - 689)      # 688 は野生との勝敗。物語ではない
        if now != self.turned_at: self.turned, self.bad, self.turned_at = {}, set(), now

    def pushed(self, t):
        self.forget()
        if self.map in {to[0] for _, to, _ in self.exits[t[0]].get(t[1:], ())}: return      # 出入口を通っただけ
        here = [(n, conds, ' '.join(acts)) for n, (_, (x, y, w, h), conds, acts, *_) in enumerate(self.events[t[0]])
                if x <= t[1] < x + w and y <= t[2] < y + h and any(c.startswith('is char_at player') for c in conds)]
        # 出入口なら、追い返したのは行き先の側。物語が進めば通れるので、消えない guards には入れない
        if not any('transition_teleport' in acts for _, _, acts in here):
            for n, conds, acts in here:
                if 'add_tracker' in acts or 'random_encounter' in acts: continue       # 広い範囲を覆うだけで、追い返さない
                if all(self.holds(c) for c in conds):
                    self.guards[t[0], n] = self.guards.get((t[0], n), 0) + 1
                    return
        self.turned[t] = self.turned.get(t, 0) + 1

    # ---- 道順
    def cells(self, m):
        if m == self.map:
            d = self.maps[m]
            raw = self.rd(0x7042, 2 * d['w'] * d['h'])
            return [int.from_bytes(raw[i:i + 2], 'big') for i in range(0, len(raw), 2)]
        col = self.maps[m]['col']
        # 入ると仕切りが外れる場所は、外れた形で見る（world.c の remove_collision と同じ）
        if any('remove_collision' in a.split(' ')[0] and all(self.holds(c) for c in e[2]) for e in self.events[m] for a in e[3]):
            return [0xFF if v & 0x4000 else v for v in col]
        return col

    def route(self, goal, across=True, swim=None, memory=True, avoid=()):
        """goal((場所, x, y)) が真になる所までの [(操作, 着く場所)]。"""
        return self.flood(goal, across, swim, memory, avoid)

    def reachable(self, **k):
        """今行ける全部のマス。近い順に並ぶ。"""
        return self.flood(None, **k)

    def flood(self, goal, across=True, swim=None, memory=True, avoid=()):
        swim = self.swimming or self.item('surfboard') if swim is None else swim
        self.forget()
        avoid = {c for c, n in self.turned.items() if n > 1} | set(avoid)
        facing = set()             # (マス, 向き)。その向きで入る・出ると追い返される
        for (m, i), n in self.guards.items():
            _, (x, y, w, h), conds, *_ = self.events[m][i]
            if n < 2 or not all(self.holds(c) for c in conds): continue
            area = {(m, x + a, y + b) for a in range(w) for b in range(h)}
            # 向きの条件があれば、その向きで動くときだけふさぐ。全部ふさぐと、中に居るとき外へ戻れない
            face = [FACE[c.rsplit(',', 1)[1]] for c in conds if c.startswith('is char_facing player,')]
            if face: facing |= {(c, face[0]) for c in area}
            else: avoid |= area
        start = (self.map, *self.pos)
        prev = {start: None}
        q = deque([start])
        info = {}
        def get(m):
            if m not in info:
                d = self.maps[m]
                people = set(self.people().values()) if m == start[0] else self.seen_people.get(m, set()) if memory else set()
                ex = {}
                for c, l in self.exits[m].items():
                    ok = [(f, t) for f, t, conds in l if all(self.holds(x) for x in conds)]
                    if ok: ex[c] = ok
                lk = {}
                for i, l in enumerate(self.links):
                    if l['map'] == m != l['to'][0] and all(self.holds(z) for z in l['conds']):
                        for c in self.link_cells(l): lk.setdefault(c, []).append(i)
                info[m] = d['w'], d['h'], self.cells(m), people, ex, lk
            return info[m]
        while q:
            c = q.popleft()
            m, x, y = c
            w, h, col, people, ex, lk = get(m)
            came = prev[c][1] if prev[c] else None
            # 歩いて踏むと場所が変わるマスには立ち止まれないので、着いたことにしない
            gone = came and came[0] == 'walk' and any(f in (None, came[1]) for f, t in ex.get((x, y), ()))
            if goal and not gone and goal(c):
                out = []
                while prev[c]:
                    p, op = prev[c]
                    out.append((op, c))
                    c = p
                return out[::-1]
            if (x, y) in ex:
                if across:
                    for f, t in ex[x, y]:
                        if t not in prev and (m, x, y, 'exit') not in self.bad:
                            if t in avoid: continue
                            prev[t] = c, ('exit', f)
                            q.append(t)
                # 向きの条件がある出口は、その向きで入ったときだけ場所が変わる
                if c != start and any(f is None or came == ('walk', f) for f, t in ex[x, y]): continue
            for i in lk.get((x, y), ()) if across else ():
                t = self.links[i]['to']
                if t not in prev and t not in avoid and (m, x, y, i) not in self.bad:
                    prev[t] = c, ('link', i)
                    q.append(t)
            for d, (n, dx, dy) in enumerate(DIRS):
                a, b, e = x, y, d
                dive = False
                for _ in range(40):
                    i, j = a + dx, b + dy
                    if not (0 <= i < w and 0 <= j < h) or (i, j) in people: break
                    now, nxt = col[b * w + a], col[j * w + i]
                    if not now >> (4 + e) & 1 or not nxt >> e & 1 or (nxt & 0x2000 and not swim): break
                    a, b = i, j
                    if nxt & 0x2000 and not now & 0x2000: dive = True; break
                    if not nxt & 0xF00: break
                    s = nxt >> 8 & 15          # 段差や滑る床は押し出される
                    if not s & (s - 1): e = {1: 0, 2: 1, 4: 2, 8: 3}[s]
                    dx, dy = DIRS[e][1:]
                t = m, a, b
                if t in prev or (a, b) == (x, y) or (m, x, y, n) in self.bad or t in avoid: continue
                if (t, n) in facing or c != start and (c, n) in facing: continue
                prev[t] = c, ('swim' if dive else 'walk', n)
                q.append(t)
        return None if goal else prev

    def walk(self, d):
        s, m = self.pos, self.map
        for _ in range(40):
            self.step(d + 'B', 1)
            if self.pos != s or self.map != m: break
        for _ in range(200):
            if not self.moving: break
            self.step('', 1)
        self.step('', 2)
        return self.pos != s or self.map != m

    def dive(self, d):
        """水の前でサーフボードを使う。"""
        m, s = self.map, self.pos
        for _ in range(6):
            if self.facing == d: break
            self.press(d, 2, 4)
        self.press('A', 3, 12)
        self.settle()
        return self.map != m or self.pos != s

    rest_at = 0                    # 歩く途中の戦闘の後、体力の割合がこれを切ったら切り上げる

    def follow(self, goal, what, across=True, tries=60, **k):
        """goal に着くまで、引き直しながら歩く。"""
        fails = 0
        missed = {}                # (どこから, 着くはずの所) -> 違う所に着いた回数
        self.settle()
        while True:
            here = self.map, *self.pos
            if goal(here): return
            p = self.route(goal, across, **k)
            if p is None:
                fails += 1
                self.seen_people = {}
                if fails > tries // 4: raise Stuck(f'{what} への道が無い（{here}）')
                self.step('', 40); self.settle()
                continue
            for op, t in p:
                if op[0] == 'exit': ok = self.leave(op[1])
                else: ok = {'swim': self.dive, 'link': self.ride, 'walk': self.walk}[op[0]](op[1])
                fought = self.battles
                if not self.quiet(): self.settle()
                if self.battles != fought and self.health() < self.rest_at: raise Tired
                if not ok or (self.map, *self.pos) != t:
                    if ok:
                        self.pushed(t)
                        missed[here, t] = n = missed.get((here, t), 0) + 1
                        if n > 8: raise Stuck(f'{what} へ行けず同じ所を回っている（{here} から {t}）')
                    break
            else: continue
            if not ok:
                fails += 1
                if fails % 6 == 5:
                    self.forget()          # 先に忘れておかないと、次の道順で今足した分まで消える
                    self.bad.add((*here, 'exit') if op[0] == 'exit' else (self.map, *self.pos, op[1]))
                if fails > tries: raise Stuck(f'{what} へ進めない（{self.map} {self.pos}）')
                self.settle()

    def leave(self, d):
        """通路のマスの上から次の場所へ出る。"""
        m, s = self.map, self.pos
        for _ in range(12):
            if d: self.step(d, 4)
            self.step('', 8)
            if self.map != m or self.u16(0x390): break
            if not self.quiet(): self.settle()
            if self.pos != s: break
        self.settle()
        return self.map != m or self.pos != s

    def health(self):
        """手持ちの体力の割合（レベルで重みづけ）。"""
        p = self.party()
        return sum(m['hp'] / m['max'] * m['level'] for m in p) / max(1, sum(m['level'] for m in p))

    # ---- 目的のある動き
    def go(self, m, x=None, y=None, **k):
        m = full(m)
        if x is None: self.follow(lambda c: c[0] == m, m, **k)
        else: self.follow(lambda c: c == (m, x, y), f'{m} ({x},{y})', **k)

    def face(self, x, y):
        a, b = self.pos
        d = 'L' if x < a else 'R' if x > a else 'U' if y < b else 'D'
        for _ in range(6):
            if self.facing == d: return
            self.press(d, 2, 4)

    def beside(self, m, cells, counter=False):
        """マスの隣（counter なら、進めないマスを挟んだ向かいも）: 立つマス -> 目当てのマス。"""
        d = self.maps[m]
        out = {}
        for x, y in cells:
            for _, dx, dy in DIRS:
                out.setdefault((x + dx, y + dy), (x, y))
        if counter:
            for x, y in cells:
                for _, dx, dy in DIRS:
                    a, b = x + dx, y + dy
                    if 0 <= a < d['w'] and 0 <= b < d['h'] and not d['col'][b * d['w'] + a] & 15: out.setdefault((a + dx, b + dy), (x, y))
        return out

    def use(self, *cells, m=None, counter=False):
        """どれかのマスの隣に立ち、そちらを向いて A。"""
        m = full(m) if m else self.map
        near = self.beside(m, cells, counter)
        self.follow(lambda c: c[0] == m and c[1:] in near, f'{m} {cells[:3]} の隣')
        self.face(*near[self.pos])
        self.press('A', 3, 12)

    def talk(self, npc, *answers, m=None):
        npc = npc if npc in self.npcs else full(npc)
        if m: self.go(m)
        for _ in range(40):
            self.settle()
            p = self.people().get(npc)
            if not p: raise Stuck(f'{npc} が {self.map} にいない（いるのは {list(self.people())}）')
            self.answers = list(answers)
            n = len(self.heard)
            try: self.use(p, counter=True)
            except Stuck:
                self.answers = []
                raise
            if not self.quiet() or self.busy():
                self.settle()
                self.answers = []
                return self.heard[n:]
        raise Stuck(f'{npc} と話せない')

    def event(self, m, name, nth=0):
        l = [e for e in self.events[full(m)] if e[0] == name]
        if len(l) <= nth: raise KeyError(f'{m} に出来事 {name!r} が無い: {[e[0] for e in self.events[full(m)]]}')
        return l[nth]

    def box(self, m, name, nth=0):
        x, y, w, h = self.event(m, name, nth)[1]
        return [(x + i, y + j) for i in range(w) for j in range(h)]

    def look(self, m, name, *answers, nth=0):
        """出来事のあるものの前に立って調べる。"""
        self.answers = list(answers)
        self.use(*self.box(m, name, nth), m=m)
        self.settle()
        self.answers = []

    def stand(self, m, name, *answers, nth=0):
        """出来事のあるマスに乗る。"""
        self.answers = list(answers)
        cells = {(full(m), *c) for c in self.box(m, name, nth)}
        self.follow(lambda c: c in cells, f'{m} {name}')
        self.settle()
        self.answers = []


def full(n):
    return n if n.startswith('spyder_') or n in ('?',) else 'spyder_' + n
