"""PySide6 版的界面层。

表格用 QAbstractTableModel + QTableView: 着色走 Qt.ForegroundRole,
tooltip 走 Qt.ToolTipRole, 虚拟滚动/列宽拖拽/横向滚动全部用 Qt 原生能力,
表格区**一个原生子窗口都没有** —— 这是「最小化恢复时表格区黑一片」的根治点
(Qt 顶层窗口是离屏渲染 + 一次性 blit, 不存在画了一半的中间态)。
"""
from __future__ import annotations

import os
import queue
import shutil
import sys
import threading
import time
import traceback
from dataclasses import dataclass

from PySide6.QtCore import (
    QAbstractTableModel, QEvent, QMimeData, QModelIndex, QObject, Qt,
    QThread, QTimer, Signal, Slot,
)
from PySide6.QtGui import (
    QBrush, QColor, QDrag, QFont, QFontMetrics, QImage, QKeySequence,
    QPainter, QPixmap, QShortcut,
)
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QCheckBox, QComboBox, QDialog,
    QDoubleSpinBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QSpinBox, QStackedWidget, QStatusBar, QStyle,
    QStyleOptionViewItem, QStyledItemDelegate, QTableView, QVBoxLayout, QWidget,
)

from video_core import (
    DEFAULT_BITRATE_KBPS, DEFAULT_SAMPLE_RATE_KHZ, EXTRACT_THUMB_W,
    VIDEO_EXTENSIONS, DocumentFormatError, VideoInfo, _cell_fg,
    _extract_sort_key, _header_text_with_arrow, _next_sort_state,
    actual_seconds_for_token, audio_codec_display, build_poster_jobs,
    detect_hw_backends,
    download_poster,
    extract_frame, format_title, guess_clipname_column, guess_link_columns,
    guess_partname_column, is_reverse_token, match_snapshots, moved_file_name,
    parse_threshold,
    parse_time_token, parse_video_info, poster_default_dir,
    read_tabular_document, run_ffprobe, run_ffprobe_many,
    scan_existing_snapshots,
    scan_video_files, strip_reverse_marker, time_token_sort_key,
    time_token_to_string, truncate_text, unique_snapshot_paths,
)

# 着色常量**只从 video_core 取** —— 界面层不持有自己的颜色常量
# (断言: 「界面层没有自己的 FG_PASS / FG_FAIL」)。
# 用 `video_core.FG_PASS` 而不是 `from video_core import FG_PASS` ——
# 后者会把 FG_PASS 塞进 video_qt 的模块命名空间, 那条断言就红了。
import video_core  # noqa: E402


# 阈值默认值住在 video_core —— 界面层**不持有自己的字面量**,
# 与颜色的规矩一样 (见上面的 import 块)。

_ui_font: QFont | None = None


def ui_font() -> QFont:
    """全 app 统一的字体 (10pt)。**必须在 QApplication 建好之后求值**。

    QFont() 会拷贝**当前 app 的**默认字体; app 还不存在时字体族是空的
    (family=''), 于是字宽度量整套偏掉 ('码率(kbps)' 48px → 67px),
    QFontMetrics(那个字体) 甚至直接 abort 进程:
        QFontDatabase: Must construct a QGuiApplication before
        accessing QFontDatabase

    所以这里是**惰性**的 —— 第一次有人要用字体时才建, 而不是 import 时。

    app 还不存在时**明确报错**, 而不是给一个用不了的字体:
    QFontMetrics 没有 QGuiApplication 就 abort (实测退出码 134), 换任何
    字体族都一样 (三种构造方式全 134) —— 与其让人在别处撞上那个 abort,
    不如在这里说清楚。
    """
    global _ui_font
    if _ui_font is None:
        if QApplication.instance() is None:
            raise RuntimeError(
                'ui_font() 必须在 QApplication 建好之后调用: '
                'QFontMetrics 没有 QGuiApplication 会直接 abort 进程 '
                '(退出码 134), 字体族是不是空的不影响这件事')
        font = QFont('Segoe UI', 10) if sys.platform == 'win32' else QFont()
        if sys.platform != 'win32':
            font.setPointSize(10)
        _ui_font = font
        return font
    return _ui_font


_snapshot_fail_font: QFont | None = None


def snapshot_fail_font() -> QFont:
    """失败字形 '×' 的字体: **14pt 粗体**。

    与 Tk 原版一致 (Tk 版的失败字形同样是 14 号粗体) ——
    「失败」这个状态要一眼看得见, 10pt 常规体不够显眼。

    惰性求值 (跟 ui_font() 一样): 字体度量要 QGuiApplication 在场。
    """
    global _snapshot_fail_font
    if _snapshot_fail_font is None:
        font = QFont(ui_font())
        font.setPointSize(14)
        font.setBold(True)
        _snapshot_fail_font = font
    return _snapshot_fail_font


def __getattr__(name: str):
    """模块级惰性属性 (PEP 562)。

    只为 UI_FONT 一个名字存在: `video_qt.UI_FONT` **属性访问**每次都拿到
    **当前 app 的**字体, 而不是 import 时刻那个字体族为空的空壳。

    注意: `from video_qt import UI_FONT` 走的是**快照**语义 —— 绑定那一刻
    求值一次, 之后 app 建好了也不会刷新。代码里**一律用 ui_font()**,
    不要用 from-import 拿 UI_FONT。

    PEP 562: 这里只能抛 AttributeError —— 抛别的异常的话,
    hasattr() / getattr(..., default) 对这一个名字就失灵了。
    """
    if name == 'UI_FONT':
        try:
            return ui_font()
        except RuntimeError as e:
            raise AttributeError(str(e)) from e
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def apply_app_font(app: QApplication) -> None:
    """全 app 统一 10pt 字体。

    模型用 QFontMetrics(ui_font()) 量宽度, 视图用 app 的字体渲染 ——
    两者不一致的话, 预截断好的文字会**溢出列宽** (Qt 的 elide 是关的)。
    """
    app.setFont(ui_font())


# Tooltip 外观 —— 设计文档 §5.6 明写的那一条。Qt 的 tooltip 是**原生浮窗**
# (QToolTip 是个独立 widget), 它的外观只能由 app 的样式表决定。
# 这条规则只命中 QToolTip, 不带任何别的选择器 → 其它控件的绘制不受影响。
TOOLTIP_STYLESHEET = (
    'QToolTip { background-color: #ffffe0; color: black; '
    'border: 1px solid black; }'
)


def apply_app_tooltip_style(app: QApplication) -> None:
    """给原生 tooltip 套上 Tk 版那张浅黄底黑边的样式 (设计文档 §5.6)。

    Tk 版是自绘的 Tooltip Toplevel, 外观自己画的; Qt 版换成原生浮窗后,
    外观由这条样式表决定 —— 两边看着是同一种「浅黄底 + 黑边」。
    """
    app.setStyleSheet(TOOLTIP_STYLESHEET)


# 单元格对齐只有两种 (产品文档 §4.2): title 列左对齐, 其余全部居中。
# QTableView 的默认对齐是左对齐, 不显式给 TextAlignmentRole 就会全表左对齐
# —— 与现状 (Tk 里非 title 列居中) 不一致。
_ALIGN_FLAGS = {
    'w': int(Qt.AlignLeft | Qt.AlignVCenter),
    'center': int(Qt.AlignCenter),
}


@dataclass(frozen=True)
class ColumnSpec:
    """一列的规格。key=None 表示序号列。"""
    key: str | None
    header: str
    width: int
    align: str = 'center'      # 'w' | 'center'
    sortable: bool = False


# 列宽。**可排序列的宽度要装得下「表头文字 + 排序箭头」** ——
# 箭头是表头文字的**后缀**, 会跟着列宽一起被像素截断 (产品文档 §6 #16),
# 装不下的话排序箭头就被 '...' 吃掉了 (用户看不到排序态)。
# 10pt 下按实测重算: 帧率(fps) ▲ = 69px, 码率(kbps) ▲ = 80px,
# 采样率(kHz) ▲ = 87px, 结果 ▲ = 44px —— 加上截断 allowance (10px)
# 与不同平台字体的余量 (Windows Segoe UI 10pt 比离屏 Sans Serif 宽
# ~7%~18%), 取下面这组值。
# 2026-10-29 返工轮 1: 四列各再 +10px —— 原来只剩 10~13px 余量,
# 换到 Segoe UI 上表头可能被截成 '码率(kbps...'; 加宽后余量 ~20~23px。
# (当时合计 1145 → 1185px; 其后规格列 140 → 160、新增色彩列 142 → 1347px;
#  2026-12-08 规格列 160 → 195 (见下面的说明) → 1382px)
#
# ⚠️ **2026-12-08: 规格列 160 → 195px** —— 音频编码仍然并在这一列里
# ('容器 / 视频编码 / 音频编码'), 但音频是 **ipcm** 时, 编码名会从
# 'pcm_s16le' 改成 'ipcm_s16le' (多 4 个字符) → 最长的一条变成
# 'matroska / h264 / ipcm_s16le' (实测 182px), 160 的预算 150 装不下 →
# 会截成 'matroska / h264 / ipcm_s16...' (标签那一层就看不出来了)。
# 195 的预算 185 装得下 182px。
# 列宽总和 1347 → 1382px, 窗口仍是 1440 (视口 ~1428px) → 余量 46px。
VIDEO_COLUMNS: list[ColumnSpec] = [
    ColumnSpec(None, '序号', 45, 'center', False),
    ColumnSpec('title', '标题', 300, 'w', False),
    ColumnSpec('resolution', '分辨率', 90),
    ColumnSpec('frame_rate', '帧率(fps)', 100, 'center', True),
    ColumnSpec('bitrate', '码率(kbps)', 110, 'center', True),
    # 规格列 = 容器 / 视频编码 / 音频编码 三段。
    # 195px: 最长的一条是 'matroska / h264 / ipcm_s16le' (实测 182px),
    # 预算 (195-10)=185 装得下。160 装不下 → 截成 '... / ipcm_s16...',
    # 那就看不出标签了。
    ColumnSpec('spec', '规格', 195),
    ColumnSpec('audio_channels', '声道数', 55),
    ColumnSpec('audio_sample_rate', '采样率(kHz)', 120, 'center', True),
    # 「色彩」列: 颜色基准 / 颜色映射函数, 两段用 ' / ' 分隔。
    # 142px = 'bt2020 / smpte2084' 的实测宽 (128px) + 10px 余量。
    # 位置: 用户要求放在「采样率」之后、「时长」之前 (2026-10-29)。
    ColumnSpec('color', '色彩', 142),
    ColumnSpec('duration', '时长', 75),
    ColumnSpec('file_size', '文件大小', 75),
    ColumnSpec('result', '结果', 75, 'center', True),
]


class VideoTableModel(QAbstractTableModel):
    """主表格的数据模型。

    颜色规则、排序键、箭头文字全部**复用 video_core 的纯逻辑**,
    这里只负责把它们翻译成 Qt 的 role。
    """

    def __init__(self, columns: list[ColumnSpec], parent=None):
        super().__init__(parent)
        self._columns = columns
        self._rows: list[VideoInfo] = []
        self._widths: dict[int, int] = {i: c.width for i, c in enumerate(columns)}
        self.sort_key: str | None = None
        self.sort_desc: bool = False
        self._fm = QFontMetrics(ui_font())

    # ---- Qt 必需接口 ----

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._columns)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        if not 0 <= row < len(self._rows):
            return None                    # 过期 index (clear() 之前取的)
        section = index.column()
        if not 0 <= section < len(self._columns):
            return None
        col = self._columns[section]
        info = self._rows[row]
        if role == Qt.DisplayRole:
            if col.key is None:                    # 序号列: 排序后的新位置
                return str(row + 1)
            return self._truncated(section, info)
        if role == Qt.ForegroundRole:
            if col.key is None:
                # 序号列: **永不染色** (规格 §3.3 / §6 #15)。
                # 注意不能把它丢给 _cell_fg —— 那个函数对**达标行**无条件返回
                # FG_PASS, 序号列会被染绿 (同一列在达标行绿、不达标行默认色,
                # 行内自己都不一致)。
                return None
            fg = _cell_fg(info, col.key)
            if fg is None:
                # 该格**不着色** → 返回 None 让 Qt 用调色板默认色。
                # 写死黑色的话深色主题下就是黑字黑底 (规格 §3.3 写的是
                # 「其余保持默认色」)。
                return None
            return QBrush(QColor(fg))
        if role == Qt.TextAlignmentRole:
            return _ALIGN_FLAGS.get(col.align, int(Qt.AlignCenter))
        if role == Qt.ToolTipRole:
            if col.key is None:
                return None
            full = self._full_text(section, info)
            return full if full != self._truncated(section, info) else None
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation != Qt.Horizontal:
            return None
        if section < 0 or section >= len(self._columns):
            return None
        col = self._columns[section]
        if role == Qt.TextAlignmentRole:
            # 表头按 section 对齐: title 列左对齐, 其余居中 (产品文档 §4.2)。
            # QHeaderView 没有「按 section 设对齐」的 API, 但它**读模型给的
            # TextAlignmentRole** —— 实测 (离屏渲染取像素) 表头文字确实跟着
            # 这个 role 走, 所以不用自己覆写 paintSection 画一遍。
            return _ALIGN_FLAGS.get(col.align, int(Qt.AlignCenter))
        if role != Qt.DisplayRole:
            return None
        base = col.header
        if col.key is not None and col.sortable and self.sort_key == col.key:
            base = _header_text_with_arrow(base, True, self.sort_desc)
        # 表头文字也按列宽截断 (加完箭头再截, 与现状 _refresh_headers 同序)
        return truncate_text(base, self._widths[section], self._measure)

    # ---- 内部 ----

    def _measure(self, text: str) -> int:
        return self._fm.horizontalAdvance(text)

    def _full_text(self, section: int, info: VideoInfo) -> str:
        key = self._columns[section].key
        if key == 'title':
            return format_title(info)
        if key == 'spec':
            # 分隔符**前后各留一个空格**: 'mov / prores / pcm_s16le'
            # (用户 2026-10-29 提的)
            # ⚠️ 音频是 **ipcm** 时, 音频编码会从 'pcm_s16le' 改成
            # 'ipcm_s16le' (把容器标签编进编码名, 见 video_core.
            # audio_codec_display) —— 未压缩音轨一眼看得出来。
            audio = audio_codec_display(info.audio_codec,
                                        info.audio_codec_tag_raw)
            return f"{info.container_format} / {info.video_codec} / {audio}"
        if key == 'color':
            # 颜色基准 / 颜色映射函数 —— ffprobe 原样, 不加工
            return f"{info.color_primaries} / {info.color_transfer}" 
        if key == 'result':
            return '达标' if info.is_passing else '不达标'
        return {
            'resolution': info.resolution,
            'frame_rate': info.frame_rate,
            'bitrate': f"{info.bitrate_kbps:.0f}",
            'audio_channels': info.audio_channels,
            'audio_sample_rate': info.audio_sample_rate,
            'duration': info.duration,
            'file_size': info.file_size,
        }[key]

    def _truncated(self, section: int, info: VideoInfo) -> str:
        return truncate_text(self._full_text(section, info),
                             self._widths[section], self._measure)

    def append_result(self, info: VideoInfo) -> None:
        r = len(self._rows)
        self.beginInsertRows(QModelIndex(), r, r)
        self._rows.append(info)
        self.endInsertRows()

    def clear(self) -> None:
        self.beginResetModel()
        self._rows.clear()
        self.endResetModel()

    @property
    def sorted_rows(self) -> list[VideoInfo]:
        """当前显示序的行 (排序后)。

        app 侧另有一份**插入序**的列表专供「移动文件」用 —— 现状也是
        移动按插入序走, 与表格显示序无关 (见设计文档 §4)。
        """
        return list(self._rows)

    def set_column_width(self, section: int, width: int) -> None:
        """列宽变化 → 重新截断该列的表头文字与单元格文本。"""
        if not 0 <= section < len(self._columns):
            return                              # 越界: 不往 dict 里塞野列
        width = max(20, width)                  # 最小 20px, 与现状一致
        if self._widths.get(section) == width:
            return
        self._widths[section] = width
        # headerDataChanged 的签名是 (orientation, first, last) —— **没有**
        # topLeft (那是 dataChanged 才有的)。PySide6 6.12 的绑定也是三参。
        self.headerDataChanged.emit(Qt.Horizontal, section, section)
        top = self.index(0, section)
        bottom = self.index(max(0, self.rowCount() - 1), section)
        if top.isValid():
            self.dataChanged.emit(top, bottom, [Qt.DisplayRole, Qt.ToolTipRole])

    def on_header_clicked(self, section: int) -> None:
        """表头点击 → 三态循环 → 就地排序。"""
        if not 0 <= section < len(self._columns):
            return                              # 越界: 无反应
        col = self._columns[section]
        if col.key is None or not col.sortable:
            return                              # 不可排序列: 完全无反应
        self.sort_key, self.sort_desc = _next_sort_state(
            self.sort_key, self.sort_desc, col.key)
        self._apply_sort()
        # 箭头变了 → 所有表头文字都要重写。取消排序那一档 _apply_sort 早退
        # (不发 layoutChanged), 不显式通知的话表头上会留着一个过期箭头
        # (Tk 版每次点击都显式重写所有表头 label, 见 _refresh_headers)。
        self.headerDataChanged.emit(Qt.Horizontal, 0, len(self._columns) - 1)

    def is_sorted(self) -> bool:
        """是否处于排序状态 (供 App 在扫描完成后决定是否 reorder)。"""
        return self.sort_key is not None

    def reorder(self) -> None:
        """按当前排序状态重排现有行。无排序状态或 0 行时为 no-op。

        扫描过程中结果按插入序追加; 扫描结束后 App 调它统一排一次 ——
        与 Tk 版 VideoGridView.reorder() 同名同义。
        """
        self._apply_sort()

    def _apply_sort(self) -> None:
        if self.sort_key is None or not self._rows:
            return
        old_rows = list(self._rows)
        self.layoutAboutToBeChanged.emit()
        # list.sort 稳定, 同级保留插入序
        self._rows.sort(key=lambda i: _extract_sort_key(i, self.sort_key),
                        reverse=self.sort_desc)
        # 视图的 current / selection 是按**行号**存的, 排序后行号变了 →
        # 选中的就不是同一个文件了。用 persistent index 把「同一个文件」
        # 在排序前后的行号对应起来通知视图 (Qt 排序模型的标准做法)。
        new_pos = {id(info): i for i, info in enumerate(self._rows)}
        for idx in self.persistentIndexList():
            if not 0 <= idx.row() < len(old_rows):
                continue
            new_row = new_pos.get(id(old_rows[idx.row()]))
            if new_row is None or new_row == idx.row():
                continue
            self.changePersistentIndex(
                idx, self.createIndex(new_row, idx.column()))
        self.layoutChanged.emit()


def _drop_focus_frame(option) -> None:
    """去掉 option 里的**聚焦框**, 只留「选中」的高亮底色。

    选中一行时, Qt 会给**当前单元格**(current cell, 也就是鼠标点的那一格)
    画一个聚焦框。Windows 风格 (QWindowsVistaStyle) 把它画成**左右两条蓝竖线**
    —— 在 `SelectRows` 的行选中下, 那两条线落在行中间, 看着像表格被划了一道。
    用户反馈: 「选中哪一行后只需要所在行背景色变化即可, 不需要单元格左右边框的
    蓝色竖线」。

    `State_HasFocus` 就是那个聚焦框的开关 (Qt6 的 QStyle 里**没有** `State_Current`
    —— 那是 Qt4 的老标志, QStyle.StateFlag 成员里不存在, 别去引用)。
    去掉它, 样式就不会再画框; `State_Selected` (整行的高亮底色) **不动**
    —— 选中依然看得见。

    它只是**画笔提示**: 不影响 view 的 currentIndex、选中集合、键盘导航与
    Enter 行为 —— 那些走的是 view 自己的状态, 不看 option。
    与 Tk 版平价: 那边选中 = 只有背景色变化, 没有边框。
    """
    option.state &= ~QStyle.State_HasFocus


class TruncatingDelegate(QStyledItemDelegate):
    """表格 delegate。

    文本在 model 的 data() 里**已经截断好**, 这里关掉 Qt 自己的 elide
    (默认是单字符 '…', 与现状的三个 ASCII 点 '...' 不一致)。
    """
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.textElideMode = Qt.ElideNone
        _drop_focus_frame(option)


# ================================================================
# 定帧截图 (Task 6)
# ================================================================
#
# 行为基准: 产品文档 §3.5 与旧版的 SnapshotProgressDialog / EnlargeDialog。
#
# 两处**刻意**与主表格不同, 别统一:
#   1. 着色 —— 主表格「只红失败的那几列」; 这里不达标行的**序号格与标题格
#      整格红字** (达标行整格绿字), 见产品文档 §6 #15。
#   2. 网格用 QTableView + 委托画 QPixmap —— 不用 QTableWidget (每格一个
#      QLabel), 表格区不留子窗口。
#
# 内存: 只留 320px 的缩略图, 640px 原图用完即弃; 放大窗口要原图时
# **从磁盘重新加载** (产品文档 §6 #25/#26)。

# 抽帧存盘宽度 (640px) 与弹窗里的显示宽度 (320px) —— 现状就是「存 640 显示 320」
SNAPSHOT_FULL_W = EXTRACT_THUMB_W
SNAPSHOT_MEM_W = EXTRACT_THUMB_W // 2
# 缩略图在格子里的**自然高度** (16:9 的 640x360 → 320x180)。
# 行高按它算 —— 之前行高是 Qt 默认的 30px, 而缩略图是 320x180,
# _paint_pixmap 把它等比缩到 53x30 显示 (只有 1/6 大小)。
# 行高只比缩略图**高 8px** (上下各 4px) —— 与缩略图**左右**各留 4px 一致
# (SNAPSHOT_CELL_W = 缩略图宽 + 8)。留白再大就显松了 (2026-10-29 用户反馈)。
# ⚠️ 行高**不能小于**缩略图高, 否则 _paint_pixmap 会把图等比缩小 —— 那正是
# 「图片显示太小」那个 bug 的成因。
SNAPSHOT_MEM_H = 180
SNAPSHOT_ROW_H = SNAPSHOT_MEM_H + 8    # 188
# ⚠️ 已知差异: 非 16:9 的视频 (extract_frame 只定宽 640, 高度按原比例)
# 缩略图更高, 会被 _paint_pixmap 等比缩到格子里 —— 不会变形, 但会比
# 16:9 的略小。Tk 版是按内容自适应行高的, 这里固定行高。
# 时间点列的宽度: 缩略图 + 左右留白 (与现状的 THUMB_DISPLAY_W + 8 一致)
SNAPSHOT_CELL_W = SNAPSHOT_MEM_W + 8
# 标题列宽 —— 与主表格 title 列一致 (300px)
SNAPSHOT_TITLE_W = 300
# 序号列宽 (固定, 不随时间点数量变化)
SNAPSHOT_IDX_W = 45

# 抽帧的**并行路数** (2026-11-28)。原来是 1 (一条线程串行跑完所有格子)。
# ffmpeg 抽帧是 CPU 密集的纯解码 —— 多核上并行能线性提速。
# 留 2 个核给界面: 抽帧时界面还在贴图/解码 PNG (主线程的活), 全占满
# 会让界面发涩。4 起步 —— 8 路实测收益已经饱和 (I/O 开始打架)。
SNAPSHOT_PARALLEL = max(2, min(4, (os.cpu_count() or 2) - 2))

# GPU 模式下抽帧的**并行路数** (2026-11-28)。用户拍板 = **2**。
#
# 为什么比 CPU 模式少: GPU 解码器**实例数有上限** (NVDEC 的 session
# 有限), 超了会排队 —— 并行度开太大反而更慢。而且 GPU 模式下瓶颈
# 已经从 CPU 转到 GPU, 再加 CPU 线程无益。
SNAPSHOT_PARALLEL_GPU = max(1, min(2, (os.cpu_count() or 2) - 2))

# GPU 路径**连续失败**多少次 → 关掉 GPU, 剩下的全走 CPU (2026-11-28)。
#
# 有些文件硬件解码器不支持 (实测: 444p 的直接失败无输出)。
# 单个文件失败 → `video_core.extract_frame` 自己回退 CPU 重试。
# 但如果**连续**这么多个都失败, 说明这台机器/这批文件的 GPU 路径
# 根本不通 → 再试下去只是每个文件白花一次 ~90ms 的失败开销。
_GPU_FAIL_THRESHOLD = 3

# 「人物海报」的**并行路数** (2026-12-02)。
#
# 一个视频是一个任务 (视频内部串行: 分析 → 选片 → 抽帧), 视频之间并行。
# 视频内部**不并行**是有意的 —— 分析那一段是 YuNet 推理 + numpy 计算,
# 都是 CPU 密集的, 单个视频内部再开线程只会抢核。
#
# 路数比抽帧多 (4 → 8): 因为每个任务的粒度是「一整个视频」而不是「一格」,
# 任务之间的时间跨度大得多, 队列不容易断流; 而且海报只处理「检测结果里
# 的视频」, 数量通常比格子数少, 开太多反而有大量线程在等 I/O。
#
# ⚠️ 这个名字**只能**属于「人物海报」 (2026-12-04): 「下载海报」那个
#    功能的并行度叫 `DOWNLOAD_PARALLEL` —— 同名的话后定义的会把这里
#    悄悄改成 3, 并行度少一半还不报错。
#
# 内存前提 (2026-12-04): 采样流改成**流式**读之后 (见
# `video_poster.iter_sampled_frames`), 每个 worker 常驻的只有**一帧**,
# 不再是整个视频的采样流 (小时级 4K 素材原来要 1.8 GB/worker)。
POSTER_PARALLEL = max(2, min(8, (os.cpu_count() or 2) - 2))

# 自定义 role: 把单元格的抽帧状态递给 delegate (画面由 delegate 画)。
# delegate **只认 role** —— `SnapshotDelegate.paint` 走 `index.data(...)`,
# 不直接问 model.cell_state(); 否则这个 role 就是死的 (模型发了 dataChanged
# 信号, 画笔却压根不看它)。
SNAPSHOT_STATE_ROLE = int(Qt.UserRole) + 1


@dataclass
class CellState:
    """一个时间点单元格的抽帧状态 (存在 model 的 dict[(row, col)] 里)。

    status: 'idle' (还没轮到) | 'loading' | 'done' | 'failed' | 'empty'
    'empty' 只出现在「查看已有截图」模式: 该视频在这个时间点上**没有**
    旧图 → 格子留空 (不是 '…' 那个「还没轮到」的灰点)。
    image_path: 抽出来的 PNG 的磁盘路径 —— 放大窗口从磁盘重新加载原图时用
    """
    status: str = 'idle'
    image_path: str | None = None


class SnapshotGridModel(QAbstractTableModel):
    """定帧截图网格的模型: 行 = 文件, 列 = 序号 + 标题 + N 个时间点。

    初始只有序号 + 标题两列 —— 时间点列在「开始截图」时按 N 个时间点重建
    (与现状一致)。
    """

    def __init__(self, files: list[VideoInfo], parent=None):
        super().__init__(parent)
        self._files = list(files)
        self._tokens: list[str] = []
        self._cells: dict[tuple[int, int], CellState] = {}
        self._fm = QFontMetrics(ui_font())
        # 标题列的像素宽度 —— **用户可以拖动调整** (2026-12-16 用户要求)。
        # 宽度住在模型里 (不是视图里), 因为标题文字是**模型按这个宽度截断的**
        # (delegate 又关了 Qt 的 elide → 不会再截一次) → 视图拖完必须把
        # 新宽度推回来, 否则文字还停在旧宽度的截断处。
        self._title_width = SNAPSHOT_TITLE_W

    # ---- Qt 必需接口 ----

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._files)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else 2 + len(self._tokens)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if not 0 <= row < len(self._files):
            return None
        info = self._files[row]
        if role == SNAPSHOT_STATE_ROLE:
            # 时间点列: 画面由 delegate 画, 这里只把状态递过去
            return self._cells.get((row, col)) if self.is_time_column(col) else None
        if role == Qt.TextAlignmentRole:
            # **只有标题列左对齐, 其余全部居中** (产品文档 §6 #14)。
            # 不显式给这个 role 的话 QTableView 默认全左对齐 —— 与 Tk 原版
            # (序号 label anchor='center', 标题 label anchor='w') 不一致。
            return _ALIGN_FLAGS['w'] if col == 1 else _ALIGN_FLAGS['center']
        if col == 0:
            if role == Qt.DisplayRole:
                return str(row + 1)
            if role == Qt.ForegroundRole:
                return self._row_brush(info)
            return None
        if col == 1:
            if role == Qt.DisplayRole:
                return self._title(row)
            if role == Qt.ForegroundRole:
                # **整格红字** —— 不达标行的标题格整格红, 不是「只红失败列」。
                # 与主表格刻意不同 (产品文档 §6 #15)。
                return self._row_brush(info)
            if role == Qt.ToolTipRole:
                full = format_title(info)
                return full if full != self._title(row) else None
            return None
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation != Qt.Horizontal or role != Qt.DisplayRole:
            return None
        if section == 0:
            return '序号'
        if section == 1:
            return '标题'
        c = section - 2
        if 0 <= c < len(self._tokens):
            token = self._tokens[c]
            if is_reverse_token(token):
                # 逆时间点: 表头标出来 (用户一眼能看出这一列是片尾往前数)
                # 标记用 'R' —— 与输入框前的标记、文件名一致 (2026-11-04)
                text = 'R' + time_token_to_string(strip_reverse_marker(token))
            else:
                text = time_token_to_string(token)
            return f"T{c + 1}: {text}"
        return None

    # ---- 时间点列 ----

    def set_time_tokens(self, tokens: list[str]) -> None:
        """按时间点重建列 (起跑时调用)。

        列数变了 → 整个模型 reset; 旧的单元格状态一并清掉 (列号变了,
        (row, col) 这个键不再对应同一个时间点)。
        """
        self.beginResetModel()
        self._tokens = list(tokens)
        self._cells.clear()
        self.endResetModel()

    @property
    def time_tokens(self) -> list[str]:
        return list(self._tokens)

    def reorder_time_columns(self, order: list[int]) -> None:
        """按 `order` 重排时间点列 (2026-12-05 拖动排序)。

        `order[i]` = 旧的**第 i 个**时间点列 (下标从 0 起, 不含序号/标题)
        要挪到的**新位置** i。换的是**列的先后**, 不是哪张图 —— 单元格
        状态跟着它原来那一列走。
        """
        if len(order) != len(self._tokens):
            return
        old_tokens = self._tokens
        old_cells = self._cells
        # 旧列下标 → 新列下标
        moved = [0] * len(order)
        for new_idx, old_idx in enumerate(order):
            moved[old_idx] = new_idx
        self.beginResetModel()
        self._tokens = [old_tokens[c] for c in order]
        cells: dict[tuple[int, int], CellState] = {}
        for (row, col), state in old_cells.items():
            if col < 2:
                cells[(row, col)] = state
                continue
            idx = col - 2
            if 0 <= idx < len(moved):
                cells[(row, 2 + moved[idx])] = state
        self._cells = cells
        self.endResetModel()

    def is_time_column(self, section: int) -> bool:
        """该列是不是时间点列 (画面列)。"""
        return section >= 2

    def cell_state(self, row: int, col: int) -> CellState | None:
        return self._cells.get((row, col))

    def mark_loading(self, row: int, col: int) -> None:
        self._set_cell(row, col, CellState(status='loading'))

    def mark_done(self, row: int, col: int, image_path: str) -> None:
        self._set_cell(row, col, CellState(status='done',
                                           image_path=image_path))

    def mark_failed(self, row: int, col: int) -> None:
        self._set_cell(row, col, CellState(status='failed'))

    def mark_idle(self, row: int, col: int) -> None:
        """置回「待抽」状态 —— 「清除截图」把已抽好的格子擦掉时用。

        画出来是灰色 '…' (与「还没轮到」同一副样子)。
        """
        self._set_cell(row, col, CellState(status='idle'))

    def mark_empty(self, row: int, col: int) -> None:
        """留空 —— 「查看已有截图」模式下没有旧图的格子。

        与 'idle' 的区别: 'idle' 是「还没轮到抽帧」(画灰 '…'), 'empty' 是
        「这个视频在这个时间点上就没有旧图」(画**空白**)。
        """
        self._set_cell(row, col, CellState(status='empty'))

    def _set_cell(self, row: int, col: int, state: CellState) -> None:
        self._cells[(row, col)] = state
        idx = self.index(row, col)
        if idx.isValid():
            self.dataChanged.emit(idx, idx, [SNAPSHOT_STATE_ROLE])

    # ---- 内部 ----

    def _row_brush(self, info: VideoInfo) -> QBrush:
        # 颜色常量从 video_core 取 (界面层不另抄一份)
        return QBrush(QColor(video_core.FG_PASS if info.is_passing
                             else video_core.FG_FAIL))

    @property
    def title_width(self) -> int:
        """标题列的像素宽度 (用户拖出来的, 默认 `SNAPSHOT_TITLE_W`)。"""
        return self._title_width

    def set_title_width(self, width: int) -> None:
        """标题列宽变了 → 按新宽度重新截断标题文字。

        视图那边用户拖表头 (`sectionResized`) → 这里存下新宽度 → 重新
        截断并发 `dataChanged` → 单元格文字与 tooltip 跟着更新。

        ⚠️ 少了这一步, 拖宽标题列看到的还是 300px 处截断的旧文字 ——
        delegate 把 `textElideMode` 设成了 `Qt.ElideNone` (不让 Qt 再截
        一次), 所以截断**只有模型这一处**。
        """
        width = max(20, int(width))       # 最小 20px, 与表头一致
        if width == self._title_width:
            return                          # 没变 → 不发信号
        self._title_width = width
        top = self.index(0, 1)
        bottom = self.index(max(0, self.rowCount() - 1), 1)
        if top.isValid():
            self.dataChanged.emit(top, bottom,
                                  [Qt.DisplayRole, Qt.ToolTipRole])

    def _title(self, row: int) -> str:
        return truncate_text(format_title(self._files[row]),
                             self._title_width, self._measure)

    def _measure(self, text: str) -> int:
        return self._fm.horizontalAdvance(text)


class SnapshotDelegate(QStyledItemDelegate):
    """定帧截图网格的 delegate —— **自己画 QPixmap**。

    不用 QTableWidget (每格一个 QLabel): 表格区不留子窗口。

    三态 (加上起跑前的 idle):
      加载中 → 蓝色 '…'
      成功   → 320px 缩略图 (QPixmap)
      失败   → 红色 '×' (**14pt 粗体**, 与 Tk 原版一致)

    状态**只从 model 的 SNAPSHOT_STATE_ROLE 取** —— delegate 不直接问
    model.cell_state(), 否则那个自定义 role 就没人读 (模型发了 dataChanged
    信号, 画笔却压根不看它)。

    缩略图缓存在 delegate 里 —— **只留 320px 那一份**, 640px 原图
    用完即弃 (产品文档 §6 #25/#26)。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmaps: dict[tuple[int, int], QPixmap] = {}

    # ---- 缩略图缓存 ----

    def set_thumbnail(self, row: int, col: int, path: str) -> bool:
        """从磁盘加载缩略图 (主线程)。成功返回 True。

        640px 原图只在函数内存在, 缩到 320px 之后原图就被丢掉 —— 内存里
        只留显示用的那一份 (产品文档 §6 #26)。
        """
        full = QPixmap(path)
        if full.isNull():
            return False
        # ⚠️ **装进** 320x180 的框, 不是「缩到同样宽」 (2026-12-05):
        # 竖屏截图 (640x1138) 缩到 320 宽是 569 高 —— 每格多存 3 倍内存
        # (画的时候 delegate 还是会按比例缩到格子里, 显示效果一样)。
        self._pixmaps[(row, col)] = full.scaled(
            SNAPSHOT_MEM_W, SNAPSHOT_MEM_H, Qt.KeepAspectRatio,
            Qt.SmoothTransformation)
        return True

    def thumbnail(self, row: int, col: int) -> QPixmap | None:
        return self._pixmaps.get((row, col))

    def set_thumbnail_image(self, row: int, col: int, image: QImage) -> bool:
        """用**已经解码好的 QImage** 贴缩略图 (主线程)。

        QPixmap **不能**在工作线程里建 (它要 GUI 线程的绘制引擎) ——
        所以解码放后台线程做 (QImage 是可重入的, 在那里安全), 贴图
        回主线程做。返回 False = 这张图建不出来 (文件坏了)。
        """
        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            return False
        self._pixmaps[(row, col)] = pixmap
        return True

    def clear_thumbnails(self) -> None:
        self._pixmaps.clear()

    def clear_thumbnail(self, row: int, col: int) -> None:
        """丢掉**某一格**的缩略图缓存 —— 「清除截图」时用。

        逐格丢, 不像 `clear_thumbnails()` 那样全清 —— 全清会把还没轮到的
        那一格也一起抹掉 (虽然在清除之后也没有别的格子了, 但语义上
        「清的正是这几格」更准确)。
        """
        self._pixmaps.pop((row, col), None)

    def reorder_columns(self, order: list[int]) -> None:
        """缩略图跟着列走 (2026-12-05 拖动排序)。

        `order[i]` = 旧的第 i 个时间点列要挪到的新位置 i —— 与
        `SnapshotGridModel.reorder_time_columns` 是同一套下标。
        """
        moved = [0] * len(order)
        for new_idx, old_idx in enumerate(order):
            moved[old_idx] = new_idx
        pixmaps: dict[tuple[int, int], QPixmap] = {}
        for (row, col), pixmap in self._pixmaps.items():
            if col < 2:
                pixmaps[(row, col)] = pixmap
                continue
            idx = col - 2
            if 0 <= idx < len(moved):
                pixmaps[(row, 2 + moved[idx])] = pixmap
        self._pixmaps = pixmaps

    # ---- 画 ----

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        # 标题文字在 model 里已经按 300px 截断好了, 别让 Qt 再 elide 一次
        option.textElideMode = Qt.ElideNone
        _drop_focus_frame(option)

    def paint(self, painter, option, index):
        model = index.model()
        if not isinstance(model, SnapshotGridModel) \
                or not model.is_time_column(index.column()):
            # 序号 / 标题两列: 默认画法 (文字与颜色由 model 给)
            super().paint(painter, option, index)
            return
        state = index.data(SNAPSHOT_STATE_ROLE)
        painter.save()
        painter.fillRect(option.rect, option.palette.base())
        if state is not None and state.status == 'done':
            pixmap = self.thumbnail(index.row(), index.column())
            if pixmap is not None and not pixmap.isNull():
                self._paint_pixmap(painter, option, pixmap)
                painter.restore()
                return
        text, color = self._glyph(state)
        if state is not None and state.status == 'failed':
            # 失败 '×' 用 **14pt 粗体** —— 与 Tk 原版一致
            # (Tk 版的失败字形同样是 14 号粗体)。
            # 失败这个状态得一眼看得见, 10pt 常规体不够显眼。
            painter.setFont(snapshot_fail_font())
        painter.setPen(color)
        painter.drawText(option.rect, Qt.AlignCenter, text)
        painter.restore()

    @staticmethod
    def _glyph(state: CellState | None) -> tuple[str, QColor]:
        """状态 → (文字, 颜色)。与现状一致: 待抽是灰 '…', 抽帧中蓝 '…',
        失败红 '×'。"""
        if state is None or state.status == 'idle':
            return '…', QColor('gray')
        if state.status == 'loading':
            return '…', QColor('blue')
        if state.status == 'failed':
            return '×', QColor('red')
        if state.status == 'empty':
            # 「查看已有截图」模式下没有旧图的格子 → **留空** (不是 '…')
            return '', QColor('gray')
        return '…', QColor('gray')

    @staticmethod
    def _paint_pixmap(painter, option, pixmap: QPixmap) -> None:
        """把缩略图按比例缩到单元格里居中画。"""
        rect = option.rect.adjusted(1, 1, -1, -1)
        if rect.width() <= 0 or rect.height() <= 0:
            return
        size = pixmap.size()
        if size.width() > rect.width() or size.height() > rect.height():
            size = size.scaled(rect.size(), Qt.KeepAspectRatio)
            pixmap = pixmap.scaled(size.width(), size.height(),
                                   Qt.KeepAspectRatio, Qt.SmoothTransformation)
        x = rect.x() + (rect.width() - size.width()) // 2
        y = rect.y() + (rect.height() - size.height()) // 2
        painter.drawPixmap(x, y, pixmap)


class TimeTokenEdit(QLineEdit):
    """时间点输入框 —— 双击**只选所在的那一段** (HH / MM / SS / frame)。

    整段全选的话改一个字段就得重打一遍 (现状是分段选的, 产品文档 §3.5)。

    定位用的是 QLineEdit 自己算出来的光标位置: 双击前 Qt 必先发一次
    mousePressEvent, 那一次已经把光标放到点击处最近的字符边界上了 ——
    比自己拿像素宽度换算准 (不同平台的 QLineEdit 内边距不一样)。
    """

    def mouseDoubleClickEvent(self, event) -> None:
        self.select_segment_at_cursor()
        event.accept()

    def select_segment_at_cursor(self) -> None:
        """按当前光标位置选中所在的那一段。"""
        text = self.text()
        if not text:
            return
        idx = self.cursorPosition()
        colons = [i for i, c in enumerate(text) if c == ':']
        if not colons:
            self.setSelection(0, len(text))
            return
        if idx <= colons[0]:
            start, end = 0, colons[0]
        elif len(colons) >= 2 and idx <= colons[1]:
            start, end = colons[0] + 1, colons[1]
        elif len(colons) >= 3 and idx <= colons[2]:
            start, end = colons[1] + 1, colons[2]
        else:
            start, end = colons[-1] + 1, len(text)
        # setSelection 的第二个参数是**长度** (旧版 select_range 是右开区间)
        self.setSelection(start, end - start)


# 拖动排序用的 MIME 类型 —— 只有本程序内部的时间点组之间用它搬来搬去
_TIMEPOINT_MIME = 'application/x-vdcheck-timepoint'


class _DragHandle(QWidget):
    """时间点组的**拖动手柄** (2026-12-05)。

    手柄是**单独的控件**, 不是整组都能拖:

    - 输入框里按下鼠标是**选文本** —— 跟拖动排序会打架
    - 删除按钮按下去是**删这一组** —— 不能当成拖动

    图案是**自己画的三个小横杠**, 不用文字 —— 字体里有没有那个符号
    各平台不一样 (Windows 的宋体就没有), 自己画最稳。
    """

    def __init__(self, row, parent=None):
        super().__init__(parent)
        self._row = row
        self._press_pos = None
        self.setFixedWidth(14)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip('按住拖动可调整时间点的顺序')

    # ---- 拖动 ----

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._press_pos is None or not (event.buttons() & Qt.LeftButton):
            return
        delta = event.position().toPoint() - self._press_pos
        limit = QApplication.startDragDistance()
        if abs(delta.x()) < limit and abs(delta.y()) < limit:
            return          # 还没到拖动的门槛 —— 当成普通点击
        self._press_pos = None
        self._row.begin_drag()

    def mouseReleaseEvent(self, event) -> None:
        self._press_pos = None
        super().mouseReleaseEvent(event)

    # ---- 画 ----

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        color = QColor('#9a9a9a') if self.isEnabled() else QColor('#c4c4c4')
        bar_h, gap, bar_w = 2, 3, 10
        total = bar_h * 3 + gap * 2
        y = (self.height() - total) // 2
        x = (self.width() - bar_w) // 2
        for _ in range(3):
            painter.fillRect(x, y, bar_w, bar_h, color)
            y += bar_h + gap


class TimePointRow(QWidget):
    """一个时间点组的**外壳** —— [手柄][类型标记][输入框][删除按钮]。

    整组做成**一个控件**才能整体拖动 (2026-12-05): 以前这三个控件是
    平铺在 layout 里的, 没有「一组」这个东西可以搬。
    组里的控件还是原来那几个, 位置和顺序都没变。
    """

    def __init__(self, kind: str, default: str, dialog, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.dialog = dialog
        self._drop_side = -1        # -1 没在拖 / 0 插到它左边 / 1 插到它右边
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        self.handle = _DragHandle(self)
        lay.addWidget(self.handle)
        self.label = None
        if kind == '逆':
            # 只有逆时间点有标记 —— 正的不加「正」字 (2026-11-04 用户要求);
            # 标记用 'R' (与文件名、表头一致)
            self.label = QLabel('R')
            self.label.setFixedWidth(12)
            self.label.setAlignment(Qt.AlignCenter)
            self.label.setStyleSheet('font-weight: bold;')
            lay.addWidget(self.label)
        self.edit = TimeTokenEdit(default)
        self.edit.setFixedWidth(110)
        lay.addWidget(self.edit)
        self.delete_btn = QPushButton('×')
        self.delete_btn.setFixedWidth(24)
        self.delete_btn.setToolTip('删除这个时间点')
        lay.addWidget(self.delete_btn)
        self.setAcceptDrops(True)

    # ---- 拖动 ----

    def begin_drag(self) -> None:
        """发起一次拖动 —— 负载里带上「我是第几个组」。"""
        index = self.dialog.group_index(self)
        if index < 0:
            return
        mime = QMimeData()
        mime.setData(_TIMEPOINT_MIME, str(index).encode('utf-8'))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(self.grab())
        drag.setHotSpot(self.handle.mapTo(self, self.handle.rect().topLeft()))
        drag.exec(Qt.MoveAction)

    def set_drop_side(self, side: int) -> None:
        """-1 不显示 / 0 插到左边 / 1 插到右边 (拖动时的插入指示线)。"""
        if side != self._drop_side:
            self._drop_side = side
            self.update()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(_TIMEPOINT_MIME):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if not event.mimeData().hasFormat(_TIMEPOINT_MIME):
            event.ignore()
            return
        # 落在左半边 → 插到它**前面**; 右半边 → 插到它**后面**
        self.set_drop_side(0 if event.position().x() < self.width() / 2 else 1)
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:
        self.set_drop_side(-1)
        event.accept()

    def dropEvent(self, event) -> None:
        side = 0 if event.position().x() < self.width() / 2 else 1
        self.set_drop_side(-1)
        if not event.mimeData().hasFormat(_TIMEPOINT_MIME):
            event.ignore()
            return
        src = int(bytes(event.mimeData().data(_TIMEPOINT_MIME)).decode('utf-8'))
        self.dialog.move_time_point(src, self, side)
        event.acceptProposedAction()

    # ---- 画 ----

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._drop_side < 0:
            return
        painter = QPainter(self)
        color = QColor('#3daee9')
        if self._drop_side == 0:
            painter.fillRect(0, 0, 3, self.height(), color)
        else:
            painter.fillRect(self.width() - 3, 0, 3, self.height(), color)


@dataclass
class TimePointGroup:
    """一个时间点: 类型 (正/逆) + 输入框 + 删除按钮。

    类型在**添加的时候**就定下 (2026-11-04 用户要求) —— 所以这里存的是
    一个静态标记标签, 不是下拉框。

    **正时间点没有标记标签** (2026-11-04 用户要求: 不用加「正」字);
    逆时间点有个 `R` 的标记 (标签 + 文件名 + 表头都用 R)。

    `gid` 是这一组的**稳定编号** (2026-12-05): 拖动排序时靠它认出
    「这一列原来对应哪个时间点」—— 列会换位置, 编号不会。
    """
    kind: str                       # '正' | '逆'
    label: QLabel | None            # 类型标记 (只有逆时间点有)
    edit: TimeTokenEdit             # 时间点输入框
    delete_btn: QPushButton         # 删除这一组
    row: TimePointRow               # 这一组的外壳 (拖动排序时搬它)
    gid: int = 0                    # 稳定编号

    def first_widget(self):
        """这一组最左边的控件 (标记标签, 没有就是输入框)。"""
        return self.label if self.label is not None else self.edit


class EnlargeDialog(QDialog):
    """放大查看窗口 —— **从磁盘重新加载** 640px 原图。

    不复用网格里那张 320px 缩略图 (省内存, 产品文档 §6 #25/#26)。
    """

    @staticmethod
    def _fit_size() -> tuple[int, int]:
        """能放进屏幕的最大尺寸 (左右留 10%, 上下留 20%)。

        屏幕取不到时给个保守的默认值。
        """
        screen = QApplication.primaryScreen()
        if screen is None:
            return 1600, 900
        avail = screen.availableGeometry()
        return (max(320, int(avail.width() * 0.9)),
                max(240, int(avail.height() * 0.8)))

    def __init__(self, parent, image_path: str, title: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setStyleSheet(
            'QDialog { background-color: #202020; }'
            'QLabel { color: #cccccc; }')
        root = QVBoxLayout(self)
        # 原图: 重新从磁盘读 (网格里只留了 320px 的缩略图)。
        # **内存里只留这一份** —— 之前是 QImage + QPixmap.fromImage(QImage),
        # 640×360 的图存了两份 (~1.8MB); Tk 原版只留一份 PhotoImage
        # (产品文档 §6 #25: 为省内存)。
        self._pixmap = QPixmap(image_path)
        label = QLabel()
        if not self._pixmap.isNull():
            # ⚠️ **大图要缩到屏幕放得下** (2026-12-05): 「人物海报」放大看
            # 的是**原分辨率**的图 (4K 就是 3840x2160, 竖屏 1080x1920) ——
            # 直接塞进 QLabel 会把弹窗撑到屏幕外, 图还被裁掉。
            # 定帧截图那边是 640px 的小图, 缩放是空操作, 行为不变。
            max_w, max_h = self._fit_size()
            if (self._pixmap.width() > max_w
                    or self._pixmap.height() > max_h):
                self._pixmap = self._pixmap.scaled(
                    max_w, max_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            label.setPixmap(self._pixmap)
        label.setAlignment(Qt.AlignCenter)
        root.addWidget(label)
        path_label = QLabel(image_path)
        path_label.setWordWrap(True)
        root.addWidget(path_label)
        close_btn = QPushButton('关闭')
        close_btn.clicked.connect(self.close)
        root.addWidget(close_btn)


def _snapshot_worker(files, tokens, output_dir, cancel_event, pause_event,
                     skip_cells, result_queue, parallel=None, backend=None):
    """抽帧的 worker (后台线程组)。

    **只往队列里放磁盘路径** —— QPixmap 非线程安全, 加载留给主线程。

    取消标志只在**格子之间**查: 已经在跑的 ffmpeg 不会被杀掉
    (产品文档 §6 #27)。暂停标志同理: 暂停 → 两格之间停住。

    skip_cells: 已经抽好的 {(行号, 时间点)} —— **跳过, 不重抽**
    (2026-11-04 用户要求)。按**时间点**而不是列号记 —— 列号会随
    增删时间点而移位, 时间点不会。

    **多路并行** (2026-11-28): 原来是**一条**线程串行跑完所有格子。
    现在是 `parallel` 条线程从**同一个任务队列**里取格子 —— 同一个格子
    只会被一条线程拿到 (队列取任务是原子的), 所以不会出现「两条线程
    同时写同一个 PNG」把文件写坏的情况 (那是 CLAUDE.md 里记过的老事故)。

    **文件名撞车**: 两个视频的元数据 title 相同时, 抽帧写出的文件名会
    一样 (生成端拿 `os.path.splitext(info.title)[0]` 当文件名)。串行时
    也就是「后写的盖掉先写的」—— 并行时会变成「两条线程同时写同一个
    文件」→ **PNG 写坏**。所以这里在**锁内**做「占位」: 同一个输出
    路径只被一条线程认领, 其余的换用 `名_1` / `名_2` 后缀。

    与主界面的「移动文件」同病同药 —— 那边用 `_1`/`_2` 后缀, 这边也是。

    `backend` (2026-11-28, GPU 硬件解码): 给一个 `video_core.HwBackend`
    就走 GPU 解码; None = 纯 CPU。
    - **单个文件失败** → `video_core.extract_frame` 自己会回退 CPU 重试
      (所以**单个**不支持硬解的文件不会拖累别人)。
    - **连续失败自动切 CPU**: 连续 `_GPU_FAIL_THRESHOLD` 次都失败, 说明
      这台机器/这批文件的 GPU 路径不通 → 剩下的**全走 CPU**, 免得每个
      文件都白花一次失败的开销 (~90ms)。
    """
    total = len(files) * len(tokens)
    workers = max(1, int(parallel if parallel is not None
                         else SNAPSHOT_PARALLEL))
    workers = min(workers, max(total, 1))

    # ---- 任务队列: 每格一个任务 ----
    task_q: queue.Queue = queue.Queue()
    for r, info in enumerate(files):
        for c, token in enumerate(tokens):
            task_q.put((r, c, token, info))

    # ---- 计数器 (多线程共享, 必须加锁) ----
    lock = threading.Lock()
    state = {'done': 0}
    # 已经认领过的输出路径 (归一化后) —— 防止两条线程写同一个文件
    claimed: set[str] = set()
    # GPU 连续失败次数 (达到阈值 → 剩下的切 CPU)
    state['gpu_fails'] = 0
    # 当前实际用的后端 (None = 已切到 CPU) —— 报告给主线程显示
    state['backend'] = backend
    # **已经测过「GPU 划不划算」的视频** (2026-11-30) —— 一个文件测一次
    state['measured'] = set()
    # **测完了** (measured 里是「已被认领」, bench_done 里是「已出结果」)
    # 两条线程同时撞上同一个文件时, 后来的那条要**等**前面的测完
    state['bench_done'] = set()
    # **实测下来 GPU 反而更慢的视频** → 这些文件走 CPU
    state['cpu_files'] = set()

    def _next_task():
        try:
            return task_q.get_nowait()
        except queue.Empty:
            return None

    def _run_one(r, c, token, info) -> None:
        """抽一格 → 往队列里报结果。**不碰**共享计数器 (调用方加锁)。"""
        if cancel_event.is_set():
            return        # 暂停中 → 停住 (当前这格还没开始, 不动它)
        while not pause_event.is_set():
            if cancel_event.is_set():
                return
            time.sleep(0.1)
        if cancel_event.is_set():
            return
        if (r, token) in skip_cells:
            # 已经截好了 → 不重抽 (算作已完成)
            with lock:
                state['done'] += 1
                done = state['done']
            result_queue.put(('progress', (done, total, info.title)))
            return
        result_queue.put(('cell_start', (r, c)))
        with lock:
            done = state['done']
        result_queue.put(('progress', (done, total, info.title)))
        try:
            # 正时间点 = 输入值; 逆时间点 = 视频时长 - 输入值。
            # 逆时间点超过片长 → ValueError → 那一格标失败。
            seconds = actual_seconds_for_token(
                token, info.frame_rate_fps, info.duration_seconds)
        except ValueError:
            result_queue.put(('cell_failed', (r, c)))
            with lock:
                state['done'] += 1
            return
        base = os.path.splitext(info.title)[0] or 'video'
        out_name = f"{base}_t{c + 1}_{time_token_to_string(token)}.png"        # **锁内认领输出路径** —— 撞车的两格不能写同一个文件。
        # 在锁里做「检查 + 占位」两步 (原子), 网络/磁盘 IO 在锁外。
        with lock:
            out_path = os.path.join(output_dir, out_name)
            key = os.path.normcase(os.path.abspath(out_path))
            n = 0
            while key in claimed:
                n += 1
                out_path = os.path.join(
                    output_dir, f"{base}_{n}_t{c + 1}_{time_token_to_string(token)}.png")
                key = os.path.normcase(os.path.abspath(out_path))
            claimed.add(key)
        # 用哪个后端抽这一格 —— **在锁里读** (另一条线程可能刚把 GPU 关掉)
        with lock:
            use_backend = state['backend']
            # **这个视频测过了没有?** (2026-11-30)
            path = info.full_path
            need_bench = False
            if path in state['measured']:
                measured = True
            else:
                # 占位 → 这一格负责测 (别人看到它在 measured 里就**等**)
                state['measured'].add(path)
                measured = False
                need_bench = True
        if use_backend is not None and not measured:
            # ⚠️ **实测这个文件用 GPU 快不快** (2026-11-30)
            #
            # 为什么: 用户实测 RTX 3060 上 GPU 反而**更慢** —— **硬件解码器
            # 不会「跳帧」**: ffmpeg 的 h264 **软件解码器**支持 `skip_frame`
            # → 输入 seek 时解到关键帧后, 中间的帧**不解码**直接扔掉;
            # 而**硬件解码器没这个能力** → 整个 GOP 的帧都得真的解出来。
            # 实测 (4K, 目标 20 秒处):
            #     GOP=25  帧: CPU 0.07s  vs GPU 0.14s
            #     GOP=750 帧: CPU 0.27s  vs GPU 3.72s   ← GOP 越大差越多
            # → **GPU 的耗时正比于 GOP 长度**, CPU 几乎不受影响。
            #
            # 测一次的成本: 两种策略各跑一遍 (~0.1~3s), 换来这个文件
            # 剩下的所有格子都走**快的那条**。同一个文件的各个时间点
            # 特性相同 → 测一次就够, 不必每格都测。
            #
            # ⚠️ 传**全部时间点** → 基准会用**最靠后的那个**去测 (最坏情况)。
            #    GPU 的耗时随位置单调上升, 测靠前的会**低估**代价 → 误判。
            if need_bench:
                # ⚠️ 传**全部时间点** → 基准会用**最靠后的那个**去测
                #    (最坏情况)。GPU 的耗时随位置单调上升, 测靠前的会
                #    **低估**代价 → 误判成「GPU 划算」。
                all_seconds = []
                for tok in tokens:
                    try:
                        all_seconds.append(actual_seconds_for_token(
                            tok, info.frame_rate_fps,
                            info.duration_seconds))
                    except ValueError:
                        pass          # 逆时间点超片长 → 那一格本来就失败
                if not all_seconds:
                    all_seconds = [seconds]
                # ⚠️ 用 `video_core.benchmark_extract_strategies` 而不是
                #    直接调 `_run_extract` —— 断言脚本把 `extract_frame`
                #    换成了假函数, 基准测试也要能**被换掉**。
                faster, _ = video_core.benchmark_extract_strategies(
                    path, all_seconds)
                with lock:
                    if not faster:
                        # GPU 不划算 → 这个文件走 CPU
                        state['cpu_files'].add(path)
                    state['bench_done'].add(path)
            else:
                # 别人正在测这个文件 → **等它测完** (最多等 60s)
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    with lock:
                        if path in state['bench_done']:
                            break
                    time.sleep(0.05)
            with lock:
                use_backend = state['backend']
                if path in state['cpu_files']:
                    use_backend = None
        if use_backend is None:
            # 纯 CPU → **不传 backend 参数**。
            #
            # ⚠️ 这不是多余的讲究: 断言脚本把 `video_qt.extract_frame`
            # 换成了**三个参数**的假函数 (`fake_extract(path, seconds,
            # out_path)`) —— 多传一个 `backend=None` 关键字会让它抛
            # TypeError, 那几轮抽帧就**一格都没抽出来**。
            # 所以 CPU 路径必须**原样**用三个参数调。
            ok = extract_frame(info.full_path, seconds, out_path)
        else:
            ok = extract_frame(info.full_path, seconds, out_path,
                               backend=use_backend)
        if ok:
            # 成功 → GPU 连续失败计数**清零**
            if use_backend is not None:
                with lock:
                    state['gpu_fails'] = 0
            result_queue.put(('cell_done', (r, c, out_path)))
        else:
            if use_backend is not None:
                # GPU 这格失败了 (extract_frame 内部已经回退过 CPU,
                # 还是失败 = 连 CPU 都抽不出来 → 这一格是真的失败)
                with lock:
                    state['gpu_fails'] += 1
                    fails = state['gpu_fails']
                    if fails >= _GPU_FAIL_THRESHOLD:
                        # 连续失败太多 → **关掉 GPU**, 剩下的走 CPU
                        state['backend'] = None
            result_queue.put(('cell_failed', (r, c)))
        with lock:
            state['done'] += 1

    def _worker_loop() -> None:
        while True:
            task = _next_task()
            if task is None:
                return
            r, c, token, info = task
            _run_one(r, c, token, info)

    threads = [threading.Thread(target=_worker_loop, daemon=True)
               for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    with lock:
        done = state['done']
        # 报告**实际用的**后端 —— 主线程拿它更新状态行
        # (GPU 连续失败被关掉时, 这里报的是 None = CPU)
        final_backend = state['backend']
    # ⚠️ **消息顺序很重要** (2026-11-30): `backend` / `gpu_error` 必须排在
    # `done` **前面** —— 主线程是按顺序处理队列的, 而 `_on_snap_done`
    # (在 `done` 时触发) 要用 `_active_backend` 显示 [GPU]/[CPU]、还要用
    # `_gpu_error` 弹窗说明原因。先放 `done` 的话, 那两个值都还是**旧的**
    # → 状态行显示错、弹窗也不会弹。
    if final_backend is None and backend is not None:
        # GPU 试过了但没成功 → 把原因带回去。用户报告「探测到 d3d11va
        # 但跑出来是 CPU」时, **这个才是要查的东西**。
        result_queue.put(('gpu_error', video_core.LAST_GPU_ERROR))
    result_queue.put(('backend', final_backend))
    result_queue.put(('done', (done, total, cancel_event.is_set())))


def _best_frames_worker(files, output_dir, cancel_event, result_queue,
                        limit_per_video=3, sample_fps=2.0, parallel=None,
                        exclude_subtitles=False, exclude_closed_eyes=False,
                        crop_blackbars=False):
    """「人物海报」的 worker (后台线程组)。

    ⚠️ 名字**不是** `_poster_worker` —— 那个名字已经被「下载海报」弹窗
    的下载 worker 占了 (两个完全不同的功能, 名字撞了会静默地调错)。

    每个**视频**一个任务 (不是每格一个) —— 一个视频内部是串行的
    (分析 → 选片 → 抽帧), 视频之间并行。

    消息:
      ('best_progress', (done, total, name))     处理到第几个视频
      ('best_stage', (row, name, stage, done))   现在在处理谁 / 哪个阶段
      ('best_result', (row, [paths], scores))    一个视频的结果
      ('best_failed', (row, reason))              这个视频失败了
      ('best_done', (done, total, cancelled))

    ⚠️ OpenCV **不是线程安全的** —— 每个 worker 线程各自建自己的
    YuNet 实例 (见 `video_poster._yunet_net` 的 thread-local), 不共用。
    """
    import video_poster as vp  # noqa: PLC0415 (惰性: 没装 OpenCV 也能启动 GUI)

    total = len(files)
    workers = max(1, int(parallel if parallel is not None
                         else POSTER_PARALLEL))
    workers = min(workers, max(total, 1))

    task_q: queue.Queue = queue.Queue()
    for r, info in enumerate(files):
        task_q.put((r, info))

    lock = threading.Lock()
    state = {'done': 0}
    # 已经认领过的输出路径 (归一化后) —— 防止两条线程写同一个文件
    claimed: set[str] = set()

    def _next_task():
        try:
            return task_q.get_nowait()
        except queue.Empty:
            return None

    def _claim_path(path: str) -> str:
        """在**锁内**认领一个输出路径 (撞名就加 _1 / _2 后缀)。

        与抽帧那边同一个套路 —— 两个视频的元数据 title 相同时会算出
        同一个文件名, 并行写会把 PNG 写坏。
        """
        with lock:
            if path not in claimed:
                claimed.add(path)
                return path
            base, ext = os.path.splitext(path)
            i = 1
            while True:
                cand = f'{base}_{i}{ext}'
                if cand not in claimed:
                    claimed.add(cand)
                    return cand
                i += 1

    def _stage(row: int, name: str, stage: str) -> None:
        """报一下「现在在处理哪个视频的哪个阶段」(2026-12-05)。

        以前状态行只有一句「正在分析…」—— 用户既不知道在处理**哪一条**,
        也不知道到了**哪个阶段**。这里把三个阶段都报出来:

        · `分析` —— 逐帧解码 + 人脸检测 + 打分 (最慢的一段)
        · `选片` —— 去重 + 排序
        · `出图` —— 导出原分辨率 PNG

        ⚠️ 视频之间是**并行**的 → 状态行只能显示「最近有动静的那个」。
        """
        with lock:
            done = state['done']
        result_queue.put(('best_stage', (row, name, stage, done)))

    def _run_one(r, info) -> None:
        if cancel_event.is_set():
            return
        _stage(r, info.title, '分析')
        try:
            cands, tracks, w, h = vp.analyze_video(
                info.full_path, sample_fps=sample_fps,
                # 只抽视频的**中间 70%** (2026-12-05) —— 片头片尾没什么
                # 可用画面, 连解码带分析都是白做。时长从 ffprobe 的结果来
                # (VideoInfo.duration_seconds); 没有就抽全片。
                duration_seconds=getattr(info, 'duration_seconds', None),
                # 「停止」在**分析途中**也生效 (2026-12-05) —— 以前要等
                # 整个视频分析完才停。
                cancel_event=cancel_event,
                # 「排除字幕」 (2026-12-05) —— 海报上有字幕很难看。
                # 全被踢光会自动退回全部 (不会一颗都不剩)。
                exclude_subtitles=exclude_subtitles,
                # 「排除闭眼」 (2026-12-05) —— 闭着眼的画面像睡着了。
                exclude_closed_eyes=exclude_closed_eyes,
                # 精筛阶段 (2026-12-05, Phase 2) —— 候选邻域加密重采样,
                # 状态行要能看出「现在在精筛」。
                stage_cb=lambda st: _stage(r, info.title, st),
                # 出图时裁掉黑边 (2026-12-05, Phase 3) —— 界面开关, 默认关
                crop_blackbars=crop_blackbars)
        except vp.AnalysisCancelled:
            # 用户点了「停止」—— **不算失败**, 也不计入进度
            return
        except Exception as exc:
            result_queue.put(('best_failed', (r, str(exc))))
            with lock:
                state['done'] += 1
                done = state['done']
            result_queue.put(('best_progress', (done, total, info.title)))
            return

        if cancel_event.is_set():
            return

        _stage(r, info.title, '选片')

        # ⚠️ **不再重算一遍分数** (2026-12-05): `analyze_video` 里已经带
        #    「出现时长」的加成算过一次了 —— 这里再算一遍结果**完全相同**
        #    (权重只取决于轨迹), 纯浪费。(旧代码用的是 `duration_weights`
        #    的 1.0~1.5 乘数, 还会被 `frame_score` 末尾的 clamp 吃掉。)
        picked = vp.select_best(cands, limit=limit_per_video)

        _stage(r, info.title, '出图')

        # 抽成**原分辨率**的 JPEG
        paths: list[str] = []
        scores: list[float] = []
        suspects: list[bool] = []
        # ⚠️ **基础名用「文件名主干」, 不用元数据 title** (2026-12-05):
        #    剧集的元数据 title 常常整季一样 → 同批里两个视频撞名 →
        #    第二张变成 `剧名_best1_1.jpg` (集数和海报序号混在一起)。
        #    文件名主干自带集号 → 天然不撞。
        base = os.path.splitext(os.path.basename(info.full_path))[0] or 'video'
        for i, fs in enumerate(picked, 1):
            if cancel_event.is_set():
                break
            out_path = _claim_path(os.path.join(
                output_dir, vp.poster_filename(base, i)))
            # ⚠️ **精筛阶段选中的帧直接写盘** (2026-12-05) —— 那一帧就是
            #    **被评分的那一帧** (构造上保证), 不用再按时间戳 re-seek 抽
            #    一遍 (那样抽出来的可能不是同一帧)。
            #    没有 jpeg (粗筛路径 / 老代码) → 退回按时间戳抽。
            written = False
            if getattr(fs, 'jpeg', None):
                try:
                    with open(out_path, 'wb') as fh:
                        fh.write(fs.jpeg)
                    written = os.path.exists(out_path)
                except OSError:
                    written = False
            if not written:
                written = vp.extract_frame_at(info.full_path, fs.timestamp,
                                             out_path)
            if written:
                paths.append(out_path)
                scores.append(fs.score)
                suspects.append(bool(getattr(fs, 'subtitle_suspect', False)))

        if paths:
            result_queue.put(('best_result', (r, paths, scores, suspects)))
        elif not picked:
            result_queue.put(('best_failed', (r, '没有找到合适的人物画面')))
        else:
            # 有候选帧但**原图写不出来** (目录不存在/没权限/磁盘满) ——
            # 这跟「画面里没有人物」是两回事, 别混成一句话 (2026-12-04)。
            result_queue.put(('best_failed', (r, '原图写不出来 (检查输出目录)')))
        with lock:
            state['done'] += 1
            done = state['done']
        result_queue.put(('best_progress', (done, total, info.title)))

    def _worker_loop() -> None:
        while True:
            task = _next_task()
            if task is None:
                return
            r, info = task
            _run_one(r, info)

    threads = [threading.Thread(target=_worker_loop, daemon=True)
               for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    with lock:
        done = state['done']
    result_queue.put(('best_done', (done, total, cancel_event.is_set())))


def _existing_worker(files, output_dir, cancel_event, result_queue):
    """扫描截图目录 + 解码已有截图 (后台线程)。

    只往队列里放 **QImage** 和磁盘路径 —— QPixmap 非线程安全, 贴图
    留给主线程 (QImage 是可重入的, 在这里解码安全)。

    消息:
      ('existing_progress', (phase, done, total, name))  phase = 'analyze' | 'load'
      ('existing_columns', (tokens,))      列 = 目录里实际存在的时间点
      ('existing_cell', (row, col, qimage, path))
      ('existing_empty', (row, col))       这个 (视频, 时间点) 没有旧图
      ('existing_done', (matched, found, ncols))

    **队列是限长的** —— 主线程跟不上时这里被憋住 (背压), 内存不涨。
    """
    def report(phase, done, total, name=''):
        result_queue.put(('existing_progress', (phase, done, total, name)))

    # --- 阶段 1: 分析 (扫目录 + 解析文件名) ---
    # 节流: 每 16 个文件或每 0.1s 报一次 (队列不必被塞爆)
    state = {'n': 0, 't': 0.0}

    def on_progress(done, total):
        now = time.monotonic()
        if done == total or done - state['n'] >= 16 or now - state['t'] >= 0.1:
            state['n'] = done
            state['t'] = now
            report('analyze', done, total)

    snaps = scan_existing_snapshots(output_dir, progress=on_progress)
    if cancel_event.is_set():
        return
    if not snaps:
        # 一张合规的都没有 → 网格原样不动, 只报个话
        result_queue.put(('existing_done', (0, 0, 0)))
        return

    # --- 阶段 2: 匹配 ---
    tokens = sorted({s.token for s in snaps}, key=time_token_sort_key)
    result_queue.put(('existing_columns', (tokens,)))
    plan = []
    for r, info in enumerate(files):
        # base 与生成截图文件时**完全同一个字符串** —— 标题取不到就
        # 回退文件名, 两边都走 VideoInfo.title, 所以天然对齐。
        base = os.path.splitext(info.title)[0] or 'video'
        by_token = match_snapshots(snaps, base)
        for c, token in enumerate(tokens):
            plan.append((r, c, by_token.get(token)))
    total_load = sum(1 for item in plan if item[2] is not None)

    # --- 阶段 3: 加载 (解码) ---
    report('load', 0, total_load)
    matched = 0
    for r, c, sf in plan:
        if cancel_event.is_set():
            return
        if sf is None:
            result_queue.put(('existing_empty', (r, c)))
            continue
        image = QImage(sf.path)
        if image.isNull():
            # 图坏了 → 当作没有 (留空), 不报错
            result_queue.put(('existing_empty', (r, c)))
            continue
        # 同上: 装进框里 (竖屏别按宽度缩) —— 见 set_thumbnail
        image = image.scaled(SNAPSHOT_MEM_W, SNAPSHOT_MEM_H,
                             Qt.KeepAspectRatio, Qt.SmoothTransformation)
        result_queue.put(('existing_cell', (r, c, image, sf.path)))
        matched += 1
        report('load', matched, total_load, files[r].title)
    result_queue.put(('existing_done', (matched, len(snaps), len(tokens))))


def strip_last_component(path: str) -> str:
    """去掉路径的**最后一段**, 返回它的上级目录 (没有上级 → 返回 '')。

    ⚠️ 用 `os.path.dirname` 不行: 它只认**本平台**的分隔符 —— 在 macOS
    上 `os.path.dirname('D:\\\\x\\\\snapshot')` 返回 '' (不认反斜杠),
    而这个路径恰恰是 win32 上 `snapshot_dest_for` 生成的。所以这里
    **两种分隔符都认**, 跨平台都对。

    'D:\\\\x\\\\snapshot' → 'D:\\\\x'
    '/a/b/snapshot'     → '/a/b'
    'snapshot'          → ''      (本来就没有上级)
    """
    trimmed = path.rstrip('/\\')
    for sep in ('/', '\\'):
        idx = trimmed.rfind(sep)
        if idx >= 0:
            return trimmed[:idx]
    return ''


class PosterPanel(QWidget):
    """「人物海报」模式的面板 —— 装在定帧截图弹窗里 (2026-12-02)。

    和定帧截图**共用一个弹窗**: 视频列表是同一份 (`self._files`),
    切换模式不用重新选文件。用户在两种模式之间可以来回切。

    面板内容:
      · 一行: 出图数 + 粗筛采样 + 排除字幕/闭眼/黑边
      · 一行: 海报地址
      · 中间: 预览区 (每个视频一行, 最多 5 张缩略图)
      · 底部: 状态行 + 进度条 (复用弹窗的)
    """

    #: 预览缩略图的尺寸 (内存里只留这个尺寸, 放大时从磁盘重读原图)
    #:
    #: ⚠️ **缩略图要「装进」这个框, 不是「缩到同样宽」** (2026-12-05):
    #: `scaledToWidth(320)` 遇到**竖屏**海报 (1080x1920) 会变成 320x569,
    #: 塞进 180px 高的格子 → **上下被裁掉, 只剩中间三分之一**。
    #: 改成按比例「装下」→ 竖屏是 101x180 (整张都在, 只是窄)。
    PREVIEW_W = 320
    PREVIEW_H = 180

    def __init__(self, parent, files: list[VideoInfo], output_dir: str,
                 dialog=None):
        super().__init__(parent)
        # ⚠️ 弹窗要**显式传进来** —— 面板被塞进 QStackedWidget 之后,
        #    `parent.parent()` 拿到的可能是 None (构造时还没 addWidget)。
        #    而且 `parent.parent()` 指的是 stack 不是弹窗 —— 靠猜很脆。
        self._dialog = dialog
        self._files = list(files)
        self._output_dir = output_dir
        # {视频下标: [(图片路径, 评分, 是否「可能含字幕」), ...]}
        self._results: dict[int, list[tuple[str, float, bool]]] = {}
        self._failed: dict[int, str] = {}
        self._state = 'idle'      # idle / running / done
        self._cancel = threading.Event()
        self._queue: queue.Queue = queue.Queue(maxsize=20)
        self._thread = None
        self._preview_labels: list[QLabel] = []
        #: **上一次跑的时候用的那套参数** (2026-12-06) —— 参数改了不当即
        #: 生效, 拿它跟当前值比就知道「有没有待生效的改动」。
        #: None = 还没跑过。
        self._applied: tuple | None = None
        #: 上一次跑出来的**每视频张数** —— 预览格数跟着它走, 不是跟着旋钮
        #: 走 (改了旋钮但没重跑 → 预览区还是上次的样儿)。
        self._applied_limit: int | None = None

        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        # === 第一行: 参数 ===
        # ⚠️ **参数改了不当即生效** (2026-12-06 用户要求) —— 改完要重新点
        #    「开始精选」才生效。所以每次改完都会:
        #    · 弹一个「参数已更改」的提示 (面板里 + 状态行)
        #    · 预览区**恢复成上一次跑出来的样子** (格数跟着上次的结果走,
        #      不是跟着旋钮走) —— 否则「改一下就少了两张海报」看着像出 bug
        row = QHBoxLayout()
        row.addWidget(QLabel('出图数'))
        self.limit_spin = QSpinBox()
        self.limit_spin.setRange(1, 5)
        self.limit_spin.setValue(3)
        self.limit_spin.setToolTip(
            '每个视频最多出几张海报 (1~5)。\n'
            '⚠️ **改了不会当即生效** —— 要重新点「开始精选」才生效。')
        row.addWidget(self.limit_spin)
        row.addWidget(QLabel('张'))

        row.addSpacing(15)
        row.addWidget(QLabel('粗筛采样:'))
        self.sample_spin = QDoubleSpinBox()
        self.sample_spin.setRange(0.2, 10.0)
        self.sample_spin.setSingleStep(0.5)
        self.sample_spin.setValue(1.0)
        self.sample_spin.setSuffix(' 帧/秒')
        self.sample_spin.setToolTip(
            '**粗筛**阶段每秒采样几帧 —— 越高越不容易漏掉好画面, 但越慢。\n'
            '1 帧/秒 对绝大多数视频够用 (只抽视频的中间 70%)。\n'
            '候选出来之后还会在候选附近**加密重采样** (固定 8 帧/秒), '
            '所以这里不用调太高。\n'
            '⚠️ **改了不会当即生效** —— 要重新点「开始精选」才生效。')
        row.addWidget(self.sample_spin)

        row.addSpacing(15)
        # 「排除字幕」(2026-12-05) —— 海报上带字幕很难看。
        # 勾上 = 明显有字幕的帧**不进候选池**; 不勾 = 只在打分时扣分
        # (排序上照样排在干净帧后面)。
        # ⚠️ 全被踢光会自动退回全部 —— 不会因为「每帧都有字幕」就一颗
        #    都不剩 (那会弹出「没有找到合适的人物画面」)。
        self.subtitle_check = QCheckBox('排除字幕')
        self.subtitle_check.setChecked(True)
        self.subtitle_check.setToolTip(
            '不要挑带字幕 (烧录在画面里的字) 的画面。\n'
            '勾上 = 明显有字幕的直接跳过; 不勾 = 只在打分时扣分。\n'
            '⚠️ **改了不会当即生效** —— 要重新点「开始精选」才生效。')
        row.addWidget(self.subtitle_check)

        row.addSpacing(15)
        # 「排除闭眼」(2026-12-05) —— 闭着眼的画面当海报像睡着了。
        # 判据是启发式的 (YuNet 的眼睛关键点 + 暗块高度), 所以给个开关。
        self.closed_eye_check = QCheckBox('排除闭眼')
        self.closed_eye_check.setChecked(True)
        self.closed_eye_check.setToolTip(
            '不要挑画面里的人全都闭着眼的画面。\n'
            '闭一只眼的不算 (另一只还睁着)。\n'
            '⚠️ **改了不会当即生效** —— 要重新点「开始精选」才生效。')
        row.addWidget(self.closed_eye_check)

        row.addSpacing(15)
        # 「裁掉黑边」 (2026-12-05, Phase 3) —— 电影/电视剧源常带黑边。
        # ⚠️ **默认不勾**: 裁了画面比例会变 (16:9 的电影源 → 2.4:1),
        #    有人喜欢保留黑边 (那是电影院的观感), 有人不要 → 交给用户选。
        #    ⚠️ 不管勾不勾, **判据都按「有效画面」算** (黑边不该参与
        #    亮度/边缘密度/景别/构图中心的计算)。
        self.blackbar_check = QCheckBox('裁掉黑边')
        self.blackbar_check.setChecked(False)
        self.blackbar_check.setToolTip(
            '出图时把画面四周的黑边裁掉。\n'
            '⚠️ 裁了画面比例会变 (16:9 的电影源 → 2.4:1)。\n'
            '不管勾不勾, 选图时都按「有效画面」算。\n'
            '⚠️ **改了不会当即生效** —— 要重新点「开始精选」才生效。')
        row.addWidget(self.blackbar_check)

        row.addSpacing(15)
        # 「参数已更改」的提示 (2026-12-06) —— 参数改了不当即生效,
        # 得让用户知道「要重新点开始精选」。
        self._pending_hint = QLabel('参数已更改 —— 重新点「开始精选」生效')
        self._pending_hint.setStyleSheet('color: #E67E22;')
        self._pending_hint.setVisible(False)
        row.addWidget(self._pending_hint)
        row.addStretch(1)
        root.addLayout(row)

        # === 第二行: 海报地址 ===
        # ⚠️ **单独一行** (2026-12-06 用户要求) —— 原来跟参数挤在同一行,
        #    路径框被压得很窄。
        row2 = QHBoxLayout()
        row2.addWidget(QLabel('海报地址:'))
        self.output_edit = QLineEdit(self._output_dir)
        self.output_edit.setToolTip(
            '海报输出目录 —— 只有点「开始精选」时才建这个目录。\n'
            '⚠️ **改了不会当即生效** —— 要重新点「开始精选」才生效。')
        row2.addWidget(self.output_edit, 1)
        self.browse_btn = QPushButton('浏览')
        self.browse_btn.clicked.connect(self._browse_output_dir)
        row2.addWidget(self.browse_btn)
        root.addLayout(row2)

        # === 中间: 预览区 ===
        self.preview_box = QVBoxLayout()
        self.preview_box.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        holder.setLayout(self.preview_box)
        scroll.setWidget(holder)
        root.addWidget(scroll, 1)

        # 每个视频一行
        self._preview_rows: list[QHBoxLayout] = []
        for idx, info in enumerate(self._files):
            line = QHBoxLayout()
            title = QLabel(info.title)
            title.setMinimumWidth(220)
            title.setMaximumWidth(260)
            title.setToolTip(info.full_path)
            line.addWidget(title)
            self._preview_rows.append(line)
            self._preview_labels.append([])
            self.preview_box.addLayout(line)
        self.preview_box.addStretch(1)
        # 预览格的数量**跟着「出图数」走** (2026-12-04) —— 以前固定
        # 3 格, 但那个参数允许到 5 → 第 4/5 张写到磁盘却看不见、点不到。
        # ⚠️ 但跟的是「**上次跑出来的**出图数」, 不是旋钮当前值 (2026-12-06):
        #    参数改了不当即生效 → 旋钮变了但还没重跑时, 预览区应该还是
        #    上次的样子 (否则「改一下就少了两张」看着像出 bug)。
        self._refresh_slots()
        # ⚠️ **每一个参数都接到同一个槽上** —— 改任何一个都要提示
        #    「要重新点开始精选才生效」。
        self.limit_spin.valueChanged.connect(self._on_setting_changed)
        self.sample_spin.valueChanged.connect(self._on_setting_changed)
        self.subtitle_check.toggled.connect(self._on_setting_changed)
        self.closed_eye_check.toggled.connect(self._on_setting_changed)
        self.blackbar_check.toggled.connect(self._on_setting_changed)
        self.output_edit.textChanged.connect(self._on_setting_changed)

    # ---- 参数: 「改了要重新点开始精选才生效」 ----

    def _current_settings(self) -> tuple:
        """当前旋钮/勾选框上的值 (用来跟「上次跑的」比)。"""
        return (self.limit_spin.value(),
                round(self.sample_spin.value(), 4),
                self.subtitle_check.isChecked(),
                self.closed_eye_check.isChecked(),
                self.blackbar_check.isChecked(),
                self.output_edit.text().strip())

    def _on_setting_changed(self, *_args) -> None:
        """任何一个参数变了 → 提示「要重新点开始精选才生效」。

        ⚠️ **不当即生效** (2026-12-06 用户要求): 改参数**只是改了下一次的
        配方**, 现在的结果/预览**一动不动** —— 要重新点「开始精选」才生效。
        """
        # 预览格回到「上次跑出来的」那个数 (没跑过就跟着旋钮)
        self._refresh_slots()
        self._update_pending_hint()

    def _update_pending_hint(self) -> None:
        """显示/隐藏「参数已更改」的提示, 并通知状态行。"""
        if self._applied is None:
            pending = False
        else:
            pending = self._current_settings() != self._applied
        try:
            self._pending_hint.setVisible(pending)
        except RuntimeError:
            return                      # 面板已经被关掉了
        if self._dialog is not None:
            try:
                self._dialog._on_poster_pending(pending)
            except (AttributeError, RuntimeError):
                pass

    def _refresh_slots(self) -> None:
        """按「当前该显示几个格子」重排预览区。"""
        count = (self._applied_limit if self._applied_limit is not None
                 else self.limit_spin.value())
        self._set_slot_count(count)

    def _make_slot(self, row: int, slot: int) -> QLabel:
        """造一个预览格 (缩略图 + 点击放大)。"""
        lbl = QLabel('…')
        lbl.setFixedSize(self.PREVIEW_W, self.PREVIEW_H)
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet('QLabel { background: #2a2a2a; color: #888; }')
        # 点击 → 放大 (和定帧截图的格子一个交互)
        lbl.mousePressEvent = self._make_click_handler(row, slot)
        return lbl

    def _set_slot_count(self, count: int) -> None:
        """把每行的预览格数量调成 `count` (多了删、少了补)。"""
        for row, (line, labels) in enumerate(
                zip(self._preview_rows, self._preview_labels)):
            while len(labels) < count:
                lbl = self._make_slot(row, len(labels))
                line.addWidget(lbl)
                labels.append(lbl)
            while len(labels) > count:
                lbl = labels.pop()
                line.removeWidget(lbl)
                lbl.setParent(None)
                lbl.deleteLater()
            self._paint_row(row)

    def _make_click_handler(self, row: int, index: int):
        """给某个预览格造一个点击处理函数 (闭包记住 row/index)。"""
        def handler(event):
            self.enlarge(row, index)
        return handler

    def _browse_output_dir(self) -> None:
        dlg = QFileDialog.getExistingDirectory(
            self, '选择海报输出目录', self.output_edit.text())
        if dlg:
            self.output_edit.setText(dlg)

    # ---- 运行 ----

    def set_state(self, state: str) -> None:
        self._state = state

    def start(self, output_dir: str) -> None:
        """开始处理。返回 False 表示开不了 (比如没装 OpenCV)。"""
        if self._state == 'running':
            return False
        import video_poster as vp  # noqa: PLC0415

        if not vp.opencv_available():
            QMessageBox.warning(
                self, '缺少 OpenCV',
                '「人物海报」需要 OpenCV。\n\n'
                '请安装:\n'
                '  pip install "opencv-contrib-python-headless>=4.8,<5"\n\n'
                '注意必须是 4.x —— OpenCV 5 移除了人脸检测相关的部分功能。')
            return False
        if not vp.yunet_model_available():
            QMessageBox.warning(
                self, '缺少模型',
                f'找不到人脸检测模型:\n{vp.yunet_model_path()}\n\n'
                '请重新构建 (build.bat) —— 模型会被打进 exe。')
            return False

        self._output_dir = output_dir
        self._results.clear()
        self._failed.clear()
        self._cancel.clear()
        self._state = 'running'
        self._queue = queue.Queue(maxsize=20)
        # ⚠️ **这一套参数就是「本次生效」的那一套** (2026-12-06) ——
        #    记下来, 之后旋钮一改就能算出「有没有待生效的改动」。
        #    预览格数也按它重排 (格数 = 上次跑出来的张数)。
        self._applied = self._current_settings()
        self._applied_limit = self.limit_spin.value()
        self._refresh_slots()
        self._update_pending_hint()
        # ⚠️ **轮询定时器得自己开** (2026-12-05 修): 它是**弹窗**的, 由
        #    定帧截图那条路 (`_start_snap`) 和「查看已有截图」那条路
        #    (`_on_view_existing`) 负责 start/stop —— 人物海报这条路
        #    以前**没人开** → 消息永远不被消费 → 图是出出来了 (worker
        #    自己跑), 但状态行一直停在「正在分析…0%」、预览格一直空着。
        #    而只要用户先跑过一次定帧截图, 那个定时器已经被 stop 掉了
        #    → 人物海报的状态**永远**不动。
        self._dialog._poll_timer.start()
        # 参数在**开跑那一刻**就定死了 (worker 拿的是快照) → 跑的过程中
        # 不让改, 免得界面上的格数和实际产出的张数对不上。
        # ⚠️ **每一个会喂给 worker 的控件都要禁** (2026-12-06 补): 以前
        #    「裁掉黑边」和输出地址**没禁** → 跑的过程中改了不生效, 用户
        #    以为改了 (出来的东西却不是那样)。
        self.limit_spin.setEnabled(False)
        self.sample_spin.setEnabled(False)
        self.subtitle_check.setEnabled(False)
        self.closed_eye_check.setEnabled(False)
        self.blackbar_check.setEnabled(False)
        self.output_edit.setEnabled(False)
        self.browse_btn.setEnabled(False)
        for labels in self._preview_labels:
            for lbl in labels:
                # 先图后字 —— `setPixmap` 会清掉文字 (见 _paint_row 的注释)
                lbl.setPixmap(QPixmap())
                lbl.setText('…')
        self._thread = threading.Thread(
            target=self._run, daemon=True,
            args=(self._output_dir, self.limit_spin.value(),
                  self.sample_spin.value(), self._queue, self._cancel,
                  self.subtitle_check.isChecked(),
                  self.closed_eye_check.isChecked(),
                  self.blackbar_check.isChecked()))
        self._thread.start()
        return True

    def _run(self, output_dir, limit, sample_fps, q, cancel_event,
             exclude_subtitles=False, exclude_closed_eyes=False,
             crop_blackbars=False) -> None:
        """后台线程 —— 只往队列里放**磁盘路径**, QPixmap 留给主线程。"""
        # ⚠️ 建目录**必须走主窗口的那个口子** —— 全项目只有 4 个地方能建
        #    目录 (ensure_snapshot_dir / ensure_poster_dir / _move_files /
        #    _on_download), 扫描和浏览阶段一个都不许建 (产品文档 §6 #10)。
        try:
            self._dialog._main.ensure_poster_dir(output_dir)
        except (OSError, ValueError, AttributeError) as exc:
            q.put(('best_failed', (-1, str(exc))))
            q.put(('best_done', (0, len(self._files), True)))
            return
        try:
            _best_frames_worker(self._files, output_dir, cancel_event, q,
                                limit_per_video=limit, sample_fps=sample_fps,
                                exclude_subtitles=exclude_subtitles,
                                exclude_closed_eyes=exclude_closed_eyes,
                                crop_blackbars=crop_blackbars)
        except Exception as exc:                        # noqa: BLE001
            # ⚠️ **必须有兜底** (2026-12-06): worker 整个炸掉时不会发
            #    `best_done` → 界面上的参数控件**永远灰着**, 界面看着像
            #    卡死了。宁可报个错, 也要把界面还回去。
            q.put(('best_failed', (-1, f'人物海报出错: {exc}')))
            q.put(('best_done', (0, len(self._files), True)))

    def cancel(self) -> None:
        self._cancel.set()

    def handle_message(self, msg) -> bool:
        """处理一条 worker 消息。返回 True 表示这条被消费了。"""
        kind = msg[0]
        if kind == 'best_progress':
            done, total, name = msg[1]
            self._dialog._on_poster_progress(done, total, name)
            return True
        if kind == 'best_stage':
            row, name, stage, done = msg[1]
            self._set_row_stage(row, stage)
            self._dialog._on_poster_stage(name, stage, done)
            return True
        if kind == 'best_result':
            payload = msg[1]
            row, paths, scores = payload[0], payload[1], payload[2]
            # ⚠️ 第四个元素 = 「可能含字幕」标记 (兜底选出来的帧)
            flags = payload[3] if len(payload) > 3 else [False] * len(paths)
            self._results[row] = [(p, s, f) for p, s, f in zip(paths, scores, flags)]
            self._paint_row(row)
            return True
        if kind == 'best_failed':
            row, reason = msg[1]
            if row >= 0:
                self._failed[row] = reason
                labels = self._preview_labels[row]
                for lbl in labels:
                    lbl.setText('无')
            else:
                self._dialog._on_poster_error(reason)
            return True
        if kind == 'best_done':
            done, total, cancelled = msg[1]
            self._state = 'done'
            self.limit_spin.setEnabled(True)
            self.sample_spin.setEnabled(True)
            self.subtitle_check.setEnabled(True)
            self.closed_eye_check.setEnabled(True)
            self.blackbar_check.setEnabled(True)
            self.output_edit.setEnabled(True)
            self.browse_btn.setEnabled(True)
            self._dialog._on_poster_done(done, total, cancelled)
            return True
        return False

    def _set_row_stage(self, row: int, stage: str) -> None:
        """把当前阶段写进那一行的**第一个空格子**里 (2026-12-05)。

        状态行只能显示**一个**视频 (视频之间是并行的) → 每一行自己
        显示自己的阶段, 才看得出「哪几条在动、动到哪一步」。

        只写**第一个**空格 —— 三个格子都写一遍「分析中…」太吵。
        """
        if not (0 <= row < len(self._preview_labels)):
            return
        labels = self._preview_labels[row]
        items = self._results.get(row, [])
        for i, lbl in enumerate(labels):
            if i < len(items):
                continue          # 已经有图了 → 往后找
            lbl.setText(f'{stage}中…')
            return

    def _paint_row(self, row: int) -> None:
        """把某个视频的结果贴到预览区。"""
        labels = self._preview_labels[row]
        items = self._results.get(row, [])
        for i, lbl in enumerate(labels):
            if i < len(items):
                path, score = items[i][0], items[i][1]
                # 第三个元素 = 「可能含字幕」标记 (旧的结果只有两元组)
                suspect = len(items[i]) > 2 and bool(items[i][2])
                pix = QPixmap(path)
                if not pix.isNull():
                    # 按比例**装进**预览框 (不是「缩到同样宽」) ——
                    # 竖屏海报 (1080x1920) 缩到 320 宽是 569 高, 直接塞进
                    # 180px 的格子会被裁掉上下 (只剩中间三分之一)。
                    scaled = pix.scaled(self.PREVIEW_W, self.PREVIEW_H,
                                        Qt.KeepAspectRatio,
                                        Qt.SmoothTransformation)
                    # ⚠️ **「可能含字幕」角标** (2026-12-05): 兜底选出来的
                    #    帧 (全片都有字幕时挑的最不坏的那张) 要标出来 ——
                    #    「无字幕」是硬需求, 但不是每段素材都做得到, 得让
                    #    用户知道这一张**可能**有字幕。
                    tip = f'{os.path.basename(path)}\n评分 {score * 100:.1f}'
                    if suspect:
                        _p = QPainter(scaled)
                        _p.fillRect(0, 0, 46, 18, QColor(255, 140, 0))
                        _p.setPen(QColor(255, 255, 255))
                        _f = QFont(self.font())
                        _f.setPointSize(8)
                        _p.setFont(_f)
                        _p.drawText(3, 14, '字幕?')
                        _p.end()
                        tip += '\n⚠ 可能含字幕（这一段找不到完全没字幕的画面）'
                    lbl.setPixmap(scaled)
                    lbl.setToolTip(tip)
                else:
                    lbl.setText('读不出')
            else:
                # ⚠️ **顺序要紧**: `setPixmap` 会**清掉文字** (Qt 的
                #    QLabel::setPixmap 会 clearContents) → 先图后字,
                #    「…」这个占位符才真的显示得出来 (以前 setText 在前,
                #    被 setPixmap 一抹 → 空格子, 什么提示都没有)。
                lbl.setPixmap(QPixmap())
                lbl.setText('…')

    def enlarge(self, row: int, index: int) -> None:
        """点击预览 → 放大看原图 (从磁盘重读)。"""
        items = self._results.get(row, [])
        if index >= len(items):
            return
        # ⚠️ 结果是**三元组** (路径, 评分, 「可能含字幕」标记) —— 2026-12-05
        #    加角标时改的, 这里以前还按二元组解包 → ValueError → **点放大
        #    一点反应都没有** (打包版看不到报错)。
        path, score = items[index][0], items[index][1]
        dlg = EnlargeDialog(self, path,
                             f'{os.path.basename(path)}  评分 {score * 100:.1f}')
        dlg.exec()


class SnapshotDialog(QDialog):
    """定帧截图弹窗 (模态)。

    布局与现状一致:
      顶部: 截图地址 + 「浏览」+「开始截图」
      第二行: 时间点输入 (N 个) + 「+」
      中间: 文件 × 时间点 的网格
      底部: 状态文字 + 进度条

    抽帧跑在**普通后台线程**里 (不是 QThread): 弹窗可以在抽帧途中被关掉,
    而 QThread 随 dialog 一起析构会 abort (QThread: Destroyed while thread
    is still running)。普通 daemon 线程没有这个坑 —— 关窗后它把当前这一帧
    抽完就退出, **已启动的 ffmpeg 不会被杀** (产品文档 §6 #27)。
    """

    def __init__(self, main, files: list[VideoInfo], output_dir: str,
                 default_time_tokens: tuple[str, ...] =
                 ('00:00:07:24', '00:00:08:00', '00:01:00:00'),
                 default_time_kinds: tuple[str, ...] = ('正', '正', '逆')):
        super().__init__(main)
        self._main = main
        self._files = list(files)
        self._output_dir = output_dir
        self._tokens = list(default_time_tokens)
        # 每个时间点的类型 (正/逆)。默认三个里**前两个正、第 3 个逆**
        # (2026-11-04 用户要求)。
        self._kinds = list(default_time_kinds)
        # 时间点组的**稳定编号** (2026-12-05 拖动排序用): 拖动时列会
        # 换位置, 编号不动 —— 靠它把「网格的列」和「界面上的时间点」
        # 对上号。
        self._tp_gid = 0
        # 网格当前的时间点列**分别对应哪个组** (按列序)。空 = 网格的列
        # 跟界面上的时间点对不上 (「查看已有截图」的列来自**目录**),
        # 这时拖动排序不去动网格。
        self._tp_col_gids: list[int] = []
        self._state = 'idle'          # idle / running / paused / done
        self._pause = threading.Event()   # 没 set = 暂停中
        self._pause.set()                  # 默认「在跑」
        # 时间点被改动后「继续」→ 让当前这轮跑完, 跑完自动再起一轮
        # (见 _resume_snapshot)
        self._restart_after_done = False
        self._failed_count = 0
        self._cells_processed = 0
        self._total = len(self._files) * len(self._tokens)
        # 本轮实际用的硬件解码后端 (None = 纯 CPU) —— 状态行要显示它
        # (2026-11-28 GPU 加速)
        self._active_backend = None
        # GPU 试过了但没成功时的**原因** (2026-11-30) —— 抽帧结束时弹窗
        # 显示。空 = GPU 没问题 (或者压根没用 GPU)。
        self._gpu_error = ''
        # 「清除截图」用的两个标志:
        #   _cleared   —— 清除刚执行过。抽帧线程可能**正在抽**某一格, 那一格
        #                 随后报上来时直接删掉、不往界面上贴 (见 _mark_done)。
        #   _clear_msg —— 清除的汇总文案, 收尾 (_on_snap_done) 时贴回状态行。
        self._cleared = False
        self._clear_msg = ''
        self._closed = False
        self._close_confirmed = False   # 关窗二次确认: 确认过一次就记住
        self._cancel = threading.Event()
        self._worker_thread = None
        self._result_queue: queue.Queue = queue.Queue()
        # 「查看已有截图」那条路: 独立的队列 (限长 → 背压) 与取消标志
        self._loading_existing = False
        self._existing_cancel = threading.Event()
        self._existing_queue: queue.Queue = queue.Queue(maxsize=20)
        self._existing_thread = None
        # 「人物海报」模式 (2026-12-02) —— 和定帧截图**共用这个弹窗**。
        # _poster_mode = 'snapshot' (默认) | 'poster'
        self._poster_mode = 'snapshot'
        self._poster_panel: PosterPanel | None = None
        # 人物海报的状态行 (2026-12-05): 进度 + 「现在在处理谁、哪个阶段」
        self._poster_done = 0            # 已处理完几个视频
        self._poster_total = len(self._files)
        self._poster_current = ''        # 当前在处理的视频名
        self._poster_stage = ''          # 当前阶段 (分析 / 选片 / 出图)
        self._poster_stopping = False    # 用户点了「停止」→ 状态行别再跳
        self._poster_pending = False     # 参数改了但还没重跑 (2026-12-06)

        self.setWindowTitle('定帧截图')
        self.setModal(True)
        # 宽度按「3 个时间点的缩略图一屏放得下」算:
        #   序号 45 + 标题 300 + 3 × 时间点列 328 = 1329px
        # 窗口宽 = 列宽总和 + 边距 12 + 纵向滚动条 18 = 1359 → 取 1380
        # (余量 ~21px)。1200 那个旧值只能放下 2 个时间点 (1057px),
        # 第 3 个会被挤到横向滚动条外面去。
        self.resize(1380, 700)
        self._build_widgets()

    # ---- 界面 ----

    def _build_widgets(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(5, 5, 5, 5)
        root.setSpacing(4)

        # === 顶部: 截图地址 + 浏览 + 开始截图 ===
        row1 = QHBoxLayout()
        row1.addWidget(QLabel('截图地址:'))
        self.output_edit = QLineEdit(self._output_dir)
        row1.addWidget(self.output_edit, 1)
        browse_btn = QPushButton('浏览')
        browse_btn.clicked.connect(self._browse_output_dir)
        row1.addWidget(browse_btn)
        # 「使用 GPU」(2026-11-28 用户拍板, 2026-11-30 改文案,
        # **2026-12-05 默认不勾**): 默认**不勾** —— 硬解不一定更快
        # (见 CLAUDE.md 的「GPU 硬件解码」一节: 硬件解码器不会跳帧, 长 GOP
        # 的文件走 GPU 反而慢好几倍), 默认走 CPU 才是稳的那条路。
        # 想用的时候自己勾上; 勾了但探测不到后端 → 自动回退 CPU。
        #
        # ⚠️ 文案是「使用 GPU」(**不带「加速」**) —— 2026-11-30 用户要求改的。
        #    顺带说一句: 「加速」这个词本来也不准确 —— GPU 有时反而**更慢**
        #    (见 CLAUDE.md 的「GPU 硬件解码」一节: 硬件解码器不会跳帧)。
        self.gpu_check = QCheckBox('使用 GPU')
        self.gpu_check.setChecked(False)
        self.gpu_check.setToolTip(
            '用显卡硬解抽帧 (默认不勾 —— 硬解不一定更快)。\n'
            '不支持时自动回退到 CPU。')
        row1.addWidget(self.gpu_check)
        # 「查看已有截图」在「开始截图」左边 —— 两个按钮职责分明:
        # 后者抽帧 (覆盖旧文件), 前者**只读**, 把上次截的图翻出来看。
        self.view_existing_btn = QPushButton('查看已有截图')
        self.view_existing_btn.clicked.connect(self._on_view_existing)
        row1.addWidget(self.view_existing_btn)
        # 「清除截图」: 把界面上的截图抹掉 + 删掉对应的磁盘文件
        # (2026-11-13 用户要求)。默认灰 —— 界面上没有截图时没什么可清的。
        self.clear_btn = QPushButton('清除截图')
        self.clear_btn.setToolTip('清掉界面上的截图, 并删除对应的截图文件')
        self.clear_btn.clicked.connect(self._on_clear_snapshots)
        self.clear_btn.setEnabled(False)
        row1.addWidget(self.clear_btn)
        # 「人物海报」(2026-12-02): 切到「自动挑出含主要人物、画面干净、
        # 有美感的画面」的模式。**和定帧截图共用这个弹窗** —— 视频列表
        # 是同一份, 切换模式不用重新选文件。
        self.poster_btn = QPushButton('人物海报')
        self.poster_btn.setToolTip(
            '自动挑出含主要人物、画面干净、有美感的画面 (每个视频 1-3 张)')
        self.poster_btn.clicked.connect(self._on_poster_mode)
        row1.addWidget(self.poster_btn)
        self.action_btn = QPushButton('开始截图')
        self.action_btn.clicked.connect(self._on_action_btn)
        row1.addWidget(self.action_btn)
        # 「开始精选」—— 只在「人物海报」模式出现 (和「开始截图」互斥)
        self.poster_action_btn = QPushButton('开始精选')
        self.poster_action_btn.clicked.connect(self._on_poster_action)
        self.poster_action_btn.setVisible(False)
        row1.addWidget(self.poster_action_btn)
        root.addLayout(row1)

        # === 第二行: 时间点输入 ===
        # ⚠️ 整行装在一个 **QWidget 容器**里 —— layout 本身没有 setVisible,
        #    切到「人物海报」模式时要把这一整行藏起来 (layout 做不到)。
        self._tp_container = QWidget()
        row2 = QHBoxLayout(self._tp_container)
        row2.setContentsMargins(0, 0, 0, 0)
        row2.addWidget(QLabel('时间点:'))
        # 入口装在自己的 layout 里 —— 新增的入口总是排在「+」按钮前面
        self._tp_layout = QHBoxLayout()
        self._tp_layout.setContentsMargins(0, 0, 0, 0)
        self._tp_layout.setSpacing(5)
        row2.addLayout(self._tp_layout)
        # 余量给这一块 —— 不给的话 QHBoxLayout 会把多出来的宽度**分给
        # 「时间点:」标签**, 标签的格子被撑到近 1000px, 时间点入口就被
        # 推到行的最右边去了 (用户 2026-10-30 反馈)。
        # 加了 stretch 之后: 入口紧挨「时间点:」标签, 「+」仍在最右 ——
        # 与 Tk 版一致 (Tk 里 entries 装在一个 expand=True 的 frame 里,
        # frame 内的 entry 靠左, 「+」pack 在 frame 之后 → 落在最右)。
        row2.addStretch(1)
        # 「+」是**带菜单**的: 点它先选类型 (正/逆), 再加时间点
        # (2026-11-04 用户要求: 类型在添加的时候选)。
        self.add_btn = QPushButton('+')
        self.add_btn.setFixedWidth(30)
        add_menu = QMenu(self)
        add_menu.addAction('正时间点').triggered.connect(
            lambda: self._add_time_token_entry('00:00:00:00', '正'))
        add_menu.addAction('逆时间点').triggered.connect(
            lambda: self._add_time_token_entry('00:00:00:00', '逆'))
        self.add_btn.setMenu(add_menu)
        row2.addWidget(self.add_btn)
        root.addWidget(self._tp_container)
        self._tp_groups: list[TimePointGroup] = []
        for tok, kind in zip(self._tokens, self._kinds):
            self._add_time_token_entry(tok, kind)

        # === 中间: 网格 (定帧截图模式) / 海报面板 (人物海报模式) ===
        #
        # 两个面板**轮流显示** —— 用 QStackedWidget 切, 位置不动。
        self.stack = QStackedWidget()
        self.model = SnapshotGridModel(self._files, self)
        self.delegate = SnapshotDelegate(self)
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setItemDelegate(self.delegate)
        self.view.setShowGrid(False)
        self.view.setSelectionMode(QAbstractItemView.NoSelection)
        self.view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.view.clicked.connect(self._on_cell_clicked)
        # 行高必须**装得下缩略图** —— 之前没设, 用的是 Qt 默认的 30px,
        # _paint_pixmap 把 320x180 的缩略图等比缩到 53x30 显示 (1/6 大小)。
        # 网格的行 = 文件, 每行含序号/标题/各时间点格 → 行高对所有列生效。
        self.view.verticalHeader().setDefaultSectionSize(SNAPSHOT_ROW_H)
        # 用户拖表头改标题列宽 → 模型跟着改 (2026-12-16)
        # ⚠️ 只能接**一次** —— `_sync_columns()` 会被调用好几遍
        # (构造 / 开始截图 / 查看已有截图), 接多次就重复触发。
        self.view.horizontalHeader().sectionResized.connect(
            self._on_section_resized)
        self.stack.addWidget(self.view)
        # 海报面板 (2026-12-02) —— 构造**不建目录**, 只记默认路径
        self._poster_panel = PosterPanel(
            self, self._files, self._poster_default_dir(), dialog=self)
        self.stack.addWidget(self._poster_panel)
        root.addWidget(self.stack, 1)

        # === 底部: 状态文字 + 进度条 ===
        row3 = QVBoxLayout()
        self.status_label = QLabel('就绪 — 点「开始截图」开始')
        row3.addWidget(self.status_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, max(self._total, 1))
        row3.addWidget(self.progress)
        root.addLayout(row3)

        self._sync_columns()
        self._update_clear_btn()
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(100)
        self._poll_timer.timeout.connect(self._poll_queue)

    def _sync_columns(self) -> None:
        """列宽: 序号 45 / 标题 300(**可拖**) / 每个时间点 328。"""
        header = self.view.horizontalHeader()
        header.setMinimumSectionSize(20)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        # 标题列**可拖动调整** (2026-12-16 用户要求) —— 序号列 (45px) 与
        # 时间点列 (328 = 320px 缩略图 + 8) 仍固定: 序号是行号, 拖它没
        # 意义; 时间点列的宽度是**按缩略图尺寸算的**, 拖宽了图反而被缩
        # 小、拖窄了图被切掉。
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        self.view.setColumnWidth(0, SNAPSHOT_IDX_W)
        # ⚠️ 宽度取**模型里的值** (默认 300), 不是常量 —— 重建列时
        # (点「开始截图」/「查看已有截图」) 就**不会**把用户拖出来的
        # 宽度冲回 300。
        self.view.setColumnWidth(1, self.model.title_width)
        for c in range(len(self.model.time_tokens)):
            header.setSectionResizeMode(c + 2, QHeaderView.Fixed)
            self.view.setColumnWidth(c + 2, SNAPSHOT_CELL_W)

    def _on_section_resized(self, section: int, old_size: int,
                             new_size: int) -> None:
        """view → model: 用户拖表头改了标题列宽 → 模型跟着改。

        少了这条, 模型里的宽度就陈旧了, 标题文字还按旧宽度截断。

        ⚠️ 只有**标题列** (section 1) 可拖 → 别的 section 直接忽略
        (序号列/时间点列是 Fixed, 但 `setColumnWidth` 也会发信号)。
        """
        if section != 1:
            return
        self.model.set_title_width(new_size)

    # ---- 人物海报模式 (2026-12-02) ----

    def _poster_default_dir(self) -> str:
        """海报的默认输出目录 = 截图目录的同级 `poster` 目录。

        截图地址是 `<父目录>\\snapshot` → 海报是 `<父目录>\\poster`
        (两者**并列**, 都在 `<父目录>` 下面)。

        ⚠️ 只剥**一层** (2026-12-04): 以前剥了两层 → 落到父目录的**父**
        目录, 比文档说的高了一层 (`<扫描目录>\\poster` 变成了
        `<扫描目录的父目录>\\poster`)。
        """
        import video_poster as vp  # noqa: PLC0415
        parent = strip_last_component(self._output_dir)
        return vp.poster_dest_for(parent) if parent else self._output_dir

    def _on_poster_mode(self) -> None:
        """点「人物海报」→ 切到海报模式 (再点一次切回来)。"""
        if self._poster_mode == 'poster':
            self._poster_mode = 'snapshot'
            self.stack.setCurrentIndex(0)
            self.setWindowTitle('定帧截图')
            self.poster_btn.setText('人物海报')
            self.action_btn.setText('开始截图')
            self.action_btn.setVisible(True)
            self.poster_action_btn.setVisible(False)
            self._tp_container.setVisible(True)
            self.status_label.setText('就绪 — 点「开始截图」开始')
            return

        self._poster_mode = 'poster'
        self.stack.setCurrentIndex(1)
        self.setWindowTitle('人物海报')
        self.poster_btn.setText('返回定帧截图')
        self.action_btn.setVisible(False)
        self.poster_action_btn.setVisible(True)
        self._tp_container.setVisible(False)
        # ⚠️ 参数改了还没重跑 → 状态行要说清楚 (2026-12-06)
        if self._poster_pending:
            self.status_label.setText('参数已更改 —— 重新点「开始精选」生效')
        else:
            self.status_label.setText('就绪 — 点「开始精选」开始')
        self.progress.setRange(0, max(len(self._files), 1))

    def _on_poster_action(self) -> None:
        """点「开始精选」。"""
        panel = self._poster_panel
        if panel is None:
            return
        if panel._state == 'running':
            panel.cancel()
            # ⚠️ 「正在停止…」要**压住**后面陆续来的阶段消息 ——
            #    否则状态行会在「正在停止…」和「正在精选 …」之间来回跳
            self._poster_stopping = True
            self.status_label.setText('正在停止…')
            return
        out_dir = panel.output_edit.text().strip()
        if not out_dir:
            QMessageBox.warning(self, '缺少海报地址', '请先选一个输出目录。')
            return
        if panel.start(out_dir):
            self._poster_done = 0
            self._poster_total = len(self._files)
            self._poster_current = ''
            self._poster_stage = ''
            self._poster_stopping = False
            self._update_poster_status()
            self.progress.setRange(0, max(len(self._files), 1))
            self.progress.setValue(0)

    def _update_poster_status(self) -> None:
        """人物海报的状态行 = 进度 + **现在在处理谁、到哪个阶段**。

        以前只有一句「正在分析…」—— 既不知道在处理**哪一条**视频, 也
        不知道到了**哪个阶段** (分析 / 选片 / 出图)。
        """
        if self._poster_stopping:
            self.status_label.setText('正在停止…')
            return
        # ⚠️ **参数改了但还没重跑** (2026-12-06) —— 参数**不当即生效**,
        #    要重新点「开始精选」。状态行得说清楚, 否则用户以为改了没用。
        if self._poster_pending and self._poster_mode == 'poster' \
                and self._poster_idle():
            self.status_label.setText('参数已更改 —— 重新点「开始精选」生效')
            return
        text = f'正在精选 {self._poster_done}/{self._poster_total}'
        if self._poster_current:
            text += f' ({self._poster_current} · {self._poster_stage})'
        self.status_label.setText(text)

    def _poster_idle(self) -> bool:
        """海报面板现在没在跑 (空闲 / 刚跑完)。"""
        panel = self._poster_panel
        return panel is None or panel._state != 'running'

    def _on_poster_pending(self, pending: bool) -> None:
        """面板报告「参数改了, 还没重跑」。

        ⚠️ **参数改了不当即生效** (2026-12-06 用户要求) —— 改旋钮只是改
        了下一次的配方, 现在跑出来的结果和预览**一动不动**, 要重新点
        「开始精选」才生效。状态行和面板里都要提示, 否则用户以为改了没用。
        """
        self._poster_pending = bool(pending)
        self._update_poster_status()

    def _on_poster_stage(self, name: str, stage: str, done: int) -> None:
        """worker 报「现在在处理 {name} 的 {stage} 阶段」。"""
        self._poster_current = name
        self._poster_stage = stage
        self._poster_done = done
        self._update_poster_status()

    def _on_poster_progress(self, done: int, total: int, name: str) -> None:
        self.progress.setValue(done)
        self._poster_done = done
        self._poster_total = total
        self._update_poster_status()

    def _on_poster_done(self, done: int, total: int, cancelled: bool) -> None:
        panel = self._poster_panel
        n = sum(len(v) for v in panel._results.values()) if panel else 0
        self._poster_stopping = False
        if cancelled:
            self.status_label.setText(f'已停止（处理了 {done}/{total}，产出 {n} 张）')
        else:
            self.status_label.setText(f'精选完成：处理 {total} 个视频，产出 {n} 张')
        self._stop_poll_if_idle()

    def _stop_poll_if_idle(self) -> None:
        """没有后台任务了就停掉轮询定时器。

        ⚠️ 三条后台路**共用**这一个定时器 (定帧截图抽帧 / 查看已有截图 /
        人物海报) → 谁收尾谁不能直接停 —— 得先看看**别的**路是不是还在跑
        (2026-12-05: 人物海报跑着的时候切回定帧截图抽帧, 抽帧一收尾就把
        定时器停了 → 人物海报的消息从此没人消费, 状态永远不动)。
        """
        if self._state == 'running' or self._loading_existing:
            return
        panel = self._poster_panel
        if panel is not None and panel._state == 'running':
            return
        self._poll_timer.stop()

    def _on_poster_error(self, reason: str) -> None:
        QMessageBox.warning(self, '人物海报出错', reason)

    def _on_poster_cell_clicked(self, row: int, index: int) -> None:
        """点预览 → 放大。"""
        panel = self._poster_panel
        if panel is not None:
            panel.enlarge(row, index)

    @property
    def _tp_entries(self) -> list[TimeTokenEdit]:
        """各组的时间点输入框 (按顺序) —— 给断言脚本用。"""
        return [group.edit for group in self._tp_groups]

    def _add_time_token_entry(self, default: str = '00:00:00:00',
                               kind: str = '正') -> None:
        """加一个时间点 (一组: 手柄 + 类型标记 + 输入框 + 删除按钮)。

        类型在**添加的时候**定下 —— 之后只有「删掉重来」能换类型。

        整组装在一个 `TimePointRow` 里 (2026-12-05) —— 有了外壳才能
        整体拖动排序。
        """
        self._tp_gid += 1
        row = TimePointRow(kind, default, self, self._tp_container)
        self._tp_layout.addWidget(row)
        self._tp_groups.append(
            TimePointGroup(kind=kind, label=row.label, edit=row.edit,
                           delete_btn=row.delete_btn, row=row,
                           gid=self._tp_gid))
        row.delete_btn.clicked.connect(lambda: self._delete_time_point(row.edit))

    def _delete_time_point(self, edit: TimeTokenEdit) -> None:
        """删掉一个时间点 —— **默认的也能删** (2026-11-04 用户要求)。"""
        for group in list(self._tp_groups):
            if group.edit is not edit:
                continue
            self._tp_layout.removeWidget(group.row)
            group.row.setParent(None)
            group.row.deleteLater()
            self._tp_groups.remove(group)
            return

    # ---- 拖动排序 (2026-12-05) ----

    def group_index(self, row: TimePointRow) -> int:
        """这一组在列表里的下标 (拖动的负载里带的就是它)。"""
        for i, group in enumerate(self._tp_groups):
            if group.row is row:
                return i
        return -1

    def move_time_point(self, src_index: int, target_row: TimePointRow,
                        side: int) -> None:
        """把第 `src_index` 组挪到 `target_row` 的左边 (side=0) / 右边 (side=1)。

        网格的列也跟着换顺序 —— 换的是**列的先后**, 缩略图留在原来的
        时间点上。
        """
        groups = self._tp_groups
        if not (0 <= src_index < len(groups)):
            return
        dst = self.group_index(target_row)
        if dst < 0:
            return
        if side:
            dst += 1
        # 落在自己身上 (或紧挨着自己的那一侧) → 不用动
        if dst == src_index or dst == src_index + 1:
            return
        group = groups.pop(src_index)
        if dst > src_index:
            dst -= 1          # 前面少了一个, 插入位置跟着往前挪
        groups.insert(dst, group)
        # 布局里也跟着挪 —— layout 里的顺序就是界面上的顺序
        self._tp_layout.removeWidget(group.row)
        self._tp_layout.insertWidget(dst, group.row)
        # ⚠️ layout 的**几何**默认要等下一次事件循环才更新 —— 这里
        #    立刻 activate 一下, 免得拖完看着「没动」(下一轮才跳)。
        self._tp_layout.activate()
        self._reorder_grid_columns()

    def _reorder_grid_columns(self) -> None:
        """拖动排序后, 网格的时间点列跟着换顺序。

        只有**网格的列确实对应界面上的时间点**时才动 (「查看已有截图」
        的列来自目录, 对不上号 → 不动)。

        ⚠️ **这一轮还在跑 (或暂停中) 时不动列** —— worker 手里的列号是
        起跑时那一版 (按 token 列表 enumerate 出来的), 中途换列会把
        抽好的图贴错格子。列留到下一轮重建。
        """
        if self._state in ('running', 'paused'):
            return
        col_gids = self._tp_col_gids
        if len(col_gids) < 2:
            return
        group_pos = {g.gid: i for i, g in enumerate(self._tp_groups)}
        # 还在界面上的列 (被删掉的组留在原位, 不参与排序)
        live = [c for c in range(len(col_gids)) if col_gids[c] in group_pos]
        if len(live) < 2:
            return
        live_sorted = sorted(live, key=lambda c: group_pos[col_gids[c]])
        order = list(range(len(col_gids)))
        for slot, c in zip(live, live_sorted):
            order[slot] = c
        if order == list(range(len(col_gids))):
            return
        self.model.reorder_time_columns(order)
        self.delegate.reorder_columns(order)

    # ---- 截图地址 ----

    def _ask_directory(self, title: str) -> str:
        """选文件夹对话框 (取消时返回空串)。"""
        return QFileDialog.getExistingDirectory(self, title)

    def _browse_output_dir(self) -> None:
        """「浏览」选的是**父目录**, 下面套一层 snapshot。

        目录本身**不建** —— 等点「开始截图」才建 (产品文档 §6 #10)。
        """
        folder = self._ask_directory('选择截图存放文件夹')
        if folder:
            self.output_edit.setText(snapshot_dest_for(folder))

    # ---- 查看已有截图 ----

    def _on_view_existing(self) -> None:
        """把截图目录里**已有**的图按「视频标题 + 时间点」回填进网格。

        只读: 不抽帧、不写文件、不建目录。
        时间点列**取自目录** (目录里实际存在哪些时间点就建哪些列) ——
        与上方输入框无关 (输入框是「开始截图」用的)。

        扫描与解码跑在**后台线程**里 (界面全程可动), 底栏状态行实时
        报「分析中 N/M」→「加载中 K/T (视频名)」。
        """
        if self._state == 'running' or self._loading_existing:
            return
        output_dir = self.output_edit.text().strip()
        if not output_dir:
            QMessageBox.warning(self, '提示', '请先设置截图地址。')
            return
        if not os.path.isdir(output_dir):
            # **不建目录** —— 建目录只有 ensure_snapshot_dir 一个口子,
            # 这个按钮只读, 不该在「查看」时创建目录。
            self.status_label.setText(f'截图地址不存在: {output_dir}')
            return
        self._loading_existing = True
        self._existing_cancel.clear()
        self.view_existing_btn.setEnabled(False)
        self.action_btn.setEnabled(False)
        self._update_clear_btn()   # 加载中不给「清除截图」
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.status_label.setText('分析中 0/0 个文件')
        # **限长队列** —— 主线程跟不上时工作线程被憋住 (背压),
        # 解码好的图不会在队列里堆成几百兆。
        self._existing_queue = queue.Queue(maxsize=20)
        self._existing_thread = threading.Thread(
            target=_existing_worker,
            args=(self._files, output_dir, self._existing_cancel,
                  self._existing_queue),
            daemon=True,
        )
        self._existing_thread.start()
        self._poll_timer.start()

    # ---- 清除截图 (2026-11-13) ----

    def _update_clear_btn(self) -> None:
        """「清除截图」的可用性: **界面上确实有截图**且**没有抽帧在进行**。

        「有截图」= 模型里有 status=='done' 的格子。这条规则覆盖:
          · 抽帧完成
          · 已暂停 (抽着的这轮还活着, 但可以清)
          · 中途取消 (状态回了 idle, 画面还留在界面上)
          · 「查看已有截图」加载完 (状态还是 idle, 画面是从磁盘读来的)
        抽帧进行中 (worker 正在往目录里写) **不给清** —— 否则会一边删
        一边写。已有截图在加载中同理 (它正在往网格里贴图)。

        清完按钮自动变灰 —— 界面上没截图了, 没什么可清的。
        """
        if self._state == 'running' or self._loading_existing:
            self.clear_btn.setEnabled(False)
            return
        self.clear_btn.setEnabled(bool(self._collect_shown_snapshots()))

    def _collect_shown_snapshots(self) -> list[tuple[int, int, str]]:
        """网格里**显示着**的截图 → [(行号, 列号, 文件路径)]。

        只收 status=='done' 的格子 —— 失败格 (红 '×') 与 empty 格
        (空白) 不是截图, 没有对应的文件。
        """
        out: list[tuple[int, int, str]] = []
        tokens = self.model.time_tokens
        for r in range(self.model.rowCount()):
            for c in range(len(tokens)):
                state = self.model.cell_state(r, c + 2)
                if state is None or state.status != 'done':
                    continue
                if not state.image_path:
                    continue
                out.append((r, c + 2, state.image_path))
        return out

    def _on_clear_snapshots(self) -> None:
        """清除截图: 抹掉界面上的截图 + 删掉对应的磁盘文件。

        **只删界面上显示的那些**截图的文件 —— 截图地址目录里别的图片
        (别的视频、别的时间点) 看不见, 就不碰 (2026-11-13 用户要求)。

        暂停中点它 → **这一轮抽帧就此结束**。抽帧线程只能往前走, 已经
        跑过的那几格没法回头重抽 —— 结束掉最干净: 状态回 idle, 按钮回
        「开始截图」, 可以重新完整跑一轮 (全部重抽、覆盖写)。
        """
        if self._state == 'running' or self._loading_existing:
            return
        # 先把积压的消息处理掉 —— 「刚抽完还没记进模型」的那一格,
        # 不然它的文件没被算进要删的清单里 (留下一个孤儿文件)。
        self._drain_pending()
        targets = self._collect_shown_snapshots()
        if not targets:
            return
        paths = unique_snapshot_paths([path for _, _, path in targets])
        paused = self._state == 'paused'
        extra = '\n\n暂停中的抽帧将结束。' if paused else ''
        answer = QMessageBox.question(
            self, '确认清除',
            f'将删除 {len(paths)} 个截图文件:\n'
            f'{self.output_edit.text().strip()}{extra}\n\n'
            '界面上的截图也会一并清除。确定吗?',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        failed = self._delete_snapshot_files(paths)
        self._clear_shown_snapshots(targets)
        msg = (f'已清除 {len(targets)} 张截图 '
               f'(删除 {len(paths) - len(failed)} 个文件)')
        if failed:
            msg += f', {len(failed)} 个失败'
        self._clear_msg = msg
        self.status_label.setText(msg)
        if paused:
            # 结束这一轮 —— worker 醒来后发现取消标志, 抽完当前这格就退出。
            # _cleared 置上: 它随后报上来的那一格直接删掉, 不往界面贴。
            self._cleared = True
            self._restart_after_done = False
            self._cancel.set()
            self._pause.set()      # 叫醒在暂停等待里的工作线程
        else:
            # 没有抽帧线程要收尾 —— 汇总文案直接贴状态行就完了, 别留在
            # _clear_msg 里 (否则下一轮跑完时会被当成「刚清除过」)。
            self._clear_msg = ''
        self._update_clear_btn()

    def _delete_snapshot_files(self, paths: list[str]) -> list[tuple[str, str]]:
        """删文件 → 返回失败清单 [(路径, 原因)]。

        `FileNotFoundError` **不算失败** —— 那个文件已经被手动删过了
        (或者被同一个文件的两格重复引用, 已经删过一次)。
        """
        failed: list[tuple[str, str]] = []
        for path in paths:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                failed.append((path, str(e)))
        return failed

    def _clear_shown_snapshots(self, targets: list[tuple[int, int, str]]) -> None:
        """把已抽好的格子擦回「待抽」状态 (缩略图缓存 + 单元格状态)。

        失败格 (红 '×') 与 empty 格 (空白) **不动** —— 它们不是截图。
        """
        for row, col, _path in targets:
            self.delegate.clear_thumbnail(row, col)
            self.model.mark_idle(row, col)
        self._cells_processed = 0
        self.progress.setValue(0)

    # ---- 状态机 ----

    def _on_action_btn(self) -> None:
        """「开始截图」/「截图中」/「继续截图」。

        idle/done → 起新一轮; running → **暂停**; paused → **继续**。
        (2026-11-04 用户要求: 暂停后继续, 已经截好的不重抽。)

        暂停只置标志 —— **已启动的 ffmpeg 不会被杀** (产品文档 §6 #27)。
        """
        if self._state == 'running':
            self._pause_snapshot()
            return
        if self._state == 'paused':
            self._resume_snapshot()
            return
        if self._loading_existing:
            # 「查看已有截图」还在加载 → 不许同时抽帧 (两者都要重建网格,
            # 会打架)。按钮本来就禁着, 这里只是兜底。
            return
        self._start_snap(resume=False)

    def _start_snap(self, resume: bool = False) -> None:
        """校验 → 建目录 → 重建网格 → 起 worker。

        resume=True（从「已暂停」继续）：**已经截好的不重抽** ——
        跳过的是「(文件, 时间点)」这一对（不是列号 —— 列号会随增删时间点
        移位，时间点不会），所以新增的时间点、改了值的时间点都照常抽。
        """
        # 每个时间点带上它的类型: 逆的加 'R' 前缀 (从片尾往片头数)
        tokens = self._current_tokens()
        if not tokens:
            QMessageBox.warning(self, '提示', '请输入至少一个时间点。')
            return
        for token in tokens:
            try:
                parse_time_token(token, 30.0)     # fps 只做语法校验
            except ValueError as e:
                QMessageBox.critical(self, '错误', f"时间点格式错误: {e}")
                return
        output_dir = self.output_edit.text().strip()
        if not output_dir:
            QMessageBox.warning(self, '提示', '请先设置截图地址。')
            return
        # **建目录只有一个口子** —— 主窗口的 ensure_snapshot_dir。
        # 弹窗自己不 os.makedirs (「扫描/浏览阶段绝不建目录」那条规矩,
        # qt-snapshot 断言里有一条**模块级**扫描盯着这件事)。
        try:
            output_dir = self._main.ensure_snapshot_dir(output_dir)
        except OSError as e:
            QMessageBox.critical(self, '错误', f"无法创建截图地址:\n{e}")
            return

        # 网格重建前, 把已截好的记下来 (按「行 + 时间点」) —— 继续时
        # 重建网格会把状态清掉, 得贴回去。
        # 先把积压的消息处理掉 —— 不然「刚抽完还没记进模型」的那一格
        # 会被重抽一遍。
        if resume:
            self._drain_pending()
        saved = self._collect_done_cells() if resume else {}

        self._tokens = tokens
        self.model.set_time_tokens(tokens)
        # 网格的列 ↔ 界面上的时间点 对上号 (拖动排序时靠它换列序)
        self._tp_col_gids = [g.gid for g in self._tp_groups
                             if g.edit.text().strip()]
        self.delegate.clear_thumbnails()
        self._sync_columns()
        # 贴回已截好的缩略图 (重建网格把状态清了)
        self._cells_processed = self._restore_done_cells(saved)
        self._cancel.clear()
        self._pause.set()                        # 默认「在跑」
        self._failed_count = 0
        self._total = len(self._files) * len(tokens)
        self.progress.setRange(0, max(self._total, 1))
        self.progress.setValue(self._cells_processed)
        self._state = 'running'
        self.action_btn.setText('截图中')
        self._set_time_points_enabled(False)
        self.output_edit.setEnabled(False)
        # 抽帧期间「查看已有截图」也锁掉 —— 它会重建网格, 与正在写入的
        # 抽帧结果打架 (而且那时候看旧的也没意义)。
        self.view_existing_btn.setEnabled(False)
        self._update_clear_btn()   # 抽帧中不给「清除截图」

        # ---- GPU 后端 (2026-11-28) ----
        # 「使用 GPU 加速」勾了 + 探测到可用后端 → 走 GPU; 否则纯 CPU。
        # 探测不到 (非 Windows / 没编硬解 / 没显卡) → None = CPU。
        backend = None
        if self.gpu_check.isChecked():
            backends = detect_hw_backends()
            if backends:
                backend = backends[0]
        self._active_backend = backend
        # GPU 模式的并行路数**比 CPU 少** (GPU 解码器实例数有上限)
        parallel = SNAPSHOT_PARALLEL_GPU if backend is not None \
            else SNAPSHOT_PARALLEL

        self._result_queue = queue.Queue()
        self._worker_thread = threading.Thread(
            target=_snapshot_worker,
            args=(self._files, tokens, output_dir, self._cancel, self._pause,
                  set(saved.keys()), self._result_queue),
            kwargs={'parallel': parallel, 'backend': backend},
            daemon=True,
        )
        self._worker_thread.start()
        self._poll_timer.start()

    # ---- 暂停 / 继续 ----

    def _pause_snapshot(self) -> None:
        """暂停抽帧 —— 正在跑的那一格抽完就停, 不再开始下一格。

        暂停期间**时间点可以改**（能新增 / 删除 / 改值）—— 继续时按新的
        来: 没动过的已截好的不重抽, 新增/改了的照常抽。
        """
        self._drain_pending()        # 先把积压的消息处理掉 (模型要是最新的)
        if self._state != 'running':
            return                   # 刚好在这之前就抽完了
        self._state = 'paused'
        self._pause.clear()          # 工作线程在两格之间看到没 set 就停下
        self.action_btn.setText('继续截图')
        self._set_time_points_enabled(True)
        self.status_label.setText('已暂停 — 点「继续截图」继续')
        self._update_clear_btn()     # 暂停时可以「清除截图」(它会结束这一轮)

    def _current_tokens(self) -> list[str]:
        """当前时间点入口里的值 → token 列表 (逆的带 R 前缀, 空的跳过)。"""
        out: list[str] = []
        for group in self._tp_groups:
            value = group.edit.text().strip()
            if not value:
                continue
            out.append(('R' + value) if group.kind == '逆' else value)
        return out

    def _resume_snapshot(self) -> None:
        """继续抽帧。

        - 时间点**没动** → **唤醒原来那条 worker**: 从暂停的地方接着跑,
          一格都不会重抽 (2026-11-04 用户要求)。
        - 时间点**动了** (新增 / 删除 / 改值) → 先让当前这轮跑完 (它抽的
          是老时间点, 本来也要抽), 跑完**自动再起一轮**: 新增的时间点
          照常抽, 已经截好的按「(文件, 时间点)」跳过。
          (不直接重起 worker —— 老 worker 可能正在抽某一格, 两条 worker
           同时写同一个文件会写坏。)
        """
        if self._current_tokens() == self._tokens:
            # 没动 → 唤醒原来的 worker
            self._pause.set()
            self._state = 'running'
            self.action_btn.setText('截图中')
            self._set_time_points_enabled(False)
            self.status_label.setText('继续抽帧…')
            self._update_clear_btn()
            return
        # 动了 → 当前这轮跑完, 跑完自动起新一轮
        self._restart_after_done = True
        self._pause.set()
        self._state = 'running'
        self.action_btn.setText('截图中')
        self._set_time_points_enabled(False)
        self.status_label.setText('时间点已改 — 这一轮跑完自动补新的')
        self._update_clear_btn()

    def _collect_done_cells(self) -> dict[tuple[int, str], str]:
        """已截好的格子 → {(行号, 时间点): 图片路径}。

        按**时间点**记而不是列号 —— 列号会随增删时间点而移位。
        """
        out: dict[tuple[int, str], str] = {}
        tokens = self.model.time_tokens
        for r in range(self.model.rowCount()):
            for c, token in enumerate(tokens):
                state = self.model.cell_state(r, c + 2)
                if state is not None and state.status == 'done' \
                        and state.image_path:
                    out[(r, token)] = state.image_path
        return out

    def _restore_done_cells(self, saved: dict[tuple[int, str], str]) -> int:
        """把已截好的缩略图贴回重建后的网格 (按时间点对回列号)。"""
        if not saved:
            return 0
        tokens = self.model.time_tokens
        count = 0
        for (r, token), path in saved.items():
            if token not in tokens:
                continue
            c = tokens.index(token)
            if self.delegate.set_thumbnail(r, c + 2, path):
                self.model.mark_done(r, c + 2, path)
                count += 1
        return count

    def _set_time_points_enabled(self, enabled: bool) -> None:
        """抽帧期间锁住时间点区 (输入框 / 删除按钮 / 「+」/ 拖动手柄)。

        ⚠️ 拖动手柄也要锁 —— 抽帧时换顺序会跟 worker 手里的时间点
        列表对不上 (worker 用的是起跑时那一版)。
        """
        for group in self._tp_groups:
            group.edit.setEnabled(enabled)
            group.delete_btn.setEnabled(enabled)
            group.row.handle.setEnabled(enabled)
            group.row.handle.setCursor(
                Qt.OpenHandCursor if enabled else Qt.ArrowCursor)
        self.add_btn.setEnabled(enabled)

    # ---- worker 结果 ----

    def _poll_queue(self) -> None:
        """主线程 100ms 轮询: 消费 cell 状态 / 进度消息。"""
        try:
            while True:
                msg_type, payload = self._result_queue.get_nowait()
                if self._closed:
                    return
                self._handle_snapshot_message(msg_type, payload)
                if msg_type == 'done':
                    return
        except queue.Empty:
            pass
        # 「查看已有截图」的后台线程是**另一条队列** (限长, 背压)
        if self._loading_existing:
            try:
                while True:
                    msg_type, payload = self._existing_queue.get_nowait()
                    if self._closed:
                        return
                    self._handle_existing_message(msg_type, payload)
                    if msg_type == 'existing_done':
                        return
            except queue.Empty:
                pass
        # 「人物海报」的后台线程 —— 第三条队列
        panel = self._poster_panel
        if panel is not None and panel._state == 'running':
            try:
                while True:
                    msg_type, payload = panel._queue.get_nowait()
                    if self._closed:
                        return
                    if not panel.handle_message((msg_type, payload)):
                        break
            except queue.Empty:
                pass

    def _handle_snapshot_message(self, msg_type: str, payload) -> None:
        """处理抽帧 worker 的一条消息 (主线程)。"""
        if msg_type == 'cell_start':
            r, c = payload
            self.model.mark_loading(r, c + 2)
        elif msg_type == 'cell_done':
            r, c, path = payload
            self._mark_done(r, c + 2, path)
        elif msg_type == 'cell_failed':
            r, c = payload
            self._mark_failed(r, c + 2)
        elif msg_type == 'progress':
            done, total, current = payload
            self._update_status(done, total, current)
        elif msg_type == 'backend':
            # worker 报回来**实际用的**后端 (GPU 连续失败被关掉时是 None)
            self._active_backend = payload
        elif msg_type == 'gpu_error':
            # GPU 试过了但没成功 (2026-11-30) —— 存下来, 抽帧结束时
            # **在状态行里说清楚为什么退回了 CPU**。
            self._gpu_error = payload or ''
        elif msg_type == 'done':
            done, total, cancelled = payload
            self._on_snap_done(done, total, cancelled)

    def _drain_pending(self) -> None:
        """把队列里**积压的消息**处理掉 (暂停 / 继续前调用)。

        「已经截好」的判定看的是模型里的状态 —— 消息没处理就等于没记上,
        继续时那一格会被重抽一遍 (白白多跑一次 ffmpeg)。
        """
        try:
            while True:
                msg_type, payload = self._result_queue.get_nowait()
                if self._closed:
                    return
                self._handle_snapshot_message(msg_type, payload)
        except queue.Empty:
            pass

    # ---- 「查看已有截图」的消息 ----

    def _handle_existing_message(self, msg_type: str, payload) -> None:
        """处理后台线程的消息 (主线程)。"""
        if msg_type == 'existing_progress':
            phase, done, total, name = payload
            self.progress.setRange(0, max(total, 1))
            self.progress.setValue(done)
            if phase == 'analyze':
                self.status_label.setText(f'分析中 {done}/{total} 个文件')
            else:
                suffix = f' ({name})' if name else ''
                self.status_label.setText(f'加载中 {done}/{total}{suffix}')
        elif msg_type == 'existing_columns':
            tokens, = payload
            # 重建网格: 列 = 目录里实际存在的时间点
            self._tokens = tokens
            self.model.set_time_tokens(tokens)
            # ⚠️ 这里的列来自**目录**, 跟界面上的时间点对不上号 →
            #    拖动排序不去动这些列 (见 _reorder_grid_columns)
            self._tp_col_gids = []
            self.delegate.clear_thumbnails()
            self._sync_columns()
        elif msg_type == 'existing_cell':
            r, c, image, path = payload
            if self.delegate.set_thumbnail_image(r, c + 2, image):
                self.model.mark_done(r, c + 2, path)
            else:
                self.model.mark_empty(r, c + 2)
        elif msg_type == 'existing_empty':
            r, c = payload
            self.model.mark_empty(r, c + 2)
        elif msg_type == 'existing_done':
            matched, found, ncols = payload
            self._on_existing_done(matched, found, ncols)

    def _on_existing_done(self, matched: int, found: int, ncols: int) -> None:
        """已有截图加载完毕 → 收尾 (恢复按钮、报总数)。"""
        self._loading_existing = False
        self.view_existing_btn.setEnabled(True)
        self.action_btn.setEnabled(True)
        self._update_clear_btn()   # 载入的旧图现在可以清了
        self._stop_poll_if_idle()
        if not found:
            # 一张合规的都没有 → 网格原样不动
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self.status_label.setText('截图地址里没有符合命名规则的图片。')
            return
        self.progress.setRange(0, max(matched, 1))
        self.progress.setValue(matched)
        self.status_label.setText(
            f'已有截图: {matched} 张已载入 (共 {found} 张, '
            f'{ncols} 个时间点取自目录)')


    def _mark_done(self, row: int, col: int, path: str) -> None:
        """抽帧成功 → 主线程加载 320px 缩略图 (QPixmap 非线程安全)。"""
        if self._cleared:
            # 「清除截图」刚执行过, 这一轮正在收尾 —— 抽帧线程可能**正在抽**
            # 某一格, 那一格随后报上来。直接把这个文件删掉, 不往界面上贴
            # (贴上去就是「清完又冒出来一张」)。`_cleared` 在收尾
            # (_on_snap_done) 时清掉 —— 下一轮不受影响。
            try:
                os.remove(path)
            except OSError:
                pass
            self.model.mark_idle(row, col)
            return
        if not self.delegate.set_thumbnail(row, col, path):
            self._mark_failed(row, col)
            return
        self.model.mark_done(row, col, path)
        self._cells_processed += 1
        self.progress.setValue(self._cells_processed)

    def _mark_failed(self, row: int, col: int) -> None:
        self.model.mark_failed(row, col)
        self._failed_count += 1
        self._cells_processed += 1
        self.progress.setValue(self._cells_processed)

    def _show_gpu_error(self, detail: str) -> None:
        """GPU 硬解失败 → **弹窗说清楚原因** (2026-11-30)。

        为什么弹窗而不是只写在状态行: 状态行只有一行, 放不下 ffmpeg 的
        报错全文 (而且很快就被下一条进度覆盖)。用户要能**复制**这段文字
        出来查 —— 这正是「探测到 d3d11va 但跑出来是 CPU」这类问题唯一
        能查清的途径。

        只弹**一次** (在抽帧结束时), 不是每格都弹 —— 否则弹窗刷屏。
        """
        if not detail:
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle('GPU 加速未生效')
        box.setText('显卡硬解没能用上, 已自动改用 CPU 抽帧 (结果不受影响)。\n'
                    '下面是失败原因, 可复制出来排查:')
        box.setDetailedText(detail)
        box.setInformativeText('')
        box.exec()

    def _update_status(self, done: int, total: int, current: str) -> None:
        if self._state != 'running':
            return
        suffix = f" ({current})" if current else ""
        # 后面标出当前走的是 GPU 还是 CPU (2026-11-28) —— 用户能一眼看出
        # 「这次到底有没有用上显卡」。
        tag = 'GPU' if self._active_backend is not None else 'CPU'
        self.status_label.setText(f"抽帧中 {done}/{total}{suffix} [{tag}]")

    def _on_snap_done(self, done: int, total: int, cancelled: bool) -> None:
        cleared = self._cleared
        self._cleared = False
        clear_msg = self._clear_msg
        self._clear_msg = ''
        if self._restart_after_done and not cancelled and not cleared:
            # 时间点被改过 → 这一轮跑完了, 自动起新一轮 (新的时间点照常抽,
            # 已经截好的跳过)
            self._restart_after_done = False
            self._start_snap(resume=True)
            return
        self._state = 'idle' if cancelled else 'done'
        self.action_btn.setText('开始截图')
        self.action_btn.setEnabled(True)
        self._set_time_points_enabled(True)
        self.output_edit.setEnabled(True)
        self.view_existing_btn.setEnabled(True)
        if clear_msg:
            # 「清除截图」把这一轮收尾了 —— 状态行说清除, 不说「已取消」;
            # 进度条也归零 (界面上确实一张都不剩了)。
            self.status_label.setText(clear_msg)
            self.progress.setValue(0)
        else:
            status = '抽帧已取消' if cancelled else '抽帧完成'
            # 末尾标出实际用的后端 (GPU / CPU) —— 2026-11-28
            tag = 'GPU' if self._active_backend is not None else 'CPU'
            self.status_label.setText(
                f"{status}: {done}/{total} "
                f"({done - self._failed_count} 成功, {self._failed_count} 失败) "
                f"[{tag}]")
            self.progress.setValue(self.progress.maximum())
            # GPU 试过了但没成功 → **说清楚为什么** (2026-11-30)。
            # 之前只显示 [CPU], 用户完全不知道 GPU 到底出了什么事 ——
            # 「探测到 d3d11va 但跑出来是 CPU」就是这么来的。
            if self._gpu_error:
                self._show_gpu_error(self._gpu_error)
                self._gpu_error = ''
        self._update_clear_btn()
        # ⚠️ **收尾之后再决定停不停定时器** —— `self._state` 是上面才改成
        #    'idle' / 'done' 的, 提前调会以为「还在跑」→ 定时器永远不停。
        self._stop_poll_if_idle()

    # ---- 点缩略图 → 放大窗口 ----

    def _on_cell_clicked(self, index) -> None:
        """点已成功的缩略图 → 放大窗口 (从磁盘重新加载原图)。"""
        if not index.isValid():
            return
        state = self.model.cell_state(index.row(), index.column())
        if state is None or state.status != 'done' or not state.image_path:
            return
        info = self._files[index.row()]
        c = index.column() - 2
        EnlargeDialog(self, image_path=state.image_path,
                      title=f"{info.title} @ T{c + 1}").show()

    # ---- 关闭 ----
    #
    # 关闭有**两条路**:
    #   窗口 X → `closeEvent` (QWidget.close 发 QCloseEvent)
    #   Esc 键 → `reject()`   (QDialog.keyPressEvent 直接调 reject)
    # 两条路都得走同一个二次确认 —— 抽帧还在跑的时候把窗关了却没确认,
    # 后台会继续往 snapshot 目录里写帧, 用户还永远看不到「抽帧完成」。
    #
    # `reject()` **不能**写成 `self.close()`: QDialog::closeEvent 内部会调
    # reject(), 那样会无限递归。

    def _confirm_close(self) -> bool:
        """抽帧中关闭 → 二次确认。返回 True = 允许关闭。

        **确认过一次就记住** —— closeEvent 与 reject() 都会调到这里
        (窗口 X 那条路上 QDialog::closeEvent 会再调一次 reject()),
        不能弹两次框。回答「否」时不记 —— 下次关还要再问一次。
        """
        if self._close_confirmed:
            return True
        if self._state in ('running', 'paused'):
            # 暂停时后台线程**还活着** (在等) —— 照样要确认, 照样要取消
            answer = QMessageBox.question(
                self, '确认关闭', '抽帧还在进行中, 确定要关闭吗?',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return False
        self._close_confirmed = True
        return True

    def _finish_close(self) -> None:
        """确认过了 → 收尾。

        **只置取消标志**, 不 kill 已启动的 ffmpeg 进程
        (产品文档 §6 #27)。
        """
        if self._state in ('running', 'paused'):
            self._cancel.set()
            self._pause.set()      # 叫醒在暂停等待里的工作线程
        if self._loading_existing:
            # 「查看已有截图」的后台线程: 只读操作, 不用二次确认,
            # 置个取消标志让它在文件之间停下就行。
            self._existing_cancel.set()
        self._closed = True
        self._poll_timer.stop()

    def closeEvent(self, event) -> None:
        """窗口 X → 抽帧中二次确认。"""
        if not self._confirm_close():
            event.ignore()
            return
        self._finish_close()
        # QDialog::closeEvent 内部会调 reject() —— 那边已经确认过了
        # (_close_confirmed), 不会再弹一次框。
        super().closeEvent(event)

    def reject(self) -> None:
        """Esc 键 → 跟窗口 X 一样: 二次确认 + 取消抽帧。

        回答「否」→ **什么都不做** (窗还在, 抽帧还在跑)。
        """
        if not self._confirm_close():
            return
        self._finish_close()
        super().reject()


# ================================================================
# 下载海报 (poster)
# ================================================================
#
# 需求 (2026-11-04): 用户给一份 csv/xlsx 清单 → 程序按「命名来源字段」与
# 「海报链接字段」把海报下载到指定目录。
#
# 三条约定:
#   1. **读表与下载的逻辑全在 video_core** —— 这里只管界面。
#   2. 下载跑在**普通后台线程**里 (同定帧截图): 关窗 = 取消, 不杀正在
#      跑的那一个请求 (产品文档 §6 #27 同一个道理)。
#   3. 海报目录**按需创建** —— 点「开始下载」时才建 (同截图地址的规矩)。


class PosterPreviewModel(QAbstractTableModel):
    """文档预览: 前几行 × 全部字段。"""

    def __init__(self, headers: list[str], rows: list[list[str]], parent=None):
        super().__init__(parent)
        self.headers = list(headers)
        self.rows = [list(r) for r in rows]

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(self.headers)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        col = index.column()
        if role == Qt.DisplayRole:
            if row >= len(self.rows):
                return None
            cells = self.rows[row]
            return cells[col] if col < len(cells) else ''
        if role == Qt.ToolTipRole:
            # 预览里的 URL / 长字段经常比格子宽 → 全文 tooltip
            if row >= len(self.rows):
                return None
            cells = self.rows[row]
            return cells[col] if col < len(cells) else ''
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headers[section] if section < len(self.headers) else ''
        return None

    def set_document(self, headers: list[str], rows: list[list[str]]) -> None:
        self.beginResetModel()
        self.headers = list(headers)
        self.rows = [list(r) for r in rows]
        self.endResetModel()


class PosterPreviewDelegate(TruncatingDelegate):
    """预览表格的 delegate —— 文字按**格子实际宽度**截断。

    主表格的截断在 model 里做 (列宽是 Python 管的); 这里的列宽由
    QHeaderView.Stretch 摊, model 不知道 → 只能在 paint 时按 rect 宽度截。
    截断样式跟主表格一致 (三个 ASCII 点, 不是 Qt 的单字符 '…')。
    """

    def paint(self, painter, option, index):
        text = index.data(Qt.DisplayRole)
        if not text:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        fm = opt.fontMetrics
        opt.text = truncate_text(str(text), max(opt.rect.width() - 8, 10),
                                 fm.horizontalAdvance)
        painter.save()
        style = (opt.widget.style() if opt.widget is not None
                 else QApplication.style())
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        painter.restore()


# 海报下载的**并行度** (2026-11-04 用户要求): 3 张同时下。
# 串行下 100 张要 100 个来回, 并行 3 张就是三分之一的时间。
#
# ⚠️ 名字**不能**叫 `POSTER_PARALLEL` (2026-12-04): 那个名字属于「人物
# 海报」 (见文件前面的定义)。同名 → 后定义的赢 → 「人物海报」的并行度
# 被悄悄改成 3 (本来是按核数算的)。两个完全不同的功能, 两个名字。
DOWNLOAD_PARALLEL = 3


def _poster_worker(jobs, output_dir, cancel_event, pause_event, result_queue):
    """后台下载海报 —— **3 张并行**。

    jobs: [(链接, 文件名不含扩展名)]
    消息: ('poster_item', (已完成数, 总数, 文件名, ok, 错误信息))
          ('poster_done', (成功数, 失败数, 错误列表))

    pause_event 没 set = **暂停中** → 不再开始新的下载 (在飞的最多
    3 张下完就停, 不半途掐断); set 回来 = 继续。

    并行的实现: 一个任务队列 + `DOWNLOAD_PARALLEL` 条工作线程, 各自
    从队列里取任务。计数用一把锁保护 (三条线程都在加)。
    """
    job_queue: queue.Queue = queue.Queue()
    for job in jobs:
        job_queue.put(job)

    total = len(jobs)
    counter = {'done': 0, 'ok': 0, 'fail': 0}
    errors: list[str] = []
    lock = threading.Lock()
    # 本批次已经占用的文件名 —— 并行时两条线程可能算出同一个名字,
    # 靠它让开 (挑名字那一步在锁里做, 见 unique_poster_path)
    taken: set[str] = set()

    def report(msg) -> bool:
        """塞消息 —— 队列满时等一会儿; 期间被取消就放弃。"""
        while not cancel_event.is_set():
            try:
                result_queue.put(msg, timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    def one_worker() -> None:
        while not cancel_event.is_set():
            try:
                url, base_name = job_queue.get_nowait()
            except queue.Empty:
                return
            # 暂停中 → 不开始新的下载 (手上这个也先不动)
            while not pause_event.is_set():
                if cancel_event.is_set():
                    return
                time.sleep(0.1)
            if cancel_event.is_set():
                return
            try:
                path = download_poster(url, output_dir, base_name,
                                       taken=taken, lock=lock)
                ok, err, name = True, '', os.path.basename(path)
            except Exception as exc:
                ok, err, name = False, f'{base_name}: {exc}', base_name
            with lock:
                counter['done'] += 1
                done = counter['done']
                if ok:
                    counter['ok'] += 1
                else:
                    counter['fail'] += 1
                    errors.append(err)
            if not report(('poster_item', (done, total, name, ok, err))):
                return

    threads = [threading.Thread(target=one_worker, daemon=True)
               for _ in range(min(DOWNLOAD_PARALLEL, max(total, 1)))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    report(('poster_done', (counter['ok'], counter['fail'], list(errors))))


class PosterDialog(QDialog):
    """下载海报弹窗 (模态)。

      顶部: 文档 + 海报地址 + 命名规则 + 两个字段下拉 + 开始分析/开始下载
      中间: 文档预览 (前 5 行)
      底部: 状态文字 + 进度条

    与「定帧截图」弹窗同一形态 (模态 + 底部状态行 + 进度条 + 后台线程),
    差别只有一个: 它吃的不是视频, 是**一份文档** —— 所以不依赖扫描结果。
    """

    # 预览显示几行
    PREVIEW_ROWS = 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self._doc = None                     # TabularDocument
        self._part_index = 0                 # {partname} 取自哪一列 (自动挑)
        self.part_column_name = ''           # 那一列的列名 (状态行里报出来)
        self._downloading = False
        self._download_ok = 0
        self._download_failed = 0
        self._download_errors: list[str] = []
        self._out_manual = False             # 海报地址被用户手改过 → 不自动覆盖
        self._cancel = threading.Event()
        self._pause = threading.Event()     # 没 set = 暂停中
        self._paused = False
        self._result_queue: queue.Queue = queue.Queue(maxsize=20)
        self._worker_thread = None

        self.setWindowTitle('下载海报')
        # **非模态** (2026-11-04 用户要求): 「下载海报」与「视频检测」是
        # 两个完全独立的功能 —— 弹窗开着的时候主窗口照样能扫、能看表。
        # 弹窗只是把入口放在了主界面上, 不该把主界面冻住。
        self.setModal(False)
        self.resize(1000, 520)
        self._build_widgets()
        # 主窗口被关掉时 (父窗口析构) 也要停掉下载线程
        self.destroyed.connect(self._on_destroyed)

    # ---- 界面 ----

    def _build_widgets(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(5, 5, 5, 5)
        root.setSpacing(4)

        # === 第一行: 文档 + 浏览 + 开始分析 ===
        row1 = QHBoxLayout()
        self.doc_label = QLabel('文档:')
        row1.addWidget(self.doc_label)
        self.doc_edit = QLineEdit()
        # 文档路径一变 → 之前的分析作废 (否则会拿着**旧文档**的海报去下载)。
        # 用 textChanged 而不是 textEdited: 后者只在**用户手打**时发,
        # 「浏览」选完 setText 的路径就漏掉了。
        self.doc_edit.textChanged.connect(self._on_doc_edited)
        row1.addWidget(self.doc_edit, 1)
        self.doc_browse_btn = QPushButton('浏览')
        self.doc_browse_btn.clicked.connect(self._on_browse_doc)
        row1.addWidget(self.doc_browse_btn)
        # 「开始分析」放在「文档」这一行、「浏览」后面 (2026-11-04 用户要求)
        self.analyze_btn = QPushButton('开始分析')
        self.analyze_btn.clicked.connect(self._on_analyze)
        row1.addWidget(self.analyze_btn)
        root.addLayout(row1)

        # === 第二行: 命名来源 + 海报地址 ===
        # 「命名来源」在「海报地址」**前面** (2026-11-04 用户要求) ——
        # 换了命名来源, 海报地址要**同步**跟着变 (见 _on_part_changed)。
        # 它决定的是**文件夹名** ({clipname}), 不是文件名。
        row2 = QHBoxLayout()
        self.clip_label = QLabel('命名来源:')
        row2.addWidget(self.clip_label)
        self.clip_combo = QComboBox()
        self.clip_combo.setFixedWidth(160)      # 列名可能挺长 (2026-11-04 用户要求)
        self.clip_combo.currentIndexChanged.connect(self._on_clip_changed)
        row2.addWidget(self.clip_combo)
        self.out_label = QLabel('海报地址:')
        row2.addWidget(self.out_label)
        self.out_edit = QLineEdit()
        # textEdited **只在用户手改时**才发 —— 程序 setText 不会触发,
        # 正好用来分辨「自动填的」与「用户改过的」
        self.out_edit.textEdited.connect(self._on_out_edited)
        row2.addWidget(self.out_edit, 1)
        self.out_browse_btn = QPushButton('浏览')
        self.out_browse_btn.clicked.connect(self._on_browse_out)
        row2.addWidget(self.out_browse_btn)
        root.addLayout(row2)

        # === 第三行: 海报命名规则 + 开始下载 ===
        row3 = QHBoxLayout()
        self.template_label = QLabel('海报命名规则:')
        row3.addWidget(self.template_label)
        self.template_edit = QLineEdit('{partname}-{imgcol}')
        self.template_edit.setFixedWidth(220)
        row3.addWidget(self.template_edit)
        # 规则里的 {partname} 取自哪一列 —— **自动挑**, 不占界面 (2026-11-04
        # 用户要求去掉那个下拉框)。挑的是「每行都不同」的那一列, 挑完在
        # 状态行里报出来 (self.part_column_name)。
        self.header_check = QCheckBox('首行为字段名')
        self.header_check.setChecked(True)
        # 改了这个 → 读法变了 → 之前的分析作废, 要重新「开始分析」
        self.header_check.toggled.connect(self._on_header_toggled)
        row3.addWidget(self.header_check)
        row3.addStretch(1)
        self.download_btn = QPushButton('开始下载')
        self.download_btn.clicked.connect(self._on_download_btn_click)
        self.download_btn.setEnabled(False)   # 没分析过不许下载
        row3.addWidget(self.download_btn)
        root.addLayout(row3)

        # === 第四行: 海报链接字段(可多选), 单独一行 ===
        # (2026-11-04 用户要求: 单独做一行, 放在「海报命名规则」行之下)
        row4 = QHBoxLayout()
        self.link_label = QLabel('海报链接字段:')
        row4.addWidget(self.link_label)
        # 海报链接字段**可以有好几个** → 用一排勾选框, 列多时横向滚动。
        self.link_scroll = QScrollArea()
        self.link_scroll.setWidgetResizable(True)
        self.link_scroll.setFixedHeight(40)      # 勾选框别被切掉 (2026-11-04 用户要求)
        self.link_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.link_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._link_widget = QWidget()
        self._link_layout = QHBoxLayout(self._link_widget)
        self._link_layout.setContentsMargins(0, 0, 0, 0)
        self._link_layout.setSpacing(8)
        self.link_scroll.setWidget(self._link_widget)
        row4.addWidget(self.link_scroll, 1)
        root.addLayout(row4)

        # === 中间: 预览 ===
        self.model = PosterPreviewModel([], [])
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setItemDelegate(PosterPreviewDelegate(self.view))
        self.view.setShowGrid(False)
        self.view.setSelectionMode(QAbstractItemView.NoSelection)
        self.view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.view.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        root.addWidget(self.view, 1)

        # === 底部: 状态文字 + 进度条 ===
        self.status_label = QLabel('就绪 — 先选文档, 再点「开始分析」')
        root.addWidget(self.status_label)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        root.addWidget(self.progress)

        # 海报链接字段的勾选框: [(列名, 勾选框), ...], 顺序与列号一致
        self.link_checks: list[tuple[str, QCheckBox]] = []

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(100)
        self._poll_timer.timeout.connect(self._poll_queue)

    # ---- 文档 / 地址 ----

    def _on_browse_doc(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, '选择清单文档', '',
            '表格文档 (*.csv *.xlsx);;CSV (*.csv);;Excel (*.xlsx);;所有文件 (*)')
        if not path:
            return
        self.doc_edit.setText(path)
        self._doc = None
        self._out_manual = False
        self.download_btn.setEnabled(False)
        self.model.set_document([], [])
        self._rebuild_link_checks([], set())
        self.status_label.setText('已选文档 — 点「开始分析」看前 5 条')

    def _on_doc_edited(self) -> None:
        """手改文档路径 → 之前的分析作废。"""
        self._doc = None
        self.download_btn.setEnabled(False)
        self.model.set_document([], [])
        self._rebuild_link_checks([], set())
        self.status_label.setText('文档已改 — 点「开始分析」重新读')

    def _on_header_toggled(self) -> None:
        """「首行为字段名」变了 → 读法变了 → 分析作废。"""
        if self._doc is None:
            return
        self._doc = None
        self.download_btn.setEnabled(False)
        self.model.set_document([], [])
        self._rebuild_link_checks([], set())
        self.status_label.setText('读法已改 — 点「开始分析」重新读')

    def _on_browse_out(self) -> None:
        """「浏览」选的就是**海报要落地的那个目录** (用户直接指定)。"""
        folder = QFileDialog.getExistingDirectory(self, '选择海报存放文件夹')
        if folder:
            self.out_edit.setText(folder)

    def _on_out_edited(self) -> None:
        self._out_manual = True

    def _on_clip_changed(self) -> None:
        """改了「命名来源」→ 海报地址**同步**跟着变 (用户要求)。

        force=True: 连用户手填的地址一起换掉 —— 用户要求两者同步。
        """
        self._sync_out_dir(force=True)

    def _sync_out_dir(self, force: bool = False) -> None:
        """海报地址 = <文档所在目录>/<命名来源首行值>-poster。

        「命名来源」喂的是 {clipname} —— 它决定**文件夹名**, 不是文件名。
        force=False (刚分析完): 用户手改过地址就不覆盖。
        force=True  (用户改了「命名来源」): 无条件覆盖。
        """
        if self._doc is None:
            return
        if self._out_manual and not force:
            return
        path = self.doc_edit.text().strip()
        if not path:
            return
        clip_idx = self.clip_combo.currentIndex()
        clip_value = ''
        if clip_idx >= 0 and self._doc.rows and clip_idx < len(self._doc.rows[0]):
            clip_value = str(self._doc.rows[0][clip_idx]).strip()
        self.out_edit.setText(poster_default_dir(path, clip_value))
        self._out_manual = False

    def _rebuild_link_checks(self, headers: list[str], detected: set[int]) -> None:
        """把**所有列**列成勾选框, 自动认出的那些勾上。

        海报链接字段**可以有好几个** —— 每列一个勾选框, 用户自己挑。
        """
        while self._link_layout.count():
            item = self._link_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.link_checks = []
        for i, name in enumerate(headers):
            check = QCheckBox(name)
            check.setChecked(i in detected)
            check.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
            self._link_layout.addWidget(check)
            self.link_checks.append((name, check))
        self._link_layout.addStretch(1)

    def _checked_links(self) -> list[tuple[int, str]]:
        """当前勾上的链接字段 → [(列号, 列名), ...]。"""
        return [(i, name) for i, (name, check) in enumerate(self.link_checks)
                if check.isChecked()]

    # ---- 开始分析 ----

    def _on_analyze(self) -> None:
        """读文档 → 预览前 5 条 → 猜出字段 (用户可改)。"""
        path = self.doc_edit.text().strip()
        if not path:
            QMessageBox.warning(self, '提示', '请先选择清单文档。')
            return
        try:
            doc = read_tabular_document(
                path, has_header=self.header_check.isChecked())
        except DocumentFormatError as exc:
            QMessageBox.warning(self, '读不了文档', str(exc))
            self.status_label.setText(f'读不了文档: {exc}')
            return
        except Exception as exc:                       # 兜底 (权限/编码…)
            QMessageBox.warning(self, '读不了文档', str(exc))
            self.status_label.setText(f'读不了文档: {exc}')
            return
        self._doc = doc
        self.model.set_document(doc.headers, doc.rows[:self.PREVIEW_ROWS])

        # 命名来源 ({clipname}) → 海报地址(文件夹名), 用户可改;
        # {partname} (文件名) 取自哪一列 → **自动挑**, 挑「每行都不同」的
        # 那一列。两者**必须分开**: 前者整个片子一样, 后者逐行不同 ——
        # 用同一个字段会让所有海报算出同一个文件名, 后下的覆盖先下的。
        clip_idx = guess_clipname_column(doc.headers, doc.rows)
        part_idx = guess_partname_column(doc.headers, doc.rows, exclude=clip_idx)
        self.clip_combo.blockSignals(True)      # 重建下拉别触发同步
        self.clip_combo.clear()
        self.clip_combo.addItems(doc.headers)
        if doc.headers:
            self.clip_combo.setCurrentIndex(
                min(clip_idx, len(doc.headers) - 1))
        self.clip_combo.blockSignals(False)
        self._part_index = part_idx
        self.part_column_name = (doc.headers[part_idx]
                                 if 0 <= part_idx < len(doc.headers) else '')

        # 海报链接字段: 所有列都列出来, 自动认出的勾上 (可能有好几个)
        detected = set(guess_link_columns(doc.headers, doc.rows))
        self._rebuild_link_checks(doc.headers, detected)

        # 海报地址默认值: 文档所在目录/<命名来源首行值>-poster
        self._sync_out_dir()

        self.download_btn.setEnabled(True)
        shown = min(len(doc.rows), self.PREVIEW_ROWS)
        text = (f'已分析：共 {len(doc.rows)} 行 · {len(doc.headers)} 个字段'
                f' · 文件名取自「{self.part_column_name}」'
                f' · 认出 {len(detected)} 个海报链接字段 (显示前 {shown} 行)')
        if not detected:
            text += ' — 没认出来, 请自己勾'
        self.status_label.setText(text)

    # ---- 开始下载 ----

    def _on_download_btn_click(self) -> None:
        """「开始下载」/「下载中」/「继续下载」—— 同一个按钮三种状态。

        下载中点一下 = **暂停** (2026-11-04 用户要求): 正在下的那一张
        下完就停, 不再开始下一张; 再点一下继续。
        """
        if not self._downloading:
            self._on_download()
        elif self._paused:
            self._resume_download()
        else:
            self._pause_download()

    def _pause_download(self) -> None:
        self._paused = True
        self._pause.clear()          # 工作线程在两张之间看到没 set 就停下
        self.download_btn.setText('继续下载')
        self.status_label.setText('已暂停 — 点「继续下载」继续')

    def _resume_download(self) -> None:
        self._paused = False
        self._pause.set()
        self.download_btn.setText('下载中')
        self.status_label.setText('继续下载…')

    def _on_download(self) -> None:
        if self._downloading:
            return
        if self._doc is None:
            QMessageBox.warning(self, '提示', '请先点「开始分析」。')
            return
        out_dir = self.out_edit.text().strip()
        if not out_dir:
            QMessageBox.warning(self, '提示', '请先设置海报地址。')
            return
        part_idx = max(self._part_index, 0)
        links = self._checked_links()
        if not links:
            QMessageBox.warning(self, '提示',
                                '请在「海报链接字段」里勾选至少一个字段。')
            return
        jobs = build_poster_jobs(self._doc.rows, part_idx, links,
                                 self.template_edit.text())
        if not jobs:
            QMessageBox.warning(self, '提示', '海报链接字段里没有可下载的链接。')
            return
        try:
            os.makedirs(out_dir, exist_ok=True)    # 目录**这时**才建
        except OSError as exc:
            QMessageBox.warning(self, '建不了目录', f'{out_dir}\n{exc}')
            return

        self._cancel.clear()
        self._pause.set()                        # 默认「在跑」
        self._paused = False
        self._download_ok = 0
        self._download_failed = 0
        self._download_errors = []
        self._downloading = True
        self.progress.setRange(0, len(jobs))
        self.progress.setValue(0)
        self.analyze_btn.setEnabled(False)
        self.download_btn.setEnabled(True)
        self.download_btn.setText('下载中')
        self.status_label.setText(
            f'准备下载 {len(jobs)} 张海报 ({DOWNLOAD_PARALLEL} 张并行)…')
        self._result_queue = queue.Queue(maxsize=20)
        self._worker_thread = threading.Thread(
            target=_poster_worker,
            args=(jobs, out_dir, self._cancel, self._pause, self._result_queue),
            daemon=True)
        self._worker_thread.start()
        self._poll_timer.start()

    # ---- 后台消息 ----

    def _poll_queue(self) -> None:
        while True:
            try:
                msg_type, payload = self._result_queue.get_nowait()
            except queue.Empty:
                break
            if msg_type == 'poster_item':
                done, total, name, ok, err = payload
                self.progress.setValue(done)
                if ok:
                    self.status_label.setText(f'下载中 {done}/{total} ({name})')
                else:
                    self.status_label.setText(
                        f'下载中 {done}/{total} ({name}) — 失败: {err}')
            elif msg_type == 'poster_done':
                self._on_download_done(*payload)

    def _on_download_done(self, ok_count: int, fail_count: int,
                          errors: list[str]) -> None:
        self._downloading = False
        self._paused = False
        self._download_ok = ok_count
        self._download_failed = fail_count
        self._download_errors = list(errors)
        self._poll_timer.stop()
        self.analyze_btn.setEnabled(True)
        self.download_btn.setEnabled(True)
        self.download_btn.setText('开始下载')
        self.progress.setValue(self.progress.maximum())
        text = f'下载完成：成功 {ok_count} · 失败 {fail_count}'
        if errors:
            text += ' — ' + '; '.join(errors[:3])
        self.status_label.setText(text)

    # ---- 关窗 = 取消下载 ----

    def _cancel_download(self) -> None:
        self._cancel.set()
        self._poll_timer.stop()

    def _on_destroyed(self, *_args) -> None:
        """窗口被销毁 (含父窗口关掉) → 停掉后台下载线程。"""
        self._cancel.set()

    def closeEvent(self, event) -> None:
        self._cancel_download()
        super().closeEvent(event)

    def reject(self) -> None:
        self._cancel_download()
        super().reject()


# ---- 派生路径的两个小助手 ----
#
# 「浏览」选的是**父目录**, 下面套一层固定子目录 (checked / snapshot),
# 与默认值 (<文件路径>\checked / <文件路径>\snapshot) 同一套约定。
# 斜杠约定是**刻意的不对称** (产品文档 §6 #3): 迁移地址无条件转反斜杠,
# 截图地址只在 win32 转 —— macOS 上反斜杠路径 os.path.isdir / makedirs 不认,
# 建出来的目录会等于没建。


def checked_dest_for(parent: str) -> str:
    """迁移地址 = 父目录 + 固定子目录 checked。**无条件**转反斜杠。"""
    return os.path.join(parent, 'checked').replace('/', '\\')


def snapshot_dest_for(parent: str) -> str:
    """截图地址 = 父目录 + 固定子目录 snapshot。**只在 win32** 转反斜杠。"""
    path = os.path.join(parent, 'snapshot')
    return path.replace('/', '\\') if sys.platform == 'win32' else path


class ScanStats:
    """一轮扫描过程中的共享计数。

    worker 线程写、主线程读 —— 不走信号: 为了一个整数再发一个信号不值当,
    而且 worker 那个线程比主线程先结束, 信号回传还得管它的生命周期。
    """

    def __init__(self) -> None:
        self.total_files = 0


# 关窗口时没等完的扫描线程。绝不能析构一个还在跑的 QThread (会 abort),
# 所以摘出 parent 关系存在这里, 由 main() 在退出前等它自然结束。
#
# **这张表是单一事实来源**: MainWindow._orphan_threads 是它的**同一个列表
# 对象** (类属性), 登记 (_stop_scan) 与收尾 (_shutdown_scan_threads) 走
# 的是同一张表。
#
# 为什么用**类属性**而不是直接用模块全局: CPython ≥ 3.4 的解释器收尾
# **不会**把模块全局清成 None (那是 Python 2 的行为), 所以「全局变 None
# → append 抛 AttributeError」这条理由**不成立**。真正的理由是: 类对象
# 由实例 (以及类本身) 引用着, 收尾时一定还活着 —— `__del__` 可能在一个
# 对象已经半死的时候跑, 那时走类属性比走模块全局少一层间接, 也少一个
# 「模块字典已经被清」的可能性。详见 MainWindow._orphan_threads 的注释。
_ORPHANED_THREADS: list[QThread] = []


class ScanWorker(QObject):
    """扫描工作线程的主体。

    住在 QThread 里, 用四个信号把进度与结果送回主线程:
      progress(str)         状态栏那一行字
      result_ready(VideoInfo)  一个文件的结果 (边扫边出)
      finished()            正常扫完
      cancelled()           被用户取消
    """

    result_ready = Signal(object)
    progress = Signal(str)
    finished = Signal()
    cancelled = Signal()

    def __init__(self, kind: str, payload,
                 bitrate_std: float, sample_rate_std: float,
                 cancel_event: threading.Event, stats: ScanStats,
                 pause_event: threading.Event | None = None,
                 skip_paths: set[str] | None = None,
                 parent=None):
        super().__init__(parent)
        self._kind = kind                 # 'dir' | 'files'
        # payload: ('dir', (目录, 递归)) 或 ('files', (文件列表, 锚点目录))
        self._payload = payload
        self._bitrate_std = bitrate_std
        self._sample_rate_std = sample_rate_std
        self._cancel = cancel_event
        # 暂停标志: 没 set = 暂停中 → **停在文件之间** (当前这个测完就停)
        self._pause = pause_event if pause_event is not None else threading.Event()
        self._pause.set()
        # 已经测完的文件 (完整路径) —— **跳过, 不重测** (2026-11-04)
        self._skip = set(skip_paths or ())
        self._stats = stats

    @Slot()
    def run(self) -> None:
        if self._kind == 'dir':
            self.progress.emit('正在扫描文件列表...')
            directory, recursive = self._payload
            files = scan_video_files(directory, recursive)
            base_path = directory
        else:
            # 拖进来的文件: 相对路径锚在**锚点目录** (拖文件夹时 = 那个
            # 文件夹的父目录, 见 MainWindow._on_file_drop)
            files, base_path = self._payload
            files = list(files)
            if not base_path:
                base_path = os.path.dirname(files[0]) if files else '.'
        total = len(files)
        self._stats.total_files = total
        if self._kind == 'files':
            self.progress.emit(f'正在检测 {total} 个文件...')
        if total == 0:
            if self._kind == 'dir':
                self.progress.emit('未找到视频文件')
            self.finished.emit()
            return

        # 待测的文件 (去掉已测完的)。**顺序保持不变** —— 表格里的行序
        # 按扫描顺序, 用户看着熟悉。
        todo = [fp for fp in files if fp not in self._skip]

        # 并行 ffprobe (2026-11-28): ffprobe 一次只能吃一个输入 (实测),
        # 批量那条路走不通 → 只能**并行**。实测 40 个 1080p 文件:
        # 串行 0.77s → 8 路并行 0.12s (**6.4×**)。
        #
        # 进度: ffprobe 是**并行**跑的, "正在检测 (i/N)" 里的 i 只能
        # 约等于"已完成数" —— 所以这里报**已完成数**, 不是"当前第几个"。
        # 真正在跑的那几个文件没法逐个报 (它们是同时在跑的)。
        def _on_probe_progress(done: int, n: int, path: str) -> None:
            self.progress.emit(
                f'正在检测... ({done}/{total}) {os.path.basename(path)}')

        # 结果**边测边出** (on_result 在 worker 线程里回调) —— 不等整批
        # 跑完再一次性发出去。否则 1000 个文件要等最后一下表格才动,
        # 而且**暂停时一条都出不来** (整批没返回) —— 串行版是测一个出一个。
        #
        # 表格行序 = **扫描顺序** (`todo` 的顺序): 并行下完成顺序是乱的,
        # 所以这里用 `next_emit` 记住「下一个该发的是第几个」, 收到
        # 就往 `pending` 里存, 等前面的都到了再按序发出去。
        pending: dict[int, VideoInfo] = {}
        next_emit = 0
        emit_lock = threading.Lock()

        def _on_probe_result(index: int, path: str, data,
                             before: bool = True) -> None:
            nonlocal next_emit
            if data is None:
                return                    # ffprobe 失败/超时 → 静默跳过
            # ⚠️ **取消之后才开跑的结果要丢** (2026-11-28)。
            # 「暂停中清记录 → 继续」那条路: 老 worker 被取消后, 新的一轮
            # 已经起来了 (记录是空的)。这时老 worker 若把测好的结果发过来,
            # **新记录的表格里就混进了老轮的结果** → 新一轮的
            # `continue_scan` 判定也跟着错 (它以为"这些文件已经测过了",
            # 于是跳过它们 → **重扫时一个文件都不测**)。
            #
            # 但「取消**之前**就开跑」的结果要**留着** —— 串行版就是这
            # 样 (第一个文件测完了, 第二个跑到一半被取消 → 第一个的结果
            # 留着, 状态栏报「已完成 1/3」)。
            if not before:
                return
            info = parse_video_info(data, path, base_path,
                                    self._bitrate_std, self._sample_rate_std)
            if info is None:
                return
            with emit_lock:
                pending[index] = info
                # 前面缺一个 → 先不发 (等它)
                while next_emit in pending:
                    self.result_ready.emit(pending.pop(next_emit))
                    next_emit += 1

        if todo:
            run_ffprobe_many(
                todo,
                cancel_event=self._cancel,
                # **暂停**: worker 在**取下一个任务之前**看这个标志 ——
                # 暂停了就等着, 不再启动新的 ffprobe (已在跑的那个跑完)。
                # 这就是串行版「文件之间停」的并行版。
                pause_event=self._pause,
                progress=_on_probe_progress,
                on_result=_on_probe_result,
                # **传本模块的 run_ffprobe** (不是 video_core 里那个) ——
                # 断言脚本替换的是 `video_qt.run_ffprobe` 这个名字,
                # 这里不把它传过去, 那些脚本就全红了 (假数据不起作用)。
                probe_fn=run_ffprobe,
            )
            # 还没轮到的 (前面缺了) → 丢掉 —— 取消后不会有新结果了
            with emit_lock:
                pending.clear()

        if self._cancel.is_set():
            self.cancelled.emit()
        else:
            self.finished.emit()


class MainWindow(QMainWindow):
    """主窗口。

    布局照产品文档 §4.1 逐控件搭; 文案照 §4.3 逐字抄 (含全角冒号、间隔号,
    以及「正在检测中，请等待完成后再清除。」(全角逗号) vs
    「正在检测中, 请等待完成后再截图。」(半角逗号) 这种**故意的不一致**)。
    """

    status_changed = Signal(str)

    # 孤儿线程登记表 —— 与模块级 _ORPHANED_THREADS **同一个列表对象**。
    #
    # 为什么要挂两份 (类属性 + 模块全局): 登记 (_stop_scan) 与收尾
    # (_shutdown_scan_threads) 必须走**同一张表**, 两边各写一份迟早走神。
    # 用**类属性**做这份表的第二个入口, 是因为类对象由实例 (以及类本身)
    # 引用着, 解释器收尾时一定还活着 —— `__del__` 可能在一个对象已经半死
    # 的时候跑, 那时走类属性比走模块全局少一层间接。
    #
    # (注: CPython ≥ 3.4 **不会**在收尾时把模块全局清成 None —— 「全局变
    # None → append 抛 AttributeError」是 Python 2 时代的老传闻, 不成立。
    # 手法本身是无害的保险, 但别基于那个错前提做决定。)
    _orphan_threads = _ORPHANED_THREADS

    def __init__(self, parent=None):
        super().__init__(parent)
        # 版本号: v4.0 抬的 (GUI 层从 Tkinter 换成 PySide6); v4.1 抬的
        # (定帧截图新增「查看已有截图」); v4.2 抬的 (新增「下载海报」);
        # v4.3 抬的 (定帧截图新增「删除时间点」与「逆时间点」);
        # v4.4 抬的 (定帧截图新增「清除截图」);
        # v4.5 抬的 (2026-11-30: 定帧截图新增「使用 GPU」+ 两条路都改成并行
        # + 「下载海报」入口隐藏 + 「清除记录」「定帧截图」右移 100px);
        # v1.5.1 抬的 (2026-12-10: 迁移地址栏新增「拼接文件夹」勾选项 +
        # 移动时按子文件夹名重命名)。⚠️ 版本号按**用户指定**的字面值写
        # (比 v4.5 低) —— 别自作主张改成 v4.6。
        # 改这里要同时改产品文档 §4.1 与 CHANGELOG 的对应条目。
        self.setWindowTitle('视频检测v1.5.1')
        # 1440 而不是 1280: 列宽总和 1382px (45 序号 + 1337 数据列), 1280 的窗口装不下
        # → 主表格会出现横向滚动条。1440 装得下 (可用 ~1428px, 余量 46px)。
        # 代价: 1366px 宽的笔记本屏幕放不下 (用户 2026-10-29 知情选定)。
        # ⚠️ 2026-12-08: 规格列 160 → 195px (音频是 ipcm 时编码名多 4 个字符
        # → 'matroska / h264 / ipcm_s16le' = 182px, 160 装不下)。列数仍是
        # 12 列, 窗口宽度**没动**。
        self.resize(1440, 700)
        self.setMinimumSize(1000, 500)

        # 全 app 统一 10pt —— **在窗口这一层就 apply**, 不只 main() 里做:
        # 任何人直接 `MainWindow()` (断言脚本、将来的嵌入用法) 拿到的都
        # 必须是同一套字体, 否则模型按 10pt 量宽、视图按 app 默认字体渲染,
        # 预截断好的文字会溢出列宽 (清单 #2)。
        app = QApplication.instance()
        if app is not None:
            apply_app_font(app)
            apply_app_tooltip_style(app)
            # app 退出 (app.quit()) 时也要把扫描线程停掉 —— 不然 QThread
            # 会在运行中被析构, 进程直接 abort。
            app.aboutToQuit.connect(self._stop_scan)

        # ---- 数据 ----
        # video_results 是**插入序**的那份 —— 「移动文件」按它走,
        # 与表格的显示序 (排序后) 无关 (产品文档 §6 的现状行为)。
        self.video_results: list[VideoInfo] = []
        self.scanning = False
        # **每一轮自己的**取消标志 (2026-11-28)。
        #
        # 以前是**一个** `self._cancel` 给所有轮次共用 —— 串行时没问题
        # (老 worker 看到标志就退出循环了)。并行化之后就有坑了:
        # 「暂停中清记录 → 继续」会走 `_scan_restart` 那条路 → 先
        # `self._cancel.set()` 让老 worker 退出, 老 worker 退出后
        # `_scan_complete` 起**新一轮** → 新一轮 `_begin_scan` 里
        # `self._cancel.clear()` —— **老 worker 的并行线程此时正好醒过来**
        # (它们在等暂停标志), 看到标志被清掉了 → **又接着测下去**,
        # 于是老轮和新轮**同时**在跑, 结果串在一起。
        #
        # 每轮一个自己的标志就断开了这条耦合: 老轮的老标志永远不会被
        # 新一轮清掉。
        #
        # `self._cancel` 现在是个**property**, 代理到**本轮**的标志 ——
        # 外面 (断言脚本、关窗口那几处) 改的 `self._cancel` 依然是
        # 「取消当前这一轮」的意思, 不用到处改成 `_round_cancel`。
        self._round_cancel = threading.Event()
        # 暂停 (2026-11-04): 「开始检测」点一下暂停, 再点一下继续 ——
        # 继续时从暂停处接着测, **已测完的不重测**。
        self._scan_pause = threading.Event()   # 没 set = 暂停中
        self._scan_pause.set()
        self._scan_paused = False
        self._scan_cleared = False             # 暂停期间记录被清了 → 继续时从头重测
        self._scan_restart = False             # 目标变了 → 旧 worker 退出后自动起新一轮
        self._scan_directory = ''              # 这一轮扫的是哪个目录 (继续时比对)
        self._scan_kind = ''                   # 'dir' | 'files'
        self._scan_payload: list[str] | None = None
        # 拖拽留下的文件列表 (None = 扫路径框里的整个目录)
        self._selected_files: list[str] | None = None
        # 拖拽那批文件的**相对路径锚点** (= 路径框里那个目录)。
        # 拖**文件夹**时它是那个文件夹的**父目录** (2026-12-10 用户要求):
        # 标题显示 './第1集/a.mp4' 而不是 './a.mp4', 「拼接文件夹」改名也才
        # 拿得到 '第1集-' 前缀。跟 _selected_files **同生共死**。
        self._selected_base = ''
        self._scan_base = ''                   # 这一轮用的锚点 (继续时比对)
        # 达标数增量维护 (避免每次插入都全量 sum)
        self._passed_count = 0
        self._stats = ScanStats()
        self._thread: QThread | None = None
        self._worker: ScanWorker | None = None

        self._build_widgets()

    # ---- 取消标志 (每轮一个) ----

    @property
    def _cancel(self) -> threading.Event:
        """**本轮**的取消标志 (2026-11-28)。

        以前 MainWindow 上有个 `self._cancel` 字段, 所有轮次共用 ——
        串行时没问题, 并行化之后就有坑 (见 `_round_cancel` 的注释:
        新一轮 `clear()` 掉标志会让**老** worker 的并行线程醒过来接着测)。

        现在它是**本轮**标志的代理: 外面 (关窗口、断言脚本) 改
        `self._cancel` 依然是「取消当前这一轮」的意思, 但**每一轮**
        拿到的是**各自独立**的标志。
        """
        return self._round_cancel

    @_cancel.setter
    def _cancel(self, event: threading.Event) -> None:
        self._round_cancel = event

    # ---- 布局 ----

    def _build_widgets(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(5, 5, 5, 5)
        root.setSpacing(4)

        # === Row 1: 路径输入行 ===
        row1 = QHBoxLayout()
        row1.addWidget(QLabel('文件路径:'))
        self.path_edit = QLineEdit()
        self.path_edit.setMinimumWidth(200)
        # 用户手动改路径框 → 丢弃「拖拽留下的选文件列表」模式
        self._suppress_path_trace = False
        self.path_edit.textChanged.connect(self._on_path_edited)
        row1.addWidget(self.path_edit, 1)

        browse_btn = QPushButton('浏览')
        browse_btn.clicked.connect(self._browse_path)
        row1.addWidget(browse_btn)

        self.recursive_check = QCheckBox('子文件夹')
        row1.addWidget(self.recursive_check)

        self.scan_btn = QPushButton('开始检测')
        self.scan_btn.clicked.connect(self._on_scan_btn_click)
        row1.addWidget(self.scan_btn)
        root.addLayout(row1)

        # === Row 2: 码率标准 + 采样率标准 ===
        row2 = QHBoxLayout()
        row2.addWidget(QLabel('码率标准:'))
        self.bitrate_edit = QLineEdit(str(DEFAULT_BITRATE_KBPS))
        self.bitrate_edit.setFixedWidth(80)
        row2.addWidget(self.bitrate_edit)
        row2.addWidget(QLabel('kbps'))

        row2.addSpacing(15)
        row2.addWidget(QLabel('采样率标准:'))
        self.sample_rate_edit = QLineEdit(str(DEFAULT_SAMPLE_RATE_KHZ))
        self.sample_rate_edit.setFixedWidth(80)
        row2.addWidget(self.sample_rate_edit)
        row2.addWidget(QLabel('kHz'))

        # 「清除记录」与「定帧截图」并排在行尾, 「定帧截图」在**后**
        # (2026-11-03 用户要求挪的; 原先它在 kHz 标签右边)。
        row2.addStretch(1)
        self.clear_btn = QPushButton('清除记录')
        self.clear_btn.clicked.connect(self._clear_records)
        row2.addWidget(self.clear_btn)
        self.snapshot_btn = QPushButton('定帧截图')
        self.snapshot_btn.clicked.connect(self._on_snapshot_btn_click)
        row2.addWidget(self.snapshot_btn)
        # 「下载海报」在「定帧截图」右边 (2026-11-04 用户要求)。
        # 它吃的是**一份文档**, 不是视频 → 不依赖扫描结果。
        self.poster_btn = QPushButton('下载海报')
        self.poster_btn.clicked.connect(self._on_poster_btn_click)
        self.poster_btn.hide()  # 用户要求隐藏该入口（代码暂留）
        row2.addWidget(self.poster_btn)
        # 行尾留 **172px** (2026-11-30 用户要求: 「清除记录」与「定帧截图」
        # 一起**往右移 100px** → 272 - 100 = 172)。
        #
        # 原本是 272px —— Tk 版硬编码的 padx=(0, 272) (产品文档 §6 #31,
        # 视觉对齐的历史值)。它就是**行尾的右边距**: 按钮是右对齐的
        # (前面有 addStretch(1)), 所以右边距缩 100 → 两个按钮整体右移 100。
        row2.addSpacing(172)
        root.addLayout(row2)

        # === 表格区 ===
        self.model = VideoTableModel(VIDEO_COLUMNS, self)
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setShowGrid(False)          # Qt 默认画 1px 网格线, Tk 没有
        self.view.setSortingEnabled(False)    # 不用 Qt 的排序指示箭头
        self.view.setDragDropMode(QAbstractItemView.NoDragDrop)
        self.view.setAcceptDrops(False)
        self.view.viewport().setAcceptDrops(False)
        self.view.setItemDelegate(TruncatingDelegate(self.view))
        self.view.setSelectionBehavior(QAbstractItemView.SelectRows)
        # 行高按**字体高度**算, 不写死 —— 以后再调字号不会失配。
        # +12 = 上下各 6px 的留白 (10pt 下 = 16 + 12 = 28px)。
        # 留白比 Tk 版 (Label pady=2 → 上下各 2px) 宽, 但 Tk 的行高只有 ~21px;
        # 10pt 的字需要更多呼吸感, 再宽就显得松 (2026-10-29 用户反馈)。
        # 刻意**不等于** Qt 的默认行高 (10pt 下正好是 30px) —— 否则
        # 「设了行高」与「没设」在断言里分不开 (见 qt-main 的那条守卫断言)。
        self.view.verticalHeader().setDefaultSectionSize(
            QFontMetrics(ui_font()).height() + 12)
        self._setup_header()
        root.addWidget(self.view, 1)

        # === Row 3: 迁移地址 + 移动按钮 ===
        row3 = QHBoxLayout()
        row3.addWidget(QLabel('迁移地址:'))
        self.dest_edit = QLineEdit()
        self.dest_edit.setMinimumWidth(200)
        row3.addWidget(self.dest_edit, 1)

        browse_dest_btn = QPushButton('浏览')
        browse_dest_btn.clicked.connect(self._browse_dest)
        row3.addWidget(browse_dest_btn)

        # 「拼接文件夹」(2026-12-10 用户要求): 勾上以后, **移动**时把文件名
        # 前面拼上「所属子文件夹名-」(第1集-a.mp4)。**默认不勾** —— 改名是
        # 破坏性的, 不能默认开。
        self.prefix_folder_check = QCheckBox('拼接文件夹')
        self.prefix_folder_check.setChecked(False)
        row3.addWidget(self.prefix_folder_check)

        move_btn = QPushButton('移动达标文件')
        move_btn.clicked.connect(self._move_passing_files)
        row3.addWidget(move_btn)

        move_all_btn = QPushButton('移动全部文件')
        move_all_btn.clicked.connect(self._move_all_files)
        row3.addWidget(move_all_btn)
        root.addLayout(row3)

        # === 状态栏: 一行文字 ===
        # 终态时后面拼上统计 (见 set_status)。Tk 版是 relief='sunken' 的
        # ttk.Frame, Qt 这边用样式表画一条上边线 —— 同样的凹陷观感。
        self.status_bar = QStatusBar()
        self.status_bar.setStyleSheet(
            'QStatusBar { border-top: 1px solid #a0a0a0; }')
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage('就绪')

        # 截图地址: 主窗口只存**默认值** (真地址在弹窗里可改),
        # 与现状的 snapshot_dest_var 一样。
        self.snapshot_dest = ''

        # 「下载海报」弹窗 (非模态): 保引用, 免得被回收掉;
        # 已经开着就只把它叫到前面。
        self._poster_dialog = None

        # 全局快捷键: 只绑 <Control-o> → 浏览文件夹
        self._shortcut = QShortcut(QKeySequence('Ctrl+O'), self)
        self._shortcut.activated.connect(self._browse_path)

        # 拖拽: 整个表格区 (表头 + 正文) 都要能接住
        self.setAcceptDrops(True)
        for target in (self.view.viewport(), self.view.horizontalHeader()):
            target.installEventFilter(self)

        self._apply_model_widths()

    def _setup_header(self) -> None:
        """表头: 排序点击、列宽两个方向的接线、序号列固定。"""
        header = self.view.horizontalHeader()
        # 模型已经把表头文字截断好了, Qt 再 elide 一次就是双重截断
        header.setTextElideMode(Qt.ElideNone)
        header.setMinimumSectionSize(20)     # 最小 20px, 与现状一致
        header.setSectionsMovable(False)
        header.setStretchLastSection(False)
        # 序号列固定 45px (产品文档 §6 #15), 其余可拖
        for i, col in enumerate(VIDEO_COLUMNS):
            mode = (QHeaderView.Fixed if col.key is None
                    else QHeaderView.Interactive)
            header.setSectionResizeMode(i, mode)
        header.sectionClicked.connect(self._on_header_clicked)
        # 用户拖表头 → 模型的列宽跟着变, 否则单元格还按旧宽度截断
        header.sectionResized.connect(self._on_section_resized)

    def _apply_model_widths(self) -> None:
        """model → view: 把模型里的列宽推给视图。

        忘了这一步, 单元格按模型宽度截断、表头按视图宽度画, 表格就错位了。
        """
        for i in range(len(VIDEO_COLUMNS)):
            self.view.setColumnWidth(i, self.model._widths[i])

    # ---- 状态栏 ----

    def set_status(self, text: str, with_counts: bool = False) -> None:
        """状态栏那一行字。

        终态 (完成/停止/清除) 带上统计, 中间状态 (就绪/扫描中) 只有进度文字
        —— 扫描中那条本来就带 (3/10) 的进度, 再挂一串统计反而看不清。

        统计里的「共 N」指**已出结果**的文件数; 停止时的 N/M 里的 M 是找到的
        文件总数, 两个数来源不同 (产品文档 §6 #1)。
        """
        if with_counts:
            total = len(self.video_results)
            passed = self._passed_count
            text = f"{text}：共 {total} · 达标 {passed} · 不达标 {total - passed}"
        self.status_bar.showMessage(text)
        self.status_changed.emit(text)

    # ---- 弹窗 (抽成方法, 断言脚本好替换) ----

    def _ask_directory(self, title: str) -> str:
        """选文件夹对话框 (取消时返回空串)。"""
        return QFileDialog.getExistingDirectory(self, title)

    def _show_info(self, text: str) -> None:
        QMessageBox.information(self, '提示', text)

    def _show_error(self, text: str) -> None:
        QMessageBox.critical(self, '错误', text)

    def _show_move_result(self, text: str) -> None:
        QMessageBox.information(self, '移动结果', text)

    def _ask_yes_no(self, text: str) -> bool:
        answer = QMessageBox.question(
            self, '确认移动', text, QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes)
        return answer == QMessageBox.Yes

    # ---- 派生路径 ----

    @property
    def total_files(self) -> int:
        """本轮扫描找到的文件总数 (worker 写, 主线程读)。"""
        return self._stats.total_files

    @total_files.setter
    def total_files(self, value: int) -> None:
        self._stats.total_files = value

    def _set_path(self, path: str) -> None:
        """程序自己写「文件路径」框 (浏览 / 拖拽), 不触发「用户改过路径」。"""
        self._suppress_path_trace = True
        try:
            self.path_edit.setText(path)
        finally:
            self._suppress_path_trace = False

    def _on_path_edited(self, *_args) -> None:
        """用户手动改了「文件路径」→ 丢掉拖拽留下的选文件列表。

        拖拽会把文件记进 _selected_files, 之后扫的是那批文件而不是路径框里的
        目录。以前要等用户点「清除记录」才切得回去 —— 现在手改路径框就立即
        生效, 不用先清除记录 (产品文档 §6 #11)。
        """
        if self._suppress_path_trace:
            return
        self._selected_files = None
        self._selected_base = ''

    def _sync_derived_paths(self, directory: str) -> None:
        """迁移地址 + 截图地址跟随源目录, 无条件覆盖。

        这两个字段是**从「文件路径」派生**的, 不是用户自己配的 —— 源目录
        一变就该重算。旧的写法是「字段为空才填」, 区分不了「从没填过」和
        「上次为别的目录填过」。

        调用点三处, 都要走这里, 别再各自拼一遍:
          - _browse_path  选了文件夹, 立刻给反馈 (还没点开始检测)
          - _start_scan   手动改过「文件路径」后开始检测
          - _on_file_drop 拖进来的文件所在目录

        **只填字段, 不建目录** —— 目录等真要用的时候再建 (产品文档 §6 #10)。
        """
        self.dest_edit.setText(checked_dest_for(directory))
        self.snapshot_dest = snapshot_dest_for(directory)

    def _browse_path(self) -> None:
        """浏览源: 只选文件夹 (选文件只能拖拽, 产品文档 §6 #7)。"""
        folder = self._ask_directory('选择视频文件夹')
        if folder:
            self._selected_files = None
            self._selected_base = ''
            self._set_path(folder)
            self._sync_derived_paths(folder)

    def _browse_dest(self) -> None:
        """选迁移地址: 所选文件夹当**父目录**, 下面套一层 checked。

        输入框始终显示最终目标目录 (= 所选文件夹\\checked), 与默认值
        <文件路径>\\checked 是同一套约定。目录本身等点移动时才建。
        """
        folder = self._ask_directory('选择迁移地址')
        if folder:
            self.dest_edit.setText(checked_dest_for(folder))

    def _browse_snapshot_dest(self) -> None:
        """选截图地址: 同样是父目录 + 套一层 snapshot。

        主窗口这一侧只存**默认值** (弹窗里有自己的输入框), 但「浏览」的
        语义在两处必须一致, 所以走同一个助手。
        """
        folder = self._ask_directory('选择截图地址')
        if folder:
            self.snapshot_dest = snapshot_dest_for(folder)

    def ensure_snapshot_dir(self, path: str | None = None) -> str:
        """截图目录**按需创建** —— 真要往里写 PNG 时才建。

        扫描 / 浏览阶段一个目录都不许建 (产品文档 §6 #10)。

        path: 弹窗里用户改过的地址 (定帧截图弹窗有自己的输入框);
        省略时用主窗口的默认值 snapshot_dest。
        """
        target = (self.snapshot_dest if path is None else path).strip()
        if not target:
            raise ValueError('请先设置截图地址。')
        os.makedirs(target, exist_ok=True)
        return target

    def ensure_poster_dir(self, path: str | None = None) -> str:
        """海报目录**按需创建** —— 真要往里写 PNG 时才建 (2026-12-02)。

        和 `ensure_snapshot_dir` 同一个规矩: **扫描 / 浏览阶段一个目录都
        不许建**。海报目录是第**四**个合法的建目录口子
        (前三个: ensure_snapshot_dir / _move_files / _on_download)。
        """
        target = (path or '').strip()
        if not target:
            raise ValueError('请先设置海报地址。')
        os.makedirs(target, exist_ok=True)
        return target

    # ---- 扫描 ----

    def _on_scan_btn_click(self) -> None:
        """扫描按钮: 空闲时启动; 检测中 → **暂停**; 已暂停 → **继续**。

        (2026-11-04: 以前这里是「点即取消」, 现在改成暂停/继续 ——
        跟定帧截图、「下载海报」那两个按钮一个套路。)
        """
        if self.scanning:
            if self._scan_paused:
                self._resume_scan()
            else:
                self._pause_scan()
            return
        self._start_scan()

    def _pause_scan(self) -> None:
        """暂停检测 —— 当前这个文件测完就停, 不再测下一个。

        暂停期间**文件路径可以改**; 继续时:
        - 路径没变 → 唤醒原来那条 worker, **已测完的不重测**, 从暂停处接着测
        - 路径变了 / 记录被清了 → 从头重测
        """
        self._scan_paused = True
        self._scan_pause.clear()     # worker 在文件之间看到没 set 就停下
        self.scan_btn.setText('继续检测')
        self.set_status('已暂停 — 点「继续检测」继续')

    def _resume_scan(self) -> None:
        """继续检测 —— 从暂停的地方接着测 (已测完的**不重测**)。

        记录在暂停期间被清了 → 从头重测 (记录没了, 得再测一遍)。
        """
        if self._scan_target_unchanged() and not self._scan_cleared:
            self._scan_paused = False
            self._scan_pause.set()
            self.scan_btn.setText('检测中')
            self.set_status('继续检测...')
            return
        # 目标变了 (路径改了 / 记录被清了) → 从头重测: 先让旧 worker 退出,
        # 它退出后 (_scan_complete) 自动起新一轮 —— 不能直接重起, 旧 worker
        # 可能正测着某个文件, 两条 worker 会重复出结果。
        self._scan_restart = True
        self._cancel.set()              # 本轮的标志 (property 代理到 _round_cancel)
        self.scan_btn.setText('正在停止...')
        self.scan_btn.setEnabled(False)

    def _scan_target_unchanged(self) -> bool:
        """现在要扫的还是不是**同一批**文件 (路径没变、也没换成拖进来的那批)。"""
        directory = self.path_edit.text().strip()
        if directory != self._scan_directory:
            return False
        kind, payload = self._scan_target(directory)
        if kind != self._scan_kind:
            return False
        if kind == 'files':
            # 锚点变了 → 相对路径变了 → 算「目标变了」→ 从头测
            return (list(payload or []) == list(self._scan_payload or [])
                    and self._selected_base == self._scan_base)
        return True

    def _start_scan(self) -> None:
        directory = self.path_edit.text().strip()
        if not directory or not os.path.isdir(directory):
            self._show_error('请输入有效的文件夹路径。')
            return

        bitrate_std = parse_threshold(self.bitrate_edit.text())
        if bitrate_std is None:
            self._show_error('码率标准必须为正数。')
            return

        sample_rate_std = parse_threshold(self.sample_rate_edit.text())
        if sample_rate_std is None:
            self._show_error('采样率标准必须为正数。')
            return

        # 迁移地址 + 截图地址跟随本次扫描的源目录 (无条件覆盖)
        self._sync_derived_paths(directory)

        kind, payload = self._scan_target(directory)
        # **路径没变 + 记录还在 → 接着测** (已测完的不重测, 从上次停下的
        # 地方往下测); 否则 → 从头测 (2026-11-04 用户要求)。
        # 记录被「清除记录」清掉 → video_results 空了 → 从头测 ✓
        continue_scan = bool(self.video_results) and self._scan_target_unchanged()
        self._begin_scan(kind, payload, bitrate_std, sample_rate_std,
                         continue_scan=continue_scan)

    def _scan_target(self, directory: str) -> tuple[str, object]:
        """本次扫描的目标: ('files', 文件列表) 或 ('dir', 目录)。

        拖拽加载的文件优先 —— 但只在用户没手动改过「文件路径」时。
        """
        if self._selected_files:
            return ('files', self._selected_files)
        return ('dir', directory)

    def _begin_scan(self, kind: str, payload, bitrate_std: float,
                    sample_rate_std: float, continue_scan: bool = False) -> None:
        """真正把扫描跑起来 (点按钮与拖拽共用这一条路径)。

        continue_scan=True = **接着测**: 保留已有结果, **已测完的文件不重测**
        (2026-11-04 用户要求: 路径没变就别从头来)。
        """
        # **本轮自己的**取消标志 (2026-11-28) —— 见 `_round_cancel` 的注释:
        # 老轮的那个标志**不能清** —— 清了老 worker 的并行线程会醒过来
        # 接着测 (两轮同时跑, 结果串在一起)。所以这里**新建**一个, 不 clear。
        self._round_cancel = threading.Event()
        self._scan_pause.set()            # 新的一轮 → 不在暂停中
        self._scan_paused = False
        self._scan_cleared = False
        self._scan_restart = False
        self.scanning = True
        self.total_files = 0
        self.scan_btn.setText('检测中')
        self.scan_btn.setEnabled(True)
        if continue_scan:
            # 接着测: **不清**已有结果 —— 已经测完的文件直接跳过
            skip_paths = {v.full_path for v in self.video_results}
        else:
            self.video_results.clear()
            self.model.clear()
            skip_paths = set()
        # 新一轮扫描: 计数从头来。
        #
        # 更正 (2026-10-29): 旧注释写的是「漏了这一步 _passed_count 会带着
        # 上一轮的达标数累加, 状态栏出现「达标 188 · 不达标 -178」这种数」
        # —— **这个前提是错的**, 别照着它去理解代码:
        #   状态栏的「达标 N」**不是**一个跨轮次累加的运行计数器 —— 它是每轮
        #   扫描结束时由 _scan_complete **从 video_results 重新算**出来的
        #   (sum(1 for v in video_results if v.is_passing)), 算完还顺手回写
        #   self._passed_count。所以「扫第二轮会累加上一轮的达标数」这件事
        #   **根本不会发生** —— passed 是从 video_results 派生的, 而
        #   video_results 每轮都被 clear() 过, 所以 passed ≤ total 恒成立,
        #   「达标 188 · 不达标 -178」这种数**不可能出现**。
        #   → 这句 = 0 因此**不是 load-bearing** 的, 它只是双保险 (让扫描
        #   过程中 _add_result 的自增也不带着上一轮的值), 删掉它也不会让
        #   状态栏的计数出错。
        if not continue_scan:
            self._passed_count = 0

        self._thread = QThread(self)
        if kind == 'dir':
            worker_payload = (payload, self.recursive_check.isChecked())
        else:
            # 'files' 的 payload = (文件列表, **锚点目录**) —— 相对路径锚在
            # 那里 (拖文件夹时 = 那个文件夹的父目录)
            worker_payload = (payload, self._selected_base)
        # 记下「这一轮扫的是谁」—— 继续时要确认还是**同一批**文件
        self._scan_directory = self.path_edit.text().strip()
        self._scan_kind = kind
        self._scan_payload = list(payload) if kind == 'files' else None
        self._scan_base = self._selected_base if kind == 'files' else ''
        self._worker = ScanWorker(kind, worker_payload, bitrate_std,
                                  sample_rate_std, self._round_cancel,
                                  self._stats,
                                  self._scan_pause, skip_paths)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(self._on_progress)
        self._worker.result_ready.connect(self._on_result)
        self._worker.finished.connect(self._scan_complete)
        self._worker.cancelled.connect(self._scan_complete)
        # 标准 Qt 模式: 扫描结束 → 线程退出 + worker 析构
        self._worker.finished.connect(self._thread.quit)
        self._worker.cancelled.connect(self._thread.quit)
        self._worker.finished.connect(self._worker.deleteLater)
        self._worker.cancelled.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._on_thread_finished)
        self._thread.start()

    @Slot(str)
    def _on_progress(self, text: str) -> None:
        self.set_status(text)

    @Slot(object)
    def _on_result(self, info: VideoInfo) -> None:
        """主线程收到一个结果 → 表格增量刷新。"""
        self._add_result(info)

    def _add_result(self, info: VideoInfo) -> None:
        """加一条结果: 插入序列表 + 达标计数 + 表格。"""
        self.video_results.append(info)
        if info.is_passing:
            self._passed_count += 1
        self.model.append_result(info)

    @Slot()
    def _scan_complete(self) -> None:
        """扫描完成处理。"""
        # 看**本轮**的标志 (worker 实际盯着的那个) —— 不是那个跨轮共用的
        # `self._cancel` (2026-11-28: 每轮一个自己的标志, 见 _round_cancel)。
        cancelled = self._round_cancel.is_set()
        self.scanning = False
        self.scan_btn.setText('开始检测')
        self.scan_btn.setEnabled(True)
        if self._scan_restart:
            # 暂停期间改了路径 / 清了记录 → 旧 worker 退出了, 现在**从头
            # 重测**一轮 (旧的「已测完不重测」作废)
            self._scan_restart = False
            self._scan_paused = False
            self._start_scan()
            return

        # 扫描中途按插入序追加结果; 若已激活排序, 扫描结束统一 reorder 一次
        if self.model.is_sorted():
            self.model.reorder()

        completed = len(self.video_results)
        passed = sum(1 for v in self.video_results if v.is_passing)
        self._passed_count = passed
        if cancelled:
            queued = self.total_files
            # 只留一个冒号: 原来这条自带计数, 再拼统计就成两个冒号 + 两次「共」
            self.set_status(f"已停止检测（已完成 {completed}/{queued}）",
                            with_counts=True)
        else:
            # 目录里一个视频都没有时, 说「检测完成：共 0 · 达标 0 · 不达标 0」
            # 是废话 —— 用户要知道的其实是「没找到文件」。
            if self.total_files == 0:
                self.set_status('未找到视频文件')
            else:
                self.set_status('检测完成', with_counts=True)

    @Slot()
    def _on_thread_finished(self) -> None:
        """扫描线程收尾。

        QThread 是窗口的 child —— 光把 Python 引用置 None 不会回收 C++ 侧
        那个对象 (扫 1000 次就攒 1000 个 QThread), 所以显式 deleteLater。

        三种情况:
          - 就是当前这一轮 → 清引用
          - 是被 _stop_scan 孤儿化的那一轮 (self._thread 已经清空) → 也清
          - 是上一轮的 (用户又点了一次「开始检测」, self._thread 已经是新的)
            → **不能**碰当前这一轮的引用

        但**孤儿表里的线程不 deleteLater** (见下面)。
        """
        thread = self.sender()
        if thread is self._thread or self._thread is None:
            self._thread = None
            self._worker = None
        if thread is None:
            return
        # **孤儿表里的线程不 deleteLater** —— 它的 C++ 对象一旦被删,
        # 退出路径上的 thread.wait() 就会抛
        #   RuntimeError: libshiboken: Internal C++ object (Worker) already deleted.
        # 那个异常若逃出 main(), os._exit(0) 就到不了 → 解释器正常收尾 →
        # 还在跑的 QThread 被析构 → qFatal → abort (退出码 134) ——
        # 正是这条路径要防的故障。孤儿线程的引用必须一直留到进程退出。
        if thread in self._orphan_threads:
            return
        thread.deleteLater()

    def _on_header_clicked(self, section: int) -> None:
        """表头点击 → 三态循环 → 就地排序。

        不可排序列点了完全没反应 (连光标都不变) —— 模型里直接早退。
        """
        self.model.on_header_clicked(section)

    def _on_section_resized(self, section: int, old_size: int, new_size: int) -> None:
        """view → model: 用户拖表头改了列宽 → 模型跟着改。

        少了这条, 模型的 _widths 就陈旧了, 单元格还按旧宽度截断。
        """
        self.model.set_column_width(section, new_size)

    # ---- 清除记录 ----

    def _clear_records(self) -> None:
        """清空检测记录与目标路径 (不影响阈值输入)。"""
        if self.scanning and not self._scan_paused:
            self._show_info('正在检测中，请等待完成后再清除。')
            return
        if self._scan_paused:
            # 暂停期间清了记录 → 继续时**从头重测** (记录没了, 得再测一遍)
            self._scan_cleared = True
        self.video_results.clear()
        self.model.clear()
        self._passed_count = 0
        self.dest_edit.setText('')
        # 截图地址一起清: 两个字段同源, 只清一个会让「清除记录」后截图地址
        # 还指着一个已经跟当前列表无关的目录
        self.snapshot_dest = ''
        # **拖进来的那批文件也清掉** (2026-11-04 用户要求): 「清除记录」
        # 之后, 下一次「开始检测」要扫的是**「文件路径」框里那个目录的
        # 全部视频**, 而不是上一次拖进来的那几片 —— 上一轮我改成「保留」,
        # 那是理解反了 (用户原话: 「清除记录后再点击开始检测, 应该检测
        # 文件路径中所有的文件 (即使上次是拖拽添加的文件)」)。
        self._selected_files = None
        self._selected_base = ''
        self.set_status('已清除记录', with_counts=True)

    # ---- 定帧截图 (弹窗本身是 Task 6) ----

    def _on_snapshot_btn_click(self) -> None:
        """「定帧截图」按钮。

        弹窗是 Task 6 的活儿; 主窗口这一侧只管两件事: 扫描中拒绝, 以及
        没有扫描结果时拒绝 (文案逐字照搬产品文档 §4.3)。
        """
        if self.scanning:
            self._show_info('正在检测中, 请等待完成后再截图。')
            return
        if not self.video_results:
            self._show_info('请先扫描视频。')
            return
        self.open_snapshot_dialog()

    def open_snapshot_dialog(self) -> None:
        """打开定帧截图弹窗 (模态)。

        截图目录**按需创建** —— 弹窗里点「开始截图」时才建, 而且**只**
        走 `ensure_snapshot_dir()` 这一个口子 (弹窗自己不 os.makedirs):
        「扫描/浏览阶段绝不建目录」这条规矩由那个口子兜着。

        弹窗里也有自己的「截图地址」输入框 (可以改成别的目录), 传进去的
        是主窗口当前的默认值。
        """
        dialog = SnapshotDialog(self, self.video_results, self.snapshot_dest)
        dialog.exec()

    def _on_poster_btn_click(self) -> None:
        """「下载海报」按钮。

        与「定帧截图」不同: 它吃的是**一份文档**, 不是视频 → **不需要
        先扫描**。直接开弹窗。
        """
        self.open_poster_dialog()

    def open_poster_dialog(self) -> None:
        """打开下载海报弹窗 (**非模态**)。

        「下载海报」与「视频检测」是两个**完全独立**的功能 —— 弹窗开着
        的时候主窗口照样能扫、能看表、能移动文件。弹窗只是个入口,
        不是主界面的一个步骤。

        已经开着就把它叫到前面 (不开第二个)。
        """
        if self._poster_dialog is not None:
            self._poster_dialog.raise_()
            self._poster_dialog.activateWindow()
            return
        dialog = PosterDialog(self)
        self._poster_dialog = dialog          # 保住引用 (否则会被回收掉)
        dialog.finished.connect(self._on_poster_dialog_finished)
        dialog.show()                         # 非模态: 不冻住主窗口

    def _on_poster_dialog_finished(self, _result: int = 0) -> None:
        """海报弹窗关掉了 → 丢掉引用, 下次点按钮重新开一个。

        `finished(int)` 带一个结果码 —— 槽**必须**能接这个参数,
        否则 PySide 报「takes 1 positional argument but 2 were given」,
        引用就永远清不掉 (断言查出来的)。
        """
        self._poster_dialog = None

    # ---- 移动文件 ----

    def _move_passing_files(self) -> None:
        """移动达标文件到目标目录。"""
        passing = [v for v in self.video_results if v.is_passing]
        if not passing:
            self._show_info('没有达标文件需要移动。')
            return
        dest_dir = self.dest_edit.text().strip()
        if not dest_dir:
            self._show_error('请输入目标文件夹路径。')
            return
        if not self._ask_yes_no(
                f"确定要将 {len(passing)} 个达标文件移动到:\n{dest_dir}\n？"):
            return
        self._move_files(passing, dest_dir)

    def _move_all_files(self) -> None:
        """移动全部文件到目标目录。"""
        files_to_move = self.video_results
        if not files_to_move:
            self._show_info('没有文件需要移动。')
            return
        dest_dir = self.dest_edit.text().strip()
        if not dest_dir:
            self._show_error('请输入目标文件夹路径。')
            return
        if not self._ask_yes_no(
                f"确定要将 {len(files_to_move)} 个文件移动到:\n{dest_dir}\n？"):
            return
        self._move_files(files_to_move, dest_dir)

    def _move_files(self, infos: list[VideoInfo], dest_dir: str) -> None:
        """真搬。目录**点按钮时才创建**。"""
        try:
            os.makedirs(dest_dir, exist_ok=True)
        except OSError as e:
            self._show_error(f"无法创建目标目录:\n{e}")
            return

        # 「拼接文件夹」勾上 → 目标文件名前面拼上「所属子文件夹名-」
        # (2026-12-10 用户要求)。**只影响移动时的目标名**, 表格里显示的
        # 还是原名 (移动后表格本来就不刷新, 见产品文档 §6 #22)。
        prefix_folder = self.prefix_folder_check.isChecked()

        moved = 0
        failed_list = []
        for info in infos:
            try:
                name = moved_file_name(info, prefix_folder)
                dest_path = self._get_unique_dest(info.full_path, dest_dir, name)
                shutil.move(info.full_path, dest_path)
                moved += 1
            except (OSError, shutil.Error) as e:
                failed_list.append(f"{info.rel_path}: {e}")

        msg = f"成功移动 {moved} 个文件。"
        if failed_list:
            msg += (f"\n\n{len(failed_list)} 个文件移动失败:\n"
                    + "\n".join(failed_list[:20]))
        self._show_move_result(msg)

    @staticmethod
    def _get_unique_dest(src_path: str, dest_dir: str,
                         new_name: str | None = None) -> str:
        """获取不重复的目标路径。

        `new_name` = 目标文件名 (「拼接文件夹」时是加了前缀的); 省略时用
        源文件名。

        重名时链式加后缀 (a_1.mp4 → a_1_1.mp4) —— 审计后接受的现状
        (产品文档 §6 #23 / §8 #5)。
        """
        filename = new_name or os.path.basename(src_path)
        dest = os.path.join(dest_dir, filename)
        if not os.path.exists(dest):
            return dest

        name, ext = os.path.splitext(filename)
        counter = 1
        while os.path.exists(dest):
            dest = os.path.join(dest_dir, f"{name}_{counter}{ext}")
            counter += 1
        return dest

    # ---- 拖拽 ----

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        self._handle_drop(event)
        event.acceptProposedAction()

    def eventFilter(self, obj, event) -> bool:
        """表格区 (表头 + 正文) 的拖放转给主窗口处理。

        其实**不装这个过滤器也接得住** —— Qt 的拖放事件会沿 parent 链上溯,
        表格区里没接住的话会一路冒到 QMainWindow (它 setAcceptDrops(True))。
        装上它是为了: ① 不依赖 Qt 的上溯细节; ② 拖放落在表格上时**一定**
        走本窗口的处理, 不会先被 QTableView 自己截胡 (QTableView 默认
        DragDrop 模式, 虽然没有模型能吃下 mimeData, 但流程上多一层变数)。

        产品文档 §3.6: 接收区域是**整个表格区** (含表头与正文)。
        """
        etype = event.type()
        if etype == QEvent.DragEnter:
            if event.mimeData().hasUrls():
                event.acceptProposedAction()
                return True
            return False
        if etype == QEvent.Drop:
            self._handle_drop(event)
            event.acceptProposedAction()
            return True
        return super().eventFilter(obj, event)

    def _handle_drop(self, event) -> None:
        """拖进来的文件 → 立即开始扫描 (不等用户点「开始检测」)。"""
        urls = event.mimeData().urls()
        files = [u.toLocalFile() for u in urls if u.isLocalFile()]
        self._on_file_drop(files)

    def _on_file_drop(self, files: list[str]) -> None:
        """处理拖拽到窗口的文件。"""
        if self.scanning:
            self._show_info('正在检测中，请等待完成后再添加文件。')
            return
        bitrate_std = parse_threshold(self.bitrate_edit.text())
        if bitrate_std is None:
            self._show_error('码率标准必须为正数。')
            return

        sample_rate_std = parse_threshold(self.sample_rate_edit.text())
        if sample_rate_std is None:
            self._show_error('采样率标准必须为正数。')
            return

        # 拖进来的可能是**文件**, 也可能是**文件夹** (2026-12-10 用户要求):
        # 拖文件夹 = 收它下面的视频文件 (递归), 自动勾上「子文件夹」,
        # 路径框填**那个文件夹的当前文件夹** (它的父目录)。
        video_files: list[str] = []
        dropped_dirs: list[str] = []
        for f in files:
            if os.path.isdir(f):
                dropped_dirs.append(f)
            elif os.path.splitext(f)[1].lower() in VIDEO_EXTENSIONS:
                video_files.append(f)
        if dropped_dirs:
            # 递归收它下面的视频文件 (用户 2026-12-10 选的: 含子文件夹)
            for d in dropped_dirs:
                video_files.extend(scan_video_files(d, True))
            # 「子文件夹」自动勾上 —— 这次**就是**含子文件夹的
            self.recursive_check.setChecked(True)
        if not video_files:
            self._show_info('没有找到视频文件。')
            return

        # 路径框填: 拖了**文件夹** → 它的**父目录** (那个文件夹的「当前
        # 文件夹」); 只拖了文件 → 第一个被拖入文件所在目录 (不含文件名)。
        # 迁移地址 + 截图地址跟随该目录。用 _set_path: 拖拽是程序自己填
        # 路径框, 不能触发「用户改过路径 → 丢弃文件列表」那条。
        if dropped_dirs:
            directory = os.path.dirname(dropped_dirs[0])
        else:
            directory = os.path.dirname(video_files[0])
        # 用 os.path.normpath 归一化 (Windows 上给 'D:\work', macOS/Linux
        # 上给 '/var/...') —— 之前是 `replace('/', '\\')`, 在 Windows 上
        # 是为了把正斜杠换成反斜杠, 但在 macOS/Linux 上会把 '/var/...'
        # 改成 '\var\...' —— **路径直接失效** (点开始检测就报
        # 「请输入有效的文件夹路径」, 拖拽扫描后清记录再扫还会说没找到文件)
        directory = os.path.normpath(directory)
        self._set_path(directory)
        self._sync_derived_paths(directory)
        # 记下拖入的具体文件 —— 拖拽是唯一的选文件入口
        self._selected_files = video_files
        # 相对路径的**锚点** = 路径框里那个目录 (拖文件夹时 = 它的父目录)
        # → 标题显示 './第1集/a.mp4', 「拼接文件夹」改名得到 '第1集-a.mp4'
        self._selected_base = directory

        self._begin_scan('files', video_files, bitrate_std, sample_rate_std)

    # ---- 收尾 ----

    def closeEvent(self, event) -> None:
        """关窗口前把扫描线程停掉。"""
        self._stop_scan()
        super().closeEvent(event)

    def _stop_scan(self, timeout_ms: int = 0) -> None:
        """停掉扫描线程 (取消 + 等它结束)。

        **不用 QThread.terminate()** —— 目标平台是 Windows, terminate 一个
        持有 GIL 的 Python 线程会把**整个进程**挂死 (ffprobe 子进程还会
        变成孤儿)。取消标志让 worker 在**当前文件**跑完后退出循环;
        ffprobe 自带 30s 超时, 等它自然结束是安全的。

        timeout_ms 默认 **0** —— 不等: 窗口立刻就能关掉 (等 5s 的话窗口
        还在屏幕上冻着, 那是最难受的)。worker 在下一个文件边界自己退出,
        线程被摘出去交给 main() 收尾。

        等不出来 (比如 ffprobe 卡在网络盘上) 就不等了, 但**绝不能**析构一个
        还在跑的 QThread (那会 abort) —— 把它从窗口的 child 关系里摘出来,
        由 main() 在退出前等它收尾。

        先把 `self._thread` 清掉: 否则关窗口 (closeEvent) 与 app 退出
        (aboutToQuit) 会把**同一个**线程各停一次 —— GUI 冻结两遍,
        main() 还会对它等两遍。
        """
        self._cancel.set()              # 本轮的标志 (property 代理到 _round_cancel)
        thread = self._thread
        if thread is None:
            return
        self._thread = None          # ← 别让第二次调用再停同一个线程
        self._disconnect_worker()    # ← worker 可能活得比窗口久
        thread.quit()
        if not thread.wait(timeout_ms):
            thread.setParent(None)   # 先摘 parent (顺序重要)
            # 登记进孤儿表 —— **引用绝不能丢**: 引用一丢, 那个还在跑的
            # QThread 就没人持有 → 被析构 → qFatal("QThread: Destroyed
            # while thread is still running") → abort (退出码 134)。
            #
            # 用**类属性** (MainWindow._orphan_threads) 而不是模块全局:
            # 类对象由实例 (以及类本身) 引用着, 解释器收尾时一定还活着 ——
            # 而 __del__ 恰恰是在收尾时被调用的, 那时对象可能已经半死。
            # (CPython ≥ 3.4 不会把模块全局清成 None, 「append 抛
            # AttributeError」那条老理由不成立; 这里只是少一层间接。)
            self._orphan_threads.append(thread)

    def _disconnect_worker(self) -> None:
        """断开 worker → 窗口的信号连接。

        窗口没了之后 worker 还活着的话, 它发来的信号会打到已经销毁的控件上
        (PySide6 抛 RuntimeError; 出货构建的 windowed 模式 stderr 是 None →
        静默)。干脆断掉 —— 窗口都要关了, 状态栏最后那行字无所谓。

        **整个函数不许抛** —— 它被 _stop_scan 调用, 而 _stop_scan 的最后
        一步是「把线程登记进孤儿表」(绝不能被跳过)。解释器收尾时 worker 的
        C++ 对象可能已经被析构, 连 `worker.progress` 这个属性访问都可能
        抛 RuntimeError → 所以连属性访问都在 try 里。
        """
        worker = self._worker
        if worker is None:
            return
        try:
            pairs = ((worker.progress, self._on_progress),
                     (worker.result_ready, self._on_result),
                     (worker.finished, self._scan_complete),
                     (worker.cancelled, self._scan_complete))
        except Exception:
            return                       # worker 的 C++ 侧已经没了
        for signal, slot in pairs:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def __del__(self) -> None:
        """窗口被回收时把扫描线程停掉。

        QThread 是窗口的 child —— 窗口先没了、线程还在跑的话, 线程会被
        连带析构, 进程直接 abort (QThread: Destroyed while thread is still
        running)。解释器退出时窗口就是被回收的, 所以这条兜底必须有。

        注意: 兜底只负责「别让线程被连带析构」, **不负责等它结束** ——
        退出路径上的等待统一由 main() 做 (见 _shutdown_scan_threads)。

        登记孤儿线程用的是**类属性** MainWindow._orphan_threads, 不是模块
        全局 _ORPHANED_THREADS —— 类对象由实例 (以及类本身) 引用着,
        解释器收尾时一定还活着; 而 __del__ 恰恰是在收尾时被调用的, 那时
        对象可能已经半死, 走类属性比走模块全局少一层间接。
        (CPython ≥ 3.4 不会把模块全局清成 None —— 「append 抛
        AttributeError」那条老理由不成立, 别基于它做决定。)
        """
        try:
            self._stop_scan(timeout_ms=2000)
        except Exception:
            pass


def _shutdown_scan_threads(timeout_ms: int = 5000) -> None:
    """等所有被孤儿化的扫描线程结束 (尽量等, 不保证等得到)。

    **故意不返回值。** 唯一调用方是 main(), 而 main() 无论如何都要
    `os._exit(0)` —— 返回 True 还是 False, 动作一模一样, 返回值就是死 API。
    更糟的是它读起来像「True = 可以正常返回」, 而那恰恰是最危险的解读:
    正常返回会走解释器收尾 → 析构 QApplication / QThread → 撞上
    "QThread: Destroyed while thread is still running" → abort (退出码 134)。
    NEW-1/NEW-5 刚把这条坑填掉, 别再留一个看着能分支的返回值。

    需要知道「线程停了吗」就直接查: `any(t.isRunning() for t in
    _ORPHANED_THREADS)`。

    **列表里的引用不清** —— 清了就等于析构那个 QThread, 而它可能还在跑:
    QThread 的析构里会 qFatal("QThread: Destroyed while thread is still
    running") → 进程 abort (退出码 134)。引用要一直留着, 直到进程用
    os._exit 跳过所有析构。

    遍历的是 **MainWindow._orphan_threads** (与模块级 _ORPHANED_THREADS
    同一个列表对象) —— 单一事实来源: 登记 (_stop_scan) 和收尾 (这里)
    走的是同一张表, 不会出现「登记进 A 表、收尾等 B 表」的空等。
    """
    for thread in list(MainWindow._orphan_threads):
        thread.wait(timeout_ms)


def main() -> None:
    """Qt 版入口。

    QApplication 必须**先于**任何字体求值建好 —— 见 ui_font() 的注释。
    """
    app = QApplication.instance() or QApplication(sys.argv)
    apply_app_font(app)
    apply_app_tooltip_style(app)
    window = MainWindow()
    window.show()
    # ---- 退出路径 ----
    #
    # 进程退出时**绝不能**有一个还在跑的 QThread 被析构:
    #   QThread: Destroyed while thread is still running → std::terminate
    #   → 退出码 134 (SIGABRT)
    # 两条路都会撞上:
    #   ① 解释器退出 → 那个 QThread 的 Python 包装被回收 → C++ 侧析构
    #      一个还在跑的线程 → abort
    #   ② main() 返回后 Python 跑析构 → 同样的事
    #
    # 所以最后一步是 **os._exit(0)** —— 它跳过所有 C++ 析构 (也跳过
    # atexit 与 Python 的清理)。宁可少跑一遍清理, 也不能让进程以 134 退出。
    #
    # 注意**不要**在这里 flush stdout/stderr: 出货构建是 windowed
    # (PyInstaller console=False), 那边 sys.stdout / sys.stderr 是 **None**
    # (不是 NullWriter) → `sys.stdout.flush()` 抛 AttributeError → 这一行
    # 就到不了 os._exit → 解释器正常收尾 → 那个还在跑的 QThread 被析构 →
    # 又 abort 134, 而且 stderr 也是 None → traceback 静默丢弃。
    # os._exit 本来也不做 Python 层的 flush, 所以直接不 flush。
    #
    # try/finally 是**第二道保险**: 它把**整个**「进入事件循环 → 等待扫描
    # 线程结束」这段都圈进去, 保证里面任何一处抛异常, os._exit 都仍然
    # 一定执行:
    #   ① app.exec() 本身抛 (例如事件处理器里的异常一路冒到事件循环) ——
    #      不兜住的话解释器正常收尾 → 还在跑的 QThread 被析构 → qFatal →
    #      abort 134。所以 try 必须**开在 app.exec() 之前**。
    #   ② _shutdown_scan_threads 里的 thread.wait() 在极端情况下会抛
    #      (比如那个 QThread 的 C++ 对象已经被 deleteLater 掉,
    #      libshiboken 抛 RuntimeError: Internal C++ object already deleted)。
    # 那个异常一旦逃出 main(), os._exit 就到不了 → 解释器正常
    # 收尾 → 还在跑的 QThread 被析构 → qFatal → abort (退出码 134) ——
    # 正是这条路径要根治的故障。所以**无论等待过程抛不抛, os._exit 必须
    # 一定执行**。
    #
    # 正常路径与异常路径要**区分开**:
    #   正常 → finally: os._exit(0)
    #   异常 → except: 尽量落 traceback, 然后 os._exit(1)
    # 否则致命错误和正常退出长得一模一样 (退出码 0, 没有 traceback), 线上
    # 出事根本没法查。两条路都满足同一个硬约束: **进程绝不跑 Python 层
    # 析构** → 那个还在跑的 QThread 永远不会被析构 → 不会有 134。
    try:
        app.exec()
        _shutdown_scan_threads(timeout_ms=2000)
    except BaseException:
        # **先判空, 再打印**: 出货构建是 windowed (PyInstaller
        # console=False), 那边 sys.stderr 是 **None** (不是 NullWriter) ——
        # traceback.print_exc() 往 None 上写会自己抛 AttributeError → 那个
        # 异常逃出 main() → 解释器正常收尾 → 还在跑的 QThread 被析构 →
        # qFatal → abort 134, 正是这条路径要根治的故障。
        # 所以: 取一次 sys.stderr 存局部 (别让 print_exc 自己再去读全局),
        # 判 None, 再用 try 包一层 —— 打印失败也不能挡路, 最后无论如何
        # os._exit(1)。windowed 构建拿不到 traceback, 但至少**退出码 1**,
        # 足以让「干净退出」和「炸了退出」分得开。
        stderr = sys.stderr
        if stderr is not None:
            try:
                traceback.print_exc(file=stderr)
                stderr.flush()
            except BaseException:
                # 打印/flush 失败不许把路挡住 (例如 stderr 是个半死的句柄)
                pass
        # os._exit 是**立刻**终止进程的 (C 层 _exit, 不做栈展开), 所以
        # 下面的 finally 不会再执行 —— 退出码 1 是最终结果。
        os._exit(1)
    finally:
        os._exit(0)

