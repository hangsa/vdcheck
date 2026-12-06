#!/usr/bin/env python3
"""「人物海报」面板的**参数交互** —— 断言 2026-12-06。

用户提了三件事:

1. 「输出地址」→「**海报地址**」, 并挪到**第二行** (参数行下面)
2. 「每视频最多」→「**出图数**」
3. ⚠️ **参数改了不当即生效** —— 改完要重新点「开始精选」才生效
   (出图数 / 粗筛采样 / 排除字幕 / 排除闭眼 / 裁掉黑边 / 海报地址)

第 3 条最容易做错: 旋钮一转, 预览格跟着变 → 「改一下就少了两张海报」,
看着像出 bug。正确的样子是 **预览区一动不动** (还是上次跑出来的样儿),
同时提示「参数已更改 —— 重新点「开始精选」生效」。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-06-poster-panel-params-assertions.py
"""

import os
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


from PySide6.QtWidgets import QApplication, QLabel, QHBoxLayout  # noqa: E402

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
_dlg = video_qt.SnapshotDialog(_win, [_make_info()], os.path.join(_tmp, 'snap'))
_panel = _dlg._poster_panel

# ---------------------------------------------------------------------------
section('1. 改名 + 布局')
# ---------------------------------------------------------------------------
_labels = []
for _w in _panel.findChildren(QLabel):
    _labels.append(_w.text())
print('    面板上的文字:', _labels)
check('★ 没有「每视频最多」了', '每视频最多' not in _labels,
      f'got={_labels}')
check('★ 有「出图数」', '出图数' in _labels, f'got={_labels}')
check('★ 有「海报地址:」', '海报地址:' in _labels, f'got={_labels}')
check('★ 没有「输出地址:」了', '输出地址:' not in _labels, f'got={_labels}')

# 布局: 「海报地址」在**第二行**, 「出图数」在第一行
_layout = _panel.layout()


def _row_of(text):
    """文字所在的 QHBoxLayout 是第几行 (0 起)。"""
    for _i in range(_layout.count()):
        _item = _layout.itemAt(_i)
        _lay = _item.layout()
        if _lay is None or not isinstance(_lay, QHBoxLayout):
            continue
        for _j in range(_lay.count()):
            _w = _lay.itemAt(_j).widget()
            if isinstance(_w, QLabel) and _w.text() == text:
                return _i
    return -1


_r_out = _row_of('出图数')
_r_addr = _row_of('海报地址:')
print(f'    「出图数」在第 {_r_out} 行, 「海报地址:」在第 {_r_addr} 行')
check('★ 「出图数」在第一行', _r_out == 0, f'got={_r_out}')
check('★ 「海报地址:」在第二行 (参数行下面)', _r_addr == 1, f'got={_r_addr}')
check('★ 海报地址行在参数行**下面**', _r_addr > _r_out,
      f'{_r_addr} vs {_r_out}')

# ---------------------------------------------------------------------------
section('2. 参数改了不当即生效')
# ---------------------------------------------------------------------------
# ⚠️ **先切到「人物海报」模式** —— 状态行只在海报模式下才显示
#    「参数已更改」(在定点截图模式下显示它没意义)
_dlg._on_poster_mode()
_app.processEvents()

# 先造一次「跑完了」的状态: 上次出图数 = 3
_panel._applied = (3, 1.0, True, True, False, _panel.output_edit.text().strip())
_panel._applied_limit = 3
_panel._refresh_slots()
_panel._update_pending_hint()

check('★ 初始没有待生效的改动 (提示是隐藏的)',
      _panel._pending_hint.isHidden(),
      f'visible={not _panel._pending_hint.isHidden()}')
check('★ 初始状态行不是「参数已更改」',
      '参数已更改' not in _dlg.status_label.text(),
      f"got={_dlg.status_label.text()!r}")

_slots_before = len(_panel._preview_labels[0])
check('★ 初始预览格 = 3', _slots_before == 3, f'got={_slots_before}')

# --- 改「出图数」3 → 5 ---
_panel.limit_spin.setValue(5)
_app.processEvents()
check('★ 改出图数 → 提示出现',
      not _panel._pending_hint.isHidden(),
      f'visible={not _panel._pending_hint.isHidden()}')
check('★ 改出图数 → 状态行说「参数已更改」',
      '参数已更改' in _dlg.status_label.text(),
      f"got={_dlg.status_label.text()!r}")
check('★ ★ 改出图数 → **预览格数不动** (还是上次的 3)',
      len(_panel._preview_labels[0]) == 3,
      f'got={len(_panel._preview_labels[0])}')
check('★ 旋钮自己的值是新的 (5)', _panel.limit_spin.value() == 5)

# --- 改回来 → 提示消失 ---
_panel.limit_spin.setValue(3)
_app.processEvents()
check('★ 改回原值 → 提示消失',
      _panel._pending_hint.isHidden(),
      f'visible={not _panel._pending_hint.isHidden()}')
check('★ 改回原值 → 状态行恢复正常',
      '参数已更改' not in _dlg.status_label.text(),
      f"got={_dlg.status_label.text()!r}")

# --- 其他参数也一样 ---
for _name, _setter in (
        ('粗筛采样', lambda: _panel.sample_spin.setValue(2.0)),
        ('排除字幕', lambda: _panel.subtitle_check.setChecked(False)),
        ('排除闭眼', lambda: _panel.closed_eye_check.setChecked(False)),
        ('裁掉黑边', lambda: _panel.blackbar_check.setChecked(True)),
        ('海报地址', lambda: _panel.output_edit.setText('/tmp/别的目录')),
):
    _setter()
    _app.processEvents()
    check(f'★ 改「{_name}」→ 提示出现', not _panel._pending_hint.isHidden(),
          f'visible={not _panel._pending_hint.isHidden()}')
    # 还原
    if _name == '粗筛采样':
        _panel.sample_spin.setValue(1.0)
    elif _name == '排除字幕':
        _panel.subtitle_check.setChecked(True)
    elif _name == '排除闭眼':
        _panel.closed_eye_check.setChecked(True)
    elif _name == '裁掉黑边':
        _panel.blackbar_check.setChecked(False)
    else:
        _panel.output_edit.setText(_panel._applied[5])
    _app.processEvents()
    check(f'★ 还原「{_name}」→ 提示消失', _panel._pending_hint.isHidden(),
          f'visible={not _panel._pending_hint.isHidden()}')

# ---------------------------------------------------------------------------
section('3. 重新点「开始精选」→ 参数生效, 提示消失')
# ---------------------------------------------------------------------------
# 让 worker 立刻失败 (只看面板的状态变化)
import video_poster as vp  # noqa: E402

_real_analyze = vp.analyze_video


def _boom(*a, **kw):
    raise RuntimeError('__stop__')


vp.analyze_video = _boom
try:
    _panel.limit_spin.setValue(5)
    _panel.blackbar_check.setChecked(True)
    _app.processEvents()
    check('★ 改完 → 提示出现', not _panel._pending_hint.isHidden())
    _panel.start(os.path.join(_tmp, 'poster'))
    import time
    _t0 = time.time()
    while time.time() - _t0 < 15:
        _app.processEvents()
        if _panel._state == 'done':
            break
        time.sleep(0.05)
finally:
    vp.analyze_video = _real_analyze

check('★ 跑完了', _panel._state == 'done', f"got={_panel._state}")
check('★ 跑完 → 提示消失 (参数已经生效了)', _panel._pending_hint.isHidden(),
      f'visible={not _panel._pending_hint.isHidden()}')
check('★ 跑完 → 状态行不是「参数已更改」',
      '参数已更改' not in _dlg.status_label.text(),
      f"got={_dlg.status_label.text()!r}")
check('★ 跑完 → 预览格数 = **这次**的出图数 (5)',
      len(_panel._preview_labels[0]) == 5,
      f'got={len(_panel._preview_labels[0])}')

# 再改一次 → 又要提示
_panel.limit_spin.setValue(2)
_app.processEvents()
check('★ 又改了 → 提示又出现', not _panel._pending_hint.isHidden())
check('★ 又改了 → 预览格数**还是 5** (不动)',
      len(_panel._preview_labels[0]) == 5,
      f'got={len(_panel._preview_labels[0])}')

# ---------------------------------------------------------------------------
section('4. 跑的过程中参数是锁住的')
# ---------------------------------------------------------------------------
for _name in ('limit_spin', 'sample_spin', 'subtitle_check',
              'closed_eye_check', 'blackbar_check', 'output_edit',
              'browse_btn'):
    check(f'跑完后 {_name} 恢复可用', getattr(_panel, _name).isEnabled())

# ---------------------------------------------------------------------------
_panel.cancel()
_dlg.close()
_win.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
