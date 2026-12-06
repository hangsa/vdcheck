#!/usr/bin/env python3
"""「人物海报」的三条**真 bug** + 判据计算统一 —— 断言 2026-12-06。

整体梳理时查出来的三个会坏的地方:

**P0-1 点预览放大 → 一点反应都没有**
    2026-12-05 加「字幕?」角标时, 结果从二元组变成**三元组**
    `(路径, 评分, 标记)`, 但 `PosterPanel.enlarge()` 还按二元组解包 →
    `ValueError: too many values to unpack`。
    ⚠️ 打包版是 windowed build → **用户看不到任何报错**, 只是「点了没反应」。

**P0-2 打包版 Windows 上 ffprobe 找不到 → 黑边/隔行/SAR/HDR 全部静默失效**
    `video_poster` 里两处写死 `'ffprobe'` (走 PATH), 而项目本来就有
    `video_core.get_ffprobe_path()` —— 它会找 `sys._MEIPASS/ffprobe/ffprobe.exe`
    (打包版 ffprobe 在那儿, **PATH 上没有**)。
    后果: 黑边检不出 → 亮度/边缘密度/景别/构图中心**四个判据全偏**。

**P0-3 跑的过程中能改「裁掉黑边」和输出地址 → 改了不生效**
    worker 在开跑那一刻就把参数快照走了, 但界面没禁这两个控件。

另外两条是**结构性**的:

**判据计算粗筛/精筛两份实现 → 会各自漂移**
    实测漂了 4 处 (级联重检 / 无脸时的字幕分 / 黑边 rect / 转场相关性)。
    现在只有 `analyse_frame` 一份, 粗筛也调它。

**排除逻辑 (`exclude_subtitle_frames` / `exclude_closed_eye_frames`)
在流水线里一次都没被调用** —— 逻辑被内联复制在 `_pick_best_in_window` 里,
    断言脚本测的是**没接线的那份**。现在流水线真的调那两个函数。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-06-poster-p0-fixes-assertions.py
"""

import ast
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))))

FAILED = 0
PASSED = 0

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))))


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


import video_core  # noqa: E402
import video_poster as vp  # noqa: E402

try:
    import cv2
    import numpy as np
    HAVE_CV2 = True
except ImportError:
    HAVE_CV2 = False
    print('  ⚠ 没装 OpenCV —— 跳过需要素材的断言')

# ---------------------------------------------------------------------------
section('1. P0-1: 点预览放大不炸')
# ---------------------------------------------------------------------------
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_tmp = tempfile.mkdtemp()


def _make_info(name='a.mp4'):
    return VideoInfo(
        rel_path=name, title=name, resolution='1920x1080', frame_rate='25.00',
        bitrate_kbps=40000, video_codec='h264', audio_codec='aac',
        audio_channels=2, audio_sample_rate=48000, duration='00:00:10',
        file_size=1024, container_format='mp4', bitrate_std=30000,
        sample_rate_std=48, is_passing=True, sample_rate_passing=True,
        full_path=os.path.join(_tmp, name), duration_seconds=10.0,
        frame_rate_fps=25.0)


_win = video_qt.MainWindow()
_dlg = video_qt.SnapshotDialog(_win, [_make_info()], os.path.join(_tmp, 'poster'))
_panel = _dlg._poster_panel

# 造一张真的图 (放大要从磁盘读)
if HAVE_CV2:
    _img_path = os.path.join(_tmp, 'poster.jpg')
    cv2.imwrite(_img_path, np.full((120, 200, 3), 60, np.uint8))
else:
    _img_path = os.path.join(_tmp, 'poster.jpg')
    with open(_img_path, 'wb') as _fh:
        _fh.write(b'\xff\xd8\xff\xd9')

# ⚠️ **三元组** —— 2026-12-05 加角标之后就是这样
_panel._results[0] = [(_img_path, 0.87, False)]

# 把放大弹窗换成假的 (真的 `exec()` 是模态的 → 会卡住脚本)
_seen = {}
_real_enlarge_dialog = video_qt.EnlargeDialog


class _FakeEnlarge:
    def __init__(self, parent, path, title=''):
        _seen['path'] = path
        _seen['title'] = title

    def exec(self):
        _seen['exec'] = True
        return 0


video_qt.EnlargeDialog = _FakeEnlarge
try:
    _panel.enlarge(0, 0)
    check('★ 点放大**不抛异常**', True)
except Exception as _exc:                              # noqa: BLE001
    check('★ 点放大**不抛异常**', False, f'{type(_exc).__name__}: {_exc}')

check('★ 放大弹窗真的被打开了', _seen.get('exec') is True, f'got={_seen}')
check('★ 传进去的是海报路径', _seen.get('path') == _img_path,
      f"got={_seen.get('path')}")
check('★ 标题里有评分', '87' in (_seen.get('title') or ''),
      f"got={_seen.get('title')!r}")

# 二元组 (旧格式) 也要能读 —— 兼容
_panel._results[0] = [(_img_path, 0.87)]
try:
    _panel.enlarge(0, 0)
    check('★ 旧格式 (二元组) 也不炸', True)
except Exception as _exc:                              # noqa: BLE001
    check('★ 旧格式 (二元组) 也不炸', False, f'{type(_exc).__name__}: {_exc}')
finally:
    video_qt.EnlargeDialog = _real_enlarge_dialog

# ---------------------------------------------------------------------------
section('2. P0-2: ffprobe 走打包路径 (不写死 PATH)')
# ---------------------------------------------------------------------------
# ⚠️ **静态检查**: `video_poster.py` 里不能再有裸的 `'ffprobe'` 字面量 ——
#    打包版 Windows 上 PATH 上没有 ffprobe, 写死就永远读不到。
_src = open(os.path.join(ROOT, 'video_poster.py'), encoding='utf-8').read()
_tree = ast.parse(_src)
_bare = []
for _node in ast.walk(_tree):
    if (isinstance(_node, ast.Constant) and _node.value == 'ffprobe'):
        _bare.append(_node.lineno)
check('★ video_poster.py 里没有裸的 "ffprobe" 字面量',
      not _bare, f'行号: {_bare}')

check('probe_video_meta 用了 get_ffprobe_path',
      'get_ffprobe_path' in vp.probe_video_meta.__code__.co_names,
      f"got={vp.probe_video_meta.__code__.co_names}")
check('_probe_frame_size 用了 get_ffprobe_path',
      'get_ffprobe_path' in vp._probe_frame_size.__code__.co_names,
      f"got={vp._probe_frame_size.__code__.co_names}")

# **行为检查**: 把 get_ffprobe_path 换成一个标记值 → 命令行里应该是它
_seen_cmd = {}
_real_gp = video_core.get_ffprobe_path
_real_run = subprocess.run


def _fake_run(cmd, **kw):
    _seen_cmd['cmd'] = list(cmd)
    raise RuntimeError('__stop__')


try:
    video_core.get_ffprobe_path = lambda: '/__marker__/ffprobe'
    _real_run_backup = subprocess.run
    subprocess.run = _fake_run
    try:
        vp.probe_video_meta('/tmp/whatever.mp4')
    except RuntimeError as _e:
        if '__stop__' not in str(_e):
            raise
    check('★ probe_video_meta 的命令行用的是 get_ffprobe_path()',
          _seen_cmd.get('cmd', [None])[0] == '/__marker__/ffprobe',
          f"got={_seen_cmd.get('cmd')}")
    _seen_cmd.clear()
    try:
        vp._probe_frame_size('/tmp/whatever.mp4')
    except RuntimeError as _e:
        if '__stop__' not in str(_e):
            raise
    check('★ _probe_frame_size 的命令行用的是 get_ffprobe_path()',
          _seen_cmd.get('cmd', [None])[0] == '/__marker__/ffprobe',
          f"got={_seen_cmd.get('cmd')}")
finally:
    subprocess.run = _real_run_backup
    video_core.get_ffprobe_path = _real_gp

# ---------------------------------------------------------------------------
section('3. P0-3: 跑的过程中不能改参数')
# ---------------------------------------------------------------------------
_CONTROLS = ('limit_spin', 'sample_spin', 'subtitle_check',
             'closed_eye_check', 'blackbar_check', 'output_edit', 'browse_btn')
for _name in _CONTROLS:
    check(f'面板上有 {_name}', hasattr(_panel, _name))

# ⚠️ **必须用弹窗自己那个面板** (`_dlg._poster_panel`) —— 弹窗的轮询
#    定时器只认**它自己的**面板, 另造一个面板的话它的消息没人消费
#    → 状态永远停在 running (那是测试的坑, 不是产品的坑)。
_panel2 = _panel

# 真跑一次 → 跑的过程中禁, 跑完恢复
_real_analyze2 = vp.analyze_video
_state = {'during': None}


def _slow(*a, **kw):
    import time
    time.sleep(1.0)
    raise RuntimeError('__stop__')


vp.analyze_video = _slow
try:
    _panel2.start(os.path.join(_tmp, 'poster'))
    import time
    time.sleep(0.4)
    _app.processEvents()
    _state['during'] = {n: getattr(_panel2, n).isEnabled()
                        for n in _CONTROLS}
finally:
    vp.analyze_video = _real_analyze2

_bad = [n for n, on in _state['during'].items() if on]
check('★ 跑的过程中 7 个控件**全是禁用的**', not _bad, f'还开着: {_bad}')

# 等它跑完 → 恢复
import time  # noqa: E402
_t0 = time.time()
while time.time() - _t0 < 15:
    _app.processEvents()
    if _panel2._state == 'done':
        break
    time.sleep(0.05)
check('★ 跑完了 (状态回到 done)', _panel2._state == 'done',
      f"got={_panel2._state}")
_still_off = [n for n in _CONTROLS if not getattr(_panel2, n).isEnabled()]
check('★ 跑完之后 7 个控件**全部恢复可用**', not _still_off,
      f'还灰着: {_still_off}')

# ---------------------------------------------------------------------------
section('4. 粗筛和精筛共用一份判据计算')
# ---------------------------------------------------------------------------
import inspect  # noqa: E402

_coarse_src = inspect.getsource(vp.analyze_video)
check('★ analyze_video 调的是 analyse_frame',
      'analyse_frame(' in _coarse_src,
      '粗筛没有走 analyse_frame → 两份实现会漂')
# ⚠️ 粗筛里**只应该剩一次** frame_score —— 那次是「带上时长加成的重算」,
#    必要。粗筛阶段自己再算一次 = 白算。
check('粗筛里 frame_score 只调一次 (只有那次重算)',
      _coarse_src.count('frame_score(') == 1,
      f"got={_coarse_src.count('frame_score(')} 次")
# 粗筛要传 scene_corr (镜头分组靠它)
check('★ 粗筛把转场相关性传给了 analyse_frame',
      'scene_corr=corr' in _coarse_src)

# analyse_frame 的新参数
_sig = inspect.signature(vp.analyse_frame)
for _p in ('scene_corr', 'cascade'):
    check(f'analyse_frame 有 {_p} 参数', _p in _sig.parameters,
          f'got={list(_sig.parameters)}')
check('analyse_frame 的 cascade 默认 True (精筛要级联重检)',
      _sig.parameters['cascade'].default is True,
      f"got={_sig.parameters['cascade'].default}")

# ---------------------------------------------------------------------------
section('5. 排除逻辑真的被流水线调用 (不是没接线的死代码)')
# ---------------------------------------------------------------------------
_win_src = inspect.getsource(vp._pick_best_in_window)
check('★ _pick_best_in_window 调 exclude_subtitle_frames',
      'exclude_subtitle_frames(' in _win_src)
check('★ _pick_best_in_window 调 exclude_closed_eye_frames',
      'exclude_closed_eye_frames(' in _win_src)
# ⚠️ 不能再有内联复制的那份
check('没有内联复制的字幕过滤',
      'SUBTITLE_EXCLUDE_LIMIT' not in _win_src,
      '还是内联复制了一份 → 又要漂')

# **行为检查**: 把两个函数换成会记账的假货 → 流水线必须调到
if HAVE_CV2:
    _calls = {'sub': 0, 'eye': 0}
    _real_sub = vp.exclude_subtitle_frames
    _real_eye = vp.exclude_closed_eye_frames

    def _spy_sub(frames, limit=vp.SUBTITLE_EXCLUDE_LIMIT):
        _calls['sub'] += 1
        return _real_sub(frames, limit)

    def _spy_eye(frames):
        _calls['eye'] += 1
        return _real_eye(frames)

    vp.exclude_subtitle_frames = _spy_sub
    vp.exclude_closed_eye_frames = _spy_eye
    try:
        _frames = [(0.0, np.full((180, 320, 3), 90, np.uint8))]
        vp._pick_best_in_window(_frames, True, True, 320, 180, False, 0.0)
        check('★ 排除字幕时真的调到了 exclude_subtitle_frames',
              _calls['sub'] == 1, f"got={_calls['sub']}")
        check('★ 排除闭眼时真的调到了 exclude_closed_eye_frames',
              _calls['eye'] == 1, f"got={_calls['eye']}")
    finally:
        vp.exclude_subtitle_frames = _real_sub
        vp.exclude_closed_eye_frames = _real_eye

# ---------------------------------------------------------------------------
if not HAVE_CV2:
    print('\n  ⚠ 跳过需要素材的断言')
    sys.exit(1 if FAILED else 0)

# ---------------------------------------------------------------------------
section('6. iter_window_frames (精筛的地基, 之前零断言覆盖)')
# ---------------------------------------------------------------------------
# 造一段 3 秒、25fps 的视频 → 邻域窗口是 ±1 秒 @ 8fps
_w, _h, _fps, _dur = 320, 180, 25, 4
_video = os.path.join(_tmp, 'win.mp4')
_raw = bytearray()
for _i in range(_fps * _dur):
    _f = np.full((_h, _w, 3), 70, np.uint8)
    _f[:, :_i % _w] = 200
    _raw += _f.tobytes()
subprocess.run([vp.ffmpeg_path(), '-y', '-v', 'quiet', '-f', 'rawvideo',
                '-pix_fmt', 'bgr24', '-s', f'{_w}x{_h}', '-r', str(_fps),
                '-i', '-', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', _video],
               input=bytes(_raw), capture_output=True, timeout=180)

_win_frames = list(vp.iter_window_frames(_video, 2.0))
check('★ 窗口里有帧', len(_win_frames) > 0, f'got={len(_win_frames)}')
if _win_frames:
    _ts0, _im0 = _win_frames[0]
    _tsN, _imN = _win_frames[-1]
    check('★ 帧是**原分辨率** (不缩放)',
          _im0.shape[1] == _w and _im0.shape[0] == _h,
          f'got={_im0.shape}')
    check('★ 时间戳是**绝对**的 (在 1.0~3.0 之间)',
          0.9 <= _ts0 <= 1.2 and 2.8 <= _tsN <= 3.1,
          f'got { _ts0:.3f} … {_tsN:.3f}')
    # 8 fps × 2 秒 ≈ 16 帧
    check('★ 帧数 ≈ 8fps × 2秒 (±2)',
          12 <= len(_win_frames) <= 18,
          f'got={len(_win_frames)}')
    # 相邻时间戳差 ≈ 1/8 秒
    if len(_win_frames) > 2:
        _d = _win_frames[1][0] - _win_frames[0][0]
        check('★ 相邻帧间隔 ≈ 1/8 秒', abs(_d - 0.125) < 0.02, f'got={_d:.4f}')

# 窗口中心在视频外面 → 不炸, 返回空
check('★ 中心在视频外 → 不抛异常',
      isinstance(list(vp.iter_window_frames(_video, 999.0)), list))

# ---------------------------------------------------------------------------
section('7. shot_score 的分档表跟常量对得上')
# ---------------------------------------------------------------------------
# 文档里那张表是**手写的** → 跟常量漂了没人知道。这里直接按常量重算一遍。
_lo = vp.SUBJECT_MIN_FACE_H_RATIO
_hi = vp.SUBJECT_MAX_FACE_H_RATIO
_ramp = vp.SUBJECT_SHOT_RAMP
_rlo, _rhi = _lo / _ramp, _hi * _ramp
check('★ 甜区下沿 = SUBJECT_MIN_FACE_H_RATIO',
      abs(vp.shot_score(_lo + 1e-6) - 1.0) < 1e-6,
      f'got={vp.shot_score(_lo + 1e-6)}')
check('★ 甜区上沿 = SUBJECT_MAX_FACE_H_RATIO',
      abs(vp.shot_score(_hi) - 1.0) < 1e-6,
      f'got={vp.shot_score(_hi)}')
check('★ 斜坡末端 = SUBJECT_SHOT_MAX_FLOOR',
      abs(vp.shot_score(_rhi) - vp.SUBJECT_SHOT_MAX_FLOOR) < 1e-6,
      f"got={vp.shot_score(_rhi)}")
check('★ 脸占满整幅 = SUBJECT_SHOT_HARD_FLOOR',
      abs(vp.shot_score(1.0) - vp.SUBJECT_SHOT_HARD_FLOOR) < 1e-6,
      f"got={vp.shot_score(1.0)}")
check('★ 远景不是 0 (全身是合法海报)',
      vp.shot_score(_rlo) > 0.7, f'got={vp.shot_score(_rlo)}')
# ⚠️ **平滑过渡** → 甜区上沿刚过去还是 1.0 (斜率 0), 要看斜坡末端
check('★ 特写被严惩 (斜坡末端 ≤ 0.25)',
      vp.shot_score(_rhi) <= 0.25, f'got={vp.shot_score(_rhi)}')
check('★ 大特写被严惩 (脸占满 ≤ 0.10)',
      vp.shot_score(1.0) <= 0.10, f'got={vp.shot_score(1.0)}')
# 甜区上沿**刚过去**还是满分 (smoothstep 在接缝处斜率为 0) → 不该断崖
check('★ 甜区上沿是平滑的 (没有断崖)',
      abs(vp.shot_score(_hi + 1e-6) - 1.0) < 1e-3,
      f'got={vp.shot_score(_hi + 1e-6)}')

# ---------------------------------------------------------------------------
_panel2.cancel()
_dlg.close()
_win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
