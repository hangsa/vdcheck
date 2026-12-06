#!/usr/bin/env python3
"""「人物海报」边界修正的断言脚本 —— 2026-12-04。

覆盖 4 项修正 (每项都是「先有边界、后有修正」, 断言写成**回归**):

  1. **流式**读采样管道
     原来 `proc.stdout.read()` 把整段采样流一次性读进内存 → 内存里常驻
     的是**整个视频的采样流** (实测: 1080p 约 0.4 GB/小时, 4K 约
     1.8 GB/小时), 并行几个 worker 就爆。现在边下边解, 常驻只有一帧。
  2. 预览格数**跟着「出图数」走**
     原来固定 3 格, 但那个参数允许到 5 → 第 4/5 张写到磁盘却看不见。
     ⚠️ 2026-12-06: 参数**改了不当即生效** → 格数跟的是「**上次跑出来的**
     出图数」(没跑过就跟旋钮走)。这一节测的是「没跑过」的情况。
  3. 海报默认目录**与 snapshot 并列**
     原来剥了两层 `dirname` → 落到扫描目录的**父**目录, 高了一层。
  4. 「下载海报」的并行度改名 `DOWNLOAD_PARALLEL`
     原来两个功能都叫 `POSTER_PARALLEL` → 后定义的赢, 「人物海报」的
     并行度被悄悄改成 3 (本来是按核数算的 6)。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-04-poster-boundaries-assertions.py
"""

import ast
import inspect
import os
import subprocess
import sys
import tempfile
import tracemalloc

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
section('1. 流式采样管道')
# ---------------------------------------------------------------------------
ffmpeg = vp.ffmpeg_path()
have_ffmpeg = bool(ffmpeg) and (
    os.path.exists(ffmpeg) or subprocess.call(['which', ffmpeg],
                                             stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL) == 0)
if not have_ffmpeg:
    print('  ⚠ 没有 ffmpeg —— 跳过采样管道断言')
else:
    import numpy as np

    tmp = tempfile.mkdtemp()
    video = os.path.join(tmp, 'sample.mp4')
    subprocess.run([ffmpeg, '-y', '-v', 'quiet', '-f', 'lavfi',
                    '-i', 'testsrc2=size=1280x720:rate=25', '-t', '60',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', video],
                   check=False)

    def sample_cmd(path, fps=2.0):
        # ⚠️ `round=up` 要跟生产代码一致 (2026-12-05) —— 这个参考实现
        #    隔离的是「怎么读管道」, 不是「挑哪一帧」。
        return [ffmpeg, '-v', 'quiet', '-i', path, '-vf', f'fps={fps}:round=up',
                '-f', 'image2pipe', '-vcodec', 'mjpeg', '-']

    # --- 整段流的体积 (用来当内存基准) ---
    raw = subprocess.run(sample_cmd(video), stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL).stdout
    stream_bytes = len(raw)
    check('采样流造出来了', stream_bytes > 0, f'got={stream_bytes}')

    # --- 参考实现: **老代码的原样写法** (Popen + stdout.read() 整段读) ---
    # 写成**生成器**: 测峰值时两边都把帧丢掉, 否则峰值里混进「攒着的
    # 所有帧」(720p 一帧 2.7MB, 攒 120 帧就是 326MB) —— 那不是管道的问题。
    import cv2  # noqa: E402

    def reference_frames(path, fps=2.0):
        proc = subprocess.Popen(sample_cmd(path, fps), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        try:
            buf = proc.stdout.read()
        finally:
            proc.stdout.close()
            proc.wait()
        i = 0
        while i < len(buf):
            j = buf.find(b'\xff\xd9', i)
            if j < 0:
                break
            img = cv2.imdecode(np.frombuffer(buf[i:j + 2], np.uint8),
                               cv2.IMREAD_COLOR)
            if img is not None:
                yield img
            i = j + 2

    ref = list(reference_frames(video))
    check('参考实现解出帧', len(ref) > 0, f'got={len(ref)}')

    # --- 新的流式实现 ---
    streamed = [frame for _idx, _ts, frame in vp.iter_sampled_frames(video, 2.0)]
    check('流式解出的帧数与老写法一致',
          len(streamed) == len(ref), f'new={len(streamed)} old={len(ref)}')
    same = (len(streamed) == len(ref) and
            all(np.array_equal(a, b) for a, b in zip(streamed, ref)))
    check('流式解出的每一帧都与老写法**逐像素相同**', same)

    # --- 内存: 同一个素材, 新旧两种写法比峰值 (帧都丢掉) ---
    # ⚠️ 峰值里混着 **numpy 的帧数组** (720p 一帧 2.7MB, 同时活两帧就是
    #    5.5MB) —— 它在两边一样, 会把管道的差别盖住。所以:
    #      ① 同一素材比新旧 (看方向)
    #      ② **视频长 3 倍, 峰值不跟着涨** (这才是真正的不变量)
    tracemalloc.start()
    tracemalloc.reset_peak()
    for _f in reference_frames(video):
        pass
    _cur, peak_old = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    tracemalloc.start()
    tracemalloc.reset_peak()
    for _idx, _ts, _frame in vp.iter_sampled_frames(video, 2.0):
        pass
    _cur, peak_new = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    check(f'流式的峰值 ({peak_new/1024:.0f} KB) 比整段读 '
          f'({peak_old/1024:.0f} KB) 低', peak_new < peak_old,
          f'new={peak_new} old={peak_old}')

    # 3 倍长的素材 → 峰值不该跟着涨 (整段读的话会涨 3 倍)
    long_video = os.path.join(tmp, 'long.mp4')
    subprocess.run([ffmpeg, '-y', '-v', 'quiet', '-f', 'lavfi',
                    '-i', 'testsrc2=size=1280x720:rate=25', '-t', '180',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', long_video],
                   check=False)
    long_bytes = len(subprocess.run(sample_cmd(long_video),
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL).stdout)

    tracemalloc.start()
    tracemalloc.reset_peak()
    for _f in reference_frames(long_video):
        pass
    _cur, peak_old_long = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    tracemalloc.start()
    tracemalloc.reset_peak()
    for _idx, _ts, _frame in vp.iter_sampled_frames(long_video, 2.0):
        pass
    _cur, peak_new_long = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    check(f'3 倍长的素材: 整段读的峰值跟着涨 '
          f'({peak_old/1024:.0f} → {peak_old_long/1024:.0f} KB)',
          peak_old_long > peak_old * 1.5,
          f'old={peak_old} old_long={peak_old_long}')
    check(f'3 倍长的素材: 流式的峰值**不涨** '
          f'({peak_new/1024:.0f} → {peak_new_long/1024:.0f} KB)',
          peak_new_long < peak_new * 1.3,
          f'new={peak_new} new_long={peak_new_long}')
    check('流式的峰值不含采样流 (整段流 '
          f'{long_bytes/1024:.0f} KB 没被整个装下)',
          peak_new_long < long_bytes,
          f'peak={peak_new_long} stream={long_bytes}')

    # --- 消费者中途退出: 不能挂住 ---
    import time  # noqa: E402

    t0 = time.monotonic()
    for _i, (_idx, _ts, _frame) in enumerate(vp.iter_sampled_frames(video, 2.0)):
        if _i >= 1:
            break
    elapsed = time.monotonic() - t0
    check('中途退出不挂住 (ffmpeg 收到 EPIPE 就走)', elapsed < 10.0,
          f'elapsed={elapsed:.2f}s')

    # --- 坏文件要说人话 ---
    bad = os.path.join(tmp, 'broken.mp4')
    with open(bad, 'w', encoding='utf-8') as fh:
        fh.write('this is not a video')
    raised = None
    try:
        for _x in vp.iter_sampled_frames(bad, 2.0):
            pass
    except RuntimeError as exc:
        raised = str(exc)
    check('坏文件抛 RuntimeError (而不是静默 0 帧)', raised is not None,
          f'got={raised!r}')
    check('错误信息里说清楚了是 ffmpeg 的问题',
          raised is not None and 'ffmpeg' in raised, f'got={raised!r}')

# ---------------------------------------------------------------------------
section('2. 预览格数跟着「出图数」走')
# ---------------------------------------------------------------------------
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402


def make_info(title='测试视频', path='/tmp/a.mp4'):
    return VideoInfo(
        rel_path='./a.mp4', title=title, resolution='1920x1080',
        frame_rate='25.00', bitrate_kbps=30000, bitrate_std=30000,
        video_codec='h264', audio_codec='aac', audio_channels=2,
        audio_sample_rate=48000, sample_rate_std=48, duration='00:10:00',
        file_size='1GB', container_format='mp4', is_passing=True,
        sample_rate_passing=True, full_path=path, duration_seconds=600.0,
        frame_rate_fps=25.0)


_tmp = tempfile.mkdtemp()
_win = video_qt.MainWindow()
_dlg = video_qt.SnapshotDialog(_win, [make_info()], _tmp)
_panel = _dlg._poster_panel

check('默认 3 个预览格', len(_panel._preview_labels[0]) == 3,
      f'got={len(_panel._preview_labels[0])}')

_panel.limit_spin.setValue(5)
check('设成 5 → 5 个预览格', len(_panel._preview_labels[0]) == 5,
      f'got={len(_panel._preview_labels[0])}')
check('格数进了布局 (标题 + 5 格)',
      _panel._preview_rows[0].count() == 6,
      f'got={_panel._preview_rows[0].count()}')

_panel.limit_spin.setValue(1)
check('设成 1 → 缩回 1 个预览格', len(_panel._preview_labels[0]) == 1,
      f'got={len(_panel._preview_labels[0])}')
check('缩回去以后布局也跟着少',
      _panel._preview_rows[0].count() == 2,
      f'got={_panel._preview_rows[0].count()}')

# 5 张结果都要能贴上 (不只是写进磁盘)
import numpy as np  # noqa: E402
import cv2  # noqa: E402

_imgs = []
for i in range(5):
    p = os.path.join(_tmp, f'p{i}.png')
    cv2.imwrite(p, np.full((40, 60, 3), 30 * i, np.uint8))
    _imgs.append(p)
_panel._results[0] = [(p, 0.5 + i / 100) for i, p in enumerate(_imgs)]
_panel.limit_spin.setValue(5)
_panel._paint_row(0)
_painted = [bool(lbl.pixmap()) and not lbl.pixmap().isNull()
            for lbl in _panel._preview_labels[0]]
check('5 张结果全部贴到预览上 (以前第 4/5 张看不见)',
      all(_painted), f'got={_painted}')
check('第 5 张也有评分 tooltip',
      '评分' in _panel._preview_labels[0][4].toolTip(),
      f"got={_panel._preview_labels[0][4].toolTip()!r}")

# 5 格 × 320px + 标题 > 弹窗宽度 → 要能**滚过去**, 不能被裁掉看不见
from PySide6.QtWidgets import QScrollArea  # noqa: E402

_dlg._on_poster_mode()
_dlg.resize(1380, 700)
_dlg.show()
_app.processEvents()
_panel.limit_spin.setValue(5)
_dlg.layout().activate()
_scrolls = _panel.findChildren(QScrollArea)
_sa = _scrolls[0]
_sa.widget().layout().activate()
_app.processEvents()
_sb = _sa.horizontalScrollBar()
check('5 格超出可视宽度 → 有水平滚动条', _sb.maximum() > 0,
      f'max={_sb.maximum()}')
_sb.setValue(_sb.maximum())
_app.processEvents()
_last_right = _sa.widget().mapTo(_sa.viewport(),
                                 _panel._preview_labels[0][-1].geometry().bottomRight())
check('滚到最右时第 5 格在可视区内 (够得着, 不是被裁掉)',
      _last_right.x() <= _sa.viewport().width(),
      f'right={_last_right.x()} viewport={_sa.viewport().width()}')

# 跑的时候参数不让改 (worker 拿的是开跑那一刻的快照)
check('开跑前参数可改', _panel.limit_spin.isEnabled())
_panel.start(os.path.join(_tmp, 'poster_out'))
check('开跑后参数锁住 (免得显示的张数和实际产出的对不上)',
      not _panel.limit_spin.isEnabled() and not _panel.sample_spin.isEnabled())
_panel.handle_message(('best_done', (0, 1, False)))
check('跑完参数解锁', _panel.limit_spin.isEnabled()
      and _panel.sample_spin.isEnabled())

# ---------------------------------------------------------------------------
section('3. 海报默认目录与 snapshot 并列')
# ---------------------------------------------------------------------------
_slc = video_qt.strip_last_component
check("strip_last_component('/a/b/snapshot') == '/a/b'",
      _slc('/a/b/snapshot') == '/a/b', f'got={_slc("/a/b/snapshot")!r}')
_win_path = 'D:\\x\\snapshot'
check(r"strip_last_component('D:\x\snapshot') == 'D:\x'",
      _slc(_win_path) == 'D:\\x', f'got={_slc(_win_path)!r}')
check("带尾分隔符也剥得干净",
      _slc('/a/b/snapshot/') == '/a/b', f'got={_slc("/a/b/snapshot/")!r}')
check('本来就没有上级 → 空串',
      _slc('snapshot') == '', f'got={_slc("snapshot")!r}')

# 弹窗里的默认值: 截图地址 = <tmp>\snapshot → 海报地址 = <tmp>\poster
_snap = os.path.join(_tmp, 'snapshot')
_dlg2 = video_qt.SnapshotDialog(_win, [make_info()], _snap)
_poster_default = _dlg2._poster_panel.output_edit.text()
check('海报默认目录和截图目录**同一个爹** (并列, 不是高一层)',
      os.path.dirname(_poster_default.rstrip('/\\')) ==
      os.path.dirname(_snap.rstrip('/\\')),
      f'poster={_poster_default!r} snapshot={_snap!r}')
check('海报默认目录叫 poster',
      _poster_default.rstrip('/\\').endswith('poster'),
      f'got={_poster_default!r}')
check('海报目录建在 <tmp> 下面 (不是 <tmp> 的爹)',
      os.path.dirname(_poster_default.rstrip('/\\')) == _tmp,
      f'got={_poster_default!r}')

_dlg2.close()

# ---------------------------------------------------------------------------
section('4. 两个功能的并行度不再撞名')
# ---------------------------------------------------------------------------
import os as _os  # noqa: E402

_src = open(_os.path.join(_os.path.dirname(_os.path.dirname(_os.path.dirname(
    _os.path.dirname(_os.path.abspath(__file__))))), 'video_qt.py'),
    encoding='utf-8').read()
_tree = ast.parse(_src)
_assigns = [n.lineno for n in _tree.body
             if isinstance(n, ast.Assign)
             for t in n.targets
             if isinstance(t, ast.Name) and t.id == 'POSTER_PARALLEL']
check('模块里 POSTER_PARALLEL 只赋值一次 (以前被覆盖成 3)',
      len(_assigns) == 1, f'got={_assigns}')

_expected = max(2, min(8, (_os.cpu_count() or 2) - 2))
check(f'「人物海报」的并行度 = {min(_expected, 8)} (按核数算, 不是 3)',
      video_qt.POSTER_PARALLEL == _expected,
      f'got={video_qt.POSTER_PARALLEL} expected={_expected}')
check('「下载海报」的并行度 = 3',
      video_qt.DOWNLOAD_PARALLEL == 3,
      f'got={video_qt.DOWNLOAD_PARALLEL}')

_dl_src = inspect.getsource(video_qt._poster_worker)
check('下载 worker 用的是 DOWNLOAD_PARALLEL',
      'DOWNLOAD_PARALLEL' in _dl_src and 'POSTER_PARALLEL' not in _dl_src)

_dlg.close()
_win.close()

# ---------------------------------------------------------------------------
section('5. 真实 worker 链路: 出图 + 失败原因分得清')
# ---------------------------------------------------------------------------
import queue as _queue  # noqa: E402
import threading  # noqa: E402

_have_ffmpeg = bool(ffmpeg) and os.path.exists(ffmpeg)
if not _have_ffmpeg:
    print('  ⚠ 没有 ffmpeg —— 跳过 worker 断言')
else:
    import numpy as np  # noqa: E402
    import cv2  # noqa: E402

    _tmp2 = tempfile.mkdtemp()
    _W, _H, _FPS, _DUR = 1280, 720, 25, 8

    def _make_video(path, with_face=True):
        raw = bytearray()
        for i in range(_FPS * _DUR):
            img = np.full((_H, _W, 3), 180, np.uint8)
            if with_face:
                cv2.rectangle(img, (0, 0), (_W, 200), (120, 140, 110), -1)
                cx = 400 + int(120 * np.sin(i / 25.0))
                cy = 380
                cv2.ellipse(img, (cx, cy), (95, 125), 0, 0, 360,
                            (190, 170, 150), -1)
                cv2.ellipse(img, (cx - 35, cy - 30), (15, 9), 0, 0, 360,
                            (40, 40, 40), -1)
                cv2.ellipse(img, (cx + 35, cy - 30), (15, 9), 0, 0, 360,
                            (40, 40, 40), -1)
                cv2.ellipse(img, (cx, cy + 25), (11, 21), 0, 0, 360,
                            (170, 120, 110), -1)
                cv2.ellipse(img, (cx, cy + 78), (30, 11), 0, 0, 360,
                            (120, 60, 60), -1)
                cv2.ellipse(img, (cx, cy + 300), (110, 180), 0, 0, 360,
                            (60, 80, 160), -1)
            raw += img.tobytes()
        subprocess.run([ffmpeg, '-y', '-v', 'quiet', '-f', 'rawvideo',
                        '-pix_fmt', 'bgr24', '-s', f'{_W}x{_H}',
                        '-r', str(_FPS), '-i', '-', '-c:v', 'libx264',
                        '-pix_fmt', 'yuv420p', path], input=bytes(raw))

    _face_video = os.path.join(_tmp2, '我的视频.mp4')
    _make_video(_face_video, with_face=True)
    _blank_video = os.path.join(_tmp2, '空画面.mp4')
    _make_video(_blank_video, with_face=False)

    def _info_for(path, title):
        return VideoInfo(
            rel_path=f'./{title}.mp4', title=title,
            resolution=f'{_W}x{_H}', frame_rate='25.00', bitrate_kbps=30000,
            bitrate_std=30000, video_codec='h264', audio_codec='aac',
            audio_channels=2, audio_sample_rate=48000, sample_rate_std=48,
            duration='00:00:08', file_size='1MB', container_format='mp4',
            is_passing=True, sample_rate_passing=True, full_path=path,
            duration_seconds=8.0, frame_rate_fps=25.0)

    def _run_worker(files, out_dir):
        q = _queue.Queue()
        video_qt._best_frames_worker(files, out_dir, threading.Event(), q,
                                     limit_per_video=3, sample_fps=2.0)
        msgs = []
        while not q.empty():
            msgs.append(q.get())
        return msgs

    # --- 正常出图 ---
    _out = os.path.join(_tmp2, 'poster')
    os.makedirs(_out, exist_ok=True)
    _msgs = _run_worker([_info_for(_face_video, '我的视频')], _out)
    _results = [m for m in _msgs if m[0] == 'best_result']
    check('有人脸的视频出图了', len(_results) == 1,
          f'got={[m[0] for m in _msgs]}')
    _files = sorted(os.listdir(_out)) if os.path.isdir(_out) else []
    check('文件名是 {标题}_pN.jpg',
          _files and all(f.startswith('我的视频_p') for f in _files),
          f'got={_files}')
    check('出了 1~3 张', 1 <= len(_files) <= 3, f'got={len(_files)}')
    if _files:
        _im = cv2.imread(os.path.join(_out, _files[0]))
        check('是**原分辨率**', _im is not None and _im.shape[1] == _W,
              f'got={None if _im is None else _im.shape}')

    # --- 目录不存在 → 报「写不出来」, 不是「没找到好画面」 ---
    _bad_out = os.path.join(_tmp2, '不存在的目录', 'poster')
    _msgs = _run_worker([_info_for(_face_video, '我的视频')], _bad_out)
    _failed = [m for m in _msgs if m[0] == 'best_failed']
    check('输出目录不存在 → 报「原图写不出来」',
          _failed and '写不出来' in _failed[0][1][1],
          f'got={_failed}')

    # --- 画面里没有人 → 报「没有找到合适的人物画面」 ---
    _msgs = _run_worker([_info_for(_blank_video, '空画面')], _out)
    _failed = [m for m in _msgs if m[0] == 'best_failed']
    check('画面里没有人 → 报「没有找到合适的人物画面」',
          _failed and '没有找到合适' in _failed[0][1][1],
          f'got={_failed}')

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
