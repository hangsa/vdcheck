"""定帧截图弹窗: **标题列宽度可拖动调整** (2026-12-16 用户要求)。

对照 docs/产品文档.md §3.5 (定帧截图) 与 §4.3。

跑法:
    QT_QPA_PLATFORM=offscreen python docs/superpowers/specs/2026-12-16-snapshot-title-width-assertions.py
退出码 0 = 全部通过；非 0 = 有失败。

要断的事:
  1. 标题列 (section 1) 的 resize mode 是 **Interactive** → 能拖。
     序号列仍是 Fixed, 时间点列仍是 Fixed (328 = 320px 缩略图 + 8)。
  2. 默认宽度仍是 300 (`SNAPSHOT_TITLE_W`)。
  3. **文字跟着列宽重新截断** —— 拖宽 → 显示更多; 拖窄 → 变短。
     (只把列改成 Interactive 是不够的: 模型里写死按 300px 截断,
      delegate 又关了 Qt 的 elide → 不重截的话拖宽了还是 300px 处带 ...。)
  4. 弹窗内重建列 (点「开始截图」/「查看已有截图」→ `_sync_columns()`)
     **不冲掉**用户拖出来的宽度。
  5. tooltip 仍然给完整路径。
  6. 宽度**不跨弹窗记忆** (用户 2026-12-16 选的: 每次回 300px)。
"""
import os
import shutil
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(_HERE))))

_tmpdirs: list[str] = []


def mkdtemp(prefix: str = 'vdcheck_') -> str:
    path = tempfile.mkdtemp(prefix=prefix)
    _tmpdirs.append(path)
    return path


def cleanup_tmpdirs() -> None:
    for path in _tmpdirs:
        shutil.rmtree(path, ignore_errors=True)
    _tmpdirs.clear()


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QHeaderView,
)

# QApplication 必须**先于** video_qt 建好: ui_font() 惰性求值时要拿当前
# app 的默认字体, app 不存在时字体族是空的 → QFontMetrics 直接 abort。
app = QApplication.instance() or QApplication(sys.argv)

import video_qt  # noqa: E402
from video_core import VideoInfo  # noqa: E402

_failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "✓" if condition else "✗"
    line = f"  {mark} {name}" + (f" — {detail}" if detail else "")
    print(line)
    if not condition:
        _failures.append(line)


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def make_info(title='a.mp4', full_path='/x/a.mp4') -> VideoInfo:
    return VideoInfo(
        rel_path='./', title=title, resolution='1920x1080',
        frame_rate='30.00', bitrate_kbps=32000.0, video_codec='h264',
        audio_codec='aac', audio_channels='2', audio_sample_rate='48.0',
        duration='00:01:00', file_size='1.0 GB', is_passing=True,
        sample_rate_passing=True, bitrate_std=30000.0, sample_rate_std=48.0,
        full_path=full_path, container_format='mp4',
        frame_rate_fps=30.0, sample_rate_khz=48.0,
        duration_seconds=3600.0)


# 一条**长**标题 —— 300px 装不下, 必须被截断
LONG = 'deep/' + 'x' * 120 + '/movie.mp4'


def title_text(model, row: int = 0) -> str:
    return model.data(model.index(row, 1), Qt.DisplayRole)


def main() -> int:
    win = video_qt.MainWindow()
    out_dir = mkdtemp(prefix='vdcheck_tw_')

    # ================================================================
    section("表头: 标题列可拖, 序号/时间点列仍固定")
    dlg = video_qt.SnapshotDialog(win, [make_info(LONG, '/x/' + LONG)],
                                  out_dir)
    dlg.show()
    app.processEvents()
    header = dlg.view.horizontalHeader()

    check("标题列 (section 1) 是 Interactive (可拖动)",
          header.sectionResizeMode(1) == QHeaderView.Interactive,
          f"got={header.sectionResizeMode(1)}")
    check("序号列 (section 0) 仍是 Fixed",
          header.sectionResizeMode(0) == QHeaderView.Fixed,
          f"got={header.sectionResizeMode(0)}")
    dlg.model.set_time_tokens(['00:00:07:24'])
    dlg._sync_columns()
    app.processEvents()
    check("时间点列仍是 Fixed",
          header.sectionResizeMode(2) == QHeaderView.Fixed,
          f"got={header.sectionResizeMode(2)}")
    check("默认宽度仍是 300 (SNAPSHOT_TITLE_W)",
          dlg.view.columnWidth(1) == video_qt.SNAPSHOT_TITLE_W,
          f"got={dlg.view.columnWidth(1)}")

    # ================================================================
    section("拖宽 → 文字按新宽度重新截断")
    at_300 = title_text(dlg.model)
    check("300px 下长标题被截断 (以三个 ASCII 点结尾)",
          at_300.endswith('...'), f"got={at_300[-20:]!r}")

    header.resizeSection(1, 600)
    app.processEvents()
    check("列宽真的变成 600 了",
          dlg.view.columnWidth(1) == 600,
          f"got={dlg.view.columnWidth(1)}")
    at_600 = title_text(dlg.model)
    check("模型知道了新宽度",
          dlg.model.title_width == 600,
          f"got={dlg.model.title_width}")
    check("拖宽后显示的内容更多 (比 300px 时长)",
          len(at_600) > len(at_300),
          f"300px={len(at_300)} 600px={len(at_600)}")
    check("拖宽后仍不超过 600px 的预算",
          video_qt.truncate_text(video_qt.format_title(dlg.model._files[0]),
                                 600, dlg.model._measure) == at_600,
          f"got={at_600[-20:]!r}")

    # ================================================================
    section("拖窄 → 文字变短")
    header.resizeSection(1, 120)
    app.processEvents()
    at_120 = title_text(dlg.model)
    check("拖窄后比 600px 时短",
          len(at_120) < len(at_600),
          f"120px={len(at_120)} 600px={len(at_600)}")
    check("拖窄后仍以三个 ASCII 点结尾",
          at_120.endswith('...'), f"got={at_120!r}")

    # ================================================================
    section("重建列 (点「开始截图」/「查看已有截图」) 不冲掉宽度")
    header.resizeSection(1, 520)
    app.processEvents()
    check("先确认宽度是 520", dlg.view.columnWidth(1) == 520,
          f"got={dlg.view.columnWidth(1)}")
    dlg._sync_columns()
    app.processEvents()
    check("_sync_columns() 之后宽度还是 520",
          dlg.view.columnWidth(1) == 520,
          f"got={dlg.view.columnWidth(1)}")
    check("模型里的宽度也跟着是 520",
          dlg.model.title_width == 520,
          f"got={dlg.model.title_width}")

    # ================================================================
    section("tooltip 仍然是完整路径")
    tip = dlg.model.data(dlg.model.index(0, 1), Qt.ToolTipRole)
    check("tooltip 给的是完整路径",
          tip == video_qt.format_title(dlg.model._files[0]),
          f"got={tip!r}")

    # ================================================================
    section("宽度不跨弹窗记忆 (用户 2026-12-16 选的)")
    dlg.close()
    app.processEvents()
    dlg2 = video_qt.SnapshotDialog(win, [make_info(LONG, '/x/' + LONG)],
                                   out_dir)
    dlg2.show()
    app.processEvents()
    check("新弹窗的标题列回到默认 300",
          dlg2.view.columnWidth(1) == video_qt.SNAPSHOT_TITLE_W,
          f"got={dlg2.view.columnWidth(1)}")

    # ================================================================
    section("模型单独用 (不经视图) 也能改宽度")
    m = video_qt.SnapshotGridModel([make_info(LONG, '/x/' + LONG)])
    m.set_time_tokens(['00:00:07:24'])
    before = title_text(m)
    m.set_title_width(500)
    after = title_text(m)
    check("set_title_width() 之后文字变长",
          len(after) > len(before),
          f"before={len(before)} after={len(after)}")
    check("set_title_width() 同一个宽度是空操作 (不重复发信号)",
          m.title_width == 500, f"got={m.title_width}")
    m.set_title_width(5)          # 比最小宽度还小 → 钳到 20
    check("宽度被钳到 20 (最小)", m.title_width == 20,
          f"got={m.title_width}")

    dlg2.close()
    win.close()
    app.processEvents()

    print()
    if _failures:
        print(f"✗ {len(_failures)} 条失败:")
        for line in _failures:
            print("   " + line)
        return 1
    print("✓ 全部通过")
    return 0


if __name__ == '__main__':
    try:
        code = main()
    finally:
        cleanup_tmpdirs()
    sys.exit(code)
