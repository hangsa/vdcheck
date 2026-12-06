#!/usr/bin/env python3
"""「人物海报」的**构图附加检查 + 邻域稳定性** —— 断言 2026-12-06。

两块:

**A. 构图的两条附加检查**
  - **脸框被画面边缘截断** → 脸缺了一块, 当海报认不出是谁 → 扣分
  - **头顶留白过多** → 人站在画面下三分之一, 上半张全是空的 → 轻微扣分

**B. 邻域稳定性** (精筛阶段)
  - 「跟前后邻帧**都**不像」的帧 = **溶帧/叠影** → 扣分
  - ⚠️ 用 **min**(两个差异) 而不是 max: 镜头切换时新镜头的第一帧只跟
    **一个**邻帧不同 → min 小 → 不误判

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-06-poster-composition-stability-assertions.py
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

try:
    import cv2
    import numpy as np
    HAVE_CV2 = True
except ImportError:
    HAVE_CV2 = False
    print('  ⚠ 没装 OpenCV —— 跳过需要素材的断言')

F = vp.Face

# ---------------------------------------------------------------------------
section('1. 常量')
# ---------------------------------------------------------------------------
check('脸贴边的阈值 = 画面尺寸的 1%', vp.FACE_CUT_MARGIN_FRAC == 0.01,
      f'got={vp.FACE_CUT_MARGIN_FRAC}')
check('脸被截断的扣分 = 0.15', vp.FACE_CUT_PENALTY == 0.15,
      f'got={vp.FACE_CUT_PENALTY}')
check('头顶留白的上限 = 12%', vp.HEADROOM_MAX == 0.12,
      f'got={vp.HEADROOM_MAX}')
check('头顶留白的扣分 = 0.05', vp.HEADROOM_PENALTY == 0.05,
      f'got={vp.HEADROOM_PENALTY}')
check('邻域不稳定的门槛 = 0.20', vp.FINE_UNSTABLE_THRESHOLD == 0.20,
      f'got={vp.FINE_UNSTABLE_THRESHOLD}')
check('邻域不稳定的扣分 = 0.10', vp.FINE_UNSTABLE_PENALTY == 0.10,
      f'got={vp.FINE_UNSTABLE_PENALTY}')

# ---------------------------------------------------------------------------
section('2. 脸框被画面边缘截断')
# ---------------------------------------------------------------------------
check('脸贴左边 → 1.0', abs(vp.face_cut_ratio(F(0, 300, 200, 200), 1920, 1080) - 1.0) < 1e-6,
      f"got={vp.face_cut_ratio(F(0, 300, 200, 200), 1920, 1080)}")
check('脸贴右边 → 1.0', abs(vp.face_cut_ratio(F(1720, 300, 200, 200), 1920, 1080) - 1.0) < 1e-6)
check('脸贴上边 → 1.0', abs(vp.face_cut_ratio(F(860, 0, 200, 200), 1920, 1080) - 1.0) < 1e-6)
check('脸贴下边 → 1.0', abs(vp.face_cut_ratio(F(860, 880, 200, 200), 1920, 1080) - 1.0) < 1e-6)
check('脸离边 50 像素 → 0',
      vp.face_cut_ratio(F(50, 300, 200, 200), 1920, 1080) == 0.0)
check('脸在正中间 → 0',
      vp.face_cut_ratio(F(860, 300, 200, 200), 1920, 1080) == 0.0)
check('没有脸 → 0', vp.face_cut_ratio(None, 1920, 1080) == 0.0)
# ⚠️ 阈值是**相对**的 → 4K 上 38 像素才算贴边 (1080p 上是 19 像素)
check('★ 阈值跟分辨率无关 (4K: 38 像素以内才算贴边)',
      vp.face_cut_ratio(F(40, 300, 200, 200), 3840, 2160) == 0.0
      and vp.face_cut_ratio(F(10, 300, 200, 200), 3840, 2160) > 0.0)
check('★ 1080p 上是 19 像素',
      vp.face_cut_ratio(F(20, 300, 200, 200), 1920, 1080) == 0.0
      and vp.face_cut_ratio(F(5, 300, 200, 200), 1920, 1080) > 0.0)

# ---------------------------------------------------------------------------
section('3. 头顶留白')
# ---------------------------------------------------------------------------
check('留白 5% → 0', vp.headroom_ratio(F(860, 54, 200, 200), 1080) == 0.0)
check('留白 11% → 0', vp.headroom_ratio(F(860, 118, 200, 200), 1080) == 0.0)
check('留白 25% → > 0', vp.headroom_ratio(F(860, 270, 200, 200), 1080) > 0.1)
check('留白 50% → 更大', vp.headroom_ratio(F(860, 540, 200, 200), 1080)
      > vp.headroom_ratio(F(860, 270, 200, 200), 1080))
check('没有脸 → 0', vp.headroom_ratio(None, 1080) == 0.0)

# ---------------------------------------------------------------------------
section('4. 两条检查真的扣分')
# ---------------------------------------------------------------------------
fs = vp.FrameScore(index=0, timestamp=0.0, frame_w=1920,
                   sharpness=250.0, brightness=130.0, contrast=55.0,
                   clutter=0.005, subtitle=0.0, scene_corr=1.0)
fs.subject = F(860, 300, 200, 200)
fs.faces = [fs.subject]
_base = vp.frame_score(fs, 1920, 1080)
fs.subject = F(0, 300, 200, 200)          # 贴左边
fs.faces = [fs.subject]
_cut = vp.frame_score(fs, 1920, 1080)
check('★ 脸贴边 → 得分**更低**', _cut < _base,
      f'正常 {_base:.4f} 贴边 {_cut:.4f}')
# ⚠️ 差值**不只**是这条惩罚 —— 脸挪到边上, 构图分也跟着掉
check('★ 差值 ≥ FACE_CUT_PENALTY (还叠了构图分的损失)',
      (_base - _cut) >= vp.FACE_CUT_PENALTY - 1e-9,
      f'差={_base - _cut:.6f}')

fs.subject = F(860, 600, 200, 200)       # 头顶留白 55%
fs.faces = [fs.subject]
_head = vp.frame_score(fs, 1920, 1080)
check('★ 头顶留白多 → 得分**更低**', _head < _base,
      f'正常 {_base:.4f} 留白多 {_head:.4f}')

# ---------------------------------------------------------------------------
if not HAVE_CV2:
    print('\n  ⚠ 跳过')
    sys.exit(1 if FAILED else 0)

# ---------------------------------------------------------------------------
section('5. 邻域稳定性: 溶帧要扣, 硬切不扣')
# ---------------------------------------------------------------------------


def _pattern(w=320, h=180, shift=0):
    img = np.zeros((h, w, 3), np.uint8)
    for i in range(0, w, 16):
        cv2.line(img, (i + shift, 0), (i + shift, h), (255, 255, 255), 2)
    return img


def _mk_seq(imgs):
    """造一组 (FrameScore, 图) 并给它们一个基准分。"""
    out = []
    for i, im in enumerate(imgs):
        f = vp.FrameScore(index=i, timestamp=float(i), frame_w=320)
        f.subject = F(100, 40, 80, 80)
        f.faces = [f.subject]
        f.sharpness = 250.0
        f.score = 1.0
        out.append((f, im))
    return out


# --- 溶帧: A, (A+C)/2, C ---
_a = _pattern(shift=0)
_c = _pattern(shift=90)
_blend = cv2.addWeighted(_a, 0.5, _c, 0.5, 0)
_seq = _mk_seq([_a, _blend, _c])
vp._apply_neighbourhood_stability(cv2, _seq)
_mid = _seq[1][0].score
check('★ 溶帧 (跟前后都像) → **被扣分**', _mid < 1.0, f'got={_mid:.4f}')

# --- 硬切: A, A(同一帧), C ---
# ⚠️ 用**完全相同**的两帧代表「同一个镜头里的相邻帧」—— 相关性是
#    **逐像素**的, 哪怕 2 像素的位移也会让相关性掉下来 (实测), 那是
#    「运动」不是「切换」。
_a2 = _a.copy()
_seq2 = _mk_seq([_a, _a2, _c])
vp._apply_neighbourhood_stability(cv2, _seq2)
_mid2 = _seq2[1][0].score
check('★ 硬切 (只跟一个邻帧不同) → **不扣分**', _mid2 >= 1.0 - 1e-9,
      f'got={_mid2:.4f}')

# --- 稳定序列 ---
_seq3 = _mk_seq([_a, _a.copy(), _a.copy()])
vp._apply_neighbourhood_stability(cv2, _seq3)
check('★ 稳定序列 → 不扣分', _seq3[1][0].score >= 1.0 - 1e-9,
      f"got={_seq3[1][0].score:.4f}")

# --- 窗口两端不算 (只有一个邻帧) ---
_seq4 = _mk_seq([_blend, _c, _c])
vp._apply_neighbourhood_stability(cv2, _seq4)
check('窗口两端只有一个邻帧 → 不扣分 (数据不够)',
      _seq4[0][0].score >= 1.0 - 1e-9, f"got={_seq4[0][0].score:.4f}")

# --- 帧太少 → 整个跳过 ---
_seq5 = _mk_seq([_a, _c])
vp._apply_neighbourhood_stability(cv2, _seq5)
check('只有 2 帧 → 整个跳过', all(f.score >= 1.0 - 1e-9 for f, _ in _seq5))

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
