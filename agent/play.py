"""電源投入（または保存）から、出来事を片づけながら進める。

usage: python agent/play.py 出力.st 秒数 [再開する.st]
出力.st には、電源投入からの再生と一致を確かめた地点だけを書く。会話・戦闘・先読みの記録は、出力.st と同じフォルダの record/ へ。"""
import faulthandler
import sys
from pathlib import Path

from explore import Explorer
from pool import Pool
from record import Record

GOAL = 'walledmidas'                       # 物語の最後の相手 Midas に勝つと立つ変数
MILES = {'agnitechosen': 'first_monster', 'shaftscheme': 'leather_done', 'hospitalbillie': 'hospital', 'dragonscavedrokoro': 'dragonscave', 'datacenterbillie': 'main_story_end', 'kernelquest': 'radiotower', 'kernelquestbegin': 'kernel_quest', GOAL: 'clear'}


def boot(g):
    """題字から新しいゲームを始める。途中で撮影や復元をすると乱数がずれて再生できなくなるので、入力だけを送る。"""
    for b, n in (('', 120), ('A', 4), ('', 116), ('S', 4), ('', 26), ('A', 4), ('', 66), ('A', 4), ('', 156)): g.step(b, n)


def main():
    out, seconds = Path(sys.argv[1]), float(sys.argv[2])
    g = Explorer()
    g.pool = Pool()
    g.miles = MILES
    g.rec = Record(out.parent / 'record')
    g.trace = open(out.parent / 'record/trace.txt', 'a', encoding='utf8')
    if len(sys.argv) > 3: g.resume(sys.argv[3])
    else:
        boot(g)
        g.settle(); g.go('downstairs'); g.talk('papertown_mom'); g.go('paper_town')
        g.look('paper_town', 'Agnite')           # 最初の 1 匹。火の技は序盤から中盤の相手に通りやすい
    faulthandler.dump_traceback_later(seconds + 600 + (g.frame + 300 * seconds) / 500, exit=True)      # 最後の突き合わせの分も待つ
    print('結果', g.run(seconds, stop=lambda g: str(g.var(GOAL)) == 'yes', save=out), flush=True)
    g.shot(out.with_suffix('.png'))
    print(g.map, g.pos, g.money, g.bag(), '\n鍛錬待ち', g.waiting, flush=True)


if __name__ == '__main__': main()
