#!/usr/bin/env python3
"""「拼接文件夹」勾选项 + 版本号 v1.5.1 —— 断言 2026-12-10。

用户的三条要求:

1. 迁移地址栏的「浏览」按钮**之后**加一个勾选项「拼接文件夹」; 勾上以后
   **移动**时把文件名前面拼上「所属子文件夹名-」(第1集-a.mp4)。
2. 「拼接文件夹」**默认不勾选**。
3. 版本号更新为 **v1.5.1** (窗口标题)。

「所属子文件夹名」= **相对扫描根**的那一段的**最后一级**
(用户 2026-12-10 选的): 扫描根/第1集/a.mp4 → '第1集'; 扫描根/a.mp4 → ''
(根目录下没有子文件夹 → **不改名**)。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-10-prefix-folder-assertions.py
"""

import os
import shutil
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


from PySide6.QtWidgets import (QApplication, QPushButton, QCheckBox,  # noqa: E402
                               QHBoxLayout)

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_qt import MainWindow, checked_dest_for  # noqa: E402
from video_core import VideoInfo, folder_name_for, moved_file_name  # noqa: E402


def mk_info(rel_path, full_path, title='a.mp4', passing=True):
    return VideoInfo(
        rel_path=rel_path, title=title, resolution='1920x1080',
        frame_rate='25.00', bitrate_kbps=40000.0, video_codec='h264',
        audio_codec='aac', audio_channels='2', audio_sample_rate='48.0',
        duration='00:01:00', file_size='1.0 GB', is_passing=passing,
        sample_rate_passing=True, bitrate_std=30000.0, sample_rate_std=48.0,
        full_path=full_path, container_format='mp4',
    )


# ---------------------------------------------------------------------------
section('1. 纯函数: 文件夹名与目标文件名')
# ---------------------------------------------------------------------------
cases = [
    ('./第1集', 'D:\\素材\\第1集\\a.mp4', '第1集', '第1集-a.mp4'),
    ('./剧/第1集', 'D:\\素材\\剧\\第1集\\b.mp4', '第1集', '第1集-b.mp4'),
    ('./', 'D:\\素材\\c.mp4', '', 'c.mp4'),
    ('./../sub', 'D:\\other\\sub\\d.mp4', 'sub', 'sub-d.mp4'),
]
for rel, full, want_folder, want_name in cases:
    info = mk_info(rel, full)
    got_folder = folder_name_for(info)
    check(f"rel={rel!r} → 文件夹名 {want_folder!r}",
          got_folder == want_folder, f'got={got_folder!r}')
    got_name = moved_file_name(info, True)
    check(f"rel={rel!r} → 勾选后的文件名 {want_name!r}",
          got_name == want_name, f'got={got_name!r}')
    got_plain = moved_file_name(info, False)
    check(f"rel={rel!r} → 不勾选时保持原名",
          got_plain == os.path.basename(full.replace('\\', '/')),
          f'got={got_plain!r}')

# 非 PCM / 没有音频 → 不受影响 (纯函数只看标签, 这里只测「没勾选不改名」)
_info = mk_info('./第1集', '/x/第1集/e.mp4')
check('不勾选 → 原名',
      moved_file_name(_info, False) == 'e.mp4',
      f"got={moved_file_name(_info, False)!r}")

# ---------------------------------------------------------------------------
section('2. 界面: 勾选项的位置与默认状态')
# ---------------------------------------------------------------------------
win = MainWindow()
_app.processEvents()

check('窗口里有 prefix_folder_check 这个勾选项',
      hasattr(win, 'prefix_folder_check'), '')
check('勾选项的标题是「拼接文件夹」',
      win.prefix_folder_check.text() == '拼接文件夹',
      f"got={win.prefix_folder_check.text()!r}")
check('**默认不勾选**',
      win.prefix_folder_check.isChecked() is False,
      f"got={win.prefix_folder_check.isChecked()!r}")

# --- 位置: 在「浏览」之后、「移动达标文件」之前 ---
def _row_labels(layout) -> list[str]:
    """把一个布局里的控件按顺序列成标签 (按钮取文字, 勾选项加 CHECK: 前缀)。"""
    out = []
    for j in range(layout.count()):
        w = layout.itemAt(j).widget()
        if isinstance(w, QPushButton):
            out.append(w.text())
        elif isinstance(w, QCheckBox):
            out.append('CHECK:' + w.text())
    return out


_row3_labels = []
# 主窗口的 layout 里只有「中央控件」和「状态栏」两格 → 再往下一层找
# 「迁移地址」那一行 (它是中央控件布局里的一个子布局)。
for _layout in (win.layout().itemAt(0).widget().layout(),):
    for _i in range(_layout.count()):
        _sub = _layout.itemAt(_i).layout()
        if _sub is None:
            continue
        _widgets = [_sub.itemAt(_j).widget() for _j in range(_sub.count())]
        _texts = [w.text() for w in _widgets
                  if w is not None and hasattr(w, 'text')]
        if '迁移地址:' in _texts:
            _row3_labels = _row_labels(_sub)
            break
check('勾选项在「浏览」之后、「移动达标文件」之前',
      _row3_labels == ['浏览', 'CHECK:拼接文件夹', '移动达标文件', '移动全部文件'],
      f'got={_row3_labels!r}')

# ---------------------------------------------------------------------------
section('3. 端到端: 移动时真的改名')
# ---------------------------------------------------------------------------
_src = tempfile.mkdtemp(prefix='vdcheck_pf_src_')
# ⚠️ **必须 chdir 到沙箱里再搬文件** —— `checked_dest_for()` 的路径**无条件**
# 转反斜杠 (Windows 约定, 见产品文档 §6 #3) → 在 macOS 上那是一串带 '\'
# 的**单个文件名**, `os.makedirs` 会在**当前目录**里造出
# '\var\folders\...\checked' 这样的垃圾目录 (qt-main 的断言也是这么沙箱化的)。
_sandbox = tempfile.mkdtemp(prefix='vdcheck_pf_sandbox_')
_cwd = os.getcwd()
os.chdir(_sandbox)
os.makedirs(os.path.join(_src, '第1集'))
os.makedirs(os.path.join(_src, '第2集'))
_files = {}
for _rel, _folder, _name in (('./第1集', '第1集', 'a.mp4'),
                             ('./第2集', '第2集', 'b.mp4'),
                             ('./', '', 'c.mp4')):
    _p = os.path.join(_src, _folder, _name) if _folder else os.path.join(_src, _name)
    open(_p, 'w').close()
    _files[_rel] = _p


def _run_move(checked: bool, use_all: bool = False) -> list[str]:
    """跑一次移动, 返回目标目录里的文件名列表 (排序)。"""
    _dest_parent = tempfile.mkdtemp(prefix='vdcheck_pf_dest_')
    _dest = checked_dest_for(_dest_parent)
    win.dest_edit.setText(_dest)
    win.prefix_folder_check.setChecked(checked)
    win._ask_yes_no = lambda text: True
    win._show_move_result = lambda text: None
    # 重新造一批 (上一次已经搬走了)
    for _rel, _folder, _name in (('./第1集', '第1集', 'a.mp4'),
                                 ('./第2集', '第2集', 'b.mp4'),
                                 ('./', '', 'c.mp4')):
        _p = os.path.join(_src, _folder, _name) if _folder else os.path.join(_src, _name)
        open(_p, 'w').close()
        win._add_result(mk_info(_rel, _p, title=_name))
    if use_all:
        win._move_all_files()
    else:
        win._move_passing_files()
    return sorted(os.listdir(_dest))


got_off = _run_move(False)
check('不勾选 → 保持原名',
      got_off == ['a.mp4', 'b.mp4', 'c.mp4'], f'got={got_off!r}')

got_on = _run_move(True)
check('勾选 → 拼上子文件夹名 (根目录下的文件不改名)',
      got_on == ['c.mp4', '第1集-a.mp4', '第2集-b.mp4'], f'got={got_on!r}')

# 「移动全部文件」走的是同一条路 → 也要改名
got_all = _run_move(True, use_all=True)
check('「移动全部文件」也拼前缀',
      got_all == ['c.mp4', '第1集-a.mp4', '第2集-b.mp4'], f'got={got_all!r}')

# --- 目标目录里已有同名文件 → 仍然走「_1 后缀」的去重逻辑 ---
_dest_parent = tempfile.mkdtemp(prefix='vdcheck_pf_dest2_')
_dest = checked_dest_for(_dest_parent)
os.makedirs(_dest, exist_ok=True)
open(os.path.join(_dest, '第1集-a.mp4'), 'w').close()
win.dest_edit.setText(_dest)
win.prefix_folder_check.setChecked(True)
win._ask_yes_no = lambda text: True
win._show_move_result = lambda text: None
_p = os.path.join(_src, '第1集', 'a.mp4')
open(_p, 'w').close()
win._add_result(mk_info('./第1集', _p, title='a.mp4'))
win._move_passing_files()
_names = sorted(os.listdir(_dest))
check('目标已有同名 → 走「_1 后缀」去重 (不是覆盖)',
      _names == ['第1集-a.mp4', '第1集-a_1.mp4'], f'got={_names!r}')

# ---------------------------------------------------------------------------
section('4. 版本号')
# ---------------------------------------------------------------------------
check('窗口标题是「视频检测v1.5.1」',
      win.windowTitle() == '视频检测v1.5.1', f'got={win.windowTitle()!r}')

win.close()
shutil.rmtree(_src, ignore_errors=True)
os.chdir(_cwd)                      # 回到项目根目录, 再把沙箱删掉
shutil.rmtree(_sandbox, ignore_errors=True)

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
