#!/usr/bin/env python3
"""「人物海报」的**侧脸**判定 —— 断言 2026-12-05 (Phase 1b)。

**为什么加**: 用户看过候选预览图后标了 4 张「质量不佳」, 其中两张是
**侧脸**（脸转过去, 认不出是谁, 五官还会变形）。

**怎么判**: 只用 YuNet 的 5 个关键点, 两个信号

1. **眼距 / 脸框宽度** —— 脸转过去时两只眼在画面上越靠越近
2. **鼻-嘴距 / 眼距** —— 侧脸时鼻子和嘴在画面上被拉得很开

实测 (3 段真实剧集素材, 用户逐张看过):

| | 用户标「质量不佳」的两张侧脸 | 用户说「尚可」的 15 张 |
|---|---|---|
| 眼距/脸宽 | **0.15 / 0.16** | ≥ 0.28 |
| 鼻-嘴距/眼距 | **2.39 / 2.38** | ≤ 1.09 |

→ 两个信号合并取更严重的那个, **零误伤**。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-profile-assertions.py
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

W = 300          # 脸框宽


def face_with(eye_ratio, nose_mouth_ratio):
    """造一张脸: 眼距 = eye_ratio × 脸宽, **鼻-嘴距** = nose_mouth_ratio × 眼距。"""
    eye_dist = eye_ratio * W
    # 双眼摆成水平, 中点在 (150, 100)
    r = (150 - eye_dist / 2, 100)
    l = (150 + eye_dist / 2, 100)
    # 鼻子在眼的下方 (固定位置)
    nose = (150 + eye_dist * 0.05, 100 + 0.6 * eye_dist)
    # 嘴再往下 → 「鼻-嘴距」正好 = nose_mouth_ratio × 眼距
    mouth_y = nose[1] + nose_mouth_ratio * eye_dist
    m1 = (150 - eye_dist * 0.35, mouth_y)
    m2 = (150 + eye_dist * 0.35, mouth_y)
    return vp.Face(x=0, y=0, w=W, h=300, score=0.9,
                   landmarks=(r, l, nose, m1, m2))


# ---------------------------------------------------------------------------
section('1. 常量')
# ---------------------------------------------------------------------------
check('眼距/脸宽 上限 = 0.28', vp.PROFILE_EYE_RATIO_MAX == 0.28,
      f'got={vp.PROFILE_EYE_RATIO_MAX}')
check('眼距/脸宽 下限 = 0.18', vp.PROFILE_EYE_RATIO_MIN == 0.18,
      f'got={vp.PROFILE_EYE_RATIO_MIN}')
check('鼻-嘴距 上限 = 1.40', vp.PROFILE_NOSE_MOUTH_MIN == 1.40,
      f'got={vp.PROFILE_NOSE_MOUTH_MIN}')
check('鼻-嘴距 满扣 = 2.20', vp.PROFILE_NOSE_MOUTH_MAX == 2.20,
      f'got={vp.PROFILE_NOSE_MOUTH_MAX}')
check('侧脸扣分 = 0.25', vp.PROFILE_PENALTY == 0.25,
      f'got={vp.PROFILE_PENALTY}')

# ---------------------------------------------------------------------------
section('2. 正脸 → 0')
# ---------------------------------------------------------------------------
for _er in (0.33, 0.40, 0.47, 0.50):
    check(f'正脸 (眼距/脸宽 {_er:.2f}) → 0',
          vp.profile_score(face_with(_er, 0.75)) == 0.0,
          f"got={vp.profile_score(face_with(_er, 0.75)):.3f}")
check('鼻-嘴距正常 (≤1.09) → 0',
      vp.profile_score(face_with(0.40, 1.05)) == 0.0)

# ---------------------------------------------------------------------------
section('3. 侧脸 → 1')
# ---------------------------------------------------------------------------
check('实测的侧脸 (眼距/脸宽 0.15) → 1.0',
      abs(vp.profile_score(face_with(0.15, 0.75)) - 1.0) < 1e-9,
      f"got={vp.profile_score(face_with(0.15, 0.75)):.3f}")
check('实测的侧脸 (眼距/脸宽 0.16) → 1.0',
      abs(vp.profile_score(face_with(0.16, 0.75)) - 1.0) < 1e-9)
check('实测的侧脸 (鼻-嘴距 2.39) → 1.0 (眼睛信号正常时也抓得住)',
      abs(vp.profile_score(face_with(0.40, 2.39)) - 1.0) < 1e-9,
      f"got={vp.profile_score(face_with(0.40, 2.39)):.3f}")
check('实测的侧脸 (鼻-嘴距 2.38) → 1.0',
      abs(vp.profile_score(face_with(0.45, 2.38)) - 1.0) < 1e-9)

# ---------------------------------------------------------------------------
section('4. 中间地带是渐变的')
# ---------------------------------------------------------------------------
_mid = vp.profile_score(face_with(0.23, 0.75))
check('眼距/脸宽 0.23 → 落在 0~1 之间', 0.0 < _mid < 1.0, f'got={_mid:.3f}')
check('越侧越接近 1',
      vp.profile_score(face_with(0.20, 0.75))
      > vp.profile_score(face_with(0.25, 0.75)))

# ---------------------------------------------------------------------------
section('5. 判不出来 → 不扣分')
# ---------------------------------------------------------------------------
check('没有脸 → 0', vp.profile_score(None) == 0.0)
check('没有关键点 → 0', vp.profile_score(vp.Face(0, 0, 100, 100)) == 0.0)
check('★ 关键点不够 5 个 → 0',
      vp.profile_score(vp.Face(0, 0, 100, 100,
                               landmarks=((10, 10), (50, 10)))) == 0.0)

# ---------------------------------------------------------------------------
section('6. 侧脸会真的扣分')
# ---------------------------------------------------------------------------
fs = vp.FrameScore(index=0, timestamp=0.0, frame_w=1920,
                   sharpness=250.0, brightness=130.0, contrast=55.0,
                   clutter=0.005, subtitle=0.0, scene_corr=1.0)
fs.subject = face_with(0.40, 0.75)
fs.faces = [fs.subject]
_front = vp.frame_score(fs, 1920, 1080)
fs.subject = face_with(0.15, 0.75)
fs.faces = [fs.subject]
_side = vp.frame_score(fs, 1920, 1080)
check('★ 侧脸的帧**得分更低**', _side < _front,
      f'正脸 {_front:.4f} 侧脸 {_side:.4f}')
check('差值 ≈ PROFILE_PENALTY',
      abs((_front - _side) - vp.PROFILE_PENALTY) < 1e-6,
      f'差={_front - _side:.6f}')

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
