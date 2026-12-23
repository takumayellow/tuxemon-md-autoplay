"""エミュレータの操作層。働きかけはボタン入力だけで、RAM は読むだけ（書き込む手段を持たない）。

電源投入からの入力を 1 フレーム 1 バイトで記録する。状態保存にはそこまでの入力も含めるので、
どの保存地点からでも、電源投入からの入力列が復元できる。

libretro の呼び出しと描画の部分は、tuxemon-md-port（junkatana、GPLv3、コミット 4cbb9a4）の tools/mdtest.py を
もとに、2026-12 に改変したもの。https://github.com/junkatana/tuxemon-md-port
"""
import ctypes as C
import gzip
import hashlib
import pickle
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
ROM = ROOT / 'vendor/port/tuxemon.bin'
CORE = ROOT / 'vendor/core/genesis_plus_gx_libretro.dll'

# 記録用のビット -> libretro の RetroPad 番号
BITS = {'U': 1, 'D': 2, 'L': 4, 'R': 8, 'A': 16, 'B': 32, 'C': 64, 'S': 128}
PAD = {'U': 4, 'D': 5, 'L': 6, 'R': 7, 'A': 1, 'B': 0, 'C': 8, 'S': 3}
SHA = {ROM: 'ebb5fd2a169b4df3115217844fe6f7903b445cd312b7262f7177fe9243bce31e',
       CORE: '40a4d2e199fd66cc6d216acfafe792ce5fadacf6d0db97c9d65b4bb888eebb36'}
# コアの状態保存に含まれない内部の値（DLL 内の位置）。音と VDP の時刻合わせで、欠けると復元の後の
# 進み方が電源投入からの再生とわずかにずれる。復元の前後でコアのデータ領域を比べて見つけた。上の DLL 専用。
HIDDEN = [(0x29dd150, 4), (0x29dd1f0, 4), (0x29dd204, 8), (0x29dd220, 8), (0x29e0690, 4), (0x29e06a8, 8), (0x2a44760, 4), (0x2a44780, 4)]
PAD_BIT = {PAD[k]: BITS[k] for k in BITS}


class _Info(C.Structure):
    _fields_ = [('path', C.c_char_p), ('data', C.c_void_p), ('size', C.c_size_t), ('meta', C.c_char_p)]


class _Var(C.Structure):
    _fields_ = [('key', C.c_char_p), ('value', C.c_char_p)]


def mask(buttons):
    m = 0
    for b in buttons:
        m |= BITS[b]
    return m


class Emu:
    def __init__(self, rom=ROM):
        for p, h in SHA.items():
            if hashlib.sha256(p.read_bytes()).hexdigest() != h: raise RuntimeError(f'{p} が検証に使ったものと違う')
        core = self.core = C.CDLL(str(CORE))
        self._base = b''              # 確定した入力。先読みで何度も複製しないよう、続きと分けて持つ
        self._tail = bytearray()
        self._cur = 0
        self._pic = None
        self._draw = False
        self._fmt = 2
        self._keep = []
        self._defaults = {}
        sysdir = str(CORE.parent).encode()

        def env(cmd, data):
            if cmd == 9:
                C.cast(data, C.POINTER(C.c_char_p))[0] = sysdir
                return True
            if cmd == 10:
                self._fmt = C.cast(data, C.POINTER(C.c_int))[0]
                return True
            if cmd == 16:
                arr, i = C.cast(data, C.POINTER(_Var)), 0
                while arr[i].key:
                    d = arr[i].value.decode(errors='replace')
                    self._defaults[arr[i].key] = d.split(';', 1)[1].strip().split('|')[0].encode() if ';' in d else b''
                    i += 1
                return True
            if cmd == 15:
                v = C.cast(data, C.POINTER(_Var))[0]
                val = self._defaults.get(v.key)
                if val is None:
                    return False
                self._keep.append(C.c_char_p(val))
                C.cast(data, C.POINTER(_Var))[0].value = val
                return True
            return False

        def video(data, w, h, pitch):
            if data and self._draw:
                raw = C.string_at(data, pitch * h)
                t, n = (np.uint32, 4) if self._fmt == 1 else (np.uint16, 2)
                self._pic = np.frombuffer(raw, t).reshape(h, pitch // n)[:, :w].copy()

        def inp(port, device, index, button):
            return 1 if port == 0 and device == 1 and self._cur & PAD_BIT.get(button, 0) else 0

        def bind(name, sig, fn):
            cb = sig(fn)
            self._keep.append(cb)
            getattr(core, name)(cb)

        bind('retro_set_environment', C.CFUNCTYPE(C.c_bool, C.c_uint, C.c_void_p), env)
        bind('retro_set_video_refresh', C.CFUNCTYPE(None, C.c_void_p, C.c_uint, C.c_uint, C.c_size_t), video)
        bind('retro_set_audio_sample_batch', C.CFUNCTYPE(C.c_size_t, C.c_void_p, C.c_size_t), lambda d, n: n)
        bind('retro_set_audio_sample', C.CFUNCTYPE(None, C.c_int16, C.c_int16), lambda l, r: None)
        bind('retro_set_input_poll', C.CFUNCTYPE(None), lambda: None)
        bind('retro_set_input_state', C.CFUNCTYPE(C.c_int16, C.c_uint, C.c_uint, C.c_uint, C.c_uint), inp)
        core.retro_init()
        data = Path(rom).read_bytes()
        self._rom = C.create_string_buffer(data, len(data))
        info = _Info(str(rom).encode(), C.cast(self._rom, C.c_void_p), len(data), None)
        core.retro_load_game.argtypes = [C.POINTER(_Info)]
        core.retro_load_game.restype = C.c_bool
        if not core.retro_load_game(C.byref(info)):
            raise RuntimeError('ROM を読み込めない')
        core.retro_set_controller_port_device(0, 1)
        core.retro_get_memory_data.restype = C.c_void_p
        core.retro_get_memory_size.restype = C.c_size_t
        self._ram = core.retro_get_memory_data(2)
        self._ram_size = core.retro_get_memory_size(2)
        core.retro_serialize_size.restype = C.c_size_t
        core.retro_serialize.argtypes = core.retro_unserialize.argtypes = [C.c_void_p, C.c_size_t]
        core.retro_serialize.restype = core.retro_unserialize.restype = C.c_bool

    @property
    def frame(self):
        return len(self._base) + len(self._tail)

    @property
    def log(self):
        """電源投入からの入力（1 フレーム 1 バイト）。"""
        return self._base + bytes(self._tail)

    def flatten(self):
        self._base, self._tail = self.log, bytearray()

    def step(self, buttons='', n=1):
        self._cur = m = buttons if isinstance(buttons, int) else mask(buttons)
        for _ in range(n):
            self.core.retro_run()
            self._tail.append(m)

    def ram(self):
        """68000 の作業 RAM 64KB を、CPU から見た並びで返す。"""
        a = np.frombuffer(C.string_at(self._ram, 0x10000), np.uint16)
        return a.byteswap().tobytes()

    def rd(self, addr, size=2):
        a = addr & 0xFFFF
        lo = a & ~1
        n = (a + size - lo + 1) & ~1
        raw = C.string_at(self._ram + lo, n)
        b = bytearray(n)
        b[0::2], b[1::2] = raw[1::2], raw[0::2]
        return bytes(b[a - lo:a - lo + size])

    def u8(self, a): return self.rd(a, 1)[0]
    def u16(self, a): return int.from_bytes(self.rd(a, 2), 'big')
    def s16(self, a): return int.from_bytes(self.rd(a, 2), 'big', signed=True)
    def u32(self, a): return int.from_bytes(self.rd(a, 4), 'big')

    def snapshot(self):
        n = self.core.retro_serialize_size()
        b = C.create_string_buffer(n)
        if not self.core.retro_serialize(b, n):
            raise RuntimeError('状態を保存できない')
        h = b''.join(C.string_at(self.core._handle + a, k) for a, k in HIDDEN)
        return b.raw + h, self._base, bytes(self._tail)

    def restore(self, snap):
        raw, base, tail = snap
        n = self.core.retro_serialize_size()
        raw, h = raw[:n], raw[n:]
        if not self.core.retro_unserialize(C.create_string_buffer(raw, len(raw)), len(raw)):
            raise RuntimeError('状態を復元できない')
        for a, k in HIDDEN if h else ():
            C.memmove(self.core._handle + a, h[:k], k)
            h = h[k:]
        self._base, self._tail = base, bytearray(tail)

    def save(self, path, note=None, snap=None):
        """今の状態、または snap を書く。"""
        raw, base, tail = snap or self.snapshot()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        with gzip.open(tmp, 'wb', 4) as f:
            pickle.dump({'state': raw, 'log': base + tail, 'note': note}, f)
        tmp.replace(path)

    def load(self, path):
        with gzip.open(path, 'rb') as f:
            d = pickle.load(f)
        self.restore((d['state'], d['log'], b''))
        return d['note']

    def rgb(self):
        """今の画面。直前の状態から 1 フレームだけ進めて描かせ、元へ戻す（入力の記録は変わらない）。"""
        s = self.snapshot()
        cur, self._cur, self._draw = self._cur, 0, True
        self.core.retro_run()
        self._draw, self._cur = False, cur
        self.restore(s)
        q = self._pic.astype(np.uint32)
        if self._fmt == 1:
            ch = [(q >> 16) & 255, (q >> 8) & 255, q & 255]
        else:
            ch = [((q >> 11) & 31) * 255 // 31, ((q >> 5) & 63) * 255 // 63, (q & 31) * 255 // 31]
        return np.stack(ch, -1).astype(np.uint8)

    def shot(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(self.rgb()).save(path)
