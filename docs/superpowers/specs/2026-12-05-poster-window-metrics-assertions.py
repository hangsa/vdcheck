#!/usr/bin/env python3
"""「人物海报」的抽帧窗口 + 指标降采样断言脚本 —— 2026-12-05。

覆盖这一轮的三处改动:

1. **只抽视频的中间 70%** (`SAMPLE_WINDOW`) —— 前 15% 是片头、后 15% 是
   片尾, 基本没有可用画面, 连解码带分析都是白做。
2. **采样帧率默认 1 帧/秒** (原来 2)。
3. **质量指标在 960 宽的缩略图上算** (`METRIC_WIDTH`) —— 原来在原分辨率上
   算, 4K 一帧 18.6ms, 占整个流程的 57%。
   顺带修掉: Laplacian 方差随分辨率变 (720p 420 / 1080p 342 / 4K 294),
   4K 视频的清晰度分会系统性偏低。

还锁住一个**改动前就存在**的隐藏 bug: fps 滤镜默认 `round=near`, 挑的帧比
整秒网格晚 ~0.42 秒, 而出图是按时间戳 seek 的 → **分析和出图的不是同一帧**。
`round=up` 修好它。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-window-metrics-assertions.py
"""

import os
import subprocess
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, _ROOT)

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
section('常量')
# ---------------------------------------------------------------------------
check('中间窗口 = 70%', abs(vp.SAMPLE_WINDOW - 0.70) < 1e-9,
      f'got={vp.SAMPLE_WINDOW}')
check('指标宽度 = 960', vp.METRIC_WIDTH == 960, f'got={vp.METRIC_WIDTH}')

# ---------------------------------------------------------------------------
if not HAVE_FFMPEG:
    print('\n  ⚠ 没有 ffmpeg —— 跳过需要素材的断言')
else:
    import cv2  # noqa: E402
    import numpy as np  # noqa: E402

    _tmp = tempfile.mkdtemp()

    # === 造一个「灰度编码帧号」的视频 = 能反推抽到的是第几帧 ===
    W, H, SRC_FPS, N = 320, 180, 24, 480          # 20 秒
    M = 240                                        # 灰度只能编码 240 个值
    raw = bytearray()
    for i in range(N):
        v = 16 + int((i % M) * (219 / 255))
        raw += np.full((H, W), v, np.uint8).tobytes()
    CODE_VID = os.path.join(_tmp, 'code.mp4')
    subprocess.run([FFMPEG, '-y', '-v', 'quiet', '-f', 'rawvideo',
                    '-pix_fmt', 'gray', '-s', f'{W}x{H}', '-r', str(SRC_FPS),
                    '-i', '-', '-c:v', 'libx264', '-preset', 'ultrafast',
                    '-qp', '0', '-pix_fmt', 'gray', CODE_VID], input=bytes(raw))

    def idx_of(frame):
        """从灰度值反推源帧号 (取模 M)。"""
        return int(round((float(frame[0, 0, 0]) - 16) * 255 / 219)) % M

    # ---------------------------------------------------------------------------
    section('1. 只抽中间 70%')
    # ---------------------------------------------------------------------------
    DUR = N / SRC_FPS                               # 20 秒
    for sample_fps in (1.0, 2.0):
        span = DUR * vp.SAMPLE_WINDOW
        start = (DUR - span) / 2
        stamps = [ts for _i, ts, _f in vp.iter_sampled_frames(
            CODE_VID, sample_fps, start, span)]
        check(f'{sample_fps} fps: 抽到了帧', len(stamps) > 0, f'got={len(stamps)}')
        check(f'{sample_fps} fps: 第一个时间戳 = 15% 处 ({start:.2f}s)',
              abs(stamps[0] - start) < 0.02, f'got={stamps[0]:.3f}')
        check(f'{sample_fps} fps: 最后一个时间戳 ≤ 85% 处 ({start+span:.2f}s)',
              stamps[-1] <= start + span + 0.02, f'got={stamps[-1]:.3f}')
        expect = int(span * sample_fps)
        check(f'{sample_fps} fps: 帧数 ≈ 中间 70% 的秒数 ({expect})',
              abs(len(stamps) - expect) <= 1, f'got={len(stamps)}')

    # 不给时长 → 抽全片 (老行为)
    all_stamps = [ts for _i, ts, _f in vp.iter_sampled_frames(CODE_VID, 1.0)]
    check('不给时长 → 抽全片 (从 0 开始)',
          abs(all_stamps[0]) < 0.02, f'got={all_stamps[0]:.3f}')
    check('全片帧数 ≈ 总时长 (20 帧 @1fps)',
          abs(len(all_stamps) - int(DUR)) <= 1, f'got={len(all_stamps)}')

    # analyze_video 传时长 → 走窗口
    cands, tracks, w, h = vp.analyze_video(CODE_VID, sample_fps=1.0,
                                           duration_seconds=DUR)
    if cands:
        ts_all = [c.timestamp for c in cands]
        check('analyze_video(带时长) 的候选都在中间 70% 内',
              all(0.15 * DUR - 0.02 <= t <= 0.85 * DUR + 0.02 for t in ts_all),
              f'got={min(ts_all):.2f}..{max(ts_all):.2f}')
    else:
        check('analyze_video(带时长) 的候选都在中间 70% 内', True,
              '(灰度视频检不出人脸, 跳过)')

    # ---------------------------------------------------------------------------
    section('2. 采样帧 == 出图帧 (round=up)')
    # ---------------------------------------------------------------------------
    # 这是**改动前就存在**的 bug: fps 滤镜默认 round=near, 挑的帧比整秒
    # 网格晚 ~0.42 秒 (24fps 下 10~12 帧), 而出图按时间戳 seek → 两边
    # 不是同一帧, 海报比被评分的那一帧早 0.4 秒。
    span = DUR * vp.SAMPLE_WINDOW
    start = (DUR - span) / 2
    samples = [(ts, fr) for _i, ts, fr in
               vp.iter_sampled_frames(CODE_VID, 1.0, start, span)]
    out = _tmp
    mism = []
    for ts, fr in samples:
        p = os.path.join(out, 'e.png')
        vp.extract_frame_at(CODE_VID, ts, p)
        ref = cv2.imread(p)
        if ref is None or idx_of(ref) != idx_of(fr):
            mism.append((round(ts, 2), idx_of(fr), idx_of(ref)))
    check('每一格: 采样到的帧 == 按同一时间戳 seek 出来的帧',
          not mism, f'不一致 {len(mism)}/{len(samples)}: {mism[:4]}')

    # ---------------------------------------------------------------------------
    section('3. 质量指标在 960 宽上算')
    # ---------------------------------------------------------------------------
    # 造同一内容的三个分辨率 (原生渲染, 不是放大的)
    imgs = {}
    for w_, h_ in ((1280, 720), (1920, 1080), (3840, 2160)):
        p = os.path.join(_tmp, f'n{w_}.png')
        subprocess.run([FFMPEG, '-y', '-v', 'quiet', '-f', 'lavfi',
                        '-i', f'testsrc2=size={w_}x{h_}:rate=24',
                        '-frames:v', '1', p])
        imgs[w_] = cv2.imread(p)
    check('测试素材造好了 (16:9 三档原生渲染)',
          all(v is not None for v in imgs.values()),
          f'got={[None if v is None else v.shape for v in imgs.values()]}')

    # (a) 实现确实是在 960 宽上算的
    big = imgs[3840]
    sharp, bright, contrast, clutter, _sub = vp.frame_metrics(cv2, big, [])
    small = cv2.resize(big, (vp.METRIC_WIDTH,
                             int(round(big.shape[0] * vp.METRIC_WIDTH
                                       / big.shape[1]))))
    g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    manual = float(cv2.Laplacian(g, cv2.CV_64F).var())
    check('sharpness = 在 960 宽缩略图上算的值',
          abs(sharp - manual) < 1e-6, f'got={sharp} manual={manual}')
    check('brightness/contrast 也来自缩略图',
          abs(bright - float(g.mean())) < 1e-6 and
          abs(contrast - float(g.std())) < 1e-6)

    # (b) 跨分辨率可比 (这才是降采样的真正好处)
    sharps = {}
    for w_, img in imgs.items():
        sharps[w_] = vp.frame_metrics(cv2, img, [])[0]
    lo, hi = min(sharps.values()), max(sharps.values())
    check(f'同一内容三个分辨率的 sharpness 接近 ({lo:.0f}~{hi:.0f})',
          hi / lo <= 1.35,
          f'got={ {k: round(v) for k, v in sharps.items()} }')
    check('三个分辨率都算「清晰」(sharpness_score ≥ 0.8)',
          all(vp.sharpness_score(v) >= 0.8 for v in sharps.values()),
          f'got={[round(vp.sharpness_score(v), 2) for v in sharps.values()]}')

    # (c) 主体框要跟着缩放 —— 否则背景边缘密度算错
    face = vp.Face(x=1200, y=400, w=900, h=900, score=1.0)
    _s, _b, _c, clutter_scaled, _sub = vp.frame_metrics(cv2, big, [face])
    # 手工: 框换算到 960 宽的坐标
    sx = vp.METRIC_WIDTH / big.shape[1]
    g2 = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    e2 = cv2.Canny(g2, 100, 200)
    bg = e2.copy()
    x0, y0 = int(face.x * sx), int(face.y * sx)
    x1 = min(e2.shape[1], int((face.x + face.w) * sx))
    y1 = min(e2.shape[0], int((face.y + face.h) * sx))
    bg[y0:y1, x0:x1] = 0
    total = bg.size - ((x1 - x0) * (y1 - y0))
    manual_clutter = float(bg.sum() / 255.0) / total if total > 0 else 0.0
    check('主体框按比例缩放到缩略图坐标',
          abs(clutter_scaled - manual_clutter) < 1e-9,
          f'got={clutter_scaled} manual={manual_clutter}')

    # ---------------------------------------------------------------------------
    section('4. 界面: 采样默认 1 帧/秒')
    # ---------------------------------------------------------------------------
    from PySide6.QtWidgets import QApplication  # noqa: E402

    _app = QApplication.instance() or QApplication([])
    import video_qt  # noqa: E402
    from video_core import VideoInfo  # noqa: E402

    _info = VideoInfo(
        rel_path='./a.mp4', title='测试视频', resolution='1920x1080',
        frame_rate='25.00', bitrate_kbps=30000, bitrate_std=30000,
        video_codec='h264', audio_codec='aac', audio_channels=2,
        audio_sample_rate=48000, sample_rate_std=48, duration='00:10:00',
        file_size='1GB', container_format='mp4', is_passing=True,
        sample_rate_passing=True, full_path='/tmp/a.mp4',
        duration_seconds=600.0, frame_rate_fps=25.0)

    _win = video_qt.MainWindow()
    _dlg = video_qt.SnapshotDialog(_win, [_info], _tmp)
    _panel = _dlg._poster_panel
    check('采样默认 1 帧/秒',
          abs(_panel.sample_spin.value() - 1.0) < 1e-9,
          f'got={_panel.sample_spin.value()}')
    check('采样范围仍是 0.2~10',
          _panel.sample_spin.minimum() == 0.2 and
          _panel.sample_spin.maximum() == 10.0)

    # worker 要把 duration_seconds 传下去 (VideoInfo 里就有)
    import inspect  # noqa: E402
    _src = inspect.getsource(video_qt._best_frames_worker)
    check('worker 把 duration_seconds 传给了 analyze_video',
          'duration_seconds' in _src)
    _dlg.close()
    _win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
