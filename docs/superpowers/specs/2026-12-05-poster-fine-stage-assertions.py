#!/usr/bin/env python3
"""「人物海报」的**精筛阶段**（两阶段采样）—— 断言 2026-12-05 (Phase 2)。

**为什么要有这一层**: 粗筛只有 1 帧/秒, 而

- **字幕是间歇出现的**（一两句台词两三秒）→ 1 fps 看不见那些「干净的间隙」
- **眨眼只有 100~400 毫秒** → 1 fps 更看不见

实测: 同一时刻 ±1 秒的窗口里用 8 fps 重采样, 无字幕的帧比 1 fps 时
**多 6~16 倍**。

**这一层顺带解决**: 「转瞬即逝的运动模糊」—— 同一时刻前后几帧里挑一张
没有东西飞过去的。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-fine-stage-assertions.py
"""

import os
import sys
import tempfile
import threading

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

# ---------------------------------------------------------------------------
section('1. 常量')
# ---------------------------------------------------------------------------
check('精筛窗口半宽 = 1.0 秒', vp.FINE_SPAN_SECONDS == 1.0,
      f'got={vp.FINE_SPAN_SECONDS}')
check('精筛采样率 = 8 帧/秒', vp.FINE_FPS == 8.0, f'got={vp.FINE_FPS}')
check('做精筛的候选数 = 12', vp.FINE_CANDIDATES == 12,
      f'got={vp.FINE_CANDIDATES}')
check('精筛的检测尺寸 = 640', vp.FINE_DETECT_SIZE == 640,
      f'got={vp.FINE_DETECT_SIZE}')

if not HAVE_CV2:
    print('\n  ⚠ 跳过')
    sys.exit(1 if FAILED else 0)

# ---------------------------------------------------------------------------
# 造一段有脸的视频
# ---------------------------------------------------------------------------
_tmp = tempfile.mkdtemp()
_W, _H, _FPS, _DUR = 960, 540, 25, 6
_VIDEO = os.path.join(_tmp, 'fine.mp4')


def _build_video(path):
    raw = bytearray()
    for i in range(_FPS * _DUR):
        img = np.full((_H, _W, 3), 175, np.uint8)
        cv2.rectangle(img, (0, 0), (_W, 120), (110, 130, 100), -1)
        cx = 430 + int(90 * np.sin(i / 25.0))
        cy = 300
        cv2.ellipse(img, (cx, cy), (70, 92), 0, 0, 360, (190, 170, 150), -1)
        cv2.ellipse(img, (cx - 26, cy - 22), (12, 7), 0, 0, 360, (40, 40, 40), -1)
        cv2.ellipse(img, (cx + 26, cy - 22), (12, 7), 0, 0, 360, (40, 40, 40), -1)
        cv2.ellipse(img, (cx, cy + 18), (8, 16), 0, 0, 360, (170, 120, 110), -1)
        cv2.ellipse(img, (cx, cy + 58), (23, 9), 0, 0, 360, (120, 60, 60), -1)
        cv2.ellipse(img, (cx, cy + 210), (85, 140), 0, 0, 360, (60, 80, 160), -1)
        raw += img.tobytes()
    cmd = [vp.ffmpeg_path(), '-y', '-v', 'quiet', '-f', 'rawvideo',
           '-pix_fmt', 'bgr24', '-s', f'{_W}x{_H}', '-r', str(_FPS),
           '-i', '-', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', path]
    import subprocess
    subprocess.run(cmd, input=bytes(raw), capture_output=True, timeout=180)


_build_video(_VIDEO)

# ---------------------------------------------------------------------------
section('2. 精筛确实跑起来了')
# ---------------------------------------------------------------------------
_cands, _tracks, _w, _h = vp.analyze_video(
    _VIDEO, sample_fps=1.0, duration_seconds=_DUR, max_candidates=20,
    exclude_subtitles=True, exclude_closed_eyes=True, fine=True)
check('有候选', len(_cands) > 0, f'got={len(_cands)}')
check('★ 每个候选都带 **JPEG 字节** (出图时直接写盘)',
      all(getattr(c, 'jpeg', None) for c in _cands))
check('★ JPEG 的大小合理 (不是空壳)',
      all(2000 < len(c.jpeg) < 2_000_000 for c in _cands),
      f"got={[len(c.jpeg) for c in _cands]}")

# ---------------------------------------------------------------------------
section('3. ★ 精筛的帧是**原分辨率** (不是 960 缩略图)')
# ---------------------------------------------------------------------------
for _c in _cands[:3]:
    _img = cv2.imdecode(np.frombuffer(_c.jpeg, np.uint8), cv2.IMREAD_COLOR)
    check(f'{_c.timestamp:.1f}s 的 JPEG 是 {_W}x{_H} (源分辨率)',
          _img is not None and _img.shape[1] == _W and _img.shape[0] == _H,
          f"got={None if _img is None else _img.shape}")

# ---------------------------------------------------------------------------
section('4. 粗筛路径 (fine=False) 不带 JPEG')
# ---------------------------------------------------------------------------
_cands2, _t2, _w2, _h2 = vp.analyze_video(
    _VIDEO, sample_fps=1.0, duration_seconds=_DUR, max_candidates=20,
    exclude_subtitles=True, exclude_closed_eyes=True, fine=False)
check('fine=False 也能出候选', len(_cands2) > 0, f'got={len(_cands2)}')
check('fine=False 的候选**不带** JPEG (走旧的按时间戳抽)',
      not any(getattr(c, 'jpeg', None) for c in _cands2))

# ---------------------------------------------------------------------------
section('5. 排除在**精筛**那一层做 (不是粗筛)')
# ---------------------------------------------------------------------------
# 粗筛只有 1 帧/秒 → 在那里排除会把候选池砍光 (实测 41/44/25 → 8/8/8);
# 精筛是 8 帧/秒 → 无字幕的帧多 6~16 倍。
_pool_coarse = [c for c in _cands2]
check('粗筛候选数 ≥ 精筛候选数 (排除挪到了精筛, 池子不再被砍光)',
      len(_pool_coarse) >= len(_cands),
      f'粗筛 {len(_pool_coarse)} vs 精筛 {len(_cands)}')

# ---------------------------------------------------------------------------
section('6. 邻域里挑帧: 排除在窗口内生效')
# ---------------------------------------------------------------------------


def _blank(w=960, h=540, subtitle=False):
    img = np.full((h, w, 3), 170, np.uint8)
    if subtitle:
        # 底部一排「像字的块」→ 让字幕分上去
        for k in range(9):
            x = 200 + k * 40
            cv2.rectangle(img, (x, h - 70), (x + 28, h - 52),
                          (245, 245, 245), -1)
    return img


_fine_clean = [(0.0, _blank()), (0.125, _blank(subtitle=True)),
               (0.25, _blank(subtitle=True))]
_pick_clean, _img_clean = vp._pick_best_in_window(
    _fine_clean, True, False, 960, 540, False, 0.0)
check('★ 窗口里有干净帧 → 挑中**没有字幕**的那帧',
      _pick_clean is not None and _pick_clean.subtitle <= 0.5,
      f"got={None if _pick_clean is None else _pick_clean.subtitle}")
check('★ 挑中的不是 suspect 的 (没走兜底)',
      _pick_clean is not None and not _pick_clean.subtitle_suspect)

_all_dirty = [(0.0, _blank(subtitle=True)), (0.125, _blank(subtitle=True))]
_pick_dirty, _img_dirty = vp._pick_best_in_window(
    _all_dirty, True, False, 960, 540, False, 0.0)
check('★ 全都有字幕 → 走兜底, 并打上 **suspect** 标记',
      _pick_dirty is not None and _pick_dirty.subtitle_suspect,
      f"got={None if _pick_dirty is None else _pick_dirty.subtitle_suspect}")

# ---------------------------------------------------------------------------
section('7. 「停止」在精筛阶段也生效')
# ---------------------------------------------------------------------------
_ev = threading.Event()
_ev.set()
try:
    vp.analyze_video(_VIDEO, sample_fps=1.0, duration_seconds=_DUR,
                     max_candidates=20, cancel_event=_ev, fine=True)
    check('★ 已经置位的停止标志 → 抛 AnalysisCancelled', False, '没抛')
except vp.AnalysisCancelled:
    check('★ 已经置位的停止标志 → 抛 AnalysisCancelled', True)
except Exception as exc:                              # noqa: BLE001
    check('★ 已经置位的停止标志 → 抛 AnalysisCancelled', False, f'{exc!r}')

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
