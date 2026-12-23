"""まだ起きていない出来事のうち、条件がそろっていて行けるものを近い順に片づける。

出来事の一覧（場所・条件・起こること）は移植版のデータから読む。ゲームへは歩く・話す・調べるの
ボタン入力だけで働きかける。"""
import random
from copy import deepcopy
import time

from battle import Lost
from game import G, MON
from player import Player, Stuck, Tired
from shadow import Shadow

SKIP_VARS = {'party_lost_hp', 'add_monster', 'techchoice', 'selltuxemon'}
COSTLY = {'barmaid_monsters', 'barmaid_starry', 'barmaid_trepidation', 'paygallery', 'paymuseum', 'chooses'}   # 金を使う。後回し
SKIP_ACTS = {'trading', 'access_pc', 'daycare', 'rename_player', 'rename_monster', 'modify_bill', 'get_player_monster'}


class Explorer(Player):
    def __init__(self, *a):
        super().__init__(*a)
        self.tried = {}            # 出来事 -> 試した回数
        self.hard = {}             # 出来事 -> 挑むのに必要な最高レベル
        self.tried_at = None
        self.waiting = []
        self.miles = {}            # 物語の変数 -> 節目の名前
        self.done = []             # 済んだ節目
        self.kept = set()          # 詰まった所を残した出来事
        self.never = set()         # やらない出来事 (場所, 番号)
        self.rng = random.Random(1)
        self.t0 = time.time()

    def memo(self): return {k: deepcopy(getattr(self, k)) for k in ('tried', 'hard', 'never', 'tried_at', 'heard', 'guards', 'done')}

    def resume(self, path):
        for k, v in (self.load(path) or {}).items(): setattr(self, k, v)
        self.guards = {k: n for k, n in self.guards.items() if not any('transition_teleport' in a for a in self.events[k[0]][k[1]][3])}

    def tell(self, *a): print(f'{time.time() - self.t0:.0f}s f{self.frame}', *a, flush=True)

    # ---- 何が起きる出来事か
    def gain(self, acts):
        """この出来事で新しく起きること。無ければ空。"""
        out = []
        if 'translated_dialog spyder_route3_boulder' in acts:      # ハンマーを持って A を押すと岩が壊れる
            return ['hammer'] if self.item('sledgehammer') and self.var('spyder_boulder') != 'remove_entity' else []
        for a in acts:
            k, _, r = a.partition(' ')
            q = r.split(',')
            if k in SKIP_ACTS or k == 'quarantine' and q[2] == 'in': return []
            if k == 'quarantine':
                # 誰も預けられていないとき、先に話すと戻す機会を失う。ただし没収が済んでいるなら、
                # 全員を戻す出来事（治療薬）は待っても意味が無く、話を進めるのに要る
                if not self.u16(G + 46) and (len(q) > 3 or self.var('confiscation_done') != 'yes'): return []
                out.append('quarantine')
            if k == 'set_variable':
                for z in q:
                    n, _, v = z.partition(':')
                    if n in self.vars and n not in SKIP_VARS and str(self.var(n)) != v: out.append(z)
            elif k == 'translated_dialog_choice':
                if q[-1] in self.vars and not q[-1].endswith('_yn') and q[-1] not in self.link_vars | SKIP_VARS: out.append('?' + q[-1])
            elif k in ('start_battle', 'start_double_battle') and q[1] in self.npcs:
                if self.outcome(q[1]) != 1: out.append('vs ' + q[1])
            elif k == 'add_item' and not (len(q) > 1 and q[1].startswith('-')): out.append('item ' + q[0])
            elif k == 'add_monster' and len(q) < 4 or k in ('add_tech', 'wild_encounter', 'set_random_variable'): out.append(k + ' ' + q[0])
        return out

    def kind(self, conds, behav):
        t = next((b.split(' ')[1] for b in behav if b.startswith('talk ')), None)
        if t: return 'talk', t
        if any('char_facing_tile' in c for c in conds): return 'look', None
        if any(c.startswith('is char_at player') for c in conds): return 'step', None
        return 'auto', None

    def tasks(self):
        """今できる見込みのある出来事: (場所, 番号, 種類, 相手, 得るもの, 目当てのマス)。"""
        out = []
        for m, l in self.events.items():
            for i, (name, box, conds, acts, behav) in enumerate(l):
                if (m, i) in self.never or any(a.startswith(('transition_teleport', 'random_encounter')) for a in acts): continue
                g = self.gain(acts)
                if not g: continue
                k, who = self.kind(conds, behav)
                if not all(self.holds(c) for c in conds): continue
                cells = {(box[0] + a, box[1] + b) for a in range(box[2]) for b in range(box[3])}
                if k == 'talk':
                    if m == self.map: cells = {p for n, p in self.people().items() if n.split('#')[0] == who}
                    else: cells = {p for q, p, c in self.where.get(who, []) if q == m and all(self.holds(x) or 'char_exists' in x for x in c)}
                    if not cells: continue
                if k in ('talk', 'look'): cells = self.beside(m, cells, k == 'talk')
                if k == 'auto': cells = None
                out.append((m, i, k, who, g, cells))
        return out

    def next_task(self):
        reach = self.reachable()
        order = {c: i for i, c in enumerate(reach)}
        first = {}
        for c in reach: first.setdefault(c[0], order[c])
        best = None
        top = max((m['level'] for m in self.party()), default=0)
        wait = []
        for t in self.tasks():
            m, i, k, who, g, cells = t
            if cells is None: d = first.get(m)
            else: d = min((order[(m, *c)] for c in cells if (m, *c) in order), default=None)
            if d is None: continue
            n = self.tried.get((m, i), 0)
            if n >= 3: continue
            if self.hard.get((m, i), 0) > top: wait.append((self.hard[m, i], t)); continue
            v = d + 6000 * n + 20000 * any(x[1:] in COSTLY for x in g) - 30000 * ('quarantine' in g)
            if best is None or v < best[0]: best = v, t
        self.waiting = sorted(wait, key=lambda w: w[0])
        return best[1] if best else None

    def known_answer(self, m, i):
        """正解の番号。「この答えになるまで聞く」条件が付いた問いは、その答えが正解。"""
        _, _, conds, acts, *_ = self.events[m][i]
        ask = [a.split(' ', 1)[1].split(',') for a in acts if a.startswith('translated_dialog_choice ')]
        if len(ask) != 1: return []
        opts, var = ask[0][0].split(':'), ask[0][1]
        if 'yes' in opts: return []
        return [k for k, o in enumerate(opts) if f'not variable_set {var}:{o}' in conds][:1]

    def attempt(self, t):
        m, i, k, who, g, cells = t
        n = self.tried.get((m, i), 0)
        self.tried[m, i] = n + 1
        self.answers = []
        self.chooser = None if n == 0 else self.rng
        name = self.events[m][i][0]
        nth, say = [e[0] for e in self.events[m][:i]].count(name), self.known_answer(m, i) if n == 0 else []
        try:
            if k == 'talk': self.talk(who, *say, m=m)
            elif k == 'look': self.look(m, name, *say, nth=nth)
            elif k == 'step': self.stand(m, name, *say, nth=nth)
            else: self.go(m); self.settle()
        finally: self.chooser = None

    # ---- 回復と鍛錬
    def heal(self):
        """一番近い回復できる所で休む。"""
        reach = self.reachable()
        order = {c: i for i, c in enumerate(reach)}
        best = []
        for m, l in self.events.items():
            for i, (name, box, conds, acts, behav) in enumerate(l):
                if not any(a.startswith('set_monster_health') for a in acts) or any('start_battle' in a or 'set_variable' in a for a in acts): continue
                k, who = self.kind(conds, behav)
                if k not in ('talk', 'look', 'step') or not all(self.holds(c) for c in conds): continue
                cells = {(box[0] + a, box[1] + b) for a in range(box[2]) for b in range(box[3])}
                if k == 'talk': cells = {p for q, p, c in self.where.get(who, []) if q == m}
                goal = self.beside(m, cells, k == 'talk') if k != 'step' else cells
                d = min((order[(m, *c)] for c in goal if (m, *c) in order), default=None)
                if d is not None: best.append((d + 3000 * self.tried.get((m, i, 'heal'), 0), m, i, k, who, name))
        for d, m, i, k, who, name in sorted(best)[:6]:
            nth = [e[0] for e in self.events[m][:i]].count(name)
            try:
                if k == 'talk': self.talk(who, m=m)
                elif k == 'look': self.look(m, name, nth=nth)
                else: self.stand(m, name, nth=nth)
            except Stuck as e: self.tell('回復に失敗', m, name, e)
            if self.health() > 0.99: self.tell('回復', m); return True
            self.tried[m, i, 'heal'] = self.tried.get((m, i, 'heal'), 0) + 1
        return False

    def stored(self): return [self.mon_at(G + 2312 + MON * i) for i in range(self.u16(G + 42))]

    def arrange(self):
        """箱に、手持ちの上位 3 匹に入る仲間がいれば、パソコンで引き出す（満員なら一番弱い仲間を預ける）。"""
        box, own = self.stored(), self.party()
        if not box: return True
        i = max(range(len(box)), key=lambda k: box[k]['level'])
        if box[i]['level'] <= sorted([m['level'] for m in own], reverse=True)[:3][-1] and len(own) >= 3: return True
        order = {c: n for n, c in enumerate(self.reachable())}
        best = []
        for m, l in self.events.items():
            for name, b, conds, acts, *_ in l:
                if 'access_pc player' not in acts or not all(self.holds(c) for c in conds): continue
                cells = [(b[0] + x, b[1] + y) for x in range(b[2]) for y in range(b[3])]
                best += [(order[(m, *c)], m, cells) for c in self.beside(m, cells) if (m, *c) in order]
        spare = [k for k in range(len(own)) if any(x['hp'] for j, x in enumerate(own) if j != k)]     # 最後の生き残りは預けられない
        if not best or len(own) == 6 and not spare: return False
        _, m, cells = min(best)
        self.use(*cells, m=m)
        want = box[i]['iid']
        def top():
            for _ in range(200):
                if self.ui == 1 and len(self.options()[0]) == 5: return
                self.step('', 2)
                if self.talking: self.press('A')
            raise Stuck('パソコンの画面が開かない')
        top()
        if len(own) == 6:
            self.pick(1)
            self.pick_member(min(spare, key=lambda k: own[k]['level']))
            self.step('', 20); top()
        self.pick(0)
        self.step('', 20)
        for _ in range(i): self.press('D', 2, 6)
        self.press('A')
        self.step('', 20); top()
        self.pick(4)
        self.settle()
        ok = any(x['iid'] == want for x in self.party())
        self.tell('箱から引き出す', box[i]['slug'], ok, [(x['slug'], x['level']) for x in self.party()])
        if not ok: raise Stuck('箱から引き出せなかった')
        return True

    def grounds(self):
        """行ける草むら: [(場所, マスの集合, 出る相手の平均レベル)]。"""
        reach = self.reachable()
        out = {}
        for m, l in self.events.items():
            for name, box, conds, acts, *_ in l:
                z = next((a.split(' ')[1].split(',') for a in acts if a.startswith('random_encounter')), None)
                if not z or not float(z[1] or 0) or z[0] not in self.wild or not all(self.holds(c) for c in conds): continue
                c = {(m, box[0] + i, box[1] + j) for i in range(box[2]) for j in range(box[3])} & reach.keys()
                if c: out.setdefault((m, z[0]), set()).update(c)
        return [(m, c, sum(r * (a + b) / 2 for _, a, b, r in self.wild[z]) / sum(q[3] for q in self.wild[z])) for (m, z), c in out.items()]

    def train(self, level, seconds=60):
        """草むらを往復して、一番強い仲間を level まで上げる。"""
        end = time.time() + seconds
        top = lambda: max(m['level'] for m in self.party())
        while top() < level and time.time() < end:
            if self.health() < 0.45 and not self.heal(): return False
            l = [g for g in self.grounds() if g[2] <= top() + 3 and len(g[1]) > 3]
            if not l: return False
            m, cells, lv = max(l, key=lambda g: g[2])
            self.flee = False
            self.tell('鍛錬', m, f'平均Lv{lv:.0f} 目標Lv{level}', [(x['slug'], x['level'], x['hp']) for x in self.party()])
            for _ in range(60):
                if top() >= level or self.health() < 0.45 or time.time() > end: break
                goal = self.rng.choice(sorted(cells))
                try: self.follow(lambda c: c == goal, '草むら')
                except Stuck: break
        return top() >= level

    def run(self, seconds, stop=lambda g: False, save=None):
        end = time.time() + seconds
        self.shadow = Shadow() if save else None
        try: r = self.loop(end, stop, save)
        finally:
            if save:
                self.check(save, True)             # 確かめ待ちの分だけ。途中で抜けた今の地点は保存しない
                self.shadow.close()
        return 'stop' if stop(self) else 'time' if r == 'stop' else r      # 最後の突き合わせで戻ることがある

    def commit(self, save):
        """今の地点を再生に渡し、届いた結果を取り込む。"""
        self.flatten()
        self.shadow.feed(self.log, self.ram(), self.snapshot(), self.memo())
        self.check(save)

    def check(self, save, last=False):
        """再生と突き合わせる。一致した所までを保存し、ずれていたらそこまで戻る。"""
        had, ok = self.shadow.good, self.shadow.poll(last)
        good = self.shadow.good
        if good and good is not had:
            f, snap, note = good
            self.save(save, note, snap)
        if ok: return
        self.tell('再生と不一致。一致した地点へ戻る', good and good[0])
        if not good: raise RuntimeError('最初から再生と一致しない')
        if self.rec:
            self.rec.add('events', self, kind='再生と不一致', back=good[0])
            self.rec.keep(self, 'mismatch')
        self.restore(good[1])
        for k, v in deepcopy(good[2]).items(): setattr(self, k, v)
        self.last = None
        if last: return
        self.step('', 5)                   # 同じ入力を繰り返さないよう、時機をずらしてやり直す
        self.shadow.close()
        self.shadow = Shadow()
        self.commit(save)

    def loop(self, end, stop, save):
        fails = 0
        self.last = None               # 直前の目的を始めた所 (状態, 出来事, そのときの最高レベル)
        while True:
            try: self.settle()
            except (Stuck, Lost) as e:
                # 目的を終えた後で負けた・止まった。その目的ごとやり直す
                fails += 1
                self.tell('目的の後で', type(e).__name__, e)
                if not self.last or fails > 5: raise
                snap, k, top = self.last
                self.restore(snap)
                if k and isinstance(e, Lost): self.hard[k], self.tried[k] = top + 2, 0
                if not k: self.step('', self.rng.randrange(5, 60))
                continue
            self.flatten()
            if save: self.commit(save)
            if stop(self): return 'stop'
            if time.time() > end: return 'time'
            r = self.advance_story(end)
            if r: return r
            if self.quiet(): fails = 0

    def safely(self, f, *a):
        """回復や鍛錬。途中で負けたら始める前へ戻す。"""
        snap = self.snapshot()
        try: return f(*a)
        except (Lost, Stuck) as e:
            self.tell(f.__name__, 'の途中で', type(e).__name__, e)
            self.restore(snap)
            self.step('', self.rng.randrange(5, 60))      # 同じ入力を繰り返さないよう、時機をずらす
            return False

    def progress(self):
        """物語・手持ち・持ち物の印。変わらなければ、その間の動きは無くてもよい。"""
        return self.rd(0x488 + 72, 1812 - 72), [(m['slug'], m['level'], m['exp']) for m in self.party()], self.money

    def advance_story(self, end):
        """目的を 1 つ選んで片づける。することが無ければ、止まる理由を返す。"""
        self.last = self.snapshot(), None, 0       # 回復や鍛錬の後で負けたときに戻る所
        self.flee = self.health() < 0.5
        self.want = set(self.db['monster']) if len(self.party()) < 3 else None
        if self.party() and self.health() < 0.6: self.safely(self.heal)
        self.safely(self.arrange)
        t = self.next_task()
        if not t and self.waiting:
            if self.safely(self.train, self.waiting[0][0], end - time.time()): return None
            self.idle = getattr(self, 'idle', 0) + 1
            return 'train' if self.idle > 5 else None
        if not t and self.tried_at != self.turned_at:      # 物語が進んでいれば、前に変化が無かったことも試し直す
            self.tried, self.tried_at = {}, self.turned_at
            return None
        if not t: return 'none'
        self.idle = 0
        m, i, k, who, g, cells = t
        snap, was = self.snapshot(), self.progress()
        if self.rec: self.rec.add('events', self, kind='目的', task=f'{m}#{i} {self.events[m][i][0]}', gain=g)
        top = max((x['level'] for x in self.party()), default=0)
        self.last = snap, (m, i), top
        say = f'{m[7:]}#{i} {self.events[m][i][0]!r} {k} {who or ""} {g}'
        self.rest_at = 0.5
        try: self.attempt(t); r = ''
        except Tired:
            self.tried[m, i] -= 1
            r = '途中で弱ったので切り上げ'
        except Stuck as e:
            r = f'× {e}'
            if self.rec:
                self.rec.add('events', self, kind='詰まり', why=str(e))
                if (m, i) not in self.kept: self.kept.add((m, i)); self.rec.keep(self, 'stuck')
        except Lost as e:
            if self.rec: self.rec.add('events', self, kind='負け', why=str(e))
            self.restore(snap)
            self.hard[m, i] = top + 2
            self.tried[m, i] = 0
            r = f'負け {e}'
        finally: self.rest_at = 0
        left = self.gain(self.events[m][i][3])
        if self.rec and not r and left != g: self.rec.add('events', self, kind='済', task=f'{m}#{i} {self.events[m][i][0]}', gain=g)
        for v, n in self.miles.items():
            if n not in self.done and str(self.var(v)) in ('yes', 'done'):
                self.done.append(n)
                self.tell('== 節目', n, self.rec and self.rec.keep(self, 'mile', n))
        self.tell(say, r or ('済' if left != g else '変化なし'), [(x['slug'], x['level'], x['hp']) for x in self.party()], self.money)
        if self.progress() == was: self.restore(snap)      # 何も変わらなかった行き来は、通しの記録に残さない
        return None
