#!/usr/bin/env python3
"""规格列 + ipcm 规则 —— 断言 2026-12-08。

用户三轮需求, 最后定稿的是这一版:

1. 音频信息**并回规格列** (「容器 / 视频编码 / 音频编码」三段), **不���**
   单独的「音频格式」列 (中间试过拆出去, 又收回来了)。
2. ⚠️ **ipcm 前缀**: 音频是 PCM 且容器的 codec_tag_string 是 'ipcm' 时,
   音频编码从 'pcm_s16le' 改成 **'ipcm_s16le'** —— 把「容器标签」这一层
   编进编码名里, 一眼看得出是**未压缩**音轨。
3. ⚠️ **ipcm → 不达标 + 规格格标红**。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-08-spec-column-ipcm-assertions.py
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


from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402

_app = QApplication.instance() or QApplication([])
from video_qt import VIDEO_COLUMNS, VideoTableModel, MainWindow  # noqa: E402
from video_core import (VideoInfo, parse_video_info, audio_codec_display,  # noqa: E402
                        _cell_fg, FG_FAIL)


def mk(**kw):
    base = dict(
        rel_path='./', title='a.mov', resolution='1920x1080',
        frame_rate='25.00', bitrate_kbps=40000.0, video_codec='prores',
        audio_codec='pcm_s16le', audio_channels='2', audio_sample_rate='48.0',
        duration='00:01:00', file_size='1.0 GB', is_passing=True,
        sample_rate_passing=True, bitrate_std=30000.0, sample_rate_std=48.0,
        full_path='/x/a.mov', container_format='mov',
    )
    base.update(kw)
    return VideoInfo(**base)


def col_of(key):
    for i, c in enumerate(VIDEO_COLUMNS):
        if c.key == key:
            return i
    raise AssertionError(f'VIDEO_COLUMNS 里没有 key={key!r}')


# ---------------------------------------------------------------------------
section('1. 列集合: 12 列, 没有「音频格式」列')
# ---------------------------------------------------------------------------
keys = [c.key for c in VIDEO_COLUMNS]
check('12 列 (序号 + 11 数据列)', len(VIDEO_COLUMNS) == 12,
      f'got={len(VIDEO_COLUMNS)}')
check('数据列里**没有** audio_format (音频信息并回规格列)',
      'audio_format' not in keys, f'got={keys}')
check('数据列里也没有 audio_codec (合进了 spec 列)',
      'audio_codec' not in keys, f'got={keys}')
check('数据列含 spec', 'spec' in keys, f'got={keys}')
check('规格列宽 195 (装得下 ipcm_s16le 那一条)',
      VIDEO_COLUMNS[col_of('spec')].width == 195,
      f"got={VIDEO_COLUMNS[col_of('spec')].width}")

# ---------------------------------------------------------------------------
section('2. 规格列文本: 三段, ipcm 时音频段带前缀')
# ---------------------------------------------------------------------------
m = VideoTableModel(VIDEO_COLUMNS)
m.append_result(mk())
_app.processEvents()
got = m.data(m.index(0, col_of('spec')), Qt.DisplayRole)
check("规格列是 'mov / prores / pcm_s16le'",
      got == 'mov / prores / pcm_s16le', f'got={got!r}')
check('规格列的分隔符是 " / " (前后都有空格)',
      ' / ' in got and '/' not in got.replace(' / ', ''), f'got={got!r}')

# --- ipcm: 音频段从 pcm_ 改成 ipcm_ ---
mi = VideoTableModel(VIDEO_COLUMNS)
mi.append_result(mk(audio_codec_tag_raw='ipcm'))
_app.processEvents()
got_i = mi.data(mi.index(0, col_of('spec')), Qt.DisplayRole)
check("ipcm: 规格列是 'mov / prores / ipcm_s16le'",
      got_i == 'mov / prores / ipcm_s16le', f'got={got_i!r}')
check("ipcm: 音频段以 'ipcm' 开头",
      got_i.split(' / ')[-1].startswith('ipcm'), f'got={got_i!r}')

# --- 其它标签不受影响 ---
for _tag, _want in (('sowt', 'mov / prores / pcm_s16le'),
                    ('mp4a', 'mov / prores / pcm_s16le'),
                    ('', 'mov / prores / pcm_s16le'),
                    ('[15][0][0][0]', 'mov / prores / pcm_s16le')):
    _mt = VideoTableModel(VIDEO_COLUMNS)
    _mt.append_result(mk(audio_codec_tag_raw=_tag))
    _app.processEvents()
    _g = _mt.data(_mt.index(0, col_of('spec')), Qt.DisplayRole)
    check(f'标签 {_tag!r} → {_want!r}', _g == _want, f'got={_g!r}')

# --- 非 PCM 的音频 + ipcm 标签 → 不加前缀 (规则只针对 pcm) ---
_mt2 = VideoTableModel(VIDEO_COLUMNS)
_mt2.append_result(mk(audio_codec='aac', audio_codec_tag_raw='ipcm'))
_app.processEvents()
_g2 = _mt2.data(_mt2.index(0, col_of('spec')), Qt.DisplayRole)
check('ipcm 但音频不是 pcm → 编码名不变',
      _g2 == 'mov / prores / aac', f'got={_g2!r}')

# ---------------------------------------------------------------------------
section('3. 纯函数 audio_codec_display')
# ---------------------------------------------------------------------------
cases = [
    ('pcm + ipcm → ipcm_s16le', ('pcm_s16le', 'ipcm'), 'ipcm_s16le'),
    ('pcm_s24le + ipcm → ipcm_s24le', ('pcm_s24le', 'ipcm'), 'ipcm_s24le'),
    ('pcm + sowt → 原样', ('pcm_s16le', 'sowt'), 'pcm_s16le'),
    ('aac + ipcm → 原样', ('aac', 'ipcm'), 'aac'),
    ('aac + mp4a → 原样', ('aac', 'mp4a'), 'aac'),
    ('没有标签 → 原样', ('pcm_s16le', ''), 'pcm_s16le'),
]
for label, args, want in cases:
    got_c = audio_codec_display(*args)
    check(f'{label} → {want!r}', got_c == want, f'got={got_c!r}')

# ---------------------------------------------------------------------------
section('4. parse_video_info: 原始标签 + 不达标判定')
# ---------------------------------------------------------------------------
def _probe(streams, fmt=None):
    return {'streams': streams, 'format': fmt or {}}


_video = {'codec_type': 'video', 'codec_name': 'prores', 'width': 1920,
          'height': 1080, 'r_frame_rate': '25/1', 'bit_rate': '40000000'}
_audio_ipcm = {'codec_type': 'audio', 'codec_name': 'pcm_s16le', 'channels': 2,
               'sample_rate': '48000', 'codec_tag': '0x6970636d',
               'codec_tag_string': 'ipcm'}

vi = parse_video_info(_probe([_video, _audio_ipcm],
                              {'format_name': 'mov,mp4,m4a'}),
                       '/x/a.mov', '/x', 30000.0, 48.0)
check('原始标签存下来了',
      vi.audio_codec_tag_raw == 'ipcm', f'got={vi.audio_codec_tag_raw!r}')
check('ipcm: 即使码率/采样率都达标, is_passing 也是 False',
      vi.is_passing is False, f'got={vi.is_passing!r}')
check('ipcm: 音频编码本身仍是 ffprobe 的原值',
      vi.audio_codec == 'pcm_s16le', f'got={vi.audio_codec!r}')

# --- 对照: 不是 ipcm 的标签不受影响 ---
for _tag in ('sowt', 'mp4a', '[15][0][0][0]'):
    _v = parse_video_info(
        _probe([_video, {'codec_type': 'audio', 'codec_name': 'aac',
                         'channels': 2, 'sample_rate': '48000',
                         'codec_tag': '0x000f', 'codec_tag_string': _tag}],
               {'format_name': 'mpegts'}),
        '/x/a.ts', '/x', 30000.0, 48.0)
    check(f'标签 {_tag!r} 不算 ipcm → 达标',
          _v.is_passing is True, f'got={_v.is_passing!r}')

# ---------------------------------------------------------------------------
section('5. 着色: ipcm → 规格列标红 + 结果不达标')
# ---------------------------------------------------------------------------
ipcm_info = mk(is_passing=False, audio_codec_tag_raw='ipcm')
check('ipcm: 规格列标红',
      _cell_fg(ipcm_info, 'spec') == FG_FAIL,
      f"got={_cell_fg(ipcm_info, 'spec')!r}")
check('ipcm: title 列标红',
      _cell_fg(ipcm_info, 'title') == FG_FAIL,
      f"got={_cell_fg(ipcm_info, 'title')!r}")
check('ipcm: result 列标红',
      _cell_fg(ipcm_info, 'result') == FG_FAIL,
      f"got={_cell_fg(ipcm_info, 'result')!r}")
check('ipcm: 码率达标 → bitrate 列**不**标红',
      _cell_fg(ipcm_info, 'bitrate') is None,
      f"got={_cell_fg(ipcm_info, 'bitrate')!r}")
check('ipcm: 采样率达标 → audio_sample_rate 列**不**标红',
      _cell_fg(ipcm_info, 'audio_sample_rate') is None,
      f"got={_cell_fg(ipcm_info, 'audio_sample_rate')!r}")

# --- 表格里真的红 / 真的写着「不达标」---
_m = VideoTableModel(VIDEO_COLUMNS)
_m.append_result(ipcm_info)
_app.processEvents()
_fg = _m.data(_m.index(0, col_of('spec')), Qt.ForegroundRole)
check('表格: 规格格的前景色是红的',
      _fg is not None and _fg.color().name().lower() == '#dc143c',
      f'got={_fg}')
check('表格: 结果格写着「不达标」',
      _m.data(_m.index(0, col_of('result')), Qt.DisplayRole) == '不达标',
      f"got={_m.data(_m.index(0, col_of('result')), Qt.DisplayRole)!r}")

# --- 不是 ipcm 的行, 规格列不标红 ---
_ok = mk(is_passing=False, bitrate_kbps=1000.0, audio_codec_tag_raw='sowt')
check('非 ipcm 的不达标行: 规格列不标红',
      _cell_fg(_ok, 'spec') is None, f"got={_cell_fg(_ok, 'spec')!r}")

# ---------------------------------------------------------------------------
section('6. 列宽: 规格列要装得下 ipcm 那一条')
# ---------------------------------------------------------------------------
total = sum(c.width for c in VIDEO_COLUMNS)
check('列宽总和 = 1382', total == 1382, f'got={total}')

win = MainWindow()
win.show()
_app.processEvents()
cols = sum(win.view.columnWidth(c)
           for c in range(win.view.model().columnCount()))
viewport = win.view.viewport().width()
check('列宽总和 <= 视口宽 (不出横向滚动条)',
      cols <= viewport, f'列宽和={cols} 视口={viewport}')
check('窗口仍是 1440 宽', win.width() == 1440, f'got={win.width()}')
check('横向滚动条的最大值是 0',
      win.view.horizontalScrollBar().maximum() == 0,
      f"got={win.view.horizontalScrollBar().maximum()}")
win.close()

# ---------------------------------------------------------------------------
section('7. 规格列: 常见组合不能被截断')
# ---------------------------------------------------------------------------
# ⚠️ ipcm 的编码名多 4 个字符 → 最长的一条是
# 'matroska / h264 / ipcm_s16le' (实测 182px) —— 160 的预算 150 装不下,
# 会截成 '... / ipcm_s16...' (标签那层就看不清楚了)。
for _container, _codec, _audio, _tag, _want in (
        ('mpegts', 'mpeg2video', 'aac', '', 'mpegts / mpeg2video / aac'),
        ('matroska', 'h264', 'aac', '', 'matroska / h264 / aac'),
        ('matroska', 'h264', 'pcm_s16le', 'ipcm',
         'matroska / h264 / ipcm_s16le'),
        ('mov', 'prores', 'pcm_s16le', 'ipcm', 'mov / prores / ipcm_s16le'),
        ('mp4', 'h264', 'aac', 'mp4a', 'mp4 / h264 / aac')):
    _mx = VideoTableModel(VIDEO_COLUMNS)
    _mx.append_result(mk(container_format=_container, video_codec=_codec,
                          audio_codec=_audio, audio_codec_tag_raw=_tag))
    _app.processEvents()
    _gx = _mx.data(_mx.index(0, col_of('spec')), Qt.DisplayRole)
    check(f'规格列 {_want!r} 不被截断', _gx == _want, f'got={_gx!r}')

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
