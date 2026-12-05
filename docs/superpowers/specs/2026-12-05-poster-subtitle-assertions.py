#!/usr/bin/env python3
"""「人物海报」的**硬字幕**判断 —— 断言 2026-12-05。

海报上带字幕很难看 → 选图时要避开带字幕的画面。

设计 (为什么不是「有/没有字幕」的开关):

- 实测 (12 张真实干净帧 + 60 张合成字幕帧): 二值判定的误判/漏判都太高
  (门槛 0.5 → 干净帧误判 1/12, 字幕帧漏判 19/60) —— **不能当开关用**
- 但**排序能力很好** (AUC 0.944) → 所以做成**连续分数**:
  · 打分时**加性扣分** (`SUBTITLE_PENALTY`)
  · 界面上的「排除字幕」勾上时, 分数超线的帧**不进候选池**
    (但**全被踢光就退回全部** —— 绝不能一颗都不剩)

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-subtitle-assertions.py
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

# ---------------------------------------------------------------------------
section('0. OpenCV 装了没')
# ---------------------------------------------------------------------------
try:
    import cv2  # noqa: E402
    import numpy as np  # noqa: E402
    HAVE_CV2 = True
except ImportError:
    HAVE_CV2 = False
    print('  ⚠ 没装 OpenCV —— 跳过需要素材的断言')

# ---------------------------------------------------------------------------
section('1. 常量')
# ---------------------------------------------------------------------------
check('排除门槛 = 0.50', vp.SUBTITLE_EXCLUDE_LIMIT == 0.50,
      f'got={vp.SUBTITLE_EXCLUDE_LIMIT}')
check('扣分 = 0.35 (2026-12-05 改)', vp.SUBTITLE_PENALTY == 0.35,
      f'got={vp.SUBTITLE_PENALTY}')
check('看两条带 (底部 + 顶部)', len(vp.SUBTITLE_BANDS) == 2,
      f'got={vp.SUBTITLE_BANDS}')

if not HAVE_CV2:
    print('\n  ⚠ 跳过')
    print(f'\n{"=" * 60}')
    print(f'⚠ 部分跳过 ({PASSED} 条通过)')
    sys.exit(1 if FAILED else 0)


# ---------------------------------------------------------------------------
# 测试用的画面 (不用 PIL —— 断言脚本的环境没有它)
# ---------------------------------------------------------------------------
def clean_frame(w=960, h=540):
    """一张「干净」画面: 平滑底色 + 两个色块 (没有字)。"""
    img = np.full((h, w, 3), 120, np.uint8)
    cv2.rectangle(img, (100, 100), (400, 300), (200, 180, 150), -1)
    cv2.circle(img, (700, 200), 80, (90, 140, 200), -1)
    return img


def glyph_row(w=960, h=540, n=8, top=0.86, hh=22, gw=20):
    """一排**实心**小块 —— 模拟实心填充的字幕 (真字幕就是实心的)。"""
    img = clean_frame(w, h)
    y = int(h * top)
    x0 = (w - (n * gw + (n - 1) * 3)) // 2
    for i in range(n):
        cv2.rectangle(img, (x0 + i * (gw + 3), y),
                      (x0 + i * (gw + 3) + gw, y + hh), (255, 255, 255), -1)
    return img


# ---------------------------------------------------------------------------
section('2. 检测器: 干净帧 vs 字幕帧')
# ---------------------------------------------------------------------------
s_clean = vp.subtitle_score(cv2, clean_frame())
s_sub = vp.subtitle_score(cv2, glyph_row(n=8))
check('干净帧 → 分数很低', s_clean < 0.3, f'got={s_clean:.3f}')
check('一排字幕 → 分数很高', s_sub > 0.5, f'got={s_sub:.3f}')
check('分数在 0~1 之间', 0.0 <= s_clean <= 1.0 and 0.0 <= s_sub <= 1.0)
check('字幕帧明显高于干净帧', s_sub > s_clean + 0.4,
      f'干净={s_clean:.3f} 字幕={s_sub:.3f}')

check('字越多分越高 (4 个字也认得出来)',
      vp.subtitle_score(cv2, glyph_row(n=4)) > 0.5,
      f"got={vp.subtitle_score(cv2, glyph_row(n=4)):.3f}")

_top = glyph_row(n=8, top=0.06)
check('顶部那条带也认 (有些片子字幕在上面)',
      vp.subtitle_score(cv2, _top) > 0.5,
      f"got={vp.subtitle_score(cv2, _top):.3f}")

_noise = np.random.randint(0, 255, (540, 960, 3), dtype=np.uint8)
check('纯噪点不算字幕', vp.subtitle_score(cv2, _noise) < 0.5,
      f"got={vp.subtitle_score(cv2, _noise):.3f}")

# ---------------------------------------------------------------------------
section('3. 打分时扣分')
# ---------------------------------------------------------------------------
fs = vp.FrameScore(index=0, timestamp=0.0, sharpness=200.0, brightness=130.0,
                    contrast=50.0, clutter=5.0, frame_w=1920)
fs.subject = vp.Face(x=800, y=200, w=300, h=300, score=1.0)
fs.faces = [fs.subject]

plain = vp.frame_score(fs, 1920, 1080)
fs.subtitle = 1.0
with_sub = vp.frame_score(fs, 1920, 1080)
check('有字幕 → 分数更低', with_sub < plain,
      f'plain={plain:.4f} with={with_sub:.4f}')
check('扣的正好是 SUBTITLE_PENALTY × 字幕分',
      abs((plain - with_sub) - vp.SUBTITLE_PENALTY) < 1e-9,
      f'扣了={plain - with_sub:.4f}')
fs.subtitle = 0.5
half = vp.frame_score(fs, 1920, 1080)
check('字幕分一半 → 扣一半', abs((plain - half) - vp.SUBTITLE_PENALTY * 0.5) < 1e-9,
      f'扣了={plain - half:.4f}')
check('扣分是**加性**的 (不被 clamp 吃掉)',
      abs((plain - half) - (plain - with_sub) * 0.5) < 1e-9)

# ---------------------------------------------------------------------------
section('4. 硬排除 + 兜底')
# ---------------------------------------------------------------------------


def mk(idx, sub):
    f = vp.FrameScore(index=idx, timestamp=0.0, subtitle=sub)
    f.subject = vp.Face(x=100, y=100, w=100, h=100, score=1.0)
    return f


frames = [mk(0, 0.0), mk(1, 0.1), mk(2, 0.9), mk(3, 0.8)]
kept = vp.exclude_subtitle_frames(frames)
check('超线的被踢掉', [f.index for f in kept] == [0, 1],
      f'got={[f.index for f in kept]}')
# ⚠️ **2026-12-05 兜底改成「最不坏」**: 以前是「全被踢光就退回全部」——
#    那会**输出带字幕的海报**, 而「无字幕」是硬需求。现在退回**字幕分最低的
#    一批**, 并打上 `subtitle_suspect` 标记 (界面标注「可能含字幕」)。
_all = vp.exclude_subtitle_frames([mk(0, 0.9), mk(1, 0.95)])
check('★ 全被踢光 → 退回**最不坏的一批** (字幕分最低的)',
      [f.index for f in _all] == [0, 1] and
      all(f.subtitle_suspect for f in _all),
      f'got={[f.index for f in _all]} suspect='
      f'{[f.subtitle_suspect for f in _all]}')
_far = vp.exclude_subtitle_frames([mk(0, 0.95), mk(1, 0.60)])
check('★ 全被踢光 → 只留字幕分最低的那批 (不是全部)',
      [f.index for f in _far] == [1],
      f'got={[f.index for f in _far]}')
check('★ 兜底出来的帧都带 suspect 标记',
      all(f.subtitle_suspect for f in _far))
check('没有超线的 → 原样返回, **不带** suspect 标记',
      len(vp.exclude_subtitle_frames([mk(0, 0.0), mk(1, 0.2)])) == 2
      and not any(f.subtitle_suspect
                  for f in vp.exclude_subtitle_frames([mk(0, 0.0), mk(1, 0.2)])))
check('兜底余量 = 0.15', vp.SUBTITLE_FALLBACK_MARGIN == 0.15,
      f'got={vp.SUBTITLE_FALLBACK_MARGIN}')

# ---------------------------------------------------------------------------
section('5. 界面: 「排除字幕」开关')
# ---------------------------------------------------------------------------
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_tmp = os.path.join(os.path.expanduser('~'), '.vdcheck-subtitle-test')
os.makedirs(_tmp, exist_ok=True)


def make_info(name='a.mp4'):
    return VideoInfo(
        rel_path=name, title=name, resolution='1920x1080', frame_rate='25.00',
        bitrate_kbps=40000, video_codec='h264', audio_codec='aac',
        audio_channels=2, audio_sample_rate=48000, duration='00:10:00',
        file_size=1024, container_format='mp4', bitrate_std=30000,
        sample_rate_std=48, is_passing=True, sample_rate_passing=True,
        full_path=os.path.join(_tmp, name), duration_seconds=600.0,
        frame_rate_fps=25.0)


win = video_qt.MainWindow()
dlg = video_qt.SnapshotDialog(win, [make_info()], os.path.join(_tmp, 'poster'))
panel = dlg._poster_panel
check('面板上有「排除字幕」勾选框', hasattr(panel, 'subtitle_check'))
check('默认勾上', panel.subtitle_check.isChecked())
check('文案是「排除字幕」', panel.subtitle_check.text() == '排除字幕',
      f"got={panel.subtitle_check.text()!r}")

# 起跑时锁定, 收尾后恢复
panel._state = 'running'
panel.limit_spin.setEnabled(False)
panel.sample_spin.setEnabled(False)
panel.subtitle_check.setEnabled(False)
check('跑的时候锁住', not panel.subtitle_check.isEnabled())
panel.handle_message(('best_done', (0, 1, False)))
check('跑完恢复', panel.subtitle_check.isEnabled())

# worker 真的把勾选状态传下去了
_seen = {}
_orig = vp.analyze_video


def _spy(*a, **kw):
    _seen['exclude_subtitles'] = kw.get('exclude_subtitles')
    raise RuntimeError('__stop__')


vp.analyze_video = _spy
try:
    panel.start(os.path.join(_tmp, 'poster'))
    import time
    t0 = time.time()
    while time.time() - t0 < 10:
        _app.processEvents()
        if _seen:
            break
        time.sleep(0.05)
finally:
    vp.analyze_video = _orig
check('★ worker 把「排除字幕」传给了 analyze_video',
      _seen.get('exclude_subtitles') is True,
      f"got={_seen.get('exclude_subtitles')!r}")

panel.cancel()
dlg.close()
win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
