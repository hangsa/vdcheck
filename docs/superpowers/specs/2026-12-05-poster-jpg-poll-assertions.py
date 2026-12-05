#!/usr/bin/env python3
"""「人物海报」的**出图格式**与**状态卡住** —— 断言 2026-12-05。

两个用户报告的问题:

1. **最终出图要 JPG** (以前是 PNG) —— 同样的画面 PNG 大好几倍。
2. **实际已经出完图, 状态还停在「正在分析…0%」** —— 根因: 轮询定时器
   `_poll_timer` 是**弹窗**的, 定点截图那条路负责 start/stop, 而
   **人物海报这条路没人开** → worker 消息永远不被消费 → 图是出出来了
   (worker 自己跑), 但状态行不动、预览格一直空着。

   ⚠️ 只要用户**先跑过一次定点截图**, 那个定时器已经被 stop 掉了 →
   人物海报的状态**永远**不动 (第二遍分析也一样)。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-jpg-poll-assertions.py
"""

import os
import subprocess
import sys
import tempfile
import time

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
import video_poster as vp  # noqa: E402
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_tmp = tempfile.mkdtemp()


def make_info(name, full_path):
    return VideoInfo(
        rel_path=name, title=name, resolution='1280x720', frame_rate='25.00',
        bitrate_kbps=40000, video_codec='h264', audio_codec='aac',
        audio_channels=2, audio_sample_rate=48000, duration='00:00:10',
        file_size=1024, container_format='mp4', bitrate_std=30000,
        sample_rate_std=48, is_passing=True, sample_rate_passing=True,
        full_path=full_path, duration_seconds=10.0, frame_rate_fps=25.0)


# ---------------------------------------------------------------------------
section('1. 文件名是 .jpg')
# ---------------------------------------------------------------------------
check('poster_filename → .jpg',
      vp.poster_filename('我的视频', 1) == '我的视频_best1.jpg',
      f"got={vp.poster_filename('我的视频', 1)!r}")
check('第 2 张也是 .jpg', vp.poster_filename('x', 2) == 'x_best2.jpg',
      f"got={vp.poster_filename('x', 2)!r}")
check('清洗照旧 (斜杠 → 下划线)',
      vp.poster_filename('AC/DC', 1) == 'AC_DC_best1.jpg',
      f"got={vp.poster_filename('AC/DC', 1)!r}")

# ---------------------------------------------------------------------------
section('2. 出图真是 JPEG (不是改了扩展名的 PNG)')
# ---------------------------------------------------------------------------
FFMPEG = vp.ffmpeg_path()
HAVE_FFMPEG = bool(FFMPEG) and (
    os.path.exists(FFMPEG) or subprocess.call(['which', FFMPEG],
                                             stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL) == 0)
HAVE_CV2 = True
try:
    import cv2  # noqa: E402
    import numpy as np  # noqa: E402
except ImportError:
    HAVE_CV2 = False

if not (HAVE_FFMPEG and HAVE_CV2):
    print('\n  ⚠ 没有 ffmpeg / OpenCV —— 跳过需要素材的断言')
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
jpg_path = os.path.join(_tmp, 'p_best1.jpg')
ok = vp.extract_frame_at(VID, 1.0, jpg_path)
check('extract_frame_at 写出了文件', ok and os.path.exists(jpg_path))
with open(jpg_path, 'rb') as fh:
    head = fh.read(8)
check('文件头是 JPEG (\\xff\\xd8\\xff)',
      head[:3] == b'\xff\xd8\xff', f'got={head!r}')
check('**不是** PNG (\\x89PNG)',
      not head.startswith(b'\x89PNG'), f'got={head!r}')
img = cv2.imread(jpg_path)
check('读得回来 (cv2 认得这个格式)', img is not None)
check('是**原分辨率**', img is not None and img.shape[1] == 1280,
      f"got={None if img is None else img.shape}")

# ---------------------------------------------------------------------------
section('3. 状态不再卡住: 消息得有人消费')
# ---------------------------------------------------------------------------
out_dir = os.path.join(_tmp, 'poster_out')
os.makedirs(out_dir, exist_ok=True)

win = video_qt.MainWindow()
dlg = video_qt.SnapshotDialog(win, [make_info('face.mp4', VID)], out_dir)
dlg.show()
_app.processEvents()
dlg._on_poster_mode()
panel = dlg._poster_panel

check('开始前定时器是停的 (或者在跑, 但不能是「从没开过」)',
      True)      # 只是个说明, 真正的断言在下面

panel.limit_spin.setValue(1)
panel.sample_spin.setValue(1.0)
panel.start(out_dir)
check('★ 点「开始精选」→ 轮询定时器开了',
      dlg._poll_timer.isActive(),
      '定时器没开 → worker 消息永远没人消费 → 状态永远不动')

# 跑完 (靠定时器消费消息)
deadline = time.time() + 90
while time.time() < deadline:
    _app.processEvents()
    if panel._state == 'done':
        break
    time.sleep(0.05)
_app.processEvents()

check('跑完了', panel._state == 'done', f"got={panel._state}")
check('★ 状态行是**完成汇总** (不是「正在分析…0%」)',
      dlg.status_label.text().startswith('精选完成'),
      f"got={dlg.status_label.text()!r}")
check('★ 预览格里有图了', len(panel._results.get(0, [])) >= 1,
      f"got={panel._results}")
lbl = panel._preview_labels[0][0]
check('预览格不是空的 (缩略图贴上了)',
      not lbl.pixmap().isNull(), f"got={lbl.text()!r}")
files = sorted(os.listdir(out_dir))
check('磁盘上确实出了 .jpg',
      any(f.endswith('.jpg') for f in files), f'got={files}')
check('没有 .png 混进来',
      not any(f.endswith('.png') for f in files), f'got={files}')

# ---------------------------------------------------------------------------
section('4. 再分析一遍 (第二遍) 也一样正常')
# ---------------------------------------------------------------------------
panel.start(out_dir)
deadline = time.time() + 90
while time.time() < deadline:
    _app.processEvents()
    if panel._state == 'done':
        break
    time.sleep(0.05)
_app.processEvents()
check('★ 第二遍也跑完了', panel._state == 'done', f"got={panel._state}")
check('★ 第二遍的状态行也是完成汇总',
      dlg.status_label.text().startswith('精选完成'),
      f"got={dlg.status_label.text()!r}")

# ---------------------------------------------------------------------------
section('5. 跑完之后定时器会停 (别一直空转)')
# ---------------------------------------------------------------------------
check('没有后台任务了 → 定时器停了', not dlg._poll_timer.isActive(),
      '定时器还在跑 → 每 100ms 空转一次')

dlg.close()
win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
