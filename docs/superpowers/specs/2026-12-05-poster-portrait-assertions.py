#!/usr/bin/env python3
"""「人物海报」的竖屏处理断言 —— 2026-12-05。

竖屏 (portrait) 在这个功能里有四处要照顾到:

1. **构图中心**: 竖屏的主体位置要按**竖屏**的黄金点 (0.5 / 0.42) 算,
   不是横屏的 (0.5 / 0.45)。以前 `analyze_video` 一律按横屏算 ——
   而这个分现在直接决定**选哪一帧**。
2. **预览缩略图**: 竖屏海报 (1080x1920) 按宽度缩到 320 是 569 高,
   塞进 180px 高的格子 → **上下被裁掉, 只剩中间三分之一**。
   要「按比例装进框里」。
3. **放大弹窗**: 人物海报放大看的是**原分辨率** (4K = 3840x2160),
   直接塞进 QLabel 会把弹窗撑到屏幕外 → 要缩到屏幕放得下。
4. **定点截图的缩略图缓存**: 竖屏按宽度缩 → 每格多存 3 倍内存。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-portrait-assertions.py
"""

import os
import subprocess
import sys
import tempfile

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

FFMPEG = vp.ffmpeg_path()
HAVE_FFMPEG = bool(FFMPEG) and (
    os.path.exists(FFMPEG) or subprocess.call(['which', FFMPEG],
                                             stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL) == 0)

_tmp = tempfile.mkdtemp()

# ---------------------------------------------------------------------------
section('1. 构图中心: 横屏 vs 竖屏')
# ---------------------------------------------------------------------------
cy = 0.25                                    # 主体偏上
land = vp.composition_score(0.5, cy, portrait=False)
port = vp.composition_score(0.5, cy, portrait=True)
check('竖屏的构图中心跟横屏不一样 (0.42 vs 0.45)',
      abs(land - port) > 1e-9, f'land={land} port={port}')
check('主体偏上时, 竖屏的中心点给分更高 (更贴近 0.42)',
      port > land, f'land={land} port={port}')
check('两个中心点正中间 (cy=0.435) 时两者相同',
      abs(vp.composition_score(0.5, 0.435, portrait=False)
          - vp.composition_score(0.5, 0.435, portrait=True)) < 1e-9)

# ---------------------------------------------------------------------------
if not HAVE_FFMPEG:
    print('\n  ⚠ 没有 ffmpeg —— 跳过需要素材的断言')
    sys.exit(1 if FAILED else 0)

import cv2  # noqa: E402
import numpy as np  # noqa: E402


def draw_face(img, cx, cy, s=1.0):
    """合成卡通脸 (几何与已验证能检出的那套一致, 整体缩放 s)。"""
    def e(cx_, cy_, a, b, color):
        cv2.ellipse(img, (int(cx_), int(cy_)),
                    (max(2, int(a * s)), max(2, int(b * s))),
                    0, 0, 360, color, -1)
    e(cx, cy, 95, 125, (190, 170, 150))
    e(cx - 35, cy - 30, 15, 9, (40, 40, 40))
    e(cx + 35, cy - 30, 15, 9, (40, 40, 40))
    e(cx, cy + 25, 11, 21, (170, 120, 110))
    e(cx, cy + 78, 30, 11, (120, 60, 60))
    e(cx, cy + 300, 110, 180, (60, 80, 160))


def make_video(path, w, h, fps, seconds, face_at):
    raw = bytearray()
    for i in range(fps * seconds):
        img = np.full((h, w, 3), 180, np.uint8)
        draw_face(img, *face_at)
        raw += img.tobytes()
    subprocess.run([FFMPEG, '-y', '-v', 'quiet', '-f', 'rawvideo', '-pix_fmt',
                    'bgr24', '-s', f'{w}x{h}', '-r', str(fps), '-i', '-', '-c:v',
                    'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                    path], input=bytes(raw))
    return path


# ---------------------------------------------------------------------------
section('2. analyze_video 按视频朝向选构图中心')
# ---------------------------------------------------------------------------
# 竖屏 720x1280, 主体偏上 (cy ≈ 0.28)
PW, PH = 720, 1280
PV = make_video(os.path.join(_tmp, 'portrait.mp4'), PW, PH, 24, 6,
                (360, 360))
LV = make_video(os.path.join(_tmp, 'landscape.mp4'), 1280, 720, 24, 6,
                (640, 180))

cands_p, tracks_p, wp, hp = vp.analyze_video(PV, sample_fps=1.0,
                                              max_candidates=10,
                                              duration_seconds=6.0)
check('竖屏视频: 宽 < 高', wp < hp, f'got={wp}x{hp}')
check('竖屏视频: 检出了人脸', len(cands_p) > 0, f'got={len(cands_p)}')

if cands_p:
    weights = vp.duration_weights(cands_p, tracks_p)
    same_portrait = True
    comp_differs = False
    for c in cands_p:
        w8 = weights.get(c.index, 1.0)
        p_true = vp.frame_score(c, wp, hp, portrait=True, duration_weight=w8)
        if abs(c.score - p_true) > 1e-9:
            same_portrait = False
        # 直接比**构图项** —— 总分可能被 clamp 到 1.0 掩盖掉这点差别
        _cx = c.subject.cx / wp
        _cy = c.subject.cy / hp
        if abs(vp.composition_score(_cx, _cy, True)
               - vp.composition_score(_cx, _cy, False)) > 1e-9:
            comp_differs = True
    check('★ 候选的分数是用**竖屏**构图中心算的',
          same_portrait, '分数对不上 portrait=True')
    check('（这个视频的主体位置上, 竖屏/横屏的构图分确实不同 —— '
          '上一条断言才有意义）', comp_differs)

    # 竖屏和横屏用同一个中心点会选出不同的帧
    cands_l, tracks_l, wl, hl = vp.analyze_video(LV, sample_fps=1.0,
                                                  max_candidates=10,
                                                  duration_seconds=6.0)
    check('横屏视频: 宽 > 高', wl > hl, f'got={wl}x{hl}')

# ---------------------------------------------------------------------------
section('3. 界面: 竖屏预览 / 放大 / 缓存')
# ---------------------------------------------------------------------------
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

# 造一张竖屏图 (1080x1920)
port_png = os.path.join(_tmp, 'portrait.png')
cv2.imwrite(port_png, np.full((1920, 1080, 3), 90, np.uint8))
land_png = os.path.join(_tmp, 'landscape.png')
cv2.imwrite(land_png, np.full((720, 1920, 3), 90, np.uint8))

# --- 海报预览 ---
_win = video_qt.MainWindow()
_dlg = video_qt.SnapshotDialog(_win, [], _tmp)
_panel = _dlg._poster_panel
_panel._results[0] = [(port_png, 0.9)] if _panel._preview_labels else []
# 面板是按文件建的, 这里手工加一行来放图
if not _panel._preview_labels:
    from PySide6.QtWidgets import QLabel, QHBoxLayout  # noqa: E402
    line = QHBoxLayout()
    lbl = QLabel('…')
    lbl.setFixedSize(_panel.PREVIEW_W, _panel.PREVIEW_H)
    line.addWidget(lbl)
    _panel._preview_rows.append(line)
    _panel._preview_labels.append([lbl])
    _panel._results[0] = [(port_png, 0.9)]
_panel._paint_row(0)
_pm = _panel._preview_labels[0][0].pixmap()
check('竖屏预览: 缩略图装得进框 (高 ≤ 180)',
      not _pm.isNull() and _pm.height() <= _panel.PREVIEW_H,
      f'got={_pm.width()}x{_pm.height()}')
check('竖屏预览: 宽 ≤ 320', not _pm.isNull() and _pm.width() <= _panel.PREVIEW_W,
      f'got={_pm.width()}x{_pm.height()}')
check('竖屏预览: 保持比例 (不是被裁的 320x180)',
      not _pm.isNull() and _pm.width() < _pm.height(),
      f'got={_pm.width()}x{_pm.height()}')

# --- 放大弹窗 ---
big_png = os.path.join(_tmp, 'big.png')
cv2.imwrite(big_png, np.full((2160, 3840, 3), 70, np.uint8))
_dlg2 = video_qt.EnlargeDialog(None, big_png, '大图')
_w, _h = _dlg2._pixmap.width(), _dlg2._pixmap.height()
_max_w, _max_h = video_qt.EnlargeDialog._fit_size()
check('放大弹窗: 4K 图被缩到屏幕放得下',
      _w <= _max_w and _h <= _max_h, f'got={_w}x{_h} 上限={_max_w}x{_max_h}')
check('放大弹窗: 缩放后仍是 16:9',
      abs(_w / _h - 3840 / 2160) < 0.02, f'got={_w}x{_h}')
_dlg2.close()

# --- 定点截图的缩略图缓存 (缓存在 **delegate** 里) ---
_delegate = video_qt.SnapshotDelegate()
_ok = _delegate.set_thumbnail(0, 0, port_png)
_pm2 = _delegate.thumbnail(0, 0)
check('定点截图缓存: 竖屏缩略图装得进 320x180',
      _ok and _pm2 is not None and not _pm2.isNull()
      and _pm2.height() <= video_qt.SNAPSHOT_MEM_H
      and _pm2.width() <= video_qt.SNAPSHOT_MEM_W,
      f'got={None if _pm2 is None else (_pm2.width(), _pm2.height())}')
check('定点截图缓存: 竖屏不会被按宽度缩成 320 宽',
      _pm2 is not None and _pm2.width() < video_qt.SNAPSHOT_MEM_W,
      f'got={None if _pm2 is None else (_pm2.width(), _pm2.height())}')

_dlg.close()
_win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
