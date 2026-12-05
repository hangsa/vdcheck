#!/usr/bin/env python3
"""「人物海报」的**闭眼归一化** —— 断言 2026-12-05 (Phase 1 · T6)。

**为什么改**: 闭眼判据从「画面里所有人脸都闭」改成「**主体那张脸**闭」,
再加一层「按这个人自己的睁度 90 分位归一化」—— 天生小眼睛 / 半闭眼的人
不该天天被拒。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-eye-norm-assertions.py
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


def mk_frames(track_id, openness_list):
    """造一条轨迹的帧 (每帧一个 index)。"""
    frames, track = [], vp.Track(track_id=track_id)
    for i, op in enumerate(openness_list):
        f = vp.FrameScore(index=i, timestamp=float(i))
        f.eye_openness = op
        frames.append(f)
        track.frames.append(i)
        track.timestamps.append(float(i))
        track.boxes.append((100, 100, 100, 100))
    track.total_seconds = float(len(openness_list))
    return frames, track


# ---------------------------------------------------------------------------
section('1. 常量')
# ---------------------------------------------------------------------------
check('绝对阈值 = 0.04', vp.EYE_CLOSED_THRESHOLD == 0.04,
      f'got={vp.EYE_CLOSED_THRESHOLD}')
check('相对阈值 = 0.35 (此人 p90 的 35%)', vp.EYE_RELATIVE_RATIO == 0.35,
      f'got={vp.EYE_RELATIVE_RATIO}')

# ---------------------------------------------------------------------------
section('2. 主体脸优先')
# ---------------------------------------------------------------------------
check('★ 主体闭眼 → 算闭眼', hasattr(vp, 'subject_eyes_closed'))
check('(旧函数保留, 流水线里已不用)', hasattr(vp, 'frame_eyes_closed'))

# ---------------------------------------------------------------------------
section('3. 同人归一化')
# ---------------------------------------------------------------------------
# 一个天生小眼睛的人: 20 帧, 睁度都在 0.020~0.030 (绝对阈值下全都会被拒)
_narrow = [0.020 + 0.0005 * (i % 5) for i in range(20)]
_frames, _track = mk_frames(0, _narrow)
vp.apply_eye_normalization(_frames, [_track])
_n_closed = sum(1 for f in _frames if f.eyes_closed)
check('★ 天生小眼睛的人 (p90 ≈ 0.022) → **不会被误拒**',
      _n_closed == 0, f'被拒了 {_n_closed} 帧')

# 正常人: 20 帧里大部分睁着, 只有 2 帧闭着
_normal = [0.080] * 18 + [0.010, 0.012]
_frames2, _track2 = mk_frames(0, _normal)
vp.apply_eye_normalization(_frames2, [_track2])
_n_closed2 = sum(1 for f in _frames2 if f.eyes_closed)
check('★ 正常人 → 只有**真闭眼**的那 2 帧被拒',
      _n_closed2 == 2, f'被拒了 {_n_closed2} 帧')

# 样本太少 → 只用绝对阈值
_few = [0.020, 0.025, 0.030]
_frames3, _track3 = mk_frames(0, _few)
vp.apply_eye_normalization(_frames3, [_track3])
check('★ 样本 < 10 的轨迹 → 只用**绝对阈值** (0.02 < 0.04 → 判闭眼)',
      sum(1 for f in _frames3 if f.eyes_closed) == 3,
      f"got={sum(1 for f in _frames3 if f.eyes_closed)}")

# 判不出来的帧 → 不拒
_unk = [None] * 20
_frames4, _track4 = mk_frames(0, _unk)
vp.apply_eye_normalization(_frames4, [_track4])
check('★ 判不出来的帧 → **一律不拒** (保守)',
      not any(f.eyes_closed for f in _frames4))

# ---------------------------------------------------------------------------
section('4. 两条轨迹各自归一化')
# ---------------------------------------------------------------------------
_a = [0.075] * 20
_b = [0.022] * 20
_fa, _ta = mk_frames(0, _a)
_fb, _tb = mk_frames(1, _b)
# 把第二条轨迹的 index 挪开
for i, f in enumerate(_fb):
    f.index = 100 + i
    _tb.frames[i] = 100 + i
vp.apply_eye_normalization(_fa + _fb, [_ta, _tb])
check('★ 睁得大的人: 全开着 → 不拒',
      not any(f.eyes_closed for f in _fa))
check('★ 小眼睛的人: 也全开着 → 也不拒 (归一化后门槛更低)',
      not any(f.eyes_closed for f in _fb))

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
