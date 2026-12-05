#!/usr/bin/env python3
"""「人物海报」的**评分函数** —— 断言 2026-12-05 (Phase 1 · T2/T2b)。

**为什么改**: 原来 `(加权和 − 字幕扣分) × 时长加成` 最后 `min(1.0, …)`,
而加权和的**理论上限正好是 1.00** →

- 时长加成**只在质量分 < 0.667 时才有效** (质量越好加成越没用)
- 字幕扣分在满分帧上被压成 **0** (干净帧和带字幕帧完全打平)

现在: 加成改**加性**、**上限不截断**、干净度的除数修对。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-score-assertions.py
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


def make_fs(**kw):
    """造一个「各项都好」的帧 (脸高 200/1080 = 胸像, 在甜区)。"""
    face = vp.Face(x=700, y=300, w=150, h=200, score=0.9)
    fs = vp.FrameScore(index=kw.pop('index', 0), timestamp=kw.pop('timestamp', 0.0),
                       faces=[face], frame_w=W, **kw)
    fs.subject = face
    return fs


def good():
    return make_fs(sharpness=250.0, brightness=130.0, contrast=55.0, clutter=0.005,
                   subtitle=0.0, scene_corr=1.0)


# ---------------------------------------------------------------------------
section('1. 常量')
# ---------------------------------------------------------------------------
check('时长加成 = 0.12 (加性)', vp.DURATION_BONUS == 0.12,
      f'got={vp.DURATION_BONUS}')
check('字幕扣分 = 0.35', vp.SUBTITLE_PENALTY == 0.35,
      f'got={vp.SUBTITLE_PENALTY}')
check('转场软惩罚 = 0.10', vp.TRANSITION_PENALTY == 0.10,
      f'got={vp.TRANSITION_PENALTY}')
check('干净度满分线 = 0.05 (原来 30, 差两个数量级)',
      vp.CLUTTER_DENSITY_LIMIT == 0.05, f'got={vp.CLUTTER_DENSITY_LIMIT}')
check('权重总和 = 1.0', abs(sum(vp.SCORE_WEIGHTS.values()) - 1.0) < 1e-9,
      f"got={sum(vp.SCORE_WEIGHTS.values())}")
check('干净度权重 = 0.20 (修好除数后才有区分度)',
      vp.SCORE_WEIGHTS['cleanliness'] == 0.20,
      f"got={vp.SCORE_WEIGHTS['cleanliness']}")

# ---------------------------------------------------------------------------
section('2. 时长加成: 加性 → 对所有帧等效生效')
# ---------------------------------------------------------------------------
s0 = vp.frame_score(good(), W, H, duration_norm=0.0)
s1 = vp.frame_score(good(), W, H, duration_norm=1.0)
check('★ 归一化 0 → 1 的差**正好是 DURATION_BONUS**',
      abs((s1 - s0) - vp.DURATION_BONUS) < 1e-9,
      f'差={s1 - s0:.6f} 应为 {vp.DURATION_BONUS}')
check('★ 加成对**高分帧也生效** (旧实现: 质量分 > 0.667 就没用了)',
      s1 - s0 > 0.1, f'差={s1 - s0:.6f}')
_mid = make_fs(sharpness=250.0, brightness=130.0, contrast=55.0, clutter=0.005,
               subtitle=0.0, scene_corr=1.0)
_mid.subject = vp.Face(x=700, y=300, w=150, h=200, score=0.9)
_mid.subject.h = int(H * 0.40)      # 特写 → 主体性被压
m0 = vp.frame_score(_mid, W, H, duration_norm=0.0)
m1 = vp.frame_score(_mid, W, H, duration_norm=1.0)
check('★ 加成对**被 clamp 吃掉的那些帧**也一样生效',
      abs((m1 - m0) - vp.DURATION_BONUS) < 1e-9,
      f'差={m1 - m0:.6f}')

# ---------------------------------------------------------------------------
section('3. 上限不截断 / 下限截断')
# ---------------------------------------------------------------------------
check('★ 分数**可以 > 1.0** (加成不再被 clamp 吃掉)',
      vp.frame_score(good(), W, H, duration_norm=1.0) > 1.0,
      f"got={vp.frame_score(good(), W, H, duration_norm=1.0):.4f}")
_neg = make_fs(sharpness=0.0, brightness=0.0, contrast=0.0, clutter=0.09,
               subtitle=1.0, scene_corr=0.0)
check('★ 分数**不会 < 0**', vp.frame_score(_neg, W, H) >= 0.0,
      f"got={vp.frame_score(_neg, W, H):.4f}")

# ---------------------------------------------------------------------------
section('4. 字幕扣分在满分帧上也有效')
# ---------------------------------------------------------------------------
_clean = good()
_dirty = good()
_dirty.subtitle = 1.0
sc = vp.frame_score(_clean, W, H)
sd = vp.frame_score(_dirty, W, H)
check('★ 满分帧 + 字幕 → **严格小于** 满分帧 (旧实现: 完全相等)',
      sd < sc, f'干净 {sc:.4f} 带字幕 {sd:.4f}')
check('差值 ≈ SUBTITLE_PENALTY',
      abs((sc - sd) - vp.SUBTITLE_PENALTY) < 1e-6, f'差={sc - sd:.6f}')
_dirty2 = good()
_dirty2.subtitle = 0.5
check('扣分随字幕分线性',
      abs((sc - vp.frame_score(_dirty2, W, H)) - 0.5 * vp.SUBTITLE_PENALTY) < 1e-6)

# ---------------------------------------------------------------------------
section('5. 转场: 软惩罚, 不再淘汰帧')
# ---------------------------------------------------------------------------
_t1 = good()
_t2 = good()
_t2.scene_corr = 0.3
check('★ 转场扣分 = TRANSITION_PENALTY × (1 − corr)',
      abs((vp.frame_score(_t1, W, H) - vp.frame_score(_t2, W, H))
          - vp.TRANSITION_PENALTY * 0.7) < 1e-9)
check('★ 转场帧**不会被淘汰** (只是扣分)',
      vp.frame_score(_t2, W, H) > 0.0)

# ---------------------------------------------------------------------------
section('6. 干净度: 除数修好 → 这一项真的会区分')
# ---------------------------------------------------------------------------
check('密度 0 → 1.0', vp.clutter_score(0.0) == 1.0)
check('密度 0.05 → 0.0', vp.clutter_score(0.05) == 0.0)
check('密度 0.025 → 0.5', abs(vp.clutter_score(0.025) - 0.5) < 1e-9)
check('★ 密度 0.005 → 0.90 (实测: 干净帧)',
      abs(vp.clutter_score(0.005) - 0.90) < 1e-9)
check('★ 密度 0.086 → 0.00 (实测: 带系统提示框那种画面)',
      vp.clutter_score(0.086) == 0.0)
check('★ 两个密度差 0.03 的帧 → 得分差 ≥ 0.5 (旧实现差 < 0.002)',
      abs(vp.clutter_score(0.005) - vp.clutter_score(0.035)) >= 0.5,
      f"差={abs(vp.clutter_score(0.005) - vp.clutter_score(0.035)):.4f}")
_c = good()
_c.clutter = 0.005
_m = good()
_m.clutter = 0.030
check('★ 背景乱的帧**得分更低**',
      vp.frame_score(_m, W, H) < vp.frame_score(_c, W, H))

# ---------------------------------------------------------------------------
section('7. duration_norm 的返回范围')
# ---------------------------------------------------------------------------
_tracks = [vp.Track(track_id=0, frames=[0, 1, 2, 3],
                     timestamps=[0.0, 1.0, 2.0, 3.0],
                     boxes=[(100, 100, 100, 100)] * 4, total_seconds=3.0),
           vp.Track(track_id=1, frames=[4, 5],
                    timestamps=[10.0, 11.0],
                    boxes=[(100, 100, 100, 100)] * 2, total_seconds=1.0)]
_frames = [vp.FrameScore(index=i, timestamp=float(i)) for i in range(6)]
for _f in _frames:
    _f.subject = vp.Face(x=10, y=10, w=50, h=50, score=0.9)
_n = vp.duration_norm(_frames, _tracks)
_vals = list(_n.values())
check('返回值范围 = 0.0 ~ 1.0',
      all(0.0 <= v <= 1.0 for v in _vals), f'got={_vals}')
check('最长的那条轨迹 = 1.0', abs(max(_vals) - 1.0) < 1e-9, f'got={_vals}')
check('短的那条 < 1.0', min(_vals) < 0.9, f'got={_vals}')
check('★ `duration_weights` 已经改名成 `duration_norm`',
      not hasattr(vp, 'duration_weights'))

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
