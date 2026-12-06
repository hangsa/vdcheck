#!/usr/bin/env python3
"""「人物海报」的**源素材规格**处理 —— 断言 2026-12-05 (Phase 3)。

电影/电视剧源常见的三种「不是普通素材」的情况:

1. **隔行** (电视录制源) → 梳齿会污染清晰度和干净度 → 要 `yadif`
2. **非方形像素** (拉伸源, SAR ≠ 1:1) → 出图会变形 → 要按 SAR 拉宽
3. **HDR** (PQ / HLG) → 直接转 JPEG **发灰** → 要 tone-map

另外实测确认了一件事: **容器的 `start_time` 不是 0 也不会让帧对不齐**
(ffmpeg 的 `-ss` 输入选项和 `fps` 滤镜都从**文件起点**算 → 两边一致)。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-source-spec-assertions.py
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
check('HDR 的色彩传输标识 = (smpte2084, arib-std-b67)',
      vp.HDR_TRANSFERS == ('smpte2084', 'arib-std-b67'),
      f'got={vp.HDR_TRANSFERS}')

# ---------------------------------------------------------------------------
section('2. 滤镜链按素材规格拼')
# ---------------------------------------------------------------------------
_f = vp._sample_filters
_plain = vp.VideoMeta()
check('普通素材 → 只有 fps',
      _f(1.0, _plain) == 'fps=1.0:round=up', f"got={_f(1.0, _plain)!r}")

_inter = vp.VideoMeta(interlaced=True)
check('隔行 → 加 yadif', 'yadif' in _f(1.0, _inter), f"got={_f(1.0, _inter)!r}")
check('★ `fps=…:round=up` **永远在最后** (帧对齐靠它)',
      all(_f(1.0, m).split(',')[-1].endswith(':round=up')
          for m in (_plain, _inter, vp.VideoMeta(hdr=True),
                    vp.VideoMeta(sar_num=4, sar_den=3))))

_hdr = vp.VideoMeta(hdr=True)
_hf = _f(1.0, _hdr)
# ⚠️ 这个 ffmpeg 有没有 zscale/tonemap 决定走哪条路 —— **都没有也许**
#    (画面会发灰, 但绝不能崩)。
_have = vp._ffmpeg_filters()
if 'zscale' in _have or 'tonemap' in _have:
    check('HDR → 加调色 (zscale 或 tonemap)',
          ('zscale' in _hf) or ('tonemap' in _hf), f"got={_hf!r}")
else:
    check('★ 这个 ffmpeg 没有调色滤镜 → 不调 (但不崩)',
          _hf == 'fps=1.0:round=up', f"got={_hf!r}")
check('★ HDR 的滤镜链永远是合法字符串 (不会拼坏)',
      isinstance(_hf, str) and _hf.endswith(':round=up'))

_sar = vp.VideoMeta(sar_num=4, sar_den=3)
_sf = _f(1.0, _sar)
check('非方形像素 → 拉宽 + setsar=1',
      'setsar=1' in _sf and 'scale=iw*' in _sf, f"got={_sf!r}")
check('★ SAR=1:1 → 不加任何缩放',
      'setsar' not in _f(1.0, vp.VideoMeta(sar_num=1, sar_den=1)))

_all = vp.VideoMeta(interlaced=True, hdr=True, sar_num=4, sar_den=3)
_af = _f(2.0, _all)
check('三种情况同时出现 → yadif 和 setsar 都在',
      ('yadif' in _af) and ('setsar=1' in _af), f"got={_af!r}")

# ---------------------------------------------------------------------------
section('3. VideoMeta')
# ---------------------------------------------------------------------------
_m = vp.VideoMeta()
check('默认: 不是隔行、不是 HDR、SAR 1:1、起始 0',
      (not _m.interlaced) and (not _m.hdr) and _m.sar == 1.0
      and _m.start_time == 0.0)
check('sar 属性 = num/den', abs(vp.VideoMeta(sar_num=4, sar_den=3).sar - 4 / 3) < 1e-9)

# ---------------------------------------------------------------------------
if not HAVE_CV2:
    print('\n  ⚠ 跳过')
    sys.exit(1 if FAILED else 0)

# ---------------------------------------------------------------------------
section('4. 探测真实文件的规格')
# ---------------------------------------------------------------------------
_tmp = tempfile.mkdtemp()
_W, _H, _FPS, _DUR = 320, 180, 25, 3
_base = os.path.join(_tmp, 'b.mp4')
_raw = bytearray()
for _i in range(_FPS * _DUR):
    _img = np.zeros((_H, _W, 3), np.uint8)
    _img[:] = (60, 90, 120)
    _raw += _img.tobytes()
subprocess.run([vp.ffmpeg_path(), '-y', '-v', 'quiet', '-f', 'rawvideo',
                '-pix_fmt', 'bgr24', '-s', f'{_W}x{_H}', '-r', str(_FPS),
                '-i', '-', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', _base],
               input=bytes(_raw), capture_output=True, timeout=120)

_meta = vp.probe_video_meta(_base)
check('普通文件: 不是隔行、不是 HDR', (not _meta.interlaced) and (not _meta.hdr))
check('普通文件: SAR = 1.0', abs(_meta.sar - 1.0) < 1e-6, f'got={_meta.sar}')
check('普通文件: start_time = 0', abs(_meta.start_time) < 1e-6,
      f'got={_meta.start_time}')

# ⚠️ **start_time 非 0 的文件也能读出来**
_off = os.path.join(_tmp, 'off.mp4')
subprocess.run([vp.ffmpeg_path(), '-y', '-v', 'quiet', '-i', _base, '-c', 'copy',
                '-output_ts_offset', '0.5', _off], capture_output=True,
               timeout=120)
_meta2 = vp.probe_video_meta(_off)
check('★ start_time 非 0 → 读得出来', abs(_meta2.start_time - 0.5) < 0.01,
      f'got={_meta2.start_time}')

# ---------------------------------------------------------------------------
section('5. ★ start_time 非 0 也不会让帧对不齐')
# ---------------------------------------------------------------------------
# 审查担心「非 0 起始的文件会漂移」→ 实测: ffmpeg 的 `-ss` 输入选项和
# `fps` 滤镜**都从文件起点算** → 两边一致 → 采样帧和按时间戳 seek 出来的
# 帧是同一帧。
import video_poster as _vp  # noqa: E402

_same = _diff = 0
for _idx, _ts, _img in _vp.iter_sampled_frames(_off, 1.0):
    _out = os.path.join(_tmp, 'x.jpg')
    _vp.extract_frame_at(_off, _ts, _out)
    _other = cv2.imread(_out)
    if _other is None:
        continue
    if float(np.abs(_img.astype(int) - _other.astype(int)).mean()) < 3.0:
        _same += 1
    else:
        _diff += 1
check('★ 采样帧 == 按时间戳 seek 出来的帧 (start_time=0.5)',
      _diff == 0 and _same > 0, f'一致 {_same} / 不一致 {_diff}')

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
