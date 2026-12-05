#!/usr/bin/env python3
"""「人物海报」候选池 / 取消响应 / 文件名清洗的断言 —— 2026-12-05。

覆盖这一轮的三处改动 (第 2、5 点延后):

1. **候选池**: 轨迹建在**全部**有脸的帧上, 时长加成算完再切 top N。
   以前是「先用不带时长的分切 top 50, 再只用这 50 帧建轨迹」→ 一个
   **一直在场但构图/质量分不高**的主体永远选不出来。
   ★ 判据: 旧代码的轨迹是用**候选**建的, 所以每条轨迹最多 5 帧;
     新代码的轨迹反映真实出场时长 (主角那条 ~100 帧)。
2. **「停止」在分析途中生效**: `analyze_video` 收一个 `cancel_event`,
   被打断就抛 `AnalysisCancelled` (不是错误, 不算失败)。
3. **文件名清洗**: 标题来自 ffprobe 元数据, 是自由文本 —— `AC/DC` 会让
   输出路径多出一层目录, `12:34` 在 Windows 上根本非法。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-candidates-cancel-name-assertions.py
"""

import os
import subprocess
import sys
import tempfile
import threading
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


import video_poster as vp  # noqa: E402

FFMPEG = vp.ffmpeg_path()
HAVE_FFMPEG = bool(FFMPEG) and (
    os.path.exists(FFMPEG) or subprocess.call(['which', FFMPEG],
                                             stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL) == 0)

# ---------------------------------------------------------------------------
section('3. 文件名清洗 (不需要素材)')
# ---------------------------------------------------------------------------
check('斜杠 → 下划线', vp.poster_filename('AC/DC', 1) == 'AC_DC_best1.png',
      f"got={vp.poster_filename('AC/DC', 1)!r}")
check('冒号 → 下划线', vp.poster_filename('12:34', 1) == '12_34_best1.png',
      f"got={vp.poster_filename('12:34', 1)!r}")
_illegal = 'a<b>c|d"e*f?g\\h'
_illegal_out = vp.poster_filename(_illegal, 1)
check('Windows 那套非法字符全换掉',
      _illegal_out == 'a_b_c_d_e_f_g_h_best1.png', f'got={_illegal_out!r}')
check('空标题 → 兜底 video',
      vp.poster_filename('', 1) == 'video_best1.png',
      f"got={vp.poster_filename('', 1)!r}")
check('全是非法字符 → 换成下划线 (不是空名, 不需要兜底)',
      vp.poster_filename('///', 1) == '____best1.png',
      f"got={vp.poster_filename('///', 1)!r}")
check('普通名字不受影响',
      vp.poster_filename('我的视频', 2) == '我的视频_best2.png',
      f"got={vp.poster_filename('我的视频', 2)!r}")

from video_core import safe_base_name  # noqa: E402

check('safe_base_name 去掉首尾的点 (Windows 不让文件名以点结尾)',
      safe_base_name('...abc...') == 'abc',
      f"got={safe_base_name('...abc...')!r}")
check('safe_base_name 折叠连续空白',
      safe_base_name('a   b') == 'a b', f"got={safe_base_name('a   b')!r}")

if not HAVE_FFMPEG:
    print('\n  ⚠ 没有 ffmpeg —— 跳过需要素材的断言')
    sys.exit(1 if FAILED else 0)

import cv2  # noqa: E402
import numpy as np  # noqa: E402

_tmp = tempfile.mkdtemp()


def draw_face(img, cx, cy, s=1.0):
    """画一张「卡通脸」—— 几何和 2026-12-02 那个已验证能检出的完全一样,
    只是整体按 `s` 缩放 (s=1 → 脸 95x125, 占画面 1.29%)。

    ⚠️ **身体那个椭圆不能少** —— 少了 YuNet 就认不出来了。
    """
    def e(cx_, cy_, a, b, color):
        cv2.ellipse(img, (int(cx_), int(cy_)),
                    (max(2, int(a * s)), max(2, int(b * s))),
                    0, 0, 360, color, -1)

    e(cx, cy, 95, 125, (190, 170, 150))                     # 脸
    e(cx - 35, cy - 30, 15, 9, (40, 40, 40))               # 左眼
    e(cx + 35, cy - 30, 15, 9, (40, 40, 40))               # 右眼
    e(cx, cy + 25, 11, 21, (170, 120, 110))                 # 嘴
    e(cx, cy + 78, 30, 11, (120, 60, 60))                   # 下巴/脖子
    e(cx, cy + 300, 110, 180, (60, 80, 160))                # 身体


# ---------------------------------------------------------------------------
section('1. 候选池: 轨迹建在全部有脸的帧上')
# ---------------------------------------------------------------------------
# 造一个「主角一直都在但人很小」+「路人只出现几秒但人很大很居中」的视频
# ⚠️ 30 秒 (不是 5 秒): 候选池上限是 5, 可用帧必须**多于** 5 帧,
#    切割才咬得动。路人在 t=5~7 秒 —— 落在「中间 70%」的窗口内。
W, H, FPS = 1280, 720, 24
N = 720                                   # 30 秒
DECOY_FROM, DECOY_TO = 120, 168           # t = 5.0 ~ 7.0 秒
raw = bytearray()
for i in range(N):
    img = np.full((H, W, 3), 180, np.uint8)
    cv2.rectangle(img, (0, 0), (W, 200), (120, 140, 110), -1)
    if DECOY_FROM <= i < DECOY_TO:
        # 路人: 同样大小, 但**居中** → 构图分高 → 基础分高, 只出现 2 秒
        draw_face(img, 640, 380, 1.0)
    else:
        # 主角: 同样大小, 但在**左边** → 构图分低 → 基础分低,
        # 可它**一直在场** —— 时长加成要把它顶上来
        # (⚠️ cx 不能太靠边: 这套合成脸在 cx=120 时 YuNet 检不出来)
        draw_face(img, 200, 380, 1.0)
    raw += img.tobytes()
VIDEO = os.path.join(_tmp, 'cast.mp4')
subprocess.run([FFMPEG, '-y', '-v', 'quiet', '-f', 'rawvideo', '-pix_fmt',
                'bgr24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-', '-c:v',
                'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                VIDEO], input=bytes(raw))
check('测试视频造好了', os.path.exists(VIDEO))

DUR = N / FPS
cands, tracks, vw, vh = vp.analyze_video(VIDEO, sample_fps=1.0,
                                          max_candidates=5,
                                          duration_seconds=DUR)
check('检出了人脸', len(cands) > 0, f'got={len(cands)}')
if cands:
    check('主角和路人是**两条**轨迹 (没被合到一起)',
          len(tracks) >= 2, f'got={len(tracks)} 条轨迹')
    longest = max(tracks, key=lambda t: t.total_seconds) if tracks else None
    check('★ 轨迹反映**真实出场时长** (旧代码每条最多 5 帧 → ≤4 秒)',
          longest is not None and longest.total_seconds > 8.0,
          f'got={None if longest is None else longest.total_seconds}')
    check('★ 有一条「路人」的短轨迹 (≤3 秒)',
          any(t.total_seconds <= 3.0 for t in tracks),
          f'got={[round(t.total_seconds, 2) for t in tracks]}')

    weights = vp.duration_weights(cands, tracks)
    decoy_ts = [5.0, 6.0, 7.0]
    long_ts = [c.timestamp for c in cands
               if all(abs(c.timestamp - d) > 0.5 for d in decoy_ts)]
    check('★ 候选里有「主角」的帧 (不是路人那两秒)',
          len(long_ts) > 0, f'got={[round(c.timestamp, 2) for c in cands]}')
    if long_ts:
        best = max(cands, key=lambda c: c.score)
        check('★ 最高分的是「主角」的帧 (时长加成把它顶了上来)',
              best.timestamp > 1.0,
              f'got t={best.timestamp:.2f} score={best.score:.3f}')
        main_idx = min(cands, key=lambda c: abs(c.timestamp - long_ts[0])).index
        w_main = weights.get(main_idx)
        check('主角的帧拿到更高的时长加成 (接近 1.5)',
              w_main is not None and w_main > 1.2, f'got={w_main}')

# ---------------------------------------------------------------------------
section('2. 「停止」在分析途中生效')
# ---------------------------------------------------------------------------
_ev = threading.Event()
_ev.set()                                   # 一上来就置位 → 立刻该停
t0 = time.monotonic()
raised = None
try:
    vp.analyze_video(VIDEO, sample_fps=1.0, duration_seconds=DUR,
                     cancel_event=_ev)
except vp.AnalysisCancelled:
    raised = 'cancelled'
except Exception as exc:                    # noqa: BLE001
    raised = repr(exc)
elapsed = time.monotonic() - t0
check('取消 → 抛 AnalysisCancelled (不是别的异常)',
      raised == 'cancelled', f'got={raised!r}')
check('取消很快生效 (< 1 秒)', elapsed < 1.0, f'got={elapsed:.3f}s')

# 不传 cancel_event → 不受影响
c2, t2, _, _ = vp.analyze_video(VIDEO, sample_fps=1.0, duration_seconds=DUR)
check('不传 cancel_event → 正常分析', len(c2) > 0, f'got={len(c2)}')

# ---------------------------------------------------------------------------
section('2b. worker 层: 取消不算失败')
# ---------------------------------------------------------------------------
import queue as _queue  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_info = VideoInfo(
    rel_path='./cast.mp4', title='cast', resolution=f'{W}x{H}',
    frame_rate='25.00', bitrate_kbps=30000, bitrate_std=30000,
    video_codec='h264', audio_codec='aac', audio_channels=2,
    audio_sample_rate=48000, sample_rate_std=48, duration='00:00:05',
    file_size='1MB', container_format='mp4', is_passing=True,
    sample_rate_passing=True, full_path=VIDEO, duration_seconds=DUR,
    frame_rate_fps=25.0)

_out = os.path.join(_tmp, 'poster')
os.makedirs(_out, exist_ok=True)
_ev2 = threading.Event()
_ev2.set()
_q = _queue.Queue()
video_qt._best_frames_worker([_info], _out, _ev2, _q, limit_per_video=3,
                              sample_fps=1.0)
_msgs = []
while not _q.empty():
    _msgs.append(_q.get())
_kinds = [m[0] for m in _msgs]
check('取消的跑不产生 best_failed (取消 ≠ 失败)',
      'best_failed' not in _kinds, f'got={_kinds}')
check('取消的跑照样发 best_done (界面知道结束了)',
      'best_done' in _kinds, f'got={_kinds}')

# ---------------------------------------------------------------------------
section('3b. 端到端: 标题带斜杠也能出图')
# ---------------------------------------------------------------------------
_info2 = VideoInfo(
    rel_path='./x.mp4', title='AC/DC 现场', resolution=f'{W}x{H}',
    frame_rate='25.00', bitrate_kbps=30000, bitrate_std=30000,
    video_codec='h264', audio_codec='aac', audio_channels=2,
    audio_sample_rate=48000, sample_rate_std=48, duration='00:00:05',
    file_size='1MB', container_format='mp4', is_passing=True,
    sample_rate_passing=True, full_path=VIDEO, duration_seconds=DUR,
    frame_rate_fps=25.0)

_out2 = os.path.join(_tmp, 'poster2')
os.makedirs(_out2, exist_ok=True)
_q2 = _queue.Queue()
video_qt._best_frames_worker([_info2], _out2, threading.Event(), _q2,
                              limit_per_video=3, sample_fps=1.0)
_files = sorted(os.listdir(_out2)) if os.path.isdir(_out2) else []
check('标题带斜杠 → 文件名里的斜杠被换掉',
      _files and all('/' not in f for f in _files), f'got={_files}')
check('没有因为斜杠多出一层目录',
      os.path.isdir(_out2) and
      not any(os.path.isdir(os.path.join(_out2, d)) for d in _files),
      f'got={_files}')

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
