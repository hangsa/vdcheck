#!/usr/bin/env python3
"""「人物海报」去重的分辨率无关性断言 —— 2026-12-05。

`frames_similar` 以前拿主体框的**原始像素**位移比 40px —— 同一个数字在
不同分辨率下含义完全不同:

| 分辨率 | 40px 相当于画面宽的 |
|---|---|
| 720p | 3.1% |
| 1080p | 2.1% |
| 4K | **1.0%** |

→ 4K 里「人动了 40px」根本不算动 (同一镜头被当成不同画面), 720p 里却算
动了很多 → 「最多 N 张」在 4K 下容易凑满、720p 下不容易。

现在位移阈值统一在 `METRIC_WIDTH` 宽的画布上算 (`DEDUP_METRIC_PX`),
**1080p 的行为跟以前一模一样**, 另外两档向它看齐。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-dedup-resolution-assertions.py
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

RESOLUTIONS = (1280, 1920, 3840)      # 720p / 1080p / 4K


def fs_at(idx, ts, x, y=300, w=300, h=300, score=0.8, frame_w=1920):
    f = vp.FrameScore(index=idx, timestamp=ts, sharpness=200.0,
                      brightness=130.0, contrast=50.0, clutter=5.0,
                      frame_w=frame_w)
    f.subject = vp.Face(x=x, y=y, w=w, h=h, score=1.0)
    f.faces = [f.subject]
    f.score = score
    return f


# ---------------------------------------------------------------------------
section('常量')
# ---------------------------------------------------------------------------
check('去重阈值 = 20px (960 宽的画布)',
      vp.DEDUP_METRIC_PX == 20, f'got={vp.DEDUP_METRIC_PX}')
check('画布宽度 = 960', vp.METRIC_WIDTH == 960, f'got={vp.METRIC_WIDTH}')
check('20px 在 960 宽的画布上 = 画面宽的 2.08%',
      abs(vp.DEDUP_METRIC_PX / vp.METRIC_WIDTH - 0.0208) < 0.0001,
      f'got={vp.DEDUP_METRIC_PX / vp.METRIC_WIDTH:.4f}')

# ---------------------------------------------------------------------------
section('1. 同样的相对位移 → 三档分辨率判定一致')
# ---------------------------------------------------------------------------
for frac, want_similar, label in ((0.015, True, '1.5% (小动)'),
                                  (0.05, False, '5% (大动)')):
    verdicts = []
    for fw in RESOLUTIONS:
        x0 = int(fw * 0.40)
        x1 = x0 + int(fw * frac)
        a = fs_at(0, 0.0, x0, frame_w=fw)
        b = fs_at(1, 5.0, x1, frame_w=fw)
        verdicts.append(vp.frames_similar(a, b))
    check(f'主体移动 {label} → 三档分辨率判定一致',
          len(set(verdicts)) == 1, f'got={verdicts}')
    check(f'  → 判定为「相似」(期望 {want_similar})',
          verdicts[0] is want_similar, f'got={verdicts[0]}')

# ---------------------------------------------------------------------------
section('2. 1080p 的行为跟以前一模一样')
# ---------------------------------------------------------------------------
# 以前: 原始像素位移 ≤ 40 → 相似
for dx, want in ((39, True), (41, False)):
    a = fs_at(0, 0.0, 800, frame_w=1920)
    b = fs_at(1, 5.0, 800 + dx, frame_w=1920)
    got = vp.frames_similar(a, b)
    check(f'1080p 下位移 {dx}px → {"相似" if want else "不相似"}',
          got is want, f'got={got}')

# 4K 的边界从「原始 40px」挪到了「画面宽的 2.08%」= 80px
a = fs_at(0, 0.0, 1500, frame_w=3840)
b40 = fs_at(1, 5.0, 1540, frame_w=3840)      # 40px = 1.04%
b80 = fs_at(1, 5.0, 1580, frame_w=3840)      # 80px = 2.08%
b81 = fs_at(1, 5.0, 1581, frame_w=3840)      # 81px = 2.11%
check('4K 下位移 40px → 相似 (1.04%, 新旧一致)', vp.frames_similar(a, b40))
check('4K 下位移 80px → 相似 (2.08%, 新边界; 以前 40px 就判不相似了)',
      vp.frames_similar(a, b80))
check('4K 下位移 81px → 不相似 (超过 2.08%)',
      not vp.frames_similar(a, b81))
check('★ 4K 下位移 60px → 现在「相似」(1.56%); 以前是「不相似」(60 > 40)',
      vp.frames_similar(a, fs_at(1, 5.0, 1560, frame_w=3840)))

# ---------------------------------------------------------------------------
section('3. 面积比那一半没变 (本来就是相对的)')
# ---------------------------------------------------------------------------
# ⚠️ 框变宽 → **中心会跟着偏** (x 不变但 w 变了) → 得把 x 调回去,
#    只让面积变、中心不动, 才是单独测「面积比」这一条
a = fs_at(0, 0.0, 800, w=300, h=300, frame_w=1920)     # 中心 x=950
b = fs_at(1, 5.0, 750, w=400, h=300, frame_w=1920)     # 中心 x=950, 面积比 1.33
check('面积比 1.33 → 相似 (阈值 1.35)',
      vp.frames_similar(a, b))
b2 = fs_at(2, 5.0, 700, w=500, h=300, frame_w=1920)    # 中心 x=950, 面积比 1.67
check('面积比 1.67 → 不相似',
      not vp.frames_similar(a, b2))

# ---------------------------------------------------------------------------
section('4. 其它规则没变')
# ---------------------------------------------------------------------------
a = fs_at(0, 0.0, 800, frame_w=1920)
b = fs_at(1, 0.2, 1900, frame_w=1920)      # 时间差 0.2s → 直接判相似
check('时间差 < 0.5 秒 → 判相似 (位置再远也算)', vp.frames_similar(a, b))
c = vp.FrameScore(index=9, timestamp=3.0)
check('没有主体的帧 → 不相似', not vp.frames_similar(a, c))
check('两个都没有主体 → 不相似', not vp.frames_similar(c, c))

# ---------------------------------------------------------------------------
section('5. select_best 用的是新规则')
# ---------------------------------------------------------------------------
# 三帧: 前两帧几乎一样 (小位移), 第三帧差很远
pool = [fs_at(0, 0.0, 800, frame_w=1920),
        fs_at(1, 5.0, 810, frame_w=1920),      # 10px → 相似
        fs_at(2, 10.0, 1700, frame_w=1920)]    # 900px → 不相似
picked = vp.select_best(pool, limit=3)
check('去重后只剩 2 张 (前两帧合并)', len(picked) == 2, f'got={len(picked)}')
check('选出的按时间排序', picked[0].timestamp <= picked[-1].timestamp)

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
