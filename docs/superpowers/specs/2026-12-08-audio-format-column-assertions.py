#!/usr/bin/env python3
"""「音频格式」列 —— 断言 2026-12-08。

用户要求: **把音频编码从「规格」列里拆出来**, 放在「规格」列后面, 列名
「音频格式」, 内容是 **当前的音频信息 + codec_tag_string**:

    音频格式 = 'pcm_s16le / ipcm'
    规格     = 'mov / prores'        (原来这一列是 'mov / prores / pcm_s16le')

为什么拆: `codec_name` 与 `codec_tag_string` 是**两个层级** ——
前者是 ffmpeg 解出来的 codec id (含位深: pcm_**s16le**), 后者是容器里
写着的 4CC (MediaInfo 的「编解码器 ID」)。'ipcm' 是 ISO/IEC 23003-5 的
**通用**整数 PCM 标签, 单独看**看不出位深**。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-08-audio-format-column-assertions.py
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
import video_qt  # noqa: E402
from video_qt import VIDEO_COLUMNS, VideoTableModel, MainWindow  # noqa: E402
from video_core import VideoInfo, parse_video_info, codec_tag_display  # noqa: E402


def mk(**kw):
    base = dict(
        rel_path='./', title='a.mov', resolution='1920x1080',
        frame_rate='25.00', bitrate_kbps=40000.0, video_codec='prores',
        audio_codec='pcm_s16le', audio_channels='2', audio_sample_rate='48.0',
        duration='00:01:00', file_size='1.0 GB', is_passing=True,
        sample_rate_passing=True, bitrate_std=30000.0, sample_rate_std=48.0,
        full_path='/x/a.mov', container_format='mov', audio_codec_tag='ipcm',
    )
    base.update(kw)
    return VideoInfo(**base)


def col_of(key):
    for i, c in enumerate(VIDEO_COLUMNS):
        if c.key == key:
            return i
    raise AssertionError(f'VIDEO_COLUMNS 里没有 key={key!r}')


# ---------------------------------------------------------------------------
section('1. 列集合: 「音频格式」在「规格」后面')
# ---------------------------------------------------------------------------
keys = [c.key for c in VIDEO_COLUMNS]
check('13 列 (序号 + 12 数据列)', len(VIDEO_COLUMNS) == 13,
      f'got={len(VIDEO_COLUMNS)}')
check('「音频格式」紧跟在「规格」后面',
      keys.index('audio_format') == keys.index('spec') + 1,
      f"spec@{keys.index('spec')} audio_format@{keys.index('audio_format')}")
check('表头文字是「音频格式」',
      VIDEO_COLUMNS[col_of('audio_format')].header == '音频格式',
      f"got={VIDEO_COLUMNS[col_of('audio_format')].header!r}")
check('「音频格式」不可排序 (跟「规格」一样)',
      not VIDEO_COLUMNS[col_of('audio_format')].sortable, '')
check('「音频格式」居中', VIDEO_COLUMNS[col_of('audio_format')].align == 'center',
      f"got={VIDEO_COLUMNS[col_of('audio_format')].align!r}")
check('「音频格式」在「声道数」前面',
      keys.index('audio_format') < keys.index('audio_channels'), f'got={keys}')

# ---------------------------------------------------------------------------
section('2. 单元格文本: 规格两段 / 音频格式两段')
# ---------------------------------------------------------------------------
m = VideoTableModel(VIDEO_COLUMNS)
m.append_result(mk())
_app.processEvents()

got_spec = m.data(m.index(0, col_of('spec')), Qt.DisplayRole)
check("规格列是 'mov / prores' (音频编码已经拆走了)",
      got_spec == 'mov / prores', f'got={got_spec!r}')
check('规格列里**不含**音频编码',
      'pcm' not in got_spec and 'aac' not in got_spec, f'got={got_spec!r}')

got_af = m.data(m.index(0, col_of('audio_format')), Qt.DisplayRole)
check("音频格式列是 'pcm_s16le / ipcm'",
      got_af == 'pcm_s16le / ipcm', f'got={got_af!r}')
check('音频格式列的分隔符是 " / " (前后都有空格)',
      ' / ' in got_af and '/' not in got_af.replace(' / ', ''), f'got={got_af!r}')

# --- 各种缺数据的情况 ---
cases = [
    ('mkv: 有编码没标签', mk(audio_codec='aac', audio_codec_tag='N/A'),
     'aac / N/A'),
    ('没有音频流: 两段都缺',
     mk(audio_codec='N/A', audio_codec_tag='N/A'), 'N/A'),
    ('标签有但 codec 解不出来',
     mk(audio_codec='N/A', audio_codec_tag='ipcm'), 'N/A / ipcm'),
    ('mp4/aac', mk(audio_codec='aac', audio_codec_tag='mp4a'),
     'aac / mp4a'),
]
mm = VideoTableModel(VIDEO_COLUMNS)
for _label, info, _want in cases:
    mm.append_result(info)
_app.processEvents()
for r, (label, _info, want) in enumerate(cases):
    got = mm.data(mm.index(r, col_of('audio_format')), Qt.DisplayRole)
    check(f'{label} → {want!r}', got == want, f'got={got!r}')

# ---------------------------------------------------------------------------
section('3. tooltip: 截断时给完整值')
# ---------------------------------------------------------------------------
mt = VideoTableModel(VIDEO_COLUMNS)
long_info = mk(audio_codec='pcm_s16le', audio_codec_tag='ipcm')
mt.append_result(long_info)
_app.processEvents()
col = col_of('audio_format')
full = mt._full_text(col, long_info)
tip = mt.data(mt.index(0, col), Qt.ToolTipRole)
check('短文本不给 tooltip', tip is None, f'got={tip!r}')
check('完整值就是 ' + repr(full), full == 'pcm_s16le / ipcm', f'got={full!r}')

# ---------------------------------------------------------------------------
section('4. parse_video_info: 读 codec_tag_string')
# ---------------------------------------------------------------------------
# 造一份最小的 ffprobe JSON (只要 parse_video_info 用得到的字段)
def _probe(streams, fmt=None):
    return {'streams': streams, 'format': fmt or {}}


_video = {'codec_type': 'video', 'codec_name': 'prores', 'width': 1920,
          'height': 1080, 'r_frame_rate': '25/1'}
_audio = {'codec_type': 'audio', 'codec_name': 'pcm_s16le', 'channels': 2,
          'sample_rate': '48000', 'codec_tag_string': 'ipcm'}

vi = parse_video_info(_probe([_video, _audio]), '/x/a.mov', '/x',
                      30000.0, 48.0)
check('codec_tag_string 被读进来',
      vi.audio_codec_tag == 'ipcm', f'got={vi.audio_codec_tag!r}')
check('audio_codec 仍然是 codec_name',
      vi.audio_codec == 'pcm_s16le', f'got={vi.audio_codec!r}')

# Matroska: ffprobe 报零 FourCC '[0][0][0][0]' → 归一成 'N/A'
vi_mkv = parse_video_info(
    _probe([_video, dict(_audio, codec_tag_string='[0][0][0][0]')]),
    '/x/a.mkv', '/x', 30000.0, 48.0)
check("Matroska 的 '[0][0][0][0]' 归一成 'N/A'",
      vi_mkv.audio_codec_tag == 'N/A', f'got={vi_mkv.audio_codec_tag!r}')

# MPEG-TS: tag **不是 FourCC**, 是 PMT 的 stream_type → ffprobe 打成
# '[15][0][0][0]' (0x0F = 15 = ADTS AAC)。MediaInfo 的写法是 '15-2'
# (stream_type + AAC 的 AOT=LC)。⚠️ ffprobe 的 JSON 里 codec_tag 是
# **十六进制字符串** '0x000f', 不是整数。
vi_ts = parse_video_info(
    _probe([_video, {'codec_type': 'audio', 'codec_name': 'aac',
                     'channels': 2, 'sample_rate': '48000',
                     'profile': 'LC', 'codec_tag': '0x000f',
                     'codec_tag_string': '[15][0][0][0]'}],
           {'format_name': 'mpegts'}),
    '/x/a.ts', '/x', 30000.0, 48.0)
check("MPEG-TS 的 '[15][0][0][0]' → '15-2' (MediaInfo 的写法)",
      vi_ts.audio_codec_tag == '15-2', f'got={vi_ts.audio_codec_tag!r}')

# ---------------------------------------------------------------------------
section('4b. 纯函数 codec_tag_display')
# ---------------------------------------------------------------------------
cases = [
    ('真的 FourCC 原样', ('0x6970636d', 'ipcm', 'pcm_s16le', '', False),
     'ipcm'),
    ('MPEG-TS 的 ADTS AAC', ('0x000f', '[15][0][0][0]', 'aac', 'LC', True),
     '15-2'),
    ('MPEG-TS 的 HE-AAC (AOT=5)', ('0x000f', '[15][0][0][0]', 'aac',
                                  'HE-AAC', True), '15-5'),
    ('MPEG-TS 的非 AAC (不接 AOT)', ('0x0003', '[3][0][0][0]', 'mp3', '',
                                     True), '3'),
    ('数字 tag 但不是 TS → 十进制', ('0x000f', '[15][0][0][0]', 'aac', 'LC',
                                    False), '15'),
    ('零 FourCC → 没有标签', (0, '[0][0][0][0]', 'aac', 'LC', False), 'N/A'),
    ('空串 → 没有标签', (None, '', 'aac', 'LC', False), 'N/A'),
    ('没有 codec_tag 键 → 没有标签', (None, None, 'aac', 'LC', False), 'N/A'),
]
for label, args, want in cases:
    got = codec_tag_display(*args)
    check(f'{label} → {want!r}', got == want, f'got={got!r}')

# 没有 codec_tag_string 这个键 → 'N/A'
vi_none = parse_video_info(
    _probe([_video, {k: v for k, v in _audio.items()
                     if k != 'codec_tag_string'}]),
    '/x/a.mov', '/x', 30000.0, 48.0)
check('缺 codec_tag_string → \'N/A\'',
      vi_none.audio_codec_tag == 'N/A', f'got={vi_none.audio_codec_tag!r}')

# 没有音频流 → 'N/A'
vi_noaudio = parse_video_info(_probe([_video]), '/x/a.mov', '/x',
                              30000.0, 48.0)
check('没有音频流 → 标签是 \'N/A\'',
      vi_noaudio.audio_codec_tag == 'N/A', f'got={vi_noaudio.audio_codec_tag!r}')
check('没有音频流 → 音频编码是 \'N/A\'',
      vi_noaudio.audio_codec == 'N/A', f'got={vi_noaudio.audio_codec!r}')

# ---------------------------------------------------------------------------
section('5. 列宽: 加了列也不能出横向滚动条')
# ---------------------------------------------------------------------------
total = sum(c.width for c in VIDEO_COLUMNS)
check('列宽总和 = 1417', total == 1417, f'got={total}')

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
section('5b. 规格列 / 音频格式列: 常见组合不能被截断')
# ---------------------------------------------------------------------------
# ⚠️ 2026-12-08 的回归: 拆列时把规格列压到 120 (预算 110) → MPEG-TS 的
# 'mpegts / mpeg2video' (135px) 被截成 'mpegts / mpeg...' —— 那是广播录的
# 常见文件, 不能截 (拆列之前这一列 160 宽, 显示得下)。
for _container, _codec in (('mpegts', 'mpeg2video'), ('matroska', 'h264'),
                           ('matroska', 'prores_ks'), ('mov', 'prores'),
                           ('mp4', 'h264')):
    _m = VideoTableModel(VIDEO_COLUMNS)
    _m.append_result(mk(container_format=_container, video_codec=_codec,
                         audio_codec='aac', audio_codec_tag='mp4a'))
    _app.processEvents()
    _got = _m.data(_m.index(0, col_of('spec')), Qt.DisplayRole)
    _want = f'{_container} / {_codec}'
    check(f'规格列 {_want!r} 不被截断', _got == _want, f'got={_got!r}')

_m2 = VideoTableModel(VIDEO_COLUMNS)
_m2.append_result(mk(audio_codec='pcm_s16le', audio_codec_tag='ipcm'))
_app.processEvents()
_got2 = _m2.data(_m2.index(0, col_of('audio_format')), Qt.DisplayRole)
check("音频格式列 'pcm_s16le / ipcm' 不被截断",
      _got2 == 'pcm_s16le / ipcm', f'got={_got2!r}')

# ---------------------------------------------------------------------------
section('6. 着色: 不达标行只有「出问题的那几列」标红')
# ---------------------------------------------------------------------------
from video_core import _cell_fg, FG_FAIL  # noqa: E402
failing = mk(is_passing=False, bitrate_kbps=1000.0,
             audio_codec_tag='ipcm')
check('不达标行: 音频格式列不标红 (没有 ipcm 标签时)',
      _cell_fg(failing, 'audio_format') is None,
      f"got={_cell_fg(failing, 'audio_format')!r}")
check('不达标行: 规格列也不标红',
      _cell_fg(failing, 'spec') is None,
      f"got={_cell_fg(failing, 'spec')!r}")
check('不达标行: title 列标红 (对照组)',
      _cell_fg(failing, 'title') == FG_FAIL,
      f"got={_cell_fg(failing, 'title')!r}")

# ---------------------------------------------------------------------------
section('7. ipcm → 音频格式列标红 + 结果不达标 (2026-12-08 用户要求)')
# ---------------------------------------------------------------------------
# 规则: 音频的**原始** codec_tag_string 是 'ipcm' (ISO/IEC 23003-5 的通用
# 整数 PCM 标签 = 未压缩音轨) → ①「音频格式」列标红 ②结果判不达标。
# ⚠️ 判据用**原始值** —— TS 上原始值是 '[15][0][0][0]', 加工后是 '15-2',
# **不**算 ipcm。

# --- _cell_fg: 只有「出问题的那一列」红, 其余保持默认色 ---
ipcm_info = mk(is_passing=False, bitrate_kbps=40000.0,
                audio_codec='pcm_s16le', audio_codec_tag='ipcm',
                audio_codec_tag_raw='ipcm')
check('ipcm: 音频格式列标红',
      _cell_fg(ipcm_info, 'audio_format') == FG_FAIL,
      f"got={_cell_fg(ipcm_info, 'audio_format')!r}")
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
check('ipcm: 规格列不标红',
      _cell_fg(ipcm_info, 'spec') is None,
      f"got={_cell_fg(ipcm_info, 'spec')!r}")

# --- 表格里真的红 / 真的写着「不达标」---
_mi = VideoTableModel(VIDEO_COLUMNS)
_mi.append_result(ipcm_info)
_app.processEvents()
_fg = _mi.data(_mi.index(0, col_of('audio_format')), Qt.ForegroundRole)
check('表格: 音频格式格的前景色是红的',
      _fg is not None and _fg.color().name().lower() == '#dc143c',
      f'got={_fg}')
check('表格: 结果格写着「不达标」',
      _mi.data(_mi.index(0, col_of('result')), Qt.DisplayRole) == '不达标',
      f"got={_mi.data(_mi.index(0, col_of('result')), Qt.DisplayRole)!r}")

# --- parse_video_info: 码率/采样率都达标, 只因为 ipcm 就不达标 ---
# ⚠️ 视频流必须带 bit_rate (否则码率 0, 到不了 ipcm 那条判据)。
_video_ok = dict(_video, bit_rate='40000000')
_vi_ipcm = parse_video_info(
    _probe([_video_ok, {'codec_type': 'audio', 'codec_name': 'pcm_s16le',
                        'channels': 2, 'sample_rate': '48000',
                        'codec_tag': '0x6970636d', 'codec_tag_string': 'ipcm'}],
           {'format_name': 'mov,mp4,m4a'}),
    '/x/a.mov', '/x', 30000.0, 48.0)
check('ipcm: 即使码率/采样率都达标, is_passing 也是 False',
      _vi_ipcm.is_passing is False, f'got={_vi_ipcm.is_passing!r}')
check('ipcm: 原始标签存下来了',
      _vi_ipcm.audio_codec_tag_raw == 'ipcm',
      f'got={_vi_ipcm.audio_codec_tag_raw!r}')
check('ipcm: 显示用的标签是 "ipcm" (真的 FourCC → 原样)',
      _vi_ipcm.audio_codec_tag == 'ipcm', f'got={_vi_ipcm.audio_codec_tag!r}')

# --- 对照: 不是 ipcm 的标签不受影响 ---
# ⚠️ 视频流**必须带 bit_rate**, 否则码率是 0 → 压根到不了 ipcm 那条判据。
_video_ok = dict(_video, bit_rate='40000000')
for _tag in ('sowt', 'mp4a', '[15][0][0][0]'):
    _v = parse_video_info(
        _probe([_video_ok, {'codec_type': 'audio', 'codec_name': 'aac',
                            'channels': 2, 'sample_rate': '48000',
                            'codec_tag': '0x000f' if '[' in _tag else '0x6970636d',
                            'codec_tag_string': _tag}],
               {'format_name': 'mpegts'}),
        '/x/a.ts', '/x', 30000.0, 48.0)
    check(f'标签 {_tag!r} 不算 ipcm → 达标',
          _v.is_passing is True, f'got={_v.is_passing!r}')

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
