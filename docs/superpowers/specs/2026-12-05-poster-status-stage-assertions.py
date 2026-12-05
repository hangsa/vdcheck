#!/usr/bin/env python3
"""「人物海报」的状态行 —— 要说清**哪一条视频**、**哪个阶段** —— 断言
2026-12-05。

以前状态行只有一句「正在分析…」:

- 不知道在处理**哪一条**视频 (几十个视频时完全没头绪)
- 不知道到了**哪个阶段** (分析最慢 / 选片很快 / 出图要写盘)

现在 worker 每个阶段都报一次 ('best_stage'), 状态行变成:

    正在精选 3/10 (a.mp4 · 分析)

**每个视频那一行**也显示自己的阶段 (状态行只能显示一个 —— 视频之间
是并行的)。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-status-stage-assertions.py
"""

import os
import queue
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


from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_tmp = tempfile.mkdtemp()


def make_info(name='a.mp4', full_path=None):
    return VideoInfo(
        rel_path=name, title=name, resolution='1280x720', frame_rate='25.00',
        bitrate_kbps=40000, video_codec='h264', audio_codec='aac',
        audio_channels=2, audio_sample_rate=48000, duration='00:00:10',
        file_size=1024, container_format='mp4', bitrate_std=30000,
        sample_rate_std=48, is_passing=True, sample_rate_passing=True,
        full_path=full_path or os.path.join(_tmp, name),
        duration_seconds=10.0, frame_rate_fps=25.0)


def make_dlg(files=None):
    win = video_qt.MainWindow()
    files = files if files is not None else [make_info('a.mp4'),
                                            make_info('b.mp4'),
                                            make_info('c.mp4')]
    dlg = video_qt.SnapshotDialog(win, files, os.path.join(_tmp, 'poster'))
    dlg.show()
    _app.processEvents()
    return win, dlg


# ---------------------------------------------------------------------------
section('1. 状态行: 进度 + 哪个视频 + 哪个阶段')
# ---------------------------------------------------------------------------
_win, dlg = make_dlg()
panel = dlg._poster_panel
check('面板存在', panel is not None)

panel.handle_message(('best_stage', (0, 'a.mp4', '分析', 0)))
check('阶段消息 → 状态行说得出是哪个视频、哪个阶段',
      dlg.status_label.text() == '正在精选 0/3 (a.mp4 · 分析)',
      f"got={dlg.status_label.text()!r}")

panel.handle_message(('best_stage', (0, 'a.mp4', '选片', 0)))
check('阶段变了 → 状态行跟着变',
      dlg.status_label.text() == '正在精选 0/3 (a.mp4 · 选片)',
      f"got={dlg.status_label.text()!r}")

panel.handle_message(('best_stage', (1, 'b.mp4', '出图', 2)))
check('换了一个视频 → 状态行跟着换 (视频之间是并行的)',
      dlg.status_label.text() == '正在精选 2/3 (b.mp4 · 出图)',
      f"got={dlg.status_label.text()!r}")

panel.handle_message(('best_progress', (3, 3, 'b.mp4')))
check('进度消息 → 计数对上了',
      dlg.status_label.text().startswith('正在精选 3/3'),
      f"got={dlg.status_label.text()!r}")
check('进度条也跟着走', dlg.progress.value() == 3,
      f"got={dlg.progress.value()}")

# ---------------------------------------------------------------------------
section('2. 每一行显示**自己**的阶段')
# ---------------------------------------------------------------------------
panel.handle_message(('best_stage', (0, 'a.mp4', '分析', 0)))
panel.handle_message(('best_stage', (1, 'b.mp4', '出图', 0)))
labels0 = panel._preview_labels[0]
labels1 = panel._preview_labels[1]
check('第 1 行的待处理格子显示「分析中…」',
      labels0[0].text() == '分析中…', f"got={labels0[0].text()!r}")
check('第 2 行的待处理格子显示「出图中…」',
      labels1[0].text() == '出图中…', f"got={labels1[0].text()!r}")
check('没在处理的那行还是「…」', panel._preview_labels[2][0].text() == '…',
      f"got={panel._preview_labels[2][0].text()!r}")

# ---------------------------------------------------------------------------
section('3. 点了「停止」之后, 状态行别再跳')
# ---------------------------------------------------------------------------
dlg._poster_stopping = True
dlg.status_label.setText('正在停止…')
panel.handle_message(('best_stage', (0, 'a.mp4', '分析', 1)))
check('停止中 → 状态行保持「正在停止…」',
      dlg.status_label.text() == '正在停止…',
      f"got={dlg.status_label.text()!r}")
panel.handle_message(('best_done', (1, 3, True)))
check('收尾 → 汇总文案',
      dlg.status_label.text() == '已停止（处理了 1/3，产出 0 张）',
      f"got={dlg.status_label.text()!r}")
check('收尾后「停止中」标志清掉', not dlg._poster_stopping)

# ---------------------------------------------------------------------------
section('4. 完成后的汇总没变')
# ---------------------------------------------------------------------------
dlg._poster_stopping = False
panel.handle_message(('best_done', (3, 3, False)))
check('完成 → 「精选完成：处理 3 个视频，产出 0 张」',
      dlg.status_label.text() == '精选完成：处理 3 个视频，产出 0 张',
      f"got={dlg.status_label.text()!r}")

# ---------------------------------------------------------------------------
section('5. 真跑一遍 worker: 四个阶段按顺序报上来')
# ---------------------------------------------------------------------------
FFMPEG = video_qt.video_poster.ffmpeg_path() if hasattr(
    video_qt, 'video_poster') else None
if FFMPEG is None:
    import video_poster as vp
    FFMPEG = vp.ffmpeg_path()

HAVE_FFMPEG = bool(FFMPEG) and (
    os.path.exists(FFMPEG) or subprocess.call(['which', FFMPEG],
                                             stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL) == 0)
HAVE_CV2 = True
try:
    import cv2  # noqa: E402,F401
    import numpy as np  # noqa: E402
except ImportError:
    HAVE_CV2 = False

if not (HAVE_FFMPEG and HAVE_CV2):
    print('\n  ⚠ 没有 ffmpeg / OpenCV —— 跳过需要素材的断言')
    dlg.close()
    _win.close()
    print(f'\n{"=" * 60}')
    print(f'⚠ 部分跳过 ({PASSED} 条通过)')
    sys.exit(1 if FAILED else 0)


def draw_face(img, cx, cy, s=1.0):
    """合成卡通脸 (几何与已验证能检出的那套一致)。"""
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
    for _ in range(fps * seconds):
        img = np.full((h, w, 3), 180, np.uint8)
        draw_face(img, *face_at)
        raw += img.tobytes()
    subprocess.run([FFMPEG, '-y', '-v', 'quiet', '-f', 'rawvideo', '-pix_fmt',
                    'bgr24', '-s', f'{w}x{h}', '-r', str(fps), '-i', '-', '-c:v',
                    'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                    path], input=bytes(raw))
    return path


VID = make_video(os.path.join(_tmp, 'face.mp4'), 1280, 720, 24, 6, (640, 180))
out_dir = os.path.join(_tmp, 'poster_out')
os.makedirs(out_dir, exist_ok=True)

q: queue.Queue = queue.Queue()
cancel = __import__('threading').Event()
info = make_info('face.mp4', VID)
video_qt._best_frames_worker([info], out_dir, cancel, q,
                              limit_per_video=2, sample_fps=1.0, parallel=1)

msgs = []
while not q.empty():
    msgs.append(q.get_nowait())
kinds = [m[0] for m in msgs]
stages = [m[1][2] for m in msgs if m[0] == 'best_stage']
check('worker 报了阶段消息', 'best_stage' in kinds, f"got={kinds}")
# ⚠️ 2026-12-05 (Phase 2): 多了一个「精筛」阶段 —— 粗筛之后要在候选
#    邻域加密重采样, 这一段最慢, 状态行要能看出「现在在精筛」。
check('四个阶段按顺序: 分析 → 精筛 → 选片 → 出图',
      stages == ['分析', '精筛', '选片', '出图'], f"got={stages}")
stage_rows = [m[1][0] for m in msgs if m[0] == 'best_stage']
check('阶段消息带着**行号**', stage_rows == [0, 0, 0, 0], f"got={stage_rows}")
stage_names = [m[1][1] for m in msgs if m[0] == 'best_stage']
check('阶段消息带着**视频名**', stage_names == ['face.mp4'] * 4,
      f"got={stage_names}")
check('收尾消息还在', 'best_done' in kinds, f"got={kinds}")

# 阶段消息的顺序: 阶段 → 结果 → 进度
if 'best_result' in kinds and 'best_progress' in kinds:
    check('阶段消息排在「结果」之前',
          kinds.index('best_stage') < kinds.index('best_result'),
          f"got={kinds}")

_dlg = dlg
_dlg.close()
_win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
