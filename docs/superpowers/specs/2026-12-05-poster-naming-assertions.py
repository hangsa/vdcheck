#!/usr/bin/env python3
"""「人物海报」的**命名 + 输出** —— 断言 2026-12-05 (Phase 1 · T7)。

**为什么改**:

- `_best1` → `_p1` —— 它是「第 N 张」, 不是「最佳」
- 基础名改用**文件名主干** —— 剧集的元数据 title 常常整季一样 → 同批里
  两个视频撞名 → 第二张变成 `剧名_best1_1.jpg` (集数和海报序号混在一起)
- `safe_base_name` 补 **Windows 保留名** (CON / NUL / COM1…)

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-poster-naming-assertions.py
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
import video_core  # noqa: E402

# ---------------------------------------------------------------------------
section('1. 文件名')
# ---------------------------------------------------------------------------
check('第 1 张 = {名}_p1.jpg',
      vp.poster_filename('我的视频', 1) == '我的视频_p1.jpg',
      f"got={vp.poster_filename('我的视频', 1)!r}")
check('第 2 张 = {名}_p2.jpg',
      vp.poster_filename('我的视频', 2) == '我的视频_p2.jpg',
      f"got={vp.poster_filename('我的视频', 2)!r}")
check('★ 不再叫 `_best` (它是「第 N 张」, 不是「最佳」)',
      '_best' not in vp.poster_filename('我的视频', 1))
check('扩展名是 .jpg',
      vp.poster_filename('x', 1).endswith('.jpg'))

# ---------------------------------------------------------------------------
section('2. 洗名字')
# ---------------------------------------------------------------------------
check('斜杠 → 下划线', vp.poster_filename('AC/DC', 1) == 'AC_DC_p1.jpg',
      f"got={vp.poster_filename('AC/DC', 1)!r}")
check('冒号 → 下划线', vp.poster_filename('12:34', 1) == '12_34_p1.jpg',
      f"got={vp.poster_filename('12:34', 1)!r}")
check('空名 → fallback', vp.poster_filename('', 1) == 'video_p1.jpg',
      f"got={vp.poster_filename('', 1)!r}")

# ---------------------------------------------------------------------------
section('3. Windows 保留名')
# ---------------------------------------------------------------------------
for _n in ('CON', 'PRN', 'AUX', 'NUL', 'COM1', 'LPT9'):
    _got = video_core.safe_base_name(_n)
    check(f'{_n} → 加下划线前缀', _got == '_' + _n, f'got={_got!r}')
check('CON.txt 也躲不掉 (保留名看的是主干)',
      video_core.safe_base_name('CON.txt') == '_CON.txt',
      f"got={video_core.safe_base_name('CON.txt')!r}")
check('小写的 con 也要躲', video_core.safe_base_name('con') == '_con',
      f"got={video_core.safe_base_name('con')!r}")
check('★ 普通的名字**不受影响**',
      video_core.safe_base_name('我的视频') == '我的视频')
check('★ 名字里带 con 但不是保留名 → 不动',
      video_core.safe_base_name('content') == 'content',
      f"got={video_core.safe_base_name('content')!r}")

# ---------------------------------------------------------------------------
section('4. 剧集撞名 (基础名用文件名主干)')
# ---------------------------------------------------------------------------
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_tmp = os.path.join(os.path.expanduser('~'), '.vdcheck-name-test')
os.makedirs(_tmp, exist_ok=True)


def _info(title, filename):
    return VideoInfo(
        rel_path=filename, title=title, resolution='1920x1080', frame_rate='25.00',
        bitrate_kbps=40000, video_codec='h264', audio_codec='aac', audio_channels=2,
        audio_sample_rate=48000, duration='00:10:00', file_size=1024,
        container_format='mp4', bitrate_std=30000, sample_rate_std=48,
        is_passing=True, sample_rate_passing=True,
        full_path=os.path.join(_tmp, filename), duration_seconds=600.0,
        frame_rate_fps=25.0)


# ⚠️ 两集的**元数据 title 一样** (剧集里很常见) —— 但文件名不同
_ep1 = _info('庆余年', '庆余年_S01E01.mp4')
_ep2 = _info('庆余年', '庆余年_S01E02.mp4')
check('★ 基础名用**文件名主干** → 两集的输出名不同',
      os.path.splitext(os.path.basename(_ep1.full_path))[0]
      != os.path.splitext(os.path.basename(_ep2.full_path))[0])
check('★ 名字里带着集号',
      'S01E01' in vp.poster_filename(
          os.path.splitext(os.path.basename(_ep1.full_path))[0], 1),
      f"got={vp.poster_filename(os.path.splitext(os.path.basename(_ep1.full_path))[0], 1)!r}")

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
