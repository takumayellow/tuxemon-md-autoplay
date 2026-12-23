"""ゲームの状態を名前つきで読む層。番地は docs/DESIGN.md の表のとおり（すべて読むだけ）。"""
import pickle
import sys
from functools import lru_cache

from emu import ROOT, Emu

PORT = ROOT / 'vendor/port'
sys.path.append(str(PORT / 'tools'))

CHARS, CHAR = 0x7CDC, 86
G = 0x488
MON = 66
STATS = ['armour', 'dodge', 'hp', 'melee', 'ranged', 'speed']
WIN = 0x30C4
CURSOR = 137
OPS = {'greater_than': lambda a, b: a > b, 'greater_or_equal': lambda a, b: a >= b, 'less_than': lambda a, b: a < b,
       'less_or_equal': lambda a, b: a <= b, 'equals': lambda a, b: a == b, 'not_equals': lambda a, b: a != b}


@lru_cache(None)
def common():
    """移植版の道具の読み込み（攻略情報として使う）。取り込み時に現在地を変えるので戻す。"""
    import os
    here = os.getcwd()
    os.chdir(PORT)
    try:
        import common as c
        c.map_names()
        for k in ('technique', 'monster', 'item', 'element', 'encounter'):
            c.db(k)
        for m in c.map_names():
            c.map_events(m)
        return c
    finally:
        os.chdir(here)


class Game(Emu):
    def __init__(self, *a):
        super().__init__(*a)
        c = common()
        self.names = c.map_names()
        self.maps = {m['name']: m for m in pickle.loads((PORT / 'build/maps.pickle').read_bytes())}
        w = pickle.loads((PORT / 'build/world.pickle').read_bytes())
        self.vars, self.npcs = w['vars'], w['npcs']
        self.strings = list(w['strings'])
        self.npc_names = {v: k for k, v in self.npcs.items()}
        self.mon_slug = {}
        for i, k in enumerate(sorted(c.db('monster'), key=lambda k: c.db('monster')[k]['txmn_id'])):
            self.mon_slug[i + 1] = k
        self.techs = [None] + sorted(c.db('technique'))
        self.items = [None] + sorted(c.db('item'))
        self.events = {m: c.map_events(m)[1] for m in self.names}
        self.wild = {k: [(q['monster'], *q['level_range'], q['encounter_rate']) for q in v.get('monsters') or []] for k, v in c.db('encounter').items()}
        self.po = c.po()
        self.db = {k: c.db(k) for k in ('technique', 'monster', 'item', 'element')}

    def text(self, slug): return self.po.get(slug, slug)

    # ---- 場所と人
    @property
    def map(self): return self.names[self.u16(0x7CD6)]
    @property
    def pos(self): return self.s16(CHARS + 6), self.s16(CHARS + 8)
    @property
    def facing(self): return 'UDLR'[self.u8(CHARS + 2)]
    @property
    def moving(self): return self.u8(CHARS + 3)
    @property
    def ui(self): return self.u16(0x2BD2)
    @property
    def talking(self): return bool(self.u16(0x3096) or self.u16(0x3098))
    @property
    def swimming(self): return self.u16(G + 48)

    def people(self):
        """今の場所にいる人物: 名前 -> 座標。"""
        out = {}
        raw = self.rd(CHARS, CHAR * 20)
        for k in range(1, 20):
            c = raw[k * CHAR:(k + 1) * CHAR]
            if c[0]:
                n = self.npc_names.get(int.from_bytes(c[4:6], 'big'), f'?{k}')
                out[n if n not in out else f'{n}#{k}'] = tuple(int.from_bytes(c[i:i + 2], 'big', signed=True) for i in (6, 8))
        return out

    def busy(self):
        """出来事が動いている、または場面転換の途中。"""
        if self.moving or self.u16(0x390) or self.u16(0x7CD4):
            return True
        c = self.rd(0x3C0, 12 * 16)
        return any(c[k * 12 + 11] for k in range(16))

    # ---- セーブされる値
    def var(self, n):
        v = self.u16(G + 72 + 2 * self.vars[n])
        if not v: return None
        if v < 0x4000: return self.strings[v - 1]
        return (v & 0x3FFF) - 0x2000 if v < 0x8000 else f'monster {v & 0x7FFF}'

    def outcome(self, npc): return self.u8(G + 688 + self.npcs[npc])
    def wins(self, npc): return self.u8(G + 1131 + self.npcs[npc])
    @property
    def money(self): return self.u32(G + 22)
    def item(self, slug): return self.u8(G + 1574 + self.items.index(slug))
    def bag(self): return {k: self.item(k) for k in self.items[1:] if self.item(k)}

    def mon_at(self, a):
        b = self.rd(a, MON)
        w = lambda o: int.from_bytes(b[o:o + 2], 'big')
        if not w(0): return None
        return dict(slug=self.mon_slug.get(w(0), w(0)), iid=w(2), hp=w(4), exp=int.from_bytes(b[6:10], 'big'), stat=[w(10 + 2 * i) for i in range(6)],
                    max=w(14), moves=[self.techs[w(22 + 2 * i)] for i in range(4) if 0 < w(22 + 2 * i) < len(self.techs)], level=b[42], status=b[48])

    def party(self): return [m for m in (self.mon_at(G + 1916 + MON * i) for i in range(6)) if m]
    def foes(self): return [m for m in (self.mon_at(FOE + MON * i) for i in range(6)) if m]

    # ---- 画面の文字
    def screen(self):
        raw = self.rd(WIN, 28 * 40 * 2)
        rows = []
        for y in range(28):
            s = ''
            for x in range(40):
                t = (int.from_bytes(raw[2 * (y * 40 + x):][:2], 'big') & 0x7FF) - 1387 + 32
                s += chr(t) if 32 <= t < 127 else '\x7f' if t == CURSOR else '\x01' if 127 <= t < 180 and t != 172 else ' '
            rows.append(s)
        return rows

    def options(self):
        """開いているリストの (選択肢, 今の位置)。"""
        rows = self.screen()
        def at(k):
            if not 0 <= k < 28 or rows[k][x] not in ' \x7f' or x + 1 > 39: return ''
            return rows[k][x + 1:].split('\x01')[0].split('  ')[0].strip()
        # 奥の一覧のカーソルが残っていることがあるので、文字が続く最後のカーソルを採る
        for y, x in reversed([(y, x) for y, s in enumerate(rows) for x, c in enumerate(s) if c == '\x7f']):
            if at(y): break
        else: return [], 0
        # 項目の間の行に枠線があれば、その先は前の画面の消え残りで、この一覧の項目ではない
        inside = lambda k: 0 <= k < 28 and rows[k][x] != '\x01'
        a = y
        while inside(a - 1) and at(a - 2): a -= 2
        out = [at(a)]
        k = a + 2
        while inside(k - 1) and at(k): out.append(at(k)); k += 2
        return out, (y - a) // 2

    def message(self):
        return ' '.join(' '.join(''.join(c if ' ' <= c < '\x7f' else ' ' for c in r) for r in self.screen()[21:28]).split())

    # ---- 出来事の条件
    def holds(self, cond, unknown=True):
        """'is/not 種類 引数' が今成り立つか。位置や向きに関するものは unknown を返す。"""
        neg, rest = cond.split(' ', 1)
        kind, _, arg = rest.partition(' ')
        a = arg.split(',')
        r = None
        if kind == 'variable_set':
            k, _, v = a[0].partition(':')
            x = self.var(k) if k in self.vars else None
            r = (x is not None) if not v else str(x) == v
        elif kind == 'battle_outcome' and a[2] in self.npcs:
            r = self.outcome(a[2]) == {'won': 1, 'lost': 2, 'draw': 3, 'ran': 4}[a[1]]
        elif kind == 'has_item' and len(a) == 2:
            r = self.item(a[1]) > 0
        elif kind == 'has_item' and len(a) == 4:
            r = OPS[a[2]](self.item(a[1]), int(a[3]))
        elif kind == 'party_size':
            r = OPS[a[1]](len(self.party()), int(a[2]))
        elif kind == 'has_monster':
            r = any(m['slug'] == a[1] for m in self.party())
        elif kind == 'money_is' and a[2].isdigit():
            r = OPS[a[1]](self.money, int(a[2]))
        elif kind == 'char_sprite':
            r = bool(self.swimming) if a[1] == 'swimmer' else None
        if r is None: return unknown
        return r == (neg == 'is')


FOE = 0x2080
