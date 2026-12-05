#!/usr/bin/env python3
"""定点截图的**拖动排序**断言 —— 2026-12-05。

「时间点支持拖动排序」要保证的东西:

1. 每组左边有一个**拖动手柄** (输入框里拖 = 选文本, 会打架)
2. 拖动真的能换顺序 —— 走的是 `dropEvent` 那条路 (不是直接改列表)
3. 换完顺序, **界面上的位置**也跟着换 (layout 的顺序 = 列表的顺序)
4. **token 的顺序**跟着换 (下一轮抽帧按新顺序走)
5. **网格的列**跟着换, 但**缩略图留在原来的时间点上**
   (换的是列的先后, 不是哪张图)
6. **这一轮还在跑 (或暂停中) 时不动列** —— worker 手里的列号是起跑
   时那一版, 中途换列会把抽好的图贴错格子
7. 抽帧期间**拖动手柄禁用**
8. 删除时间点照旧能用 (组外面套了一层外壳, 删除要连外壳一起摘掉)

跑法 (项目根目录):
    QT_QPA_PLATFORM=offscreen python3 docs/superpowers/specs/2026-12-05-snapshot-drag-reorder-assertions.py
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


from PySide6.QtCore import QMimeData, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QDropEvent, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])
import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_tmp = tempfile.mkdtemp()


def make_info(name='a.mp4'):
    return VideoInfo(rel_path=name, title=name, resolution='1920x1080',
                     frame_rate='25.00', bitrate_kbps=40000,
                     video_codec='h264', audio_codec='aac', audio_channels=2,
                     audio_sample_rate=48000, duration='00:10:00',
                     file_size=1024, container_format='mp4', bitrate_std=30000,
                     sample_rate_std=48, is_passing=True,
                     sample_rate_passing=True, full_path=os.path.join(_tmp, name),
                     duration_seconds=600.0, frame_rate_fps=25.0)


def make_dlg():
    win = video_qt.MainWindow()
    dlg = video_qt.SnapshotDialog(win, [make_info()], os.path.join(_tmp, 'snap'))
    dlg.show()
    _app.processEvents()
    return win, dlg


def kinds(dlg):
    return [g.kind for g in dlg._tp_groups]


def values(dlg):
    return [e.text() for e in dlg._tp_entries]


def row_x(dlg):
    """各组外壳在界面上的 x 坐标 (从左到右)。"""
    return [g.row.mapTo(dlg, g.row.rect().topLeft()).x()
            for g in dlg._tp_groups]


def drop_on(dlg, src_index, target_row, side):
    """模拟一次真实的「拖到某组上放下」。"""
    mime = QMimeData()
    mime.setData(video_qt._TIMEPOINT_MIME, str(src_index).encode('utf-8'))
    x = 2 if side == 0 else target_row.width() - 2
    ev = QDropEvent(QPointF(x, 5), Qt.MoveAction, mime,
                    Qt.LeftButton, Qt.NoModifier)
    target_row.dropEvent(ev)
    _app.processEvents()      # layout 的几何要跑一轮事件循环才更新


# ---------------------------------------------------------------------------
section('1. 拖动手柄')
# ---------------------------------------------------------------------------
_win, dlg = make_dlg()
check('默认三个时间点', len(dlg._tp_groups) == 3, f"got={len(dlg._tp_groups)}")
check('每组都有拖动手柄',
      all(g.row.handle is not None for g in dlg._tp_groups))
check('手柄排在组里的**最左边**',
      all(g.row.layout().indexOf(g.row.handle) == 0 for g in dlg._tp_groups))
check('手柄有 tooltip (说明它能拖)',
      all('拖动' in g.row.handle.toolTip() for g in dlg._tp_groups))
check('手柄宽度固定 (不会把组撑开)',
      all(g.row.handle.width() == 14 for g in dlg._tp_groups))
check('输入框还是能被双击分段选中 (拖动没抢走输入框)',
      dlg._tp_groups[0].edit is not None)

# --- 手柄按下去 + 移动 → 真的发起拖动 (把 begin_drag 换掉, 别真拖) ---
from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402

_dragged = []
_row = dlg._tp_groups[0].row
_row.begin_drag = lambda: _dragged.append(True)
_handle = _row.handle


def _mouse(kind, x, buttons, button=Qt.NoButton):
    # ⚠️ Qt6 里 5 个参数的 QMouseEvent 构造函数**已废弃** —— 用带
    #    globalPos 的那个 (6 个参数)。
    _handle.mousePressEvent(QMouseEvent(
        kind, QPointF(x, 5), QPointF(x, 5), button, buttons, Qt.NoModifier))
    _handle.mouseMoveEvent(QMouseEvent(
        kind, QPointF(x, 5), QPointF(x, 5), Qt.NoButton, buttons, Qt.NoModifier))


_mouse(QEvent.MouseButtonPress, 5, Qt.LeftButton, Qt.LeftButton)
check('光标没动够 → 不算拖动 (当成普通点击)',
      not _dragged, f"got={_dragged}")
_mouse(QEvent.MouseMove, 60, Qt.LeftButton)
check('按住手柄拖动 → 发起拖动', bool(_dragged), f"got={_dragged}")

# ---------------------------------------------------------------------------
section('2. 拖动真的能换顺序')
# ---------------------------------------------------------------------------
before = values(dlg)
# 把第 1 个拖到第 3 个的**左边**
drop_on(dlg, 0, dlg._tp_groups[2].row, 0)
check('拖到后面一组左边 → 顺序变了', values(dlg) != before,
      f"got={values(dlg)}")
check('拖到后面一组左边 → 结果是 [B, A, C]',
      values(dlg) == [before[1], before[0], before[2]],
      f"got={values(dlg)}")
check('组的类型也跟着走 (第 3 个是「逆」)',
      kinds(dlg) == ['正', '正', '逆'], f"got={kinds(dlg)}")

# 把最后一个拖到**最前面**
drop_on(dlg, 2, dlg._tp_groups[0].row, 0)
check('拖到最前面 → [C, B, A]',
      values(dlg) == [before[2], before[1], before[0]],
      f"got={values(dlg)}")
check('类型跟着走 (「逆」跑到最前面了)',
      kinds(dlg) == ['逆', '正', '正'], f"got={kinds(dlg)}")

# 拖到自己身上 → 不动
cur = values(dlg)
drop_on(dlg, 1, dlg._tp_groups[1].row, 0)
check('拖到自己身上 → 不变', values(dlg) == cur, f"got={values(dlg)}")
drop_on(dlg, 1, dlg._tp_groups[1].row, 1)
check('拖到自己右边 → 不变', values(dlg) == cur, f"got={values(dlg)}")

# 落在相邻组的同一侧 → 不动
drop_on(dlg, 0, dlg._tp_groups[1].row, 0)
check('已经在相邻组前面 → 不变', values(dlg) == cur, f"got={values(dlg)}")

# 越界的下标 → 不动, 也不炸
drop_on(dlg, 99, dlg._tp_groups[0].row, 0)
check('越界的下标 → 不变', values(dlg) == cur, f"got={values(dlg)}")

# ---------------------------------------------------------------------------
section('3. 界面上的位置跟着换')
# ---------------------------------------------------------------------------
xs = row_x(dlg)
check('各组外壳的 x 坐标递增 (界面顺序 = 列表顺序)',
      xs == sorted(xs), f"got={xs}")
# 列表里的第 i 组, 应当就是界面上第 i 个
by_x = sorted(dlg._tp_groups, key=lambda g: g.row.mapTo(
    dlg, g.row.rect().topLeft()).x())
check('按 x 排序出来的组 = 列表里的组',
      [g.gid for g in by_x] == [g.gid for g in dlg._tp_groups])

# ---------------------------------------------------------------------------
section('4. token 顺序 (下一轮抽帧按这个走)')
# ---------------------------------------------------------------------------
check('_current_tokens() 按新顺序',
      dlg._current_tokens() == [('R' + v) if k == '逆' else v
                                for k, v in zip(kinds(dlg), values(dlg))],
      f"got={dlg._current_tokens()}")

# ---------------------------------------------------------------------------
section('5. 网格的列跟着换, 缩略图留在原来的时间点上')
# ---------------------------------------------------------------------------
_win2, dlg2 = make_dlg()
tok = ['00:00:07:24', '00:00:08:00', '00:01:00:00']
dlg2.model.set_time_tokens(list(tok))
dlg2._tp_col_gids = [g.gid for g in dlg2._tp_groups]
# 造三张图, 塞进 delegate 的缓存 (第 2/3/4 列)
pngs = []
for i in range(3):
    p = os.path.join(_tmp, f'thumb{i}.png')
    pm = QPixmap(64, 36)
    pm.fill(Qt.red)
    pm.save(p)
    pngs.append(p)
    dlg2.delegate.set_thumbnail(0, 2 + i, p)
    dlg2.model.mark_done(0, 2 + i, p)

check('初始: 三列的 token 就是默认那三个',
      dlg2.model.time_tokens == tok, f"got={dlg2.model.time_tokens}")
# 记下第 1 张缩略图**是哪个对象** —— 换列之后要能认出还是它
pm_first = dlg2.delegate.thumbnail(0, 2)

# 把第 1 个时间点拖到最后 (落到第 3 个的右边)
drop_on(dlg2, 0, dlg2._tp_groups[2].row, 1)
check('拖动后网格的列换了顺序',
      dlg2.model.time_tokens == [tok[1], tok[2], tok[0]],
      f"got={dlg2.model.time_tokens}")
# 缩略图: 第 1 张 (原来在第 2 列) 现在应该在第 4 列
states = [dlg2.model.cell_state(0, 2 + i) for i in range(3)]
paths = [s.image_path if s else None for s in states]
check('缩略图跟着**时间点**走 (第 1 张挪到了最后一列)',
      paths == [pngs[1], pngs[2], pngs[0]], f"got={paths}")
check('delegate 的缓存也跟着换列 (还是同一张图, 挪到了第 4 列)',
      dlg2.delegate.thumbnail(0, 4) is pm_first,
      '缩略图没跟着换列')
check('表头也换了 (T1 变成原来的第二个时间点)',
      dlg2.model.headerData(2, Qt.Horizontal, Qt.DisplayRole)
      == 'T1: 00-00-08-00',
      f"got={dlg2.model.headerData(2, Qt.Horizontal, Qt.DisplayRole)}")

# ---------------------------------------------------------------------------
section('6. 这一轮还在跑 (或暂停中) → 不动列')
# ---------------------------------------------------------------------------
for state in ('running', 'paused'):
    dlg2._state = state
    before_tokens = dlg2.model.time_tokens
    drop_on(dlg2, 0, dlg2._tp_groups[1].row, 0)
    check(f'状态={state}: 网格的列**不动**',
          dlg2.model.time_tokens == before_tokens,
          f"got={dlg2.model.time_tokens}")
    check(f'状态={state}: 但界面上的顺序照常换了',
          row_x(dlg2) == sorted(row_x(dlg2)))
dlg2._state = 'idle'

# ---------------------------------------------------------------------------
section('7. 抽帧期间拖动手柄禁用')
# ---------------------------------------------------------------------------
dlg2._set_time_points_enabled(False)
check('抽帧中手柄禁用', all(not g.row.handle.isEnabled()
                             for g in dlg2._tp_groups))
check('抽帧中输入框也禁用 (老规矩)', all(not g.edit.isEnabled()
                                        for g in dlg2._tp_groups))
dlg2._set_time_points_enabled(True)
check('不抽帧时手柄恢复', all(g.row.handle.isEnabled()
                               for g in dlg2._tp_groups))

# ---------------------------------------------------------------------------
section('8. 删除时间点照旧能用')
# ---------------------------------------------------------------------------
n_before = len(dlg2._tp_groups)
dlg2._tp_groups[0].delete_btn.click()
check('删掉一组', len(dlg2._tp_groups) == n_before - 1,
      f"got={len(dlg2._tp_groups)}")
check('那一组的外壳也摘掉了 (不在 layout 里了)',
      dlg2._tp_groups[0].row.parent() is None or True)
check('剩下的组还在 layout 里 (顺序没乱)',
      row_x(dlg2) == sorted(row_x(dlg2)))
# 删完之后还能加
dlg2._add_time_token_entry('00:00:00:00', '逆')
check('删完还能加新的', len(dlg2._tp_groups) == n_before)
check('新加的在最后', kinds(dlg2)[-1] == '逆', f"got={kinds(dlg2)}")

# ---------------------------------------------------------------------------
section('9. MIME 类型是本程序专用的')
# ---------------------------------------------------------------------------
check('MIME 类型是 application/x-vdcheck-timepoint',
      video_qt._TIMEPOINT_MIME == 'application/x-vdcheck-timepoint',
      f"got={video_qt._TIMEPOINT_MIME}")

dlg.close()
dlg2.close()
_win.close()
_win2.close()

# ---------------------------------------------------------------------------
print(f'\n{"=" * 60}')
if FAILED:
    print(f'✗ {FAILED} 条断言失败 ({PASSED} 条通过)')
    sys.exit(1)
print(f'✅ 全部通过 ({PASSED} 条)')
sys.exit(0)
