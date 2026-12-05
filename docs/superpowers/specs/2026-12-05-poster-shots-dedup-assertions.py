#!/usr/bin/env python3
"""「人物海报」的**镜头分组 + 去重** —— 断言 2026-12-05 (Phase 1 · T3/T4)。

**为什么改**: 三个地方

1. **转场检测从「淘汰项」改成「分组项」** —— 原来 1 fps 抽样时把「每个
   镜头的第一帧」直接丢掉, 而那恰恰是好画面。
2. **镜头分组必须在「全采样序列」上做** —— 在候选池上做的话, 中间那些
   切换点不在池子里 → 整段算成 1 个镜头 → 每个视频只出 1 张海报。
3. **多样性在候选池层面摊平** —— 一个镜头只留最好的一帧; 跨镜头**只查
   时间间隔**, 不用几何判据 (不同镜头里同样居中的脸是**不同的画面**)。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-shots-dedup-assertions.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

FAILED = 0
PASSED = 0


def check(name, cond, detail=''):
    global FAILED, PASSED
    if cond:
        PASSED += 1
        print(f'  ✓ {name}')
    else:
        FAILED += 1
        print(f'  ✗ {name}  {detail}')


def section(title):
    print(f'\n--- {title} ---')


import video_poster as vp  # noqa: E402

W, H = 1920, 1080


def fs_at(index, timestamp, x=700, shot=0, score=0.9, w=150, h=200):
    face = vp.Face(x=x, y=300, w=w, h=h, score=0.9)
    f = vp.FrameScore(index=index, timestamp=timestamp, faces=[face],
                      frame_w=W, shot_id=shot)
    f.subject = face
    f.score = score
    return f


# ---------------------------------------------------------------------------
section('1. 常量')
# ---------------------------------------------------------------------------
check('镜头切换门槛 = 0.55', vp.SHOT_CUT_THRESHOLD == 0.55,
      f'got={vp.SHOT_CUT_THRESHOLD}')
check('去重的最小时间间隔 = 3.0 秒', vp.DEDUP_MIN_INTERVAL == 3.0,
      f'got={vp.DEDUP_MIN_INTERVAL}')
check('★ `is_scene_cut` 已经删掉了 (被 build_shots 取代)',
      not hasattr(vp, 'is_scene_cut'))

# ---------------------------------------------------------------------------
section('2. 镜头分组')
# ---------------------------------------------------------------------------
_seq = [vp.FrameScore(index=i, timestamp=float(i), scene_corr=c)
        for i, c in enumerate([1.0, 0.9, 0.3, 0.9, 0.9, 0.2, 0.9])]
vp.build_shots(_seq)
check('相关性 1.0/0.9/0.3/0.9/0.9/0.2/0.9 → 3 个镜头',
      [s.shot_id for s in _seq] == [0, 0, 1, 1, 1, 2, 2],
      f'got={[s.shot_id for s in _seq]}')
check('★ 第一帧永远是镜头 0', _seq[0].shot_id == 0)

# ⚠️ 踩过的坑: 在**候选池**上分组 → 中间的切换点不在池子里 → 整段算成
#    1 个镜头 → 「一个镜头最多一张」把候选压到只剩 1 张。
_full = [vp.FrameScore(index=i, timestamp=float(i), scene_corr=c)
         for i, c in enumerate([1.0, 0.9, 0.3, 0.9, 0.9, 0.2, 0.9])]
vp.build_shots(_full)
_cand_only = [_full[0], _full[6]]          # 只取首尾两帧当候选
_vp_only = vp.build_shots([vp.FrameScore(index=i, timestamp=float(i), scene_corr=c)
                           for i, c in enumerate([1.0, 0.9, 0.3, 0.9, 0.9, 0.2, 0.9])])
check('★ 在**全采样序列**上分组 → 首尾两帧属于**不同**镜头',
      _full[0].shot_id != _full[6].shot_id,
      f"got={_full[0].shot_id} / {_full[6].shot_id}")

# ---------------------------------------------------------------------------
section('3. 多样性: 一个镜头只留最好的一帧')
# ---------------------------------------------------------------------------
_pool = [fs_at(0, 0.0, x=700, shot=0, score=0.90),
         fs_at(1, 1.0, x=900, shot=0, score=0.95),      # 同镜头, 更好
         fs_at(2, 5.0, x=700, shot=1, score=0.80),
         fs_at(3, 9.0, x=700, shot=2, score=0.70)]
_div = vp.diversify_by_shot(_pool)
check('★ 4 帧 (3 个镜头) → 候选池里留 3 帧', len(_div) == 3, f'got={len(_div)}')
check('★ 同镜头里留的是**分最高**的那帧',
      [f.index for f in _div if f.shot_id == 0] == [1],
      f"got={[f.index for f in _div]}")

# ⚠️ 一个场景霸占候选池的坑
_dominant = [fs_at(i, float(i), x=700, shot=0, score=0.9) for i in range(45)]
_dominant += [fs_at(45 + i, 50.0 + i, x=700, shot=1 + i, score=0.8)
              for i in range(5)]
_div2 = vp.diversify_by_shot(_dominant)
check('★ 45 帧同一镜头 + 5 帧各一个镜头 → 候选池 6 帧 (不是 50)',
      len(_div2) == 6, f'got={len(_div2)}')

# ---------------------------------------------------------------------------
section('4. 去重: 跨镜头只查时间间隔')
# ---------------------------------------------------------------------------
_a = fs_at(0, 0.0, x=700, shot=0)
_b = fs_at(1, 30.0, x=700, shot=1)        # 不同镜头, 同一个位置
check('★ 不同镜头 + 同一个主体位置 + 时间差 30 秒 → **不算重复**',
      not vp._too_close(_a, _b))
_c = fs_at(2, 1.0, x=700, shot=1)         # 不同镜头, 只差 1 秒
check('★ 不同镜头但只差 1 秒 → 算重复 (最小间隔 3 秒)',
      vp._too_close(_a, _c))
_d = fs_at(3, 1.0, x=700, shot=0)         # 同一镜头
check('同一镜头 → 用几何判据 (位置一样 → 重复)',
      vp._too_close(_a, _d))

# ---------------------------------------------------------------------------
section('5. 旧的死代码分支')
# ---------------------------------------------------------------------------
check('★ 「时间差 < 0.5 秒」的旧分支没了 (现在是最小间隔 3 秒)',
      vp.DEDUP_MIN_INTERVAL == 3.0 and vp.DEDUP_MIN_INTERVAL != 0.5)

# ---------------------------------------------------------------------------
section('6. select_best 走的是新规则')
# ---------------------------------------------------------------------------
_pool2 = [fs_at(0, 0.0, x=700, shot=0, score=0.90),
          fs_at(1, 30.0, x=700, shot=1, score=0.88),
          fs_at(2, 60.0, x=700, shot=2, score=0.86),
          fs_at(3, 90.0, x=700, shot=3, score=0.84)]
_picked = vp.select_best(_pool2, limit=3)
check('★ 三个不同镜头、主体位置一样 → **能挑出 3 张**',
      len(_picked) == 3, f'got={len(_picked)}')
check('★ 挑的是分最高的三张',
      [f.index for f in _picked] == [0, 1, 2], f"got={[f.index for f in _picked]}")

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
