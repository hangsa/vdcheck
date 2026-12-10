#!/usr/bin/env python3
"""拖**文件夹**添加 —— 断言 2026-12-10。

用户的要求:

1. 支持拖**文件夹**添加; 拖文件夹 = 收集那个文件夹下面的文件。
2. 拖文件夹后**自动勾上「子文件夹」**。
3. 拖文件夹后, 「文件路径」显示**那个文件夹的当前文件夹** (它的父目录)。

用户选定的两个细节 (2026-12-10 问过):
- **递归** —— 收那个文件夹**自己**的子文件夹里的文件。
- 相对路径**锚在父目录** (= 路径框里那个) → 标题显示 './第1集/a.mp4',
  「拼接文件夹」改名得到 '第1集-a.mp4'。

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-10-drop-folder-assertions.py
"""

import os
import sys
import tempfile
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


from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402

qt_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_qt import MainWindow  # noqa: E402
from video_core import format_title, moved_file_name  # noqa: E402


def fake_ffprobe_json() -> dict:
    """一段合法的 ffprobe JSON (不真的调 ffprobe)。"""
    return {
        'streams': [
            {'codec_type': 'video', 'codec_name': 'h264',
             'width': 1920, 'height': 1080, 'r_frame_rate': '30/1',
             'bit_rate': '32000000'},
            {'codec_type': 'audio', 'codec_name': 'aac',
             'channels': 2, 'sample_rate': '48000'},
        ],
        'format': {'duration': '120.0', 'size': '100000000',
                   'format_name': 'mp4'},
    }


def wait_scan(win, timeout: float = 15.0) -> bool:
    end = time.time() + timeout
    while win.scanning and time.time() < end:
        qt_app.processEvents()
        time.sleep(0.005)
    qt_app.processEvents()
    return not win.scanning


def make_tree(root: str) -> dict:
    """root/第1集/a.mp4, root/第1集/正片/b.mp4, root/第2集/c.mp4, root/说明.txt"""
    made = {}
    for rel in ('第1集/a.mp4', '第1集/正片/b.mp4', '第2集/c.mp4'):
        p = os.path.join(root, *rel.split('/'))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, 'w').close()
        made[rel] = p
    txt = os.path.join(root, '说明.txt')
    open(txt, 'w').close()
    made['说明.txt'] = txt
    return made


_root = tempfile.mkdtemp(prefix='vdcheck_dropdir_root_')
_files = make_tree(_root)
_dir1 = os.path.join(_root, '第1集')
_dir2 = os.path.join(_root, '第2集')

real_run_ffprobe = video_qt.run_ffprobe
video_qt.run_ffprobe = lambda path: fake_ffprobe_json()

try:
    # -----------------------------------------------------------------------
    section('1. 拖文件夹: 路径框 / 勾选框 / 收集到的文件')
    # -----------------------------------------------------------------------
    win = MainWindow()
    win._on_file_drop([_dir1])
    check('扫完了', wait_scan(win))

    check('路径框 = 那个文件夹的**当前文件夹** (它的父目录)',
          win.path_edit.text().strip() == _root,
          f"got={win.path_edit.text()!r} want={_root!r}")
    check('「子文件夹」**自动勾上**',
          win.recursive_check.isChecked() is True,
          f"got={win.recursive_check.isChecked()!r}")
    check('收集到的是**递归**的文件 (含它自己的子文件夹)',
          sorted(win._selected_files or [])
          == sorted([_files['第1集/a.mp4'], _files['第1集/正片/b.mp4']]),
          f'got={win._selected_files!r}')
    check('非视频文件 (说明.txt) 不算',
          _files['说明.txt'] not in (win._selected_files or []), '')
    check('第2集**没有**被收进来 (只拖了第1集)',
          _files['第2集/c.mp4'] not in (win._selected_files or []), '')
    check('相对路径的锚点 = 路径框里那个目录',
          win._selected_base == _root, f"got={win._selected_base!r}")

    # -----------------------------------------------------------------------
    section('2. 表格里的标题: 锚在父目录 → ./第1集/a.mp4')
    # -----------------------------------------------------------------------
    titles = [win.model.data(win.model.index(r, 1), Qt.DisplayRole)
              for r in range(win.model.rowCount())]
    # ⚠️ 标题用的是**去扩展名**的文件名 (ffprobe 没有 title 标签时的回退,
    # 见 format_title / 产品文档 §5) → './第1集/a' 而不是 './第1集/a.mp4'
    check('标题带上了子文件夹 (./第1集/...)',
          sorted(titles) == sorted(['./第1集/a', './第1集/正片/b']),
          f'got={titles!r}')

    # --- 「拼接文件夹」改名也要拿到 '第1集-' 前缀 ---
    infos = win.model.sorted_rows
    renamed = sorted(moved_file_name(i, True) for i in infos)
    check('「拼接文件夹」改名拿到前缀 (第1集-a.mp4 / 正片-b.mp4)',
          renamed == sorted(['第1集-a.mp4', '正片-b.mp4']),
          f'got={renamed!r}')

    # -----------------------------------------------------------------------
    section('3. 拖文件: 老行为不变 (路径框 = 文件所在目录, 不动勾选框)')
    # -----------------------------------------------------------------------
    win2 = MainWindow()
    win2.recursive_check.setChecked(False)
    win2._on_file_drop([_files['第2集/c.mp4']])
    check('扫完了', wait_scan(win2))
    check('路径框 = 拖入文件的所在目录',
          win2.path_edit.text().strip() == os.path.join(_root, '第2集'),
          f"got={win2.path_edit.text()!r}")
    check('拖文件**不**自动勾「子文件夹」',
          win2.recursive_check.isChecked() is False,
          f"got={win2.recursive_check.isChecked()!r}")
    check('锚点 = 那个目录',
          win2._selected_base == os.path.join(_root, '第2集'),
          f"got={win2._selected_base!r}")
    titles2 = [win2.model.data(win2.model.index(r, 1), Qt.DisplayRole)
               for r in range(win2.model.rowCount())]
    check('拖文件的标题还是 ./c (老行为)',
          titles2 == ['./c'], f'got={titles2!r}')

    # -----------------------------------------------------------------------
    section('4. 拖多个文件夹 / 文件夹+文件混着拖')
    # -----------------------------------------------------------------------
    win3 = MainWindow()
    win3._on_file_drop([_dir1, _dir2])
    check('扫完了', wait_scan(win3))
    check('两个文件夹的文件都收了',
          sorted(win3._selected_files or [])
          == sorted([_files['第1集/a.mp4'], _files['第1集/正片/b.mp4'],
                     _files['第2集/c.mp4']]),
          f'got={win3._selected_files!r}')
    check('路径框 = 第一个文件夹的父目录',
          win3.path_edit.text().strip() == _root,
          f"got={win3.path_edit.text()!r}")

    win4 = MainWindow()
    win4._on_file_drop([_dir2, _files['第1集/a.mp4']])
    check('文件夹 + 文件混着拖 → 扫完了', wait_scan(win4))
    check('文件夹和文件的内容都收了',
          sorted(win4._selected_files or [])
          == sorted([_files['第1集/a.mp4'], _files['第2集/c.mp4']]),
          f'got={win4._selected_files!r}')
    check('混着拖时路径框 = 文件夹的父目录',
          win4.path_edit.text().strip() == _root,
          f"got={win4.path_edit.text()!r}")

    # -----------------------------------------------------------------------
    section('5. 拖一个没有视频的文件夹')
    # -----------------------------------------------------------------------
    _empty = tempfile.mkdtemp(prefix='vdcheck_dropdir_empty_')
    open(os.path.join(_empty, 'readme.txt'), 'w').close()
    win5 = MainWindow()
    msgs: list[str] = []
    win5._show_info = lambda text: msgs.append(text)
    win5._on_file_drop([_empty])
    check('提示「没有找到视频文件。」',
          msgs == ['没有找到视频文件。'], f'got={msgs!r}')
    check('没有开始扫描', win5.scanning is False, '')

    # -----------------------------------------------------------------------
    section('6. 拖完之后手动改路径 → 锚点跟着清 (老行为不变)')
    # -----------------------------------------------------------------------
    win6 = MainWindow()
    win6._on_file_drop([_dir1])
    wait_scan(win6)
    win6.path_edit.setText('/tmp/别的目录')     # 模拟用户手动输入
    check('改路径后 _selected_files 被丢弃',
          win6._selected_files is None, f"got={win6._selected_files!r}")
    check('改路径后锚点也清掉',
          win6._selected_base == '', f"got={win6._selected_base!r}")
    kind, payload = win6._scan_target('/tmp/别的目录')
    check('扫描目标回到「整个目录」',
          kind == 'dir', f'kind={kind!r} payload={payload!r}')

    # -----------------------------------------------------------------------
    section('7. 「清除记录」→ 回到目录扫描 (老行为不变)')
    # -----------------------------------------------------------------------
    win7 = MainWindow()
    win7._on_file_drop([_dir1])
    wait_scan(win7)
    win7._clear_records()
    check('清除记录后 _selected_files 清空',
          win7._selected_files is None, f"got={win7._selected_files!r}")
    check('清除记录后锚点也清空',
          win7._selected_base == '', f"got={win7._selected_base!r}")
    kind, payload = win7._scan_target(win7.path_edit.text().strip())
    check('扫描目标是路径框里的目录',
          kind == 'dir', f'kind={kind!r} payload={payload!r}')

    for w in (win, win2, win3, win4, win5, win6, win7):
        w.close()
finally:
    video_qt.run_ffprobe = real_run_ffprobe

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
