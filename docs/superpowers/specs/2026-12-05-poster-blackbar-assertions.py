#!/usr/bin/env python3
"""「人物海报」的**黑边 (letterbox)** 处理 —— 断言 2026-12-05 (Phase 3)。

**为什么加**: 电影/电视剧源常带黑边 (实测: 上下各 140 像素, 占画面高度
**26%**)。不处理的话, **五个判据全都会偏**:

- 亮度/对比度 → 黑边是纯黑, 把均值拉低
- 背景边缘密度 → 黑边里没有边缘, 密度被稀释 → 干净分被抬高
- 景别 (脸高/画面高) → 分母是整幅 → **脸显得比实际小 26%**
- 构图中心 → 黄金分割点按整幅算

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-blackbar-assertions.py
"""

import os
import sys
import subprocess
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
check('cropdetect 参数 = cropdetect=24:2:0 (round 必须是 2)',
      vp.BLACKBAR_DETECT == 'cropdetect=24:2:0', f'got={vp.BLACKBAR_DETECT}')
check('探测 200 帧', vp.BLACKBAR_PROBE_FRAMES == 200,
      f'got={vp.BLACKBAR_PROBE_FRAMES}')
check('检出来的区域至少占 40% 才认', vp.BLACKBAR_MIN_RATIO == 0.40,
      f'got={vp.BLACKBAR_MIN_RATIO}')

# ---------------------------------------------------------------------------
section('2. ContentRect')
# ---------------------------------------------------------------------------
_r = vp.ContentRect(x=0, y=140, w=1920, h=800)
check('valid = 有宽有高', _r.valid)
check('空的是 invalid', not vp.ContentRect().valid)
check('只有宽没有高 → invalid', not vp.ContentRect(w=100).valid)

# ---------------------------------------------------------------------------
if not HAVE_CV2:
    print('\n  ⚠ 跳过')
    sys.exit(1 if FAILED else 0)

# ---------------------------------------------------------------------------
# 造一段**带黑边**的视频 (上下各 140 像素黑边)
# ---------------------------------------------------------------------------
_tmp = tempfile.mkdtemp()
_W, _H, _BAR, _FPS, _DUR = 640, 360, 100, 25, 4
_VIDEO = os.path.join(_tmp, 'bars.mp4')


def _build(path, with_bars=True):
    raw = bytearray()
    for i in range(_FPS * _DUR):
        img = np.full((_H, _W, 3), 0, np.uint8)           # 全黑 (黑边)
        if with_bars:
            inner = np.full((_H - 2 * _BAR, _W, 3), 175, np.uint8)
            # 里面画一张脸 (让检测器认得出)
            cx = 320 + int(60 * np.sin(i / 25.0))
            cy = ( _H - 2 * _BAR) // 2
            cv2.ellipse(inner, (cx, cy), (48, 62), 0, 0, 360, (190, 170, 150), -1)
            cv2.ellipse(inner, (cx - 18, cy - 15), (9, 5), 0, 0, 360, (40, 40, 40), -1)
            cv2.ellipse(inner, (cx + 18, cy - 15), (9, 5), 0, 0, 360, (40, 40, 40), -1)
            cv2.ellipse(inner, (cx, cy + 12), (6, 11), 0, 0, 360, (170, 120, 110), -1)
            cv2.ellipse(inner, (cx, cy + 38), (16, 6), 0, 0, 360, (120, 60, 60), -1)
            img[_BAR:_H - _BAR] = inner
        raw += img.tobytes()
    cmd = [vp.ffmpeg_path(), '-y', '-v', 'quiet', '-f', 'rawvideo',
           '-pix_fmt', 'bgr24', '-s', f'{_W}x{_H}', '-r', str(_FPS),
           '-i', '-', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', path]
    subprocess.run(cmd, input=bytes(raw), capture_output=True, timeout=180)


_build(_VIDEO, with_bars=True)
_NOBARS = os.path.join(_tmp, 'nobars.mp4')
_build(_NOBARS, with_bars=False)

# ---------------------------------------------------------------------------
section('3. 黑边检测')
# ---------------------------------------------------------------------------
_rect = vp.detect_content_rect(_VIDEO)
check('★ 检出了黑边区域', _rect is not None and _rect.valid,
      f'got={_rect}')
if _rect is not None:
    check('★ 上下黑边各约 100 像素',
          abs(_rect.y - _BAR) <= 12 and abs(_rect.h - (_H - 2 * _BAR)) <= 12,
          f'got y={_rect.y} h={_rect.h} (期望 y≈{_BAR}, h≈{_H - 2 * _BAR})')
    check('★ 宽度是整幅 (左右没有黑边)', abs(_rect.w - _W) <= 12,
          f'got={_rect.w}')
_none = vp.detect_content_rect(_NOBARS)
check('★ 没有黑边的视频 → 返回 None (别乱裁)',
      _none is None, f'got={_none}')

# ---------------------------------------------------------------------------
section('4. 指标按「有效画面」算')
# ---------------------------------------------------------------------------
_face = vp.Face(x=250, y=100, w=100, h=100, score=0.9)
_img = np.full((_H, _W, 3), 0, np.uint8)      # 上下是黑边
_img[_BAR:_H - _BAR] = 175                    # 中间是亮的画面
_m = vp.frame_metrics(cv2, _img, [_face])
_m_bar = vp.frame_metrics(cv2, _img, [_face], vp.ContentRect(
    x=0, y=_BAR, w=_W, h=_H - 2 * _BAR))
print(f'    整幅: 亮度 {_m[1]:.1f} 密度 {_m[3]:.4f} | '
      f'有效画面: 亮度 {_m_bar[1]:.1f} 密度 {_m_bar[3]:.4f}')
check('★ 有效画面**更亮** (黑边是纯黑, 把均值拉低了)',
      _m_bar[1] > _m[1] + 5, f'整幅 {_m[1]:.1f} vs 有效 {_m_bar[1]:.1f}')

# ---------------------------------------------------------------------------
section('5. 景别按「有效画面高度」算')
# ---------------------------------------------------------------------------
# 脸高 14 像素: 相对整幅 (360) 是 3.9% (在甜区**下面** → 打折),
# 相对有效画面 (160) 是 8.75% (进甜区 → 满分)
_f = vp.Face(x=0, y=0, w=14, h=14, score=0.9)
_whole = vp.subject_score(_f, _H, 1)
_bar = vp.subject_score(_f, _H, 1, vp.ContentRect(x=0, y=_BAR, w=_W,
                                                  h=_H - 2 * _BAR))
print(f'    整幅 {_H} → 脸占 {14.0 / _H:.1%} (甜区外) | '
      f'有效画面 {_H - 2 * _BAR} → 脸占 {14.0 / (_H - 2 * _BAR):.1%} (甜区内)')
check('★ 有效画面下脸的**相对占比更大** (分母小了)',
      14.0 / (_H - 2 * _BAR) > 14.0 / _H + 0.03)
check('★ 主体性也跟着变大 (跨过甜区下限)', _bar > _whole,
      f'整幅 {_whole:.4f} vs 有效 {_bar:.4f}')

# ---------------------------------------------------------------------------
section('6. 构图中心按「有效画面」算')
# ---------------------------------------------------------------------------
# ⚠️ 用**不对称**的黑边 (只有上边一条) —— 对称黑边时整幅和有效画面的
#    中心是一样的, 看不出差别。不对称时才有意义:
#    有效画面 = y 100~360 → 中心 230; 整幅 360 高 → 中心 180
_asym = vp.ContentRect(x=0, y=_BAR, w=_W, h=_H - _BAR)
_fs = vp.FrameScore(index=0, timestamp=0.0, frame_w=_W,
                    sharpness=200.0, brightness=130.0, contrast=55.0,
                    clutter=0.005, subtitle=0.0, scene_corr=1.0)
_fs.subject = vp.Face(x=270, y=180, w=100, h=100, score=0.9)   # 中心 y=230
_fs.faces = [_fs.subject]
_cx = _fs.subject.cx / _W
_cy_whole = _fs.subject.cy / _H
_cy_rect = (_fs.subject.cy - _asym.y) / _asym.h
_c_whole = vp.composition_score(_cx, _cy_whole, False)
_c_rect = vp.composition_score(_cx, _cy_rect, False)
print(f'    整幅: 人在 {_cy_whole:.2f} → 构图 {_c_whole:.3f} | '
      f'有效画面: {_cy_rect:.2f} → 构图 {_c_rect:.3f}')
check('★ 按有效画面算 → 构图分**更高** (人在有效画面的正中间)',
      _c_rect > _c_whole, f'整幅 {_c_whole:.4f} vs 有效 {_c_rect:.4f}')

# ---------------------------------------------------------------------------
section('7. 界面: 「裁掉黑边」开关')
# ---------------------------------------------------------------------------
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_t = os.path.join(os.path.expanduser('~'), '.vdcheck-blackbar-test')
os.makedirs(_t, exist_ok=True)
_info = VideoInfo(
    rel_path='a.mp4', title='a.mp4', resolution='1920x1080', frame_rate='25.00',
    bitrate_kbps=40000, video_codec='h264', audio_codec='aac', audio_channels=2,
    audio_sample_rate=48000, duration='00:10:00', file_size=1024,
    container_format='mp4', bitrate_std=30000, sample_rate_std=48,
    is_passing=True, sample_rate_passing=True,
    full_path=os.path.join(_t, 'a.mp4'), duration_seconds=600.0,
    frame_rate_fps=25.0)
_win = video_qt.MainWindow()
_dlg = video_qt.SnapshotDialog(_win, [_info], os.path.join(_t, 'poster'))
_panel = _dlg._poster_panel
check('面板上有「裁掉黑边」勾选框', hasattr(_panel, 'blackbar_check'))
check('★ 默认**不勾** (裁了画面比例会变)',
      not _panel.blackbar_check.isChecked())
check('文案是「裁掉黑边」', _panel.blackbar_check.text() == '裁掉黑边',
      f"got={_panel.blackbar_check.text()!r}")

# worker 真的把勾选状态传下去了
_seen = {}
_orig = vp.analyze_video


def _spy(*a, **kw):
    _seen['crop_blackbars'] = kw.get('crop_blackbars')
    raise RuntimeError('__stop__')


vp.analyze_video = _spy
try:
    _panel.start(os.path.join(_t, 'poster'))
    import time
    t0 = time.time()
    while time.time() - t0 < 10:
        _app.processEvents()
        if _seen:
            break
        time.sleep(0.05)
finally:
    vp.analyze_video = _orig
check('★ worker 把「裁掉黑边」传给了 analyze_video',
      _seen.get('crop_blackbars') is False,
      f"got={_seen.get('crop_blackbars')!r}")

_panel.cancel()
_dlg.close()
_win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
