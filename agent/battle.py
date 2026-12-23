"""戦闘: 各手を実際に試して状態を戻す先読みで決める。"""

BATTLE, SIDE0, SIDE1 = 0x300, 0x304, 0x336
RESULT = 0x2F8
WON, LOST, DRAW, RAN = 1, 2, 3, 4
POTIONS = ['potion', 'super_potion', 'mega_potion', 'imperial_potion', 'tea', 'cureall']


class Lost(Exception):
    pass


class Fighter:
    dry = 0                        # 先読みの最中は正
    want = None                    # 捕まえたい相手（slug の集合）
    flee = False                   # 野生からは逃げる
    levels = ((1, 1), (3, 1), (3, 5), (5, 10))   # 強さの段階: (待ち方の数, 残す局面の数)
    start_level = 0
    battles = 0
    budget = 260                   # 1 戦の手数の上限

    @property
    def in_battle(self): return self.u16(BATTLE) != 0

    # ---- 画面の操作
    def cursor_row(self):
        for y, s in enumerate(self.screen()):
            if '\x7f' in s: return y, s[s.index('\x7f') + 1:].split('  ')[0].strip()
        return None, ''

    def menu(self, k):
        """戦闘の最初のメニュー（0 戦う 1 バッグ 2 交代 3 逃げる）。"""
        for b in ('R' if k & 1 else 'L', 'D' if k > 1 else 'U'): self.press(b, 2, 2)
        self.press('A', 2, 4)

    def wait_ui(self, *want, n=200):
        for _ in range(n):
            if self.ui in want: return True
            self.step('', 1)
        return False

    def do_move(self, k):
        self.menu(0)
        if not self.wait_ui(4, n=60): return False
        if k is not None:
            for b in ('U' if k < 2 else 'D', 'R' if k & 1 else 'L'): self.press(b, 2, 2)
            if k == 1 or k == 2: self.press('U' if k < 2 else 'D', 2, 2)
        self.press('A', 2, 4)
        return True

    def pick_member(self, k):
        if not self.wait_ui(5): return False
        for _ in range(8):
            y, _ = self.cursor_row()
            if y is None: self.step('', 2); continue
            if y == 4 + 4 * k: break
            self.press('D' if y < 4 + 4 * k else 'U', 2, 3)
        self.press('A', 2, 4)
        return True

    def do_swap(self, k):
        self.menu(2)
        return self.pick_member(k)

    def find_item(self, slug):
        """開いているバッグの中で品物にカーソルを合わせる。"""
        name = self.text(self.db['item'][slug].get('name') or slug)
        for _ in range(6):
            seen = set()
            for _ in range(80):
                y, s = self.cursor_row()
                s = s.split('  ')[0].strip()
                if s and name.startswith(s[:22]) and (len(s) >= 20 or s == name[:len(s)] and len(s) >= min(len(name), 20)): return True
                if y is None or not s or s in seen: break
                seen.add(s)
                self.press('D', 2, 4)
            self.press('R', 2, 6)
        return False

    def do_item(self, slug, k=None):
        self.menu(1)
        if not self.wait_ui(6): return False
        if not self.find_item(slug):
            self.press('B'); self.wait_ui(3)
            return False
        self.press('A', 2, 4)
        return True if k is None else self.pick_member(k)

    def perform(self, c):
        kind, arg = c[0], c[1]
        return {'move': lambda: self.do_move(arg), 'swap': lambda: self.do_swap(arg), 'run': lambda: (self.menu(3), True)[1],
                'heal': lambda: self.do_item(*arg), 'ball': lambda: self.do_item(arg)}[kind]()

    # ---- 手の候補と局面の値
    def active(self):
        a = self.u16(SIDE0 + 2)
        return (a - 0x488 - 1916) // 66 if a else 0

    def foe_index(self): return max(0, (self.u16(SIDE1 + 2) - 0x2080) // 66)

    def matchup(self, me, foe):
        """相性と技から見た、1 ターンに与える割合 - 受ける割合 の目安。"""
        def rate(a, b):
            best = 0
            for t in a['moves']:
                d = self.db['technique'][t]
                if not d.get('power'): continue
                mult = 1
                for x in d['types']:
                    for y in self.db['monster'][b['slug']]['types']: mult *= self.against(x, y)
                r = d['range']
                atk = a['stat'][4] if r in ('ranged', 'reach') else a['stat'][3]
                df = b['stat'][1] if r in ('ranged', 'reach', 'touch') else b['stat'][0]
                n = d['power'] * mult * atk * (7 + a['level']) / max(1, df) * d['accuracy'] / (1 + 0.25 * d['recharge'])
                best = max(best, n)
            return best / max(1, b['max'])
        return rate(me, foe) * me['hp'] / me['max'] - rate(foe, me)

    def against(self, a, b):
        return next((x['multiplier'] for x in self.db['element'][a]['types'] if x['against'] == b), 1)

    def candidates(self):
        p = self.party()
        i = self.active()
        me, foe = p[i], self.foes()[self.foe_index()]
        cool = self.rd(SIDE0 + 6, 4)
        out = [('move', k) for k in range(len(me['moves'])) if not cool[k]] or [('move', None)]
        others = [(self.matchup(m, foe), k) for k, m in enumerate(p) if k != i and m['hp'] > 0]
        others.sort(reverse=True)
        base = self.matchup(me, foe)
        out += [('swap', k) for v, k in others[:2] if v > base]
        bag = self.bag()
        if me['hp'] < 0.55 * me['max']:
            pot = [t for t in POTIONS if bag.get(t)]
            if pot and self.use_potions: out.append(('heal', (pot[0], i)))
        if self.wild_battle:
            if self.want and foe['slug'] in self.want:
                balls = [b for b in bag if b.startswith('tuxeball')]
                if balls: out.append(('ball', balls[0]))
            out.append(('run', None))
        return out

    use_potions = True

    @property
    def wild_battle(self): return self.u16(0x2FE) != 0

    def worth(self):
        """今の局面の値。大きいほど良い。"""
        own = self.party()
        top = max(m['level'] for m in own)
        a = sum((m['hp'] / m['max'] + (0.35 if m['hp'] else 0)) * (0.25 + 0.75 * m['level'] / top) for m in own)
        b = sum(m['hp'] / m['max'] + (0.35 if m['hp'] else 0) for m in self.foes())
        if not self.in_battle or self.u16(RESULT):
            r = self.u16(RESULT) or self.last_result
            if r == LOST or not any(m['hp'] for m in own): return -100
            if r == WON:
                if self.goal_size: return 130 + a if len(own) >= self.goal_size else -10
                return 100 + a
            if r == RAN: return a - b * 0.2 if self.flee else a - 1.3 * b - 0.3     # 逃げたくないときは、続けるより低くする
            if r == DRAW: return -50
        return a - 1.15 * b - 0.05 * (own[self.active()]['status'] != 0)

    last_result = 0
    goal_size = 0                  # 捕まえようとしているときの、捕まえた後の手持ちの数

    def advance(self, limit=9000):
        """手を出したあと、次に手を選ぶ所か戦闘の終わりまで進める。"""
        start = self.frame
        self.last_result = 0
        while self.frame - start < limit:
            u = self.ui
            if not self.in_battle: return 'end'
            r = self.u16(RESULT)
            if r: self.last_result = r
            if u == 3: return 'turn'
            if u == 5: self.replace()
            elif u == 1: self.choose()
            elif u: self.screen_step()
            elif self.talking: self.step('B', 2); self.step('', 2)
            else: self.step('', 2)
        return 'stuck'

    def replace(self):
        """倒れた後の交代。"""
        p = self.party()
        foe = self.foes()[self.foe_index()]
        i = self.active()
        l = [(self.matchup(m, foe), k) for k, m in enumerate(p) if m['hp'] > 0 and k != i]
        self.pick_member(max(l)[1] if l else 0)

    rec = None                     # 記録係
    worst = None                   # 負けた探索で最後に見ていた局面
    pool = None                    # 先読みを分担するプロセス（無ければ自分だけで行う）

    def tries(self, snaps, waits):
        """各局面から指せる手を全部試し、(値, 手, 終わったか, 状態, 結果) を良い順に返す。"""
        jobs = []
        for s in snaps:
            self.restore(s)
            jobs += [(s, c, w) for c in self.candidates() for w in range(waits)]
        if self.pool: res = self.pool.map([(s[0], *c, w, self.use_potions, self.want, self.goal_size, self.flee) for s, c, w in jobs])
        else: res = [self.trial(*j) for j in jobs]
        if self.rec: self.rec.tries(self, (waits, len(snaps)), snaps, jobs, res)
        out = []
        bad = [(c, r) for (s, c, w), r in zip(jobs, res) if isinstance(r, str)]
        for c, r in bad: print('先読みの失敗', c, r, flush=True)
        if bad and len(bad) == len(jobs): raise RuntimeError('先読みが全部失敗した')
        for (s, c, w), r in zip(jobs, res):
            if isinstance(r, str): continue
            if r: out.append((r[0], c, r[1], (r[2], s[1], s[2] + r[3]), r[4]))
        out.sort(key=lambda t: -t[0])
        return out

    def trial(self, s, c, w):
        self.restore((s[0], b'', b''))
        self.step('', w * 7)
        if not self.perform(c): return None
        r = self.advance()
        if r == 'stuck': return None
        raw, _, tail = self.snapshot()
        return self.worth(), r == 'end', raw, tail, self.last_result

    team = 3                       # 手持ちがこの数になるまで捕まえる

    def fight(self):
        """手を選ぶ画面から戦闘の終わりまで。負けたら段階を上げてやり直す。"""
        self.flatten()
        if self.want and len(self.party()) >= self.team: self.want = None
        start = self.snapshot()
        foes = [(m['slug'], m['level']) for m in self.foes()]
        if self.wild_battle and self.flee and not (self.want and foes[0][0] in self.want):
            for _ in range(8):
                self.menu(3)
                if self.advance() == 'end': break
            if not self.in_battle and self.last_result != LOST: return
            self.restore(start)
        before_party = self.party()
        before = sum(m['hp'] for m in self.party())
        if self.wild_battle and self.want and foes[0][0] in self.want and len(self.party()) < 6 and any(b.startswith('tuxeball') for b in self.bag()):
            self.goal_size = len(self.party()) + 1
            self.dry += 1
            try: r = self.search(start, 4, 1, 8)
            finally: self.dry -= 1; self.goal_size = 0
            if len(self.party()) > len(before_party) and self.confirm(start):
                self.note(f'[捕獲] {foes}')
                return
            self.restore(start)
        for waits, width in self.levels[self.start_level:]:
            self.dry += 1
            try: r = self.search(start, waits, width)
            finally: self.dry -= 1
            if r in (WON, RAN) and self.confirm(start): break
        else:
            if self.rec and self.worst:
                self.restore(self.worst)
                self.rec.keep(self, 'lost')
            self.restore(start)
            raise Lost(f'{foes} に勝てない（手持ち {[(m["slug"], m["level"], m["hp"]) for m in self.party()]}）')
        self.battles += 1
        own = self.party()
        self.note(f'[戦闘] {foes} 結果 {r} 段階 {waits},{width} 残り体力 {sum(m["hp"] for m in own)}/{before} レベル {[m["level"] for m in own]}')

    def confirm(self, start):
        """見つけた手順を戦闘の始めから一続きに入力し直し、その結果のほうを採る。

        状態の復元では戻らない内部状態がわずかにあり、先読みをつないだ結果は、まれに一続きの入力とずれる。"""
        want = [m['hp'] for m in self.party()]
        tail = self.log[len(start[1]) + len(start[2]):]
        self.restore(start)
        for b in tail: self.step(b)
        return not self.in_battle and [m['hp'] for m in self.party()] == want

    def search(self, start, waits, width, budget=None):
        beam = [start]
        for turn in range(budget or self.budget):
            nxt = self.tries(beam, waits)
            if not nxt: return LOST
            best = nxt[0]
            self.worst = best[3]
            if best[2]:
                self.restore(best[3])
                return best[4] or WON
            if best[0] <= -50: return LOST
            beam, seen = [], set()
            for v, c, end, s, r in nxt:
                k = round(v, 2)
                if end or k in seen: continue
                seen.add(k)
                beam.append(s)
                if len(beam) >= width: break
            if not beam: return LOST
        return LOST

    # ---- 技を覚える
    def rating(self, m, moves):
        """技の組の良さ。強い順に重みを下げ、同じ属性の重なりは割り引く。"""
        l = []
        for t in moves:
            d = self.db['technique'][t]
            p = (d.get('power') or 0) * d['accuracy'] if any(e['type'] == 'damage' for e in d['effects']) else 0
            atk = m['stat'][4] if d['range'] in ('ranged', 'reach') else m['stat'][3]
            l.append((p * atk / (1 + 0.15 * d['recharge']), tuple(d['types'])))
        l.sort(reverse=True)
        s, types = 0, set()
        for (p, t), w in zip(l, (1, .8, .6, .4)):
            s += p * w * (0.8 if t in types else 1)
            types.add(t)
        return s

    def learning(self, opts):
        """5 項目のリストが「技を忘れさせる」ものなら答えて True。"""
        for m in self.party():
            names = [self.text(t) for t in m['moves']]
            if len(names) == 4 and all(a[:8] == b[:8] for a, b in zip(names, opts)): break
        else: return False
        lv = [v['technique'] for v in self.db['monster'][m['slug']]['moveset'] if v['level_learned'] <= m['level'] and v['technique'] not in m['moves']]
        msg = self.message()
        new = next((t for t in sorted(self.db['technique'], key=lambda t: -len(self.text(t))) if self.text(t).lower() in msg.lower() and t not in m['moves']), None) or (lv[-1] if lv else None)
        if not new: self.pick(4); return True
        sets = [(self.rating(m, m['moves']), 4)] + [(self.rating(m, m['moves'][:k] + [new] + m['moves'][k + 1:]), k) for k in range(4)]
        k = max(sets)[1]
        self.note(f'[技] {m["slug"]} {new} <- {m["moves"][k] if k < 4 else "覚えない"}')
        self.pick(k)
        return True
